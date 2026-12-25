"""Independent checks for the offline agents.

Nothing here imports ``agent_executors``. Record jobs are recomputed with SQL
in an in-memory SQLite database; the others use a second method (work
backwards, search again another way, or re-read the original bytes).

What is shared: the input schemas and parser in ``agent_jobs``. A wrong rule
written the same way in both places would still pass, so the tests also pin
known answers.
"""

from __future__ import annotations

import csv
import hashlib
import html.parser
import io
import ipaddress
import json
import math
import re
import sqlite3
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Callable

from .agent_jobs import (
    HEALTH_QUESTIONS,
    HEALTH_STATEMENT,
    JOBS,
    MESSAGES,
    RECOVERY_STEPS,
    SAFETY_FIRST,
    SAFETY_REVIEW,
    SAFETY_SECTIONS,
    id_list,
)
from .supervision import Check, CheckView
from .utils import canonical_json, sha256_hex

Key = tuple[str, str]


def _text(value: Fraction) -> str:
    """Exact decimal text for a fraction that has one."""
    sign, value, places = "-" if value < 0 else "", abs(value), 0
    while value.denominator != 1:
        value, places = value * 10, places + 1
        if places > 60:
            raise ValueError("not a finite decimal")
    digits = str(value.numerator).rjust(places + 1, "0")
    return sign + digits if not places else f"{sign}{digits[:-places]}.{digits[-places:]}"


class _Sum:
    def __init__(self):
        self.total = Fraction(0)

    def step(self, value):
        if value is not None:
            self.total += Fraction(value)

    def finalize(self):
        return _text(self.total)


class _Least(_Sum):
    def __init__(self):
        self.total = None

    def step(self, value):
        self.total = Fraction(value) if self.total is None else min(self.total, Fraction(value))


def _compare(a, b):
    return None if a is None or b is None else (Fraction(a) > Fraction(b)) - (Fraction(a) < Fraction(b))


def _open_tables(tables: list[list[dict[str, Any]]], params: dict[str, Any]) -> sqlite3.Connection:
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.create_function("cmp", 2, _compare, deterministic=True)
    db.create_function("times", 2, lambda a, b: _text(Fraction(a) * Fraction(b)), deterministic=True)
    db.create_function("minus", 2, lambda a, b: _text(Fraction(a) - Fraction(b)), deterministic=True)
    db.create_function("whole", 2, lambda a, b: math.floor(Fraction(a) / Fraction(b)), deterministic=True)
    db.create_function("num", 1, lambda a: _text(Fraction(a)), deterministic=True)
    db.create_function("fold", 1, lambda a: None if a is None else a.casefold(), deterministic=True)
    db.create_function("strip", 1, lambda a: None if a is None else a.strip(), deterministic=True)
    db.create_aggregate("total_of", 1, _Sum)
    db.create_aggregate("least_of", 1, _Least)

    def store(value):
        return _text(Fraction(value)) if isinstance(value, Decimal) else value

    for index, rows in enumerate(tables):
        columns = list(rows[0])
        db.execute(f"CREATE TABLE t{index} ({', '.join(f'[{column}]' for column in columns)})")
        db.executemany(f"INSERT INTO t{index} VALUES ({', '.join('?' * len(columns))})",
                       [tuple(store(row[column]) for column in columns) for row in rows])
    db.execute("CREATE TABLE p (name TEXT, value)")
    db.executemany("INSERT INTO p VALUES (?, ?)", [(name, store(value)) for name, value in params.items()])
    return db


_AS_OF = "(SELECT value FROM p WHERE name='as_of')"


# Each row against the latest end before it. The conflict names the first row with that end.
_OVERLAP_SQL = """SELECT 'overlap', b.id, a.id FROM
    (SELECT id, start, MAX([end]) OVER (ORDER BY start, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS busy FROM t0) b
    JOIN (SELECT id, [end], ROW_NUMBER() OVER (PARTITION BY [end] ORDER BY start, id) AS place FROM t0) a
    ON a.[end] = b.busy AND a.place = 1 WHERE b.busy > b.start"""


def _late_sql(table_filter: str, column: str, never: str, late: str) -> list[str]:
    due = f"date({column}, '+' || interval_days || ' days')"
    return [
        f"SELECT '{never}', id, NULL FROM t0 WHERE {table_filter} AND {column} IS NULL",
        f"SELECT 'date_in_future', id, {column} FROM t0 WHERE {table_filter} AND {column} > {_AS_OF}",
        f"SELECT '{late}', id, {due} FROM t0 WHERE {table_filter} AND {column} <= {_AS_OF} AND {due} < {_AS_OF}",
    ]


def _missing_sql(*names: str) -> list[str]:
    return [f"SELECT 'missing_{name}', id, NULL FROM t0 WHERE [{name}] IS NULL" for name in names]


def _checklist_sql(missing: str, expired: str) -> list[str]:
    return [f"SELECT '{missing}', id, NULL FROM t0 WHERE required=1 AND present=0",
            f"SELECT '{expired}', id, expires FROM t0 WHERE present=1 AND expires < {_AS_OF}"]


_LEVEL = "CASE {} WHEN 'public' THEN 0 WHEN 'internal' THEN 1 WHEN 'confidential' THEN 2 ELSE 3 END"

FINDINGS_SQL: dict[Key, list[str]] = {
    ("goetia.04.samigina", "records.checklist"): [
        "SELECT 'missing_record', id, NULL FROM t0 WHERE id NOT IN (SELECT id FROM t1)",
        "SELECT 'unexpected_record', id, NULL FROM t1 WHERE id NOT IN (SELECT id FROM t0)"],
    ("goetia.06.valefor", "audit.loss"): [
        "SELECT 'shortage', id, CAST(expected - counted AS TEXT) FROM t0 WHERE counted < expected",
        "SELECT 'surplus', id, CAST(counted - expected AS TEXT) FROM t0 WHERE counted > expected"],
    ("goetia.08.barbatos", "assets.sweep:read"): [
        """SELECT 'repeated_charge', id, first FROM (SELECT id, amount, FIRST_VALUE(id) OVER
             (PARTITION BY payee, amount ORDER BY date, id) AS first FROM t0) WHERE id <> first AND cmp(amount, 0) > 0"""],
    ("goetia.14.leraje", "neglect.rank"): [],
    ("goetia.20.purson", "asset.verify"): [
        "SELECT 'record_without_asset', id, asset_id FROM t1 WHERE asset_id NOT IN (SELECT id FROM t0)",
        "SELECT 'unsupported_asset', id, NULL FROM t0 WHERE id NOT IN (SELECT asset_id FROM t1)",
        "SELECT 'value_differs', t1.id, t0.id FROM t1 JOIN t0 ON t0.id = t1.asset_id WHERE cmp(t0.value, t1.value) <> 0"],
    ("goetia.34.furfur", "source.grade"): [],
    ("goetia.70.seere", "custody.verify"): [
        "SELECT 'released_before_received', id, NULL FROM t0 WHERE released_at < received_at",
        """SELECT CASE WHEN released_at IS NULL THEN 'missing_release' WHEN next_in > released_at THEN 'custody_gap'
             ELSE 'custody_overlap' END, CASE WHEN released_at IS NULL THEN id ELSE next_id END,
             CASE WHEN released_at IS NULL THEN next_id ELSE id END
           FROM (SELECT *, LEAD(id) OVER w AS next_id, LEAD(received_at) OVER w AS next_in FROM t0
                 WINDOW w AS (PARTITION BY item ORDER BY received_at, id))
           WHERE next_id IS NOT NULL AND (released_at IS NULL OR released_at <> next_in)"""],
    ("goetia.12.sitri", "consent.check"): [
        "SELECT 'contact_refused', id, NULL FROM t0 WHERE contact_refused = 1",
        "SELECT 'consent_missing', id, NULL FROM t0 WHERE consent_recorded = 0",
        f"SELECT 'consent_expired', id, consent_expires FROM t0 WHERE consent_recorded = 1 AND consent_expires < {_AS_OF}"],
    ("goetia.23.aim", "fire.audit"): [
        "SELECT 'missing_item', id, NULL FROM t0 WHERE present = 0",
        *_late_sql("present = 1", "last_checked", "never_checked", "check_overdue")],
    ("goetia.38.halphas", "stock.readiness"): [
        """SELECT 'below_target', id, CAST(whole(stock, daily_use) AS TEXT) FROM t0
           WHERE CASE WHEN cmp(daily_use, 0) > 0
                 THEN cmp(stock, times(daily_use, (SELECT value FROM p WHERE name='target_days'))) < 0 ELSE 0 END"""],
    ("goetia.40.raum", "asset.records"): [
        "SELECT 'conflicting_owner', id, asset FROM t0 WHERE asset IN (SELECT asset FROM t0 GROUP BY asset HAVING COUNT(DISTINCT owner) > 1)"],
    ("goetia.41.focalor", "route.checklist"): _checklist_sql("missing_required", "expired"),
    ("goetia.42.vepar", "shipping.checklist"): _checklist_sql("missing_document", "expired_document"),
    ("goetia.43.sabnock", "inspection.review"): [
        "SELECT 'failed_inspection', id, NULL FROM t0 WHERE result = 'fail'",
        *_late_sql("1", "last_inspected", "never_inspected", "inspection_overdue")],
    ("goetia.56.gremory", "asset.search"): [
        "SELECT 'match', id, location FROM t0 WHERE instr(fold(item), fold((SELECT value FROM p WHERE name='query'))) > 0"],
    ("goetia.63.andras", "conflict.timeline"): [],
    ("goetia.71.dantalion", "simulation.label"): [
        "SELECT 'missing_label', id, NULL FROM t0 WHERE labelled = 0",
        "SELECT 'missing_likeness_consent', id, NULL FROM t0 WHERE uses_likeness = 1 AND consent_ref IS NULL"],
    ("goetia.18.bathin", "travel.plan"): [
        _OVERLAP_SQL,
        """SELECT 'location_gap', id, before FROM (SELECT id, origin, LAG(id) OVER w AS before, LAG(destination) OVER w AS place
             FROM t0 WINDOW w AS (ORDER BY start, id)) WHERE before IS NOT NULL AND origin <> place"""],
    ("goetia.67.amdusias", "cue.review"): [
        _OVERLAP_SQL,
        "SELECT 'too_loud', id, num(level_db) FROM t0 WHERE cmp(level_db, (SELECT value FROM p WHERE name='max_level_db')) > 0",
        "SELECT 'unlicensed_sample', id, NULL FROM t0 WHERE uses_sample = 1 AND licence_ref IS NULL"],
    ("goetia.36.stolas", "observation.review"): _missing_sql("date", "location", "observer", "description"),
    ("goetia.45.vine", "portfolio.rollup"): [
        "SELECT 'unknown_dependency', id, depends_on FROM t0 WHERE depends_on NOT IN (SELECT id FROM t0)",
        "SELECT 'waiting_on_dependency', a.id, b.id FROM t0 a JOIN t0 b ON b.id = a.depends_on WHERE a.status <> 'done' AND b.status <> 'done'",
        "SELECT 'cross_project_dependency', a.id, b.id FROM t0 a JOIN t0 b ON b.id = a.depends_on WHERE a.project <> b.project"],
    ("goetia.48.haagenti", "notebook.review"): [
        "SELECT 'unmeasured_change', id, NULL FROM t0 WHERE claims_change = 1 AND (before IS NULL OR after IS NULL)",
        "SELECT 'no_measured_difference', id, NULL FROM t0 WHERE claims_change = 1 AND cmp(before, after) = 0"],
    ("goetia.51.balam", "exposure.audit"): [
        f"SELECT 'shared_too_widely', id, audience FROM t0 WHERE {_LEVEL.format('audience')} < {_LEVEL.format('sensitivity')}",
        f"""SELECT 'kept_too_long', id, date(kept_since, '+' || retention_days || ' days') FROM t0
            WHERE date(kept_since, '+' || retention_days || ' days') < {_AS_OF}"""],
    ("goetia.52.alloces", "progress.summarize"): [],
    ("goetia.59.orias", "dossier.review"): [
        "SELECT 'claim_without_evidence', id, NULL FROM t0 WHERE evidence IS NULL",
        "SELECT 'self_attested', id, NULL FROM t0 WHERE evidence IS NOT NULL AND fold(strip(evidence_source)) = 'self'"],
    ("goetia.61.zagan", "substitution.compare"): ["SELECT 'fails_requirements', id, NULL FROM t0 WHERE meets_requirements = 0"],
    ("goetia.62.valac", "inventory.review"): [
        "SELECT 'no_ownership_proof', id, NULL FROM t0 WHERE ownership_proof IS NULL", *_missing_sql("location")],
    ("goetia.68.belial", "governance.review"): [
        "SELECT 'conflict_declaration_missing', id, NULL FROM t0 WHERE conflict_declared IS NULL",
        "SELECT 'declared_conflict', id, NULL FROM t0 WHERE conflict_declared = 1",
        "SELECT 'reason_missing', id, NULL FROM t0 WHERE reason IS NULL"],
    ("goetia.69.decarabia", "catalogue.review"): [
        """SELECT 'duplicate_name', id, NULL FROM t0 WHERE fold(strip(name)) IN
             (SELECT fold(strip(name)) FROM t0 WHERE name IS NOT NULL GROUP BY 1 HAVING COUNT(*) > 1)""",
        *_missing_sql("name", "category", "reference")],
}


# -- the rest of each record job's output, again from SQL ----------------
def _one(db, sql: str):
    return db.execute(sql).fetchone()[0]


def _more_records(db, tables):
    return {"required": _one(db, "SELECT COUNT(*) FROM t0"), "matched": _one(db, "SELECT COUNT(*) FROM t0 JOIN t1 USING (id)")}


def _more_loss(db, tables):
    row = db.execute("""SELECT COALESCE(SUM(MAX(expected - counted, 0)), 0) AS short, COALESCE(SUM(MAX(counted - expected, 0)), 0) AS over,
        COALESCE(SUM(expected > counted AND unit_value IS NULL), 0) AS unpriced FROM t0""").fetchone()
    value = _one(db, "SELECT total_of(times(expected - counted, unit_value)) FROM t0 WHERE expected > counted AND unit_value IS NOT NULL")
    return {"units_short": row["short"], "units_over": row["over"], "value_short": value or "0", "shortages_without_value": row["unpriced"]}


def _more_repeats(db, tables):
    return {"repeated_total": _one(db, """SELECT total_of(CASE WHEN place > 1 THEN amount ELSE 0 END) FROM (SELECT amount, ROW_NUMBER() OVER
        (PARTITION BY payee, amount ORDER BY date, id) AS place FROM t0 WHERE cmp(amount, 0) > 0)""") or "0"}


def _more_neglect(db, tables):
    return {"ranking": [dict(row) for row in db.execute(f"""SELECT id, age AS age_days, age * (6 - priority) AS score FROM
        (SELECT id, priority, CAST(julianday({_AS_OF}) - julianday(opened) AS INTEGER) AS age FROM t0) ORDER BY score DESC, age DESC, id""")]}


def _more_assets(db, tables):
    return {"assets": _one(db, "SELECT COUNT(*) FROM t0"),
            "supported": _one(db, "SELECT COUNT(DISTINCT t0.id) FROM t0 JOIN t1 ON t1.asset_id = t0.id")}


def _more_grades(db, tables):
    points = {"named_author": 1, "dated": 1, "primary_source": 1, "corroborated": 1, "contradicted": -2}
    grades = []
    for row in db.execute(f"""SELECT *, CASE WHEN score >= 4 THEN 'A' WHEN score = 3 THEN 'B' WHEN score = 2 THEN 'C' ELSE 'D' END AS grade
        FROM (SELECT *, {' + '.join(f'({weight}) * {name}' for name, weight in points.items())} AS score FROM t0) ORDER BY id"""):
        grades.append({"id": row["id"], "score": row["score"], "grade": row["grade"], "reasons": [name for name in points if row[name]]})
    return {"grades": grades}


def _more_custody(db, tables):
    return {"current_holders": {row["item"]: row["now"] for row in db.execute("""SELECT item, CASE WHEN released_at IS NULL THEN holder END AS now
        FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY item ORDER BY received_at DESC, id DESC) AS back FROM t0) WHERE back = 1""")}}


def _more_consent(db, tables):
    return {"no_flags": [row["id"] for row in db.execute(f"""SELECT id FROM t0 WHERE contact_refused = 0 AND consent_recorded = 1
        AND (consent_expires IS NULL OR consent_expires >= {_AS_OF}) ORDER BY id""")]}


def _more_stock(db, tables):
    return {"full_days_of_supply": {row["id"]: row["days"] for row in db.execute(
        "SELECT id, CASE WHEN cmp(daily_use, 0) > 0 THEN whole(stock, daily_use) END AS days FROM t0")}}


def _more_timeline(db, tables):
    return {"timeline": [dict(row) for row in db.execute("SELECT id, date, text, source FROM t0 ORDER BY date, id")]}


def _more_travel(db, tables):
    return {"total_cost": _one(db, "SELECT total_of(cost) FROM t0")}


def _more_portfolio(db, tables):
    return {"projects": {row["project"]: {name: row[name] for name in ("todo", "doing", "blocked", "done")} for row in db.execute(
        """SELECT project, SUM(status='todo') AS todo, SUM(status='doing') AS doing, SUM(status='blocked') AS blocked,
           SUM(status='done') AS done FROM t0 GROUP BY project""")}}


def _more_progress(db, tables):
    learners = {}
    for row in db.execute("""SELECT learner, COUNT(*) AS sessions, total_of(minutes) AS minutes, COUNT(score) AS scored,
        total_of(score) AS points, MIN(date) AS first, MAX(date) AS last FROM t0 GROUP BY learner"""):
        average = _text(round(Fraction(row["points"]) / row["scored"], 2)) if row["scored"] else None
        learners[row["learner"]] = {"sessions": row["sessions"], "minutes": row["minutes"], "scored_sessions": row["scored"],
                                    "average_score": average, "first": row["first"], "last": row["last"]}
    return {"learners": learners}


def _more_substitution(db, tables):
    totals = {row["id"]: row["total"] for row in db.execute("SELECT id, times(unit_cost, quantity) AS total FROM t0")}
    cheapest = {row["category"]: [] for row in db.execute("SELECT DISTINCT category FROM t0")}
    for row in db.execute("""WITH fit AS (SELECT id, category, times(unit_cost, quantity) AS total FROM t0 WHERE meets_requirements = 1)
        SELECT id, category FROM fit JOIN (SELECT category, least_of(total) AS low FROM fit GROUP BY category) USING (category)
        WHERE total = low ORDER BY id"""):
        cheapest[row["category"]].append(row["id"])
    return {"total_cost": totals, "lowest_cost_that_fits": cheapest}


MORE: dict[str, Callable[..., dict[str, Any]]] = {
    "records.checklist": _more_records, "audit.loss": _more_loss, "assets.sweep:read": _more_repeats,
    "neglect.rank": _more_neglect, "asset.verify": _more_assets, "source.grade": _more_grades,
    "custody.verify": _more_custody, "consent.check": _more_consent, "stock.readiness": _more_stock,
    "conflict.timeline": _more_timeline, "travel.plan": _more_travel, "portfolio.rollup": _more_portfolio,
    "progress.summarize": _more_progress, "substitution.compare": _more_substitution,
}


def _expect_findings(found: list[tuple[str, str, str | None]]) -> dict[str, Any]:
    rules = [rule for rule, _, _ in found]
    return {
        "findings": [{"rule": rule, "record": record, "detail": detail}
                     for rule, record, detail in sorted(found, key=lambda item: (item[0], item[1], item[2] or ""))],
        "counts": {rule: rules.count(rule) for rule in set(rules)},
        "meaning": {rule: MESSAGES[rule] for rule in set(rules)},
    }


def _rank_times(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replace exact decimal times by their order, which SQL can compare."""
    order = {value: index for index, value in enumerate(sorted({row[name] for row in rows for name in ("start", "end")}))}
    return [{**row, "start": order[row["start"]], "end": order[row["end"]]} for row in rows]


def _check_records(view: CheckView, params, tables) -> list[str]:
    key = view.entry_id, view.capability
    db = _open_tables([_rank_times(rows) for rows in tables] if view.capability == "cue.review" else tables, params)
    try:
        found = [tuple(row) for sql in FINDINGS_SQL[key] for row in db.execute(sql)]
        expected = {**_expect_findings(found), "records_checked": sum(_one(db, f"SELECT COUNT(*) FROM t{i}") for i in range(len(tables)))}
        if view.capability in MORE:
            expected |= MORE[view.capability](db, tables)
    finally:
        db.close()
    return _differences(view.output, expected)


def _differences(output: dict[str, Any], expected: dict[str, Any]) -> list[str]:
    got = {name: value for name, value in output.items() if name != "limits"}
    return [f"wrong:{name}" for name in sorted(got.keys() | expected.keys())
            if name not in got or name not in expected or canonical_json(got[name]) != canonical_json(expected[name])]


# -- graphs and schedules -----------------------------------------------
def _check_argument(view, params, tables):
    links = {row["id"]: set(id_list(row["supported_by"])) for row in tables[0]}
    found = [("unknown_support", item, other) for item, others in links.items() for other in others - links.keys()]
    found += [("unsupported_claim", row["id"], None) for row in tables[0] if row["evidence"] is None and not links[row["id"]]]
    for item in links:  # walk outward from each claim and see whether it comes back
        seen, front = set(), {item}
        while front:
            front = {other for node in front for other in links[node] if other in links} - seen
            seen |= front
        if item in seen:
            found.append(("circular_support", item, None))
    return _differences(view.output, {**_expect_findings(found), "records_checked": len(links)})


def _check_schedule(view, params, tables):
    """Check the equations every critical-path answer must satisfy. They have one solution."""
    tasks, total = view.output["tasks"], Fraction(view.output["total_duration"])
    length = {row["id"]: Fraction(row["duration"]) for row in tables[0]}
    needs = {row["id"]: set(id_list(row["depends_on"])) for row in tables[0]}
    if set(tasks) != set(length):
        return ["wrong:tasks"]
    early = {task: Fraction(item["earliest_start"]) for task, item in tasks.items()}
    late = {task: Fraction(item["latest_start"]) for task, item in tasks.items()}
    limit = dict.fromkeys(length, total)
    for task, before in needs.items():
        for other in before:
            limit[other] = min(limit[other], late[task])
    problems = [] if total == max(early[task] + length[task] for task in length) else ["wrong:total_duration"]
    for task, item in tasks.items():
        if early[task] != max((early[other] + length[other] for other in needs[task]), default=0):
            problems.append("wrong:earliest_start")
        if late[task] != limit[task] - length[task]:
            problems.append("wrong:latest_start")
        if Fraction(item["slack"]) != late[task] - early[task] or item["critical"] is not (late[task] == early[task]):
            problems.append("wrong:slack")
    expected = {**_expect_findings([]), "records_checked": len(length)}
    rest = {name: value for name, value in view.output.items() if name not in ("tasks", "total_duration")}
    return sorted(set(problems)) + _differences(rest, expected)


# -- arithmetic by shunting-yard ----------------------------------------
_POWER = {"+": 1, "-": 1, "*": 2, "/": 2, "neg": 3, "pos": 3, "^": 4}


def _calculate(text: str) -> tuple[int, int] | None:
    """Second evaluator: operator stack and integer pairs. ``None`` if not computable."""
    values: list[tuple[int, int]] = []
    waiting: list[str] = []

    def reduce(top: int, bottom: int) -> tuple[int, int]:
        if not bottom:
            raise ArithmeticError
        shared = math.gcd(top, bottom) * (-1 if bottom < 0 else 1)
        return top // shared, bottom // shared

    def apply() -> None:
        operator = waiting.pop()
        top, bottom = values.pop()
        if operator in ("neg", "pos"):
            values.append((-top if operator == "neg" else top, bottom))
            return
        a, b = values.pop()
        if operator == "^":
            if bottom != 1 or not 0 <= top <= 64:
                raise ArithmeticError
            result = a**top, b**top
        else:
            result = {"+": (a * bottom + top * b, b * bottom), "-": (a * bottom - top * b, b * bottom),
                      "*": (a * top, b * bottom), "/": (a * bottom, b * top)}[operator]
        result = reduce(*result)
        if max(abs(result[0]), result[1]).bit_length() > 10_000:
            raise ArithmeticError
        values.append(result)

    at, need_value = 0, True
    try:
        while at < len(text):
            char = text[at]
            if char.isspace():
                at += 1
            elif char in "0123456789":
                end = at
                while end < len(text) and text[end] in "0123456789":
                    end += 1
                places = 0
                if text[end:end + 1] == "." and text[end + 1:end + 2] and text[end + 1] in "0123456789":
                    start = end = end + 1
                    while end < len(text) and text[end] in "0123456789":
                        end += 1
                    places = end - start
                if not need_value:
                    return None
                values.append(reduce(int(text[at:end].replace(".", "")), 10**places))
                need_value, at = False, end
            elif char == "(":
                if not need_value:
                    return None
                waiting.append(char)
                at += 1
            elif char == ")":
                if need_value:
                    return None
                while waiting[-1] != "(":
                    apply()
                waiting.pop()
                at += 1
            elif char in "+-*/^":
                if need_value:
                    if char not in "+-":
                        return None
                    waiting.append("neg" if char == "-" else "pos")
                else:
                    while waiting and waiting[-1] != "(" and (
                        _POWER[waiting[-1]] > _POWER[char] or (_POWER[waiting[-1]] == _POWER[char] and char != "^")
                    ):
                        apply()
                    waiting.append(char)
                    need_value = True
                at += 1
            else:
                return None
        if need_value:
            return None
        while waiting:
            if waiting[-1] == "(":
                return None
            apply()
    except (ArithmeticError, IndexError):
        return None
    return values[0]


def _check_math(view, params, tables):
    results = []
    for row in sorted(tables[0], key=lambda row: row["id"]):
        value, claimed = _calculate(row["expression"]), _calculate(row["claimed"])
        if value is None or claimed is None:
            results.append({"id": row["id"], "status": "not_computable", "value": None})
        else:
            shown = str(value[0]) if value[1] == 1 else f"{value[0]}/{value[1]}"
            results.append({"id": row["id"], "status": "correct" if value == claimed else "incorrect", "value": shown})
    return _differences(view.output, {**_expect_findings([]), "records_checked": len(tables[0]), "results": results})


# -- privacy ------------------------------------------------------------
_KINDS = {"private_key", "credential", "email", "ip_address", "card_number", "phone_or_long_number"}


def _leftovers(text: str) -> list[str]:
    """Coarse second scan. Looks for anything the first scan should have covered."""
    problems = []
    if "PRIVATE KEY-----" in text:
        problems.append("private_key_left")
    words = re.split(r"[\s<>()\[\]{},;:\"']+", text)
    for word in words:
        parts = word.split("@")
        if any(left and "." in right.rstrip(".")[1:] for left, right in zip(parts, parts[1:])):
            problems.append("email_left")
    for token in re.split(r"[^0-9A-Za-z:.]+", text):
        token = token.strip(".")
        if token.count(".") == 3 or token.count(":") >= 2:
            try:
                ipaddress.ip_address(token)
            except ValueError:
                continue
            if token.strip(":0."):
                problems.append("ip_address_left")
    for line in text.split("\n"):
        line = re.sub(r"(?<![0-9])[0-9]{4}-[0-9]{2}-[0-9]{2}(?![0-9])", "date", line)
        digits = gap = 0
        for char in line:
            if char in "0123456789":
                digits, gap = digits + 1, 0
                if digits == 10:
                    problems.append("long_number_left")
            elif char in " \t\u00a0.()-" and gap < 3 and digits:
                gap += 1
            else:
                digits = gap = 0
    for token in re.split(r"[^A-Za-z0-9_\-]+", text):
        if len(token) >= 16 and re.match(r"sk[-_]|pk_|rk_|gh[pos]_|github_pat_|xox|AKIA|ASIA|AIza|glpat-", token):
            problems.append("credential_left")
        if len(token) >= 24 and len(re.findall(r"(?=[A-Za-z][0-9]|[0-9][A-Za-z])", token)) >= 4:
            problems.append("credential_left")
    return sorted(set(problems))


def _apply_changes(view, changes) -> tuple[dict[str, str], list[str]]:
    """Replay a change list on the original files. Returns the results and any bad entry."""
    drafts, problems = {}, []
    for name, data in view.files.items():
        text, result = data.decode("utf-8"), ""
        mine = [item for item in changes if item["file"] == name]
        at = 0
        for item in mine:
            start, end = item["start"], item["end"]
            if not at <= start < end <= len(text) or item["kind"] not in _KINDS or set(item) != {"file", "line", "start", "end", "kind"}:
                return {}, ["wrong:change_list"]
            piece = text[start:end]
            plausible = {
                "email": "@" in piece, "private_key": "PRIVATE KEY" in piece, "credential": len(piece) >= 6,
                "ip_address": piece.count(".") >= 3 or piece.count(":") >= 2,
            }.get(item["kind"], sum(char in "0123456789" for char in piece) >= 7)
            if not plausible or item["line"] != len(text[:start].split("\n")):
                problems.append("wrong:change_list")
            result += text[at:start] + "[REDACTED:" + item["kind"] + "]"
            at = end
        drafts[name] = result + text[at:]
        # Every character given as a password, secret, token or key must be inside a reported span.
        covered = bytearray(len(text))
        for item in mine:
            covered[item["start"]:item["end"]] = b"\1" * (item["end"] - item["start"])
        for match in re.finditer(r"(?i)(?:passw(?:or)?d|secret|token|api[_-]?key)[\"']?[ \t]{0,20}[:=][ \t]{0,20}[\"']?([^\s\"',;]{6,})", text):
            if 0 in covered[match.start(1):match.end(1)]:
                problems.append("credential_left")
    if len(changes) != sum(item["file"] in view.files for item in changes):
        problems.append("wrong:change_list")
    return drafts, problems


def _check_scan(view, params, tables):
    drafts, problems = _apply_changes(view, view.output["found"])
    problems += [item for text in drafts.values() for item in _leftovers(text)]
    rest = {name: value for name, value in view.output.items() if name != "found"}
    return sorted(set(problems)) + _differences(rest, {"files_scanned": len(view.files)})


def _check_redaction(view, params, tables):
    drafts, problems = _apply_changes(view, view.output["changes"])
    problems += [item for text in view.output["drafts"].values() for item in _leftovers(text)]
    rest = {name: value for name, value in view.output.items() if name != "changes"}
    return sorted(set(problems)) + _differences(rest, {"drafts": drafts})


# -- text and bytes -----------------------------------------------------
def _digest(data: bytes) -> str:
    return hashlib.new("sha256", data).hexdigest()


def _check_trace(view, params, tables):
    term, total, problems = params["term"].casefold(), 0, []
    cited = view.output["sources"]
    where = {(item["file"], item["line"]): item for item in cited}
    dates = []
    for name, data in view.files.items():
        for index, line in enumerate(data.split(b"\n")):
            text = line.decode("utf-8")
            hit = text.casefold().count(term) > 0
            total += hit
            item = where.pop((name, index + 1), None)
            if item is None:
                continue
            date = re.search(r"(?<!\d)\d{4}-\d\d-\d\d(?!\d)", text, re.ASCII)
            if not hit or item["file_sha256"] != _digest(data) or item["line_sha256"] != _digest(line) or item["date"] != (date and date.group()):
                problems.append("wrong:citation")
            elif date:
                dates.append((date.group(), name, index + 1))
    if where:
        problems.append("wrong:citation")
    if len(cited) != min(total, 500):
        problems.append("wrong:sources")
    events = view.output["ledger_events"]
    if params["include_ledger"]:
        real = {}
        for event in view.runtime.ledger.all_events():
            if event["recorded_at"] < view.as_of and term in canonical_json(event["payload"]).casefold():
                real[event["seq"]] = event
        total += len(real)
        wanted = [{name: real[seq][name] for name in ("seq", "recorded_at", "event_type", "event_hash")} for seq in sorted(real)[:500]]
        if canonical_json(events) != canonical_json(wanted):
            problems.append("wrong:ledger_events")
    elif events:
        problems.append("wrong:ledger_events")
    first = sorted(dates)[0] if dates else None
    if view.output["earliest_dated"] != (first and {"date": first[0], "file": first[1], "line": first[2]}):
        problems.append("wrong:earliest_dated")
    if view.output["total"] != total or set(view.output) != {"total", "sources", "ledger_events", "earliest_dated", "limits"}:
        problems.append("wrong:total")
    return sorted(set(problems))


def _check_convert(view, params, tables):
    (name, data), = view.files.items()
    output, source = view.output, data.decode("utf-8")
    if name.endswith(".csv"):
        table = [row for row in csv.reader(io.StringIO(source.removeprefix("\ufeff"), newline="")) if row]
        back = json.loads(output["content"])
        same = [list(row) for row in back] == [table[0]] * len(back) and [list(row.values()) for row in back] == table[1:]
        expected = {"source": name, "format": "json", "records": len(table) - 1}
    else:
        rows = json.loads(source, parse_float=str, parse_int=str)
        table = list(csv.reader(io.StringIO(output["content"], newline="")))
        names = {None: "", True: "true", False: "false"}

        def same_cell(cell, value) -> bool:
            if value is None or isinstance(value, bool):
                return cell == names[value]
            return cell == value or (re.fullmatch(r"-?\d+(\.\d+)?([eE][+-]?\d+)?", value) is not None
                                     and "e" not in cell.lower() and Fraction(cell) == Fraction(value))

        same = len(table) == len(rows) + 1 and set(table[0]) == set(rows[0]) and len(table[0]) == len(rows[0]) and all(
            len(cells) == len(table[0]) and all(same_cell(cell, row[field]) for field, cell in zip(table[0], cells))
            for cells, row in zip(table[1:], rows))
        expected = {"source": name, "format": "csv", "records": len(rows)}
    rest = {key: value for key, value in output.items() if key != "content"}
    return ([] if same else ["wrong:content"]) + _differences(rest, expected)


def _locate(text: str, quotation: str) -> int | None:
    """Search the untouched text with a pattern that lets spacing vary."""
    hit = re.search(r"\s+".join(map(re.escape, quotation.split())), text)
    return None if hit is None else len(text[:hit.start()].split("\n"))


def _check_claim(view, params, tables):
    matches = []
    for name, data in view.files.items():
        line = _locate(data.decode("utf-8"), params["quotation"])
        if line is not None:
            matches.append({"file": name, "file_sha256": _digest(data), "line": line})
    return _differences(view.output, {"found": len(matches) > 0, "matches": matches, "sources_searched": len(view.files)})


def _check_citations(view, params, tables):
    name = params["quotes_file"]
    text = view.files[name].decode("utf-8")
    rows = list(csv.DictReader(io.StringIO(text.removeprefix("\ufeff"), newline=""))) if name.endswith(".csv") else json.loads(text)
    found, lines = [], {}
    for row in rows:
        source = row["source"]
        if source not in view.files or source == name:
            found.append(("source_not_supplied", row["id"], source))
        elif (line := _locate(view.files[source].decode("utf-8"), row["quote"])) is None:
            found.append(("quotation_not_found", row["id"], source))
        else:
            lines[row["id"]] = line
    return _differences(view.output, {**_expect_findings(found), "records_checked": len(rows), "found_at_line": lines})


def _check_package(view, params, tables):
    files = [{"name": name, "size": memoryview(data).nbytes, "sha256": _digest(data)} for name, data in sorted(view.files.items())]
    return _differences(view.output, {"files": files, "package_sha256": sha256_hex(canonical_json(files))})


def _check_integrity(view, params, tables):
    listed = {item["name"]: item["sha256"] for item in json.loads(view.files[params["manifest"]])["files"]}
    given = {name: _digest(data) for name, data in view.files.items() if name != params["manifest"] or name in listed}
    status = {name: "not_in_manifest" for name in given.keys() - listed.keys()}
    status |= {name: "not_supplied" for name in listed.keys() - given.keys()}
    status |= {name: "unchanged" if given[name] == listed[name] else "changed" for name in given.keys() & listed.keys()}
    return _differences(view.output, {"files": status, "all_unchanged": set(status.values()) == {"unchanged"}})


# -- this runtime's own records -----------------------------------------
def _check_access(view, params, tables):
    """The agent read the tables, so rebuild the same view from the ledger."""
    certificates, sessions = {}, {}
    for event in view.runtime.ledger.all_events():
        if event["recorded_at"] >= view.as_of:
            break
        kind, payload = event["event_type"], event["payload"]
        if kind in ("agent_certificate_issued", "agent_certificate_delegated"):
            certificates[payload["cert_id"]] = {
                "cert_id": payload["cert_id"], "agent_id": payload["agent_id"], "not_after": payload["not_after"],
                "actions": sorted(payload["actions"]), "status": "expired" if payload["not_after"] <= view.as_of else "live"}
        elif kind == "agent_certificate_revoked":
            certificates[payload["cert_id"]]["status"] = "revoked"
        elif kind == "agent_session_moved":
            closed = payload["to"] in ("licensed", "refused", "terminated")
            sessions[event["session_id"]] = {"session_id": event["session_id"], "entry_id": payload["entry_id"],
                                             "status": "closed" if closed else "open"}
    status = [item["status"] for item in certificates.values()]
    return _differences(view.output, {
        "as_of": view.as_of,
        "certificates": [certificates[key] for key in sorted(certificates)],
        "sessions": [sessions[key] for key in sorted(sessions)],
        "certificate_totals": {name: status.count(name) for name in ("live", "expired", "revoked")},
    })


def _check_recover(view, params, tables):
    """The agent read the ledger, so rebuild the same view from the table."""
    minutes = params["older_than_minutes"]
    stuck = []
    for row in view.runtime.database.connection.execute(
        """SELECT * FROM agent_sessions WHERE (closed_at IS NULL OR closed_at >= :now)
           AND CAST(ROUND((julianday(:now) - julianday(opened_at)) * 86400000) AS INTEGER) >= :minutes * 60000
           AND opened_at < :now ORDER BY session_id""", {"now": view.as_of, "minutes": minutes}
    ):
        step = "expired" if row["expires_at"] <= view.as_of else (
            "running" if row["child_cert_id"] else "held" if row["state"] == "held" else "waiting")
        stuck.append({"session_id": row["session_id"], "entry_id": row["entry_id"], "opened_at": row["opened_at"],
                      "condition": step, "suggestion": RECOVERY_STEPS[step]})
    return _differences(view.output, {"as_of": view.as_of, "stuck": stuck, "changes_made": 0})


# -- logic by case splitting --------------------------------------------
def _to_postfix(text: str) -> list[str]:
    strength = {"<->": 1, "->": 2, "|": 3, "&": 4, "~": 5}
    out: list[str] = []
    waiting: list[str] = []
    for token in re.findall(r"<->|->|\w+|[~&|()]", text):
        if token == "(":
            waiting.append(token)
        elif token == ")":
            while waiting[-1] != "(":
                out.append(waiting.pop())
            waiting.pop()
        elif token == "~":
            waiting.append(token)
        elif token in strength:
            while waiting and waiting[-1] != "(" and (strength[waiting[-1]] > strength[token] or (
                    strength[waiting[-1]] == strength[token] and token in "&|")):
                out.append(waiting.pop())
            waiting.append(token)
        else:
            out.append(token)
    return out + waiting[::-1]


def _settle(postfix: list[str], known: dict[str, bool]) -> bool | None:
    """Value of a formula when only some names are known (``None`` if undecided)."""
    stack: list[bool | None] = []
    for token in postfix:
        if token == "~":
            value = stack.pop()
            stack.append(None if value is None else not value)
        elif token in ("&", "|", "->", "<->"):
            b, a = stack.pop(), stack.pop()
            if token == "->":
                a, token = (None if a is None else not a), "|"
            if token == "<->":
                stack.append(None if a is None or b is None else a is b)
            else:
                strong = token == "|"
                stack.append(strong if strong in (a, b) else None if None in (a, b) else not strong)
        else:
            stack.append(known.get(token))
    return stack[0]


def _satisfiable(goals: list[tuple[list[str], bool]], names: list[str], known: dict[str, bool]) -> bool:
    settled = [_settle(formula, known) for formula, _ in goals]
    if any(value is not None and value is not wanted for value, (_, wanted) in zip(settled, goals)):
        return False
    if None not in settled:
        return True
    name = next(name for name in names if name not in known)
    return any(_satisfiable(goals, names, {**known, name: value}) for value in (True, False))


def _check_logic(view, params, tables):
    premises = [(_to_postfix(text), True) for text in params["premises"]]
    conclusion = _to_postfix(params["conclusion"])
    names = sorted({token for formula in [*(f for f, _ in premises), conclusion] for token in formula if token[0] not in "~&|-<"})
    refutable = _satisfiable([*premises, (conclusion, False)], names, {})
    problems = _differences({key: value for key, value in view.output.items() if key != "counterexample"},
                            {"valid": not refutable, "premises_can_all_be_true": _satisfiable(premises, names, {})})
    example = view.output.get("counterexample")
    if (example is not None) is not refutable:
        problems.append("wrong:counterexample")
    elif example is not None and (sorted(example) != names or _settle(conclusion, example) is not False
                                  or any(_settle(formula, example) is not True for formula, _ in premises)):
        problems.append("wrong:counterexample")
    return problems


# -- numbers, worked backwards ------------------------------------------
def _near(pair: dict[str, str], places: int = 6) -> bool:
    return abs(Fraction(pair["exact"]) - Fraction(pair["rounded"])) <= Fraction(1, 2 * 10**places)


def _check_economics(view, params, tables):
    output = {name: value for name, value in view.output.items() if name != "limits"}
    names = {"total_cost", "revenue", "profit", "yield", "cost_per_good_unit", "margin"}
    if set(output) != names or any(value is not None and not _near(value) for value in output.values()):
        return ["wrong:rounding"]
    exact = {name: None if value is None else Fraction(value["exact"]) for name, value in output.items()}
    good, started = params["units_good"], params["units_started"]
    price, material, other = (Fraction(params[name]) for name in ("unit_price", "material_cost", "other_cost"))
    tests = {
        "total_cost": exact["total_cost"] is not None and exact["total_cost"] - other == material,
        "revenue": exact["revenue"] is not None and exact["revenue"] == sum([price] * good if good <= 1000 else [price * good]),
        "profit": exact["profit"] is not None and exact["profit"] + material + other == price * good,
        "yield": exact["yield"] is None if not started else exact["yield"] is not None and exact["yield"] * started == good,
        "cost_per_good_unit": exact["cost_per_good_unit"] is None if not good
        else exact["cost_per_good_unit"] is not None and exact["cost_per_good_unit"] * good == material + other,
        "margin": exact["margin"] is None if not price * good
        else exact["margin"] is not None and (1 - exact["margin"]) * price * good == material + other,
    }
    return [f"wrong:{name}" for name, right in tests.items() if not right]


def _check_geometry(view, params, tables):
    points = [(Fraction(x), Fraction(y)) for x, y in params["points"]]

    def turn(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    corner = points.index(min(points))
    direction = 0
    left, right = corner - 1, corner + 1
    while not direction:  # the lowest corner is convex; skip points on a straight line
        direction = turn(points[left], points[corner], points[right % len(points)])
        if not direction:
            right += 1
    ring = points[:] if direction > 0 else points[::-1]
    area = Fraction(0)
    while len(ring) > 3:  # cut off one ear at a time
        for i in range(len(ring)):
            a, b, c = ring[i - 1], ring[i], ring[(i + 1) % len(ring)]
            size = turn(a, b, c)
            if size == 0:
                break
            if size > 0 and not any(turn(a, b, p) >= 0 and turn(b, c, p) >= 0 and turn(c, a, p) >= 0
                                    for p in ring if p not in (a, b, c)):
                break
        else:
            return ["polygon_not_cut"]
        area += size / 2
        del ring[i]
    area += turn(*ring) / 2
    scale = 10**20
    length = Fraction(0)
    for a, b in zip(points, points[1:] + points[:1]):
        square = (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2
        length += Fraction(math.isqrt(square.numerator * scale**2 // square.denominator), scale)
    problems = []
    if Fraction(view.output["area"]["exact"]) != area or not _near(view.output["area"]):
        problems.append("wrong:area")
    if abs(Fraction(view.output["perimeter"]) - length) > Fraction(1, 10**6):
        problems.append("wrong:perimeter")
    if view.output["corners"] != len(points) or set(view.output) != {"area", "perimeter", "corners", "limits"}:
        problems.append("wrong:corners")
    return problems


# How many of a smaller unit make one of the larger. Written separately from the agent's table.
_STEPS = {
    "km": (1000, "m"), "m": (100, "cm"), "cm": (10, "mm"), "nmi": (1852, "m"), "mi": (5280, "ft"), "yd": (3, "ft"),
    "ft": (12, "in"), "in": ("25.4", "mm"),
    "kg": (1000, "g"), "g": (1000, "mg"), "lb": (16, "oz"), "oz": ("28349.523125", "mg"),
    "m3": (1000, "L"), "L": (1000, "mL"), "gal_us": ("3785.411784", "mL"), "gal_uk": ("4546.09", "mL"),
    "day": (24, "h"), "h": (60, "min"), "min": (60, "s"),
    "ha": (10000, "m2"), "acre": (43560, "ft2"), "ft2": ("0.09290304", "m2"),
    "kn": ("1.852", "km/h"), "mph": ("1.609344", "km/h"), "m/s": ("3.6", "km/h"),
}


def _check_measure(view, params, tables):
    def down(value: Fraction, unit: str) -> tuple[Fraction, str]:
        if unit in "CKF":
            return {"C": value, "K": value - Fraction("273.15"), "F": (value - 32) * 5 / 9}[unit], "C"
        while unit in _STEPS:
            size, unit = _STEPS[unit]
            value *= Fraction(size)
        return value, unit

    result = view.output["result"]
    wrong = down(Fraction(result["exact"]), params["to_unit"]) != down(Fraction(params["value"]), params["from_unit"])
    named = {"value": _text(Fraction(params["value"])), "from_unit": params["from_unit"], "to_unit": params["to_unit"]}
    rest = {key: value for key, value in view.output.items() if key != "result"}
    return (["wrong:result"] if wrong or not _near(result, 10) else []) + _differences(rest, named)


def _check_flow(view, params, tables):
    if set(view.output) != {"area_m2", "flow_m3_s", "velocity_m_s", "fill_time_s", "limits"}:
        return ["wrong:fields"]
    got = {name: float(value) for name, value in view.output.items() if name != "limits"}
    radius = float(params["diameter_m"]) / 2
    given = "velocity_m_s" if params["velocity_m_s"] is not None else "flow_m3_s"
    tests = {
        "area_m2": (math.sqrt(got["area_m2"] / math.pi), radius),
        "given_value": (got[given], float(params[given])),
        "flow_m3_s": (got["velocity_m_s"] * math.pi * radius * radius, got["flow_m3_s"]),
        "fill_time_s": (got["fill_time_s"] * got["flow_m3_s"], float(params["volume_m3"])),
    }
    return [f"wrong:{name}" for name, (a, b) in tests.items() if not math.isclose(a, b, rel_tol=1e-9)]


# -- fixed wording ------------------------------------------------------
# Changing any reviewed text must also change this value, on purpose.
WORDING_SHA256 = "01bf7b237146337066b5611946510956252e30937ccc3254475db04d2a8bfa2f"


def wording_digest() -> str:
    return sha256_hex(canonical_json([HEALTH_QUESTIONS, HEALTH_STATEMENT, SAFETY_FIRST, SAFETY_SECTIONS, SAFETY_REVIEW]))


def _check_health(view, params, tables):
    problems = [] if wording_digest() == WORDING_SHA256 else ["wording_changed"]
    return problems + _differences(view.output, {
        "statement": HEALTH_STATEMENT, "questions": {name: list(items) for name, items in HEALTH_QUESTIONS.items() if name in params["topics"]}})


def _check_safety(view, params, tables):
    problems = [] if wording_digest() == WORDING_SHA256 else ["wording_changed"]
    sections = [{"key": key, "title": title, "entries": view.inputs.get(key, [])} for key, title in SAFETY_SECTIONS.items()]
    return problems + _differences(view.output, {"first": SAFETY_FIRST, "review": SAFETY_REVIEW, "sections": sections})


# -- accessibility over a flat list of tags ------------------------------
class _Tags(html.parser.HTMLParser):
    """Collects every tag with its line, attributes and enclosing labels and titles."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[int, str, dict[str, str], bool]] = []
        self.title = ""
        self.open_labels = self.open_title = 0
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.append((self.getpos()[0], tag, {name: value or "" for name, value in reversed(attrs)}, self.open_labels > 0))
        self.open_labels += tag == "label"
        self.open_title = 1 if tag == "title" else self.open_title

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        self.open_labels = max(0, self.open_labels - (tag == "label"))
        self.open_title = 0 if tag == "title" else self.open_title

    def handle_data(self, data):
        self.title += data if self.open_title else ""


def _check_accessibility(view, params, tables):
    issues = []
    for name, data in view.files.items():
        page = _Tags(data.decode("utf-8"))
        roots = [(line, attrs) for line, tag, attrs, _ in page.tags if tag == "html"]
        root_line = roots[0][0] if roots else 1
        found = []
        if not roots or not roots[0][1].get("lang", "").strip():
            found.append((root_line, "missing_language"))
        if not page.title.strip():
            found.append((root_line, "missing_title"))
        targets = {attrs["for"] for _, tag, attrs, _ in page.tags if tag == "label" and attrs.get("for")}
        ids = [(line, attrs["id"]) for line, _, attrs, _ in page.tags if attrs.get("id")]
        first_use = {item: index for index, (_, item) in reversed(list(enumerate(ids)))}
        found += [(line, "duplicate_id") for index, (line, item) in enumerate(ids) if first_use[item] != index]
        levels = [(line, int(tag[1])) for line, tag, _, _ in page.tags if tag in ("h1", "h2", "h3", "h4", "h5", "h6")]
        found += [(line, "skipped_heading_level") for (line, level), (_, before) in zip(levels, [(0, 0), *levels]) if level - before > 1]
        for line, tag, attrs, labelled in page.tags:
            kind = attrs.get("type", "").lower() if tag == "input" else ""
            if (tag == "img" or kind == "image") and "alt" not in attrs:
                found.append((line, "missing_alt_text"))
            if tag in ("input", "select", "textarea") and kind not in ("image", "hidden", "submit", "button", "reset"):
                named = labelled or attrs.get("id") in targets or "".join(
                    attrs.get(key, "") for key in ("aria-label", "aria-labelledby", "title")).strip()
                if not named:
                    found.append((line, "missing_label"))
        issues += [{"file": name, "line": line, "issue": issue} for line, issue in sorted(found)]
    return _differences(view.output, {"issues": issues, "files_checked": len(view.files)})


_SPECIAL: dict[str, Callable[..., list[str]]] = {
    "privacy.scan": _check_scan, "privacy.redact:draft": _check_redaction, "provenance.trace": _check_trace,
    "convert.format": _check_convert, "claim.verify": _check_claim, "math.verify": _check_math,
    "access.review": _check_access, "evidence.package": _check_package, "logic.review": _check_logic,
    "materials.economics": _check_economics, "automation.recover": _check_recover, "plan.schedule": _check_schedule,
    "accessibility.audit": _check_accessibility, "geometry.compute": _check_geometry, "integrity.check": _check_integrity,
    "measurement.convert": _check_measure, "argument.map": _check_argument, "health.information": _check_health,
    "safety.plan:draft": _check_safety, "citation.check": _check_citations, "flow.compute": _check_flow,
}


def offline_checks() -> dict[Key, Check]:
    """One independent check for every offline capability."""

    def bind(key: Key) -> Check:
        work = _check_records if key in FINDINGS_SQL else _SPECIAL[key[1]]

        def check(view: CheckView) -> list[str]:
            if view.output.get("limits") != list(JOBS[key].limits):
                return ["wrong:limits"]
            with localcontext() as context:
                context.prec = 100
                params, tables = JOBS[key].load(view.inputs, view.files)
                return work(view, params, tables)

        return check

    return {key: bind(key) for key in JOBS}
