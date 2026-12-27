"""Governed agent sessions: five states, seven gates, hard budgets, a provable end.

    invocation -> constraint -> task -> verification -> licensed

A session may also be ``held`` (waiting for the ring), ``refused`` or
``terminated``. The table below is the only source of legal transitions.

    G1 identity   exact id, active and intact entry, request signed by the agent
    G2 office     capability is in the entry and real code is bound to it
    G3 budget     tier limits, counted inside the opening transaction
    G4 scope      files, inputs and lifetime are fixed before work starts
    G5 external   tier approval or an outside call waits for a ring signature
    G6 verify     an independent check decides the verdict
    G7 close      the session certificate is revoked and shown to be revoked

An agent works under a short-lived child certificate limited to what the
session needs. It never receives a path, only the files named in its scope.
Offline agents work in their own shut-in process (``agent_sandbox``). The planner,
the drafting agents and team leads are glue code that runs in this process.
"""

from __future__ import annotations

import json
import stat
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .agent_identity import AgentCredential, _iso, _parse
from .agent_registry import RatifierKey, RegistryDenied
from .agent_sandbox import MODES, run_job
from .errors import CapabilityDenied, InvariantViolation
from .supervision import Check, CheckView, Supervisor, check_agent_loop
from .utils import canonical_json, sha256_hex, utc_now

if TYPE_CHECKING:  # pragma: no cover
    import sqlite3

    from .runtime import LoomVerathRuntime

TRANSITIONS: dict[str, tuple[str, ...]] = {
    "invocation": ("constraint", "held", "terminated"),
    "held": ("constraint", "refused", "terminated"),
    "constraint": ("task", "terminated"),
    "task": ("verification", "terminated"),
    "verification": ("licensed", "terminated"),
    "licensed": (),
    "refused": (),
    "terminated": (),
}
OPEN_STATES = tuple(state for state, following in TRANSITIONS.items() if following)
_OPEN_SQL = "(" + ",".join(f"'{state}'" for state in OPEN_STATES) + ")"

MAX_SESSION_TTL = 3600
MAX_FILES = 20
MAX_FILE_BYTES = 1_000_000
MAX_INPUT_BYTES = 100_000
MAX_OUTPUT_BYTES = 4_000_000


class WorkRefused(ValueError):
    """The inputs are outside what this job accepts."""


class SessionRefused(CapabilityDenied):
    """A gate refused the request. ``detail`` always has the same shape."""

    def __init__(self, session_id: str, gate: str, reason: str, *, limit: Any = None, in_use: Any = None, requested: Any = None):
        self.session_id = session_id
        self.detail = {"gate": gate, "reason": reason, "limit": limit, "in_use": in_use, "requested": requested}
        super().__init__(f"{gate} refused: {reason} (limit={limit}, in_use={in_use}, requested={requested})")


@dataclass(frozen=True)
class WorkOrder:
    """What is being asked for. Everything is fixed before the agent starts."""

    entry_id: str
    capability: str
    inputs: dict[str, Any] = field(default_factory=dict)
    files: tuple[str, ...] = ()
    workers: int = 1
    ttl_seconds: int = 900
    parent_session_id: str | None = None
    team_step: str | None = None
    # (name the worker sees, session that produced it); only inside a team
    upstream: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Executor:
    """Real code bound to one capability of one entry."""

    run: Callable[["SessionContext", dict[str, Any]], dict[str, Any]] | None
    validate: Callable[[dict[str, Any], Mapping[str, bytes]], None]
    kind: str = "offline"  # offline | draft | loop | team
    actions: tuple[str, ...] = ("file.read",)
    external: bool = False
    provable: bool = True


class SessionContext:
    """The only handle an executor gets. Every use re-checks the session certificate."""

    def __init__(self, manager: "SessionManager", row: "sqlite3.Row", files: Mapping[str, bytes],
                 credential: AgentCredential | None, kind: str):
        self._manager = manager
        self._files = files
        self._credential = credential
        self._kind = kind
        self.session_id: str = row["session_id"]
        self.entry_id: str = row["entry_id"]
        self.capability: str = row["capability"]
        self.child_cert_id: str = row["child_cert_id"]
        self.as_of: str = row["opened_at"]
        self.file_names = tuple(files)

    def authorize(self, action: str, resource: str) -> None:
        verdict = self._manager.certs.verify(self.child_cert_id, action=action)
        allowed = resource in {self.capability, "ledger", "model", *self.file_names}
        if verdict["valid"] and allowed:
            return
        reason = verdict["reason"] if not verdict["valid"] else "resource_out_of_scope"
        self._manager.ledger.append(
            "agent_session_denied",
            {"action": action, "resource_hash": sha256_hex(resource), "reason": reason},
            session_id=self.session_id,
            actor=f"agent:{self.entry_id}",
        )
        raise CapabilityDenied(f"Session may not {action}: {reason}")

    def read(self, name: str) -> bytes:
        self.authorize("file.read", name)
        return self._files[name]

    def text(self, name: str) -> str:
        return decode(self.read(name))

    def ledger_runtime(self) -> "LoomVerathRuntime":
        """Runtime handle for jobs whose subject is the runtime's own records."""
        self.authorize("ledger.read", "ledger")
        return self._manager.runtime

    def run_sandboxed(self, key: tuple[str, str], inputs: dict[str, Any], files: Mapping[str, bytes],
                      records: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
        """Run one offline job in its own process and seal how well it was isolated."""
        def seal(level: str) -> None:
            self._manager.ledger.append("agent_session_isolated", {"isolation": level},
                                        session_id=self.session_id, actor="agent_sessions")

        return run_job(key, self.as_of, inputs, files, records, mode=self._manager.sandbox, on_level=seal)

    def loop_credential(self) -> AgentCredential:
        if self._kind != "loop" or self._credential is None:
            raise CapabilityDenied("Only the planner loop may hold its session key.")
        self.authorize("agent.loop", self.capability)
        return self._credential


def decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise WorkRefused("files must be UTF-8 text") from exc


def _validate_loop(inputs: dict[str, Any], files: Mapping[str, bytes]) -> None:
    if files or not set(inputs) <= {"goal", "max_steps"}:
        raise WorkRefused("the planner takes only goal and max_steps")
    if not isinstance(inputs.get("goal"), str) or not inputs["goal"].strip():
        raise WorkRefused("goal must be text")
    steps = inputs.get("max_steps", 6)
    if type(steps) is not int or not 1 <= steps <= 12:
        raise WorkRefused("max_steps must be in [1, 12]")


def _run_loop(ctx: SessionContext, inputs: dict[str, Any]) -> dict[str, Any]:
    from .agent_loop import GovernedAgentLoop, LoopLimits

    loop = GovernedAgentLoop(
        ctx._manager.runtime,
        limits=LoopLimits(max_steps=inputs.get("max_steps", 6)),
        credential=ctx.loop_credential(),
    )
    return loop.run(inputs["goal"], actor=f"agent:{ctx.entry_id}").to_dict()


PLANNER_KEY = ("loom.agent.planner", "agent.loop")
PLANNER_EXECUTOR = Executor(
    run=_run_loop,
    validate=_validate_loop,
    kind="loop",
    actions=("step.auto", "step.analysis", "step.research", "step.simulation"),
)


class SessionManager:
    def __init__(
        self,
        runtime: "LoomVerathRuntime",
        *,
        workspace: str | Path | None = None,
        executors: Mapping[tuple[str, str], Executor] | None = None,
        checks: Mapping[tuple[str, str], Check] | None = None,
        teams_enabled: bool = False,
        sandbox: str = "auto",
    ):
        if sandbox not in MODES:
            raise ValueError(f"sandbox must be one of {MODES}")
        if runtime.agent_registry is None:
            raise ValueError("Sessions need LoomVerathRuntime(agent_registry=True).")
        self.runtime = runtime
        self.registry = runtime.agent_registry
        self.database = runtime.database
        self.ledger = runtime.ledger
        self.certs = runtime.agent_certs
        self.cipher = runtime.memory.cipher
        self.workspace = Path(workspace).resolve() if workspace is not None else None
        self.teams_enabled = teams_enabled
        self.sandbox = sandbox
        self.executors: dict[tuple[str, str], Executor] = {PLANNER_KEY: PLANNER_EXECUTOR, **(executors or {})}
        self.supervisor = Supervisor({PLANNER_KEY: check_agent_loop, **(checks or {})})
        self.sweep()

    # -- state machine --------------------------------------------------
    def row(self, session_id: str) -> "sqlite3.Row":
        row = self.database.connection.execute(
            "SELECT * FROM agent_sessions WHERE session_id=?", (session_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown agent session {session_id!r}")
        return row

    def _seal_move(self, connection, row: Mapping[str, Any], previous: str | None, *, actor: str, reason: str | None) -> None:
        self.ledger.append(
            "agent_session_moved",
            {
                "from": previous,
                "to": row["state"],
                "entry_id": row["entry_id"],
                "capability": row["capability"],
                "request_hash": row["request_hash"],
                "parent_session_id": row["parent_session_id"],
                "team_step": row["team_step"],
                "child_cert_id": row["child_cert_id"],
                "verdict": row["verdict"],
                "output_hash": row["output_hash"],
                "opened_at": row["opened_at"],
                "expires_at": row["expires_at"],
                "reason": reason,
            },
            session_id=row["session_id"],
            actor=actor,
            connection=connection,
        )

    def _move(self, session_id: str, previous: str, state: str, *, actor: str = "agent_sessions",
              reason: str | None = None, **columns: Any) -> None:
        """Compare-and-swap one transition and seal it in the same transaction."""
        if state not in TRANSITIONS[previous]:
            if TRANSITIONS[self.row(session_id)["state"]]:
                self.terminate(session_id, reason="illegal_transition")
            raise InvariantViolation(f"Illegal session transition {previous} -> {state}")
        if not TRANSITIONS[state]:
            columns["closed_at"] = utc_now()
        assignments = "".join(f", {name}=?" for name in columns)
        with self.database.transaction() as connection:
            changed = connection.execute(
                f"UPDATE agent_sessions SET state=?{assignments} WHERE session_id=? AND state=?",
                (state, *columns.values(), session_id, previous),
            ).rowcount
            if changed != 1:
                raise InvariantViolation(f"Session {session_id} is not in state {previous}.")
            row = connection.execute("SELECT * FROM agent_sessions WHERE session_id=?", (session_id,)).fetchone()
            self._seal_move(connection, row, previous, actor=actor, reason=reason)

    def terminate(self, session_id: str, *, reason: str, actor: str = "agent_sessions") -> None:
        """Stop a session and every session below it, and revoke their certificates."""
        for child in self.children(session_id):
            if TRANSITIONS[child["state"]]:
                self.terminate(child["session_id"], reason="lead_stopped", actor=actor)
        row = self.row(session_id)
        if not TRANSITIONS[row["state"]]:
            return
        if row["child_cert_id"]:
            self.certs.revoke(row["child_cert_id"], actor=actor, reason="session_terminated")
        self._move(session_id, row["state"], "terminated", actor=actor, reason=reason[:200])

    def sweep(self) -> list[str]:
        """Terminate every open session whose lifetime has ended."""
        rows = self.database.connection.execute(
            f"SELECT session_id FROM agent_sessions WHERE state IN {_OPEN_SQL} AND expires_at<=? ORDER BY seq",
            (utc_now(),),
        ).fetchall()
        for row in rows:
            self.terminate(row["session_id"], reason="expired")
        return [row["session_id"] for row in rows]

    def children(self, session_id: str) -> list["sqlite3.Row"]:
        return self.database.connection.execute(
            "SELECT * FROM agent_sessions WHERE parent_session_id=? ORDER BY seq", (session_id,)
        ).fetchall()

    # -- files ----------------------------------------------------------
    def _read_file(self, name: str) -> bytes:
        """Read one regular file inside the workspace. No links, no escapes, no surprises."""
        if self.workspace is None:
            raise WorkRefused("no workspace is configured")
        pure = PurePosixPath(name)
        if not name or "\\" in name or "\0" in name or pure.is_absolute() or ".." in pure.parts or str(pure) != name:
            raise WorkRefused("file names must be plain paths inside the workspace")
        path = self.workspace
        try:
            for part in pure.parts:
                path = path / part
                if stat.S_ISLNK(path.lstat().st_mode):
                    raise WorkRefused("links are not followed")
            info = path.lstat()
        except (OSError, ValueError) as exc:
            if isinstance(exc, WorkRefused):
                raise
            raise WorkRefused("a named file does not exist") from exc
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_FILE_BYTES:
            raise WorkRefused("only regular files up to 1 MB are allowed")
        if path.is_relative_to(self.runtime.data_dir):
            raise WorkRefused("runtime state is out of scope")
        data = path.read_bytes()
        if len(data) > MAX_FILE_BYTES:
            raise WorkRefused("only regular files up to 1 MB are allowed")
        return data

    def _load_files(self, order: WorkOrder) -> dict[str, bytes]:
        if len(order.files) + len(order.upstream) > MAX_FILES or len(set(order.files)) != len(order.files):
            raise WorkRefused(f"at most {MAX_FILES} different files are allowed")
        files = {name: self._read_file(name) for name in order.files}
        for name, session_id in order.upstream:
            if name in files or not name.startswith("step:"):
                raise WorkRefused("a step result needs its own step: name")
            source = self.row(session_id)
            if order.parent_session_id is None or source["parent_session_id"] != order.parent_session_id:
                raise WorkRefused("a step result must come from the same team")
            if not self.passes_on(source):
                raise WorkRefused("a step result has not been cleared to pass on")
            files[name] = canonical_json(self.output(session_id)).encode("utf-8")
        return files

    # -- opening --------------------------------------------------------
    def _refuse(self, session_id: str, order: WorkOrder, gate: str, reason: str, **numbers: Any) -> None:
        error = SessionRefused(session_id, gate, reason, **numbers)
        self.ledger.append(
            "agent_session_refused",
            {"entry_id": str(order.entry_id)[:64], "capability": str(order.capability)[:64], **error.detail},
            session_id=session_id,
            actor="agent_sessions",
        )
        raise error

    def open(self, order: WorkOrder, credential: AgentCredential) -> dict[str, Any]:
        """Take a request through G1-G5. Returns the session, ``constraint`` or ``held``."""
        self.sweep()
        session_id = f"ases-{uuid.uuid4()}"

        def refuse(gate: str, reason: str, **numbers: Any) -> None:
            self._refuse(session_id, order, gate, reason, **numbers)

        # G1 identity
        try:
            item = self.registry.active(order.entry_id)
        except RegistryDenied as exc:
            refuse("G1", str(exc))
        if not isinstance(order.inputs, dict) or len(canonical_json(order.inputs).encode()) > MAX_INPUT_BYTES:
            refuse("G4", "inputs must be an object of bounded size", limit=MAX_INPUT_BYTES)
        inputs_hash = sha256_hex(canonical_json(order.inputs))
        digest = sha256_hex(canonical_json(
            [session_id, order.entry_id, order.capability, inputs_hash, list(order.files), order.workers,
             order.ttl_seconds, order.parent_session_id, order.team_step, [list(pair) for pair in order.upstream]]
        ))
        verdict = self.certs.verify_action(item["cert_id"], None, digest, credential.sign(digest))
        if credential.cert_id != item["cert_id"] or not verdict["valid"]:
            refuse("G1", "request is not signed by this agent")

        # G2 office
        if order.capability not in item["entry"]["capabilities"]:
            refuse("G2", "capability_not_in_entry", requested=order.capability)
        executor = self.executors.get((order.entry_id, order.capability))
        if executor is None:
            refuse("G2", "no_executor_bound", requested=order.capability)
        if executor.kind == "team" and not self.teams_enabled:
            refuse("G2", "teams_disabled", requested=order.capability)
        if executor.kind == "team" and order.parent_session_id is not None:
            refuse("G2", "nested_team", requested=order.capability)

        # G3 tier limits that need no counting
        limits = self.registry.limits(item)
        if type(order.workers) is not int or not 1 <= order.workers <= limits["workers"]:
            refuse("G3", "worker_limit", limit=limits["workers"], requested=order.workers)
        if limits["full_ledger_walk"] and not self.ledger.verify_full()["valid"]:
            refuse("G3", "ledger_integrity")

        # G4 scope
        if type(order.ttl_seconds) is not int or not 1 <= order.ttl_seconds <= MAX_SESSION_TTL:
            refuse("G4", "lifetime", limit=MAX_SESSION_TTL, requested=order.ttl_seconds)
        try:
            files = self._load_files(order)
            executor.validate(order.inputs, files)
        except (WorkRefused, KeyError) as exc:
            refuse("G4", f"input: {exc}")

        # G5 what needs the ring
        holds = []
        if limits["ring_approval"]:
            holds.append("tier")
        if executor.external:
            holds.append("external")
        now = datetime.now(UTC)
        request = {
            "session_id": session_id,
            "entry_id": order.entry_id,
            "entry_hash": item["entry_hash"],
            "capability": order.capability,
            "inputs_hash": inputs_hash,
            "files": [{"name": name, "sha256": sha256_hex(data)} for name, data in files.items()],
            "upstream": [list(pair) for pair in order.upstream],
            "workers": order.workers,
            "parent_session_id": order.parent_session_id,
            "team_step": order.team_step,
            "holds": holds,
        }
        row = {
            "session_id": session_id,
            "entry_id": order.entry_id,
            "capability": order.capability,
            "state": "invocation",
            "request_json": canonical_json(request),
            "request_hash": sha256_hex(canonical_json(request)),
            "inputs_ciphertext": self.cipher.encrypt(canonical_json(order.inputs).encode("utf-8")),
            "workers": order.workers,
            "parent_session_id": order.parent_session_id,
            "team_step": order.team_step,
            "child_cert_id": None,
            "verdict": None,
            "output_ciphertext": None,
            "output_hash": None,
            "opened_at": _iso(now),
            "expires_at": _iso(now + timedelta(seconds=order.ttl_seconds)),
        }
        try:
            with self.database.transaction() as connection:
                self._count(connection, session_id, order, limits)
                connection.execute(
                    f"INSERT INTO agent_sessions({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                    tuple(row.values()),
                )
                self._seal_move(connection, row, None, actor=f"agent:{order.entry_id}", reason=None)
        except SessionRefused as exc:
            refuse(exc.detail["gate"], exc.detail["reason"],
                   **{key: exc.detail[key] for key in ("limit", "in_use", "requested")})
        self._move(session_id, "invocation", "held" if holds else "constraint", reason=",".join(holds) or None)
        return self.show(session_id)

    def _count(self, connection, session_id: str, order: WorkOrder, limits: dict[str, Any]) -> None:
        """Budget check inside BEGIN IMMEDIATE, so two callers cannot take the same slot."""
        used = connection.execute(
            f"SELECT COUNT(*) AS sessions, COALESCE(SUM(workers),0) AS workers FROM agent_sessions "
            f"WHERE entry_id=? AND state IN {_OPEN_SQL}",
            (order.entry_id,),
        ).fetchone()
        if used["sessions"] + 1 > limits["sessions"]:
            raise SessionRefused(session_id, "G3", "session_limit", limit=limits["sessions"], in_use=used["sessions"], requested=1)
        if used["workers"] + order.workers > limits["workers"]:
            raise SessionRefused(session_id, "G3", "worker_limit", limit=limits["workers"], in_use=used["workers"], requested=order.workers)
        if order.parent_session_id is None:
            if order.team_step is not None or order.upstream:
                raise SessionRefused(session_id, "G4", "team fields need a lead session")
            return
        lead = connection.execute(
            "SELECT * FROM agent_sessions WHERE session_id=?", (order.parent_session_id,)
        ).fetchone()
        if lead is None or lead["state"] != "task" or lead["parent_session_id"] is not None:
            raise SessionRefused(session_id, "G4", "lead_session_not_running")
        under = connection.execute(
            f"SELECT COALESCE(SUM(workers),0) FROM agent_sessions WHERE parent_session_id=? AND state IN {_OPEN_SQL}",
            (order.parent_session_id,),
        ).fetchone()[0]
        if under + order.workers > lead["workers"]:
            raise SessionRefused(session_id, "G3", "lead_worker_limit", limit=lead["workers"], in_use=under, requested=order.workers)

    # -- ring approvals -------------------------------------------------
    def approval_statement(self, session_id: str, kind: str = "session") -> dict[str, Any]:
        """The exact statement the ring signs to release a held session or a drafted output."""
        row = self.row(session_id)
        if kind == "session":
            if row["state"] != "held":
                raise RegistryDenied(f"Session is {row['state']}, not held.")
            digest = row["request_hash"]
        elif kind == "output":
            if row["state"] != "licensed" or row["verdict"] != "escalated":
                raise RegistryDenied("Only an escalated output can be approved.")
            digest = row["output_hash"]
        else:
            raise ValueError("kind must be session or output")
        return {"operation": f"approve_{kind}", "kernel_id": self.certs.kernel_id,
                "session_id": session_id, "digest": digest}

    def _record_approval(self, session_id: str, kind: str, ring: RatifierKey | None, signature_b64: str | None) -> None:
        statement = self.approval_statement(session_id, kind)
        signature = ring.sign(statement) if ring is not None else signature_b64 or ""
        try:
            self.registry.check_ring(statement, signature)
        except RegistryDenied:
            self.ledger.append("agent_session_denied", {"action": statement["operation"], "reason": "ring_signature"},
                               session_id=session_id, actor="agent_sessions")
            raise
        with self.database.transaction() as connection:
            connection.execute(
                "INSERT INTO session_approvals(session_id, kind, digest, signature_b64, approved_at) VALUES (?,?,?,?,?)",
                (session_id, kind, statement["digest"], signature, utc_now()),
            )
            self.ledger.append("agent_session_approved", {"statement": statement, "signature_b64": signature},
                               session_id=session_id, actor="ratifier", connection=connection)

    def approve(self, session_id: str, ring: RatifierKey | None = None, *, signature_b64: str | None = None) -> dict[str, Any]:
        """Release a held session. The signature covers this request and no other."""
        self.sweep()
        self._record_approval(session_id, "session", ring, signature_b64)
        self._move(session_id, "held", "constraint", actor="ratifier", reason="ring_approved")
        return self.show(session_id)

    def reject(self, session_id: str, *, reason: str = "rejected") -> dict[str, Any]:
        self._move(session_id, "held", "refused", actor="ratifier", reason=reason[:200])
        return self.show(session_id)

    def approve_output(self, session_id: str, ring: RatifierKey | None = None, *, signature_b64: str | None = None) -> dict[str, Any]:
        """Accept the exact text of an escalated output. It stays marked ``escalated``."""
        self._record_approval(session_id, "output", ring, signature_b64)
        return self.show(session_id)

    def _approved(self, session_id: str, kind: str, digest: str) -> bool:
        """An approval counts only if its stored ring signature still verifies."""
        row = self.database.connection.execute(
            "SELECT * FROM session_approvals WHERE session_id=? AND kind=?", (session_id, kind)
        ).fetchone()
        if row is None or row["digest"] != digest:
            return False
        statement = {"operation": f"approve_{kind}", "kernel_id": self.certs.kernel_id,
                     "session_id": session_id, "digest": digest}
        try:
            self.registry.check_ring(statement, row["signature_b64"])
        except RegistryDenied:
            return False
        return True

    def passes_on(self, row: "sqlite3.Row") -> bool:
        """May this result feed another step?"""
        if row["state"] != "licensed":
            return False
        return row["verdict"] == "verified" or (
            row["verdict"] == "escalated" and self._approved(row["session_id"], "output", row["output_hash"])
        )

    # -- work -----------------------------------------------------------
    def _inputs(self, row: "sqlite3.Row") -> dict[str, Any]:
        return json.loads(self.cipher.decrypt(row["inputs_ciphertext"]))

    def _reload(self, row: "sqlite3.Row") -> tuple[dict[str, Any], dict[str, bytes]]:
        """Load inputs and files again and prove they are what was approved."""
        request = json.loads(row["request_json"])
        inputs = self._inputs(row)
        if sha256_hex(row["request_json"]) != row["request_hash"] or sha256_hex(canonical_json(inputs)) != request["inputs_hash"]:
            raise WorkRefused("request_changed")
        files = self._load_files(WorkOrder(
            entry_id=row["entry_id"], capability=row["capability"],
            files=tuple(item["name"] for item in request["files"] if not item["name"].startswith("step:")),
            parent_session_id=row["parent_session_id"],
            upstream=tuple((name, source) for name, source in request["upstream"]),
        ))
        if [{"name": name, "sha256": sha256_hex(data)} for name, data in files.items()] != request["files"]:
            raise WorkRefused("content_changed")
        return inputs, files

    def begin(self, session_id: str, credential: AgentCredential) -> tuple[SessionContext, dict[str, Any], dict[str, bytes]]:
        """constraint -> task: re-check everything and issue the session certificate."""
        self.sweep()
        row = self.row(session_id)
        if row["state"] != "constraint":
            raise RegistryDenied(f"Session is {row['state']}; only a constrained session can start.")
        executor = self.executors[(row["entry_id"], row["capability"])]
        try:
            item = self.registry.active(row["entry_id"])
            request = json.loads(row["request_json"])
            if credential.cert_id != item["cert_id"] or request["entry_hash"] != item["entry_hash"]:
                raise RegistryDenied("The entry or its credential changed after the request.")
            if request["holds"] and not self._approved(session_id, "session", row["request_hash"]):
                raise RegistryDenied("The ring approval is missing or not valid.")
            inputs, files = self._reload(row)
            child = self.certs.delegate(
                credential,
                agent_id=row["entry_id"],
                actions={row["capability"], *executor.actions},
                ttl_seconds=max(1, int((_parse(row["expires_at"]) - datetime.now(UTC)).total_seconds())),
            )
        except (CapabilityDenied, WorkRefused) as exc:
            self.terminate(session_id, reason=str(exc))
            raise
        self._move(session_id, "constraint", "task", child_cert_id=child.cert_id)
        context = SessionContext(self, self.row(session_id), files, child, executor.kind)
        return context, inputs, files

    def finish(self, context: SessionContext, inputs: dict[str, Any], files: Mapping[str, bytes], output: Any,
               *, verdict_floor: str | None = None) -> dict[str, Any]:
        """task -> verification -> licensed: judge the output, then close for good."""
        session_id = context.session_id
        executor = self.executors[(context.entry_id, context.capability)]
        context.authorize(context.capability, context.capability)  # still valid at hand-in
        encoded = canonical_json(output)
        output = json.loads(encoded)
        if not isinstance(output, dict) or len(encoded.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise WorkRefused("output must be an object of bounded size")
        output_hash = sha256_hex(encoded)
        self._move(session_id, "task", "verification", output_hash=output_hash)
        verdict, reasons = self.supervisor.judge(
            CheckView(self.runtime, session_id, context.entry_id, context.capability, context.as_of, inputs, files, output),
            provable=executor.provable,
        )
        failed = verdict == "quarantined"
        order = ("verified", "escalated", "quarantined")
        # A team inherits its weakest step's verdict without the failure being the lead's.
        if verdict_floor is not None and order.index(verdict_floor) > order.index(verdict):
            verdict, reasons = verdict_floor, [*reasons, "weakest_step"]
        ciphertext = self.cipher.encrypt(encoded.encode("utf-8"))
        if failed:
            with self.database.transaction() as connection:
                connection.execute(
                    "INSERT INTO session_quarantine(session_id, ciphertext, output_hash, reasons_json, quarantined_at) "
                    "VALUES (?,?,?,?,?)",
                    (session_id, ciphertext, output_hash, canonical_json(reasons), utc_now()),
                )
        # G7: the certificate must be revoked, and shown to be, before the close is sealed.
        self.certs.revoke(context.child_cert_id, actor="agent_sessions", reason="licence_to_depart")
        if self.certs.verify(context.child_cert_id)["reason"] != "revoked":
            raise InvariantViolation("The session certificate is still live.")
        self._move(session_id, "verification", "licensed", actor="verath:verifier", reason=",".join(reasons)[:200] or None,
                   verdict=verdict, output_ciphertext=None if failed else ciphertext)
        if failed:
            self.registry.record_failure(context.entry_id, session_id=session_id)
        return self.show(session_id)

    def execute(self, session_id: str, credential: AgentCredential) -> dict[str, Any]:
        """Run a constrained session to its end. It always ends, whatever the executor does."""
        row = self.row(session_id)
        executor = self.executors[(row["entry_id"], row["capability"])]
        if executor.run is None:
            raise ValueError("Run this capability with TeamRunner.")
        context, inputs, files = self.begin(session_id, credential)
        try:
            return self.finish(context, inputs, files, executor.run(context, inputs))
        except Exception as exc:
            self.terminate(session_id, reason=f"{type(exc).__name__}")
            if isinstance(exc, InvariantViolation):
                raise
            return self.show(session_id)
        except BaseException:
            self.terminate(session_id, reason="interrupted")
            raise

    def run(self, order: WorkOrder, credential: AgentCredential, ring: RatifierKey | None = None) -> dict[str, Any]:
        """Open, approve if a ring is given, and execute. Returns a held session as it is."""
        session = self.open(order, credential)
        if session["state"] == "held":
            if ring is None:
                return session
            self.approve(session["session_id"], ring)
        return self.execute(session["session_id"], credential)

    # -- reading --------------------------------------------------------
    def output(self, session_id: str) -> dict[str, Any]:
        """A closed session's output. Quarantined output is not served here."""
        row = self.row(session_id)
        if row["output_ciphertext"] is None:
            raise RegistryDenied(f"No output to serve: session is {row['state']}, verdict {row['verdict']}.")
        encoded = self.cipher.decrypt(row["output_ciphertext"])
        if sha256_hex(encoded) != row["output_hash"]:
            raise InvariantViolation("Stored output does not match its sealed hash.")
        return json.loads(encoded)

    def read_quarantine(self, session_id: str, *, actor: str) -> dict[str, Any]:
        """Let a person inspect quarantined output. Every look is recorded."""
        row = self.database.connection.execute(
            "SELECT * FROM session_quarantine WHERE session_id=?", (session_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Nothing quarantined for {session_id!r}")
        self.ledger.append("agent_quarantine_read", {"output_hash": row["output_hash"]}, session_id=session_id, actor=actor)
        return {"reasons": json.loads(row["reasons_json"]), "output": json.loads(self.cipher.decrypt(row["ciphertext"]))}

    def show(self, session_id: str) -> dict[str, Any]:
        row = self.row(session_id)
        request = json.loads(row["request_json"])
        last = self.database.connection.execute(
            "SELECT payload_json FROM ledger WHERE session_id=? AND event_type='agent_session_moved' ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        isolated = self.database.connection.execute(
            "SELECT payload_json FROM ledger WHERE session_id=? AND event_type='agent_session_isolated' ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return {
            **{key: row[key] for key in (
                "session_id", "entry_id", "capability", "state", "verdict", "workers", "parent_session_id",
                "team_step", "child_cert_id", "request_hash", "output_hash", "opened_at", "expires_at", "closed_at")},
            "files": [item["name"] for item in request["files"]],
            "holds": request["holds"],
            "reason": json.loads(last["payload_json"])["reason"],
            "isolation": json.loads(isolated["payload_json"])["isolation"] if isolated else None,
            "output_approved": row["verdict"] == "escalated" and self._approved(session_id, "output", row["output_hash"] or ""),
        }

    def list_sessions(self) -> list[dict[str, Any]]:
        rows = self.database.connection.execute("SELECT session_id FROM agent_sessions ORDER BY seq").fetchall()
        return [self.show(row["session_id"]) for row in rows]


def replay_sessions(runtime: "LoomVerathRuntime") -> dict[str, Any]:
    """Rebuild every session's final state from the ledger and compare it with the table."""
    connection = runtime.database.connection
    sealed: dict[str, dict[str, Any]] = {}
    problems: list[str] = []
    for event in connection.execute(
        "SELECT session_id, payload_json FROM ledger WHERE event_type='agent_session_moved' ORDER BY seq"
    ):
        payload = json.loads(event["payload_json"])
        before = sealed.get(event["session_id"])
        legal = (payload["from"] is None and payload["to"] == "invocation") if before is None else (
            payload["from"] == before["to"] and payload["to"] in TRANSITIONS.get(before["to"], ())
        )
        if not legal:
            problems.append(f"{event['session_id']}: illegal_history")
        sealed[event["session_id"]] = payload
    rows = connection.execute("SELECT * FROM agent_sessions").fetchall()
    for row in rows:
        last = sealed.pop(row["session_id"], None)
        if last is None:
            problems.append(f"{row['session_id']}: no_sealed_history")
            continue
        for column in ("entry_id", "capability", "request_hash", "parent_session_id", "team_step", "child_cert_id",
                       "verdict", "output_hash", "opened_at", "expires_at"):
            if row[column] != last[column]:
                problems.append(f"{row['session_id']}: {column}_differs_from_ledger")
        if row["state"] != last["to"]:
            problems.append(f"{row['session_id']}: state_differs_from_ledger")
        if sha256_hex(row["request_json"]) != row["request_hash"]:
            problems.append(f"{row['session_id']}: request_hash_mismatch")
        if not TRANSITIONS.get(row["state"], ()) and row["child_cert_id"]:
            if runtime.agent_certs.verify(row["child_cert_id"])["reason"] not in {"revoked", "ancestor_revoked"}:
                problems.append(f"{row['session_id']}: closed_with_live_certificate")
    problems += [f"{session_id}: row_missing" for session_id in sealed]
    return {"valid": not problems, "sessions": len(rows), "problems": problems}
