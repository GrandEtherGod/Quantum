"""Sealed agent registry: one ratified record of what each agent may do.

* An entry states an agent's tier, capabilities, limits and supervisors. It is
  never edited. A change is a new revision that supersedes the old one.
* Entries load dormant (``proposed``). Every change that grants or restores
  authority needs a signature from the *ring*: an Ed25519 key held outside the
  runtime, of which only the public half is pinned here.
* The ring signs a statement that binds the operation, the kernel, the exact
  entry hash and the entry's lifecycle counter, so a signature cannot be moved
  to another entry, another runtime or a later moment.
* Lookup is by exact id. A near miss is refused and recorded, never guessed.
* Every change is sealed in the Chrono-Scribe ledger inside the same
  transaction as the row, and ``replay`` rebuilds the table from the ledger.

This module is an overlay. The core runtime does not import it.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .agent_identity import (
    MAX_ACTIONS,
    MAX_TTL_SECONDS,
    AgentCertificateAuthority,
    AgentCredential,
    _load_public,
    _raw_public,
)
from .errors import CapabilityDenied
from .utils import canonical_json, load_json, sha256_hex, utc_now

if TYPE_CHECKING:  # pragma: no cover
    import sqlite3

    from .runtime import LoomVerathRuntime

RATIFIER = "ratifier"
VERIFIER = "verath:verifier"
TIERS = ("orchestrator", "lead", "specialist", "restricted")
STATUSES = ("proposed", "active", "suspended", "superseded", "struck")
# operation -> statuses it may start from
RING_OPERATIONS = {
    "ratify": ("proposed", "active"),
    "supersede": ("proposed", "active", "suspended"),
    "reinstate": ("suspended",),
    "strike": ("proposed", "active", "suspended"),
}
ENTRY_FIELDS = {
    "entry_id": str,
    "number": int,
    "name": str,
    "aliases": list,
    "ranks": list,
    "legions": int,
    "tier": str,
    "capabilities": list,
    "runtime_actions": list,
    "resource_note": str,
    "constraints": str,
    "approval_rule": str,
    "supervisors": list,
    "derived": list,
}


class RegistryDenied(CapabilityDenied):
    """The registry refused an operation or a lookup."""


@dataclass(frozen=True)
class RatifierKey:
    """The ring. Keep the private key off this host; only its public half is pinned."""

    private_key: Ed25519PrivateKey

    @classmethod
    def generate(cls) -> "RatifierKey":
        return cls(Ed25519PrivateKey.generate())

    @classmethod
    def load(cls, path: Path) -> "RatifierKey":
        key = serialization.load_pem_private_key(Path(path).read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise ValueError("The ring must be an Ed25519 private key.")
        return cls(key)

    def write(self, path: Path) -> None:
        """Write with owner-only permissions; refuse to overwrite."""
        descriptor = os.open(Path(path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(
                self.private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )

    @property
    def public_key_b64(self) -> str:
        return _raw_public(self.private_key.public_key())

    def sign(self, statement: dict[str, Any]) -> str:
        digest = sha256_hex(canonical_json(statement))
        return base64.b64encode(self.private_key.sign(digest.encode("ascii"))).decode("ascii")


def ring_signature_valid(public_key_b64: str, statement: dict[str, Any], signature_b64: str) -> bool:
    try:
        _load_public(public_key_b64).verify(
            base64.b64decode(signature_b64, validate=True),
            sha256_hex(canonical_json(statement)).encode("ascii"),
        )
    except (InvalidSignature, ValueError, TypeError):
        return False
    return True


def validate_entry(entry: Any) -> dict[str, Any]:
    """Check one entry field by field. Returns a clean copy or raises ``ValueError``."""
    if not isinstance(entry, dict) or set(entry) != set(ENTRY_FIELDS):
        raise ValueError("An entry must have exactly the registry fields.")
    for name, kind in ENTRY_FIELDS.items():
        value = entry[name]
        if not isinstance(value, kind) or isinstance(value, bool):
            raise ValueError(f"Entry field {name} must be {kind.__name__}.")
        if kind is list and not all(isinstance(item, str) and item for item in value):
            raise ValueError(f"Entry field {name} must hold non-empty strings.")
    AgentCertificateAuthority._check_agent_id(entry["entry_id"])
    if not entry["entry_id"].isascii():
        raise ValueError("entry_id must be ASCII.")
    if entry["tier"] not in TIERS:
        raise ValueError(f"tier must be one of {TIERS}")
    if entry["legions"] < 1:
        raise ValueError("legions must be positive.")
    if not entry["capabilities"] or len(set(entry["capabilities"])) != len(entry["capabilities"]):
        raise ValueError("capabilities must be a non-empty list without duplicates.")
    actions = set(entry["capabilities"]) | set(entry["runtime_actions"])
    if len(actions) > MAX_ACTIONS or any(len(item) > 64 or "*" in item for item in actions):
        raise ValueError("Too many actions, or a wildcard or oversized action.")
    if entry["tier"] == "restricted" and "model.request" in actions:
        raise ValueError("A restricted entry may not use a model.")
    if not entry["supervisors"]:
        raise ValueError("Every entry needs a supervisor.")
    return json.loads(canonical_json(entry))


def entry_hash(entry: dict[str, Any], revision: int) -> str:
    return sha256_hex(canonical_json({"entry": entry, "revision": revision}))


class AgentRegistry:
    def __init__(self, runtime: "LoomVerathRuntime"):
        self.runtime = runtime
        self.database = runtime.database
        self.ledger = runtime.ledger
        self.certs = runtime.agent_certs
        self.catalogue = load_json(runtime.config_dir / "agent_catalogue.json")
        self.tier_limits: dict[str, dict[str, Any]] = self.catalogue["tiers"]

    # -- the ring -------------------------------------------------------
    def _pin_events(self) -> list[dict[str, Any]]:
        rows = self.database.connection.execute(
            "SELECT payload_json FROM ledger WHERE event_type='ratifier_pinned' ORDER BY seq"
        ).fetchall()
        return [json.loads(row["payload_json"]) for row in rows]

    def ratifier_public_key(self) -> str | None:
        """The pinned key. Each change after the first must be signed by the key before it."""
        current: str | None = None
        for index, pin in enumerate(self._pin_events()):
            if index == 0:
                current = pin["public_key_b64"]
                continue
            statement = self._rotation_statement(current, pin["public_key_b64"], index)
            if not ring_signature_valid(current, statement, pin.get("signature_b64") or ""):
                raise RegistryDenied("The ratifier pin history is not valid.")
            current = pin["public_key_b64"]
        return current

    def _rotation_statement(self, old: str | None, new: str, index: int) -> dict[str, Any]:
        return {
            "operation": "rotate_ring",
            "kernel_id": self.certs.kernel_id,
            "old": old,
            "new": new,
            "index": index,
        }

    def pin_ratifier(self, public_key_b64: str, *, signed_by: RatifierKey | None = None) -> None:
        """Pin the ring's public key. The first pin is trusted on first use."""
        _load_public(public_key_b64)
        current = self.ratifier_public_key()
        payload: dict[str, Any] = {"public_key_b64": public_key_b64, "signature_b64": None}
        if current is not None:
            if current == public_key_b64:
                return
            statement = self._rotation_statement(current, public_key_b64, len(self._pin_events()))
            if signed_by is None or signed_by.public_key_b64 != current:
                raise RegistryDenied("Changing the ring needs a signature from the current ring.")
            payload["signature_b64"] = signed_by.sign(statement)
        self.ledger.append("ratifier_pinned", payload, actor=RATIFIER)

    def check_ring(self, statement: dict[str, Any], signature_b64: str) -> None:
        pinned = self.ratifier_public_key()
        if pinned is None:
            raise RegistryDenied("No ring is pinned. Run ring-init first.")
        if not ring_signature_valid(pinned, statement, signature_b64):
            raise RegistryDenied("The ring signature is not valid for this exact statement.")

    # -- rows -----------------------------------------------------------
    def _row(self, entry_id: str) -> "sqlite3.Row | None":
        """Latest revision of an entry."""
        return self.database.connection.execute(
            "SELECT * FROM agent_registry_entries WHERE entry_id=? ORDER BY revision DESC LIMIT 1",
            (entry_id,),
        ).fetchone()

    @staticmethod
    def _to_dict(row: "sqlite3.Row") -> dict[str, Any]:
        return {
            "entry": json.loads(row["entry_json"]),
            "entry_id": row["entry_id"],
            "revision": row["revision"],
            "entry_hash": row["entry_hash"],
            "status": row["status"],
            "counter": row["counter"],
            "failures": row["failures"],
            "cert_id": row["cert_id"],
            "updated_at": row["updated_at"],
        }

    def _seal(
        self,
        connection: "sqlite3.Connection",
        event: str,
        row: dict[str, Any],
        *,
        actor: str,
        **extra: Any,
    ) -> None:
        self.ledger.append(
            event,
            {
                "entry_id": row["entry_id"],
                "revision": row["revision"],
                "entry_hash": row["entry_hash"],
                "status": row["status"],
                "counter": row["counter"],
                "failures": row["failures"],
                "cert_id": row["cert_id"],
                **extra,
            },
            session_id=f"registry:{row['entry_id']}",
            actor=actor,
            connection=connection,
        )

    def _insert(self, connection: "sqlite3.Connection", entry: dict[str, Any], revision: int, counter: int) -> dict[str, Any]:
        row = {
            "entry_id": entry["entry_id"],
            "revision": revision,
            "entry_hash": entry_hash(entry, revision),
            "status": "proposed",
            "counter": counter,
            "failures": 0,
            "cert_id": None,
        }
        connection.execute(
            """
            INSERT INTO agent_registry_entries(
                entry_id, revision, entry_json, entry_hash, status, counter, failures, updated_at
            ) VALUES (?, ?, ?, ?, 'proposed', ?, 0, ?)
            """,
            (entry["entry_id"], revision, canonical_json(entry), row["entry_hash"], counter, utc_now()),
        )
        return row

    # -- proposals ------------------------------------------------------
    def _check_supervision(self, candidates: list[dict[str, Any]]) -> None:
        """The graph must have no cycles and every path must end at the ratifier."""
        edges: dict[str, list[str]] = {VERIFIER: [RATIFIER], RATIFIER: []}
        for item in self.list_entries():
            if item["status"] not in {"struck", "superseded"}:
                edges[item["entry_id"]] = item["entry"]["supervisors"]
        for entry in candidates:
            edges[entry["entry_id"]] = entry["supervisors"]
        done: set[str] = set()

        def walk(node: str, path: tuple[str, ...]) -> None:
            if node in path:
                raise RegistryDenied(f"Supervision cycle through {node}.")
            if node in done:
                return
            if node not in edges:
                raise RegistryDenied(f"Unknown supervisor {node}.")
            for parent in edges[node]:
                walk(parent, (*path, node))
            done.add(node)

        for node in edges:
            walk(node, ())

    def propose(self, entry: dict[str, Any], *, actor: str = "founder") -> dict[str, Any]:
        return self.propose_many([entry], actor=actor)[0]

    def propose_many(self, entries: list[dict[str, Any]], *, actor: str = "founder") -> list[dict[str, Any]]:
        cleaned = [validate_entry(entry) for entry in entries]
        ids = [entry["entry_id"] for entry in cleaned]
        if len(set(ids)) != len(ids) or any(self._row(item) is not None for item in ids):
            raise RegistryDenied("An entry with that id already exists; supersede it instead.")
        self._check_supervision(cleaned)
        with self.database.transaction() as connection:
            for entry in cleaned:
                row = self._insert(connection, entry, 1, 0)
                self._seal(connection, "registry_proposed", row, actor=actor)
        return [self.get(item) for item in ids]

    def load_catalogue(self) -> int:
        """Load every catalogue entry that is not present yet. All arrive dormant."""
        missing = [entry for entry in self.catalogue["entries"] if self._row(entry["entry_id"]) is None]
        if missing:
            self.propose_many(missing, actor="catalogue")
        return len(missing)

    # -- ring-signed changes --------------------------------------------
    def statement(
        self,
        operation: str,
        entry_id: str,
        *,
        ttl_seconds: int = MAX_TTL_SECONDS,
        new_entry: dict[str, Any] | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Build the exact statement the ring must sign for an operation."""
        current = self.get(entry_id)
        if operation not in RING_OPERATIONS:
            raise ValueError(f"Unknown operation {operation!r}")
        if current["status"] not in RING_OPERATIONS[operation]:
            raise RegistryDenied(f"Cannot {operation} an entry that is {current['status']}.")
        target = current["entry_hash"]
        if operation == "supersede":
            if new_entry is None:
                raise ValueError("supersede needs the new entry.")
            target = entry_hash(validate_entry(new_entry), current["revision"] + 1)
        return {
            "operation": operation,
            "kernel_id": self.certs.kernel_id,
            "entry_id": entry_id,
            "entry_hash": target,
            "counter": current["counter"],
            "ttl_seconds": ttl_seconds if operation in {"ratify", "reinstate"} else None,
            "reason": reason[:200],
        }

    def _checked(self, operation: str, entry_id: str, ring: RatifierKey | None, signature_b64: str | None, **options: Any):
        statement = self.statement(operation, entry_id, **options)
        signature = ring.sign(statement) if ring is not None else signature_b64
        try:
            self.check_ring(statement, signature or "")
        except RegistryDenied as exc:
            self.ledger.append(
                "registry_refused",
                {"entry_id": entry_id, "operation": operation, "reason": str(exc)},
                actor="agent_registry",
            )
            raise
        self._verified_row(entry_id)
        return statement, signature

    def _change(self, statement: dict[str, Any], signature: str, status: str, *, failures: int | None = None,
                cert_id: str | None = None) -> None:
        entry_id = statement["entry_id"]
        with self.database.transaction() as connection:
            row = self._to_dict(self._row(entry_id))
            if row["counter"] != statement["counter"]:
                raise RegistryDenied("The entry changed after this statement was built.")
            row.update(status=status, counter=row["counter"] + 1, cert_id=cert_id)
            if failures is not None:
                row["failures"] = failures
            connection.execute(
                "UPDATE agent_registry_entries SET status=?, counter=?, failures=?, cert_id=?, updated_at=? "
                "WHERE entry_id=? AND revision=?",
                (status, row["counter"], row["failures"], cert_id, utc_now(), entry_id, row["revision"]),
            )
            self._seal(connection, f"registry_{statement['operation']}", row, actor=RATIFIER,
                       statement=statement, signature_b64=signature)

    def _grant(self, operation: str, entry_id: str, ring, signature_b64, ttl_seconds: int, reason: str) -> AgentCredential:
        statement, signature = self._checked(
            operation, entry_id, ring, signature_b64, ttl_seconds=ttl_seconds, reason=reason
        )
        current = self.get(entry_id)
        entry = current["entry"]
        self._check_supervision([entry])
        credential = self.certs.issue(
            agent_id=entry_id,
            actions=sorted({*entry["capabilities"], *entry["runtime_actions"]}),
            ttl_seconds=ttl_seconds,
            max_path_len=1,
            actor=RATIFIER,
        )
        try:
            self._change(statement, signature, "active", failures=0, cert_id=credential.cert_id)
        except Exception:
            self.certs.revoke(credential.cert_id, actor=RATIFIER, reason="ratification_failed")
            raise
        if current["cert_id"]:
            self.certs.revoke(current["cert_id"], actor=RATIFIER, reason=f"replaced_by_{operation}")
        return credential

    def ratify(self, entry_id: str, ring: RatifierKey | None = None, *, signature_b64: str | None = None,
               ttl_seconds: int = MAX_TTL_SECONDS, reason: str = "") -> AgentCredential:
        """Activate (or renew) an entry. Returns the agent's credential, which is never stored."""
        return self._grant("ratify", entry_id, ring, signature_b64, ttl_seconds, reason)

    def reinstate(self, entry_id: str, ring: RatifierKey | None = None, *, signature_b64: str | None = None,
                  ttl_seconds: int = MAX_TTL_SECONDS, reason: str = "") -> AgentCredential:
        """Clear a suspension and the failure count."""
        return self._grant("reinstate", entry_id, ring, signature_b64, ttl_seconds, reason)

    def strike(self, entry_id: str, ring: RatifierKey | None = None, *, signature_b64: str | None = None,
               reason: str = "") -> dict[str, Any]:
        """Retire an entry for good."""
        statement, signature = self._checked("strike", entry_id, ring, signature_b64, reason=reason)
        cert_id = self.get(entry_id)["cert_id"]
        self._change(statement, signature, "struck")
        if cert_id:
            self.certs.revoke(cert_id, actor=RATIFIER, reason="struck")
        return self.get(entry_id)

    def supersede(self, entry_id: str, new_entry: dict[str, Any], ring: RatifierKey | None = None, *,
                  signature_b64: str | None = None, reason: str = "") -> dict[str, Any]:
        """Replace an entry with a new revision, which still has to be ratified."""
        cleaned = validate_entry(new_entry)
        if cleaned["entry_id"] != entry_id:
            raise ValueError("A new revision must keep the entry id.")
        statement, signature = self._checked(
            "supersede", entry_id, ring, signature_b64, new_entry=cleaned, reason=reason
        )
        self._check_supervision([cleaned])
        with self.database.transaction() as connection:
            old = self._to_dict(self._row(entry_id))
            if old["counter"] != statement["counter"]:
                raise RegistryDenied("The entry changed after this statement was built.")
            old_cert = old["cert_id"]
            old.update(status="superseded", counter=old["counter"] + 1, cert_id=None)
            connection.execute(
                "UPDATE agent_registry_entries SET status='superseded', counter=?, cert_id=NULL, updated_at=? "
                "WHERE entry_id=? AND revision=?",
                (old["counter"], utc_now(), entry_id, old["revision"]),
            )
            self._seal(connection, "registry_supersede", old, actor=RATIFIER,
                       statement=statement, signature_b64=signature)
            new = self._insert(connection, cleaned, old["revision"] + 1, old["counter"] + 1)
            self._seal(connection, "registry_proposed", new, actor=RATIFIER)
        if old_cert:
            self.certs.revoke(old_cert, actor=RATIFIER, reason="superseded")
        return self.get(entry_id)

    # -- changes that only remove authority ------------------------------
    def suspend(self, entry_id: str, *, actor: str, reason: str) -> dict[str, Any]:
        """Stop an agent now. Needs no ring, because it only takes authority away."""
        cert_id = self.get(entry_id)["cert_id"]
        self._tighten(entry_id, "registry_suspended", status="suspended", failures=None, actor=actor, reason=reason)
        if cert_id:
            self.certs.revoke(cert_id, actor=actor, reason="suspended")
        return self.get(entry_id)

    def record_failure(self, entry_id: str, *, session_id: str) -> dict[str, Any]:
        """Tighten an entry after a failed verification; the third failure suspends it."""
        failures = self.get(entry_id)["failures"] + 1
        self._tighten(entry_id, "registry_failure_recorded", status=None, failures=failures,
                      actor=VERIFIER, reason=f"session {session_id}")
        if failures >= 3 and self.get(entry_id)["status"] == "active":
            return self.suspend(entry_id, actor=VERIFIER, reason="three_failed_verifications")
        return self.get(entry_id)

    def _tighten(self, entry_id: str, event: str, *, status: str | None, failures: int | None, actor: str, reason: str) -> None:
        with self.database.transaction() as connection:
            row = self._to_dict(self._row(entry_id))
            if status == "suspended" and row["status"] != "active":
                raise RegistryDenied(f"Cannot suspend an entry that is {row['status']}.")
            row["counter"] += 1
            if status is not None:
                row["status"] = status
            if failures is not None:
                row["failures"] = failures
            connection.execute(
                "UPDATE agent_registry_entries SET status=?, counter=?, failures=?, updated_at=? "
                "WHERE entry_id=? AND revision=?",
                (row["status"], row["counter"], row["failures"], utc_now(), entry_id, row["revision"]),
            )
            self._seal(connection, event, row, actor=actor, reason=reason[:200])

    # -- lookup ---------------------------------------------------------
    def get(self, entry_id: str) -> dict[str, Any]:
        """Exact id only. A miss is recorded and refused, never matched to something close."""
        row = self._row(entry_id) if isinstance(entry_id, str) else None
        if row is None:
            self.ledger.append(
                "registry_refused",
                {"entry_id": str(entry_id)[:64], "operation": "get", "reason": "unknown_entry"},
                actor="agent_registry",
            )
            raise RegistryDenied(f"Unknown entry {str(entry_id)[:64]!r}. Names must match exactly.")
        return self._to_dict(row)

    def list_entries(self) -> list[dict[str, Any]]:
        """Latest revision of every entry, in catalogue order."""
        rows = self.database.connection.execute(
            """
            SELECT e.* FROM agent_registry_entries e
            JOIN (SELECT entry_id, MAX(revision) AS revision FROM agent_registry_entries GROUP BY entry_id) l
              ON l.entry_id=e.entry_id AND l.revision=e.revision
            ORDER BY e.seq
            """
        ).fetchall()
        return sorted(
            (self._to_dict(row) for row in rows),
            key=lambda item: (item["entry"]["number"], item["entry_id"]),
        )

    def find_by_capability(self, capability: str) -> list[str]:
        return [item["entry_id"] for item in self.list_entries() if capability in item["entry"]["capabilities"]]

    def active(self, entry_id: str) -> dict[str, Any]:
        """The entry if it is active, intact and provably ratified."""
        item = self._verified_row(entry_id)
        if item["status"] != "active":
            raise RegistryDenied(f"Entry {entry_id} is {item['status']}, not active.")
        verdict = self.certs.verify(item["cert_id"]) if item["cert_id"] else {"valid": False, "reason": "no_certificate"}
        if not verdict["valid"]:
            raise RegistryDenied(f"Entry certificate is not valid: {verdict['reason']}")
        for supervisor in item["entry"]["supervisors"]:
            if supervisor not in {VERIFIER, RATIFIER} and self.get(supervisor)["status"] != "active":
                raise RegistryDenied(f"Supervisor {supervisor} is not active.")
        return item

    def limits(self, item: dict[str, Any]) -> dict[str, Any]:
        """Effective limits: the tier's, capped by legions, tightened by failures."""
        tier = self.tier_limits[item["entry"]["tier"]]
        sessions, workers = tier["sessions"], min(item["entry"]["legions"], tier["workers"])
        if item["failures"] >= 1:
            sessions, workers = max(1, sessions // 2), max(1, workers // 2)
        if item["failures"] >= 2:
            sessions = 1
        return {**tier, "sessions": sessions, "workers": workers}

    # -- replay ---------------------------------------------------------
    def _replay_events(self, entry_id: str | None = None) -> dict[tuple[str, int], dict[str, Any]]:
        """Rebuild rows from sealed events, checking every ring signature on the way."""
        self.ratifier_public_key()
        # Range compare instead of LIKE so the (session_id, seq) index is used.
        where, args = ("session_id >= 'registry:' AND session_id < 'registry;'", ())
        if entry_id is not None:
            where, args = "session_id=?", (f"registry:{entry_id}",)
        rows = self.database.connection.execute(
            f"SELECT event_type, payload_json FROM ledger WHERE {where} OR event_type='ratifier_pinned' ORDER BY seq",
            args,
        )
        ring: str | None = None
        state: dict[tuple[str, int], dict[str, Any]] = {}
        latest: dict[str, dict[str, Any]] = {}
        for event in rows.fetchall():
            payload = json.loads(event["payload_json"])
            if event["event_type"] == "ratifier_pinned":
                ring = payload["public_key_b64"]
                continue
            name = payload["entry_id"]
            before = latest.get(name)
            operation = event["event_type"].removeprefix("registry_")
            if payload["counter"] != (before["counter"] + 1 if before else 0):
                raise RegistryDenied(f"Lifecycle of {name} has a gap.")
            if operation in RING_OPERATIONS:
                statement = payload["statement"]
                bound = (statement["operation"], statement["entry_id"], statement["counter"])
                if before is None or bound != (operation, name, before["counter"]) or not ring_signature_valid(
                    ring or "", statement, payload["signature_b64"]
                ):
                    raise RegistryDenied(f"A {operation} of {name} has no valid ring signature.")
                if operation != "supersede" and statement["entry_hash"] != payload["entry_hash"]:
                    raise RegistryDenied(f"A {operation} of {name} was signed for another entry.")
            elif operation == "proposed":
                if payload["status"] != "proposed" or payload["cert_id"]:
                    raise RegistryDenied(f"A proposal of {name} claims authority.")
            elif (
                before is None
                or payload["status"] not in {before["status"], "suspended"}
                or payload["failures"] < before["failures"]
                or payload["cert_id"] != before["cert_id"]
            ):
                raise RegistryDenied(f"An unsigned change to {name} adds authority.")
            latest[name] = payload
            state[(name, payload["revision"])] = {
                key: payload[key] for key in ("entry_hash", "status", "counter", "failures", "cert_id")
            }
        return state

    def _compare(self, item: dict[str, Any], sealed: dict[str, Any] | None) -> str | None:
        if sealed is None:
            return "no_sealed_history"
        if entry_hash(item["entry"], item["revision"]) != item["entry_hash"]:
            return "entry_hash_mismatch"
        for key, value in sealed.items():
            if item[key] != value:
                return f"{key}_differs_from_ledger"
        return None

    def _verified_row(self, entry_id: str) -> dict[str, Any]:
        item = self.get(entry_id)
        problem = self._compare(item, self._replay_events(entry_id).get((entry_id, item["revision"])))
        if problem is not None:
            raise RegistryDenied(f"Entry {entry_id} failed its integrity check: {problem}")
        return item

    def replay(self) -> dict[str, Any]:
        """Rebuild the registry from the ledger and compare it with the table."""
        rows = self.database.connection.execute(
            "SELECT * FROM agent_registry_entries ORDER BY seq"
        ).fetchall()
        try:
            sealed = self._replay_events()
        except (RegistryDenied, KeyError, TypeError) as exc:
            return {"valid": False, "entries": len(rows), "problems": [str(exc)]}
        problems = []
        for row in rows:
            item = self._to_dict(row)
            problem = self._compare(item, sealed.pop((item["entry_id"], item["revision"]), None))
            if problem:
                problems.append(f"{item['entry_id']}: {problem}")
        problems += [f"{name}: row_missing" for name, _ in sealed]
        return {"valid": not problems, "entries": len(rows), "problems": problems}
