"""Off-host anchors for the Chrono-Scribe ledger.

A local hash chain, and checkpoints signed with a key on the same host, can
be rewritten by anyone with write access to that host. Anchors close that
gap by exporting a signed binding of the chain tip to a custody store that
lives somewhere else, such as the ``anchor-custody`` repository. Verification
then reads the anchors and the trusted public keys from custody, never from
the ledger database, so a rewritten ledger cannot also rewrite the evidence
it is checked against.

Anchor record (one canonical-JSON line in ``anchors.jsonl``)::

    format, ledger_id, anchor_index, genesis_event_hash, tip_seq,
    tip_event_id, tip_hash, event_count, prev_anchor_hash, anchored_at,
    public_key_b64, anchor_hash, signature_b64

``anchor_hash`` is SHA-256 over the canonical JSON of every other field
except ``signature_b64``, and ``signature_b64`` is the Ed25519 signature over
``anchor_hash``. ``prev_anchor_hash`` links each anchor to the one before, so
custody is itself a hash chain and a dropped or reordered anchor is caught.

Custody store layout, one directory per ledger::

    <custody>/<ledger_id>/
        anchors.jsonl      append-only; the record of truth
        trusted_keys.txt   one base64 Ed25519 public key per line
        manifest.json      convenience summary, rebuilt on every seal

Anchors disclose hashes, event ids and a public key only: no payloads, no
private keys. Signing goes through the ``AnchorSigner`` protocol so the key
can later move to a hardware token or a separate signer service without
changing this module.

Verdicts and CLI exit codes:

- ``VERIFIED-TO-ANCHOR`` (0): the chain is intact and every anchor matches.
- ``CHAIN-ONLY`` (0): the chain is intact but custody holds no anchors yet.
- ``ANCHOR MISMATCH`` (3): a validly signed anchor disagrees with the ledger,
  including a ledger rolled back below an anchored tip. Fail closed.
- ``CHAIN INVALID`` (4): the ledger's own hash chain does not verify.
- ``CUSTODY INVALID`` (5): the custody store is broken: a bad anchor hash or
  link, a gap in indices, a bad signature, or a key not in the trusted set.
"""
from __future__ import annotations

import base64
import bisect
import json
import os
from pathlib import Path
from typing import Any, Iterable, Protocol

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from .errors import LoomVerathError
from .ledger import GENESIS_HASH, ChronoScribeLedger
from .utils import canonical_json, sha256_hex, utc_now

ANCHOR_FORMAT = "loom-verath-anchor/1"

VERIFIED = "VERIFIED-TO-ANCHOR"
CHAIN_ONLY = "CHAIN-ONLY"
MISMATCH = "ANCHOR MISMATCH"
CHAIN_INVALID = "CHAIN INVALID"
CUSTODY_INVALID = "CUSTODY INVALID"

EXIT_CODES = {VERIFIED: 0, CHAIN_ONLY: 0, MISMATCH: 3, CHAIN_INVALID: 4, CUSTODY_INVALID: 5}


class AnchorError(LoomVerathError):
    """An anchor could not be sealed without weakening custody."""


class AnchorSigner(Protocol):
    """Anything that can sign anchor hashes with an Ed25519 key."""

    public_key_b64: str

    def sign(self, message: bytes) -> bytes: ...


class LocalKeySigner:
    """Signs with an Ed25519 private key held in this process.

    This is the single-host starting point. A hardware-token or remote
    signer only needs the same two members.
    """

    def __init__(self, private_key: Ed25519PrivateKey):
        self._private_key = private_key
        public_raw = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.public_key_b64 = base64.b64encode(public_raw).decode("ascii")

    def sign(self, message: bytes) -> bytes:
        return self._private_key.sign(message)


def _anchor_body(record: dict[str, Any]) -> dict[str, Any]:
    return {
        key: value
        for key, value in record.items()
        if key not in ("anchor_hash", "signature_b64")
    }


def compute_anchor_hash(record: dict[str, Any]) -> str:
    """SHA-256 over the canonical JSON of the anchor's signed fields."""
    return sha256_hex(canonical_json(_anchor_body(record)))


def _signature_ok(public_key_b64: str, signature_b64: str, anchor_hash: str) -> bool:
    try:
        public_key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
        public_key.verify(base64.b64decode(signature_b64), anchor_hash.encode("ascii"))
        return True
    except Exception:
        return False


class CustodyStore:
    """File-based custody store for one ledger's anchors."""

    def __init__(self, custody_dir: str | Path, ledger_id: str):
        if not ledger_id or "/" in ledger_id or ledger_id in (".", ".."):
            raise ValueError("ledger_id must be a single path segment")
        self.ledger_id = ledger_id
        self.path = Path(custody_dir) / ledger_id
        self.anchors_path = self.path / "anchors.jsonl"
        self.keys_path = self.path / "trusted_keys.txt"
        self.manifest_path = self.path / "manifest.json"

    def anchors(self) -> list[dict[str, Any]]:
        if not self.anchors_path.exists():
            return []
        lines = self.anchors_path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def trusted_keys(self) -> list[str]:
        if not self.keys_path.exists():
            return []
        lines = self.keys_path.read_text(encoding="utf-8").splitlines()
        return [line.strip() for line in lines if line.strip() and not line.startswith("#")]

    def add_trusted_key(self, public_key_b64: str) -> None:
        """Trust a key. Only call this where the custody store itself lives."""
        base64.b64decode(public_key_b64, validate=True)
        if public_key_b64 in self.trusted_keys():
            return
        self.path.mkdir(parents=True, exist_ok=True)
        with self.keys_path.open("a", encoding="utf-8") as handle:
            handle.write(public_key_b64 + "\n")

    def append(self, record: dict[str, Any]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        with self.anchors_path.open("a", encoding="utf-8") as handle:
            handle.write(canonical_json(record) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._write_manifest()

    def status(self) -> dict[str, Any]:
        anchors = self.anchors()
        last = anchors[-1] if anchors else None
        return {
            "ledger_id": self.ledger_id,
            "custody_dir": str(self.path),
            "anchor_count": len(anchors),
            "trusted_key_count": len(self.trusted_keys()),
            "last_anchor": (
                {
                    "anchor_index": last["anchor_index"],
                    "tip_seq": last["tip_seq"],
                    "event_count": last["event_count"],
                    "tip_hash": last["tip_hash"],
                    "anchor_hash": last["anchor_hash"],
                    "anchored_at": last["anchored_at"],
                }
                if last
                else None
            ),
        }

    def _write_manifest(self) -> None:
        self.manifest_path.write_text(canonical_json(self.status()) + "\n", encoding="utf-8")


def _ledger_rows(ledger: ChronoScribeLedger) -> dict[int, tuple[str, str]]:
    rows = ledger.database.connection.execute(
        "SELECT seq, event_id, event_hash FROM ledger ORDER BY seq"
    ).fetchall()
    return {row["seq"]: (row["event_id"], row["event_hash"]) for row in rows}


def _verdict(verdict: str, **details: Any) -> dict[str, Any]:
    return {"verdict": verdict, "exit_code": EXIT_CODES[verdict], **details}


def verify_custody_chain(
    store: CustodyStore, trusted_public_keys: Iterable[str]
) -> dict[str, Any] | None:
    """Check custody on its own. Returns a CUSTODY INVALID verdict, or None if sound."""
    trusted = frozenset(trusted_public_keys)
    previous_hash = GENESIS_HASH
    previous_count = 0
    for position, record in enumerate(store.anchors()):
        fail = None
        if record.get("format") != ANCHOR_FORMAT:
            fail = "unknown_format"
        elif record.get("ledger_id") != store.ledger_id:
            fail = "ledger_id_mismatch"
        elif record.get("anchor_index") != position:
            fail = "anchor_index_gap"
        elif record.get("prev_anchor_hash") != previous_hash:
            fail = "prev_anchor_hash_mismatch"
        elif record.get("anchor_hash") != compute_anchor_hash(record):
            fail = "anchor_hash_mismatch"
        elif record.get("public_key_b64") not in trusted:
            fail = "untrusted_key"
        elif not _signature_ok(
            record["public_key_b64"], record.get("signature_b64", ""), record["anchor_hash"]
        ):
            fail = "signature_invalid"
        elif record.get("event_count", 0) < previous_count:
            fail = "event_count_decreased"
        if fail:
            return _verdict(CUSTODY_INVALID, reason=fail, anchor_index=position)
        previous_hash = record["anchor_hash"]
        previous_count = record["event_count"]
    return None


def verify(
    ledger: ChronoScribeLedger,
    store: CustodyStore,
    *,
    trusted_public_keys: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Verify the ledger against every anchor in custody.

    Trusted keys come from ``trusted_public_keys`` when given, otherwise from
    the custody store's ``trusted_keys.txt``. Keys stored in the ledger
    database or inside an anchor record are never trusted on their own.
    """
    chain = ledger.verify_full()
    if not chain["valid"]:
        return _verdict(CHAIN_INVALID, chain=chain)
    anchors = store.anchors()
    if not anchors:
        return _verdict(CHAIN_ONLY, reason="custody holds no anchors", event_count=chain["checked"])
    trusted = list(trusted_public_keys) if trusted_public_keys is not None else store.trusted_keys()
    if not trusted:
        return _verdict(CUSTODY_INVALID, reason="no_trusted_keys")
    custody_failure = verify_custody_chain(store, trusted)
    if custody_failure is not None:
        return custody_failure

    rows = _ledger_rows(ledger)
    seqs = sorted(rows)
    genesis = rows[seqs[0]] if seqs else None
    for record in anchors:
        index = record["anchor_index"]
        if genesis is None or genesis[1] != record["genesis_event_hash"]:
            return _verdict(MISMATCH, reason="genesis_mismatch", anchor_index=index)
        row = rows.get(record["tip_seq"])
        if row is None:
            return _verdict(MISMATCH, reason="ledger_rolled_back", anchor_index=index)
        if row != (record["tip_event_id"], record["tip_hash"]):
            return _verdict(MISMATCH, reason="tip_mismatch", anchor_index=index)
        count = bisect.bisect_right(seqs, record["tip_seq"])
        if count != record["event_count"]:
            return _verdict(MISMATCH, reason="event_count_mismatch", anchor_index=index)

    last = anchors[-1]
    return _verdict(
        VERIFIED,
        anchor_index=last["anchor_index"],
        anchored_count=last["event_count"],
        unanchored_tail=len(rows) - last["event_count"],
        anchors_checked=len(anchors),
    )


def seal(
    ledger: ChronoScribeLedger,
    store: CustodyStore,
    signer: AnchorSigner,
    *,
    bootstrap_trust: bool = False,
) -> dict[str, Any]:
    """Append an anchor for the ledger's current tip.

    Refuses to anchor when the ledger or custody does not verify, so a broken
    chain is never extended. Idempotent when the tip is already anchored.
    The signer's key must already be trusted by the store; pass
    ``bootstrap_trust=True`` only for the very first seal of an empty store.
    """
    trusted = store.trusted_keys()
    if not trusted:
        if not bootstrap_trust or store.anchors():
            raise AnchorError(
                "custody store trusts no keys; add the signer's public key to "
                "trusted_keys.txt where custody lives, or bootstrap an empty store"
            )
        store.add_trusted_key(signer.public_key_b64)
        trusted = store.trusted_keys()
    if signer.public_key_b64 not in trusted:
        raise AnchorError("signer key is not in the custody store's trusted keys")

    current = verify(ledger, store, trusted_public_keys=trusted)
    if current["verdict"] not in (VERIFIED, CHAIN_ONLY):
        raise AnchorError(f"refusing to seal: {current['verdict']} ({current.get('reason')})")

    rows = _ledger_rows(ledger)
    if not rows:
        raise AnchorError("cannot anchor an empty ledger")
    tip_seq = max(rows)
    tip_event_id, tip_hash = rows[tip_seq]
    anchors = store.anchors()
    if anchors and anchors[-1]["tip_hash"] == tip_hash:
        return {"result": "no_change", "reason": "tip already anchored", **store.status()}

    record: dict[str, Any] = {
        "format": ANCHOR_FORMAT,
        "ledger_id": store.ledger_id,
        "anchor_index": len(anchors),
        "genesis_event_hash": rows[min(rows)][1],
        "tip_seq": tip_seq,
        "tip_event_id": tip_event_id,
        "tip_hash": tip_hash,
        "event_count": len(rows),
        "prev_anchor_hash": anchors[-1]["anchor_hash"] if anchors else GENESIS_HASH,
        "anchored_at": utc_now(),
        "public_key_b64": signer.public_key_b64,
    }
    record["anchor_hash"] = compute_anchor_hash(record)
    record["signature_b64"] = base64.b64encode(
        signer.sign(record["anchor_hash"].encode("ascii"))
    ).decode("ascii")
    store.append(record)
    return {"result": "anchored", "anchor": record}
