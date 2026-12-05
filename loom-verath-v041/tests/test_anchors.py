import base64
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from loom_verath import anchors
from loom_verath.anchors import AnchorError, CustodyStore, LocalKeySigner
from loom_verath.checkpoints import LedgerCheckpointer
from loom_verath.cli import main
from loom_verath.db import Database
from loom_verath.ledger import ChronoScribeLedger
from loom_verath.utils import canonical_json, sha256_hex


class AnchorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = Database(root / "ledger.sqlite3")
        self.ledger = ChronoScribeLedger(self.database)
        self.store = CustodyStore(root / "custody", "test-ledger")
        self.signer = LocalKeySigner(Ed25519PrivateKey.generate())

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def _append(self, count):
        for index in range(count):
            self.ledger.append("test_event", {"i": index}, actor="tester")

    def _seal(self, **kwargs):
        return anchors.seal(self.ledger, self.store, self.signer, **kwargs)

    def _rewrite_anchor(self, position, **changes):
        records = self.store.anchors()
        records[position].update(changes)
        self.store.anchors_path.write_text(
            "".join(canonical_json(record) + "\n" for record in records)
        )

    def test_chain_only_without_anchors(self):
        self._append(3)
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "CHAIN-ONLY")
        self.assertEqual(result["exit_code"], 0)

    def test_seal_and_verify_every_anchor(self):
        self._append(3)
        first = self._seal(bootstrap_trust=True)
        self.assertEqual(first["result"], "anchored")
        self._append(4)
        self._seal()
        self._append(2)
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "VERIFIED-TO-ANCHOR")
        self.assertEqual(result["anchors_checked"], 2)
        self.assertEqual(result["anchored_count"], 7)
        self.assertEqual(result["unanchored_tail"], 2)
        records = self.store.anchors()
        self.assertEqual(records[1]["prev_anchor_hash"], records[0]["anchor_hash"])
        self.assertEqual(self.store.status()["anchor_count"], 2)
        self.assertTrue(self.store.manifest_path.exists())

    def test_anchor_holds_no_payloads(self):
        self.ledger.append("secret_event", {"secret": "do-not-export"}, actor="tester")
        self._seal(bootstrap_trust=True)
        self.assertNotIn("do-not-export", self.store.anchors_path.read_text())

    def test_seal_is_idempotent_on_unchanged_tip(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self.assertEqual(self._seal()["result"], "no_change")
        self.assertEqual(len(self.store.anchors()), 1)

    def test_seal_requires_trusted_key(self):
        self._append(2)
        with self.assertRaises(AnchorError):
            self._seal()
        self._seal(bootstrap_trust=True)
        other = LocalKeySigner(Ed25519PrivateKey.generate())
        self._append(1)
        with self.assertRaises(AnchorError):
            anchors.seal(self.ledger, self.store, other)

    def test_bootstrap_refused_once_store_has_anchors(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self.store.keys_path.unlink()
        self._append(1)
        with self.assertRaises(AnchorError):
            self._seal(bootstrap_trust=True)

    def test_rewritten_ledger_with_valid_chain_is_mismatch(self):
        self._append(5)
        self._seal(bootstrap_trust=True)
        # An administrator rewrites history and recomputes every hash, so the
        # local chain still verifies on its own.
        connection = self.database.connection
        connection.execute("DELETE FROM ledger")
        connection.execute("DELETE FROM sqlite_sequence WHERE name='ledger'")
        connection.commit()
        self._append(5)
        self.assertTrue(self.ledger.verify_full()["valid"])
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "ANCHOR MISMATCH")
        self.assertEqual(result["exit_code"], 3)
        with self.assertRaises(AnchorError):
            self._seal()

    def test_rollback_below_anchor_is_mismatch(self):
        self._append(5)
        self._seal(bootstrap_trust=True)
        self.database.connection.execute("DELETE FROM ledger WHERE seq > 3")
        self.database.connection.commit()
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "ANCHOR MISMATCH")
        self.assertEqual(result["reason"], "ledger_rolled_back")

    def test_tampered_payload_is_chain_invalid(self):
        self._append(3)
        self._seal(bootstrap_trust=True)
        self.database.connection.execute(
            "UPDATE ledger SET payload_json=? WHERE seq=2", ('{"i":99}',)
        )
        self.database.connection.commit()
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "CHAIN INVALID")
        self.assertEqual(result["exit_code"], 4)

    def test_dropped_anchor_is_custody_invalid(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self._append(2)
        self._seal()
        records = self.store.anchors()
        self.store.anchors_path.write_text(canonical_json(records[1]) + "\n")
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "CUSTODY INVALID")
        self.assertEqual(result["reason"], "anchor_index_gap")

    def test_edited_anchor_is_custody_invalid(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self._rewrite_anchor(0, event_count=1)
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["reason"], "anchor_hash_mismatch")

    def test_anchor_signed_by_untrusted_key_is_rejected(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        forger = LocalKeySigner(Ed25519PrivateKey.generate())
        record = self.store.anchors()[0]
        record["public_key_b64"] = forger.public_key_b64
        record["anchor_hash"] = anchors.compute_anchor_hash(record)
        record["signature_b64"] = base64.b64encode(
            forger.sign(record["anchor_hash"].encode("ascii"))
        ).decode("ascii")
        self.store.anchors_path.write_text(canonical_json(record) + "\n")
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "CUSTODY INVALID")
        self.assertEqual(result["reason"], "untrusted_key")

    def test_bad_signature_is_custody_invalid(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self._rewrite_anchor(0, signature_b64=base64.b64encode(b"x" * 64).decode("ascii"))
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["reason"], "signature_invalid")

    def test_key_rotation_keeps_old_anchors_valid(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        new_signer = LocalKeySigner(Ed25519PrivateKey.generate())
        self.store.add_trusted_key(new_signer.public_key_b64)
        self._append(2)
        anchors.seal(self.ledger, self.store, new_signer)
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "VERIFIED-TO-ANCHOR")
        # Explicitly pinned keys override the store's key list.
        pinned = anchors.verify(
            self.ledger, self.store, trusted_public_keys=[new_signer.public_key_b64]
        )
        self.assertEqual(pinned["reason"], "untrusted_key")

    def test_store_with_anchors_but_no_keys_fails_closed(self):
        self._append(2)
        self._seal(bootstrap_trust=True)
        self.store.keys_path.unlink()
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "CUSTODY INVALID")
        self.assertEqual(result["reason"], "no_trusted_keys")

    def test_ledger_id_must_be_one_segment(self):
        with self.assertRaises(ValueError):
            CustodyStore(self.temp.name, "../escape")


class PinnedKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Database(Path(self.temp.name) / "ledger.sqlite3")
        self.ledger = ChronoScribeLedger(self.database)

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def test_checkpoint_resigned_with_foreign_key_is_ignored(self):
        own = LocalKeySigner(Ed25519PrivateKey.generate())
        checkpointer = LedgerCheckpointer(
            self.database, interval=5, sign=own.sign, public_key_b64=own.public_key_b64
        )
        self.ledger.set_checkpointer(checkpointer)
        for index in range(5):
            self.ledger.append("event", {"i": index})
        self.assertEqual(self.ledger.verify()["mode"], "checkpointed")

        forger = LocalKeySigner(Ed25519PrivateKey.generate())
        row = checkpointer.latest_checkpoint()
        body = {key: row[key] for key in ("seq", "event_hash", "merkle_root", "recorded_at")}
        signature = base64.b64encode(
            forger.sign(canonical_json(body).encode("ascii"))
        ).decode("ascii")
        self.database.connection.execute(
            "UPDATE ledger_checkpoints SET signature_b64=?, public_key_b64=? WHERE seq=?",
            (signature, forger.public_key_b64, row["seq"]),
        )
        self.database.connection.commit()
        result = self.ledger.verify()
        self.assertEqual(result["mode"], "full_chain")
        self.assertEqual(result["checkpoint"], "invalid_signature")

        trusting = LedgerCheckpointer(
            self.database,
            interval=5,
            sign=own.sign,
            public_key_b64=own.public_key_b64,
            trusted_public_keys=[forger.public_key_b64],
        )
        self.assertEqual(trusting.verify(self.ledger)["mode"], "checkpointed")


class RuntimeAnchorTests(unittest.TestCase):
    def test_lineage_rejects_record_signed_by_foreign_key(self):
        from loom_verath import LoomVerathRuntime

        with tempfile.TemporaryDirectory() as temp:
            runtime = LoomVerathRuntime(Path(temp) / "runtime")
            try:
                self.assertTrue(runtime.identity.verify()["valid"])
                forger = LocalKeySigner(Ed25519PrivateKey.generate())
                row = runtime.database.connection.execute(
                    "SELECT seq, record_hash FROM lineage ORDER BY seq LIMIT 1"
                ).fetchone()
                signature = base64.b64encode(
                    forger.sign(row["record_hash"].encode("ascii"))
                ).decode("ascii")
                runtime.database.connection.execute(
                    "UPDATE lineage SET signature_b64=?, public_key_b64=? WHERE seq=?",
                    (signature, forger.public_key_b64, row["seq"]),
                )
                runtime.database.connection.commit()
                result = runtime.identity.verify()
                self.assertFalse(result["valid"])
                self.assertEqual(result["reason"], "untrusted_key")
                self.assertTrue(
                    runtime.identity.verify(
                        trusted_public_keys=[forger.public_key_b64]
                    )["valid"]
                )
            finally:
                runtime.close()

    def test_cli_seal_verify_status(self):
        with tempfile.TemporaryDirectory() as temp:
            data_dir = str(Path(temp) / "runtime")
            custody = str(Path(temp) / "custody")

            def run(*args):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    code = main(["--data-dir", data_dir, *args])
                return code, json.loads(buffer.getvalue())

            code, sealed = run(
                "anchor-seal", "--custody", custody, "--ledger-id", "rt", "--bootstrap-trust"
            )
            self.assertEqual(code, 0)
            self.assertEqual(sealed["result"], "anchored")
            code, verdict = run("anchor-verify", "--custody", custody, "--ledger-id", "rt")
            self.assertEqual(code, 0)
            self.assertEqual(verdict["verdict"], "VERIFIED-TO-ANCHOR")
            code, status = run("anchor-status", "--custody", custody, "--ledger-id", "rt")
            self.assertEqual(status["anchor_count"], 1)
            self.assertEqual(
                sha256_hex(canonical_json(anchors._anchor_body(
                    CustodyStore(custody, "rt").anchors()[0]
                ))),
                status["last_anchor"]["anchor_hash"],
            )


if __name__ == "__main__":
    unittest.main()
