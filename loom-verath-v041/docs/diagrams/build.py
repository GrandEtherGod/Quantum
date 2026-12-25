"""Draw the architecture diagrams as SVG, in light and dark versions.

    python docs/diagrams/build.py            write the files
    python docs/diagrams/build.py --check    fail if a committed file is out of date

Standard library only. Agent names, tiers, limits and counts come from the code
and the catalogue. Text that would not fit its box stops the build.
"""

from __future__ import annotations

import json
import math
import sys
from html import escape
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))

from loom_verath.agent_drafts import DRAFTERS  # noqa: E402
from loom_verath.agent_jobs import JOBS  # noqa: E402

CATALOGUE = json.loads((ROOT / "loom_verath/config/agent_catalogue.json").read_text(encoding="utf-8"))
TIERS = CATALOGUE["tiers"]
AGENTS = [entry for entry in CATALOGUE["entries"] if entry["number"]]
OFFLINE, DRAFTING = {key[0] for key in JOBS}, {key[0] for key in DRAFTERS}
FONT = "Inter, 'Segoe UI', Helvetica, Arial, sans-serif"

THEMES = {
    "light": {"bg": "#F7F8FA", "card": "#FFFFFF", "zone": "#EDF0F4", "ink": "#172230", "soft": "#4B5B6E", "line": "#C3CCD8",
              "blue": "#1F5FBF", "green": "#14774F", "amber": "#9A5B00", "red": "#B3302C", "violet": "#6A43B5", "grey": "#5A6878"},
    "dark": {"bg": "#0D1420", "card": "#172133", "zone": "#121B2A", "ink": "#EDF2F9", "soft": "#A9B8CB", "line": "#34445C",
             "blue": "#78ACFF", "green": "#57CB98", "amber": "#F0B04F", "red": "#FF8A84", "violet": "#B99AF7", "grey": "#9BABC0"},
}

# Small line drawings on a 24 by 24 grid.
ICONS = {
    "key": "M8 8a4 4 0 1 0 0 8a4 4 0 0 0 0-8M12 12h9M18 12v4M21 12v3",
    "ring": "M12 9a6 6 0 1 0 0 12a6 6 0 0 0 0-12M9 3h6l2 3-5 3-5-3z",
    "shield": "M12 3l8 3v6c0 5-3.5 8-8 9c-4.500-1-8-4-8-9V6zM8.500 12l2.500 2.500 4.500-5",
    "seal": "M12 3a7 7 0 1 0 0 14a7 7 0 0 0 0-14M12 7l1 2 2 .3-1.500 1.500.4 2.200-1.900-1-1.900 1 .4-2.200L9 9.300l2-.3zM8.500 16L7 22l5-2 5 2-1.500-6",
    "chain": "M9 15l6-6M10 6l2-2a4.200 4.200 0 0 1 6 6l-2 2M14 18l-2 2a4.200 4.200 0 0 1-6-6l2-2",
    "book": "M4 5c3-1.500 5.500-1.500 8 0c2.500-1.500 5-1.500 8 0v14c-3-1.500-5.500-1.500-8 0c-2.500-1.500-5-1.500-8 0zM12 5v14",
    "person": "M12 4a4 4 0 1 0 0 8a4 4 0 0 0 0-8M4 21c0-4.500 3.500-7 8-7s8 2.500 8 7",
    "gear": "M12 8.500a3.500 3.500 0 1 0 0 7a3.500 3.500 0 0 0 0-7M12 2v4M12 18v4M2 12h4M18 12h4M5 5l2.800 2.800M16.200 16.200L19 19M19 5l-2.800 2.800M7.800 16.200L5 19",
    "search": "M10.500 4a6.500 6.500 0 1 0 0 13a6.500 6.500 0 0 0 0-13M15.500 15.500L21 21",
    "lock": "M5 11h14v10H5zM8 11V8a4 4 0 0 1 8 0v3M12 15v3",
    "doc": "M6 3h8l4 4v14H6zM14 3v4h4M9 12h6M9 16h6",
    "team": "M12 4a3 3 0 1 0 0 6a3 3 0 0 0 0-6M5 14a2.500 2.500 0 1 0 0 5a2.500 2.500 0 0 0 0-5M19 14a2.500 2.500 0 1 0 0 5a2.500 2.500 0 0 0 0-5M10 9.500L6.500 14M14 9.500l3.500 4.500M7.500 16.500h9",
    "gate": "M4 21V9a8 8 0 0 1 16 0v12M8 21V11M12 21V9M16 21V11M4 15h16",
    "eye": "M2 12c3-5 6-7 10-7s7 2 10 7c-3 5-6 7-10 7s-7-2-10-7M12 9a3 3 0 1 0 0 6a3 3 0 0 0 0-6",
    "data": "M4 6c0-4 16-4 16 0v12c0 4-16 4-16 0zM4 6c0 4 16 4 16 0M4 12c0 4 16 4 16 0",
    "cloud": "M7 18a4 4 0 0 1 0-8a5.500 5.500 0 0 1 10.500-1a4.500 4.500 0 0 1 0 9z",
    "clock": "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M12 7v5l3.500 2",
    "check": "M12 3a9 9 0 1 0 0 18a9 9 0 0 0 0-18M7.500 12l3 3 6-6",
    "stop": "M8 3h8l5 5v8l-5 5H8l-5-5V8zM8.500 8.500l7 7M15.500 8.500l-7 7",
    "hand": "M7 13V6.500a1.500 1.500 0 0 1 3 0V11V4.500a1.500 1.500 0 0 1 3 0V11V5.500a1.500 1.500 0 0 1 3 0V12V8a1.500 1.500 0 0 1 3 0v7c0 4-2.500 6-6 6c-4 0-5-2-9-7c1-1.500 2-1.500 3-1",
    "box": "M12 3l8 4.500v9L12 21l-8-4.500v-9zM4 7.500l8 4.500 8-4.500M12 12v9",
    "pen": "M4 20l1-5L16 4l4 4L9 19zM14 6l4 4",
    "brain": "M12 5a3 3 0 0 0-5.500 1A3.500 3.500 0 0 0 5 12a3.500 3.500 0 0 0 2.500 6A3 3 0 0 0 12 19a3 3 0 0 0 4.500-1a3.500 3.500 0 0 0 2.500-6a3.500 3.500 0 0 0-1.500-6A3 3 0 0 0 12 5v14M8 11h2M14 14h2",
}


def width_of(text: str, size: float, bold: bool = False) -> float:
    """A cautious estimate, a little wider than common sans-serif fonts."""
    units = sum(0.32 if c in "ilj.,:;'|!()[] " else 0.92 if c in "mwMW@" else 0.7 if c.isupper() or c in "→&+" else 0.57 for c in text)
    return units * size * (1.05 if bold else 1.0)


def wrap(text: str, width: float, size: float, bold: bool = False) -> list[str]:
    lines: list[str] = []
    for part in text.split("\n"):
        line = ""
        for word in part.split(" "):
            trial = f"{line} {word}".strip()
            if width_of(trial, size, bold) <= width:
                line = trial
            else:
                if not line or width_of(word, size, bold) > width:
                    raise ValueError(f"Text does not fit {width:.0f} px: {trial!r}")
                lines.append(line)
                line = word
        lines.append(line)
    return lines


class Drawing:
    def __init__(self, height: int, title: str, subtitle: str, description: str):
        self.height, self.title, self.description = height, title, description
        self.parts: list[str] = []
        self.text(48, 58, title, 30, bold=True)
        self.text(48, 88, subtitle, 17, colour="soft")

    def add(self, svg: str, kind: str = "part") -> None:
        self.parts.append(f'<g class="{kind}">{svg}</g>')

    def text(self, x, y, text, size=16, *, colour="ink", bold=False, anchor="start", mono=False, kind="part", halo=False):
        left = {"start": x, "middle": x - width_of(text, size, bold) / 2, "end": x - width_of(text, size, bold)}[anchor]
        if left < 8 or left + width_of(text, size, bold) > 1192 or y > self.height - 8:
            raise ValueError(f"Text leaves the drawing: {text!r}")
        extra = ' font-weight="650"' if bold else ""
        extra += ' font-family="ui-monospace, Menlo, Consolas, monospace"' if mono else ""
        extra += ' stroke="{bg}" stroke-width="6" stroke-linejoin="round" paint-order="stroke"' if halo else ""
        self.add(f'<text x="{x:g}" y="{y:g}" font-size="{size:g}" fill="{{{colour}}}" text-anchor="{anchor}"{extra}>{escape(text)}</text>', kind)

    def zone(self, x, y, w, h, label, tone="grey", dashed=False):
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        self.add(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="18" fill="{{zone}}" stroke="{{line}}" stroke-width="1.500"{dash}/>', "zone")
        self.text(x + 20, y + 29, label, 16, colour=tone, bold=True, kind="zone")

    def icon(self, x, y, name, tone, size=40) -> str:
        scale = size * 0.58 / 24
        return (f'<circle cx="{x + size / 2:g}" cy="{y + size / 2:g}" r="{size / 2:g}" fill="{{{tone}}}" fill-opacity="0.14"/>'
                f'<path d="{ICONS[name]}" transform="translate({x + size * 0.21:g} {y + size * 0.21:g}) scale({scale:.3f})" fill="none" '
                f'stroke="{{{tone}}}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>')

    def card(self, x, y, w, h, title, body="", icon=None, tone="blue", dashed=False, size=15, tsize=18):
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        svg = f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="13" fill="{{card}}" stroke="{{{tone}}}" stroke-width="1.700"{dash}/>'
        left = x + (66 if icon else 18)
        if icon:
            svg += self.icon(x + 14, y + 14, icon, tone)
        room, top = x + w - left - 12, y + 31
        if not body and h < 80 and len(wrap(title, room, tsize, True)) == 1:
            top = y + 40  # a single line sits level with its icon
        for line in wrap(title, room, tsize, True):
            svg += f'<text x="{left}" y="{top}" font-size="{tsize}" font-weight="650" fill="{{ink}}">{escape(line)}</text>'
            top += tsize + 5
        top += 1
        for line in wrap(body, room, size) if body else []:
            svg += f'<text x="{left}" y="{top}" font-size="{size}" fill="{{soft}}">{escape(line)}</text>'
            top += size + 5.500
        if top - (size + 5.500) > y + h - 9:
            raise ValueError(f"Card {title!r} needs {top - size + 5 - y:.0f} px of height")
        self.add(svg)

    def arrow(self, *points, label="", at=None, tone="grey", dashed=False, anchor="middle"):
        path = "M" + "L".join(f"{x:g} {y:g}" for x, y in points)
        (x1, y1), (x2, y2) = points[-2:]
        turn = math.degrees(math.atan2(y2 - y1, x2 - x1))
        dash = ' stroke-dasharray="7 6"' if dashed else ""
        self.add(f'<path class="line" d="{path}" fill="none" stroke="{{{tone}}}" stroke-width="2.200" stroke-linejoin="round"{dash}/>'
                 f'<path d="M0 0L-11 -5.500L-11 5.500Z" fill="{{{tone}}}" transform="translate({x2:g} {y2:g}) rotate({turn:.0f})"/>', "arrow")
        if label:
            x, y = at or ((points[0][0] + points[-1][0]) / 2, (points[0][1] + points[-1][1]) / 2 - 9)
            self.text(x, y, label, 14.500, colour=tone, bold=True, anchor=anchor, kind="arrow", halo=True)

    def pill(self, x, y, w, text, tone, filled=False, h=30, size=15, dashed=False):
        if width_of(text, size, True) > w - 12:
            raise ValueError(f"Pill too narrow: {text!r}")
        dash = ' stroke-dasharray="5 4"' if dashed else ""
        fill, ink = (f"{{{tone}}}", "bg") if filled else ("{card}", "ink")
        self.add(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h}" rx="{h / 2}" fill="{fill}" stroke="{{{tone}}}" stroke-width="1.500"{dash}/>'
                 f'<text x="{x + w / 2:g}" y="{y + h / 2 + size * 0.35:g}" font-size="{size}" font-weight="600" text-anchor="middle" fill="{{{ink}}}">{escape(text)}</text>')

    def render(self, theme: str) -> str:
        body = "\n".join(self.parts)
        for name, value in THEMES[theme].items():
            body = body.replace("{" + name + "}", value)
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 {self.height}" role="img" aria-labelledby="t d" font-family="{escape(FONT)}">\n'
                f'<title id="t">{escape(self.title)}</title>\n<desc id="d">{escape(self.description)}</desc>\n'
                f'<rect width="1200" height="{self.height}" fill="{THEMES[theme]["bg"]}"/>\n{body}\n</svg>\n')


def whole_system() -> Drawing:
    d = Drawing(800, "The whole system", "A request is checked before it runs and recorded after it runs.",
                "You and outside content enter at the left. The runtime, called LOOM, asks the VERATH capability broker before any model or tool "
                "runs, and a witness checks the result. State, CHRYSALIS memory and the Chrono-Scribe ledger store what happened. The new agent "
                "layer sits on top and uses the same broker, certificates and ledger.")
    d.zone(32, 116, 1136, 168, "Agent layer, new in 0.5.0 and removable", "violet")
    d.card(56, 160, 256, 104, "Registry", "73 signed entries, all dormant at first", "book", "violet")
    d.card(332, 160, 256, 104, "Sessions", "Seven gates, one job, one certificate", "gate", "violet")
    d.card(608, 160, 256, 104, "Supervision", "A separate check judges each result", "eye", "violet")
    d.card(884, 160, 260, 104, "Teams", "Fixed plans, off by default. Research", "team", "violet", dashed=True)
    d.zone(32, 326, 232, 282, "Untrusted edge", "amber")
    d.card(50, 370, 196, 104, "You", "Commands and approvals", "person", "amber")
    d.card(50, 488, 196, 104, "Content", "Data, never orders", "doc", "amber")
    d.zone(300, 326, 576, 282, "Control", "blue")
    d.card(320, 370, 258, 104, "LOOM runtime", "One bounded session at a time", "gear", "blue")
    d.card(598, 370, 260, 104, "VERATH broker", "Allows or refuses each action", "shield", "blue")
    d.card(320, 488, 258, 104, "Four gates", "Truth, autonomy, harm, integrity", "gate", "blue")
    d.card(598, 488, 260, 104, "Witness", "Scores the result, not the model", "eye", "blue")
    d.zone(912, 326, 256, 282, "Replaceable engines", "grey")
    d.card(930, 370, 220, 104, "Model", "Proposes, never approves", "brain", "grey")
    d.card(930, 488, 220, 104, "Tools", "Local and bounded", "box", "grey")
    d.zone(32, 650, 1136, 130, "Storage on this computer", "green")
    d.card(56, 688, 340, 76, "State", "Versioned values", "data", "green")
    d.card(430, 688, 340, 76, "CHRYSALIS memory", "Encrypted episodes", "lock", "green")
    d.card(804, 688, 340, 76, "Chrono-Scribe ledger", "Hash-linked record", "chain", "green")
    d.arrow((264, 422), (300, 422), tone="amber")
    d.arrow((876, 422), (912, 422), tone="blue")
    d.arrow((912, 540), (876, 540), tone="grey")
    d.arrow((588, 284), (588, 326), label="same controls", at=(600, 311), tone="violet", anchor="start")
    d.arrow((588, 608), (588, 650), label="every step is recorded", at=(600, 635), tone="green", anchor="start")
    return d


def agent_layer() -> Drawing:
    d = Drawing(660, "The agent layer", "Four new parts, each built on something that already existed.",
                "The registry uses agent certificates and your ring. Sessions use child certificates and the ledger. Supervision uses replay and "
                "encryption. Teams use sessions. The core never imports this layer.")
    columns = [
        ("Registry", "Who may do what, and how much", "book", "agent_registry.py", "Your ring", "Signs every entry", "ring", "Certificates", "Bind a name to a key", "key"),
        ("Sessions", "One job from request to close", "gate", "agent_sessions.py", "Child certificates", "Narrow and short-lived", "key", "Write lock", "No race for a slot", "lock"),
        ("Supervision", "Second opinion on each result", "eye", "supervision.py", "Separate checks", "Recompute the answer", "search", "Encryption", "Hides bad output", "lock"),
        ("Teams", "Several sessions, one plan", "team", "agent_teams.py", "Sessions", "One for every worker", "gate", "Signed plan", "Cannot change midway", "ring"),
    ]
    for index, (name, text, icon, module, a, at, ai, b, bt, bi) in enumerate(columns):
        x = 40 + index * 284
        d.card(x, 128, 268, 108, name, text, icon, "violet", dashed=name == "Teams")
        d.text(x + 134, 262, module, 15, colour="soft", anchor="middle", mono=True)
        d.arrow((x + 134, 304), (x + 134, 274), tone="grey")
        d.card(x, 306, 268, 88, a, at, ai, "blue")
        d.card(x, 408, 268, 88, b, bt, bi, "blue")
    d.zone(40, 520, 1120, 116, "Everything lands in one place", "green")
    d.card(66, 556, 520, 66, "Chrono-Scribe ledger", "", "chain", "green")
    d.card(614, 556, 520, 66, "loom-verath verify checks it all", "", "check", "green")
    return d


def all_agents() -> Drawing:
    d = Drawing(1010, "The 72 agents", f"{len(OFFLINE)} work offline, {len(DRAFTING)} write drafts, and Samigina does both. All start dormant.",
                "Every catalogue agent grouped by tier. Blue agents work offline and a second program checks them. Amber agents write drafts with "
                "a model and always need a human reader. " + " ".join(
                    f"{tier.title()}: " + ", ".join(entry["name"] for entry in AGENTS if entry["tier"] == tier) + "." for tier in TIERS))
    d.pill(48, 108, 196, "Offline, checked", "blue")
    d.pill(256, 108, 196, "Model draft", "amber", dashed=True)
    d.pill(464, 108, 120, "Both", "violet", filled=True)
    y = 158
    for tier, limits in TIERS.items():
        members = [entry for entry in AGENTS if entry["tier"] == tier]
        rows = math.ceil(len(members) / 6)
        height = 48 + rows * 40 + 8
        sessions, workers = limits["sessions"], limits["workers"]
        note = f"{sessions} session{'s' * (sessions > 1)}, {workers} worker{'s' * (workers > 1)}" + (", ring every time" if limits["ring_approval"] else "")
        d.zone(32, y, 1136, height, f"{tier.title()}: {len(members)} agents")
        d.text(1148, y + 29, note, 15, colour="soft", anchor="end", kind="zone")
        for index, entry in enumerate(members):
            offline, draft = entry["entry_id"] in OFFLINE, entry["entry_id"] in DRAFTING
            d.pill(50 + (index % 6) * 184, y + 44 + (index // 6) * 40, 176, f"{entry['number']} {entry['name']}",
                   "violet" if offline and draft else "blue" if offline else "amber", filled=offline and draft, dashed=draft and not offline)
        y += height + 14
    if y > d.height:
        raise ValueError(f"The agents need {y} px")
    return d


def session_life() -> Drawing:
    d = Drawing(620, "Life of a session", "Five states in a row, and three ways to stop early.",
                "A session moves from invocation to constraint, task, verification and licensed. It can wait in held for the ring. It is "
                "refused if a gate or you say no before work starts, and terminated if it stops after opening. Each ending revokes the session certificate.")
    states = [("Invocation", "Who is asking, for what", "person"), ("Constraint", "Limits are fixed", "lock"), ("Task", "The agent works", "gear"),
              ("Verification", "A separate check", "eye"), ("Licensed", "Closed and revoked", "check")]
    for index, (name, text, icon) in enumerate(states):
        x = 36 + index * 229
        d.card(x, 240, 212, 116, name, text, icon, "green" if index == 4 else "blue", tsize=17)
        if index:
            d.arrow((x - 17, 298), (x, 298), tone="blue")
    d.card(380, 126, 280, 84, "Held", "Waiting for your ring", "ring", "amber")
    d.card(800, 126, 364, 84, "Refused", "By a gate or by you. Nothing ran", "stop", "red")
    d.arrow((142, 240), (142, 168), (380, 168), tone="amber", label="needs your approval", at=(261, 157))
    d.arrow((430, 210), (430, 240), tone="amber", label="you sign", at=(444, 230), anchor="start")
    d.arrow((660, 168), (800, 168), tone="red", label="you say no", at=(728, 157))
    d.card(36, 416, 900, 96, "Terminated", "Stopped, expired, crashed or changed. A held session can end here too", "stop", "red")
    for index in range(4):
        d.arrow((142 + index * 229, 356), (142 + index * 229, 416), tone="red")
    d.zone(36, 540, 1128, 46, "Every ending revokes the certificate, checks that it is dead, and writes to the ledger.", "green")
    return d


def seven_gates() -> Drawing:
    d = Drawing(782, "The seven gates", "Every session passes them in order. One no stops it.",
                "Gate 1 checks identity, 2 the job, 3 the budget, 4 the scope, 5 your ring, 6 the result, and 7 the close. A refusal names the "
                "gate, the reason, the limit, what is in use and what was requested.")
    gates = [
        ("G1 Identity", "Exact name, live certificate, signed request", "person", "Name is one letter off", "blue"),
        ("G2 Office", "The job is in its entry and has real code", "book", "No code for that job", "blue"),
        ("G3 Budget", "A session slot and worker slots are free", "clock", "All slots in use", "blue"),
        ("G4 Scope", "Inputs, files and time are fixed", "lock", "File is outside the workspace", "blue"),
        ("G5 Ring", "You sign this exact request, once", "ring", "Signature is for another request", "amber"),
        ("G6 Verdict", "A separate check agrees with the result", "eye", "Check disagrees: quarantined", "blue"),
        ("G7 Close", "Certificate revoked and confirmed dead", "check", "A worker is still open", "green"),
    ]
    d.text(48, 132, "What it checks", 16, colour="soft", bold=True)
    d.text(700, 132, "Example of a no", 16, colour="soft", bold=True)
    for index, (name, text, icon, refusal, tone) in enumerate(gates):
        y = 146 + index * 79
        d.card(40, y, 580, 66, name, "", icon, tone)
        lines = wrap(text, 340, 15.500)
        for row, line in enumerate(lines):
            d.text(262, y + 39 - (len(lines) - 1) * 10 + row * 21, line, 15.500, colour="soft")
        d.arrow((620, y + 33), (690, y + 33), tone="red", dashed=True)
        d.card(692, y, 468, 66, refusal, "", "stop", "red", tsize=16)
        if index < 6:
            d.arrow((60, y + 66), (60, y + 79), tone=tone)
    d.zone(40, 712, 1120, 46, "A refusal records: gate, reason, limit, in use, requested. It never fixes a name for you.", "red")
    return d


def keys() -> Drawing:
    d = Drawing(690, "Keys and certificates", "Power only gets narrower, and it always runs out.",
                "Your ring signs an entry. The entry receives a certificate that lasts at most 30 days. Each session receives a narrower "
                "certificate that lasts minutes and cannot be passed on. Closing the session revokes it.")
    d.zone(32, 116, 330, 250, "Off this computer", "amber")
    d.card(52, 162, 290, 116, "The ring", "Your private key. The runtime holds only the public half", "ring", "amber")
    d.text(52, 312, "Without it, no agent can be", 15, colour="soft")
    d.text(52, 333, "approved or reinstated.", 15, colour="soft")
    d.zone(396, 116, 772, 250, "On this computer", "blue")
    d.card(416, 162, 220, 134, "Runtime key", "Issues certificates. Still on this host", "key", "blue")
    d.card(666, 162, 226, 134, "Entry certificate", "One agent, its jobs. 30 days at most", "seal", "violet")
    d.card(922, 162, 226, 134, "Session certificate", "One job. Cannot be passed on", "clock", "green")
    d.arrow((342, 220), (416, 220), tone="amber", label="signs", at=(379, 210))
    d.arrow((636, 228), (666, 228), tone="blue")
    d.arrow((892, 228), (922, 228), tone="violet")
    d.text(782, 330, "Jobs, files, time and depth shrink at each step.", 15.500, colour="soft", anchor="middle")
    d.zone(32, 398, 1136, 266, "What ends a certificate", "red")
    d.card(56, 444, 260, 110, "Session closes", "Always, on success or failure", "check", "green")
    d.card(332, 444, 260, 110, "Time runs out", "Swept at the next start or open", "clock", "amber")
    d.card(608, 444, 260, 110, "You suspend", "At once. Needs no ring", "hand", "red")
    d.card(884, 444, 260, 110, "Third failure", "The agent suspends itself", "stop", "red")
    d.card(56, 576, 1088, 68, "Revoking a certificate also ends every certificate below it.", "", "chain", "red")
    return d


def team() -> Drawing:
    d = Drawing(674, "A team at work", "Purson leads a due diligence check. You wrote and signed the plan.",
                "Your ring signs a fixed plan. Purson leads. Botis checks a quotation, Asmoday checks sums, and Andromalius packages the evidence. "
                "Each worker has its own session and gates. A separate check rebuilds the team record from the ledger.")
    d.card(40, 126, 300, 108, "Your plan", "Three steps, exact files, one signature", "ring", "amber")
    d.card(430, 126, 340, 108, "20 Purson, the lead", "Signs each dispatch. Cannot lend its own power", "team", "violet")
    d.card(860, 126, 300, 108, "Team record", "Every step, hash and verdict", "doc", "green")
    d.arrow((340, 180), (430, 180), tone="amber")
    d.arrow((770, 180), (860, 180), tone="green")
    d.zone(32, 290, 1136, 228, "Three ordinary sessions, one after another. Each passes all seven gates.", "blue")
    steps = [("17 Botis", "Is the quotation in the report, word for word?", "search"), ("32 Asmoday", "Do the claimed sums add up?", "check"),
             ("72 Andromalius", "Bundle files and results with their hashes", "box")]
    for index, (name, text, icon) in enumerate(steps):
        x = 56 + index * 376
        d.card(x, 338, 336, 112, name, text, icon, "blue")
        d.pill(x + 14, 464, 150, "verified", "green")
        if index:
            d.arrow((x - 40, 394), (x, 394), tone="green")
    for x in (224, 600, 976):
        d.arrow((600, 234), (600, 262), (x, 262), (x, 290), tone="violet")
    d.card(40, 542, 360, 106, "If a check fails", "The result is quarantined. Steps that wait for it never start", "stop", "red")
    d.card(420, 542, 360, 106, "If a step is a draft", "The team waits until you sign that exact text", "pen", "amber")
    d.card(800, 542, 360, 106, "At the end", "The team is never better than its weakest step", "eye", "green")
    return d


def supervision() -> Drawing:
    d = Drawing(680, "Supervision", "The agent that did the work never judges it.",
                "An agent's output goes to separate checking code. If it recomputes and agrees, the result is verified. If only a person can judge, "
                "it is escalated. If it disagrees, the output is encrypted and quarantined. Three failures suspend the agent.")
    d.card(40, 250, 230, 108, "Agent", "Does the job on named files", "gear", "blue")
    d.card(340, 250, 262, 108, "Separate check", "Same files, different method", "eye", "violet")
    d.arrow((270, 304), (340, 304), tone="blue", label="output", at=(305, 292))
    d.card(740, 126, 420, 92, "Verified", "Recomputed and equal. Moves on", "check", "green")
    d.card(740, 258, 420, 92, "Escalated", "Only you can judge. Every draft lands here", "person", "amber")
    d.card(740, 390, 420, 92, "Quarantined", "Encrypted. Memory search never sees it", "lock", "red")
    d.arrow((672, 298), (672, 172), (740, 172), tone="green")
    d.arrow((678, 304), (740, 304), tone="amber")
    d.arrow((672, 310), (672, 436), (740, 436), tone="red")
    d.add('<path class="line" d="M602 304H672" stroke="{violet}" stroke-width="2.200"/><circle cx="672" cy="304" r="7" fill="{violet}"/>', "arrow")
    d.zone(32, 514, 1136, 142, "Failures tighten the agent's limits by themselves", "red")
    for index, (name, text) in enumerate((("First", "Limits halved"), ("Second", "One session only"), ("Third", "Suspended"), ("Only your ring", "Restores the agent"))):
        x = 52 + index * 278
        d.card(x, 556, 262, 82, name, text, "ring" if index == 3 else "stop", "amber" if index == 3 else "red")
        if index:
            d.arrow((x - 16, 597), (x, 597), tone="red")
    return d


def ledger() -> Drawing:
    d = Drawing(700, "Ledger and anchors", "Change one old event and every later hash stops matching.",
                "Each ledger event contains the hash of the one before it. Signed anchors copy the latest hash to a separate store. Verification "
                "compares the two and reports a mismatch if history was edited or rolled back.")
    d.zone(32, 116, 1136, 190, "Chrono-Scribe ledger", "green")
    for index, name in enumerate(("Request", "Key issued", "Result", "Key revoked")):
        x = 56 + index * 280
        d.card(x, 160, 250, 124, name, "own hash\nhash of the one before", "chain", "green", tsize=17)
        if index:
            d.arrow((x, 222), (x - 30, 222), tone="green")
    d.zone(32, 372, 640, 172, "Anchor store, meant to live on another computer", "blue")
    d.card(56, 416, 284, 108, "Anchor 1", "Signed hash of the latest event", "seal", "blue")
    d.card(364, 416, 284, 108, "Anchor 2", "Also signs anchor 1", "seal", "blue")
    d.arrow((364, 470), (340, 470), tone="blue")
    d.arrow((465, 306), (465, 372), tone="blue", label="hashes only, no content", at=(478, 345), anchor="start")
    d.card(708, 372, 460, 80, "Match", "VERIFIED-TO-ANCHOR", "check", "green")
    d.card(708, 464, 460, 80, "Edited or rolled back", "ANCHOR MISMATCH. No new anchor is sealed", "stop", "red")
    d.arrow((672, 412), (708, 412), tone="green")
    d.arrow((672, 504), (708, 504), tone="red")
    d.card(32, 574, 1136, 100, "What this does not do", "It shows tampering, it does not prevent it. The signing key is still on the same computer as the ledger, "
           "and moving it to a separate key service is still to do.", "eye", "amber")
    return d


TABLES = {
    "agent_certificates": ("cert_id", "issuer_cert_id", "not_after", "revoked_at"),
    "agent_registry_entries": ("entry_id, revision", "entry_hash", "status, failures", "cert_id"),
    "agent_sessions": ("session_id", "entry_id", "state, verdict", "child_cert_id", "parent_session_id"),
    "session_approvals": ("session_id, kind", "digest", "signature_b64"),
    "session_quarantine": ("session_id", "ciphertext", "reasons_json"),
    "ledger": ("seq", "session_id", "event_type", "previous_hash", "event_hash"),
}
CORE_TABLES = ("state", "state_history", "snapshots", "episodes", "episode_token_index", "crystals", "lineage", "ledger_checkpoints",
               "capabilities", "bridge_contracts", "research_records", "schema_migrations")


def data_model() -> Drawing:
    d = Drawing(850, "Data model", "One SQLite file. Schema 6 adds the four violet tables.",
                "The four new tables are registry entries, sessions, approvals and quarantine. They link to agent certificates and to the ledger. "
                "Twelve older tables are listed below. Main columns only.")

    def table(x, y, w, name, tone):
        columns = TABLES[name]
        height = 48 + len(columns) * 23 + 8
        svg = (f'<rect x="{x}" y="{y}" width="{w}" height="{height}" rx="11" fill="{{card}}" stroke="{{{tone}}}" stroke-width="1.700"/>'
               f'<path d="M{x} {y + 40}H{x + w}" stroke="{{{tone}}}" stroke-width="1.200"/>'
               f'<text x="{x + 16}" y="{y + 27}" font-size="17" font-weight="650" fill="{{{tone}}}">{name}</text>')
        for row, column in enumerate(columns):
            svg += f'<text x="{x + 16}" y="{y + 63 + row * 23}" font-size="15" fill="{{soft}}">{column}</text>'
        d.add(svg)

    table(40, 128, 290, "agent_registry_entries", "violet")
    table(40, 370, 290, "agent_certificates", "blue")
    table(456, 226, 290, "agent_sessions", "violet")
    table(870, 128, 290, "session_approvals", "violet")
    table(870, 290, 290, "session_quarantine", "violet")
    table(870, 452, 290, "ledger", "green")
    d.arrow((330, 190), (394, 190), (394, 280), (456, 280), tone="violet", label="entry_id", at=(402, 184), anchor="start")
    d.arrow((185, 276), (185, 370), tone="blue", label="cert_id", at=(196, 328), anchor="start")
    d.arrow((456, 360), (394, 360), (394, 430), (330, 430), tone="blue", label="child_cert_id", at=(402, 425), anchor="start")
    d.arrow((870, 190), (808, 190), (808, 280), (746, 280), tone="violet")
    d.arrow((870, 360), (746, 360), tone="violet", label="session_id", at=(808, 350))
    d.arrow((870, 510), (808, 510), (808, 376), (746, 376), tone="green")
    d.arrow((560, 397), (560, 450), (640, 450), (640, 397), tone="violet", label="a team's workers", at=(600, 474))
    d.zone(40, 660, 1120, 164, "Tables from earlier versions", "grey")
    for index, name in enumerate(CORE_TABLES):
        d.pill(60 + (index % 4) * 274, 704 + (index // 4) * 38, 258, name, "grey")
    return d


def trust() -> Drawing:
    d = Drawing(698, "Trust boundaries", "What is trusted, what is not, and what never leaves.",
                "The ring stays with you. The runtime, keys and records stay on this computer. Files and model output are untrusted data. "
                "A model provider sees text only if you turn it on and sign. The process boundary is not an operating system sandbox.")
    d.zone(32, 116, 270, 400, "You hold", "amber")
    d.card(50, 162, 234, 106, "The ring", "Approves agents and requests", "ring", "amber")
    d.card(50, 284, 234, 106, "Your judgement", "On every draft", "person", "amber")
    d.zone(338, 116, 524, 400, "This computer", "blue")
    d.card(358, 162, 236, 106, "Runtime", "Trusted code, one process", "gear", "blue")
    d.card(608, 162, 236, 106, "Runtime keys", "Same host. Known gap", "key", "red")
    d.card(358, 284, 236, 106, "Agents", "Only named files and actions", "team", "violet")
    d.card(608, 284, 236, 106, "Records", "Results are encrypted", "data", "green")
    d.card(358, 406, 486, 92, "Your files", "Read as data. Text inside them cannot give orders", "doc", "amber")
    d.zone(898, 116, 270, 400, "Outside", "grey", dashed=True)
    d.card(916, 162, 234, 228, "Model provider", "Off by default. Sees your request and named files after you choose a model, consent and sign", "cloud", "grey", dashed=True)
    d.card(916, 406, 234, 92, "Anchor store", "Hashes only", "seal", "blue")
    d.arrow((302, 215), (338, 215), tone="amber")
    d.arrow((862, 330), (898, 330), tone="grey", dashed=True)
    d.arrow((862, 452), (898, 452), tone="blue")
    d.card(32, 546, 556, 126, "What the agent boundary stops", "Wrong files, wrong actions, late work, borrowed certificates, changed requests and results "
           "that a second method cannot repeat.", "shield", "green")
    d.card(612, 546, 556, 126, "What it cannot stop", "Hostile code already running inside the same process. A stolen ring. A sentence that is fluent and false. "
           "An operating system sandbox is still to do.", "stop", "red")
    return d


def delivery() -> Drawing:
    modules = len([path for path in (ROOT / "loom_verath").glob("*.py") if not path.name.startswith("__")])
    d = Drawing(720, "Build and deployment", "What exists today, and what is only proposed.",
                f"The package has {modules} modules and one dependency. GitHub tests each change on three Python versions, then builds a wheel. "
                "The reference stage exists. The pilot, controlled production and CHORUS stages are proposed or research only.")
    d.zone(32, 116, 1136, 226, "Today", "green")
    stages = [("Source", f"{modules} modules, one dependency", "doc"), ("Tests", "Standard library, no network", "check"),
              ("GitHub checks", "Python 3.11, 3.12 and 3.13", "gear"), ("Wheel", "Code and catalogue, no media", "box")]
    for index, (name, text, icon) in enumerate(stages):
        x = 54 + index * 279
        d.card(x, 164, 254, 106, name, text, icon, "green")
        if index:
            d.arrow((x - 25, 217), (x, 217), tone="green")
    d.text(54, 314, "Publishing to PyPI happens only when the owner makes a release.", 15.500, colour="soft")
    d.zone(32, 372, 1136, 226, "Where it could go", "grey", dashed=True)
    future = [("Reference", "One process, SQLite", "TESTED", "green", False), ("Pilot", "Separate policy service", "PROPOSED", "grey", True),
              ("Production", "Key service, isolation", "PROPOSED", "grey", True), ("CHORUS", "Many agents, message bus", "RESEARCH", "violet", True)]
    for index, (name, text, label, tone, dashed) in enumerate(future):
        x = 54 + index * 279
        d.card(x, 420, 254, 106, name, text, "data" if index == 0 else "cloud" if index < 3 else "team", tone, dashed=dashed)
        d.pill(x + 62, 542, 130, label, tone, dashed=dashed)
        if index:
            d.arrow((x - 25, 473), (x, 473), tone="grey", dashed=True)
    d.card(32, 624, 1136, 74, "Dashed means not built, or not ready to rely on.", "", "eye", "amber")
    return d


DIAGRAMS = {
    "01-whole-system": whole_system, "02-agent-layer": agent_layer, "03-the-72-agents": all_agents, "04-life-of-a-session": session_life,
    "05-seven-gates": seven_gates, "06-keys-and-certificates": keys, "07-a-team-at-work": team, "08-supervision": supervision,
    "09-ledger-and-anchors": ledger, "10-data-model": data_model, "11-trust-boundaries": trust, "12-build-and-deployment": delivery,
}


def gallery(drawings: dict[str, Drawing]) -> str:
    lines = ["# Architecture diagrams", "", "Made by `python docs/diagrams/build.py` from the code and the agent catalogue. "
             "Do not edit the SVG files by hand: a test compares them with the code. Dashed shapes are optional, proposed or research only.", ""]
    for name, drawing in drawings.items():
        lines += [f"## {int(name[:2])}. {drawing.title}", "", picture(name, drawing), "", drawing.description, ""]
    return "\n".join(lines)


def picture(name: str, drawing: Drawing, folder: str = "") -> str:
    return (f'<picture><source media="(prefers-color-scheme: dark)" srcset="{folder}{name}-dark.svg">'
            f'<img alt="{escape(drawing.title)}. {escape(drawing.description)}" src="{folder}{name}-light.svg"></picture>')


def build() -> dict[str, str]:
    drawings = {name: make() for name, make in DIAGRAMS.items()}
    files = {f"{name}-{theme}.svg": drawing.render(theme) for name, drawing in drawings.items() for theme in THEMES}
    return {**files, "README.md": gallery(drawings)}


def main() -> int:
    files = build()
    if "--check" in sys.argv[1:]:
        stale = [name for name, text in files.items() if not (HERE / name).exists() or (HERE / name).read_text(encoding="utf-8") != text]
        print("Out of date: " + ", ".join(stale) if stale else "Diagrams are up to date.")
        return 1 if stale else 0
    for name, text in files.items():
        (HERE / name).write_text(text, encoding="utf-8", newline="\n")
    print(f"Wrote {len(files)} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
