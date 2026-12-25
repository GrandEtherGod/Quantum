import ast
import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from loom_verath import LoomVerathRuntime
from loom_verath.agent_registry import RatifierKey, RegistryDenied, validate_entry

PLANNER = "loom.agent.planner"
BOTIS = "goetia.17.botis"
PACKAGE = Path(__file__).resolve().parents[1] / "loom_verath"


class RegistryCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = LoomVerathRuntime(self.temp.name, agent_registry=True)
        self.registry = self.runtime.agent_registry
        self.ring = RatifierKey.generate()
        self.registry.load_catalogue()
        self.registry.pin_ratifier(self.ring.public_key_b64)

    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()

    def sql(self, statement, *args):
        self.runtime.database.connection.execute(statement, args)
        self.runtime.database.connection.commit()


class CatalogueTests(RegistryCase):
    def test_all_72_load_dormant_plus_planner(self):
        entries = self.registry.list_entries()
        self.assertEqual(73, len(entries))
        self.assertEqual({"proposed"}, {item["status"] for item in entries})
        self.assertEqual(list(range(73)), [item["entry"]["number"] for item in entries])
        self.assertEqual(2729, sum(item["entry"]["legions"] for item in entries[1:]))
        self.assertEqual(0, self.registry.load_catalogue())
        for item in entries:
            with self.assertRaises(RegistryDenied):
                self.registry.active(item["entry_id"])
        self.assertTrue(self.runtime.verify()["valid"])

    def test_restricted_entries_cannot_use_a_model(self):
        entry = next(e for e in self.registry.catalogue["entries"] if e["tier"] == "restricted")
        with self.assertRaises(ValueError):
            validate_entry({**entry, "runtime_actions": ["model.request"]})

    def test_converted_permissions_are_marked_derived(self):
        for entry in self.registry.catalogue["entries"]:
            if entry["number"] >= 37:
                for capability in entry["capabilities"]:
                    self.assertIn(f"capabilities:{capability}", entry["derived"])


class NameTests(RegistryCase):
    def test_only_exact_names_match(self):
        for name in ("botis", "goetia.17.Botis", "goetia.17.boti", " goetia.17.botis", "", None):
            with self.subTest(name=name), self.assertRaises(RegistryDenied):
                self.registry.get(name)
        refused = self.runtime.database.connection.execute(
            "SELECT COUNT(*) FROM ledger WHERE event_type='registry_refused'"
        ).fetchone()[0]
        self.assertEqual(6, refused)


class RingTests(RegistryCase):
    def test_ratify_issues_a_certificate_for_exactly_the_entry(self):
        credential = self.registry.ratify(BOTIS, self.ring)
        item = self.registry.active(BOTIS)
        body = self.runtime.agent_certs.get(credential.cert_id)
        entry = item["entry"]
        self.assertEqual(sorted(entry["capabilities"] + entry["runtime_actions"]), body["actions"])
        self.assertEqual(1, body["max_path_len"])

    def test_another_key_cannot_ratify(self):
        with self.assertRaises(RegistryDenied):
            self.registry.ratify(BOTIS, RatifierKey.generate())
        self.assertEqual("proposed", self.registry.get(BOTIS)["status"])

    def test_without_a_pinned_ring_nothing_can_be_ratified(self):
        with tempfile.TemporaryDirectory() as directory:
            with LoomVerathRuntime(directory, agent_registry=True) as runtime:
                runtime.agent_registry.load_catalogue()
                with self.assertRaises(RegistryDenied):
                    runtime.agent_registry.ratify(BOTIS, self.ring)

    def test_signature_cannot_move_or_be_replayed(self):
        statement = self.registry.statement("ratify", BOTIS)
        signature = self.ring.sign(statement)
        with self.assertRaises(RegistryDenied):
            self.registry.ratify("goetia.03.vassago", signature_b64=signature)
        self.registry.ratify(BOTIS, signature_b64=signature)
        self.registry.suspend(BOTIS, actor="founder", reason="test")
        with self.assertRaises(RegistryDenied):
            self.registry.ratify(BOTIS, signature_b64=signature)
        with self.assertRaises(RegistryDenied):
            self.registry.reinstate(BOTIS, signature_b64=signature)

    def test_changing_the_ring_needs_the_old_ring(self):
        new = RatifierKey.generate()
        with self.assertRaises(RegistryDenied):
            self.registry.pin_ratifier(new.public_key_b64)
        with self.assertRaises(RegistryDenied):
            self.registry.pin_ratifier(new.public_key_b64, signed_by=new)
        self.registry.ratify(BOTIS, self.ring)
        self.registry.pin_ratifier(new.public_key_b64, signed_by=self.ring)
        with self.assertRaises(RegistryDenied):
            self.registry.ratify(PLANNER, self.ring)
        self.registry.ratify(PLANNER, new)
        self.assertTrue(self.registry.replay()["valid"])

    def test_forged_pin_event_is_refused(self):
        new = RatifierKey.generate()
        self.runtime.ledger.append("ratifier_pinned", {"public_key_b64": new.public_key_b64, "signature_b64": None})
        with self.assertRaises(RegistryDenied):
            self.registry.ratify(BOTIS, new)
        self.assertFalse(self.registry.replay()["valid"])


class LifecycleTests(RegistryCase):
    def test_suspend_and_strike_revoke_the_certificate(self):
        credential = self.registry.ratify(BOTIS, self.ring)
        self.registry.suspend(BOTIS, actor="founder", reason="test")
        self.assertEqual("revoked", self.runtime.agent_certs.verify(credential.cert_id)["reason"])
        credential = self.registry.reinstate(BOTIS, self.ring)
        self.registry.strike(BOTIS, self.ring)
        self.assertEqual("revoked", self.runtime.agent_certs.verify(credential.cert_id)["reason"])
        for operation in (self.registry.ratify, self.registry.reinstate, self.registry.strike):
            with self.assertRaises(RegistryDenied):
                operation(BOTIS, self.ring)
        self.assertTrue(self.registry.replay()["valid"])

    def test_supersede_keeps_the_old_revision_and_starts_dormant(self):
        credential = self.registry.ratify(BOTIS, self.ring)
        entry = copy.deepcopy(self.registry.get(BOTIS)["entry"])
        entry["capabilities"] = ["claim.verify"]
        with self.assertRaises(RegistryDenied):
            self.registry.supersede(BOTIS, entry, RatifierKey.generate())
        new = self.registry.supersede(BOTIS, entry, self.ring)
        self.assertEqual((2, "proposed"), (new["revision"], new["status"]))
        self.assertFalse(self.runtime.agent_certs.verify(credential.cert_id)["valid"])
        rows = self.runtime.database.connection.execute(
            "SELECT status FROM agent_registry_entries WHERE entry_id=? ORDER BY revision", (BOTIS,)
        ).fetchall()
        self.assertEqual(["superseded", "proposed"], [row[0] for row in rows])
        self.registry.ratify(BOTIS, self.ring)
        self.assertEqual(["goetia.17.botis"], self.registry.find_by_capability("claim.verify"))
        self.assertTrue(self.registry.replay()["valid"])

    def test_failures_tighten_then_suspend(self):
        self.registry.ratify(BOTIS, self.ring)
        seen = [self.registry.limits(self.registry.get(BOTIS))]
        for index in range(3):
            self.registry.record_failure(BOTIS, session_id=f"s{index}")
            seen.append(self.registry.limits(self.registry.get(BOTIS)))
        self.assertEqual([(4, 6), (2, 3), (1, 3), (1, 3)], [(x["sessions"], x["workers"]) for x in seen])
        self.assertEqual("suspended", self.registry.get(BOTIS)["status"])
        self.registry.reinstate(BOTIS, self.ring)
        self.assertEqual(0, self.registry.active(BOTIS)["failures"])

    def test_supervision_cycles_and_strangers_are_refused(self):
        base = self.registry.get(BOTIS)["entry"]
        a = {**base, "entry_id": "x.a", "supervisors": ["x.b"]}
        b = {**base, "entry_id": "x.b", "supervisors": ["x.a"]}
        for batch in ([a, b], [{**a, "supervisors": ["x.a"]}], [{**a, "supervisors": ["nobody"]}]):
            with self.assertRaises(RegistryDenied):
                self.registry.propose_many(batch)

    def test_an_agent_with_an_inactive_supervisor_cannot_act(self):
        base = self.registry.get(BOTIS)["entry"]
        self.registry.propose({**base, "entry_id": "x.worker", "supervisors": [BOTIS]})
        self.registry.ratify("x.worker", self.ring)
        with self.assertRaises(RegistryDenied):
            self.registry.active("x.worker")
        self.registry.ratify(BOTIS, self.ring)
        self.registry.active("x.worker")


class TamperTests(RegistryCase):
    def test_edited_rows_are_caught(self):
        self.registry.ratify(BOTIS, self.ring)
        entry = self.registry.get(BOTIS)["entry"]
        edits = (
            ("status", "active", PLANNER),
            ("failures", -5, BOTIS),
            ("entry_json", json.dumps({**entry, "capabilities": ["everything"]}), BOTIS),
        )
        for column, value, target in edits:
            with self.subTest(column=column):
                old = self.runtime.database.connection.execute(
                    f"SELECT {column} FROM agent_registry_entries WHERE entry_id=?", (target,)
                ).fetchone()[0]
                self.sql(f"UPDATE agent_registry_entries SET {column}=? WHERE entry_id=?", value, target)
                with self.assertRaises(RegistryDenied):
                    self.registry.active(target)
                self.assertFalse(self.runtime.verify()["valid"])
                self.sql(f"UPDATE agent_registry_entries SET {column}=? WHERE entry_id=?", old, target)
        self.assertTrue(self.runtime.verify()["valid"])

    def test_an_unsigned_event_cannot_add_authority(self):
        item = self.registry.get(BOTIS)
        self.runtime.ledger.append(
            "registry_suspended",
            {**{k: item[k] for k in ("entry_id", "revision", "entry_hash", "failures")},
             "counter": 1, "status": "active", "cert_id": None},
            session_id=f"registry:{BOTIS}",
        )
        self.assertFalse(self.registry.replay()["valid"])

    def test_a_deleted_row_is_caught(self):
        self.sql("DELETE FROM agent_registry_entries WHERE entry_id=?", BOTIS)
        self.assertFalse(self.registry.replay()["valid"])


class OverlayTests(unittest.TestCase):
    OVERLAY = {"agent_registry", "agent_sessions", "supervision", "agent_jobs", "agent_executors", "agent_checks",
               "agent_drafts", "agent_teams", "agent_cli"}

    def test_core_modules_do_not_import_the_overlay_at_load(self):
        for path in PACKAGE.glob("*.py"):
            if path.stem in self.OVERLAY:
                continue
            for node in ast.parse(path.read_text(encoding="utf-8")).body:
                if isinstance(node, ast.ImportFrom):
                    self.assertNotIn(node.module, self.OVERLAY, path.name)

    def test_runtime_works_with_the_overlay_detached(self):
        with tempfile.TemporaryDirectory() as directory:
            with LoomVerathRuntime(directory, agent_registry=True) as runtime:
                runtime.agent_registry.load_catalogue()
            with LoomVerathRuntime(directory) as runtime:
                self.assertEqual("completed", runtime.run("analyze the plan").status)
                report = runtime.verify()
                self.assertTrue(report["valid"])
                self.assertEqual(73, report["agent_overlay"]["entries_not_checked"])

    def test_schema_5_database_upgrades(self):
        with tempfile.TemporaryDirectory() as directory:
            with LoomVerathRuntime(directory) as runtime:
                runtime.run("analyze the plan")
                session = runtime.ledger.all_events()[-1]["session_id"]
                runtime.agent_certs.issue(agent_id="old", actions=["agent.loop"])
            path = Path(directory) / "loom_verath.sqlite3"
            connection = sqlite3.connect(path)
            for table in ("agent_registry_entries", "agent_sessions", "session_approvals", "session_quarantine"):
                connection.execute(f"DROP TABLE {table}")
            connection.execute("DELETE FROM schema_migrations WHERE version=6")
            connection.execute("PRAGMA user_version=5")
            connection.commit()
            connection.close()
            with LoomVerathRuntime(directory, agent_registry=True) as runtime:
                self.assertEqual(73, runtime.agent_registry.load_catalogue())
                self.assertTrue(runtime.verify()["valid"])
                self.assertIsNotNone(session)


if __name__ == "__main__":
    unittest.main()
