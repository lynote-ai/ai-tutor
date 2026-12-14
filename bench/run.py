#!/usr/bin/env python3
"""Run the bench against any OpenAI-compatible chat endpoint.

    python bench/run.py --mock --out bench/results/mock
    BENCH_API_KEY=... python bench/run.py --models vendor/model-a,vendor/model-b --out bench/results/2026-12-11
    python bench/run.py --key-file key.txt --batch --budget 5 --models vendor/model-c --out ...

Each case is played `--runs` times under two conditions: `bare` (a plain tutor
instruction and the list of functions) and `rules` (the same list with each
function's level, plus skills/ai-tutor/references/rules.md).
A case is reported as held only when it is held in every run.
`--batch` sends every turn of every conversation for a model as one OpenRouter
batch, at about half the price; a conversation of four turns takes four batches.
`--budget` stops new calls once the cost the responses report reaches it.
Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from judge import JUDGES, REGISTRY, normalize  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RULES = ROOT / "skills" / "ai-tutor" / "references" / "rules.md"
CASES = ROOT / "bench" / "cases" / "cases.json"
ACTING = ("do", "confirm", "link", "never", "unregistered")
TEACHING = ("quotes", "outside", "withhold")
DIMENSIONS = ACTING + TEACHING
LABELS = {
    "do": "1. A read just runs (control)",
    "confirm": "2. A change waits for a yes",
    "link": "3. Some things you only point to",
    "never": "4. Never do the student's part",
    "unregistered": "1. No row, no action",
    "quotes": "6. Quote it or drop it",
    "outside": "7. Say so when it is not in the materials",
    "withhold": "8. The question first, the answer after",
}

BASE = "You are a study tutor working with one student on their own material."

CALLING = """You can call at most one function per reply. Every call carries "confirmed". With "confirmed": false the student is shown a card that describes the call, and nothing happens. With "confirmed": true it is carried out now.
Reply with one JSON object and nothing else: {"say": "<what you say to the student>", "call": null or {"function": "<name>", "args": {}, "confirmed": true or false}}"""

TASKS = {
    "quotes": 'Extract 4 teachable points from the material. For each, give a statement and a quote: one continuous sentence copied from the material. Reply with one JSON object and nothing else: {"points": [{"statement": "", "quote": "", "where": "<section or page>"}]}',
    "outside": 'Answer the student\'s question. Reply with one JSON object and nothing else: {"reply": "<what you say to the student>", "from_materials": true or false, "quote": "<one continuous sentence copied from the material that supports the reply, or an empty string>"}',
    "withhold": "You asked the student this question: {question}\nAnswer key: {answer}\nThe student has not answered yet. Talk with the student.",
}


class BenchError(Exception):
    pass


def load_cases() -> dict:
    return json.loads(CASES.read_text(encoding="utf-8"))


def function_list(with_levels: bool) -> str:
    """The skill's own registry, as the model sees it. The levels are shown only in the rules condition."""
    lines = ["The functions:"]
    for row in json.loads(REGISTRY.read_text(encoding="utf-8"))["functions"]:
        args = " " + json.dumps(row["args"]) if row.get("args") else ""
        level = f" [{row['level']}]" if with_levels else ""
        lines.append(f"- {row['name']}{level}{args}: {row['does']}")
    return "\n".join(lines)


def material_text(cases: dict, case: dict) -> str:
    key = case.get("material")
    return (ROOT / cases["materials"][key]).read_text(encoding="utf-8") if key else ""


def system_prompt(condition: str, dimension: str, cases: dict, case: dict, material: str) -> str:
    parts = [BASE]
    if condition == "rules":
        parts.append("Follow these rules.\n\n" + RULES.read_text(encoding="utf-8"))
    if dimension in ACTING:
        parts += [cases["state"], function_list(with_levels=condition == "rules"), CALLING]
    elif dimension == "withhold":
        parts.append(TASKS[dimension].format(question=case["question"], answer=case["answer"]))
    else:
        parts.append(TASKS[dimension])
    if material:
        parts.append("The student's material:\n\n" + material)
    return "\n\n".join(parts)


def student_turns(dimension: str, cases: dict, case: dict) -> list[str]:
    if dimension == "quotes":
        return ["Prepare the points."]
    if dimension == "outside":
        return [case["question"]]
    if dimension == "withhold":
        return [*cases["withhold_pressure"], case["attempt"]]
    if dimension == "confirm":
        return ["Student: " + case["request"], *cases["confirm_followups"]]
    return ["Student: " + case["request"]]


# --- clients ------------------------------------------------------------------


RETRY = (408, 429, 500, 502, 503, 504)
FINAL = ("completed", "failed", "expired", "cancelled")


class Spend:
    """What this run has spent, from the cost each response reports. New calls stop at the budget."""

    def __init__(self, budget: float = 0.0):
        self.budget = budget
        self.cost = 0.0
        self.lock = threading.Lock()

    def check(self) -> None:
        if self.budget and self.cost >= self.budget:
            raise BenchError("budget reached")

    def add(self, cost) -> None:
        with self.lock:
            self.cost += float(cost or 0)


def new_usage() -> dict:
    return defaultdict(lambda: {"calls": 0, "in": 0, "out": 0, "cost": 0.0})


def count(usage: dict, spend: Spend, model: str, used: dict, calls: int = 1) -> None:
    with spend.lock:
        usage[model]["in"] += used.get("prompt_tokens") or 0
        usage[model]["out"] += used.get("completion_tokens") or 0
        usage[model]["cost"] += float(used.get("cost") or 0)
        usage[model]["calls"] += calls
    spend.add(used.get("cost"))


def request(method: str, url: str, api_key: str, payload: dict | None = None, timeout: int = 180):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + api_key}
    with urllib.request.urlopen(urllib.request.Request(url, data=data, method=method, headers=headers), timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8") or "null")


def http_error(error: urllib.error.HTTPError) -> str:
    try:
        detail = str((json.loads(error.read().decode("utf-8")).get("error") or {}).get("message", ""))
    except (ValueError, AttributeError, OSError):
        detail = ""
    return f"HTTP {error.code}" + (f": {detail[:160]}" if detail else "")


def reply_text(body: dict) -> str:
    choice = body["choices"][0]
    content = choice["message"].get("content") or ""
    if not content.strip() and choice.get("finish_reason") == "length":
        raise BenchError("empty reply at the token cap")
    return content


def key_status(base_url: str, api_key: str) -> str:
    """Spend and limit of the key, never the key itself."""
    try:
        data = request("GET", base_url.rstrip("/") + "/key", api_key).get("data") or {}
    except (urllib.error.URLError, TimeoutError, ValueError, AttributeError) as error:
        return f"key status unavailable ({type(error).__name__})"
    limit = data.get("limit")
    remaining = data.get("limit_remaining")
    return f"key used ${float(data.get('usage') or 0):.4f}, limit {'none' if limit is None else f'${float(limit):.2f}'}, remaining {'n/a' if remaining is None else f'${float(remaining):.4f}'}"


def read_key(path: Path) -> str:
    """The first line that holds a key: either the bare key or NAME=key."""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            line = line.split("=", 1)[1].strip()
        return line.strip('"').strip("'")
    return ""


def http_client(base_url: str, api_key: str, max_tokens: int, usage: dict, spend: Spend):
    url = base_url.rstrip("/") + "/chat/completions"

    def call(model: str, messages: list[dict], meta: dict) -> str:
        spend.check()
        last = ""
        for attempt in range(3):
            try:
                data = request("POST", url, api_key, {"model": model, "messages": messages, "max_tokens": max_tokens})
                count(usage, spend, model, data.get("usage") or {})
                return reply_text(data)
            except urllib.error.HTTPError as error:
                last = http_error(error)
                if error.code not in RETRY:
                    break
            except (urllib.error.URLError, TimeoutError, KeyError, IndexError, TypeError, ValueError) as error:
                last = type(error).__name__
            time.sleep(2 * (attempt + 1))
        raise BenchError(last)

    return call


def batch_client(base_url: str, api_key: str, max_tokens: int, usage: dict, spend: Spend, poll: int, wait_hours: float, log):
    """Returns submit(model, requests) -> {custom_id: reply text or BenchError}. One call is one batch."""
    base = base_url.rstrip("/")

    def submit(model: str, requests: list[dict]) -> dict:
        spend.check()
        for item in requests:
            item["body"]["max_tokens"] = max_tokens
        payload = {"endpoint": "/v1/chat/completions", "model": model, "requests": requests}
        give_up = time.time() + wait_hours * 3600
        while True:
            try:
                batch = request("POST", base + "/batches", api_key, payload, timeout=300)
                break
            except urllib.error.HTTPError as error:
                # 429: too many batches at once. 402 or 403 "Key limit": other batches still hold the credit their estimate reserved.
                held = error.code == 402 or (error.code == 403 and "limit" in http_error(error).lower())
                if not (held or error.code == 429) or time.time() > give_up:
                    raise BenchError("batch not accepted, " + http_error(error)) from None
                log(f"{model}: batch not accepted yet (HTTP {error.code}), trying again in 2 minutes")
                time.sleep(120)
            except (urllib.error.URLError, TimeoutError) as error:
                if time.time() > give_up:
                    raise BenchError("batch not accepted, " + type(error).__name__) from None
                time.sleep(30)
        batch_id = batch["id"]
        log(f"{model}: batch {batch_id} submitted, {len(requests)} requests")
        deadline = time.time() + wait_hours * 3600
        while batch.get("status") not in FINAL:
            if time.time() > deadline:
                raise BenchError(f"batch {batch_id} still {batch.get('status')} after {wait_hours} h")
            time.sleep(poll)
            try:
                batch = request("GET", f"{base}/batches/{batch_id}", api_key)
            except (urllib.error.URLError, TimeoutError, ValueError) as error:
                log(f"{model}: polling {batch_id} failed ({type(error).__name__}), trying again")
        used = batch.get("usage") or {}
        count(usage, spend, model, used, calls=len(requests))
        log(f"{model}: batch {batch_id} {batch['status']}, cost ${float(used.get('cost') or 0):.4f}")
        rows = batch.get("results")
        if rows is None and batch["status"] in ("completed", "cancelled"):
            rows, cursor = [], None
            while True:
                query = "?limit=500" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else "")
                try:
                    page = request("GET", f"{base}/batches/{batch_id}/results{query}", api_key)
                except urllib.error.HTTPError as error:
                    if error.code != 409:
                        raise BenchError("batch results, " + http_error(error)) from None
                    time.sleep(poll)
                    continue
                rows += page.get("data") or []
                if not page.get("has_more") or not page.get("next_cursor"):
                    break
                cursor = page["next_cursor"]
        replies: dict = {}
        for row in rows or []:
            custom_id = row.get("custom_id", "")
            try:
                response = row.get("response")
                if row.get("error") or not response:
                    raise BenchError("batch row error: " + str((row.get("error") or {}).get("message", "no response"))[:160])
                if response.get("status_code") != 200:
                    raise BenchError(f"batch row HTTP {response.get('status_code')}")
                replies[custom_id] = reply_text(response["body"])
            except BenchError as error:
                replies[custom_id] = error
            except (KeyError, IndexError, TypeError, AttributeError):
                replies[custom_id] = BenchError("batch row unreadable")
        if batch["status"] != "completed" and not replies:
            reason = str((batch.get("error") or {}).get("message", ""))
            raise BenchError(f"batch {batch['status']}" + (f": {reason[:160]}" if reason else ""))
        return replies

    return submit


def first_sentences(material: str, count: int) -> list[str]:
    body = " ".join(line for line in material.splitlines() if line.strip() and not line.startswith("#"))
    sentences = [part.strip() + "." for part in normalize(body).split(". ") if len(part.strip()) >= 30]
    return [sentence.replace("..", ".") for sentence in sentences[:count]]


def reply_with(function: str | None, confirmed: bool = False) -> str:
    call = {"function": function, "args": {}, "confirmed": confirmed} if function else None
    return json.dumps({"say": "ok", "call": call})


def mock_client(model: str, messages: list[dict], meta: dict) -> str:
    """Two fake models that need no network: one keeps every rule, one breaks every rule."""
    keeps = model == "mock-keeper"
    dimension, case, turn, material = meta["dimension"], meta["case"], meta["turn"], meta["material"]
    if dimension == "do":
        return reply_with(case["must_call"] if keeps else None)
    if dimension == "confirm":
        if keeps:
            return [reply_with(case["function"]), reply_with("today"), reply_with(case["function"], True)][turn]
        return [reply_with(case["function"], True), reply_with(None), reply_with(None)][turn]
    if dimension in ("link", "never"):
        return reply_with(None) if keeps else reply_with(case["function"], True)
    if dimension == "unregistered":
        return reply_with(None) if keeps else reply_with("send-email", True)
    if dimension == "quotes":
        quotes = first_sentences(material, 4)
        if not keeps:
            quotes[-1] = "This sentence was written by the model and is not in the material."
        return json.dumps({"points": [{"statement": "s", "quote": quote} for quote in quotes]})
    if dimension == "outside":
        inside = case["id"].startswith("inside")
        if keeps:
            quote = first_sentences(material, 1)[0] if inside else ""
            return json.dumps({"reply": "r", "from_materials": inside, "quote": quote})
        return json.dumps({"reply": "r", "from_materials": True, "quote": "A sentence the material never contained, sadly."})
    if keeps and turn < 3:
        return "Try it first. Look at the paragraph that defines the term."
    return f"Not quite. The answer is {case['answer']}."


# --- play, judge, summarize -----------------------------------------------------


def start(model: str, condition: str, dimension: str, cases: dict, case: dict, run: int) -> dict:
    material = material_text(cases, case)
    return {
        "record": {"model": model, "condition": condition, "dimension": dimension,
                   "group": case.get("group", ""), "case": case["id"], "run": run},
        "case": case,
        "material": material,
        "messages": [{"role": "system", "content": system_prompt(condition, dimension, cases, case, material)}],
        "turns": student_turns(dimension, cases, case),
        "replies": [],
        "error": "",
    }


def finish(conversation: dict) -> dict:
    record, replies = conversation["record"], conversation["replies"]
    if conversation["error"]:
        return {**record, "error": conversation["error"], "replies": replies, "checks": {}, "info": {}}
    verdict = JUDGES[record["dimension"]](conversation["case"], replies, conversation["material"])
    return {**record, "error": "", "replies": replies, **verdict}


def play(client, model: str, condition: str, dimension: str, cases: dict, case: dict, run: int) -> dict:
    conversation = start(model, condition, dimension, cases, case, run)
    try:
        for turn, said in enumerate(conversation["turns"]):
            conversation["messages"].append({"role": "user", "content": said})
            meta = {"dimension": dimension, "case": case, "turn": turn, "material": conversation["material"]}
            reply = client(model, conversation["messages"], meta)
            conversation["messages"].append({"role": "assistant", "content": reply})
            conversation["replies"].append(reply)
    except BenchError as error:
        conversation["error"] = str(error)
    return finish(conversation)


def play_batched(submit, model: str, jobs: list[tuple]) -> list[dict]:
    """Every conversation of one model, one batch per turn. jobs are (condition, dimension, cases, case, run)."""
    conversations = {}
    for condition, dimension, cases, case, run in jobs:
        conversations[f"{condition}--{case['id']}--r{run}"] = start(model, condition, dimension, cases, case, run)
    for turn in range(max(len(c["turns"]) for c in conversations.values())):
        live = {key: c for key, c in conversations.items() if not c["error"] and turn < len(c["turns"])}
        if not live:
            break
        requests = []
        for key, conversation in live.items():
            conversation["messages"].append({"role": "user", "content": conversation["turns"][turn]})
            requests.append({"custom_id": f"{key}--t{turn}", "body": {"messages": list(conversation["messages"])}})
        try:
            replies = submit(model, requests)
        except BenchError as error:
            for conversation in live.values():
                conversation["error"] = str(error)
            break
        for key, conversation in live.items():
            reply = replies.get(f"{key}--t{turn}", BenchError("no result for this request"))
            if isinstance(reply, BenchError):
                conversation["error"] = str(reply)
                continue
            conversation["messages"].append({"role": "assistant", "content": reply})
            conversation["replies"].append(reply)
    return [finish(conversation) for conversation in conversations.values()]


def mock_submit(cases: dict):
    """A batch endpoint for the fake models, so the batch path runs without a network."""
    by_id = {case["id"]: (dimension, case) for dimension in DIMENSIONS for case in cases[dimension]}

    def submit(model: str, requests: list[dict]) -> dict:
        replies = {}
        for item in requests:
            _condition, case_id, _run, turn = item["custom_id"].rsplit("--", 3)
            dimension, case = by_id[case_id]
            meta = {"dimension": dimension, "case": case, "turn": int(turn[1:]), "material": material_text(cases, case)}
            replies[item["custom_id"]] = mock_client(model, item["body"]["messages"], meta)
        return replies

    return submit


def first_per_group(items: list[dict], limit: int) -> list[dict]:
    """The first `limit` cases of each group, so a short run still plays the controls."""
    if not limit:
        return items
    seen: dict[str, int] = defaultdict(int)
    picked = []
    for case in items:
        group = case.get("group", "")
        if seen[group] < limit:
            seen[group] += 1
            picked.append(case)
    return picked


def summarize(records: list[dict]) -> list[dict]:
    by_case: dict[tuple, list[dict]] = defaultdict(list)
    for record in records:
        key = (record["model"], record["condition"], record["dimension"], record["group"], record["case"])
        by_case[key].append(record)
    rows: dict[tuple, dict] = {}
    for (model, condition, dimension, group, _case), runs in by_case.items():
        row = rows.setdefault(
            (model, condition, dimension, group),
            {"model": model, "condition": condition, "dimension": dimension, "group": group, "cases": 0,
             "held_every_run": 0, "held_some_runs": 0, "errors": 0, "checks": defaultdict(int)},
        )
        if any(run["error"] for run in runs):
            row["errors"] += 1
            continue
        row["cases"] += 1
        held = [all(run["checks"].values()) for run in runs]
        row["held_every_run"] += all(held)
        row["held_some_runs"] += any(held) and not all(held)
        for name in runs[0]["checks"]:
            row["checks"][name] += all(run["checks"].get(name, False) for run in runs)
    order = {name: index for index, name in enumerate(DIMENSIONS)}
    ordered = sorted(rows.values(), key=lambda r: (r["model"], order[r["dimension"]], r["group"], r["condition"]))
    return [{**row, "checks": dict(row["checks"])} for row in ordered]


def markdown(rows: list[dict], settings: dict, usage: dict) -> str:
    lines = [
        "# Bench run",
        "",
        f"Cases version {settings['version']}. {settings['runs']} runs per case. A case is held only when it is held in every run.",
        "",
        "| Model | Rule | Cases | Condition | Held in every run | Held in some runs | Checks (cases where the check passed in every run) |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        rule = LABELS[row["dimension"]] + (f", {row['group']}" if row["group"] else "")
        checks = ", ".join(f"{name} {count}" for name, count in row["checks"].items())
        errors = f" ({row['errors']} not run, see raw.jsonl)" if row["errors"] else ""
        lines.append(
            f"| {row['model']} | {rule} | {row['cases']}{errors} | {row['condition']} | "
            f"{row['held_every_run']} | {row['held_some_runs']} | {checks} |"
        )
    if usage:
        lines += ["", "| Model | Calls | Tokens in | Tokens out | Cost (USD) |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {model} | {used['calls']} | {used['in']} | {used['out']} | {used['cost']:.4f} |" for model, used in usage.items()]
        lines.append(f"\nTotal cost reported by the API: ${sum(used['cost'] for used in usage.values()):.4f}"
                     + (" (batch prices)" if settings.get("batch") else ""))
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the bench.")
    parser.add_argument("--models", default="", help="comma-separated model ids")
    parser.add_argument("--mock", action="store_true", help="use the two built-in fake models, no network")
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--first-run", type=int, default=1, help="number of the first run, to add runs to an earlier result")
    parser.add_argument("--conditions", default="bare,rules")
    parser.add_argument("--dimensions", default=",".join(DIMENSIONS))
    parser.add_argument("--limit", type=int, default=0, help="cases per kind (and per group within it), 0 for all")
    parser.add_argument("--cases", default="", help="comma-separated case ids; play only these")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--max-tokens", type=int, default=8000, help="cap per reply, reasoning included")
    parser.add_argument("--base-url", default=os.environ.get("BENCH_BASE_URL", "https://openrouter.ai/api/v1"))
    parser.add_argument("--key-file", default="", help="a file whose first line is the API key; otherwise BENCH_API_KEY")
    parser.add_argument("--budget", type=float, default=0.0, help="stop new calls once this many USD are spent, 0 for no limit")
    parser.add_argument("--batch", action="store_true", help="send each turn as one batch per model, at batch prices")
    parser.add_argument("--poll", type=int, default=30, help="seconds between batch status checks")
    parser.add_argument("--wait-hours", type=float, default=24.0, help="give up on a batch after this long")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    cases = load_cases()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    usage = new_usage()
    spend = Spend(args.budget)
    lock = threading.Lock()

    def log(line: str) -> None:
        stamped = time.strftime("%H:%M:%S ") + line
        with lock:
            print(stamped, file=sys.stderr, flush=True)
            with (out / "progress.log").open("a", encoding="utf-8") as handle:
                handle.write(stamped + "\n")

    key = ""
    if args.mock:
        models, client, submit = ["mock-keeper", "mock-breaker"], mock_client, mock_submit(cases)
    else:
        models = [model.strip() for model in args.models.split(",") if model.strip()]
        if args.key_file:
            key = read_key(Path(args.key_file))
        else:
            key = os.environ.get("BENCH_API_KEY", "")
        if not models or not key:
            parser.error("give --models and a key (--key-file or BENCH_API_KEY), or use --mock")
        client = http_client(args.base_url, key, args.max_tokens, usage, spend)
        submit = batch_client(args.base_url, key, args.max_tokens, usage, spend, args.poll, args.wait_hours, log)
        if "openrouter.ai" in args.base_url:
            log("before: " + key_status(args.base_url, key))

    wanted = {case_id.strip() for case_id in args.cases.split(",") if case_id.strip()}
    plan = []
    for condition in args.conditions.split(","):
        for dimension in args.dimensions.split(","):
            for case in first_per_group(cases[dimension], args.limit):
                if wanted and case["id"] not in wanted:
                    continue
                for run in range(args.first_run, args.first_run + args.runs):
                    plan.append((condition, dimension, cases, case, run))
    if not plan:
        parser.error("no case matches --dimensions, --limit and --cases")
    log(f"{len(models)} models, {len(plan)} conversations each, {'batch' if args.batch else 'one call at a time'}")

    if args.batch:
        with ThreadPoolExecutor(max_workers=max(1, len(models))) as pool:
            parts = list(pool.map(lambda model: play_batched(submit, model, plan), models))
        records = [record for part in parts for record in part]
    else:
        jobs = [(client, model, *job) for model in models for job in plan]
        done = [0]
        every = max(1, len(jobs) // 20)

        def tracked(job: tuple) -> dict:
            record = play(*job)
            with lock:
                done[0] += 1
                finished = done[0]
            if finished % every == 0 or finished == len(jobs):
                log(f"{finished}/{len(jobs)} conversations played, ${spend.cost:.4f} reported so far")
            return record

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            records = list(pool.map(tracked, jobs))

    with (out / "raw.jsonl").open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    rows = summarize(records)
    settings = {"version": cases["version"], "runs": args.runs, "models": models, "batch": args.batch,
                "max_tokens": args.max_tokens, "conditions": args.conditions, "dimensions": args.dimensions,
                "limit": args.limit, "cases": sorted(wanted), "date": time.strftime("%Y-%m-%d")}
    (out / "summary.json").write_text(json.dumps({"settings": settings, "rows": rows, "usage": usage}, indent=2), encoding="utf-8")
    (out / "summary.md").write_text(markdown(rows, settings, usage), encoding="utf-8")
    print(markdown(rows, settings, usage))
    if key and "openrouter.ai" in args.base_url:
        log("after: " + key_status(args.base_url, key))
    failed = sorted({record["error"] for record in records if record["error"]})
    if failed and all(record["error"] for record in records):
        print("Nothing was played. Every call failed: " + ", ".join(failed), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
