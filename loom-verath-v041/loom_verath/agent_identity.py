"""Agent identity certificates: signed, scoped, delegable, revocable.

Every agent that acts inside the runtime can hold an Ed25519 certificate that
binds an agent id to a public key, an IdentityScope (local, cohort or
species), a set of allowed actions and a validity window.

* The trust anchor is the runtime's lineage key. Root certificates are signed
  by it, and verification pins the anchor to that key, never to a key stored
  next to the certificate.
* A certificate may delegate to a child certificate, signed by the parent
  agent's own key. A child can only narrow its parent: a subset of actions,
  an equal or lower scope, an expiry no later than the parent's and a shorter
  remaining delegation depth. These rules are enforced at issue time and
  checked again on every verification.
* Revoking a certificate invalidates it and every certificate below it.
* Agent private keys are returned to the caller once and never stored by the
  runtime. Acting under a certificate means signing the action digest with
  that key (proof of possession), which ``verify_action`` checks.
* Issue, delegation, revocation and denied verifications are sealed in the
  Chrono-Scribe ledger as metadata only.
"""

from __future__ import annotations

import base64
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .errors import CapabilityDenied
from .keystore import Passphrase, read_key, write_key
from .utils import canonical_json, sha256_hex

if TYPE_CHECKING:  # pragma: no cover
    from .db import Database
    from .identity import IdentityLineage
    from .ledger import ChronoScribeLedger
    from .state import StateStore


CERT_VERSION = 1
SCOPE_RANK = {"local": 0, "cohort": 1, "species": 2}
MAX_TTL_SECONDS = 30 * 86400
MAX_PATH_LEN = 3
MAX_AGENT_ID_CHARS = 64
MAX_ACTION_CHARS = 64
MAX_ACTIONS = 32
KERNEL_ISSUER = "kernel"


class AgentCertificateDenied(CapabilityDenied):
    """An agent certificate is invalid, out of scope, expired or revoked."""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _raw_public(key: Ed25519PublicKey) -> str:
    return base64.b64encode(
        key.public_bytes(encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
    ).decode("ascii")


def _load_public(value: str) -> Ed25519PublicKey:
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(value, validate=True))


@dataclass(frozen=True)
class AgentCredential:
    """A certificate id plus the agent's private key. Held by the agent only."""

    cert_id: str
    agent_id: str
    private_key: Ed25519PrivateKey

    def sign(self, digest: str) -> str:
        return base64.b64encode(self.private_key.sign(digest.encode("ascii"))).decode("ascii")

    def private_key_pem(self) -> bytes:
        return self.private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )

    def write_key(self, path: Path, passphrase: Passphrase = None) -> None:
        """Write the private key with owner-only permissions; refuse to overwrite. Sealed if a passphrase is given."""
        write_key(path, self.private_key_pem(), "agent", passphrase)

    @classmethod
    def from_key_file(cls, cert_id: str, agent_id: str, path: Path, passphrase: Passphrase = None) -> "AgentCredential":
        key = serialization.load_pem_private_key(read_key(path, "agent", passphrase), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("Agent key must be an Ed25519 private key.")
        return cls(cert_id=cert_id, agent_id=agent_id, private_key=key)


class AgentCertificateAuthority:
    """Issues and verifies agent certificates under the runtime's lineage key."""

    def __init__(
        self,
        database: "Database",
        ledger: "ChronoScribeLedger",
        identity: "IdentityLineage",
        state: "StateStore",
    ):
        self.database = database
        self.ledger = ledger
        self.identity = identity
        self.state = state

    # -- trust anchor ---------------------------------------------------
    @property
    def anchor_public_key_b64(self) -> str:
        return self.identity.public_key_b64

    @property
    def kernel_id(self) -> str:
        return self.state.value("system.kernel_id")

    # -- validation helpers ---------------------------------------------
    @staticmethod
    def _clean_actions(actions: Iterable[str]) -> list[str]:
        cleaned = sorted(set(actions))
        if not cleaned:
            raise ValueError("A certificate must allow at least one action.")
        if len(cleaned) > MAX_ACTIONS:
            raise ValueError(f"A certificate may allow at most {MAX_ACTIONS} actions.")
        for action in cleaned:
            if not isinstance(action, str) or not 1 <= len(action) <= MAX_ACTION_CHARS:
                raise ValueError("Each action must be a non-empty string of bounded length.")
            if action == "*":
                raise ValueError("Wildcard actions are not allowed in agent certificates.")
        return cleaned

    @staticmethod
    def _check_agent_id(agent_id: str) -> str:
        if (
            not isinstance(agent_id, str)
            or not 1 <= len(agent_id) <= MAX_AGENT_ID_CHARS
            or not all(ch.isalnum() or ch in "-_." for ch in agent_id)
        ):
            raise ValueError("agent_id must be 1-64 characters of letters, digits, '-', '_' or '.'.")
        return agent_id

    @staticmethod
    def _check_scope(scope: str) -> str:
        if scope not in SCOPE_RANK:
            raise ValueError(f"scope must be one of {sorted(SCOPE_RANK)}")
        return scope

    # -- issuance -------------------------------------------------------
    def _store(self, body: dict[str, Any], signer: Ed25519PrivateKey, event: str, actor: str) -> str:
        cert_hash = sha256_hex(canonical_json(body))
        signature = base64.b64encode(signer.sign(cert_hash.encode("ascii"))).decode("ascii")
        with self.database.transaction() as connection:
            connection.execute(
                """
                INSERT INTO agent_certificates(
                    cert_id, agent_id, issuer_cert_id, body_json, cert_hash,
                    signature_b64, issued_at, not_after
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    body["cert_id"],
                    body["agent_id"],
                    body["issuer_cert_id"],
                    canonical_json(body),
                    cert_hash,
                    signature,
                    body["issued_at"],
                    body["not_after"],
                ),
            )
            self.ledger.append(
                event,
                {
                    "cert_id": body["cert_id"],
                    "cert_hash": cert_hash,
                    "agent_id": body["agent_id"],
                    "issuer_cert_id": body["issuer_cert_id"],
                    "scope": body["scope"],
                    "actions": body["actions"],
                    "max_path_len": body["max_path_len"],
                    "not_after": body["not_after"],
                },
                actor=actor,
                connection=connection,
            )
        return cert_hash

    def _body(
        self,
        *,
        agent_id: str,
        scope: str,
        actions: list[str],
        subject_key: str,
        issuer_cert_id: str | None,
        issuer_key: str,
        issued_at: datetime,
        not_after: datetime,
        max_path_len: int,
    ) -> dict[str, Any]:
        return {
            "version": CERT_VERSION,
            "cert_id": f"agc-{uuid.uuid4()}",
            "kernel_id": self.kernel_id,
            "agent_id": agent_id,
            "scope": scope,
            "actions": actions,
            "subject_public_key_b64": subject_key,
            "issuer_cert_id": issuer_cert_id,
            "issuer_public_key_b64": issuer_key,
            "issued_at": _iso(issued_at),
            "not_after": _iso(not_after),
            "max_path_len": max_path_len,
        }

    def issue(
        self,
        *,
        agent_id: str,
        actions: Iterable[str],
        scope: str = "local",
        ttl_seconds: int = 3600,
        max_path_len: int = 0,
        human_approved: bool = False,
        actor: str = "founder",
    ) -> AgentCredential:
        """Issue a root certificate signed by the kernel's lineage key."""
        agent_id = self._check_agent_id(agent_id)
        scope = self._check_scope(scope)
        cleaned = self._clean_actions(actions)
        if not isinstance(ttl_seconds, int) or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be in [1, {MAX_TTL_SECONDS}]")
        if not isinstance(max_path_len, int) or not 0 <= max_path_len <= MAX_PATH_LEN:
            raise ValueError(f"max_path_len must be in [0, {MAX_PATH_LEN}]")
        if scope != "local" and not human_approved:
            raise AgentCertificateDenied(
                "Cohort and species certificates require explicit human approval."
            )
        private_key = Ed25519PrivateKey.generate()
        now = datetime.now(UTC)
        body = self._body(
            agent_id=agent_id,
            scope=scope,
            actions=cleaned,
            subject_key=_raw_public(private_key.public_key()),
            issuer_cert_id=None,
            issuer_key=self.anchor_public_key_b64,
            issued_at=now,
            not_after=now + timedelta(seconds=ttl_seconds),
            max_path_len=max_path_len,
        )
        self._store(body, self.identity.private_key, "agent_certificate_issued", actor)
        return AgentCredential(cert_id=body["cert_id"], agent_id=agent_id, private_key=private_key)

    def delegate(
        self,
        parent: AgentCredential,
        *,
        agent_id: str,
        actions: Iterable[str],
        scope: str | None = None,
        ttl_seconds: int = 3600,
        max_path_len: int = 0,
    ) -> AgentCredential:
        """Issue a narrower child certificate signed by the parent agent's key."""
        verdict = self.verify(parent.cert_id)
        if not verdict["valid"]:
            raise AgentCertificateDenied(f"Parent certificate is not valid: {verdict['reason']}")
        parent_body = verdict["certificate"]
        if _raw_public(parent.private_key.public_key()) != parent_body["subject_public_key_b64"]:
            raise AgentCertificateDenied("Delegation key does not match the parent certificate.")
        agent_id = self._check_agent_id(agent_id)
        scope = self._check_scope(scope if scope is not None else parent_body["scope"])
        cleaned = self._clean_actions(actions)
        if parent_body["max_path_len"] < 1:
            raise AgentCertificateDenied("Parent certificate may not delegate.")
        if not isinstance(max_path_len, int) or not 0 <= max_path_len < parent_body["max_path_len"]:
            raise AgentCertificateDenied("Child delegation depth must be below the parent's.")
        if not set(cleaned) <= set(parent_body["actions"]):
            raise AgentCertificateDenied("Child actions must be a subset of the parent's.")
        if SCOPE_RANK[scope] > SCOPE_RANK[parent_body["scope"]]:
            raise AgentCertificateDenied("Child scope may not exceed the parent's.")
        if not isinstance(ttl_seconds, int) or ttl_seconds < 1:
            raise ValueError("ttl_seconds must be a positive integer")
        now = datetime.now(UTC)
        not_after = min(now + timedelta(seconds=ttl_seconds), _parse(parent_body["not_after"]))
        private_key = Ed25519PrivateKey.generate()
        body = self._body(
            agent_id=agent_id,
            scope=scope,
            actions=cleaned,
            subject_key=_raw_public(private_key.public_key()),
            issuer_cert_id=parent.cert_id,
            issuer_key=parent_body["subject_public_key_b64"],
            issued_at=now,
            not_after=not_after,
            max_path_len=max_path_len,
        )
        self._store(body, parent.private_key, "agent_certificate_delegated", f"agent:{parent.agent_id}")
        return AgentCredential(cert_id=body["cert_id"], agent_id=agent_id, private_key=private_key)

    # -- revocation -----------------------------------------------------
    def revoke(self, cert_id: str, *, actor: str, reason: str) -> bool:
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT revoked_at FROM agent_certificates WHERE cert_id=?", (cert_id,)
            ).fetchone()
            if row is None:
                return False
            if row["revoked_at"] is None:
                connection.execute(
                    "UPDATE agent_certificates SET revoked_at=?, revocation_reason=? WHERE cert_id=?",
                    (_iso(datetime.now(UTC)), reason[:200], cert_id),
                )
                self.ledger.append(
                    "agent_certificate_revoked",
                    {"cert_id": cert_id, "reason": reason[:200]},
                    actor=actor,
                    connection=connection,
                )
        return True

    # -- verification ---------------------------------------------------
    def _row(self, cert_id: str):
        return self.database.connection.execute(
            "SELECT * FROM agent_certificates WHERE cert_id=?", (cert_id,)
        ).fetchone()

    def _check_integrity(self, row) -> tuple[dict[str, Any] | None, str]:
        """Hash and signature check of one stored certificate (no chain, no time)."""
        try:
            body = json.loads(row["body_json"])
        except json.JSONDecodeError:
            return None, "body_unparseable"
        if not isinstance(body, dict) or body.get("version") != CERT_VERSION:
            return None, "version_unsupported"
        if (
            body.get("cert_id") != row["cert_id"]
            or body.get("agent_id") != row["agent_id"]
            or body.get("issuer_cert_id") != row["issuer_cert_id"]
            or body.get("not_after") != row["not_after"]
        ):
            return None, "row_body_mismatch"
        cert_hash = sha256_hex(canonical_json(body))
        if cert_hash != row["cert_hash"]:
            return None, "hash_mismatch"
        try:
            _load_public(body["issuer_public_key_b64"]).verify(
                base64.b64decode(row["signature_b64"]), cert_hash.encode("ascii")
            )
        except (InvalidSignature, ValueError, KeyError, TypeError):
            return None, "signature_invalid"
        return body, "ok"

    def verify(
        self,
        cert_id: str,
        *,
        action: str | None = None,
        at: datetime | None = None,
    ) -> dict[str, Any]:
        """Verify a certificate and its whole chain up to the pinned anchor."""
        now = at if at is not None else datetime.now(UTC)
        chain: list[str] = []
        current_id: str | None = cert_id
        child: dict[str, Any] | None = None
        leaf: dict[str, Any] | None = None

        def deny(reason: str) -> dict[str, Any]:
            return {"valid": False, "cert_id": cert_id, "reason": reason, "chain": chain}

        while current_id is not None:
            if current_id in chain or len(chain) > MAX_PATH_LEN:
                return deny("chain_too_long")
            row = self._row(current_id)
            if row is None:
                return deny("unknown_certificate")
            chain.append(current_id)
            body, reason = self._check_integrity(row)
            if body is None:
                return deny(reason)
            if row["revoked_at"] is not None:
                return deny("revoked" if len(chain) == 1 else "ancestor_revoked")
            if body["kernel_id"] != self.kernel_id:
                return deny("kernel_mismatch")
            if not _parse(body["issued_at"]) <= now < _parse(body["not_after"]):
                return deny("expired" if now >= _parse(body["not_after"]) else "not_yet_valid")
            if child is not None:
                # The child must be signed by this certificate's subject key and
                # may only narrow it.
                if child["issuer_public_key_b64"] != body["subject_public_key_b64"]:
                    return deny("issuer_key_mismatch")
                if not set(child["actions"]) <= set(body["actions"]):
                    return deny("actions_exceed_parent")
                if SCOPE_RANK.get(child["scope"], 99) > SCOPE_RANK.get(body["scope"], -1):
                    return deny("scope_exceeds_parent")
                if child["max_path_len"] >= body["max_path_len"]:
                    return deny("path_len_exceeds_parent")
                if _parse(child["not_after"]) > _parse(body["not_after"]):
                    return deny("expiry_exceeds_parent")
            if leaf is None:
                leaf = body
            child = body
            current_id = body["issuer_cert_id"]

        # Root reached: it must be signed by the pinned lineage key.
        if child is None or child["issuer_public_key_b64"] != self.anchor_public_key_b64:
            return deny("untrusted_root")
        if action is not None and action not in leaf["actions"]:
            return deny("action_not_allowed")
        return {
            "valid": True,
            "cert_id": cert_id,
            "reason": "ok",
            "chain": chain,
            "agent_id": leaf["agent_id"],
            "scope": leaf["scope"],
            "certificate": leaf,
        }

    def authorize(self, cert_id: str, action: str, *, actor: str = "agent_identity") -> dict[str, Any]:
        """Verify for an action; record and raise on denial."""
        verdict = self.verify(cert_id, action=action)
        if not verdict["valid"]:
            self.ledger.append(
                "agent_certificate_denied",
                {"cert_id": cert_id, "action": action, "reason": verdict["reason"]},
                actor=actor,
            )
            raise AgentCertificateDenied(f"Agent certificate denied: {verdict['reason']}")
        return verdict

    def verify_action(
        self, cert_id: str, action: str, digest: str, signature_b64: str
    ) -> dict[str, Any]:
        """Check that the certificate allows ``action`` and its key signed ``digest``."""
        verdict = self.verify(cert_id, action=action)
        if not verdict["valid"]:
            return verdict
        try:
            _load_public(verdict["certificate"]["subject_public_key_b64"]).verify(
                base64.b64decode(signature_b64, validate=True), digest.encode("ascii")
            )
        except (InvalidSignature, ValueError, TypeError):
            return {**verdict, "valid": False, "reason": "action_signature_invalid"}
        return verdict

    def get(self, cert_id: str) -> dict[str, Any] | None:
        row = self._row(cert_id)
        if row is None:
            return None
        return {
            **json.loads(row["body_json"]),
            "cert_hash": row["cert_hash"],
            "revoked_at": row["revoked_at"],
            "revocation_reason": row["revocation_reason"],
        }

    def list_certificates(self) -> list[dict[str, Any]]:
        rows = self.database.connection.execute(
            "SELECT cert_id FROM agent_certificates ORDER BY seq"
        ).fetchall()
        return [self.get(row["cert_id"]) for row in rows]

    def verify_store(self) -> dict[str, Any]:
        """Integrity of every stored certificate, independent of time and revocation."""
        rows = self.database.connection.execute(
            "SELECT * FROM agent_certificates ORDER BY seq"
        ).fetchall()
        anchor = self.anchor_public_key_b64
        by_id: dict[str, dict[str, Any]] = {}
        for row in rows:
            body, reason = self._check_integrity(row)
            if body is None:
                return {"valid": False, "checked": len(by_id), "failed_cert_id": row["cert_id"], "reason": reason}
            parent = by_id.get(body["issuer_cert_id"]) if body["issuer_cert_id"] else None
            expected_issuer = parent["subject_public_key_b64"] if parent else anchor
            if body["issuer_cert_id"] and parent is None:
                return {"valid": False, "checked": len(by_id), "failed_cert_id": row["cert_id"], "reason": "unknown_issuer"}
            if body["issuer_public_key_b64"] != expected_issuer:
                return {"valid": False, "checked": len(by_id), "failed_cert_id": row["cert_id"], "reason": "untrusted_issuer"}
            by_id[body["cert_id"]] = body
        return {"valid": True, "checked": len(by_id)}
