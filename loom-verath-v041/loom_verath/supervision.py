"""Live supervision: an independent verdict on every agent session.

The supervisor never asks an agent whether its work is good. For each
(agent, capability) pair a separate check recomputes or re-reads the result.

* ``verified``: a bound check ran and found nothing wrong.
* ``escalated``: nothing is known to be wrong, but no check can prove it right
  (model-written drafts, or no check bound). A person decides.
* ``quarantined``: a check failed or crashed. The output is encrypted into its
  own table, never enters memory, and counts as a failure of the entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Mapping

if TYPE_CHECKING:  # pragma: no cover
    from .runtime import LoomVerathRuntime

VERDICTS = ("verified", "escalated", "quarantined")


@dataclass(frozen=True)
class CheckView:
    """What a check may see: the original inputs, the output and the runtime."""

    runtime: "LoomVerathRuntime"
    session_id: str
    entry_id: str
    capability: str
    as_of: str
    inputs: dict[str, Any]
    files: Mapping[str, bytes]
    output: dict[str, Any]


Check = Callable[[CheckView], list[str]]


class Supervisor:
    def __init__(self, checks: Mapping[tuple[str, str], Check] | None = None):
        self.checks = dict(checks or {})

    def bind(self, entry_id: str, capability: str, check: Check) -> None:
        self.checks[(entry_id, capability)] = check

    def judge(self, view: CheckView, *, provable: bool) -> tuple[str, list[str]]:
        """Return (verdict, reasons). ``provable=False`` caps the verdict at escalated."""
        check = self.checks.get((view.entry_id, view.capability))
        if check is None:
            return "escalated", ["no_check_bound"]
        try:
            problems = [str(item)[:200] for item in check(view)]
        except Exception as exc:  # a check that cannot finish must never pass the output
            return "quarantined", [f"check_failed:{type(exc).__name__}"]
        if problems:
            return "quarantined", problems[:20]
        return ("verified", []) if provable else ("escalated", ["needs_human_judgement"])


def check_agent_loop(view: CheckView) -> list[str]:
    """Replay every step of a planner loop and compare it with the sealed record."""
    from .agent_loop import replay_loop

    output, problems = view.output, []
    replay = replay_loop(view.runtime, output["loop_id"])
    if not replay.get("complete"):
        return ["loop_not_sealed"]
    if not replay["ledger_chain_valid"]:
        problems.append("ledger_invalid")
    if not replay["all_deterministic_steps_match"]:
        problems.append("replay_mismatch")
    if replay["status"] != output["status"]:
        problems.append("status_mismatch")
    if [step["session_id"] for step in replay["steps"]] != output["session_ids"]:
        problems.append("sessions_mismatch")
    if output["steps_executed"] != len(output["session_ids"]):
        problems.append("step_count_mismatch")
    if output["steps_executed"] > view.inputs.get("max_steps", 6):
        problems.append("step_budget_exceeded")
    return problems
