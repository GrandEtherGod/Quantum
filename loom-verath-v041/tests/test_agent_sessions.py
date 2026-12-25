import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from loom_verath import LoomVerathRuntime
from loom_verath.agent_registry import RatifierKey, RegistryDenied
from loom_verath.agent_sessions import Executor, SessionManager, SessionRefused, WorkOrder, WorkRefused
from loom_verath.errors import CapabilityDenied, InvariantViolation

PLANNER = "loom.agent.planner"
BOTIS = "goetia.17.botis"      # lead
BAEL = "goetia.01.bael"        # orchestrator
SAMIGINA = "goetia.04.samigina"  # specialist
HAURES = "goetia.64.haures"    # restricted
CAPS = {BOTIS: "claim.verify", BAEL: "privacy.scan", SAMIGINA: "records.checklist", HAURES: "integrity.check"}


def accept(inputs, files):
    if inputs.get("bad"):
        raise WorkRefused("bad input")


def work(ctx, inputs):
    return {"names": list(ctx.file_names), "size": sum(len(ctx.read(name)) for name in ctx.file_names)}


def check(view):
    return [] if view.output["size"] == sum(map(len, view.files.values())) else ["size_wrong"]


class SessionCase(unittest.TestCase):
    run_with = staticmethod(work)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "work"
        self.root.mkdir()
        (self.root / "a.txt").write_text("hello", encoding="utf-8")
        self.data = Path(self.temp.name) / "data"
        self.runtime = LoomVerathRuntime(self.data, agent_registry=True)
        self.registry = self.runtime.agent_registry
        self.registry.load_catalogue()
        self.ring = RatifierKey.generate()
        self.registry.pin_ratifier(self.ring.public_key_b64)
        self.creds = {}
        self.manager = self.make_manager(self.runtime)

    def make_manager(self, runtime):
        return SessionManager(
            runtime,
            workspace=self.root,
            executors={(e, c): Executor(run=type(self).run_with, validate=accept) for e, c in CAPS.items()},
            checks={(e, c): check for e, c in CAPS.items()},
        )

    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()

    def cred(self, entry_id):
        if entry_id not in self.creds:
            self.creds[entry_id] = self.registry.ratify(entry_id, self.ring)
        return self.creds[entry_id]

    def order(self, entry_id=SAMIGINA, **changes):
        return WorkOrder(entry_id, changes.pop("capability", CAPS.get(entry_id)), **changes)

    def refused(self, gate, reason, order, cred=None):
        with self.assertRaises(SessionRefused) as caught:
            self.manager.open(order, cred or self.cred(order.entry_id))
        self.assertEqual({"gate", "reason", "limit", "in_use", "requested"}, set(caught.exception.detail))
        self.assertEqual(gate, caught.exception.detail["gate"], caught.exception)
        self.assertIn(reason, caught.exception.detail["reason"])
        return caught.exception.detail

    def execute_sql(self, sql, *args):
        self.runtime.database.connection.execute(sql, args)
        self.runtime.database.connection.commit()


class ProtocolTests(SessionCase):
    def test_a_session_runs_and_ends_with_a_revoked_certificate(self):
        result = self.manager.run(self.order(files=("a.txt",)), self.cred(SAMIGINA))
        self.assertEqual(("licensed", "verified"), (result["state"], result["verdict"]))
        self.assertEqual(5, self.manager.output(result["session_id"])["size"])
        self.assertEqual("revoked", self.runtime.agent_certs.verify(result["child_cert_id"])["reason"])
        states = [e["payload"]["to"] for e in self.runtime.ledger.events_for_session(result["session_id"])
                  if e["event_type"] == "agent_session_moved"]
        self.assertEqual(["invocation", "constraint", "task", "verification", "licensed"], states)
        self.assertTrue(self.runtime.verify()["valid"])

    def test_planner_loop_runs_as_a_governed_session(self):
        order = WorkOrder(PLANNER, "agent.loop", {"goal": "analyze the plan; analyze the risks"})
        result = self.manager.run(order, self.cred(PLANNER))
        self.assertEqual("verified", result["verdict"], result)
        self.assertEqual(2, self.manager.output(result["session_id"])["steps_executed"])

    def test_raw_inputs_and_outputs_are_not_in_the_ledger(self):
        (self.root / "s.txt").write_text("zebra-secret", encoding="utf-8")
        result = self.manager.run(self.order(files=("s.txt",), inputs={"note": "zebra-secret"}), self.cred(SAMIGINA))
        self.assertEqual("licensed", result["state"])
        for path in self.data.glob("loom_verath.sqlite3*"):
            self.assertNotIn(b"zebra-secret", path.read_bytes())

    def test_illegal_transition_halts_the_session(self):
        session = self.manager.open(self.order(), self.cred(SAMIGINA))
        with self.assertRaises(InvariantViolation):
            self.manager._move(session["session_id"], "constraint", "licensed")
        self.assertEqual("terminated", self.manager.show(session["session_id"])["state"])


class GateTests(SessionCase):
    def test_g1_identity(self):
        self.refused("G1", "proposed", self.order(BOTIS), self.cred(SAMIGINA))
        self.refused("G1", "Unknown entry", self.order("goetia.17.boti", capability="claim.verify"), self.cred(SAMIGINA))
        self.cred(BOTIS)
        self.refused("G1", "not signed", self.order(BOTIS), self.cred(SAMIGINA))

    def test_g2_office(self):
        self.refused("G2", "capability_not_in_entry", self.order(capability="claim.verify"))
        self.refused("G2", "no_executor_bound", self.order(capability="archive.summarize"))

    def test_g3_budgets_use_one_format(self):
        for _ in range(2):
            self.manager.open(self.order(), self.cred(SAMIGINA))
        detail = self.refused("G3", "worker_limit", self.order())
        self.assertEqual((2, 2, 1), (detail["limit"], detail["in_use"], detail["requested"]))
        self.refused("G3", "worker_limit", self.order(BOTIS, workers=7))
        self.cred(HAURES)
        self.manager.open(self.order(HAURES), self.cred(HAURES))
        self.assertEqual(1, self.refused("G3", "session_limit", self.order(HAURES))["limit"])

    def test_g3_two_connections_cannot_take_the_same_slot(self):
        cred = self.cred(HAURES)
        with LoomVerathRuntime(self.data, agent_registry=True) as other:
            rival = self.make_manager(other)
            original, opened = self.manager._load_files, []

            def interleave(order):
                files = original(order)
                opened.append(rival.open(self.order(HAURES), cred))
                return files

            self.manager._load_files = interleave
            self.refused("G3", "session_limit", self.order(HAURES))
            self.assertEqual(1, len(opened))

    def test_g3_lead_and_orchestrator_walk_the_whole_ledger(self):
        for entry_id in (BOTIS, BAEL, SAMIGINA):
            self.cred(entry_id)
        self.execute_sql("UPDATE ledger SET actor='mallory' WHERE seq=2")
        for entry_id in (BOTIS, BAEL):
            self.refused("G3", "ledger_integrity", self.order(entry_id))
        self.assertEqual("constraint", self.manager.open(self.order(), self.cred(SAMIGINA))["state"])

    def test_g4_scope(self):
        outside = Path(self.temp.name) / "outside.txt"
        outside.write_text("no", encoding="utf-8")
        os.symlink(outside, self.root / "link.txt")
        os.symlink(self.temp.name, self.root / "dir")
        for name in ("../outside.txt", str(outside), "link.txt", "dir/outside.txt", "missing.txt", "./a.txt", "", "."):
            with self.subTest(name=name):
                self.refused("G4", "input", self.order(files=(name,)))
        self.refused("G4", "bad input", self.order(inputs={"bad": True}))
        self.refused("G4", "lifetime", self.order(ttl_seconds=99999))
        self.refused("G4", "team fields", self.order(team_step="x"))

    def test_g4_runtime_state_is_never_in_scope(self):
        manager = SessionManager(self.runtime, workspace=self.temp.name,
                                 executors=self.manager.executors, checks=self.manager.supervisor.checks)
        with self.assertRaises(SessionRefused):
            manager.open(self.order(files=("data/keys/lineage_ed25519.pem",)), self.cred(SAMIGINA))

    def test_g5_restricted_waits_for_an_exact_one_time_ring_approval(self):
        cred = self.cred(HAURES)
        held = self.manager.run(self.order(HAURES, files=("a.txt",)), cred)
        self.assertEqual(("held", ["tier"]), (held["state"], held["holds"]))
        with self.assertRaises(RegistryDenied):
            self.manager.execute(held["session_id"], cred)
        with self.assertRaises(RegistryDenied):
            self.manager.approve(held["session_id"], RatifierKey.generate())
        signature = self.ring.sign(self.manager.approval_statement(held["session_id"]))
        self.manager.approve(held["session_id"], signature_b64=signature)
        self.assertEqual("licensed", self.manager.execute(held["session_id"], cred)["state"])
        second = self.manager.open(self.order(HAURES, files=("a.txt",)), cred)
        with self.assertRaises(RegistryDenied):
            self.manager.approve(second["session_id"], signature_b64=signature)
        self.assertEqual("refused", self.manager.reject(second["session_id"])["state"])

    def test_g5_external_work_is_held(self):
        self.manager.executors[(SAMIGINA, CAPS[SAMIGINA])] = Executor(run=work, validate=accept, external=True)
        self.assertEqual(["external"], self.manager.run(self.order(), self.cred(SAMIGINA))["holds"])

    def test_content_changed_after_approval_stops_the_session(self):
        cred = self.cred(HAURES)
        held = self.manager.open(self.order(HAURES, files=("a.txt",)), cred)
        self.manager.approve(held["session_id"], self.ring)
        (self.root / "a.txt").write_text("other", encoding="utf-8")
        with self.assertRaises(WorkRefused):
            self.manager.execute(held["session_id"], cred)
        self.assertEqual("terminated", self.manager.show(held["session_id"])["state"])

    def test_approval_row_forged_in_the_database_does_not_count(self):
        cred = self.cred(HAURES)
        held = self.manager.open(self.order(HAURES), cred)
        self.execute_sql(
            "INSERT INTO session_approvals(session_id,kind,digest,signature_b64,approved_at) VALUES (?,?,?,?,?)",
            held["session_id"], "session", held["request_hash"], "AAAA", "now")
        self.manager._move(held["session_id"], "held", "constraint")
        with self.assertRaises(RegistryDenied):
            self.manager.execute(held["session_id"], cred)


class EscapeTests(SessionCase):
    def run_with(ctx, inputs):  # noqa: N805 - plugged in as an executor
        if inputs["try"] == "file":
            ctx.read("b.txt")
        elif inputs["try"] == "action":
            ctx.authorize("model.request", "model")
        elif inputs["try"] == "key":
            ctx.loop_credential()
        elif inputs["try"] == "crash":
            raise RuntimeError("boom")
        return {"size": 0}

    def test_an_executor_cannot_leave_its_scope(self):
        for attempt, reason in (("file", "CapabilityDenied"), ("action", "CapabilityDenied"),
                                ("key", "CapabilityDenied"), ("crash", "RuntimeError")):
            with self.subTest(attempt=attempt):
                result = self.manager.run(self.order(inputs={"try": attempt}), self.cred(SAMIGINA))
                self.assertEqual(("terminated", reason), (result["state"], result["reason"]))
                self.assertFalse(self.runtime.agent_certs.verify(result["child_cert_id"])["valid"])
        self.assertTrue(self.runtime.verify()["valid"])


class RevokedMidwayTests(SessionCase):
    def run_with(ctx, inputs):  # noqa: N805
        ctx._manager.registry.suspend(ctx.entry_id, actor="founder", reason="stop")
        ctx.read("a.txt")
        return {"size": 5}

    def test_suspending_the_entry_stops_a_running_session(self):
        result = self.manager.run(self.order(files=("a.txt",)), self.cred(SAMIGINA))
        self.assertEqual("terminated", result["state"])


class RecoveryTests(SessionCase):
    def test_expired_sessions_are_swept_and_free_their_slot(self):
        session = self.manager.open(self.order(HAURES), self.cred(HAURES))
        self.execute_sql("UPDATE agent_sessions SET expires_at='2020-01-01T00:00:00.000000Z'")
        self.assertEqual("held", self.manager.open(self.order(HAURES), self.cred(HAURES))["state"])
        self.assertEqual(("terminated", "expired"),
                         tuple(self.manager.show(session["session_id"])[k] for k in ("state", "reason")))

    def test_a_crash_mid_task_leaves_nothing_live_after_reopen(self):
        script = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
from loom_verath import LoomVerathRuntime
from loom_verath.agent_registry import RatifierKey
from loom_verath.agent_sessions import *
rt = LoomVerathRuntime(sys.argv[2], agent_registry=True)
ring = RatifierKey.generate()
rt.agent_registry.load_catalogue(); rt.agent_registry.pin_ratifier(ring.public_key_b64)
key = ("goetia.04.samigina", "records.checklist")
m = SessionManager(rt, executors={key: Executor(run=lambda c, i: os._exit(9), validate=lambda i, f: None)})
m.run(WorkOrder(*key, ttl_seconds=2), rt.agent_registry.ratify(key[0], ring))
"""
        with tempfile.TemporaryDirectory() as directory:
            code = subprocess.run([sys.executable, "-c", script, str(Path(__file__).parents[1]), directory]).returncode
            self.assertEqual(9, code)
            with LoomVerathRuntime(directory, agent_registry=True) as runtime:
                import time

                time.sleep(2.1)
                manager = SessionManager(runtime)
                session = manager.list_sessions()[0]
                self.assertEqual(("terminated", "expired"), (session["state"], session["reason"]))
                self.assertFalse(runtime.agent_certs.verify(session["child_cert_id"])["valid"])
                self.assertTrue(runtime.verify()["valid"])

    def test_edited_session_rows_are_caught(self):
        result = self.manager.run(self.order(), self.cred(SAMIGINA))
        self.execute_sql("UPDATE agent_sessions SET verdict='escalated' WHERE session_id=?", result["session_id"])
        self.assertFalse(self.runtime.verify()["valid"])


if __name__ == "__main__":
    unittest.main()
