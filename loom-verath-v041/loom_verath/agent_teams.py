"""Agents working together: a fixed plan, one lead, ordinary sessions for every step.

You write the plan. The ring signs its exact hash. The lead then opens one
normal session per step, so every worker passes all seven gates with its own
certificate; the lead cannot lend it anything. Steps run one at a time, a
worker cannot lead, and a result moves on only when it is ``verified`` or you
approved that exact text.

Teams are off unless ``SessionManager(teams_enabled=True)``. Status: BRIDGE /
RESEARCH. The lead's session key lives in this object only, so if the process
stops, the team cannot resume: it expires and the sweep closes every part.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Mapping

from .agent_identity import AgentCredential, _parse
from .agent_registry import RegistryDenied
from .agent_sessions import TRANSITIONS, Executor, SessionManager, SessionRefused, WorkOrder, WorkRefused
from .errors import InvariantViolation
from .supervision import CheckView
from .utils import canonical_json, sha256_hex

if TYPE_CHECKING:  # pragma: no cover
    from .agent_registry import RatifierKey

MAX_STEPS = 12
TEAM_LEADS: dict[str, str] = {
    "goetia.01.bael": "team.lead",
    "goetia.09.paimon": "research.orchestrate",
    "goetia.13.beleth": "team.lead",
    "goetia.20.purson": "diligence.lead",
    "goetia.32.asmoday": "team.lead",
    "goetia.45.vine": "team.lead",
    "goetia.51.balam": "team.lead",
    "goetia.55.orobas": "team.lead",
    "goetia.61.zagan": "team.lead",
    "goetia.68.belial": "team.lead",
}
_STEP_FIELDS = {"id", "entry_id", "capability", "inputs", "files", "after", "uses"}


def step_order(plan: Any) -> list[dict[str, Any]]:
    """Check a plan's shape and return its steps in running order.

    ``after`` waits for another step. ``uses`` waits and also hands over its
    result, which the worker sees as a file called ``step:<id>``.
    """
    if not isinstance(plan, dict) or set(plan) != {"name", "steps"} or not isinstance(plan["name"], str):
        raise WorkRefused("a plan has a name and steps")
    steps = plan["steps"]
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        raise WorkRefused(f"a plan has 1 to {MAX_STEPS} steps")
    by_id: dict[str, dict[str, Any]] = {}
    for step in steps:
        if not isinstance(step, dict) or not {"id", "entry_id", "capability"} <= set(step) <= _STEP_FIELDS:
            raise WorkRefused("a step has id, entry_id, capability and optional inputs, files, after, uses")
        if any(not isinstance(step[name], str) for name in ("id", "entry_id", "capability")) or not re.fullmatch(r"[a-z0-9-]{1,32}", step["id"]):
            raise WorkRefused("a step id is 1 to 32 of a-z, 0-9 and -")
        full = {"inputs": {}, "files": [], "after": [], "uses": [], **step}
        if not isinstance(full["inputs"], dict) or any(
            not isinstance(full[name], list) or any(not isinstance(item, str) for item in full[name]) or len(set(full[name])) != len(full[name])
            for name in ("files", "after", "uses")
        ):
            raise WorkRefused("files, after and uses are lists of different names")
        if step["id"] in by_id:
            raise WorkRefused("step ids must be different")
        by_id[step["id"]] = full
    if any(other not in by_id for step in by_id.values() for other in needs(step)):
        raise WorkRefused("a step waits for a step that is not in the plan")
    ordered: list[dict[str, Any]] = []
    placed: set[str] = set()
    while len(ordered) < len(by_id):
        ready = [step for step in by_id.values() if step["id"] not in placed and set(needs(step)) <= placed]
        if not ready:
            raise WorkRefused("the plan goes round in a circle")
        ordered.append(ready[0])
        placed.add(ready[0]["id"])
    return ordered


def needs(step: Mapping[str, Any]) -> list[str]:
    return [*step["after"], *step["uses"]]


def plan_files(plan: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(name for step in step_order(plan) for name in step["files"]))


def dispatch_digest(lead_session: str, step: Mapping[str, Any], session_id: str) -> str:
    return sha256_hex(canonical_json(["team_dispatch", lead_session, step, session_id]))


def enable_teams(manager: SessionManager) -> SessionManager:
    """Bind the ten leads. The manager must have been made with ``teams_enabled=True``."""
    if not manager.teams_enabled:
        raise ValueError("Teams are off. Create SessionManager(teams_enabled=True) to allow them.")

    def validate(inputs: dict[str, Any], files: Mapping[str, bytes]) -> None:
        if set(inputs) != {"plan"}:
            raise WorkRefused("a lead takes only a plan")
        for step in step_order(inputs["plan"]):
            try:
                entry = manager.registry.get(step["entry_id"])["entry"]
            except RegistryDenied as exc:
                raise WorkRefused(f"step {step['id']}: unknown agent") from exc
            executor = manager.executors.get((step["entry_id"], step["capability"]))
            if step["capability"] not in entry["capabilities"] or executor is None:
                raise WorkRefused(f"step {step['id']}: that agent cannot do that job")
            if executor.kind == "team":
                raise WorkRefused(f"step {step['id']}: a worker cannot lead a team")
        if set(files) != set(plan_files(inputs["plan"])):
            raise WorkRefused("the lead's files must be exactly the plan's files")

    for key in TEAM_LEADS.items():
        manager.executors[key] = Executor(run=None, validate=validate, kind="team", actions=())
        manager.supervisor.bind(*key, check_team)
    return manager


class TeamRunner:
    """Runs one approved plan. Call ``advance`` until its status is ``done``."""

    def __init__(self, manager: SessionManager, credentials: Mapping[str, AgentCredential]):
        self.manager = enable_teams(manager)
        self.credentials = dict(credentials)
        self.session_id: str | None = None

    def open(self, lead: str, plan: dict[str, Any], *, ttl_seconds: int = 3600) -> dict[str, Any]:
        """Ask for the team. The lead's session is held until the ring signs this plan."""
        try:
            count, files = len(step_order(plan)), plan_files(plan)
        except WorkRefused:
            count, files = 1, ()  # let gate 4 refuse it, so the refusal is sealed
        session = self.manager.open(
            WorkOrder(lead, TEAM_LEADS.get(lead, "team.lead"), {"plan": plan}, files, workers=count, ttl_seconds=ttl_seconds),
            self.credentials[lead],
        )
        self.session_id = session["session_id"]
        self.lead = lead
        self.context = None
        return session

    def _start(self) -> None:
        self.context, self.inputs, self.files = self.manager.begin(self.session_id, self.credentials[self.lead])
        self.steps = step_order(self.inputs["plan"])
        self.results: dict[str, dict[str, Any]] = {}

    def stop(self, *, reason: str = "stopped") -> None:
        """Stop the lead and every open worker."""
        self.manager.terminate(self.session_id, reason=reason)

    def advance(self, ring: "RatifierKey | None" = None) -> dict[str, Any]:
        """Run every step that can run now.

        With ``ring`` given, held steps are approved on the way. Drafts are not:
        each one needs ``manager.approve_output`` after you have read it.
        """
        self.manager.sweep()
        try:
            if self.context is None:
                self._start()
            if self.manager.row(self.session_id)["state"] != "task":
                return self._status([])
            waiting = [item for step in self.steps if (item := self._run_step(step, ring))]
            if waiting:
                return self._status(waiting)
            self._finish()
            return self._status([])
        except BaseException as exc:
            if self.context is not None:  # begin() closes the session itself if it fails
                self.stop(reason=type(exc).__name__)
            raise

    def _run_step(self, step: dict[str, Any], ring: "RatifierKey | None") -> dict[str, Any] | None:
        manager = self.manager
        result = self.results.get(step["id"])
        if result is None:
            for other in needs(step):
                before = self.results.get(other)
                if before is None or before["status"] == "held":
                    return {"step": step["id"], "for": "earlier_step", "session_id": None}
                if before["status"] != "closed":
                    self.results[step["id"]] = {"status": "blocked", "session_id": None}
                    return None
                row = manager.row(before["session_id"])
                if row["verdict"] == "quarantined":
                    self.results[step["id"]] = {"status": "blocked", "session_id": None}
                    return None
                if not manager.passes_on(row):
                    return {"step": other, "for": "output_approval", "session_id": before["session_id"]}
            result = self.results[step["id"]] = self._dispatch(step)
        if result["status"] != "held":
            return None
        session_id = result["session_id"]
        state = manager.row(session_id)["state"]
        if state == "held":
            if ring is None:
                return {"step": step["id"], "for": "session_approval", "session_id": session_id}
            manager.approve(session_id, ring)
            state = "constraint"
        if state == "constraint":
            manager.execute(session_id, self.credentials[step["entry_id"]])
        result["status"] = "closed" if manager.row(session_id)["state"] == "licensed" else "stopped"
        return None

    def _dispatch(self, step: dict[str, Any]) -> dict[str, Any]:
        """Open the worker's own session and seal the lead's signature over it."""
        manager, lead = self.manager, self.manager.row(self.session_id)
        self.context.authorize(self.context.capability, self.context.capability)
        left = int((_parse(lead["expires_at"]) - datetime.now(UTC)).total_seconds())
        if step["entry_id"] not in self.credentials:
            raise ValueError(f"No credential was given for {step['entry_id']}.")
        order = WorkOrder(
            step["entry_id"], step["capability"], step["inputs"], tuple(step["files"]),
            ttl_seconds=max(1, min(900, left)), parent_session_id=self.session_id, team_step=step["id"],
            upstream=tuple((f"step:{other}", self.results[other]["session_id"]) for other in step["uses"]),
        )
        try:
            session_id = manager.open(order, self.credentials[step["entry_id"]])["session_id"]
        except SessionRefused as exc:
            return {"status": "refused", "session_id": exc.session_id}
        approved = {item["name"]: item["sha256"] for item in json.loads(lead["request_json"])["files"]}
        for item in json.loads(manager.row(session_id)["request_json"])["files"]:
            if not item["name"].startswith("step:") and approved[item["name"]] != item["sha256"]:
                raise WorkRefused("a file changed after the plan was approved")
        digest = dispatch_digest(self.session_id, step, session_id)
        signature = self.context._credential.sign(digest)
        if not manager.certs.verify_action(self.context.child_cert_id, self.context.capability, digest, signature)["valid"]:
            raise InvariantViolation("The lead's session certificate no longer allows this.")
        manager.ledger.append(
            "agent_team_dispatched",
            {"step": step["id"], "worker_session_id": session_id, "digest": digest,
             "cert_id": self.context.child_cert_id, "signature_b64": signature},
            session_id=self.session_id, actor=f"agent:{self.lead}",
        )
        return {"status": "held", "session_id": session_id}

    def _finish(self) -> None:
        manager = self.manager
        for child in manager.children(self.session_id):
            if TRANSITIONS[child["state"]] or (
                child["child_cert_id"] and manager.certs.verify(child["child_cert_id"])["valid"]):
                raise InvariantViolation("A worker is still open.")
        steps, floor = [], "verified"
        for step in self.steps:
            result = self.results[step["id"]]
            row = manager.row(result["session_id"]) if result["status"] in ("closed", "stopped") else None
            verdict = row["verdict"] if row is not None else None
            steps.append({"id": step["id"], "entry_id": step["entry_id"], "capability": step["capability"], "status": result["status"],
                          "session_id": result["session_id"], "verdict": verdict, "output_hash": row["output_hash"] if verdict else None})
            if verdict == "quarantined":
                floor = "quarantined"
            elif verdict != "verified" and floor == "verified":
                floor = "escalated"
        manifest = {"plan_sha256": sha256_hex(canonical_json(self.inputs["plan"])), "steps": steps}
        manager.finish(self.context, self.inputs, self.files, manifest, verdict_floor=floor)

    def _status(self, waiting: list[dict[str, Any]]) -> dict[str, Any]:
        session = self.manager.show(self.session_id)
        blockers = [item for item in waiting if item["for"] != "earlier_step"]
        unique = list({(item["step"], item["for"]): item for item in blockers}.values())
        status = "waiting" if waiting else "done" if session["state"] == "licensed" else session["state"]
        return {"status": status, "waiting_for": unique, "session": session,
                "steps": {name: dict(result) for name, result in self.results.items()}}


def check_team(view: CheckView) -> list[str]:
    """Rebuild the team's manifest from the sealed ledger, not from the runner."""
    certs = view.runtime.agent_certs
    lead_cert = view.runtime.database.connection.execute(
        "SELECT child_cert_id FROM agent_sessions WHERE session_id=?", (view.session_id,)).fetchone()[0]
    moves: dict[str, list[dict[str, Any]]] = {}
    refused: dict[str, dict[str, Any]] = {}
    approved_at: dict[str, int] = {}
    dispatched: dict[str, dict[str, Any]] = {}
    for event in view.runtime.ledger.all_events():
        payload = event["payload"]
        if event["event_type"] == "agent_session_moved" and payload["parent_session_id"] == view.session_id:
            moves.setdefault(event["session_id"], []).append({**payload, "seq": event["seq"]})
        elif event["event_type"] == "agent_session_refused":
            refused[event["session_id"]] = payload
        elif event["event_type"] == "agent_session_approved" and payload["statement"]["operation"] == "approve_output":
            approved_at[event["session_id"]] = event["seq"]
        elif event["event_type"] == "agent_team_dispatched" and event["session_id"] == view.session_id:
            if payload["step"] in dispatched:
                return ["step_dispatched_twice"]
            dispatched[payload["step"]] = payload
    problems: list[str] = []
    plan = view.inputs["plan"]
    expected, passed_at = [], {}
    for step in step_order(plan):
        listed = next((item for item in view.output["steps"] if item["id"] == step["id"]), {})
        item = {"id": step["id"], "entry_id": step["entry_id"], "capability": step["capability"], "verdict": None, "output_hash": None}
        sent = dispatched.pop(step["id"], None)
        if sent is None:
            refusal = refused.get(listed.get("session_id"))
            if refusal is not None and (refusal["entry_id"], refusal["capability"]) == (step["entry_id"], step["capability"]):
                expected.append({**item, "status": "refused", "session_id": listed["session_id"]})
            else:
                if all(other in passed_at for other in needs(step)):
                    problems.append("step_skipped")
                expected.append({**item, "status": "blocked", "session_id": None})
            continue
        session_id = sent["worker_session_id"]
        history = moves.pop(session_id, [])
        digest = dispatch_digest(view.session_id, step, session_id)
        if sent["cert_id"] != lead_cert or sent["digest"] != digest or not certs.verify_action(
                lead_cert, view.capability, digest, sent["signature_b64"])["valid"]:
            problems.append("dispatch_not_signed_by_lead")
        if not history or (history[0]["entry_id"], history[0]["capability"], history[0]["team_step"]) != (
                step["entry_id"], step["capability"], step["id"]):
            problems.append("wrong_worker")
            continue
        last = history[-1]
        if last["to"] not in ("licensed", "refused", "terminated"):
            problems.append("worker_still_open")
        if last["child_cert_id"] and certs.verify(last["child_cert_id"])["valid"]:
            problems.append("worker_certificate_live")
        if any(passed_at.get(other, float("inf")) > history[0]["seq"] for other in needs(step)):
            problems.append("step_ran_too_early")
        if last["verdict"] == "verified":
            passed_at[step["id"]] = last["seq"]
        elif last["verdict"] == "escalated" and session_id in approved_at:
            passed_at[step["id"]] = approved_at[session_id]
        expected.append({**item, "status": "closed" if last["to"] == "licensed" else "stopped", "session_id": session_id,
                         "verdict": last["verdict"], "output_hash": last["output_hash"] if last["verdict"] else None})
    if moves or dispatched:
        problems.append("session_outside_the_plan")
    rebuilt = {"plan_sha256": sha256_hex(canonical_json(plan)), "steps": expected}
    if canonical_json(rebuilt) != canonical_json(view.output):
        problems.append("manifest_differs_from_ledger")
    return sorted(set(problems))
