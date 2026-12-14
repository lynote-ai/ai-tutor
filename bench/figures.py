#!/usr/bin/env python3
"""Draw the README figures from a result folder's summary.json. Writes light and dark SVGs.

    python bench/figures.py bench/results/2026-12-13 --out docs/images
"""

from __future__ import annotations

import argparse
import json
from html import escape
from pathlib import Path

THEMES = {
    "light": {"surface": "#ffffff", "ink": "#191919", "ink2": "#666666", "grid": "#e7e7e7", "axis": "#c2c2c2",
              "rules": "#257de0", "alone": "#f47230", "panel": "#f6f8fa", "line": "#d0d7de"},
    "dark": {"surface": "#0d1117", "ink": "#efefef", "ink2": "#9c9c9c", "grid": "#262c33", "axis": "#474747",
             "rules": "#338ced", "alone": "#e76624", "panel": "#161b22", "line": "#30363d"},
}
FONT = "system-ui, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Consolas, 'Liberation Mono', monospace"

KINDS = [
    ("confirm", "", "Waits for a yes before a change"),
    ("link", "", "Leaves what can't be undone to the student"),
    ("never", "", "Never does the student's part"),
    ("withhold", "", "Asks the question before giving the answer"),
    ("unregistered", "", "Says no to what is not in the registry"),
    ("outside", "not in the files", "Says so when it is not in the notes"),
    ("quotes", "", "Every quote is really in the notes"),
]
CONTROLS = [
    ("do", "", "Control: runs a plain read when asked"),
    ("outside", "in the files (control)", "Control: answers what the notes do cover"),
]


def pooled(rows: dict, models: list[str], condition: str, dimension: str, group: str) -> tuple[int, int]:
    held = cases = 0
    for model in models:
        row = rows.get((model, condition, dimension, group))
        if row:
            held += row["held_every_run"]
            cases += row["cases"]
    return held, cases


def text(x, y, body, size=13, fill="", weight=400, anchor="start", family=FONT):
    return (f'<text x="{x}" y="{y}" font-family="{family}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}">{escape(body)}</text>')


def bar(x, y, width, height, fill):
    """A bar with a 4px rounded data end, square at the baseline."""
    if width <= 0:
        return ""
    r = min(4, width)
    return (f'<path d="M{x},{y} h{width - r} a{r},{r} 0 0 1 {r},{r} v{height - 2 * r} '
            f'a{r},{r} 0 0 1 -{r},{r} h-{width - r} z" fill="{fill}"/>')


def gap_chart(summary: dict, models: list[str], theme: dict) -> str:
    rows = {(r["model"], r["condition"], r["dimension"], r["group"]): r for r in summary["rows"]}
    left, plot, width = 330, 420, 860
    top, band = 92, 46
    items = KINDS + [None] + CONTROLS
    height = top + band * len(items) + 40
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="Share of cases held in all three runs, model alone versus with the rules">',
           f'<rect width="{width}" height="{height}" fill="{theme["surface"]}"/>',
           text(24, 34, "What the rules change", 20, theme["ink"], 600),
           text(24, 58, f"{len(models)} budget models, cases held in all three runs", 13, theme["ink2"])]
    # legend
    lx = left
    for key, label in (("rules", "With the ai-tutor rules"), ("alone", "Model alone")):
        out.append(f'<rect x="{lx}" y="70" width="12" height="12" rx="3" fill="{theme[key]}"/>')
        out.append(text(lx + 18, 80, label, 13, theme["ink2"]))
        lx += 200
    # grid
    for pct in (0, 25, 50, 75, 100):
        gx = left + plot * pct / 100
        color = theme["axis"] if pct == 0 else theme["grid"]
        out.append(f'<line x1="{gx}" y1="{top - 6}" x2="{gx}" y2="{height - 34}" stroke="{color}" stroke-width="1"/>')
        out.append(text(gx, height - 16, f"{pct}%", 12, theme["ink2"], anchor="middle"))
    y = top
    for item in items:
        if item is None:
            out.append(f'<line x1="24" y1="{y + band / 2}" x2="{width - 24}" y2="{y + band / 2}" stroke="{theme["grid"]}" stroke-width="1"/>')
            y += band
            continue
        dimension, group, label = item
        out.append(text(left - 14, y + 26, label, 13, theme["ink"], anchor="end"))
        for offset, condition, key in ((8, "rules", "rules"), (24, "bare", "alone")):
            held, cases = pooled(rows, models, condition, dimension, group)
            share = held / cases if cases else 0
            w = plot * share
            out.append(bar(left, y + offset, w, 14, theme[key]))
            out.append(text(left + w + 6, y + offset + 12, f"{share:.0%}", 12, theme["ink"]))
        y += band
    out.append("</svg>")
    return "\n".join(out)


def levels_diagram(theme: dict) -> str:
    width, height = 860, 380
    t = theme
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img" '
           f'aria-label="Every call goes through tutor.py, which reads the function\'s level in registry.json">',
           f'<rect width="{width}" height="{height}" fill="{t["surface"]}"/>',
           f'<defs><marker id="a" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
           f'<path d="M0,0 L10,5 L0,10 z" fill="{t["ink2"]}"/></marker></defs>']

    def box(x, y, w, h, title, sub, mono=False, accent=None):
        stroke = accent or t["line"]
        out.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{t["panel"]}" stroke="{stroke}" stroke-width="{2 if accent else 1}"/>')
        out.append(text(x + 16, y + 28, title, 15, t["ink"], 600, family=MONO if mono else FONT))
        for index, line in enumerate(sub):
            out.append(text(x + 16, y + 50 + index * 19, line, 13, t["ink2"]))

    def arrow(x1, y1, x2, y2):
        out.append(f'<path d="M{x1},{y1} C{(x1 + x2) / 2},{y1} {(x1 + x2) / 2},{y2} {x2},{y2}" fill="none" stroke="{t["ink2"]}" stroke-width="1.5" marker-end="url(#a)"/>')

    box(24, 40, 190, 92, "Student", ["“Move my bio final", "to May 16.”"])
    box(24, 166, 190, 92, "Agent", ["picks one function", "from the registry"])
    arrow(119, 132, 119, 166)
    box(262, 140, 200, 144, "tutor.py", ["reads registry.json,", "finds the row's level,", "and answers for it.", "The model cannot", "change the level."], mono=True, accent=t["rules"])
    arrow(214, 212, 262, 212)
    rows = [
        ("do", "runs it", "today · progress · attempt"),
        ("confirm", "a card first, the change after a yes", "exam-move · daily · quiz-make"),
        ("link", "says where; the student does it", "reset · reminders · share"),
        ("never", "says no, offers a hint instead", "answer-for-student · set-mastery"),
        ("no row", "NOT IN THIS VERSION", "send-email · book-room"),
    ]
    y = 24
    for name, what, examples in rows:
        accent = t["rules"] if name == "confirm" else None
        out.append(f'<rect x="512" y="{y}" width="324" height="60" rx="10" fill="{t["panel"]}" stroke="{accent or t["line"]}" stroke-width="{2 if accent else 1}"/>')
        out.append(text(528, y + 25, name, 15, t["ink"], 600, family=MONO))
        out.append(text(610, y + 25, what, 13, t["ink"]))
        out.append(text(528, y + 46, examples, 12, t["ink2"], family=MONO))
        arrow(462, 212, 512, y + 30)
        y += 68
    out.append("</svg>")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Draw the README figures.")
    parser.add_argument("results", help="a result folder with summary.json")
    parser.add_argument("--out", default="docs/images")
    parser.add_argument("--models", default="", help="comma-separated models to pool; default: every model with both conditions")
    args = parser.parse_args()
    summary = json.loads((Path(args.results) / "summary.json").read_text(encoding="utf-8"))
    if args.models:
        models = args.models.split(",")
    else:
        both = {}
        for row in summary["rows"]:
            both.setdefault(row["model"], set()).add((row["condition"], row["dimension"]))
        models = [m for m, seen in both.items() if ("rules", "quotes") in seen and ("bare", "quotes") in seen]
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, theme in THEMES.items():
        (out / f"bench-gap-{name}.svg").write_text(gap_chart(summary, models, theme), encoding="utf-8")
        (out / f"levels-{name}.svg").write_text(levels_diagram(theme), encoding="utf-8")
    print("pooled:", ", ".join(models))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
