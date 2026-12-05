"""Cloud KMS signers for off-host anchors.

Both signers satisfy ``anchors.AnchorSigner``: the private key never leaves
the cloud key service, so the ledger host can request a signature but cannot
copy the key or sign without the service's audit trail.

Only services that sign pure Ed25519 are supported, because anchors are
Ed25519 and existing verifiers must accept the signatures unchanged:

- AWS KMS: key spec ``ECC_NIST_EDWARDS25519``, signing algorithm
  ``ED25519_SHA_512`` with ``MessageType=RAW``. Needs ``boto3``.
- Google Cloud KMS: algorithm ``EC_SIGN_ED25519``, signing the raw data.
  Needs ``google-cloud-kms``.

Azure Key Vault does not offer Ed25519 keys, so it is not supported.

Every signature is checked locally against the key's public key before it is
returned. A misconfigured key or algorithm therefore fails at sealing time
instead of producing an anchor that later fails verification.
"""
from __future__ import annotations

import base64
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .anchors import AnchorError

AWS_KEY_SPEC = "ECC_NIST_EDWARDS25519"
AWS_SIGNING_ALGORITHM = "ED25519_SHA_512"
GCP_ALGORITHM = "EC_SIGN_ED25519"


def _raw_b64(public_key: Any) -> str:
    if not isinstance(public_key, Ed25519PublicKey):
        raise AnchorError("KMS key is not an Ed25519 key")
    raw = public_key.public_bytes(
        encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw
    )
    return base64.b64encode(raw).decode("ascii")


def _checked(public_key: Ed25519PublicKey, message: bytes, signature: bytes) -> bytes:
    try:
        public_key.verify(signature, message)
    except Exception as exc:
        raise AnchorError("KMS signature does not verify against the key's public key") from exc
    return signature


class AwsKmsSigner:
    """Signs anchors with an Ed25519 key in AWS KMS.

    @param key_id - Key id, key ARN, alias name or alias ARN.
    @param client - A boto3 KMS client; created from the default AWS
        credential chain when omitted.
    @param region - AWS region for the created client.
    """

    def __init__(self, key_id: str, *, client: Any = None, region: str | None = None):
        if client is None:
            try:
                import boto3
            except ImportError as exc:
                raise AnchorError(
                    "AWS KMS signing needs boto3: pip install 'loom-verath-runtime[aws]'"
                ) from exc
            client = boto3.client("kms", region_name=region)
        self.key_id = key_id
        self._client = client
        response = client.get_public_key(KeyId=key_id)
        if response.get("KeySpec") != AWS_KEY_SPEC:
            raise AnchorError(f"AWS KMS key must use key spec {AWS_KEY_SPEC}")
        if response.get("KeyUsage") != "SIGN_VERIFY":
            raise AnchorError("AWS KMS key must have key usage SIGN_VERIFY")
        self._public_key = serialization.load_der_public_key(response["PublicKey"])
        self.public_key_b64 = _raw_b64(self._public_key)

    def sign(self, message: bytes) -> bytes:
        response = self._client.sign(
            KeyId=self.key_id,
            Message=message,
            MessageType="RAW",
            SigningAlgorithm=AWS_SIGNING_ALGORITHM,
        )
        return _checked(self._public_key, message, response["Signature"])


class GcpKmsSigner:
    """Signs anchors with an Ed25519 key version in Google Cloud KMS.

    @param key_version - Full resource name:
        ``projects/P/locations/L/keyRings/R/cryptoKeys/K/cryptoKeyVersions/V``.
    @param client - A ``KeyManagementServiceClient``; created from
        Application Default Credentials when omitted.
    """

    def __init__(self, key_version: str, *, client: Any = None):
        if "/cryptoKeyVersions/" not in key_version:
            raise AnchorError("Google Cloud KMS signing needs a full cryptoKeyVersions name")
        if client is None:
            try:
                from google.cloud import kms
            except ImportError as exc:
                raise AnchorError(
                    "Google Cloud KMS signing needs google-cloud-kms: "
                    "pip install 'loom-verath-runtime[gcp]'"
                ) from exc
            client = kms.KeyManagementServiceClient()
        self.key_version = key_version
        self._client = client
        response = client.get_public_key(request={"name": key_version})
        algorithm = getattr(response.algorithm, "name", response.algorithm)
        if algorithm != GCP_ALGORITHM:
            raise AnchorError(f"Google Cloud KMS key must use algorithm {GCP_ALGORITHM}")
        self._public_key = serialization.load_pem_public_key(response.pem.encode("ascii"))
        self.public_key_b64 = _raw_b64(self._public_key)

    def sign(self, message: bytes) -> bytes:
        response = self._client.asymmetric_sign(
            request={"name": self.key_version, "data": message}
        )
        if getattr(response, "name", self.key_version) != self.key_version:
            raise AnchorError("Google Cloud KMS answered for a different key version")
        # The local check below also covers corruption in transit, so the
        # optional CRC32C fields are not needed.
        return _checked(self._public_key, message, bytes(response.signature))


def build_signer(kind: str, key: str | None, *, local_private_key: Any = None, region: str | None = None):
    """Create the anchor signer named on the command line.

    @param kind - ``local``, ``aws-kms`` or ``gcp-kms``.
    @param key - KMS key id (AWS) or key version name (Google Cloud).
    @param local_private_key - The runtime's Ed25519 key, for ``local``.
    @param region - AWS region, for ``aws-kms``.
    @throws ValueError - When the kind is unknown or a KMS key is missing.
    """
    if kind == "local":
        from .anchors import LocalKeySigner

        return LocalKeySigner(local_private_key)
    if not key:
        raise ValueError(f"--kms-key is required with --signer {kind}")
    if kind == "aws-kms":
        return AwsKmsSigner(key, region=region)
    if kind == "gcp-kms":
        return GcpKmsSigner(key)
    raise ValueError(f"unknown signer: {kind}")
