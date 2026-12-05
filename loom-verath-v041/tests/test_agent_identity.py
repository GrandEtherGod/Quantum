import json
import os
import stat
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from loom_verath import LoomVerathRuntime
from loom_verath.agent_identity import AgentCertificateDenied, AgentCredential
from loom_verath.agent_loop import GovernedAgentLoop, step_action
from loom_verath.cli import main as cli_main

LOOP_ACTIONS = ["agent.loop", "step.auto", "step.analysis"]


class AgentIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.runtime = LoomVerathRuntime(self.temp.name)
        self.ca = self.runtime.agent_certs

    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()

    def events(self, event_type):
        rows = self.runtime.database.connection.execute(
            "SELECT payload_json FROM ledger WHERE event_type=? ORDER BY seq", (event_type,)
        ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    # -- issuance -------------------------------------------------------
    def test_root_certificate_verifies_against_pinned_kernel_key(self):
        cred = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS)
        verdict = self.ca.verify(cred.cert_id, action="step.auto")
        self.assertTrue(verdict["valid"], verdict)
        self.assertEqual("planner", verdict["agent_id"])
        self.assertEqual([cred.cert_id], verdict["chain"])
        self.assertEqual(1, len(self.events("agent_certificate_issued")))
        self.assertTrue(self.runtime.verify()["valid"])

    def test_private_key_is_never_stored(self):
        cred = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS)
        pem = cred.private_key_pem()
        db_bytes = Path(self.temp.name, "loom_verath.sqlite3").read_bytes()
        self.assertNotIn(pem, db_bytes)
        for row in self.runtime.database.connection.execute("SELECT payload_json FROM ledger"):
            self.assertNotIn("PRIVATE", row["payload_json"])

    def test_action_outside_certificate_is_denied(self):
        cred = self.ca.issue(agent_id="planner", actions=["step.analysis"])
        verdict = self.ca.verify(cred.cert_id, action="step.simulation")
        self.assertEqual("action_not_allowed", verdict["reason"])
        with self.assertRaises(AgentCertificateDenied):
            self.ca.authorize(cred.cert_id, "step.simulation")
        self.assertEqual("action_not_allowed", self.events("agent_certificate_denied")[0]["reason"])

    def test_wide_scope_requires_human_approval(self):
        with self.assertRaises(AgentCertificateDenied):
            self.ca.issue(agent_id="swarm", actions=["step.auto"], scope="cohort")
        cred = self.ca.issue(agent_id="swarm", actions=["step.auto"], scope="cohort", human_approved=True)
        self.assertEqual("cohort", self.ca.verify(cred.cert_id)["scope"])

    def test_invalid_issue_arguments_are_rejected(self):
        for kwargs in (
            {"agent_id": "bad id!", "actions": ["x"]},
            {"agent_id": "a", "actions": []},
            {"agent_id": "a", "actions": ["*"]},
            {"agent_id": "a", "actions": ["x"], "ttl_seconds": 0},
            {"agent_id": "a", "actions": ["x"], "max_path_len": 9},
            {"agent_id": "a", "actions": ["x"], "scope": "galaxy"},
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.ca.issue(**kwargs)

    def test_expired_and_not_yet_valid(self):
        cred = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS, ttl_seconds=60)
        later = datetime.now(UTC) + timedelta(seconds=120)
        self.assertEqual("expired", self.ca.verify(cred.cert_id, at=later)["reason"])
        earlier = datetime.now(UTC) - timedelta(seconds=120)
        self.assertEqual("not_yet_valid", self.ca.verify(cred.cert_id, at=earlier)["reason"])

    def test_unknown_certificate(self):
        self.assertEqual("unknown_certificate", self.ca.verify("agc-nope")["reason"])

    # -- delegation -----------------------------------------------------
    def test_delegation_narrows_and_chains(self):
        root = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS, max_path_len=1)
        child = self.ca.delegate(root, agent_id="worker", actions=["step.analysis"])
        verdict = self.ca.verify(child.cert_id, action="step.analysis")
        self.assertTrue(verdict["valid"], verdict)
        self.assertEqual([child.cert_id, root.cert_id], verdict["chain"])
        self.assertEqual("action_not_allowed", self.ca.verify(child.cert_id, action="step.auto")["reason"])
        self.assertEqual(1, len(self.events("agent_certificate_delegated")))

    def test_delegation_cannot_widen(self):
        root = self.ca.issue(agent_id="planner", actions=["step.analysis"], max_path_len=1)
        no_delegate = self.ca.issue(agent_id="leaf", actions=["step.analysis"])
        with self.assertRaises(AgentCertificateDenied):
            self.ca.delegate(no_delegate, agent_id="w", actions=["step.analysis"])
        with self.assertRaises(AgentCertificateDenied):
            self.ca.delegate(root, agent_id="w", actions=["step.simulation"])
        with self.assertRaises(AgentCertificateDenied):
            self.ca.delegate(root, agent_id="w", actions=["step.analysis"], scope="species")
        with self.assertRaises(AgentCertificateDenied):
            self.ca.delegate(root, agent_id="w", actions=["step.analysis"], max_path_len=1)

    def test_delegation_requires_parent_key(self):
        root = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS, max_path_len=1)
        other = self.ca.issue(agent_id="other", actions=LOOP_ACTIONS, max_path_len=1)
        forged = AgentCredential(root.cert_id, "planner", other.private_key)
        with self.assertRaises(AgentCertificateDenied):
            self.ca.delegate(forged, agent_id="w", actions=["step.analysis"])

    def test_child_expiry_capped_at_parent(self):
        root = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS, ttl_seconds=60, max_path_len=1)
        child = self.ca.delegate(root, agent_id="w", actions=["step.analysis"], ttl_seconds=86400)
        self.assertEqual(self.ca.get(root.cert_id)["not_after"], self.ca.get(child.cert_id)["not_after"])

    def test_revoking_parent_invalidates_children(self):
        root = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS, max_path_len=2)
        child = self.ca.delegate(root, agent_id="w", actions=["step.analysis"], max_path_len=1)
        grandchild = self.ca.delegate(child, agent_id="g", actions=["step.analysis"])
        self.assertTrue(self.ca.revoke(root.cert_id, actor="founder", reason="rotation"))
        self.assertEqual("revoked", self.ca.verify(root.cert_id)["reason"])
        self.assertEqual("ancestor_revoked", self.ca.verify(grandchild.cert_id)["reason"])
        self.assertFalse(self.ca.revoke("agc-nope", actor="founder", reason="x"))
        self.assertEqual(1, len(self.events("agent_certificate_revoked")))

    # -- tampering ------------------------------------------------------
    def tamper(self, cert_id, **changes):
        conn = self.runtime.database.connection
        row = conn.execute("SELECT body_json FROM agent_certificates WHERE cert_id=?", (cert_id,)).fetchone()
        body = json.loads(row["body_json"])
        body.update(changes)
        conn.execute(
            "UPDATE agent_certificates SET body_json=? WHERE cert_id=?",
            (json.dumps(body, sort_keys=True, separators=(",", ":")), cert_id),
        )
        conn.commit()

    def test_tampered_body_fails_verification(self):
        cred = self.ca.issue(agent_id="planner", actions=["step.analysis"])
        self.tamper(cred.cert_id, actions=["step.analysis", "step.simulation"])
        self.assertEqual("hash_mismatch", self.ca.verify(cred.cert_id)["reason"])
        self.assertFalse(self.runtime.verify()["valid"])

    def test_rehashed_forgery_fails_signature(self):
        cred = self.ca.issue(agent_id="planner", actions=["step.analysis"])
        self.tamper(cred.cert_id, scope="species")
        conn = self.runtime.database.connection
        body = conn.execute("SELECT body_json FROM agent_certificates WHERE cert_id=?", (cred.cert_id,)).fetchone()[0]
        from loom_verath.utils import canonical_json, sha256_hex

        conn.execute(
            "UPDATE agent_certificates SET cert_hash=? WHERE cert_id=?",
            (sha256_hex(canonical_json(json.loads(body))), cred.cert_id),
        )
        conn.commit()
        self.assertEqual("signature_invalid", self.ca.verify(cred.cert_id)["reason"])

    def test_self_signed_root_is_untrusted(self):
        # A forger with DB write access self-signs a root with their own key.
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        from loom_verath.agent_identity import _raw_public
        from loom_verath.utils import canonical_json, sha256_hex

        forger = Ed25519PrivateKey.generate()
        cred = self.ca.issue(agent_id="planner", actions=["step.analysis"])
        body = dict(self.ca.get(cred.cert_id))
        for key in ("cert_hash", "revoked_at", "revocation_reason"):
            body.pop(key)
        body["issuer_public_key_b64"] = _raw_public(forger.public_key())
        body["subject_public_key_b64"] = _raw_public(forger.public_key())
        cert_hash = sha256_hex(canonical_json(body))
        import base64

        conn = self.runtime.database.connection
        conn.execute(
            "UPDATE agent_certificates SET body_json=?, cert_hash=?, signature_b64=? WHERE cert_id=?",
            (
                canonical_json(body),
                cert_hash,
                base64.b64encode(forger.sign(cert_hash.encode())).decode(),
                cred.cert_id,
            ),
        )
        conn.commit()
        self.assertEqual("untrusted_root", self.ca.verify(cred.cert_id)["reason"])
        self.assertFalse(self.runtime.verify()["agent_certificates"]["valid"])

    def test_action_signature_must_come_from_certificate_key(self):
        cred = self.ca.issue(agent_id="planner", actions=["step.analysis"])
        other = self.ca.issue(agent_id="other", actions=["step.analysis"])
        digest = "ab" * 32
        self.assertTrue(self.ca.verify_action(cred.cert_id, "step.analysis", digest, cred.sign(digest))["valid"])
        verdict = self.ca.verify_action(cred.cert_id, "step.analysis", digest, other.sign(digest))
        self.assertEqual("action_signature_invalid", verdict["reason"])

    # -- agent loop -----------------------------------------------------
    def test_certified_loop_records_cert_on_every_step(self):
        cred = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS)
        result = GovernedAgentLoop(self.runtime, credential=cred).run(
            "summarize the ledger; analyze the state"
        )
        self.assertEqual("completed", result.status)
        self.assertEqual(cred.cert_id, result.agent_cert_id)
        steps = self.runtime.ledger.events_for_session(result.loop_id)
        observed = [e for e in steps if e["event_type"] == "agent_step_observed"]
        self.assertEqual(2, len(observed))
        self.assertTrue(all(e["payload"]["agent_cert_id"] == cred.cert_id for e in observed))

    def test_loop_without_loop_action_is_denied(self):
        cred = self.ca.issue(agent_id="planner", actions=["step.auto"])
        result = GovernedAgentLoop(self.runtime, credential=cred).run("summarize the ledger")
        self.assertEqual(("failed", "agent_certificate_denied"), (result.status, result.stop_reason))
        self.assertEqual(0, result.steps_executed)

    def test_loop_step_mode_outside_certificate_is_denied(self):
        from loom_verath.agent_loop import DeterministicPlanner

        class SimPlanner(DeterministicPlanner):
            def plan(self, goal, limits):
                return [{"request": goal, "mode": "simulation"}], {"planner": "sim", "status": "ok"}

        cred = self.ca.issue(agent_id="planner", actions=["agent.loop", "step.analysis"])
        result = GovernedAgentLoop(self.runtime, planner=SimPlanner(), credential=cred).run("simulate it")
        self.assertEqual("agent_certificate_denied", result.stop_reason)
        self.assertEqual(0, result.steps_executed)
        self.assertEqual(step_action("simulation"), self.events("agent_certificate_denied")[0]["action"])

    def test_revoked_certificate_stops_loop(self):
        cred = self.ca.issue(agent_id="planner", actions=LOOP_ACTIONS)
        self.ca.revoke(cred.cert_id, actor="founder", reason="compromised")
        result = GovernedAgentLoop(self.runtime, credential=cred).run("summarize the ledger")
        self.assertEqual("agent_certificate_denied", result.stop_reason)

    def test_uncertified_loop_still_runs(self):
        result = GovernedAgentLoop(self.runtime).run("summarize the ledger")
        self.assertEqual("completed", result.status)
        self.assertIsNone(result.agent_cert_id)


class AgentCertCliTests(unittest.TestCase):
    def test_issue_loop_revoke_via_cli(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as temp:
            data = os.path.join(temp, "rt")
            key = os.path.join(temp, "planner.pem")

            def run(*argv):
                buffer = io.StringIO()
                with contextlib.redirect_stdout(buffer):
                    code = cli_main(["--data-dir", data, *argv])
                return code, json.loads(buffer.getvalue())

            code, issued = run("agent-cert", "issue", "planner", "--action", "agent.loop",
                               "--action", "step.auto", "--action", "step.analysis", "--key-out", key)
            self.assertEqual(0, code)
            self.assertEqual(0o600, stat.S_IMODE(os.stat(key).st_mode))
            cert_id = issued["certificate"]["cert_id"]
            code, _ = run("agent-cert", "issue", "x", "--action", "a", "--key-out", key)
            self.assertEqual(2, code)
            code, loop = run("agent", "--cert", cert_id, "--key", key, "summarize the ledger")
            self.assertEqual(("completed", cert_id), (loop["status"], loop["agent_cert_id"]))
            self.assertEqual(0, run("agent-cert", "revoke", cert_id, "--reason", "done")[0])
            code, verdict = run("agent-cert", "verify", cert_id)
            self.assertEqual("revoked", verdict["reason"])


if __name__ == "__main__":
    unittest.main()
