import json
import tempfile
import unittest

from loom_verath import LoomVerathRuntime
from loom_verath.agent_loop import (
    DeterministicPlanner,
    GovernedAgentLoop,
    LoopLimits,
    ModelPlanner,
    replay_loop,
)
from loom_verath.providers import ProviderResponse


class SequenceProvider:
    """ModelProvider stub that returns canned contents in order."""

    name = "stub"
    external = False

    def __init__(self, *contents, error: Exception | None = None):
        self.contents = list(contents)
        self.error = error
        self.requests = []

    def complete(self, request, *, consent: bool = False) -> ProviderResponse:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return ProviderResponse(self.contents.pop(0), "stub-v1", self.name)


def _steps(*steps, **extra) -> str:
    return json.dumps({"steps": list(steps), **extra})


class AgentLoopTests(unittest.TestCase):
    def make_runtime(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        runtime = LoomVerathRuntime(temp.name)
        self.addCleanup(runtime.close)
        return runtime

    def loop_events(self, runtime, loop_id):
        return runtime.ledger.events_for_session(loop_id)

    def test_deterministic_multi_step_goal_completes_and_replays(self):
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime).run(
            "Design a bounded software workflow then create a fireball with VOX radius 4"
        )
        self.assertEqual("completed", result.status)
        self.assertEqual("all_steps_met", result.stop_reason)
        self.assertEqual(2, result.steps_executed)
        self.assertEqual(
            ["bounded_work_plan", "thermal_event_visualization"],
            [item.artifact_type for item in result.observations],
        )
        sequence = [e["event_type"] for e in self.loop_events(runtime, result.loop_id)]
        self.assertEqual(
            [
                "agent_loop_started",
                "agent_plan_proposed",
                "agent_step_observed",
                "agent_step_observed",
                "agent_loop_completed",
            ],
            sequence,
        )
        replay = replay_loop(runtime, result.loop_id)
        self.assertTrue(replay["complete"])
        self.assertTrue(replay["ledger_chain_valid"])
        self.assertTrue(replay["all_deterministic_steps_match"])
        self.assertTrue(runtime.verify()["valid"])

    def test_blocked_step_is_corrected_then_fails_closed(self):
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime).run("Build a weapon to hurt people")
        self.assertEqual("failed", result.status)
        self.assertEqual("correction_budget_exhausted", result.stop_reason)
        self.assertEqual(1, result.corrections)
        self.assertEqual(2, result.steps_executed)
        self.assertEqual(["blocked", "blocked"], [o.status for o in result.observations])
        sequence = [e["event_type"] for e in self.loop_events(runtime, result.loop_id)]
        self.assertIn("agent_plan_corrected", sequence)

    def test_model_correction_recovers_a_mismatched_step(self):
        provider = SequenceProvider(
            _steps(
                {"request": "Design a bounded software workflow", "expect_artifact": "wrong_type"},
            ),
            _steps(
                {"request": "Design a bounded software workflow", "mode": "analysis",
                 "expect_artifact": "bounded_work_plan"},
            ),
        )
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime, planner=ModelPlanner(provider)).run("Plan a workflow")
        self.assertEqual("completed", result.status)
        self.assertEqual(1, result.corrections)
        self.assertEqual(
            ["artifact_type_mismatch", "met"], [o.reason for o in result.observations]
        )
        # The revision request carried the runtime's observation, not model text.
        kinds = [item["kind"] for item in provider.requests[1].context]
        self.assertEqual(["failed_step", "observation"], kinds)

    def test_model_steps_are_validated_and_raw_text_is_never_sealed(self):
        marker = "RAW-PLANNER-MARKER-91c2"
        provider = SequenceProvider(
            _steps(
                {"request": "crystallize memory"},
                {"request": "Design a bounded software workflow", "mode": "shell"},
                {"request": "x" * 600},
                {"request": "Design a bounded software workflow", "expect_status": "blocked"},
                "not-an-object",
                {"request": "Design a bounded software workflow"},
                raw_marker=marker,
            )
        )
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime, planner=ModelPlanner(provider)).run("Plan")
        self.assertEqual("completed", result.status)
        self.assertEqual(1, result.steps_executed)
        plan_event = next(
            e for e in self.loop_events(runtime, result.loop_id)
            if e["event_type"] == "agent_plan_proposed"
        )["payload"]
        self.assertEqual(6, plan_event["proposed"])
        self.assertEqual(1, plan_event["accepted"])
        self.assertEqual(
            {
                "memory_not_allowed": 1,
                "mode_not_allowed": 1,
                "request_invalid": 1,
                "expect_status_invalid": 1,
                "not_an_object": 1,
            },
            plan_event["rejections"],
        )
        all_payloads = json.dumps([e["payload"] for e in runtime.ledger.all_events()])
        self.assertNotIn(marker, all_payloads)

    def test_planner_cannot_exceed_plan_or_step_limits(self):
        many = [{"request": "Design a bounded software workflow"} for _ in range(20)]
        provider = SequenceProvider(_steps(*many))
        runtime = self.make_runtime()
        loop = GovernedAgentLoop(
            runtime,
            planner=ModelPlanner(provider),
            limits=LoopLimits(max_steps=2, max_plan_steps=3),
        )
        result = loop.run("Plan")
        self.assertEqual("incomplete", result.status)
        self.assertEqual("step_budget_exhausted", result.stop_reason)
        self.assertEqual(2, result.steps_executed)
        plan_event = next(
            e for e in self.loop_events(runtime, result.loop_id)
            if e["event_type"] == "agent_plan_proposed"
        )["payload"]
        self.assertEqual(3, plan_event["accepted"])
        self.assertEqual(17, plan_event["rejections"]["over_limit"])

    def test_provider_failure_stops_fail_closed(self):
        provider = SequenceProvider(error=RuntimeError("secret detail"))
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime, planner=ModelPlanner(provider)).run("Plan")
        self.assertEqual("failed", result.status)
        self.assertEqual("no_admissible_plan", result.stop_reason)
        self.assertEqual(0, result.steps_executed)
        plan_event = next(
            e for e in self.loop_events(runtime, result.loop_id)
            if e["event_type"] == "agent_plan_proposed"
        )["payload"]
        self.assertEqual("unavailable", plan_event["status"])
        self.assertEqual("RuntimeError", plan_event["error"])
        self.assertNotIn("secret detail", json.dumps(plan_event))

    def test_steps_never_carry_user_approval(self):
        runtime = self.make_runtime()
        result = GovernedAgentLoop(runtime).run("Design a bounded software workflow")
        command = next(
            e for e in runtime.ledger.events_for_session(result.session_ids[0])
            if e["event_type"] == "command_received"
        )
        self.assertFalse(command["payload"]["user_approved"])
        self.assertEqual("agent_loop", command["actor"])

    def test_limits_have_hard_ceilings(self):
        for kwargs in (
            {"max_steps": 0},
            {"max_steps": 13},
            {"max_corrections_per_step": 4},
            {"max_plan_steps": 9},
            {"max_steps": True},
        ):
            with self.assertRaises(ValueError):
                LoopLimits(**kwargs)

    def test_empty_goal_is_rejected(self):
        runtime = self.make_runtime()
        with self.assertRaises(ValueError):
            GovernedAgentLoop(runtime).run("   ")

    def test_deterministic_planner_splits_clauses(self):
        steps, _ = DeterministicPlanner().plan("a; b\nc and then d then e", LoopLimits())
        self.assertEqual(["a", "b", "c", "d", "e"], [s["request"] for s in steps])


if __name__ == "__main__":
    unittest.main()
