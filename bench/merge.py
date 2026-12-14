#!/usr/bin/env python3
"""Merge result folders into one, so replayed conversations replace the ones that could not be played.

    python bench/merge.py --out bench/results/all first-run replay-1 replay-2

A conversation is one (model, condition, case, run). A later folder replaces it
only when the earlier one was not played for a reason outside the model: an API
or network error, or the budget. An empty reply at the token cap is the model's
own outcome and is kept. Usage and cost are added up across folders.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from judge import JUDGES  # noqa: E402
from run import load_cases, markdown, material_text, new_usage, summarize  # noqa: E402

KEPT = "empty reply at the token cap"


def replaceable(record: dict) -> bool:
    return bool(record["error"]) and record["error"] != KEPT


def rejudge(records: list[dict], cases: dict) -> list[dict]:
    """Judge the stored replies again with the current judges. No model is called."""
    by_id = {case["id"]: case for dimension in JUDGES for case in cases.get(dimension, [])}
    out = []
    for record in records:
        case = by_id.get(record["case"])
        if record["error"] or case is None:
            out.append(record)
            continue
        out.append({**record, **JUDGES[record["dimension"]](case, record["replies"], material_text(cases, case))})
    return out


def merge(folders: list[Path]) -> tuple[list[dict], dict]:
    records: dict[tuple, dict] = {}
    usage = new_usage()
    for folder in folders:
        for line in (folder / "raw.jsonl").read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            key = (record["model"], record["condition"], record["dimension"], record["case"], record["run"])
            if key not in records or (replaceable(records[key]) and not replaceable(record)):
                records[key] = record
        for model, used in json.loads((folder / "summary.json").read_text(encoding="utf-8"))["usage"].items():
            for name in ("calls", "in", "out", "cost"):
                usage[model][name] += used.get(name, 0)
    return list(records.values()), usage


def main() -> int:
    parser = argparse.ArgumentParser(description="Merge bench result folders.")
    parser.add_argument("--out", required=True)
    parser.add_argument("--runs", type=int, default=3, help="the run count to state in the summary")
    parser.add_argument("--exclude", default="", help="comma-separated case ids to leave out of the count")
    parser.add_argument("--rejudge", action="store_true", help="judge the stored replies again with the current judges")
    parser.add_argument("folders", nargs="+")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    records, usage = merge([Path(folder) for folder in args.folders])
    excluded = {case_id.strip() for case_id in args.exclude.split(",") if case_id.strip()}
    records = [record for record in records if record["case"] not in excluded]
    if args.rejudge:
        records = rejudge(records, load_cases())
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "raw.jsonl").open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    rows = summarize(records)
    first = json.loads((Path(args.folders[0]) / "summary.json").read_text(encoding="utf-8")).get("settings", {})
    settings = {"version": first.get("version", load_cases()["version"]), "runs": args.runs, "merged_from": args.folders,
                "excluded": sorted(excluded), "rejudged": args.rejudge}
    (out / "summary.json").write_text(json.dumps({"settings": settings, "rows": rows, "usage": usage}, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(markdown(rows, settings, usage), encoding="utf-8")
    print(markdown(rows, settings, usage))
    return 0


if __name__ == "__main__":
    sys.exit(main())
