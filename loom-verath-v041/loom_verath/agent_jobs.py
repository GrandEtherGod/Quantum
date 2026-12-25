"""Shared data for the offline agents: input schemas, limits and parsing.

The executors (``agent_executors``) and the independent checks
(``agent_checks``) both read this module. It holds declarations and the input
parser only, so a bug in how a result is computed cannot hide in shared code.
A bug in the parser itself could, which is why the parser refuses anything
it does not fully recognise.
"""

from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Callable, Mapping

from .agent_sessions import WorkRefused, decode

MAX_ROWS = 5000
MAX_TEXT = 2000
_NUMBER = re.compile(r"[+-]?\d{1,15}(?:\.\d{1,12})?")

NOT_ADVICE = "This checks only what the supplied records say. It is not proof that anything is safe, legal or healthy."


def number(value: Any) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        raise WorkRefused("a number is required")
    text = format(value, "f") if isinstance(value, Decimal) else str(value).strip()
    if not _NUMBER.fullmatch(text):
        raise WorkRefused("a plain decimal number is required")
    try:
        return Decimal(text)
    except InvalidOperation as exc:  # pragma: no cover - excluded by the pattern
        raise WorkRefused("a plain decimal number is required") from exc


def _convert(value: Any, kind: str, from_text: bool) -> Any:
    if kind == "str":
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_TEXT or "\0" in value:
            raise WorkRefused("text must be 1-2000 characters")
        return value
    if kind == "num":
        return number(value)
    if kind == "int":
        parsed = number(value)
        if parsed != int(parsed) or abs(parsed) > 10**9:
            raise WorkRefused("a whole number is required")
        return int(parsed)
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if from_text and isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        raise WorkRefused("true or false is required")
    if kind in {"date", "datetime"}:
        pattern, parse = (
            (r"\d{4}-\d{2}-\d{2}", date.fromisoformat) if kind == "date"
            else (r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", datetime.fromisoformat)
        )
        if not isinstance(value, str) or not re.fullmatch(pattern, value) or not "1900" <= value[:4] <= "2200":
            raise WorkRefused(f"a {kind} like 2026-01-31{'T09:00' if kind == 'datetime' else ''} is required")
        try:
            parse(value)
        except ValueError as exc:
            raise WorkRefused(f"not a real {kind}") from exc
        return value
    raise AssertionError(kind)  # pragma: no cover


def convert_fields(raw: Mapping[str, Any], schema: Mapping[str, str], *, from_text: bool, where: str) -> dict[str, Any]:
    """Check one record against ``schema``. A ``?`` marks a field that may be empty."""
    unknown = set(raw) - set(schema)
    if unknown:
        raise WorkRefused(f"{where}: unexpected field {sorted(map(str, unknown))[0][:40]!r}")
    result = {}
    for name, kind in schema.items():
        value = raw.get(name)
        if value is None or (from_text and isinstance(value, str) and not value.strip()):
            if not kind.endswith("?"):
                raise WorkRefused(f"{where}: {name} is required")
            result[name] = None
            continue
        try:
            result[name] = _convert(value, kind.rstrip("?"), from_text)
        except WorkRefused as exc:
            raise WorkRefused(f"{where}: {name}: {exc}") from exc
    return result


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is not a number")


def _distinct(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({name for name, _ in pairs}) != len(pairs):
        raise ValueError("a field appears twice")
    return dict(pairs)


def load_records(name: str, data: bytes) -> tuple[list[dict[str, Any]], bool]:
    """Raw records from a CSV or JSON file, and whether every value is text."""
    text = decode(data)
    if name.endswith(".csv"):
        try:
            rows = list(csv.reader(io.StringIO(text.removeprefix("\ufeff"), newline=""), strict=True))
        except csv.Error as exc:
            raise WorkRefused(f"{name}: not a valid CSV file") from exc
        rows = [row for row in rows if row]
        if not rows or len(set(rows[0])) != len(rows[0]) or any(len(row) != len(rows[0]) for row in rows):
            raise WorkRefused(f"{name}: every row needs the same columns as the header")
        return [dict(zip(rows[0], row)) for row in rows[1:]], True
    try:
        parsed = json.loads(text, parse_float=Decimal, parse_constant=_no_constant, object_pairs_hook=_distinct)
    except (ValueError, RecursionError) as exc:
        raise WorkRefused(f"{name}: not valid JSON") from exc
    if not isinstance(parsed, list) or not all(isinstance(item, dict) for item in parsed):
        raise WorkRefused(f"{name}: a list of records is required")
    return parsed, False


def load_table(name: str, data: bytes, schema: Mapping[str, str]) -> list[dict[str, Any]]:
    raw, from_text = load_records(name, data)
    if not 1 <= len(raw) <= MAX_ROWS:
        raise WorkRefused(f"{name}: 1 to {MAX_ROWS} records are required")
    rows = [convert_fields(item, schema, from_text=from_text, where=f"{name} record {index + 1}")
            for index, item in enumerate(raw)]
    if "id" in schema and len({row["id"] for row in rows}) != len(rows):
        raise WorkRefused(f"{name}: ids must be different")
    return rows


@dataclass(frozen=True)
class Job:
    """What one offline capability accepts and what it always says about its limits."""

    params: Mapping[str, str] = field(default_factory=dict)
    tables: tuple[Mapping[str, str], ...] = ()
    allowed: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    files: tuple[int, int] | None = None  # (min, max) when files are not tables
    limits: tuple[str, ...] = ()
    extra: Callable[[dict[str, Any], list[list[dict[str, Any]]]], None] | None = None
    parse: Callable[[dict[str, Any]], dict[str, Any]] | None = None  # inputs that are not flat
    check_files: Callable[[dict[str, Any], Mapping[str, bytes]], None] | None = None

    def load(self, inputs: dict[str, Any], files: Mapping[str, bytes]) -> tuple[dict[str, Any], list[list[dict[str, Any]]]]:
        params = self.parse(inputs) if self.parse else convert_fields(inputs, self.params, from_text=False, where="inputs")
        low, high = self.files if self.files is not None else (len(self.tables), len(self.tables))
        if not low <= len(files) <= high:
            raise WorkRefused(f"this job takes {low if low == high else f'{low} to {high}'} file(s)")
        tables = []
        if self.tables:
            tables = [load_table(name, data, schema) for (name, data), schema in zip(files.items(), self.tables)]
        for rows in tables:
            for column, values in self.allowed.items():
                if any(column in row and row[column] not in values for row in rows):
                    raise WorkRefused(f"{column} must be one of: {', '.join(values)}")
        if self.extra is not None:
            self.extra(params, tables)
        if self.check_files is not None:
            self.check_files(params, files)
        return params, tables


def _no_minors(params, tables) -> None:
    if any(row["minor"] for row in tables[0]):
        raise WorkRefused("records about minors are refused outright")


def _bounded_days(params, tables) -> None:
    for row in tables[0]:
        for name in ("interval_days", "retention_days"):
            if name in row and not 0 <= row[name] <= 36500:
                raise WorkRefused(f"{name} must be between 0 and 36500")


def _not_negative(*names: str):
    def check(params, tables) -> None:
        for row in tables[0]:
            if any(row[name] is not None and row[name] < 0 for name in names):
                raise WorkRefused(f"{' and '.join(names)} cannot be negative")

    return check


def _ends_after_start(params, tables) -> None:
    if any(row["end"] < row["start"] for row in tables[0]):
        raise WorkRefused("end cannot be before start")


def _opened_in_the_past(params, tables) -> None:
    if any(row["opened"] > params["as_of"] or not 1 <= row["priority"] <= 5 for row in tables[0]):
        raise WorkRefused("opened cannot be after as_of, and priority must be 1 to 5")


def id_list(value: str | None) -> list[str]:
    """Ids in one cell are separated by semicolons."""
    return [] if value is None else [part.strip() for part in value.split(";") if part.strip()]


def _schedulable(params, tables) -> None:
    _not_negative("duration")(params, tables)
    waiting = {row["id"]: set(id_list(row["depends_on"])) for row in tables[0]}
    if any(not needs <= set(waiting) for needs in waiting.values()):
        raise WorkRefused("a task depends on a task that is not listed")
    followers: dict[str, list[str]] = {task: [] for task in waiting}
    for task, needs in waiting.items():
        for need in needs:
            followers[need].append(task)
    ready = [task for task, needs in waiting.items() if not needs]
    done = 0
    while ready:
        done += 1
        for task in followers[(current := ready.pop())]:
            waiting[task].discard(current)
            if not waiting[task]:
                ready.append(task)
    if done != len(waiting):
        raise WorkRefused("the tasks depend on each other in a circle")


def _small_argument(params, tables) -> None:
    if len(tables[0]) > 500:
        raise WorkRefused("at most 500 claims are allowed")


def _short_sums(params, tables) -> None:
    for row in tables[0]:
        for name in ("expression", "claimed"):
            if len(row[name]) > 500 or row[name].count("(") > 50:
                raise WorkRefused(f"{name} is too long or too deeply nested")


def _parse_logic(inputs: dict[str, Any]) -> dict[str, Any]:
    premises, conclusion = inputs.get("premises"), inputs.get("conclusion")
    if set(inputs) != {"premises", "conclusion"} or not isinstance(premises, list) or not 1 <= len(premises) <= 20:
        raise WorkRefused("give premises (1 to 20 formulas) and one conclusion")
    if any(not isinstance(text, str) or not 1 <= len(text) <= 300 for text in [*premises, conclusion]):
        raise WorkRefused("each formula must be text of 1 to 300 characters")
    if any(re.search(r"[^A-Za-z0-9_\s()~&|<>-]", text) for text in [*premises, conclusion]):
        raise WorkRefused("formulas use names and ~ & | -> <-> ( ) only")
    names = set(re.findall(r"[A-Za-z_]\w*", " ".join([*premises, conclusion]), re.ASCII))
    if len(names) > 12:
        raise WorkRefused("at most 12 different names are allowed")
    return {"premises": premises, "conclusion": conclusion}


def _cross(o, a, b) -> Decimal:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _parse_polygon(inputs: dict[str, Any]) -> dict[str, Any]:
    raw = inputs.get("points")
    if set(inputs) != {"points"} or not isinstance(raw, list) or not 3 <= len(raw) <= 60:
        raise WorkRefused("give 3 to 60 points as [x, y] pairs")
    if any(not isinstance(pair, list) or len(pair) != 2 for pair in raw):
        raise WorkRefused("each point must be an [x, y] pair")
    points = [(number(pair[0]), number(pair[1])) for pair in raw]
    if any(abs(value) > 10**9 or value.as_tuple().exponent < -6 for pair in points for value in pair):
        raise WorkRefused("coordinates must be within 1e9 and have at most 6 decimals")
    if len(set(points)) != len(points):
        raise WorkRefused("points must be different")

    def touches(p, q, r, s) -> bool:
        def side(a, b, c) -> int:
            value = _cross(a, b, c)
            return (value > 0) - (value < 0)

        def between(a, b, c) -> bool:
            return min(a[0], b[0]) <= c[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= c[1] <= max(a[1], b[1])

        sides = side(p, q, r), side(p, q, s), side(r, s, p), side(r, s, q)
        if sides[0] != sides[1] and sides[2] != sides[3]:
            return True
        return any(turn == 0 and between(*edge, point) for turn, edge, point in (
            (sides[0], (p, q), r), (sides[1], (p, q), s), (sides[2], (r, s), p), (sides[3], (r, s), q)))

    count = len(points)
    for i in range(count):
        p, q, r = points[i], points[(i + 1) % count], points[(i + 2) % count]
        if _cross(p, q, r) == 0 and (q[0] - p[0]) * (r[0] - q[0]) + (q[1] - p[1]) * (r[1] - q[1]) < 0:
            raise WorkRefused("the outline must not fold back or cross itself")
        for j in range(i + 2, count):
            if (j + 1) % count != i and touches(p, q, points[j], points[(j + 1) % count]):
                raise WorkRefused("the outline must not fold back or cross itself")
    return {"points": points}


def _parse_topics(inputs: dict[str, Any]) -> dict[str, Any]:
    topics = inputs.get("topics")
    if set(inputs) != {"topics"} or not isinstance(topics, list) or not topics or len(topics) != len(set(map(str, topics))):
        raise WorkRefused("give a list of different topics")
    if any(topic not in HEALTH_QUESTIONS for topic in topics):
        raise WorkRefused(f"topics must be from: {', '.join(HEALTH_QUESTIONS)}")
    return {"topics": topics}


def _parse_safety(inputs: dict[str, Any]) -> dict[str, Any]:
    if not set(inputs) <= set(SAFETY_SECTIONS):
        raise WorkRefused(f"sections are: {', '.join(SAFETY_SECTIONS)}")
    result = {}
    for key in SAFETY_SECTIONS:
        entries = inputs.get(key, [])
        if not isinstance(entries, list) or len(entries) > 20 or any(
            not isinstance(text, str) or not text.strip() or len(text) > 300 for text in entries
        ):
            raise WorkRefused(f"{key} must be a list of up to 20 short texts")
        result[key] = entries
    return result


def _trace_scope(params, files) -> None:
    if not files and not params["include_ledger"]:
        raise WorkRefused("name a file or ask for the ledger")
    if len(params["term"]) > 200 or "\n" in params["term"]:
        raise WorkRefused("the term must be one line of up to 200 characters")
    for data in files.values():
        decode(data)


def _all_text(params, files) -> None:
    for data in files.values():
        decode(data)


def _convertible(params, files) -> None:
    (name, data), = files.items()
    if not name.endswith((".csv", ".json")):
        raise WorkRefused("the file must end in .csv or .json")
    rows, _ = load_records(name, data)
    if not 1 <= len(rows) <= MAX_ROWS or not rows[0]:
        raise WorkRefused(f"1 to {MAX_ROWS} records are required")
    for row in rows:
        if set(row) != set(rows[0]) or any(isinstance(value, (list, dict)) for value in row.values()):
            raise WorkRefused("records must be flat and share the same fields")
        if any(isinstance(value, Decimal) and abs(value.adjusted()) > 100 for value in row.values()):
            raise WorkRefused("a number is too large or too small")


def _quotes(params, files) -> None:
    if params["quotes_file"] not in files:
        raise WorkRefused("quotes_file must be one of the named files")
    load_table(params["quotes_file"], files[params["quotes_file"]], QUOTES)
    _all_text(params, files)


def load_manifest(data: bytes) -> dict[str, str]:
    try:
        listed = json.loads(decode(data))["files"]
        result = {item["name"]: item["sha256"] for item in listed}
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        raise WorkRefused("the manifest must be an evidence package") from exc
    if not result or len(result) != len(listed) or any(
        not isinstance(name, str) or not re.fullmatch(r"[0-9a-f]{64}", str(digest)) for name, digest in result.items()
    ):
        raise WorkRefused("the manifest must list different files with SHA-256 hashes")
    return result


def _manifest(params, files) -> None:
    if params["manifest"] not in files:
        raise WorkRefused("manifest must be one of the named files")
    load_manifest(files[params["manifest"]])


def _economics(params, files) -> None:
    if any(value < 0 for value in params.values()) or params["units_good"] > params["units_started"]:
        raise WorkRefused("values cannot be negative and good units cannot exceed units started")


def _age(params, files) -> None:
    if not 0 <= params["older_than_minutes"] <= 100_000:
        raise WorkRefused("older_than_minutes must be between 0 and 100000")


def _pipe(params, files) -> None:
    given = [name for name in ("velocity_m_s", "flow_m3_s") if params[name] is not None]
    if len(given) != 1 or any(value is not None and not Decimal("1e-9") <= value <= 10**9 for value in params.values()):
        raise WorkRefused("give positive numbers, and either velocity_m_s or flow_m3_s, not both")


# unit -> (kind, factor to the base unit, offset added after scaling)
UNITS: dict[str, tuple[str, Fraction, Fraction]] = {
    name: (kind, Fraction(factor), Fraction(offset)) for name, kind, factor, offset in (
        ("m", "length", 1, 0), ("km", "length", 1000, 0), ("cm", "length", "0.01", 0), ("mm", "length", "0.001", 0),
        ("in", "length", "0.0254", 0), ("ft", "length", "0.3048", 0), ("yd", "length", "0.9144", 0),
        ("mi", "length", "1609.344", 0), ("nmi", "length", 1852, 0),
        ("kg", "mass", 1, 0), ("g", "mass", "0.001", 0), ("mg", "mass", "0.000001", 0),
        ("lb", "mass", "0.45359237", 0), ("oz", "mass", "0.028349523125", 0),
        ("m3", "volume", 1, 0), ("L", "volume", "0.001", 0), ("mL", "volume", "0.000001", 0),
        ("gal_us", "volume", "0.003785411784", 0), ("gal_uk", "volume", "0.00454609", 0),
        ("s", "time", 1, 0), ("min", "time", 60, 0), ("h", "time", 3600, 0), ("day", "time", 86400, 0),
        ("m2", "area", 1, 0), ("ha", "area", 10000, 0), ("ft2", "area", "0.09290304", 0),
        ("acre", "area", "4046.8564224", 0),
        ("m/s", "speed", 1, 0), ("km/h", "speed", "5/18", 0), ("mph", "speed", "0.44704", 0), ("kn", "speed", "463/900", 0),
        ("K", "temperature", 1, 0), ("C", "temperature", 1, "273.15"), ("F", "temperature", "5/9", "45967/180"),
    )
}


def _units(params, files) -> None:
    kinds = [UNITS.get(params[name], (None,))[0] for name in ("from_unit", "to_unit")]
    if None in kinds or kinds[0] != kinds[1]:
        raise WorkRefused(f"both units must be of one kind, from: {', '.join(UNITS)}")
    _, factor, offset = UNITS[params["from_unit"]]
    if kinds[0] == "temperature" and Fraction(params["value"]) * factor + offset < 0:
        raise WorkRefused("the temperature is below absolute zero")


QUOTES = {"id": "str", "quote": "str", "source": "str"}
CHECKLIST = {"id": "str", "item": "str", "required": "bool", "present": "bool", "expires": "date?"}
DOCUMENTS = {"id": "str", "document": "str", "required": "bool", "present": "bool", "expires": "date?"}
LEVELS = ("public", "internal", "confidential", "restricted")

# (entry, capability) -> job. Jobs with ``tables`` run on the shared record engine.
JOBS: dict[tuple[str, str], Job] = {
    # -- first seven ----------------------------------------------------
    ("goetia.01.bael", "privacy.scan"): Job(check_files=_all_text, files=(1, 20), limits=(
        "Finds emails, phone numbers, card numbers, IP addresses and key-like strings only.",
        "It over-reports: any run of ten or more digits is flagged.",
        "Does not find names, faces, street addresses or anything inside images.")),
    ("goetia.01.bael", "privacy.redact:draft"): Job(check_files=_all_text, files=(1, 20), limits=(
        "This is a draft. A person must review it before release.",
        "Does not find names, faces, street addresses or anything inside images.")),
    ("goetia.03.vassago", "provenance.trace"): Job(check_files=_trace_scope, 
        params={"term": "str", "include_ledger": "bool?"}, files=(0, 20), limits=(
            "Searches only the named files and, if asked, this runtime's ledger.",
            "The earliest source is the earliest date written on a matching line.")),
    ("goetia.05.marbas", "convert.format"): Job(check_files=_convertible, files=(1, 1), limits=(
        "CSV has no types, so numbers, true/false and empty values become text.",)),
    ("goetia.17.botis", "claim.verify"): Job(check_files=_all_text, params={"quotation": "str"}, files=(1, 20), limits=(
        "Checks whether the words appear, ignoring spacing. It does not judge whether they are true.",)),
    ("goetia.32.asmoday", "math.verify"): Job(extra=_short_sums, 
        tables=({"id": "str", "expression": "str", "claimed": "str"},),
        limits=("Exact arithmetic with + - * / ^ and brackets. Powers must be whole numbers from 0 to 64.",)),
    ("goetia.58.amy", "access.review"): Job(files=(0, 0), limits=(
        "Reviews this runtime's own certificates and sessions at the moment the session opened.",
        "A live certificate is still unusable if its parent has been revoked.",)),
    ("goetia.72.andromalius", "evidence.package"): Job(files=(1, 20), limits=(
        "The hashes show later changes. They do not show who made a file or whether it is true.",)),
    # -- next sixteen ---------------------------------------------------
    ("goetia.04.samigina", "records.checklist"): Job(
        tables=({"id": "str", "title": "str?"}, {"id": "str", "title": "str?"}),
        limits=("First file: required records. Second file: records present.",)),
    ("goetia.06.valefor", "audit.loss"): Job(
        tables=({"id": "str", "item": "str", "expected": "int", "counted": "int", "unit_value": "num?"},),
        extra=_not_negative("expected", "counted", "unit_value"),
        limits=("Shows where counts differ. It does not say why, and names no one.",)),
    ("goetia.08.barbatos", "assets.sweep:read"): Job(
        tables=({"id": "str", "date": "date", "payee": "str", "amount": "num"},),
        limits=("A repeated charge has the same payee and amount. It may be legitimate.",)),
    ("goetia.10.buer", "logic.review"): Job(parse=_parse_logic, files=(0, 0), limits=(
        "A valid argument can still have false premises.",)),
    ("goetia.14.leraje", "neglect.rank"): Job(
        params={"as_of": "date"},
        tables=({"id": "str", "title": "str?", "opened": "date", "priority": "int"},),
        extra=_opened_in_the_past,
        limits=("Score is age in days times urgency, where priority 1 counts five times as much as 5.",
                "If a ticket describes danger to someone, act on it now whatever its rank.")),
    ("goetia.20.purson", "asset.verify"): Job(
        tables=({"id": "str", "name": "str", "value": "num?"}, {"id": "str", "asset_id": "str", "value": "num?"}),
        limits=("First file: assets. Second file: supporting records.",)),
    ("goetia.28.berith", "materials.economics"): Job(check_files=_economics, 
        params={"material_cost": "num", "other_cost": "num", "units_started": "int", "units_good": "int", "unit_price": "num"},
        files=(0, 0),
        limits=("Arithmetic on the numbers supplied. It endorses no investment or claim.",)),
    ("goetia.33.gaap", "automation.recover"): Job(check_files=_age, 
        params={"older_than_minutes": "int"}, files=(0, 0),
        limits=("Suggestions only. This job stops, restarts and changes nothing.",)),
    ("goetia.34.furfur", "source.grade"): Job(
        tables=({"id": "str", "named_author": "bool", "dated": "bool", "primary_source": "bool",
                 "corroborated": "bool", "contradicted": "bool"},),
        limits=("One point each for a named author, a date, a primary source and corroboration; "
                "minus two if contradicted. A is 4, B is 3, C is 2, D is lower.",
                "The grade depends on the answers supplied. It accuses no one of lying.")),
    ("goetia.39.malphas", "plan.schedule"): Job(
        tables=({"id": "str", "duration": "num", "depends_on": "str?"},), extra=_schedulable,
        limits=("Assumes unlimited people and fixed durations. Separate several dependencies with semicolons.",)),
    ("goetia.44.shax", "accessibility.audit"): Job(check_files=_all_text, files=(1, 20), limits=(
        "Static checks of HTML only. Passing them does not make a page accessible.",)),
    ("goetia.46.bifrons", "geometry.compute"): Job(parse=_parse_polygon, files=(0, 0), limits=(
        "One simple polygon on a flat plane. The perimeter is rounded to 6 decimals.",)),
    ("goetia.64.haures", "integrity.check"): Job(check_files=_manifest, params={"manifest": "str"}, files=(1, 20), limits=(
        "Shows that files changed. It does not show who changed them or why.",)),
    ("goetia.65.andrealphus", "measurement.convert"): Job(check_files=_units, 
        params={"value": "num", "from_unit": "str", "to_unit": "str"}, files=(0, 0),
        limits=("Exact conversion. It cannot fix a poor measurement.",)),
    ("goetia.66.cimejes", "argument.map"): Job(extra=_small_argument, 
        tables=({"id": "str", "text": "str", "supported_by": "str?", "evidence": "str?"},),
        limits=("Checks the shape of the argument, not whether its evidence is good.",)),
    ("goetia.70.seere", "custody.verify"): Job(
        tables=({"id": "str", "item": "str", "holder": "str", "received_at": "datetime", "released_at": "datetime?"},),
        limits=("Checks the log against itself. A gap is a question, not an accusation.",)),
    # -- restricted tier ------------------------------------------------
    ("goetia.12.sitri", "consent.check"): Job(
        params={"as_of": "date"},
        tables=({"id": "str", "minor": "bool", "contact_refused": "bool", "consent_recorded": "bool", "consent_expires": "date?"},),
        extra=_no_minors,
        limits=("A clean record is not consent. The person can refuse at any time.",)),
    ("goetia.16.zepar", "health.information"): Job(parse=_parse_topics, files=(0, 0), limits=(
        "Questions to take to a clinician. This is not medical advice.",)),
    ("goetia.23.aim", "fire.audit"): Job(
        params={"as_of": "date"}, extra=_bounded_days,
        tables=({"id": "str", "item": "str", "present": "bool", "last_checked": "date?", "interval_days": "int"},),
        limits=(NOT_ADVICE, "If there is fire, smoke or a smell of gas, leave and call emergency services.")),
    ("goetia.25.glasya", "safety.plan:draft"): Job(parse=_parse_safety, files=(0, 0), limits=(
        "A draft to complete with a trained professional. It is not a guarantee of safety.",)),
    ("goetia.38.halphas", "stock.readiness"): Job(
        params={"target_days": "int"}, extra=_not_negative("stock", "daily_use"),
        allowed={"category": ("food", "water", "medical", "sanitation", "shelter", "power", "communications", "tools")},
        tables=({"id": "str", "item": "str", "category": "str", "stock": "num", "daily_use": "num"},),
        limits=(NOT_ADVICE, "Weapons and ammunition are not an accepted category.")),
    ("goetia.40.raum", "asset.records"): Job(
        tables=({"id": "str", "asset": "str", "owner": "str"},),
        limits=("Shows that records disagree. It does not decide who owns anything.",)),
    ("goetia.41.focalor", "route.checklist"): Job(
        params={"as_of": "date"}, tables=(CHECKLIST,),
        limits=(NOT_ADVICE, "No forecast and no go or no-go decision. That belongs to the captain or driver.")),
    ("goetia.42.vepar", "shipping.checklist"): Job(
        params={"as_of": "date"}, tables=(DOCUMENTS,), limits=(NOT_ADVICE,)),
    ("goetia.43.sabnock", "inspection.review"): Job(
        params={"as_of": "date"}, extra=_bounded_days, allowed={"result": ("pass", "fail")},
        tables=({"id": "str", "item": "str", "result": "str", "last_inspected": "date?", "interval_days": "int"},),
        limits=(NOT_ADVICE, "A licensed professional must decide what is structurally safe.")),
    ("goetia.54.murmur", "citation.check"): Job(check_files=_quotes, params={"quotes_file": "str"}, files=(2, 20), limits=(
        "Checks that the words appear in the named source, ignoring spacing. Meaning and context need a reader.",)),
    ("goetia.56.gremory", "asset.search"): Job(
        params={"query": "str"}, tables=({"id": "str", "item": "str", "location": "str?"},),
        limits=("Searches only the inventory supplied. It gives no right to enter or take anything.",)),
    ("goetia.63.andras", "conflict.timeline"): Job(
        tables=({"id": "str", "date": "date", "text": "str", "source": "str"},),
        limits=("Statements are quoted as supplied and are not checked. No blame is assigned.",
                "If anyone is in danger, contact emergency services now.")),
    ("goetia.71.dantalion", "simulation.label"): Job(
        tables=({"id": "str", "title": "str", "labelled": "bool", "uses_likeness": "bool", "consent_ref": "str?"},),
        limits=("Checks that a consent reference is written down, not that the consent is genuine.",)),
    # -- other tiers ----------------------------------------------------
    ("goetia.18.bathin", "travel.plan"): Job(
        tables=({"id": "str", "start": "datetime", "end": "datetime", "origin": "str", "destination": "str", "cost": "num"},),
        extra=_ends_after_start,
        limits=("Books nothing. All times must be in one time zone and all costs in one currency.",
                "Check entry rules and timetables again before you travel.")),
    ("goetia.36.stolas", "observation.review"): Job(
        tables=({"id": "str", "date": "date?", "location": "str?", "observer": "str?", "description": "str?"},),
        limits=("Identifies nothing. Never eat or handle a plant or fungus because of this result.",)),
    ("goetia.45.vine", "portfolio.rollup"): Job(
        tables=({"id": "str", "project": "str", "status": "str", "depends_on": "str?"},),
        allowed={"status": ("todo", "doing", "blocked", "done")},
        limits=("Each task may name one task it depends on.",)),
    ("goetia.48.haagenti", "notebook.review"): Job(
        tables=({"id": "str", "step": "str", "claims_change": "bool", "before": "num?", "after": "num?"},),
        limits=("Checks that a change was measured, not that it was measured well.",)),
    ("goetia.49.crocell", "flow.compute"): Job(check_files=_pipe, 
        params={"diameter_m": "num", "velocity_m_s": "num?", "flow_m3_s": "num?", "volume_m3": "num"}, files=(0, 0),
        limits=("Assumes a full round pipe and steady flow. Not for designing a safety system.",)),
    ("goetia.51.balam", "exposure.audit"): Job(
        params={"as_of": "date"}, extra=_bounded_days, allowed={"sensitivity": LEVELS, "audience": LEVELS},
        tables=({"id": "str", "dataset": "str", "sensitivity": "str", "audience": "str", "kept_since": "date", "retention_days": "int"},),
        limits=("Checks the register supplied. It cannot see how data is really shared.",)),
    ("goetia.52.alloces", "progress.summarize"): Job(
        tables=({"id": "str", "learner": "str", "date": "date", "minutes": "num", "score": "num?"},),
        extra=_not_negative("minutes"),
        limits=("A summary of the log. It is not a qualification or a certificate.",)),
    ("goetia.59.orias", "dossier.review"): Job(
        tables=({"id": "str", "claim": "str", "evidence": "str?", "evidence_source": "str?"},),
        limits=("Checks that evidence is attached, not that it is genuine.",
                "Write self as the evidence_source for a person's own statement.")),
    ("goetia.61.zagan", "substitution.compare"): Job(
        tables=({"id": "str", "option": "str", "category": "str", "unit_cost": "num", "quantity": "num", "meets_requirements": "bool"},),
        allowed={"category": ("materials", "components", "equipment", "energy", "packaging", "services")},
        extra=_not_negative("unit_cost", "quantity"),
        limits=("Food, drink and medicine are refused. A qualified person must approve any change.",)),
    ("goetia.62.valac", "inventory.review"): Job(
        tables=({"id": "str", "item": "str", "ownership_proof": "str?", "location": "str?"},),
        limits=("Checks that proof is recorded, not that it is genuine.",)),
    ("goetia.67.amdusias", "cue.review"): Job(
        params={"max_level_db": "num"}, extra=_ends_after_start,
        tables=({"id": "str", "start": "num", "end": "num", "level_db": "num", "uses_sample": "bool", "licence_ref": "str?"},),
        limits=("Uses the level limit you give. It does not say what level is safe for hearing.",)),
    ("goetia.68.belial", "governance.review"): Job(
        tables=({"id": "str", "role": "str", "conflict_declared": "bool?", "reason": "str?"},),
        limits=("Finds gaps in the record. It does not judge any candidate.",)),
    ("goetia.69.decarabia", "catalogue.review"): Job(
        tables=({"id": "str", "name": "str?", "category": "str?", "reference": "str?"},),
        limits=("Checks the catalogue, not the identity of any specimen.",)),
}

MESSAGES: dict[str, str] = {
    "missing_record": "Required but not present.",
    "unexpected_record": "Present but not on the required list.",
    "shortage": "Counted less than expected.",
    "surplus": "Counted more than expected.",
    "repeated_charge": "Another charge has the same payee and amount.",
    "unsupported_asset": "No supporting record names this asset.",
    "record_without_asset": "This record names an asset that is not listed.",
    "value_differs": "A supporting record gives a different value.",
    "contact_refused": "This person asked for no contact.",
    "consent_missing": "No consent is recorded.",
    "consent_expired": "The recorded consent has expired.",
    "missing_item": "Not present.",
    "never_checked": "No check is recorded.",
    "check_overdue": "The last check is older than its interval.",
    "below_target": "Lasts fewer days than the target.",
    "conflicting_owner": "Records name different owners for this asset.",
    "missing_required": "Required but not present.",
    "expired": "Past its expiry date.",
    "missing_document": "Required document is not present.",
    "expired_document": "Document is past its expiry date.",
    "failed_inspection": "The last inspection failed.",
    "never_inspected": "No inspection is recorded.",
    "inspection_overdue": "The last inspection is older than its interval.",
    "match": "The item name contains the search text.",
    "missing_label": "Not labelled as a simulation.",
    "missing_likeness_consent": "Uses a person's likeness with no consent reference.",
    "overlap": "Starts before an earlier one ends.",
    "location_gap": "Starts somewhere other than where the last one ended.",
    "missing_date": "No date.",
    "missing_location": "No location.",
    "missing_observer": "No observer.",
    "missing_description": "No description.",
    "unknown_dependency": "Depends on a task that is not listed.",
    "waiting_on_dependency": "Not done, and depends on a task that is not done.",
    "cross_project_dependency": "Depends on a task in another project.",
    "unmeasured_change": "Claims a change without a before and after measurement.",
    "no_measured_difference": "Claims a change, but the measurements are equal.",
    "shared_too_widely": "The audience is wider than the sensitivity allows.",
    "kept_too_long": "Kept past its retention limit.",
    "claim_without_evidence": "No evidence is attached.",
    "self_attested": "The only evidence comes from the person making the claim.",
    "fails_requirements": "Does not meet the requirements.",
    "no_ownership_proof": "No proof of ownership is recorded.",
    "too_loud": "Louder than the limit given.",
    "unlicensed_sample": "Uses a sample with no licence reference.",
    "conflict_declaration_missing": "No conflict-of-interest declaration is recorded.",
    "declared_conflict": "A conflict of interest is declared and needs review.",
    "reason_missing": "No reason is recorded.",
    "duplicate_name": "Another entry has the same name.",
    "missing_name": "No name.",
    "missing_category": "No category.",
    "missing_reference": "No reference.",
    "custody_gap": "Received later than the previous holder released it.",
    "custody_overlap": "Received before the previous holder released it.",
    "missing_release": "A later holder is recorded, but no release.",
    "released_before_received": "Released before it was received.",
    "quotation_not_found": "The quotation is not in the named source.",
    "date_in_future": "The recorded date is after the as_of date.",
    "unsupported_claim": "No evidence and no supporting claim.",
    "unknown_support": "Supported by a claim that is not listed.",
    "circular_support": "The reasoning leads back to this claim.",
    "source_not_supplied": "The named source was not supplied.",
}

RECOVERY_STEPS: dict[str, str] = {
    "expired": "Its lifetime has ended. Run a session sweep to close it.",
    "held": "Waiting for the ring. Approve or reject it.",
    "waiting": "Approved but not started. Start it or let it expire.",
    "running": "Check whether its process is alive. If not, terminate it.",
}

# Fixed wording. Checks pin these texts by hash, so any change is deliberate.
HEALTH_QUESTIONS: dict[str, tuple[str, ...]] = {
    "symptoms": ("What could be causing this, and what else should be ruled out?",
                 "Which changes mean I should seek urgent care?"),
    "tests": ("What is this test for, and what happens after the result?", "What are the risks if I wait or decline?"),
    "medicines": ("What is this medicine for, and how will we know it works?",
                  "Does it interact with anything else I take?"),
    "treatment": ("What are my options, including doing nothing for now?", "What are the likely benefits and harms of each?"),
    "follow_up": ("When should I come back, and who do I contact before then?", "Where can I get a second opinion?"),
}
HEALTH_STATEMENT = "Only a qualified clinician can diagnose, treat or advise you. In an emergency, call emergency services."
SAFETY_FIRST = "If you or anyone else is in immediate danger, call emergency services now."
SAFETY_SECTIONS: dict[str, str] = {
    "trusted_contacts": "People I can contact",
    "safe_places": "Places where I feel safe",
    "important_documents": "Documents and items to keep ready",
    "professional_support": "Professionals and services helping me",
}
SAFETY_REVIEW = "Go through this draft with a trained professional before relying on it."
