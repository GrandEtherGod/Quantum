import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from loom_verath import LoomVerathRuntime, keystore
from loom_verath.cli import main
from loom_verath.keystore import KeyLocked, is_sealed, read_key, reseal, seal, unseal, write_key

KEYS, RING, NEXT = "keys on this computer", "ring in my pocket", "a brand new passphrase"
SECRET = b"-----BEGIN PRIVATE KEY----- 12345"


class SealTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "k.pem"

    def test_round_trip_and_what_the_file_shows(self):
        write_key(self.path, SECRET, "ring", RING)
        data = self.path.read_bytes()
        self.assertTrue(is_sealed(data))
        self.assertNotIn(b"PRIVATE", data)
        self.assertEqual(0o600, stat.S_IMODE(self.path.stat().st_mode))
        self.assertEqual(SECRET, read_key(self.path, "ring", RING))
        self.assertNotEqual(seal(SECRET, "ring", RING), seal(SECRET, "ring", RING))
        with self.assertRaises(FileExistsError):
            write_key(self.path, SECRET, "ring", RING)

    def test_wrong_passphrase_purpose_or_bytes(self):
        sealed = seal(SECRET, "ring", RING)
        for secret, purpose in ((KEYS, "ring"), (RING, "agent"), (None, "ring"), ("", "ring")):
            with self.subTest(purpose=purpose, secret=secret), self.assertRaises(KeyLocked):
                unseal(sealed, purpose, secret)
        document = json.loads(sealed)
        for name in ("salt", "nonce", "box"):
            changed = dict(document, **{name: ("B" if document[name][0] == "A" else "A") + document[name][1:]})
            with self.subTest(changed=name), self.assertRaises(KeyLocked):
                unseal(json.dumps(changed).encode(), "ring", RING)
        for bad in (b"{", b"{}", json.dumps(dict(document, format="loom-sealed-key/0")).encode(), json.dumps(dict(document, nonce="")).encode()):
            with self.subTest(bad=bad[:30]), self.assertRaises(ValueError):
                unseal(bad, "ring", RING)

    def test_short_passphrase(self):
        with self.assertRaises(ValueError):
            write_key(self.path, SECRET, "ring", "short")
        self.assertFalse(self.path.exists())

    def test_reseal_finishes_an_interrupted_change(self):
        paths = [Path(self.temp.name) / name for name in ("a.pem", "b.pem")]
        for path in paths:
            write_key(path, SECRET, "agent", KEYS)
        targets = [(path, "agent") for path in paths]
        real, calls = os.replace, []

        def fail_second(source, target):
            calls.append(target)
            if len(calls) == 2:
                raise OSError("power cut")
            real(source, target)

        with mock.patch.object(keystore.os, "replace", fail_second), self.assertRaises(OSError):
            reseal(targets, KEYS, NEXT)
        self.assertEqual(["agent"], reseal(targets, KEYS, NEXT))
        self.assertEqual([SECRET, SECRET], [read_key(path, "agent", NEXT) for path in paths])
        self.assertEqual({"a.pem", "b.pem"}, set(os.listdir(self.temp.name)))

    def test_reseal_changes_nothing_if_one_file_will_not_open(self):
        good, bad = Path(self.temp.name) / "a.pem", Path(self.temp.name) / "b.pem"
        write_key(good, SECRET, "agent", KEYS)
        write_key(bad, SECRET, "agent", RING)
        before = good.read_bytes()
        with self.assertRaises(KeyLocked):
            reseal([(good, "agent"), (bad, "agent")], KEYS, NEXT)
        self.assertEqual(before, good.read_bytes())


class RuntimeKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        guard = mock.patch.dict(os.environ)
        guard.start()
        self.addCleanup(guard.stop)

    def call(self, *args, code=0, keys=None, ring=None, new=None):
        for name, value in (("PASSPHRASE", keys), ("RING_PASSPHRASE", ring), ("NEW_PASSPHRASE", new)):
            os.environ.pop(f"LOOM_VERATH_{name}", None)
            if value:
                os.environ[f"LOOM_VERATH_{name}"] = value
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("sys.stdin.isatty", return_value=False, create=True):
            self.assertEqual(code, main(["--data-dir", str(self.root / "data"), *args]), out.getvalue())
        return json.loads(out.getvalue())

    def sealed(self, *args):
        return [item["sealed"] for item in self.call("keys", "status", *args)["keys"]]

    def test_a_new_runtime_with_a_passphrase_never_writes_a_plain_key(self):
        runtime = LoomVerathRuntime(self.root / "data", key_passphrase=KEYS)
        public = runtime.identity.public_key_b64
        self.assertTrue(runtime.keys_sealed)
        runtime.close()
        with self.assertRaises(KeyLocked):
            LoomVerathRuntime(self.root / "data")
        runtime = LoomVerathRuntime(self.root / "data", key_passphrase=lambda: KEYS)
        self.assertEqual(public, runtime.identity.public_key_b64)
        runtime.close()

    def test_protect_an_existing_runtime(self):
        self.call("run", "remember the blue door", "--mode", "memory", "--approve")
        found = self.call("memory-search", "blue")
        self.assertEqual([False, False], self.sealed())
        self.assertIn("LOOM_VERATH_PASSPHRASE", self.call("keys", "protect", code=2)["message"])
        self.call("keys", "protect", keys=KEYS)
        self.assertEqual([True, True], self.sealed())
        self.assertEqual("KeyLocked", self.call("verify", code=2)["error"])
        self.assertEqual("KeyLocked", self.call("verify", code=2, keys=NEXT)["error"])
        self.assertTrue(self.call("verify", keys=KEYS)["valid"])
        self.assertEqual(found, self.call("memory-search", "blue", keys=KEYS))

    def test_ring_init_protects_everything_and_agents_follow(self):
        ring, folder = str(self.root / "ring.pem"), str(self.root / "agents")
        self.assertIn("LOOM_VERATH_RING_PASSPHRASE", self.call("ring-init", "--key-out", ring, code=2)["message"])
        self.assertIn("different", self.call("ring-init", "--key-out", ring, code=2, keys=KEYS, ring=KEYS)["message"])
        self.assertFalse(os.path.exists(ring))
        made = self.call("ring-init", "--key-out", ring, keys=KEYS, ring=RING)
        self.assertTrue(made["ring_sealed"] and made["runtime_keys_sealed"])
        ratify = ("registry", "ratify", "goetia.17.botis", "--ring", ring, "--key-dir", folder)
        self.assertEqual("KeyLocked", self.call(*ratify, code=2, keys=KEYS, ring=KEYS)["error"])
        self.assertTrue(self.call(*ratify, keys=KEYS, ring=RING)[0]["key_sealed"])
        self.assertEqual([True] * 3, self.sealed("--key-dir", folder))
        for path in (Path(ring), *Path(folder).iterdir(), *(self.root / "data" / "keys").iterdir()):
            self.assertNotIn(b"PRIVATE KEY", path.read_bytes())

        (self.root / "r.txt").write_text("Revenue rose", encoding="utf-8")
        job = ("session", "run", "goetia.17.botis", "claim.verify", "--input", '{"quotation": "rose"}',
               "--file", "r.txt", "--workspace", str(self.root), "--key-dir", folder)
        self.assertEqual("verified", self.call(*job, keys=KEYS)["verdict"])
        self.call("keys", "passwd", "--key-dir", folder, keys=KEYS, new=NEXT)
        self.assertEqual("KeyLocked", self.call(*job, code=2, keys=KEYS)["error"])
        self.assertEqual("verified", self.call(*job, keys=NEXT)["verdict"])
        self.call("keys", "passwd", "--ring", ring, ring=RING, new="another ring phrase")
        self.assertEqual("KeyLocked", self.call("registry", "strike", "goetia.17.botis", "--ring", ring, code=2, keys=NEXT, ring=RING)["error"])
        self.call("registry", "strike", "goetia.17.botis", "--ring", ring, keys=NEXT, ring="another ring phrase")
        self.assertTrue(self.call("verify", keys=NEXT)["valid"])

    def test_plaintext_has_to_be_asked_for_and_is_reported(self):
        made = self.call("ring-init", "--key-out", str(self.root / "ring.pem"), "--plaintext-keys")
        self.assertFalse(made["ring_sealed"] or made["runtime_keys_sealed"])
        made = self.call("registry", "ratify", "goetia.17.botis", "--ring", str(self.root / "ring.pem"), "--key-dir", str(self.root / "agents"))
        self.assertFalse(made[0]["key_sealed"])

    def test_a_certificate_key_with_any_file_name_can_be_protected(self):
        key = self.root / "agents" / "helper.pem"
        key.parent.mkdir()
        cert = self.call("agent-cert", "issue", "helper", "--action", "agent.loop", "--action", "step.auto", "--action",
                         "step.analysis", "--key-out", str(key))["certificate"]["cert_id"]
        self.call("keys", "protect", "--key-dir", str(key.parent), keys=KEYS)
        self.assertEqual("completed", self.call("agent", "explain hashing", "--cert", cert, "--key", str(key), keys=KEYS)["status"])

    def test_typed_twice(self):
        for typed, message in ((["first passphrase", "other passphrase"], "differ"), (["short"], "at least")):
            with mock.patch.object(keystore.sys.stdin, "isatty", return_value=True, create=True), \
                    mock.patch.object(keystore.getpass, "getpass", side_effect=typed), self.assertRaisesRegex(ValueError, message):
                keystore.Asker("LOOM_TEST_UNSET", "a test").new()


if __name__ == "__main__":
    unittest.main()
