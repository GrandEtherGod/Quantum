import contextlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from loom_verath.cli import main

BOTIS = "goetia.17.botis"
HAURES = "goetia.64.haures"


class AgentCliTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.keys, self.ring = str(self.root / "agents"), str(self.root / "ring.pem")
        (self.root / "work").mkdir()
        (self.root / "work" / "r.txt").write_text("Revenue rose to 120.", encoding="utf-8")
        (self.root / "work" / "s.csv").write_text("id,expression,claimed\n1,100+20,120\n", encoding="utf-8")
        self.call("ring-init", "--key-out", self.ring)

    def tearDown(self):
        self.temp.cleanup()

    def call(self, *args, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(code, main(["--data-dir", str(self.root / "data"), *args]), out.getvalue())
        return json.loads(out.getvalue())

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
        database = next(path for path in (self.root / "data").iterdir() if path.suffix in {".db", ".sqlite", ".sqlite3"})
        with contextlib.closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("UPDATE ledger SET actor='someone else' WHERE seq=3")
        report = self.call("verify", code=4)
        self.assertEqual((False, 3), (report["valid"], report["ledger"]["failed_seq"]))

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
