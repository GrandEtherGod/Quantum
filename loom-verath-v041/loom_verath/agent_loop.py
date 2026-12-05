"""Governed multi-step agent loop: plan, act, observe, correct.

The single-shot runtime (``LoomVerathRuntime.run``) handles one request per
session. This module chains bounded runs into a multi-step episode while
keeping every authority boundary of the single-shot path:

* A planner (deterministic, or a model provider) only *proposes* steps. Each
  step is validated field by field, capped in count and length, and then
  executed through ``runtime.run``, so it passes the same classifier, harm
  gate, Four Gates, capability broker and output gate as any other request.
* Observation is runtime-owned. Whether a step met its expectation is decided
  by comparing the runtime's own result (status, artifact type) with the
  step's declared expectation. The planner's opinion is never consulted.
* Correction is bounded. A failed step may be revised a fixed number of times
  and the whole episode has a hard step budget. Limits come from the caller's
  ``LoopLimits`` and cannot be raised by planner output.
* Steps never carry user approval and may not touch CHRYSALIS memory.
* Every plan, observation, correction and the final outcome is sealed in the
  Chrono-Scribe ledger under the loop id. Model output is recorded only as
  hashes, never as raw text.
* Optionally the loop runs as a certified agent (see ``agent_identity``). The
  certificate must allow ``agent.loop`` to start and ``step.<mode>`` for every
  step, and the agent signs each step digest with its own key. A revoked,
  expired or out-of-scope certificate stops the loop fail-closed.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from .agent_identity import AgentCredential
from .providers import ModelProvider, ProviderRequest
from .utils import canonical_json, sha256_hex

if TYPE_CHECKING:  # pragma: no cover
    from .runtime import LoomVerathRuntime


PLANNER_SYSTEM_PROMPT = """You are a bounded step planner inside a governed runtime.
Return ONE JSON object only, with this schema:
{"steps":[{"request":"...","mode":"analysis|research|simulation|null","expect_status":"completed|redirected","expect_artifact":"optional artifact type"}]}
You have no authority: every step is validated, gated and executed by the runtime,
which decides on its own whether a step succeeded. Never propose memory operations,
and never propose shell, network, credential, or other external-effect actions."""

ALLOWED_STEP_MODES = {"analysis", "research", "simulation"}
ALLOWED_EXPECT_STATUS = {"completed", "redirected"}
MAX_REQUEST_CHARS = 500
MAX_ARTIFACT_CHARS = 64
MAX_GOAL_CHARS = 2000
# Hard ceilings: a caller may lower limits but never exceed these.
CEILING_STEPS = 12
CEILING_CORRECTIONS_PER_STEP = 3
CEILING_PLAN_STEPS = 8
LOOP_ACTION = "agent.loop"


def step_action(mode: str | None) -> str:
    """Certificate action a step needs: ``step.analysis``, ``step.auto`` and so on."""
    return f"step.{mode or 'auto'}"


@dataclass(frozen=True)
class LoopLimits:
    """Caller-owned bounds for one loop. Planner output cannot change them."""

    max_steps: int = 6
    max_corrections_per_step: int = 1
    max_plan_steps: int = 5

    def __post_init__(self) -> None:
        for name, value, ceiling, floor in (
            ("max_steps", self.max_steps, CEILING_STEPS, 1),
            ("max_corrections_per_step", self.max_corrections_per_step, CEILING_CORRECTIONS_PER_STEP, 0),
            ("max_plan_steps", self.max_plan_steps, CEILING_PLAN_STEPS, 1),
        ):
            if not isinstance(value, int) or isinstance(value, bool) or not floor <= value <= ceiling:
                raise ValueError(f"{name} must be an integer in [{floor}, {ceiling}]")


@dataclass(frozen=True)
class PlanStep:
    request: str
    mode: str | None = None
    expect_status: str = "completed"
    expect_artifact: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Observation:
    """Runtime-owned verdict on one executed step."""

    step_index: int
    attempt: int
    session_id: str
    status: str
    artifact_type: str | None
    mode: str
    selected_candidate_id: str | None
    met_expectation: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LoopResult:
    loop_id: str
    status: str
    goal_hash: str
    steps_executed: int
    corrections: int
    observations: list[Observation] = field(default_factory=list)
    stop_reason: str = ""
    ledger_hash: str = ""
    agent_cert_id: str | None = None

    @property
    def session_ids(self) -> list[str]:
        return [item.session_id for item in self.observations]

    def to_dict(self) -> dict[str, Any]:
        return {
            "loop_id": self.loop_id,
            "status": self.status,
            "goal_hash": self.goal_hash,
            "steps_executed": self.steps_executed,
            "corrections": self.corrections,
            "observations": [item.to_dict() for item in self.observations],
            "session_ids": self.session_ids,
            "stop_reason": self.stop_reason,
            "ledger_hash": self.ledger_hash,
            "agent_cert_id": self.agent_cert_id,
        }


class Planner(Protocol):
    name: str

    def plan(self, goal: str, limits: LoopLimits) -> tuple[list[Any], dict[str, Any]]:
        ...

    def revise(
        self,
        goal: str,
        failed: PlanStep,
        observation: Observation,
        remaining: list[PlanStep],
        limits: LoopLimits,
    ) -> tuple[list[Any], dict[str, Any]]:
        ...


_SPLIT_PATTERN = re.compile(r"\n+|;|\band then\b|\bthen\b", re.IGNORECASE)


class DeterministicPlanner:
    """Offline planner: splits a goal into clauses and downgrades on failure.

    Plan: the goal is split on newlines, semicolons and "then". Revision: a
    step that was blocked or missed its expectation is retried once as a
    read-only analysis of the same request, which is the most conservative
    admissible mode. If it already ran as analysis, no revision is offered.
    """

    name = "deterministic"

    def plan(self, goal: str, limits: LoopLimits) -> tuple[list[Any], dict[str, Any]]:
        parts = [part.strip(" ,.") for part in _SPLIT_PATTERN.split(goal)]
        steps = [{"request": part} for part in parts if part]
        return steps, {"planner": self.name, "status": "ok"}

    def revise(self, goal, failed, observation, remaining, limits):
        if failed.mode == "analysis":
            return [], {"planner": self.name, "status": "no_revision"}
        revised = {
            "request": failed.request,
            "mode": "analysis",
            "expect_status": "completed",
        }
        return [revised] + [step.to_dict() for step in remaining], {
            "planner": self.name,
            "status": "ok",
        }


def _parse_json_object(content: str) -> dict[str, Any] | None:
    value = content.strip()
    if value.startswith("```"):
        lines = value.splitlines()
        if len(lines) >= 3 and lines[-1].strip() == "```":
            value = "\n".join(lines[1:-1])
            if value.lstrip().startswith("json"):
                value = value.lstrip()[4:].lstrip()
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


class ModelPlanner:
    """Asks a model provider for steps. The model only proposes.

    Provider failures never propagate: they are recorded by exception type
    and the loop stops fail-closed. Only request and response hashes are
    returned for the ledger.
    """

    name = "model"

    def __init__(self, provider: ModelProvider, *, consent: bool = False):
        self.provider = provider
        self.consent = consent

    def _ask(self, task: str, context: tuple[dict[str, str], ...]) -> tuple[list[Any], dict[str, Any]]:
        request = ProviderRequest(task=task, context=context)
        record: dict[str, Any] = {
            "planner": self.name,
            "provider": self.provider.name,
            "external": self.provider.external,
            "model": None,
            "status": "ok",
            "error": None,
            "request_hash": sha256_hex(
                canonical_json({"task": task, "context": [dict(item) for item in context]})
            ),
            "response_hash": None,
        }
        try:
            response = self.provider.complete(request, consent=self.consent)
        except Exception as exc:  # provider boundary: never propagate, never leak text
            record["status"] = "unavailable"
            record["error"] = type(exc).__name__
            return [], record
        record["model"] = response.model
        record["response_hash"] = sha256_hex(response.content)
        payload = _parse_json_object(response.content)
        steps = payload.get("steps") if payload is not None else None
        if not isinstance(steps, list):
            record["status"] = "unparseable"
            return [], record
        return steps, record

    def plan(self, goal, limits):
        task = (
            f"Break the goal below into at most {limits.max_plan_steps} small steps for the "
            "governed runtime. Return ONE JSON object: "
            '{"steps":[{"request":"...","mode":"analysis|research|simulation|null",'
            '"expect_status":"completed|redirected","expect_artifact":"optional"}]}. '
            "You have no authority; the runtime gates every step and judges the outcome.\n"
            f"Goal: {goal[:MAX_GOAL_CHARS]}"
        )
        return self._ask(task, ())

    def revise(self, goal, failed, observation, remaining, limits):
        context: tuple[dict[str, str], ...] = (
            {"kind": "failed_step", "request": failed.request, "mode": str(failed.mode)},
            {
                "kind": "observation",
                "status": observation.status,
                "artifact_type": str(observation.artifact_type),
                "reason": observation.reason,
            },
            *(
                {"kind": "remaining_step", "request": step.request, "mode": str(step.mode)}
                for step in remaining
            ),
        )
        task = (
            "A step failed its expectation. Propose a corrected replacement for the failed "
            f"step plus the remaining steps, at most {limits.max_plan_steps} in total, in the "
            "same JSON schema. Return an empty list to give up.\n"
            f"Goal: {goal[:MAX_GOAL_CHARS]}"
        )
        return self._ask(task, context)


class GovernedAgentLoop:
    """Runs a plan → act → observe → correct episode on a governed runtime."""

    def __init__(
        self,
        runtime: "LoomVerathRuntime",
        planner: Planner | None = None,
        limits: LoopLimits | None = None,
        credential: AgentCredential | None = None,
    ):
        self.runtime = runtime
        self.planner = planner if planner is not None else DeterministicPlanner()
        self.limits = limits if limits is not None else LoopLimits()
        self.credential = credential

    # -- identity -------------------------------------------------------
    def _certify(self, loop_id: str, action: str, digest: str) -> dict[str, Any] | None:
        """Check the agent may take ``action`` and signed ``digest``; None when uncertified."""
        if self.credential is None:
            return None
        verdict = self.runtime.agent_certs.verify_action(
            self.credential.cert_id, action, digest, self.credential.sign(digest)
        )
        if not verdict["valid"]:
            self.runtime.ledger.append(
                "agent_certificate_denied",
                {"cert_id": self.credential.cert_id, "action": action, "reason": verdict["reason"]},
                session_id=loop_id,
                actor="agent_loop",
            )
        return verdict

    # -- validation -----------------------------------------------------
    def _validate_steps(self, raw: list[Any]) -> tuple[list[PlanStep], dict[str, int]]:
        accepted: list[PlanStep] = []
        rejections: dict[str, int] = {}

        def reject(reason: str) -> None:
            rejections[reason] = rejections.get(reason, 0) + 1

        for item in raw:
            if len(accepted) >= self.limits.max_plan_steps:
                reject("over_limit")
                continue
            if not isinstance(item, dict):
                reject("not_an_object")
                continue
            request = item.get("request")
            if not isinstance(request, str) or not 1 <= len(request.strip()) <= MAX_REQUEST_CHARS:
                reject("request_invalid")
                continue
            mode = item.get("mode")
            if mode in ("", "null"):
                mode = None
            if mode is not None and mode not in ALLOWED_STEP_MODES:
                reject("mode_not_allowed")
                continue
            expect_status = item.get("expect_status", "completed")
            if expect_status not in ALLOWED_EXPECT_STATUS:
                reject("expect_status_invalid")
                continue
            expect_artifact = item.get("expect_artifact")
            if expect_artifact in ("", "null"):
                expect_artifact = None
            if expect_artifact is not None and (
                not isinstance(expect_artifact, str) or len(expect_artifact) > MAX_ARTIFACT_CHARS
            ):
                reject("expect_artifact_invalid")
                continue
            # Memory is out of scope for planner-authored steps: the single-shot
            # model proposer forbids it, and so does the loop.
            if self.runtime.classifier.classify(request).concept_id == "chrysalis.memory":
                reject("memory_not_allowed")
                continue
            accepted.append(
                PlanStep(
                    request=request.strip(),
                    mode=mode,
                    expect_status=expect_status,
                    expect_artifact=expect_artifact,
                )
            )
        return accepted, rejections

    @staticmethod
    def _plan_digest(steps: list[PlanStep]) -> str:
        return sha256_hex(canonical_json([step.to_dict() for step in steps]))

    # -- observation ----------------------------------------------------
    @staticmethod
    def _observe(step: PlanStep, index: int, attempt: int, result) -> Observation:
        artifact_type = result.output.get("artifact_type")
        if result.status == "blocked":
            met, reason = False, "blocked_by_runtime"
        elif result.status != step.expect_status:
            met, reason = False, f"status_{result.status}_expected_{step.expect_status}"
        elif step.expect_artifact is not None and artifact_type != step.expect_artifact:
            met, reason = False, "artifact_type_mismatch"
        else:
            met, reason = True, "met"
        return Observation(
            step_index=index,
            attempt=attempt,
            session_id=result.session_id,
            status=result.status,
            artifact_type=artifact_type,
            mode=result.output.get("mode", ""),
            selected_candidate_id=result.selected_candidate_id,
            met_expectation=met,
            reason=reason,
        )

    # -- main loop ------------------------------------------------------
    def run(self, goal: str, *, actor: str = "founder") -> LoopResult:
        if not isinstance(goal, str) or not goal.strip():
            raise ValueError("Goal cannot be empty.")
        ledger = self.runtime.ledger
        loop_id = f"loop-{uuid.uuid4()}"
        goal_hash = sha256_hex(goal)
        cert_id = self.credential.cert_id if self.credential is not None else None
        ledger.append(
            "agent_loop_started",
            {
                "goal_hash": goal_hash,
                "goal_length": len(goal),
                "planner": self.planner.name,
                "limits": asdict(self.limits),
                "agent_cert_id": cert_id,
            },
            session_id=loop_id,
            actor=actor,
        )
        result = LoopResult(loop_id=loop_id, status="running", goal_hash=goal_hash,
                            steps_executed=0, corrections=0, agent_cert_id=cert_id)
        verdict = self._certify(loop_id, LOOP_ACTION, sha256_hex(f"{loop_id}:{goal_hash}"))
        if verdict is not None and not verdict["valid"]:
            return self._finish(result, "failed", "agent_certificate_denied")

        raw, record = self.planner.plan(goal[:MAX_GOAL_CHARS], self.limits)
        steps, rejections = self._validate_steps(raw)
        ledger.append(
            "agent_plan_proposed",
            {
                **record,
                "proposed": len(raw),
                "accepted": len(steps),
                "rejections": rejections,
                "plan_hash": self._plan_digest(steps),
            },
            session_id=loop_id,
            actor="agent_loop",
        )
        if not steps:
            return self._finish(result, "failed", "no_admissible_plan")

        index = 0
        attempt = 0
        while steps:
            if result.steps_executed >= self.limits.max_steps:
                return self._finish(result, "incomplete", "step_budget_exhausted")
            step = steps[0]
            step_hash = sha256_hex(canonical_json(step.to_dict()))
            step_digest = sha256_hex(f"{loop_id}:{index}:{attempt}:{step_hash}")
            verdict = self._certify(loop_id, step_action(step.mode), step_digest)
            if verdict is not None and not verdict["valid"]:
                return self._finish(result, "failed", "agent_certificate_denied")
            run_result = self.runtime.run(
                step.request,
                actor="agent_loop",
                requested_mode=step.mode,
                user_approved=False,
            )
            result.steps_executed += 1
            observation = self._observe(step, index, attempt, run_result)
            result.observations.append(observation)
            ledger.append(
                "agent_step_observed",
                {
                    **observation.to_dict(),
                    "step_hash": step_hash,
                    "step_digest": step_digest,
                    "agent_cert_id": cert_id,
                },
                session_id=loop_id,
                actor="agent_loop",
            )
            if observation.met_expectation:
                steps = steps[1:]
                index += 1
                attempt = 0
                continue

            if attempt >= self.limits.max_corrections_per_step:
                return self._finish(result, "failed", "correction_budget_exhausted")
            raw, record = self.planner.revise(
                goal[:MAX_GOAL_CHARS], step, observation, steps[1:], self.limits
            )
            revised, rejections = self._validate_steps(raw)
            ledger.append(
                "agent_plan_corrected",
                {
                    **record,
                    "step_index": index,
                    "attempt": attempt + 1,
                    "proposed": len(raw),
                    "accepted": len(revised),
                    "rejections": rejections,
                    "plan_hash": self._plan_digest(revised),
                },
                session_id=loop_id,
                actor="agent_loop",
            )
            if not revised:
                return self._finish(result, "failed", "no_admissible_correction")
            result.corrections += 1
            attempt += 1
            steps = revised

        return self._finish(result, "completed", "all_steps_met")

    def _finish(self, result: LoopResult, status: str, reason: str) -> LoopResult:
        result.status = status
        result.stop_reason = reason
        event = self.runtime.ledger.append(
            "agent_loop_completed",
            {
                "status": status,
                "stop_reason": reason,
                "steps_executed": result.steps_executed,
                "corrections": result.corrections,
                "session_ids": result.session_ids,
                "observations_hash": sha256_hex(
                    canonical_json([item.to_dict() for item in result.observations])
                ),
            },
            session_id=result.loop_id,
            actor="agent_loop",
        )
        result.ledger_hash = event["event_hash"]
        return result


def replay_loop(runtime: "LoomVerathRuntime", loop_id: str) -> dict[str, Any]:
    """Replay every step session of a loop and check it against the record."""
    events = runtime.ledger.events_for_session(loop_id)
    completed = next((e for e in events if e["event_type"] == "agent_loop_completed"), None)
    if completed is None:
        return {"loop_id": loop_id, "found": bool(events), "complete": False, "steps": []}
    steps = []
    for session_id in completed["payload"]["session_ids"]:
        replay = runtime.replay(session_id)
        steps.append(
            {
                "session_id": session_id,
                "deterministic": replay["deterministic"],
                "output_match": replay["output_match"],
            }
        )
    return {
        "loop_id": loop_id,
        "found": True,
        "complete": True,
        "status": completed["payload"]["status"],
        "event_sequence": [event["event_type"] for event in events],
        "ledger_chain_valid": runtime.ledger.verify()["valid"],
        "all_deterministic_steps_match": all(
            step["output_match"] for step in steps if step["deterministic"]
        ),
        "steps": steps,
    }
