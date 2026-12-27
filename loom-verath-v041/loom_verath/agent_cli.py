"""Command line for the agent overlay: ring-init, registry, session and team."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .agent_checks import offline_checks
from .agent_drafts import draft_checks, draft_executors
from .agent_executors import offline_executors
from .agent_identity import AgentCredential
from .agent_jobs import JOBS
from .agent_registry import RatifierKey, RegistryDenied
from .agent_sandbox import MODES
from .agent_sessions import PLANNER_KEY, SessionManager, WorkOrder
from .agent_teams import TeamRunner, enable_teams, step_order
from .keystore import RING_ENV, Asker, key_files, reseal
from .providers import chatgpt_provider, claude_provider

if TYPE_CHECKING:  # pragma: no cover
    from .runtime import LoomVerathRuntime

OLD_RING_ENV = "LOOM_VERATH_OLD_RING_PASSPHRASE"
COMMANDS = {"ring-init", "registry", "session", "team"}


def add_parsers(commands: Any) -> None:
    ring = commands.add_parser("ring-init", help="Make your ring key, pin its public half and load the dormant agents")
    ring.add_argument("--key-out", required=True, help="New private key file. Keep it off this computer")
    ring.add_argument("--old-ring", help="Current ring key, needed to replace it")
    ring.add_argument("--plaintext-keys", action="store_true", help="Leave key files unencrypted (not advised)")

    registry = commands.add_parser("registry", help="See and approve registered agents").add_subparsers(dest="registry_command", required=True)
    listing = registry.add_parser("list", help="List agents, their status and their working jobs")
    listing.add_argument("--capability", help="Only agents that list exactly this capability")
    registry.add_parser("show", help="Show one agent's full entry").add_argument("entry_id")
    for name, text in (("ratify", "Activate agents with your ring"), ("reinstate", "Reactivate a suspended agent")):
        grant = registry.add_parser(name, help=text)
        grant.add_argument("entry_ids", nargs="+")
        grant.add_argument("--ring", required=True, help="Ring private key file")
        grant.add_argument("--key-dir", required=True, help="Directory for the new agent key files")
    suspend = registry.add_parser("suspend", help="Suspend an agent now. Needs no ring")
    suspend.add_argument("entry_id")
    suspend.add_argument("--reason", required=True)
    strike = registry.add_parser("strike", help="Retire an agent for good")
    strike.add_argument("entry_id")
    strike.add_argument("--ring", required=True)
    registry.add_parser("replay", help="Check every entry against the ledger")

    session = commands.add_parser("session", help="Run and inspect agent sessions").add_subparsers(dest="session_command", required=True)
    run = session.add_parser("run", help="Open a session and run it, or leave it held for the ring")
    run.add_argument("entry_id")
    run.add_argument("capability")
    run.add_argument("--input", default="{}", help="Inputs as JSON, or @file.json")
    run.add_argument("--file", action="append", default=[], help="File inside the workspace. Repeat for more")
    run.add_argument("--ring", help="Approve this session now if it is held")
    run.add_argument("--ttl", type=int, default=900)
    resume = session.add_parser("resume", help="Run a session that has been approved")
    for item in (run, resume):
        _work_options(item)
    resume.add_argument("session_id")
    approve = session.add_parser("approve", help="Sign one held session, or one draft with --output")
    approve.add_argument("session_id")
    approve.add_argument("--ring", required=True)
    approve.add_argument("--output", action="store_true", help="Approve the exact text of an escalated draft")
    for name, text in (("reject", "Refuse a held session"), ("stop", "Stop an open session and its workers")):
        session.add_parser(name, help=text).add_argument("session_id")
    show = session.add_parser("show", help="Show one session")
    show.add_argument("session_id")
    show.add_argument("--output", action="store_true", help="Include the output")
    show.add_argument("--quarantine", action="store_true", help="Include quarantined output. This look is recorded")
    session.add_parser("list", help="List sessions")
    session.add_parser("sweep", help="Close sessions whose lifetime has ended")

    team = commands.add_parser("team", help="Agents working together on a plan you wrote (BRIDGE / RESEARCH)").add_subparsers(
        dest="team_command", required=True)
    team.add_parser("check", help="Check a plan's shape without running it").add_argument("plan")
    team_run = team.add_parser("run", help="Approve a plan with your ring and run it")
    team_run.add_argument("lead")
    team_run.add_argument("plan", help="Plan JSON file")
    team_run.add_argument("--ring", required=True, help="Signs the plan and each step that needs the ring")
    _work_options(team_run)
    team.add_parser("show", help="Show a team's manifest").add_argument("session_id")


def _work_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--key-dir", required=True, help="Directory with the agent key files")
    parser.add_argument("--workspace", default=".", help="Agents can read named files under here only")
    parser.add_argument("--provider", choices=["claude", "chatgpt"], help="Turn on the drafting agents with this model provider")
    parser.add_argument("--sandbox", choices=MODES, default="auto",
                        help="required refuses to run an offline agent without full isolation; auto uses the best available")
    parser.add_argument("--model", help="Model id for --provider")


def _manager(runtime: "LoomVerathRuntime", args: argparse.Namespace, *, teams: bool = False) -> SessionManager:
    executors, checks = offline_executors(), {**offline_checks(), **draft_checks()}
    if getattr(args, "provider", None):
        if not args.model:
            raise ValueError("--provider needs --model")
        make = {"claude": claude_provider, "chatgpt": chatgpt_provider}[args.provider]
        executors.update(draft_executors(runtime, lambda text: make(model=args.model, system_prompt=text)))
    manager = SessionManager(runtime, workspace=getattr(args, "workspace", None), executors=executors, checks=checks, teams_enabled=teams,
                             sandbox=getattr(args, "sandbox", "auto"))
    return enable_teams(manager) if teams else manager


def _credential(runtime: "LoomVerathRuntime", entry_id: str, key_dir: str) -> AgentCredential:
    item = runtime.agent_registry.get(entry_id)
    if item["cert_id"] is None:
        raise RegistryDenied(f"{entry_id} is {item['status']}. Ratify it first.")
    return AgentCredential.from_key_file(item["cert_id"], entry_id, Path(key_dir) / f"{item['cert_id']}.pem", runtime.key_passphrase)


def _json_input(text: str) -> Any:
    return json.loads(Path(text[1:]).read_text(encoding="utf-8") if text.startswith("@") else text)


def _ring_init(runtime: "LoomVerathRuntime", args: argparse.Namespace) -> dict[str, Any]:
    target = Path(args.key_out).resolve()
    if target.is_relative_to(runtime.data_dir):
        raise ValueError("Keep the ring outside the runtime's data directory.")
    registry = runtime.agent_registry
    old = RatifierKey.load(Path(args.old_ring), Asker(OLD_RING_ENV, "the old ring").current) if args.old_ring else None
    if registry.ratifier_public_key() is not None and old is None:
        raise RegistryDenied("A ring is already pinned. Give --old-ring to replace it.")
    ring_secret = keys_secret = None
    if not args.plaintext_keys:
        ring_secret = args.ring_asker.new()
        keys_secret = args.keys_asker.current() if runtime.keys_sealed else args.keys_asker.new()
        if ring_secret == keys_secret:
            raise ValueError("Give the ring a different passphrase from this computer's keys. Nothing was written.")
    ring = RatifierKey.generate()
    ring.write(target, ring_secret)
    try:
        registry.pin_ratifier(ring.public_key_b64, signed_by=old)
    except BaseException:
        target.unlink()  # this call made the file, and nothing trusts it
        raise
    if not registry.list_entries():
        registry.load_catalogue()
    if keys_secret is not None:
        sealed = reseal(key_files(runtime.data_dir), keys_secret, keys_secret)
        if sealed:
            runtime.ledger.append("keys_sealed", {"purposes": sealed}, actor="founder")
    return {"ring_public_key": ring.public_key_b64, "key_file": str(target),
            "ring_sealed": ring_secret is not None, "runtime_keys_sealed": runtime.keys_sealed, "agents_registered": len(registry.list_entries()),
            "agents_active": sum(item["status"] == "active" for item in registry.list_entries()),
            "next": "Move the key file off this computer. Anyone who has it can approve agents."}


def _registry(runtime: "LoomVerathRuntime", args: argparse.Namespace) -> Any:
    registry, command = runtime.agent_registry, args.registry_command
    if command == "list":
        jobs: dict[str, list[str]] = {}
        for entry_id, capability in [PLANNER_KEY, *JOBS]:
            jobs.setdefault(entry_id, []).append(capability)
        for entry_id, capability in draft_checks():
            jobs.setdefault(entry_id, []).append(f"{capability} (needs a model)")
        chosen = set(registry.find_by_capability(args.capability)) if args.capability else None
        return [{"entry_id": item["entry_id"], "name": item["entry"]["name"], "tier": item["entry"]["tier"],
                 "status": item["status"], "working_jobs": jobs.get(item["entry_id"], [])}
                for item in registry.list_entries() if chosen is None or item["entry_id"] in chosen]
    if command == "show":
        item = registry.get(args.entry_id)
        return {**item, "limits": registry.limits(item)}
    if command in {"ratify", "reinstate"}:
        ring, folder, done = RatifierKey.load(Path(args.ring), args.ring_asker.current), Path(args.key_dir), []
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        sealed = runtime.keys_sealed
        for entry_id in args.entry_ids:
            credential = getattr(registry, command)(entry_id, ring)
            path = folder / f"{credential.cert_id}.pem"
            credential.write_key(path, runtime.key_passphrase if sealed else None)
            done.append({"entry_id": entry_id, "status": "active", "cert_id": credential.cert_id, "key_file": str(path), "key_sealed": sealed})
        return done
    if command == "suspend":
        return registry.suspend(args.entry_id, actor="founder", reason=args.reason)
    if command == "strike":
        return registry.strike(args.entry_id, RatifierKey.load(Path(args.ring), args.ring_asker.current))
    return registry.replay()


def _with_output(manager: SessionManager, session: dict[str, Any]) -> dict[str, Any]:
    if session["state"] == "licensed" and session["verdict"] != "quarantined":
        return {**session, "output": manager.output(session["session_id"])}
    return session


def _session(runtime: "LoomVerathRuntime", args: argparse.Namespace) -> Any:
    command = args.session_command
    manager = _manager(runtime, args)
    if command == "run":
        order = WorkOrder(args.entry_id, args.capability, _json_input(args.input), tuple(args.file), ttl_seconds=args.ttl)
        ring = RatifierKey.load(Path(args.ring), args.ring_asker.current) if args.ring else None
        session = manager.run(order, _credential(runtime, args.entry_id, args.key_dir), ring)
        return _with_output(manager, session)
    if command == "resume":
        entry_id = manager.row(args.session_id)["entry_id"]
        return _with_output(manager, manager.execute(args.session_id, _credential(runtime, entry_id, args.key_dir)))
    if command == "approve":
        ring = RatifierKey.load(Path(args.ring), args.ring_asker.current)
        return (manager.approve_output if args.output else manager.approve)(args.session_id, ring)
    if command == "reject":
        return manager.reject(args.session_id)
    if command == "stop":
        manager.terminate(args.session_id, reason="stopped_by_founder", actor="founder")
        return manager.show(args.session_id)
    if command == "show":
        session = manager.show(args.session_id)
        if args.output:
            session["output"] = manager.output(args.session_id)
        if args.quarantine:
            session["quarantine"] = manager.read_quarantine(args.session_id, actor="founder")
        return session
    if command == "sweep":
        return {"closed_now": manager.sweep(), "still_open": [
            item["session_id"] for item in manager.list_sessions() if item["closed_at"] is None]}
    return manager.list_sessions()


def _ask_about_draft(manager: SessionManager, session_id: str, ring: RatifierKey) -> bool:
    """Show the exact draft and ask. Without a person at the keyboard the answer is no."""
    print(json.dumps(manager.output(session_id), ensure_ascii=False, indent=2), file=sys.stderr)
    if not sys.stdin.isatty():
        print("A draft needs a person to read it, so the team stops here.", file=sys.stderr)
        return False
    print("Type approve to pass this exact text to the next step:", file=sys.stderr)
    if sys.stdin.readline().strip() != "approve":
        return False
    manager.approve_output(session_id, ring)
    return True


def _team(runtime: "LoomVerathRuntime", args: argparse.Namespace) -> Any:
    if args.team_command == "check":
        order = step_order(json.loads(Path(args.plan).read_text(encoding="utf-8")))
        return {"valid": True, "order": [f"{step['id']}: {step['entry_id']} {step['capability']}" for step in order]}
    manager = _manager(runtime, args, teams=True)
    if args.team_command == "show":
        session = _with_output(manager, manager.show(args.session_id))
        return {**session, "workers": [manager.show(row["session_id"]) for row in manager.children(args.session_id)]}
    plan = json.loads(Path(args.plan).read_text(encoding="utf-8"))
    ring = RatifierKey.load(Path(args.ring), args.ring_asker.current)
    entries = {args.lead, *(step["entry_id"] for step in step_order(plan))}
    runner = TeamRunner(manager, {entry_id: _credential(runtime, entry_id, args.key_dir) for entry_id in entries})
    session = runner.open(args.lead, plan)
    manager.approve(session["session_id"], ring)
    try:
        result = runner.advance(ring)
        while result["status"] == "waiting":
            if not all(_ask_about_draft(manager, item["session_id"], ring) for item in result["waiting_for"]):
                break
            result = runner.advance(ring)
    finally:
        if manager.show(session["session_id"])["closed_at"] is None:
            runner.stop(reason="stopped_by_founder")
    return {"steps": result["steps"], "session": _with_output(manager, manager.show(session["session_id"]))}


def run(runtime: "LoomVerathRuntime", args: argparse.Namespace) -> Any:
    args.ring_asker = Asker(RING_ENV, "the ring")
    return {"ring-init": _ring_init, "registry": _registry, "session": _session, "team": _team}[args.command](runtime, args)
