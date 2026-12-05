import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ec import SECP256R1, generate_private_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from loom_verath import anchors
from loom_verath.anchors import AnchorError, CustodyStore
from loom_verath.cli import main
from loom_verath.db import Database
from loom_verath.kms_signers import AwsKmsSigner, GcpKmsSigner, build_signer
from loom_verath.ledger import ChronoScribeLedger

KEY_VERSION = "projects/p/locations/global/keyRings/r/cryptoKeys/anchors/cryptoKeyVersions/1"


class FakeAwsKms:
    """Mimics the boto3 KMS client calls the signer makes."""

    def __init__(self, key=None, *, key_spec="ECC_NIST_EDWARDS25519", sign_with=None):
        self.key = key or Ed25519PrivateKey.generate()
        self.sign_with = sign_with or self.key
        self.key_spec = key_spec
        self.calls = []

    def get_public_key(self, KeyId):
        der = self.key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        return {"KeyId": KeyId, "PublicKey": der, "KeySpec": self.key_spec, "KeyUsage": "SIGN_VERIFY"}

    def sign(self, **kwargs):
        self.calls.append(kwargs)
        return {"Signature": self.sign_with.sign(kwargs["Message"])}


class FakeGcpKms:
    """Mimics the google-cloud-kms client calls the signer makes."""

    def __init__(self, key=None, *, algorithm="EC_SIGN_ED25519", answer_name=KEY_VERSION):
        self.key = key or Ed25519PrivateKey.generate()
        self.algorithm = algorithm
        self.answer_name = answer_name
        self.calls = []

    def get_public_key(self, request):
        pem = self.key.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")
        return SimpleNamespace(pem=pem, algorithm=SimpleNamespace(name=self.algorithm))

    def asymmetric_sign(self, request):
        self.calls.append(request)
        return SimpleNamespace(signature=self.key.sign(request["data"]), name=self.answer_name)


class AwsSignerTests(unittest.TestCase):
    def test_signs_raw_ed25519_and_reports_public_key(self):
        client = FakeAwsKms()
        signer = AwsKmsSigner("alias/anchors", client=client)
        signature = signer.sign(b"anchor-hash")
        client.key.public_key().verify(signature, b"anchor-hash")
        self.assertEqual(
            client.calls[0],
            {
                "KeyId": "alias/anchors",
                "Message": b"anchor-hash",
                "MessageType": "RAW",
                "SigningAlgorithm": "ED25519_SHA_512",
            },
        )
        self.assertEqual(
            signer.public_key_b64, anchors.LocalKeySigner(client.key).public_key_b64
        )

    def test_rejects_wrong_key_spec(self):
        with self.assertRaises(AnchorError):
            AwsKmsSigner("k", client=FakeAwsKms(key_spec="ECC_NIST_P256"))

    def test_rejects_non_ed25519_public_key(self):
        client = FakeAwsKms(key=generate_private_key(SECP256R1()))
        with self.assertRaises(AnchorError):
            AwsKmsSigner("k", client=client)

    def test_signature_from_another_key_is_refused(self):
        client = FakeAwsKms(sign_with=Ed25519PrivateKey.generate())
        signer = AwsKmsSigner("k", client=client)
        with self.assertRaises(AnchorError):
            signer.sign(b"anchor-hash")


class GcpSignerTests(unittest.TestCase):
    def test_signs_raw_data(self):
        client = FakeGcpKms()
        signer = GcpKmsSigner(KEY_VERSION, client=client)
        signature = signer.sign(b"anchor-hash")
        client.key.public_key().verify(signature, b"anchor-hash")
        self.assertEqual(client.calls[0], {"name": KEY_VERSION, "data": b"anchor-hash"})

    def test_requires_key_version_name(self):
        with self.assertRaises(AnchorError):
            GcpKmsSigner("projects/p/locations/global/keyRings/r/cryptoKeys/anchors", client=FakeGcpKms())

    def test_rejects_wrong_algorithm(self):
        with self.assertRaises(AnchorError):
            GcpKmsSigner(KEY_VERSION, client=FakeGcpKms(algorithm="EC_SIGN_P256_SHA256"))

    def test_rejects_answer_for_other_key_version(self):
        signer = GcpKmsSigner(KEY_VERSION, client=FakeGcpKms(answer_name="other"))
        with self.assertRaises(AnchorError):
            signer.sign(b"anchor-hash")


class KmsAnchorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.database = Database(root / "ledger.sqlite3")
        self.ledger = ChronoScribeLedger(self.database)
        self.store = CustodyStore(root / "custody", "kms-ledger")

    def tearDown(self):
        self.database.close()
        self.temp.cleanup()

    def test_rotate_from_local_key_to_kms(self):
        local = anchors.LocalKeySigner(Ed25519PrivateKey.generate())
        self.ledger.append("event", {"i": 1})
        anchors.seal(self.ledger, self.store, local, bootstrap_trust=True)

        kms = AwsKmsSigner("alias/anchors", client=FakeAwsKms())
        self.ledger.append("event", {"i": 2})
        with self.assertRaises(AnchorError):
            anchors.seal(self.ledger, self.store, kms)
        self.store.add_trusted_key(kms.public_key_b64)
        anchors.seal(self.ledger, self.store, kms)
        result = anchors.verify(self.ledger, self.store)
        self.assertEqual(result["verdict"], "VERIFIED-TO-ANCHOR")
        self.assertEqual(result["anchors_checked"], 2)
        self.assertEqual(self.store.anchors()[1]["public_key_b64"], kms.public_key_b64)


class BuildSignerTests(unittest.TestCase):
    def test_kms_needs_a_key(self):
        with self.assertRaises(ValueError):
            build_signer("aws-kms", None)
        with self.assertRaises(ValueError):
            build_signer("vault", "k")

    def test_missing_sdk_is_a_clear_error(self):
        with mock.patch.dict("sys.modules", {"boto3": None}):
            with self.assertRaises(AnchorError) as raised:
                AwsKmsSigner("k")
        self.assertIn("boto3", str(raised.exception))

    def test_cli_pubkey_and_seal_with_gcp_kms(self):
        client = FakeGcpKms()
        with tempfile.TemporaryDirectory() as temp, mock.patch(
            "loom_verath.kms_signers.GcpKmsSigner",
            side_effect=lambda name: GcpKmsSigner(name, client=client),
        ):
            data_dir = str(Path(temp) / "runtime")
            custody = str(Path(temp) / "custody")
            kms_args = ["--signer", "gcp-kms", "--kms-key", KEY_VERSION]

            def run(*args):
                buffer = io.StringIO()
                with redirect_stdout(buffer):
                    code = main(["--data-dir", data_dir, *args])
                return code, json.loads(buffer.getvalue())

            code, pubkey = run("anchor-pubkey", *kms_args)
            self.assertEqual(code, 0)
            self.assertFalse(Path(data_dir).exists())
            code, sealed = run(
                "anchor-seal", "--custody", custody, "--ledger-id", "rt",
                "--bootstrap-trust", *kms_args,
            )
            self.assertEqual(code, 0)
            self.assertEqual(sealed["anchor"]["public_key_b64"], pubkey["public_key_b64"])
            code, verdict = run("anchor-verify", "--custody", custody, "--ledger-id", "rt")
            self.assertEqual(verdict["verdict"], "VERIFIED-TO-ANCHOR")


if __name__ == "__main__":
    unittest.main()
