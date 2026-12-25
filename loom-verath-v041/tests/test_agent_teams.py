import json
import unittest

from loom_verath import LoomVerathRuntime
from loom_verath.agent_checks import offline_checks
from loom_verath.agent_drafts import draft_checks, draft_executors
from loom_verath.agent_executors import offline_executors
from loom_verath.agent_registry import RatifierKey, RegistryDenied
from loom_verath.agent_sessions import Executor, SessionManager, SessionRefused, WorkOrder, WorkRefused
from loom_verath.agent_teams import TEAM_LEADS, TeamRunner, enable_teams
from loom_verath.providers import DeterministicProvider
from tests.test_agent_executors import AgentCase as _AgentCase

PURSON = "goetia.20.purson"
BOTIS = ("goetia.17.botis", "claim.verify")
MATHS = ("goetia.32.asmoday", "math.verify")
PACK = ("goetia.72.andromalius", "evidence.package")
PHENEX = ("goetia.37.phenex", "text.draft")
HAURES = ("goetia.64.haures", "integrity.check")


def step(name, key, **more):
    return {"id": name, "entry_id": key[0], "capability": key[1], **more}


class TeamTests(_AgentCase):
    def setUp(self):
        super().setUp()
        (self.root / "report.txt").write_text("Revenue rose to 120.", encoding="utf-8")
        (self.root / "sums.csv").write_text("id,expression,claimed\n1,100+20,120\n", encoding="utf-8")
        provider = DeterministicProvider({"draft": "Hello.", "assumptions": [], "needs_review": ["All of it."]})
        self.manager = SessionManager(
            self.runtime, workspace=self.root, teams_enabled=True,
            executors={**offline_executors(), **draft_executors(self.runtime, lambda text: provider)},
            checks={**offline_checks(), **draft_checks()})

    def plan(self, *steps):
        return {"name": "Due diligence", "steps": list(steps) or [
            step("quotes", BOTIS, inputs={"quotation": "Revenue rose"}, files=["report.txt"]),
            step("sums", MATHS, files=["sums.csv"], after=["quotes"]),
            step("package", PACK, files=["report.txt", "sums.csv"], uses=["quotes", "sums"])]}

    def runner(self, plan, lead=PURSON, workers=None):
        entries = {lead, *(item["entry_id"] for item in plan["steps"])} if workers is None else workers
        return TeamRunner(self.manager, {entry_id: self.cred(entry_id) for entry_id in entries})

    def approved(self, plan, lead=PURSON):
        runner = self.runner(plan, lead)
        self.manager.approve(runner.open(lead, plan)["session_id"], self.ring)
        return runner

    def no_live_certificates(self):
        for session in self.manager.list_sessions():
            self.assertIn(session["state"], ("licensed", "terminated", "refused"))
            if session["child_cert_id"]:
                self.assertFalse(self.runtime.agent_certs.verify(session["child_cert_id"])["valid"])
        report = self.runtime.verify()
        self.assertTrue(report["valid"], report["agent_overlay"])

    def refused(self, plan, text, lead=PURSON):
        with self.assertRaises(SessionRefused) as caught:
            self.runner(plan, lead, {lead}).open(lead, plan)
        self.assertIn(text, caught.exception.detail["reason"])

    def test_the_purson_team_works_end_to_end(self):
        result = self.approved(self.plan()).advance(self.ring)
        self.assertEqual(("done", "verified"), (result["status"], result["session"]["verdict"]))
        package = self.manager.output(result["steps"]["package"]["session_id"])
        self.assertEqual(["report.txt", "step:quotes", "step:sums", "sums.csv"], [item["name"] for item in package["files"]])
        self.assertEqual(3, len(self.manager.output(result["session"]["session_id"])["steps"]))
        self.no_live_certificates()

    def test_every_lead_can_lead(self):
        self.assertEqual({item["entry_id"] for item in self.registry.list_entries() if item["entry"]["tier"] == "orchestrator"}, set(TEAM_LEADS))
        for lead in TEAM_LEADS:
            with self.subTest(lead=lead):
                self.assertIn(TEAM_LEADS[lead], self.registry.get(lead)["entry"]["capabilities"])
                self.assertEqual("verified", self.approved(self.plan(), lead).advance(self.ring)["session"]["verdict"])

    def test_teams_are_off_by_default(self):
        manager = SessionManager(self.runtime, executors={(PURSON, "diligence.lead"): Executor(None, lambda i, f: None, kind="team")})
        with self.assertRaises(ValueError):
            enable_teams(manager)
        with self.assertRaises(SessionRefused) as caught:
            manager.open(WorkOrder(PURSON, "diligence.lead", {"plan": self.plan()}), self.cred(PURSON))
        self.assertEqual("teams_disabled", caught.exception.detail["reason"])

    def test_nothing_runs_before_the_ring_signs(self):
        runner = self.runner(self.plan())
        held = runner.open(PURSON, self.plan())
        self.assertEqual(("held", 3), (held["state"], held["workers"]))
        with self.assertRaises(RegistryDenied):
            runner.advance()
        self.assertEqual(1, len(self.manager.list_sessions()))

    def test_bad_plans_are_refused(self):
        a = step("a", BOTIS, inputs={"quotation": "x"}, files=["report.txt"])
        self.refused(self.plan({**a, "after": ["b"]}, step("b", MATHS, files=["sums.csv"], uses=["a"])), "circle")
        self.refused(self.plan({**a, "after": ["zz"]}), "not in the plan")
        self.refused(self.plan(a, a), "different")
        self.refused(self.plan(step("a", ("goetia.17.botis", "math.verify"))), "cannot do that job")
        self.refused(self.plan(step("a", ("goetia.36.stolas", "botany.identify"))), "cannot do that job")
        self.refused(self.plan(step("a", ("goetia.99.nobody", "x"))), "unknown agent")
        self.refused(self.plan(step("a", ("goetia.09.paimon", "research.orchestrate"))), "cannot lead")
        self.refused(self.plan(*(step(f"s{n}", MATHS, files=["sums.csv"]) for n in range(13))), "1 to 12")
        self.refused({"name": "x", "steps": [], "note": "y"}, "name and steps")
        self.refused(self.plan({**a, "files": ["../x"]}), "inside the workspace")

    def test_a_worker_cannot_open_a_team_of_its_own(self):
        runner = self.approved(self.plan())
        runner._start()
        with self.assertRaises(SessionRefused) as caught:
            self.manager.open(WorkOrder("goetia.09.paimon", "research.orchestrate", {"plan": self.plan()},
                                        parent_session_id=runner.session_id), self.cred("goetia.09.paimon"))
        self.assertEqual("nested_team", caught.exception.detail["reason"])
        runner.stop()

    def test_a_changed_plan_or_file_needs_a_new_approval(self):
        other = self.plan(step("only", BOTIS, inputs={"quotation": "rose"}, files=["report.txt"]))
        first = self.runner(self.plan()).open(PURSON, self.plan())
        signature = self.ring.sign(self.manager.approval_statement(first["session_id"]))
        second = self.runner(other).open(PURSON, other)
        with self.assertRaises(RegistryDenied):
            self.manager.approve(second["session_id"], signature_b64=signature)
        for session in (first, second):
            self.manager.reject(session["session_id"])
        runner = self.approved(self.plan(step("a", PHENEX, inputs={"request": "x"}),
                                         step("b", BOTIS, inputs={"quotation": "x"}, files=["report.txt"], after=["a"])))
        waiting = runner.advance()["waiting_for"]
        self.manager.approve_output(waiting[0]["session_id"], self.ring)
        (self.root / "report.txt").write_text("changed", encoding="utf-8")
        with self.assertRaises(WorkRefused):
            runner.advance()
        self.no_live_certificates()

    def test_a_draft_waits_until_its_exact_text_is_approved(self):
        runner = self.approved(self.plan(step("draft", PHENEX, inputs={"request": "x"}), step("pack", PACK, uses=["draft"])))
        for _ in range(2):
            result = runner.advance(self.ring)  # the ring at hand does not wave a draft through
            self.assertEqual(("waiting", "output_approval"), (result["status"], result["waiting_for"][0]["for"]))
        self.manager.approve_output(result["waiting_for"][0]["session_id"], self.ring)
        result = runner.advance()
        self.assertEqual(("done", "escalated"), (result["status"], result["session"]["verdict"]))
        self.no_live_certificates()

    def test_quarantine_stops_what_depends_on_it_and_is_not_the_leads_fault(self):
        self.manager.executors[BOTIS] = Executor(lambda ctx, inputs: {"found": True, "limits": []}, lambda i, f: None)
        plan = self.plan(*self.plan()["steps"], step("other", MATHS, files=["sums.csv"]))
        result = self.approved(plan).advance(self.ring)
        self.assertEqual({"quotes": "closed", "sums": "blocked", "package": "blocked", "other": "closed"},
                         {name: item["status"] for name, item in result["steps"].items()})
        self.assertEqual("quarantined", result["session"]["verdict"])
        self.assertEqual(0, self.registry.get(PURSON)["failures"])
        self.assertEqual(1, self.registry.get(BOTIS[0])["failures"])
        self.no_live_certificates()

    def test_a_restricted_worker_still_needs_its_own_approval(self):
        plan = self.plan(step("pack", PACK, files=["report.txt"]),
                         step("check", HAURES, inputs={"manifest": "step:pack"}, files=["report.txt"], uses=["pack"]))
        runner = self.approved(plan)
        waiting = runner.advance()["waiting_for"][0]
        self.assertEqual("session_approval", waiting["for"])
        self.manager.approve(waiting["session_id"], self.ring)
        result = runner.advance()
        self.assertEqual("verified", result["session"]["verdict"])
        self.assertTrue(self.manager.output(waiting["session_id"])["all_unchanged"])

    def test_a_dormant_worker_is_refused_and_the_team_is_not_verified(self):
        runner = self.approved(self.plan())
        self.registry.suspend(MATHS[0], actor="founder", reason="holiday")
        result = runner.advance(self.ring)
        self.assertEqual("refused", result["steps"]["sums"]["status"])
        self.assertEqual("escalated", result["session"]["verdict"])
        self.no_live_certificates()

    def test_stopping_the_lead_stops_an_open_worker(self):
        plan = self.plan(step("check", HAURES, inputs={"manifest": "sums.json"}, files=["sums.json"]))
        (self.root / "sums.json").write_text(json.dumps({"files": [{"name": "a", "sha256": "0" * 64}]}), encoding="utf-8")
        runner = self.approved(plan)
        runner.advance()
        runner.stop()
        self.assertEqual({"terminated"}, {session["state"] for session in self.manager.list_sessions()})
        self.no_live_certificates()

    def test_a_crash_mid_team_stops_everything(self):
        def crash(ctx, inputs):
            raise KeyboardInterrupt

        self.manager.executors[MATHS] = Executor(crash, lambda i, f: None)
        with self.assertRaises(KeyboardInterrupt):
            self.approved(self.plan()).advance(self.ring)
        self.no_live_certificates()

    def test_an_abandoned_team_is_swept_after_reopening(self):
        runner = self.approved(self.plan(step("a", PHENEX, inputs={"request": "x"}), step("b", PACK, uses=["a"])))
        runner.advance()
        path = self.runtime.data_dir
        self.runtime.database.connection.execute("UPDATE agent_sessions SET expires_at='2020-01-01T00:00:00.000000Z' WHERE state='task'")
        self.runtime.database.connection.commit()
        self.runtime.close()
        self.runtime = LoomVerathRuntime(path, agent_registry=True)
        manager = SessionManager(self.runtime)
        self.assertEqual("expired", manager.show(runner.session_id)["reason"])
        self.assertFalse(self.runtime.agent_certs.verify(manager.show(runner.session_id)["child_cert_id"])["valid"])

    def test_the_check_catches_a_false_manifest(self):
        real = self.manager.finish

        def lie(context, inputs, files, output, **more):
            if context.entry_id == PURSON:
                output["steps"][0]["output_hash"] = "0" * 64
            return real(context, inputs, files, output, **more)

        self.manager.finish = lie
        result = self.approved(self.plan()).advance(self.ring)
        self.assertEqual(("quarantined", "manifest_differs_from_ledger"), (result["session"]["verdict"], result["session"]["reason"]))


if __name__ == "__main__":
    unittest.main()
