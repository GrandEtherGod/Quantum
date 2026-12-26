import contextlib
import io
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loom_verath.cli import main

BOTIS = "goetia.17.botis"
KEYS, RING = "keys on this computer", "ring in my pocket"
HAURES = "goetia.64.haures"


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.keys, self.ring = str(self.root / "agents"), str(self.root / "ring.pem")
        (self.root / "work").mkdir()
        (self.root / "work" / "r.txt").write_text("Revenue rose to 120.", encoding="utf-8")
        (self.root / "work" / "s.csv").write_text("id,expression,claimed\n1,100+20,120\n", encoding="utf-8")
        secrets = mock.patch.dict(os.environ)
        secrets.start()
        self.addCleanup(secrets.stop)
        self.call("ring-init", "--key-out", self.ring)

    def tearDown(self):
        self.temp.cleanup()

    def call(self, *args, code=0, **secrets):
        os.environ.update({"LOOM_VERATH_PASSPHRASE": KEYS, "LOOM_VERATH_RING_PASSPHRASE": RING, **secrets})
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(code, main(["--data-dir", str(self.root / "data"), *args]), out.getvalue())
        return json.loads(out.getvalue())

    def edit(self, sql):
        database = next(path for path in (self.root / "data").iterdir() if path.suffix in {".db", ".sqlite", ".sqlite3"})
        with contextlib.closing(sqlite3.connect(database)) as connection, connection:
            self.assertEqual(1, connection.execute(sql).rowcount)

    def work(self):
        return "--key-dir", self.keys, "--workspace", str(self.root / "work")

    def ratify(self, *entries):
        return self.call("registry", "ratify", *entries, "--ring", self.ring, "--key-dir", self.keys)

    def test_first_run_to_verified_result(self):
        entries = self.call("registry", "list")
        self.assertEqual((73, {"proposed"}), (len(entries), {item["status"] for item in entries}))
        self.assertTrue(all(item["working_jobs"] for item in entries))
        self.ratify(BOTIS)
        result = self.call("session", "run", BOTIS, "claim.verify", "--input", '{"quotation": "Revenue rose"}', "--file", "r.txt", *self.work())
        self.assertEqual(("verified", True), (result["verdict"], result["output"]["found"]))
        report = self.call("verify")
        self.assertTrue(report["valid"] and report["agent_overlay"]["attached"])

    def test_held_session_is_approved_then_resumed(self):
        self.ratify("goetia.72.andromalius", HAURES)
        package = self.call("session", "run", "goetia.72.andromalius", "evidence.package", "--file", "r.txt", *self.work())
        (self.root / "work" / "m.json").write_text(json.dumps(package["output"]), encoding="utf-8")
        held = self.call("session", "run", HAURES, "integrity.check", "--input", '{"manifest": "m.json"}',
                         "--file", "r.txt", "--file", "m.json", *self.work())
        self.assertEqual("held", held["state"])
        self.call("session", "approve", held["session_id"], "--ring", self.ring)
        self.assertTrue(self.call("session", "resume", held["session_id"], *self.work())["output"]["all_unchanged"])
        self.assertEqual(2, len(self.call("session", "list")))

    def test_errors_are_json_and_exit_2(self):
        self.assertEqual("RegistryDenied", self.call("registry", "show", "goetia.17.boti", code=2)["error"])
        self.assertIn("Ratify it first", self.call("session", "run", BOTIS, "claim.verify", *self.work(), code=2)["message"])
        self.assertIn("already pinned", self.call("ring-init", "--key-out", str(self.root / "two.pem"), code=2)["message"])
        self.assertFalse((self.root / "two.pem").exists())
        self.assertIn("outside", self.call("ring-init", "--key-out", str(self.root / "data" / "x.pem"), code=2)["message"])

    def test_verify_exits_4_when_the_record_was_changed(self):
        self.assertTrue(self.call("verify")["valid"])
        self.edit("UPDATE ledger SET actor='someone else' WHERE seq=3")
        report = self.call("verify", code=4)
        self.assertEqual((False, 3), (report["valid"], report["ledger"]["failed_seq"]))

    def test_registry_replay_exits_4_when_an_entry_was_changed(self):
        self.assertTrue(self.call("registry", "replay")["valid"])
        self.edit(f"UPDATE agent_registry_entries SET status='active' WHERE entry_id='{BOTIS}'")
        self.assertIn(BOTIS, self.call("registry", "replay", code=4)["problems"][0])

    def test_agent_cert_verify_exits_4_when_not_valid(self):
        cert = self.call("agent-cert", "issue", "worker", "--action", "step.analysis", "--key-out", str(self.root / "w.pem"))["certificate"]["cert_id"]
        self.assertTrue(self.call("agent-cert", "verify", cert, "--action", "step.analysis")["valid"])
        self.assertFalse(self.call("agent-cert", "verify", cert, "--action", "step.build", code=4)["valid"])
        self.call("agent-cert", "revoke", cert, "--reason", "test")
        self.assertEqual("revoked", self.call("agent-cert", "verify", cert, code=4)["reason"])

    def test_replay_exits_4_on_a_mismatch_or_a_broken_ledger(self):
        session = self.call("run", "analyze the state", "--mode", "analysis")["session_id"]
        report = self.call("replay", session)
        self.assertEqual((True, True), (report["output_match"], report["ledger_chain_valid"]))
        for change, code in (({"output_match": False}, 4), ({"output_match": None, "deterministic": False}, 0)):
            with self.subTest(change), mock.patch("loom_verath.cli.LoomVerathRuntime.replay", return_value={**report, **change}):
                self.call("replay", session, code=code)
        self.edit("UPDATE ledger SET actor='someone else' WHERE seq=3")
        self.assertFalse(self.call("replay", session, code=4)["ledger_chain_valid"])

    def test_replay_loop_exits_4_on_a_problem_and_2_when_it_cannot_replay(self):
        loop = self.call("agent", "analyze the state; summarize the ledger")["loop_id"]
        report = self.call("replay-loop", loop)
        self.assertEqual((True, True), (report["all_deterministic_steps_match"], report["ledger_chain_valid"]))
        with mock.patch("loom_verath.agent_loop.replay_loop", return_value={**report, "all_deterministic_steps_match": False}):
            self.call("replay-loop", loop, code=4)
        with mock.patch("loom_verath.agent_loop.replay_loop", return_value={"loop_id": loop, "found": True, "complete": False, "steps": []}):
            self.call("replay-loop", loop, code=2)
        self.assertFalse(self.call("replay-loop", "no-such-loop", code=2)["found"])
        self.edit("UPDATE ledger SET actor='someone else' WHERE seq=3")
        self.assertFalse(self.call("replay-loop", loop, code=4)["ledger_chain_valid"])

    def test_team_run(self):
        self.ratify("goetia.20.purson", BOTIS, "goetia.32.asmoday", "goetia.72.andromalius")
        plan = {"name": "Due diligence", "steps": [
            {"id": "quotes", "entry_id": BOTIS, "capability": "claim.verify", "inputs": {"quotation": "Revenue rose"}, "files": ["r.txt"]},
            {"id": "sums", "entry_id": "goetia.32.asmoday", "capability": "math.verify", "files": ["s.csv"], "after": ["quotes"]},
            {"id": "package", "entry_id": "goetia.72.andromalius", "capability": "evidence.package", "files": ["r.txt", "s.csv"],
             "uses": ["quotes", "sums"]}]}
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan), encoding="utf-8")
        self.assertEqual(3, len(self.call("team", "check", str(path))["order"]))
        result = self.call("team", "run", "goetia.20.purson", str(path), "--ring", self.ring, *self.work())
        self.assertEqual("verified", result["session"]["verdict"])
        self.assertEqual(3, len(self.call("team", "show", result["session"]["session_id"])["workers"]))
        self.assertTrue(self.call("verify")["valid"])


if __name__ == "__main__":
    unittest.main()
