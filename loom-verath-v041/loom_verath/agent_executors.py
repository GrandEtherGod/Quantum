"""The offline agents: 49 narrow jobs, all deterministic, none with network access.

``compute`` is the whole of an agent's work. It runs in a separate, shut-in
process (``agent_sandbox``) and gets data only: no paths, keys or runtime.

Each function does one job on the files and inputs named in the session. It
returns plain data, never prose it made up. ``agent_checks`` recomputes every
result with different code before the session can close as ``verified``.
"""

from __future__ import annotations

import csv
import hashlib
import html.parser
import io
import ipaddress
import itertools
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Decimal, localcontext
from fractions import Fraction
from typing import Any, Callable, Mapping

from .agent_jobs import (
    HEALTH_QUESTIONS,
    HEALTH_STATEMENT,
    JOBS,
    LEVELS,
    MESSAGES,
    QUOTES,
    RECOVERY_STEPS,
    SAFETY_FIRST,
    SAFETY_REVIEW,
    SAFETY_SECTIONS,
    UNITS,
    id_list,
    load_manifest,
    load_records,
    load_table,
)
from .agent_sessions import OPEN_STATES, Executor, SessionContext, WorkRefused, decode
from .utils import canonical_json, sha256_hex

Key = tuple[str, str]
Finding = tuple[str, str, str | None]
_RECORDS: dict[Key, Callable[..., tuple[list[Finding], dict[str, Any]]]] = {}
_CUSTOM: dict[Key, Callable[..., dict[str, Any]]] = {}


def record_job(entry_id: str, capability: str):
    def bind(function):
        _RECORDS[(entry_id, capability)] = function
        return function

    return bind


def custom_job(entry_id: str, capability: str):
    def bind(function):
        _CUSTOM[(entry_id, capability)] = function
        return function

    return bind


def plain(value: Decimal | int) -> str:
    """A decimal as short plain text: 1.50 -> 1.5, never 1E+3."""
    text = format(Decimal(value).normalize(), "f")
    return "0" if text == "-0" else text


def ratio(value: Fraction) -> str:
    return str(value)


# -- record jobs --------------------------------------------------------
@record_job("goetia.04.samigina", "records.checklist")
def _records(params, required, present):
    want, have = {row["id"] for row in required}, {row["id"] for row in present}
    found = [("missing_record", item, None) for item in want - have]
    found += [("unexpected_record", item, None) for item in have - want]
    return found, {"required": len(want), "matched": len(want & have)}


@record_job("goetia.06.valefor", "audit.loss")
def _loss(params, rows):
    found, short, extra, value, unpriced = [], 0, 0, Decimal(0), 0
    for row in rows:
        difference = row["counted"] - row["expected"]
        if difference < 0:
            found.append(("shortage", row["id"], str(-difference)))
            short -= difference
            if row["unit_value"] is None:
                unpriced += 1
            else:
                value -= difference * row["unit_value"]
        elif difference > 0:
            found.append(("surplus", row["id"], str(difference)))
            extra += difference
    return found, {"units_short": short, "units_over": extra, "value_short": plain(value), "shortages_without_value": unpriced}


@record_job("goetia.08.barbatos", "assets.sweep:read")
def _repeats(params, rows):
    first, found, total = {}, [], Decimal(0)
    for row in sorted(rows, key=lambda row: (row["date"], row["id"])):
        if row["amount"] <= 0:
            continue
        key = row["payee"], row["amount"]
        if key in first:
            found.append(("repeated_charge", row["id"], first[key]))
            total += row["amount"]
        else:
            first[key] = row["id"]
    return found, {"repeated_total": plain(total)}


@record_job("goetia.14.leraje", "neglect.rank")
def _neglect(params, rows):
    today = date.fromisoformat(params["as_of"])
    ranking = []
    for row in rows:
        age = (today - date.fromisoformat(row["opened"])).days
        ranking.append({"id": row["id"], "age_days": age, "score": age * (6 - row["priority"])})
    ranking.sort(key=lambda item: (-item["score"], -item["age_days"], item["id"]))
    return [], {"ranking": ranking}


@record_job("goetia.20.purson", "asset.verify")
def _assets(params, assets, support):
    values = {row["id"]: row["value"] for row in assets}
    found, seen = [], set()
    for row in support:
        if row["asset_id"] not in values:
            found.append(("record_without_asset", row["id"], row["asset_id"]))
            continue
        seen.add(row["asset_id"])
        listed = values[row["asset_id"]]
        if listed is not None and row["value"] is not None and listed != row["value"]:
            found.append(("value_differs", row["id"], row["asset_id"]))
    found += [("unsupported_asset", item, None) for item in values if item not in seen]
    return found, {"assets": len(values), "supported": len(seen)}


@record_job("goetia.34.furfur", "source.grade")
def _grade(params, rows):
    grades = []
    for row in rows:
        reasons = [name for name in ("named_author", "dated", "primary_source", "corroborated") if row[name]]
        score = len(reasons)
        if row["contradicted"]:
            reasons.append("contradicted")
            score -= 2
        grades.append({"id": row["id"], "score": score, "grade": {4: "A", 3: "B", 2: "C"}.get(score, "D"), "reasons": reasons})
    return [], {"grades": sorted(grades, key=lambda item: item["id"])}


@record_job("goetia.70.seere", "custody.verify")
def _custody(params, rows):
    found, holders = [], {}
    by_item = defaultdict(list)
    for row in rows:
        by_item[row["item"]].append(row)
    for item, log in by_item.items():
        log.sort(key=lambda row: (row["received_at"], row["id"]))
        for row in log:
            if row["released_at"] is not None and row["released_at"] < row["received_at"]:
                found.append(("released_before_received", row["id"], None))
        for before, after in itertools.pairwise(log):
            if before["released_at"] is None:
                found.append(("missing_release", before["id"], after["id"]))
            elif after["received_at"] > before["released_at"]:
                found.append(("custody_gap", after["id"], before["id"]))
            elif after["received_at"] < before["released_at"]:
                found.append(("custody_overlap", after["id"], before["id"]))
        holders[item] = log[-1]["holder"] if log[-1]["released_at"] is None else None
    return found, {"current_holders": holders}


@record_job("goetia.12.sitri", "consent.check")
def _consent(params, rows):
    found = []
    for row in rows:
        if row["contact_refused"]:
            found.append(("contact_refused", row["id"], None))
        if not row["consent_recorded"]:
            found.append(("consent_missing", row["id"], None))
        elif row["consent_expires"] is not None and row["consent_expires"] < params["as_of"]:
            found.append(("consent_expired", row["id"], row["consent_expires"]))
    flagged = {item for _, item, _ in found}
    return found, {"no_flags": sorted(row["id"] for row in rows if row["id"] not in flagged)}


def _overdue(row, last, as_of, never, late):
    if row[last] is None:
        return [(never, row["id"], None)]
    if row[last] > as_of:
        return [("date_in_future", row["id"], row[last])]
    due = (date.fromisoformat(row[last]) + timedelta(days=row["interval_days"])).isoformat()
    return [(late, row["id"], due)] if due < as_of else []


@record_job("goetia.23.aim", "fire.audit")
def _fire(params, rows):
    found = []
    for row in rows:
        if not row["present"]:
            found.append(("missing_item", row["id"], None))
        else:
            found += _overdue(row, "last_checked", params["as_of"], "never_checked", "check_overdue")
    return found, {}


@record_job("goetia.43.sabnock", "inspection.review")
def _inspection(params, rows):
    found = []
    for row in rows:
        if row["result"] == "fail":
            found.append(("failed_inspection", row["id"], None))
        found += _overdue(row, "last_inspected", params["as_of"], "never_inspected", "inspection_overdue")
    return found, {}


@record_job("goetia.38.halphas", "stock.readiness")
def _stock(params, rows):
    if params["target_days"] < 0:
        raise WorkRefused("target_days cannot be negative")
    found, supply = [], {}
    for row in rows:
        days = int(row["stock"] // row["daily_use"]) if row["daily_use"] else None
        supply[row["id"]] = days
        if days is not None and row["stock"] < params["target_days"] * row["daily_use"]:
            found.append(("below_target", row["id"], str(days)))
    return found, {"full_days_of_supply": supply}


@record_job("goetia.40.raum", "asset.records")
def _owners(params, rows):
    owners = defaultdict(set)
    for row in rows:
        owners[row["asset"]].add(row["owner"])
    return [("conflicting_owner", row["id"], row["asset"]) for row in rows if len(owners[row["asset"]]) > 1], {}


def _checklist(missing, expired):
    def run(params, rows):
        found = []
        for row in rows:
            if row["required"] and not row["present"]:
                found.append((missing, row["id"], None))
            if row["present"] and row["expires"] is not None and row["expires"] < params["as_of"]:
                found.append((expired, row["id"], row["expires"]))
        return found, {}

    return run


record_job("goetia.41.focalor", "route.checklist")(_checklist("missing_required", "expired"))
record_job("goetia.42.vepar", "shipping.checklist")(_checklist("missing_document", "expired_document"))


@record_job("goetia.56.gremory", "asset.search")
def _search(params, rows):
    query = params["query"].casefold()
    return [("match", row["id"], row["location"]) for row in rows if query in row["item"].casefold()], {}


@record_job("goetia.63.andras", "conflict.timeline")
def _timeline(params, rows):
    return [], {"timeline": sorted(rows, key=lambda row: (row["date"], row["id"]))}


@record_job("goetia.71.dantalion", "simulation.label")
def _labels(params, rows):
    found = [("missing_label", row["id"], None) for row in rows if not row["labelled"]]
    found += [("missing_likeness_consent", row["id"], None) for row in rows if row["uses_likeness"] and row["consent_ref"] is None]
    return found, {}


def _overlaps(rows):
    found, latest = [], None
    for row in sorted(rows, key=lambda row: (row["start"], row["id"])):
        if latest is not None and row["start"] < latest["end"]:
            found.append(("overlap", row["id"], latest["id"]))
        if latest is None or row["end"] > latest["end"]:
            latest = row
    return found


@record_job("goetia.18.bathin", "travel.plan")
def _travel(params, rows):
    found = _overlaps(rows)
    for before, after in itertools.pairwise(sorted(rows, key=lambda row: (row["start"], row["id"]))):
        if after["origin"] != before["destination"]:
            found.append(("location_gap", after["id"], before["id"]))
    return found, {"total_cost": plain(sum((row["cost"] for row in rows), Decimal(0)))}


@record_job("goetia.67.amdusias", "cue.review")
def _cues(params, rows):
    found = _overlaps(rows)
    found += [("too_loud", row["id"], plain(row["level_db"])) for row in rows if row["level_db"] > params["max_level_db"]]
    found += [("unlicensed_sample", row["id"], None) for row in rows if row["uses_sample"] and row["licence_ref"] is None]
    return found, {}


@record_job("goetia.36.stolas", "observation.review")
def _observations(params, rows):
    return [(f"missing_{name}", row["id"], None) for row in rows
            for name in ("date", "location", "observer", "description") if row[name] is None], {}


@record_job("goetia.45.vine", "portfolio.rollup")
def _portfolio(params, rows):
    tasks = {row["id"]: row for row in rows}
    found, rollup = [], {}
    for row in rows:
        counts = rollup.setdefault(row["project"], {"todo": 0, "doing": 0, "blocked": 0, "done": 0})
        counts[row["status"]] += 1
        needs = row["depends_on"]
        if needs is None:
            continue
        if needs not in tasks:
            found.append(("unknown_dependency", row["id"], needs))
            continue
        if row["status"] != "done" and tasks[needs]["status"] != "done":
            found.append(("waiting_on_dependency", row["id"], needs))
        if tasks[needs]["project"] != row["project"]:
            found.append(("cross_project_dependency", row["id"], needs))
    return found, {"projects": rollup}


@record_job("goetia.48.haagenti", "notebook.review")
def _notebook(params, rows):
    found = []
    for row in rows:
        if row["claims_change"]:
            if row["before"] is None or row["after"] is None:
                found.append(("unmeasured_change", row["id"], None))
            elif row["before"] == row["after"]:
                found.append(("no_measured_difference", row["id"], None))
    return found, {}


@record_job("goetia.51.balam", "exposure.audit")
def _exposure(params, rows):
    found = []
    for row in rows:
        if LEVELS.index(row["audience"]) < LEVELS.index(row["sensitivity"]):
            found.append(("shared_too_widely", row["id"], row["audience"]))
        limit = (date.fromisoformat(row["kept_since"]) + timedelta(days=row["retention_days"])).isoformat()
        if limit < params["as_of"]:
            found.append(("kept_too_long", row["id"], limit))
    return found, {}


@record_job("goetia.52.alloces", "progress.summarize")
def _progress(params, rows):
    learners, logs = {}, defaultdict(list)
    for row in rows:
        logs[row["learner"]].append(row)
    for name, mine in logs.items():
        scores = [row["score"] for row in mine if row["score"] is not None]
        average = None
        if scores:
            average = plain((sum(scores) / len(scores)).quantize(Decimal("0.01"), ROUND_HALF_EVEN))
        learners[name] = {
            "sessions": len(mine),
            "minutes": plain(sum(row["minutes"] for row in mine)),
            "scored_sessions": len(scores),
            "average_score": average,
            "first": min(row["date"] for row in mine),
            "last": max(row["date"] for row in mine),
        }
    return [], {"learners": learners}


@record_job("goetia.59.orias", "dossier.review")
def _dossier(params, rows):
    found = []
    for row in rows:
        if row["evidence"] is None:
            found.append(("claim_without_evidence", row["id"], None))
        elif row["evidence_source"] is not None and row["evidence_source"].strip().casefold() == "self":
            found.append(("self_attested", row["id"], None))
    return found, {}


@record_job("goetia.61.zagan", "substitution.compare")
def _substitution(params, rows):
    totals = {row["id"]: row["unit_cost"] * row["quantity"] for row in rows}
    cheapest = {}
    for category in {row["category"] for row in rows}:
        fit = [row["id"] for row in rows if row["category"] == category and row["meets_requirements"]]
        lowest = min((totals[item] for item in fit), default=None)
        cheapest[category] = sorted(item for item in fit if totals[item] == lowest)
    found = [("fails_requirements", row["id"], None) for row in rows if not row["meets_requirements"]]
    return found, {"total_cost": {item: plain(value) for item, value in totals.items()}, "lowest_cost_that_fits": cheapest}


@record_job("goetia.62.valac", "inventory.review")
def _inventory(params, rows):
    found = [("no_ownership_proof", row["id"], None) for row in rows if row["ownership_proof"] is None]
    return found + [("missing_location", row["id"], None) for row in rows if row["location"] is None], {}


@record_job("goetia.68.belial", "governance.review")
def _governance(params, rows):
    found = []
    for row in rows:
        if row["conflict_declared"] is None:
            found.append(("conflict_declaration_missing", row["id"], None))
        elif row["conflict_declared"]:
            found.append(("declared_conflict", row["id"], None))
        if row["reason"] is None:
            found.append(("reason_missing", row["id"], None))
    return found, {}


@record_job("goetia.69.decarabia", "catalogue.review")
def _catalogue(params, rows):
    names = defaultdict(list)
    for row in rows:
        if row["name"] is not None:
            names[row["name"].strip().casefold()].append(row["id"])
    found = [("duplicate_name", item, None) for ids in names.values() if len(ids) > 1 for item in ids]
    found += [(f"missing_{name}", row["id"], None) for row in rows
              for name in ("name", "category", "reference") if row[name] is None]
    return found, {}


@record_job("goetia.66.cimejes", "argument.map")
def _argument(params, rows):
    supports = {row["id"]: id_list(row["supported_by"]) for row in rows}
    found = [("unsupported_claim", row["id"], None) for row in rows if not supports[row["id"]] and row["evidence"] is None]
    found += [("unknown_support", item, other) for item, others in supports.items() for other in set(others) if other not in supports]
    # Tarjan's strongly connected components, without recursion.
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    for root in supports:
        if root in index:
            continue
        work = [(root, iter(supports[root]))]
        index[root] = low[root] = len(index)
        stack.append(root)
        on_stack.add(root)
        while work:
            node, others = work[-1]
            for other in others:
                if other not in supports:
                    continue
                if other not in index:
                    index[other] = low[other] = len(index)
                    stack.append(other)
                    on_stack.add(other)
                    work.append((other, iter(supports[other])))
                    break
                if other in on_stack:
                    low[node] = min(low[node], index[other])
            else:
                work.pop()
                if work:
                    low[work[-1][0]] = min(low[work[-1][0]], low[node])
                if low[node] == index[node]:
                    group = []
                    while not group or group[-1] != node:
                        group.append(stack.pop())
                        on_stack.discard(group[-1])
                    if len(group) > 1 or node in supports[node]:
                        found += [("circular_support", item, None) for item in group]
    return found, {}


@record_job("goetia.39.malphas", "plan.schedule")
def _schedule(params, rows):
    needs = {row["id"]: set(id_list(row["depends_on"])) for row in rows}
    length = {row["id"]: row["duration"] for row in rows}
    followers = defaultdict(list)
    for task, before in needs.items():
        for other in before:
            followers[other].append(task)
    order = [task for task in needs if not needs[task]]
    waiting = {task: len(before) for task, before in needs.items()}
    for task in order:
        for other in followers[task]:
            waiting[other] -= 1
            if not waiting[other]:
                order.append(other)
    start: dict[str, Decimal] = {}
    for task in order:
        start[task] = max((start[other] + length[other] for other in needs[task]), default=Decimal(0))
    total = max(start[task] + length[task] for task in order)
    latest: dict[str, Decimal] = {}
    for task in reversed(order):
        latest[task] = min((latest[other] for other in followers[task]), default=total) - length[task]
    tasks = {task: {"earliest_start": plain(start[task]), "latest_start": plain(latest[task]),
                    "slack": plain(latest[task] - start[task]), "critical": latest[task] == start[task]} for task in order}
    return [], {"total_duration": plain(total), "tasks": tasks}


# -- exact arithmetic ---------------------------------------------------
class _NotComputable(ValueError):
    pass


def _bounded(value: Fraction) -> Fraction:
    if max(value.numerator.bit_length(), value.denominator.bit_length()) > 10_000:
        raise _NotComputable
    return value


class _Sum:
    """Recursive-descent evaluator over exact fractions. No ``eval``."""

    def __init__(self, text: str):
        self.tokens = re.findall(r"\d+(?:\.\d+)?|\S", text, re.ASCII)
        self.at = 0

    def peek(self) -> str:
        return self.tokens[self.at] if self.at < len(self.tokens) else ""

    def take(self) -> str:
        token = self.peek()
        self.at += 1
        return token

    def value(self) -> Fraction:
        result = self.sum()
        if self.at != len(self.tokens):
            raise _NotComputable
        return result

    def sum(self) -> Fraction:
        result = self.product()
        while self.peek() in ("+", "-"):
            if self.take() == "+":
                result = _bounded(result + self.product())
            else:
                result = _bounded(result - self.product())
        return result

    def product(self) -> Fraction:
        result = self.signed()
        while self.peek() in ("*", "/"):
            if self.take() == "*":
                result = _bounded(result * self.signed())
            else:
                divisor = self.signed()
                if not divisor:
                    raise _NotComputable
                result = _bounded(result / divisor)
        return result

    def signed(self) -> Fraction:
        negative = False
        while self.peek() in ("+", "-"):
            negative ^= self.take() == "-"
        result = self.power()
        return -result if negative else result

    def power(self) -> Fraction:
        base = self.atom()
        if self.peek() != "^":
            return base
        self.take()
        exponent = self.signed()
        if exponent.denominator != 1 or not 0 <= exponent <= 64:
            raise _NotComputable
        return _bounded(base ** int(exponent))

    def atom(self) -> Fraction:
        token = self.take()
        if token == "(":
            result = self.sum()
            if self.take() != ")":
                raise _NotComputable
            return result
        if not token[:1].isascii() or not token[:1].isdigit():
            raise _NotComputable
        return Fraction(token)


@record_job("goetia.32.asmoday", "math.verify")
def _math(params, rows):
    results = []
    for row in rows:
        try:
            value, claimed = _Sum(row["expression"]).value(), _Sum(row["claimed"]).value()
        except _NotComputable:
            results.append({"id": row["id"], "status": "not_computable", "value": None})
            continue
        results.append({"id": row["id"], "status": "correct" if value == claimed else "incorrect", "value": ratio(value)})
    return [], {"results": sorted(results, key=lambda item: item["id"])}


# -- jobs with their own shape ------------------------------------------
_DATE = re.compile(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])")
_DIGITS = re.compile(r"\+?\(?[0-9](?:[ \t\u00a0.()\-]{0,3}[0-9])+")
_KEY_BLOCK = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----.*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\Z)", re.S)
_ASSIGNED = re.compile(
    r"(?i)(?:password|passwd|secret|token|api[_-]?key)[\"']?[ \t]{0,20}[:=][ \t]{0,20}[\"']?([^\s\"',;]{6,})")
_TOKEN = re.compile(r"[A-Za-z0-9_\-]{24,}")
# A known prefix counts even when other text is glued in front of it.
_KNOWN_KEY = re.compile(
    r"(?<![A-Za-z])(?=[A-Za-z0-9_\-]{16})(?:sk[-_]|[pr]k_|gh[pos]_|github_pat_|xox|AKIA|ASIA|AIza|glpat-)[A-Za-z0-9_\-]+")
_IPV4 = re.compile(r"(?<![0-9])(?<![0-9]\.)(?:[0-9]{1,3}\.){3}[0-9]{1,3}(?![0-9]|\.[0-9])")
_IPV6 = re.compile(r"(?<![0-9A-Za-z:])[0-9A-Fa-f:]{2,39}(?![0-9A-Za-z:])")
_NOT_IN_EMAIL = " \t\r\n\f\v\u00a0@<>()[]{},;:\"'"


def _luhn(digits: str) -> bool:
    total = 0
    for place, digit in enumerate(reversed(digits)):
        value = int(digit) * (1 + place % 2)
        total += value - 9 if value > 9 else value
    return total % 10 == 0


def private_spans(text: str) -> list[tuple[int, int, str]]:
    """Merged (start, end, kind) spans of personal data and secrets.

    Covering one span can expose another that was glued to it, so the text
    between spans is searched again until nothing new turns up.
    """
    spans, waiting = [], [(0, len(text))]
    while waiting:
        low, high = waiting.pop()
        found = _scan(text[low:high])
        at = 0
        for start, end, kind in found:
            spans.append((low + start, low + end, kind))
            waiting.append((low + at, low + start))
            at = end
        if found:
            waiting.append((low + at, high))
    return sorted(spans)


def _scan(text: str) -> list[tuple[int, int, str]]:
    spans = [(m.start(), m.end(), "private_key") for m in _KEY_BLOCK.finditer(text)]
    spans += [(m.start(), m.end(), "private_key") for m in re.finditer("PRIVATE KEY-----", text)]
    spans += [(m.start(1), m.end(1), "credential") for m in _ASSIGNED.finditer(text)]
    spans += [(m.start(), m.end(), "credential") for m in _KNOWN_KEY.finditer(text)]
    for match in _TOKEN.finditer(text):
        token = match.group()
        changes = sum(a.isdigit() != b.isdigit() for a, b in itertools.pairwise(token) if a.isalnum() and b.isalnum())
        if changes >= 4:
            spans.append((match.start(), match.end(), "credential"))
    at = text.find("@")
    while at != -1:
        start, end = at, at + 1
        while start and text[start - 1] not in _NOT_IN_EMAIL:
            start -= 1
        while end < len(text) and text[end] not in _NOT_IN_EMAIL:
            end += 1
        while text[end - 1] == ".":
            end -= 1
        if start < at and "." in text[at + 2:end]:
            spans.append((start, end, "email"))
        at = text.find("@", at + 1)
    for pattern, wanted in ((_IPV4, 4), (_IPV6, 6)):
        for match in pattern.finditer(text):
            try:
                valid = ipaddress.ip_address(match.group()).version == wanted
            except ValueError:
                continue
            if valid and any(char not in ":0" for char in match.group()):
                spans.append((match.start(), match.end(), "ip_address"))
    undated = _DATE.sub(lambda m: "D" * 10, text)
    for match in _DIGITS.finditer(undated):
        digits = re.sub(r"[^0-9]", "", match.group())
        if len(digits) >= 10 or (len(digits) >= 7 and match.group()[0] == "+"):
            digits = digits[:100]  # enough to choose the label; the whole run is covered either way
            card = any(_luhn(digits[i:i + size]) for size in range(13, 20) for i in range(len(digits) - size + 1))
            spans.append((match.start(), match.end(), "card_number" if card else "phone_or_long_number"))
    merged: list[tuple[int, int, str]] = []
    for start, end, kind in sorted(spans, key=lambda span: (span[0], -span[1])):
        if merged and start < merged[-1][1]:
            before = merged[-1]
            merged[-1] = (before[0], max(end, before[1]), before[2])
        else:
            merged.append((start, end, kind))
    return merged


def _change_list(name: str, text: str) -> list[dict[str, Any]]:
    return [{"file": name, "line": text.count("\n", 0, start) + 1, "start": start, "end": end, "kind": kind}
            for start, end, kind in private_spans(text)]


@custom_job("goetia.01.bael", "privacy.scan")
def _privacy_scan(ctx, params):
    found = [item for name in ctx.file_names for item in _change_list(name, ctx.text(name))]
    return {"found": found, "files_scanned": len(ctx.file_names)}


@custom_job("goetia.01.bael", "privacy.redact:draft")
def _privacy_redact(ctx, params):
    drafts, changes = {}, []
    for name in ctx.file_names:
        text, pieces, at = ctx.text(name), [], 0
        for item in _change_list(name, text):
            pieces += [text[at:item["start"]], f"[REDACTED:{item['kind']}]"]
            at = item["end"]
            changes.append(item)
        drafts[name] = "".join([*pieces, text[at:]])
    return {"drafts": drafts, "changes": changes}


@custom_job("goetia.03.vassago", "provenance.trace")
def _trace(ctx, params):
    term, found, total = params["term"].casefold(), [], 0
    for name in ctx.file_names:
        data = ctx.read(name)
        for number, line in enumerate(data.decode("utf-8").split("\n"), start=1):
            if term in line.casefold():
                total += 1
                if len(found) < 500:
                    dated = _DATE.search(line)
                    found.append({"file": name, "file_sha256": hashlib.sha256(data).hexdigest(), "line": number,
                                  "line_sha256": sha256_hex(line), "date": dated.group() if dated else None})
    events = []
    if params["include_ledger"]:
        for row in ctx.records["ledger"]:
            if term in row["payload_json"].casefold():
                total += 1
                if len(events) < 500:
                    events.append({"seq": row["seq"], "recorded_at": row["recorded_at"],
                                   "event_type": row["event_type"], "event_hash": row["event_hash"]})
    dated = [(item["date"], item["file"], item["line"]) for item in found if item["date"]]
    earliest = min(dated) if dated else None
    return {"total": total, "sources": found, "ledger_events": events,
            "earliest_dated": {"date": earliest[0], "file": earliest[1], "line": earliest[2]} if earliest else None}


@custom_job("goetia.05.marbas", "convert.format")
def _convert(ctx, params):
    name, = ctx.file_names
    rows, is_csv = load_records(name, ctx.read(name))
    if is_csv:
        content, target = json.dumps(rows, ensure_ascii=False, indent=2) + "\n", "json"
    else:
        def cell(value):
            if value is None:
                return ""
            if isinstance(value, bool):
                return "true" if value else "false"
            return format(value, "f") if isinstance(value, Decimal) else str(value)

        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        fields = list(rows[0])
        writer.writerow(fields)
        writer.writerows([cell(row[field]) for field in fields] for row in rows)
        content, target = out.getvalue(), "csv"
    return {"source": name, "format": target, "records": len(rows), "content": content}


@custom_job("goetia.17.botis", "claim.verify")
def _claim(ctx, params):
    quotation = " ".join(params["quotation"].split())
    matches = []
    for name in ctx.file_names:
        line, words = _find_words(ctx.text(name), quotation), ctx.read(name)
        if line is not None:
            matches.append({"file": name, "file_sha256": hashlib.sha256(words).hexdigest(), "line": line})
    return {"found": bool(matches), "matches": matches, "sources_searched": len(ctx.file_names)}


def _find_words(text: str, quotation: str) -> int | None:
    """Line where ``quotation`` starts, ignoring how both are spaced."""
    pieces, lines, gap = [], [], False
    line = 1
    for char in text:
        if char.isspace():
            gap = True
            line += char == "\n"
            continue
        if gap and pieces:
            pieces.append(" ")
            lines.append(line)
        gap = False
        pieces.append(char)
        lines.append(line)
    at = "".join(pieces).find(quotation)
    return None if at == -1 else lines[at]


@custom_job("goetia.54.murmur", "citation.check")
def _citations(ctx, params):
    quotes = load_table(params["quotes_file"], ctx.read(params["quotes_file"]), QUOTES)
    found, located = [], {}
    for row in quotes:
        if row["source"] == params["quotes_file"] or row["source"] not in ctx.file_names:
            found.append(("source_not_supplied", row["id"], row["source"]))
            continue
        line = _find_words(ctx.text(row["source"]), " ".join(row["quote"].split()))
        if line is None:
            found.append(("quotation_not_found", row["id"], row["source"]))
        else:
            located[row["id"]] = line
    return {**_findings(found), "records_checked": len(quotes), "found_at_line": located}


@custom_job("goetia.58.amy", "access.review")
def _access(ctx, params):
    certificates = []
    for row in ctx.records["certificates"]:
        status = "live"
        if row["revoked_at"] is not None and row["revoked_at"] < ctx.as_of:
            status = "revoked"
        elif row["not_after"] <= ctx.as_of:
            status = "expired"
        certificates.append({"cert_id": row["cert_id"], "agent_id": row["agent_id"], "not_after": row["not_after"],
                             "actions": sorted(json.loads(row["body_json"])["actions"]), "status": status})
    sessions = [
        {"session_id": row["session_id"], "entry_id": row["entry_id"],
         "status": "closed" if row["closed_at"] is not None and row["closed_at"] < ctx.as_of else "open"}
        for row in ctx.records["sessions"]
    ]
    totals = {name: sum(item["status"] == name for item in certificates) for name in ("live", "expired", "revoked")}
    return {"as_of": ctx.as_of, "certificates": certificates, "sessions": sessions, "certificate_totals": totals}


@custom_job("goetia.33.gaap", "automation.recover")
def _recover(ctx, params):
    latest: dict[str, dict[str, Any]] = {}
    for row in ctx.records["moves"]:
        latest[row["session_id"]] = json.loads(row["payload_json"])
    now = datetime.fromisoformat(ctx.as_of)
    before = (now - timedelta(minutes=params["older_than_minutes"])).astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")
    stuck = []
    for session_id in sorted(latest):
        event = latest[session_id]
        if event["to"] not in OPEN_STATES or not event["opened_at"] < before:
            continue
        if event["expires_at"] <= ctx.as_of:
            step = "expired"
        else:
            step = {"held": "held", "invocation": "waiting", "constraint": "waiting"}.get(event["to"], "running")
        stuck.append({"session_id": session_id, "entry_id": event["entry_id"], "opened_at": event["opened_at"],
                      "condition": step, "suggestion": RECOVERY_STEPS[step]})
    return {"as_of": ctx.as_of, "stuck": stuck, "changes_made": 0}


@custom_job("goetia.72.andromalius", "evidence.package")
def _package(ctx, params):
    files = []
    for name in sorted(ctx.file_names):
        data = ctx.read(name)
        files.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    return {"files": files, "package_sha256": sha256_hex(canonical_json(files))}


@custom_job("goetia.64.haures", "integrity.check")
def _integrity(ctx, params):
    listed = load_manifest(ctx.read(params["manifest"]))
    status = {}
    for name in listed.keys() | set(ctx.file_names) - {params["manifest"]}:
        if name not in ctx.file_names:
            status[name] = "not_supplied"
        elif name not in listed:
            status[name] = "not_in_manifest"
        else:
            status[name] = "unchanged" if hashlib.sha256(ctx.read(name)).hexdigest() == listed[name] else "changed"
    return {"files": status, "all_unchanged": all(value == "unchanged" for value in status.values())}


# -- propositional logic ------------------------------------------------
class _Formula:
    """Precedence, high to low: ~  &  |  ->  <->. Arrows group to the right."""

    def __init__(self, text: str):
        self.tokens = re.findall(r"<->|->|[A-Za-z_][A-Za-z0-9_]*|\S", text)
        self.at = 0
        self.tree = self.level(0)
        if self.at != len(self.tokens):
            raise WorkRefused("a formula could not be read")

    def level(self, depth: int):
        operators = ("<->", "->", "|", "&")
        if depth == len(operators):
            return self.unary()
        left = self.level(depth + 1)
        while self.at < len(self.tokens) and self.tokens[self.at] == operators[depth]:
            self.at += 1
            if depth < 2:
                return (operators[depth], left, self.level(depth))
            left = (operators[depth], left, self.level(depth + 1))
        return left

    def unary(self):
        token = self.tokens[self.at] if self.at < len(self.tokens) else ""
        self.at += 1
        if token == "~":
            return ("~", self.unary())
        if token == "(":
            tree = self.level(0)
            if self.at >= len(self.tokens) or self.tokens[self.at] != ")":
                raise WorkRefused("a formula could not be read")
            self.at += 1
            return tree
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token):
            raise WorkRefused("a formula could not be read")
        return token


def _holds(tree, values: dict[str, bool]) -> bool:
    if isinstance(tree, str):
        return values[tree]
    if tree[0] == "~":
        return not _holds(tree[1], values)
    left, right = _holds(tree[1], values), _holds(tree[2], values)
    return {"&": left and right, "|": left or right, "->": not left or right, "<->": left == right}[tree[0]]


def _read_formulas(params) -> list[Any]:
    texts = [*params["premises"], params["conclusion"]]
    if any(text.count("(") + text.count("~") > 40 for text in texts):
        raise WorkRefused("a formula is nested too deeply")
    return [_Formula(text).tree for text in texts]


@custom_job("goetia.10.buer", "logic.review")
def _logic(ctx, params):
    *premises, conclusion = _read_formulas(params)
    names = sorted(set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", " ".join([*params["premises"], params["conclusion"]]))))
    counterexample, possible = None, False
    for row in itertools.product((True, False), repeat=len(names)):
        values = dict(zip(names, row))
        if all(_holds(tree, values) for tree in premises):
            possible = True
            if not _holds(conclusion, values):
                counterexample = values
                break
    return {"valid": counterexample is None, "counterexample": counterexample, "premises_can_all_be_true": possible}


# -- numbers ------------------------------------------------------------
def _rounded(value: Fraction, places: int) -> str:
    with localcontext() as context:
        context.prec = 200
        exact = Decimal(value.numerator) / Decimal(value.denominator)
        return plain(exact.quantize(Decimal(1).scaleb(-places), ROUND_HALF_EVEN))


def _both(value: Fraction | None, places: int = 6) -> dict[str, str] | None:
    return None if value is None else {"exact": ratio(value), "rounded": _rounded(value, places)}


@custom_job("goetia.28.berith", "materials.economics")
def _economics(ctx, params):
    cost = Fraction(params["material_cost"]) + Fraction(params["other_cost"])
    revenue = params["units_good"] * Fraction(params["unit_price"])
    return {
        "total_cost": _both(cost),
        "revenue": _both(revenue),
        "profit": _both(revenue - cost),
        "yield": _both(Fraction(params["units_good"], params["units_started"]) if params["units_started"] else None),
        "cost_per_good_unit": _both(cost / params["units_good"] if params["units_good"] else None),
        "margin": _both((revenue - cost) / revenue if revenue else None),
    }


@custom_job("goetia.46.bifrons", "geometry.compute")
def _geometry(ctx, params):
    points = [(Fraction(x), Fraction(y)) for x, y in params["points"]]
    pairs = list(zip(points, points[1:] + points[:1]))
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in pairs)) / 2
    with localcontext() as context:
        context.prec = 60
        perimeter = Decimal(0)
        for a, b in pairs:
            square = (b[0] - a[0]) ** 2 + (b[1] - a[1]) ** 2
            perimeter += (Decimal(square.numerator) / Decimal(square.denominator)).sqrt()
        rounded = plain(perimeter.quantize(Decimal("0.000001"), ROUND_HALF_EVEN))
    return {"area": _both(area), "perimeter": rounded, "corners": len(points)}


@custom_job("goetia.65.andrealphus", "measurement.convert")
def _measure(ctx, params):
    _, factor, offset = UNITS[params["from_unit"]]
    _, to_factor, to_offset = UNITS[params["to_unit"]]
    result = (Fraction(params["value"]) * factor + offset - to_offset) / to_factor
    return {"value": plain(params["value"]), "from_unit": params["from_unit"], "to_unit": params["to_unit"], "result": _both(result, 10)}


@custom_job("goetia.49.crocell", "flow.compute")
def _flow(ctx, params):
    with localcontext() as context:
        context.prec = 50
        pi = Decimal("3.14159265358979323846264338327950288419716939937510")
        area = pi * params["diameter_m"] ** 2 / 4
        flow = params["flow_m3_s"] if params["flow_m3_s"] is not None else params["velocity_m_s"] * area
        results = {"area_m2": area, "flow_m3_s": flow, "velocity_m_s": flow / area, "fill_time_s": params["volume_m3"] / flow}
        context.prec = 12
        return {name: plain(+value) for name, value in results.items()}


# -- fixed wording ------------------------------------------------------
@custom_job("goetia.16.zepar", "health.information")
def _health(ctx, params):
    return {"statement": HEALTH_STATEMENT,
            "questions": {topic: list(HEALTH_QUESTIONS[topic]) for topic in params["topics"]}}


@custom_job("goetia.25.glasya", "safety.plan:draft")
def _safety(ctx, params):
    return {"first": SAFETY_FIRST, "review": SAFETY_REVIEW,
            "sections": [{"key": key, "title": title, "entries": params[key]} for key, title in SAFETY_SECTIONS.items()]}


# -- accessibility ------------------------------------------------------
class _Page(html.parser.HTMLParser):
    """Streams the page once and notes problems as tags go by."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.issues: list[tuple[int, str]] = []
        self.controls: list[tuple[int, str | None]] = []
        self.label_for: set[str] = set()
        self.ids: set[str] = set()
        self.in_label = 0
        self.heading = 0
        self.saw_html = self.has_lang = self.in_title = self.has_title = False
        self.html_line = 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_starttag(self, tag, attrs):
        line, given = self.getpos()[0], {}
        for name, value in attrs:
            given.setdefault(name, value or "")
        if tag == "html" and not self.saw_html:
            self.saw_html, self.html_line = True, line
            self.has_lang = bool(given.get("lang", "").strip())
        if given.get("id"):
            if given["id"] in self.ids:
                self.issues.append((line, "duplicate_id"))
            self.ids.add(given["id"])
        if tag == "title":
            self.in_title = True
        elif tag == "label":
            self.in_label += 1
            if given.get("for"):
                self.label_for.add(given["for"])
        elif tag == "img" or (tag == "input" and given.get("type", "").lower() == "image"):
            if "alt" not in given:
                self.issues.append((line, "missing_alt_text"))
        elif tag in {"input", "select", "textarea"}:
            if tag == "input" and given.get("type", "").lower() in {"hidden", "submit", "button", "reset"}:
                return
            if not self.in_label and not any(given.get(name, "").strip() for name in ("aria-label", "aria-labelledby", "title")):
                self.controls.append((line, given.get("id")))
        elif re.fullmatch("h[1-6]", tag):
            if int(tag[1]) > self.heading + 1:
                self.issues.append((line, "skipped_heading_level"))
            self.heading = int(tag[1])

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "label" and self.in_label:
            self.in_label -= 1

    def handle_data(self, data):
        if self.in_title and data.strip():
            self.has_title = True


@custom_job("goetia.44.shax", "accessibility.audit")
def _accessibility(ctx, params):
    issues = []
    for name in ctx.file_names:
        page = _Page()
        page.feed(ctx.text(name))
        page.close()
        found = page.issues + [(line, "missing_label") for line, item in page.controls if item is None or item not in page.label_for]
        if not page.has_lang:
            found.append((page.html_line, "missing_language"))
        if not page.has_title:
            found.append((page.html_line, "missing_title"))
        issues += [{"file": name, "line": line, "issue": issue} for line, issue in sorted(found)]
    return {"issues": issues, "files_checked": len(ctx.file_names)}


# -- binding ------------------------------------------------------------
def _findings(found: list[Finding]) -> dict[str, Any]:
    found = sorted(found, key=lambda item: (item[0], item[1], item[2] or ""))
    counts: dict[str, int] = {}
    for rule, _, _ in found:
        counts[rule] = counts.get(rule, 0) + 1
    return {
        "findings": [{"rule": rule, "record": record, "detail": detail} for rule, record, detail in found],
        "counts": counts,
        "meaning": {rule: MESSAGES[rule] for rule in counts},
    }


@dataclass(frozen=True)
class JobView:
    """All an agent's code can see: the named files, and any records it was handed."""

    as_of: str
    files: Mapping[str, bytes]
    records: Mapping[str, list[dict[str, Any]]]

    @property
    def file_names(self) -> tuple[str, ...]:
        return tuple(self.files)

    def read(self, name: str) -> bytes:
        return self.files[name]

    def text(self, name: str) -> str:
        return decode(self.files[name])


def compute(key: Key, as_of: str, inputs: dict[str, Any], files: Mapping[str, bytes],
            records: Mapping[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Do one job. A pure function of its arguments."""
    job = JOBS[key]
    with localcontext() as context:
        context.prec = 100
        params, tables = job.load(inputs, files)
        if key in _CUSTOM:
            output = _CUSTOM[key](JobView(as_of, files, records), params)
        else:
            found, extras = _RECORDS[key](params, *tables)
            output = {**_findings(found), "records_checked": sum(map(len, tables)), **extras}
    return {**output, "limits": list(job.limits)}


# The runtime records each job is handed, and nothing more. ? is the time the session opened.
_RUNTIME_RECORDS: dict[str, dict[str, str]] = {
    "provenance.trace": {
        "ledger": "SELECT seq, recorded_at, event_type, event_hash, payload_json FROM ledger WHERE recorded_at<? ORDER BY seq"},
    "access.review": {
        "certificates": "SELECT cert_id, agent_id, not_after, revoked_at, body_json FROM agent_certificates WHERE issued_at<? ORDER BY cert_id",
        "sessions": "SELECT session_id, entry_id, closed_at FROM agent_sessions WHERE opened_at<? ORDER BY session_id"},
    "automation.recover": {
        "moves": "SELECT session_id, payload_json FROM ledger WHERE event_type='agent_session_moved' AND recorded_at<? ORDER BY seq"},
}


def _runner(key: Key):
    def run(ctx: SessionContext, inputs: dict[str, Any]) -> dict[str, Any]:
        files = {name: ctx.read(name) for name in ctx.file_names}
        queries = _RUNTIME_RECORDS.get(key[1], {})
        if key[1] == "provenance.trace" and not JOBS[key].load(inputs, files)[0]["include_ledger"]:
            queries = {}
        records = {}
        for name, query in queries.items():
            rows = ctx.ledger_runtime().database.connection.execute(query, (ctx.as_of,))
            records[name] = [dict(row) for row in rows]
        return ctx.run_sandboxed(key, inputs, files, records)

    return run


def _validator(key: Key):
    def validate(inputs, files) -> None:
        with localcontext() as context:
            context.prec = 100
            params, _ = JOBS[key].load(inputs, files)
            if key[1] == "logic.review":
                _read_formulas(params)
            if key[1] == "stock.readiness" and params["target_days"] < 0:
                raise WorkRefused("target_days cannot be negative")

    return validate


def offline_executors() -> dict[Key, Executor]:
    """Every offline capability, ready for ``SessionManager(executors=...)``."""
    return {
        key: Executor(
            run=_runner(key),
            validate=_validator(key),
            actions=("file.read", "ledger.read") if key[1] in _RUNTIME_RECORDS else ("file.read",),
        )
        for key in JOBS
    }
