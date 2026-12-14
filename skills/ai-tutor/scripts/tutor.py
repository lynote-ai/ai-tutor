#!/usr/bin/env python3
"""The registry gate and the rules of the ai-tutor skill. Standard library only.

    python tutor.py [--dir <folder>/.tutor] <function> [arguments] [--confirmed]

Every function the tutor can call is a row in ../registry.json, and this script
is the only way to call one. The row's level decides what happens:

  do        it runs
  confirm   it prints a card and changes nothing, until it is run with --confirmed
  link      it says where the student can do it, and does not do it
  never     it refuses and says what to offer instead
  no row    it is not in this version

The agent talks. This script decides what the agent may do, and it counts:
whether a quote is in the file, whether an answer counts, what is Mastered,
what today's plan is.

State lives in <materials>/.tutor/:
  path.json     chapters and points, each point with a quote and its source
  student.json  exams and daily minutes
  log.jsonl     one line per event: learned, help, attempt, opener
  text/         plain text extracted from files this script cannot read
  quizzes/      quizzes made by quiz-make
  flashcards/   files written by flashcards-make
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
LEVELS = ("do", "confirm", "link", "never")

# The open rules. Change them here and nowhere else.
MIN_QUOTE = 24  # a shorter fragment (a heading, a bare number) is not evidence
MASTERED_AT = 2  # unaided correct answers on this many different days, in a row
REVIEW_GAPS = (1, 3, 7, 14)  # days until a point is due again, by current streak
MINUTES_PER_POINT = 8  # one point: its lesson and its section check
DAILY_QUESTION_CAP = 20
AWAY_DAYS = 3
COUNTING_KINDS = ("practice", "quiz")
TEXT_SUFFIXES = {".md", ".markdown", ".txt", ".csv", ".html", ".htm", ".srt", ".vtt"}


class Refused(Exception):
    """The request does not match the current state, or breaks a rule."""


def normalize(text: str) -> str:
    return " ".join((text or "").split())


def days_text(count: int) -> str:
    return "today" if count == 0 else "1 day" if count == 1 else f"{count} days"


def parse_day(raw: str) -> date:
    try:
        return date.fromisoformat(raw)
    except ValueError as exc:
        raise Refused(f"'{raw}' is not a date. Use YYYY-MM-DD.") from exc


class Store:
    def __init__(self, directory: Path, today: date, table: dict):
        self.dir = directory
        self.root = directory.parent
        self.today = today
        self.table = table

    def read_json(self, name: str, fallback):
        file = self.dir / name
        if not file.exists():
            return fallback
        return json.loads(file.read_text(encoding="utf-8"))

    def write_json(self, name: str, value) -> None:
        file = self.dir / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def path(self) -> dict:
        data = self.read_json("path.json", None)
        if not data or not data.get("chapters"):
            raise Refused("There is no path yet. Prepare the materials first.")
        return data

    def points(self) -> list[dict]:
        out = []
        for chapter in self.path()["chapters"]:
            for point in chapter.get("points", []):
                out.append({**point, "chapter_id": chapter["id"], "chapter": chapter["title"]})
        return out

    def point(self, point_id: str) -> dict:
        for point in self.points():
            if point["id"] == point_id:
                return point
        raise Refused(f"There is no point '{point_id}' in the path.")

    def student(self) -> dict:
        data = self.read_json("student.json", {})
        data.setdefault("daily_minutes", 30)
        data.setdefault("exams", [])
        return data

    def events(self) -> list[dict]:
        file = self.dir / "log.jsonl"
        if not file.exists():
            return []
        lines = file.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines if line.strip()]

    def append(self, event: dict) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with (self.dir / "log.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(event, ensure_ascii=False) + "\n")

    def source_text(self, source: str) -> str | None:
        extracted = self.dir / "text" / (source + ".txt")
        if extracted.exists():
            return extracted.read_text(encoding="utf-8", errors="replace")
        original = self.root / source
        if original.exists() and original.suffix.lower() in TEXT_SUFFIXES:
            return original.read_text(encoding="utf-8", errors="replace")
        return None


# --- the registry -------------------------------------------------------------


def load_registry(file: Path) -> dict:
    table: dict = {}
    for row in json.loads(file.read_text(encoding="utf-8"))["functions"]:
        name = row.get("name", "")
        if row.get("level") not in LEVELS:
            raise Refused(f"Registry row '{name}' needs a level: one of {', '.join(LEVELS)}.")
        if name in table:
            raise Refused(f"Registry row '{name}' appears twice.")
        table[name] = row
    return table


def card(title: str, rows: list[str]) -> str:
    body = "\n".join("  " + row for row in rows)
    return f"CONFIRM CARD. Nothing has changed yet.\n{title}\n{body}\nShow this to the student. Run again with --confirmed only after they say yes."


def show_registry(store: Store, args, go: bool) -> dict:
    heads = {
        "do": "DO. No card.",
        "confirm": "CONFIRM. Card first, the change after a yes.",
        "link": "LINK ONLY. Say where it is done. Do not do it.",
        "never": "NEVER. The student's part.",
    }
    lines = []
    for level in LEVELS:
        lines.append(heads[level])
        for row in store.table.values():
            if row["level"] != level:
                continue
            tail = f" Where: {row['where']}" if level == "link" else f" Offer instead: {row['instead']}." if level == "never" else ""
            lines.append(f"  {row['name']}: {row['does']}{tail}")
    lines.append("Anything that has no row is not in this version.")
    return {"functions": list(store.table.values()), "text": "\n".join(lines)}


def run_custom(store: Store, row: dict, rest: list[str], go: bool) -> dict:
    if not go:
        return {"changed": False, "text": card(f"Run: {row['name']}", [row["does"], "arguments: " + (" ".join(rest) or "none")])}
    done = subprocess.run([*row["run"], *rest], cwd=store.root, capture_output=True, text=True, timeout=300)
    text = (done.stdout or "").strip() or f"{row['name']} finished with exit code {done.returncode}."
    return {"changed": row["level"] == "confirm", "ok": done.returncode == 0, "text": text}


# --- quotes -------------------------------------------------------------------


def quote_problem(store: Store, point: dict) -> str:
    quote = normalize(point.get("quote", ""))
    if len(quote) < MIN_QUOTE:
        return f"quote is shorter than {MIN_QUOTE} characters"
    text = store.source_text(point.get("source", ""))
    if text is None:
        return f"source '{point.get('source', '')}' has no readable text"
    if quote not in normalize(text):
        return "quote is not a continuous excerpt of the source"
    return ""


def check_quotes(store: Store, args, go: bool) -> dict:
    path = store.path()
    kept, dropped = 0, []
    for chapter in path["chapters"]:
        good = []
        for point in chapter.get("points", []):
            problem = quote_problem(store, point)
            if problem:
                dropped.append({"id": point.get("id", ""), "name": point.get("name", ""), "why": problem})
            else:
                good.append(point)
                kept += 1
        if args.fix:
            chapter["points"] = good
    if args.fix:
        path["chapters"] = [chapter for chapter in path["chapters"] if chapter["points"]]
        store.write_json("path.json", path)
    lines = [f"Quotes found in their source: {kept}. Not found: {len(dropped)}."]
    lines += [f"  {item['id']} {item['name']}: {item['why']}" for item in dropped]
    if dropped:
        lines.append("They were removed from the path." if args.fix else "Run again with --fix to remove them. Do not rewrite a quote to make it pass.")
    return {"ok": not dropped or args.fix, "kept": kept, "dropped": dropped, "text": "\n".join(lines)}


# --- what counts, and what is Mastered ------------------------------------------


def why_not_counted(events: list[dict], point_id: str, day: str) -> str:
    for event in events:
        if event.get("point") != point_id or event.get("date") != day:
            continue
        if event["type"] == "learned":
            return "this point was studied today"
        if event["type"] == "help":
            return "there was help on this point today"
        if event["type"] == "attempt" and event.get("kind") == "check":
            return "its section check was today"
        if event["type"] == "attempt" and event.get("counted"):
            return "this point already counted once today"
    return ""


def point_state(events: list[dict], point_id: str) -> dict:
    learned, last, streak = None, None, 0
    for event in events:
        if event.get("point") != point_id:
            continue
        if event["type"] in ("learned", "attempt") and learned is None:
            learned = date.fromisoformat(event["date"])
        if event["type"] == "attempt" and event.get("counted"):
            last = date.fromisoformat(event["date"])
            streak = streak + 1 if event["correct"] else 0
    if learned is None:
        return {"state": "not_started", "streak": 0, "due": None}
    gap = REVIEW_GAPS[min(streak, len(REVIEW_GAPS) - 1)]
    due = (last or learned) + timedelta(days=gap)
    return {"state": "mastered" if streak >= MASTERED_AT else "learning", "streak": streak, "due": due}


def all_states(store: Store, points: list[dict]) -> dict:
    events = store.events()
    return {point["id"]: point_state(events, point["id"]) for point in points}


def log_learned(store: Store, args, go: bool) -> dict:
    store.point(args.point)
    store.append({"date": store.today.isoformat(), "type": "learned", "point": args.point})
    return {"text": f"Logged: {args.point} studied today. Its first counted question comes tomorrow."}


def log_help(store: Store, args, go: bool) -> dict:
    store.point(args.point)
    store.append({"date": store.today.isoformat(), "type": "help", "point": args.point, "how": args.how})
    return {"text": f"Logged: help on {args.point} ({args.how}). Answers on this point do not count today."}


def log_attempt(store: Store, args, go: bool) -> dict:
    store.point(args.point)
    day = store.today.isoformat()
    blocked = "a section check is practice only" if args.kind == "check" else why_not_counted(store.events(), args.point, day)
    counted = not blocked
    store.append({"date": day, "type": "attempt", "point": args.point, "kind": args.kind, "correct": args.correct, "counted": counted})
    verdict = "correct" if args.correct else "wrong"
    if counted:
        state = point_state(store.events(), args.point)
        text = f"Logged: {args.point} {verdict}, counted. State: {state['state']}. Due again {state['due'].isoformat()}."
    else:
        text = f"Logged: {args.point} {verdict}, not counted: {blocked}."
    return {"counted": counted, "why_not": blocked, "text": text}


# --- scope, exams, plan, progress -----------------------------------------------


def in_scope(point: dict, exam: dict) -> bool:
    return not exam.get("sources") or point.get("source") in exam["sources"]


def find_exam(student: dict, name: str) -> dict:
    for exam in student["exams"]:
        if exam["name"].lower() == name.lower():
            return exam
    raise Refused(f"There is no exam named '{name}'.")


def scoped(store: Store, scope: str) -> tuple[str, list[dict]]:
    """One file, one chapter, one exam, or everything. Every read and every quiz takes a scope."""
    points = store.points()
    if scope in ("", "all"):
        return "all files", points
    kind, _, value = scope.partition(":")
    if kind == "exam":
        exam = find_exam(store.student(), value)
        label, picked = f"exam {exam['name']}", [point for point in points if in_scope(point, exam)]
    elif kind == "file":
        label, picked = f"file {value}", [point for point in points if point.get("source") == value]
    elif kind == "chapter":
        label, picked = f"chapter {value}", [point for point in points if point["chapter_id"] == value]
    else:
        raise Refused("A scope is all, exam:<name>, file:<path> or chapter:<id>.")
    if not picked:
        raise Refused(f"Nothing in the path matches {scope}.")
    return label, picked


def upcoming(store: Store) -> list[dict]:
    exams = [exam for exam in store.student()["exams"] if parse_day(exam["date"]) >= store.today]
    return sorted(exams, key=lambda exam: exam["date"])


def exam_for(point: dict, exams: list[dict]) -> dict | None:
    covering = [exam for exam in exams if in_scope(point, exam)]
    return covering[0] if covering else None


def exam_day_for(point: dict, exams: list[dict]) -> date:
    exam = exam_for(point, exams)
    return parse_day(exam["date"]) if exam else date.max


def per_day(store: Store) -> int:
    return max(1, store.student()["daily_minutes"] // MINUTES_PER_POINT)


def earliest_finish(store: Store, points: list[dict], states: dict) -> date | None:
    """Earliest day every point could be Mastered, if every answer from now on is right."""
    last = None
    waiting = 0
    for point in points:
        state = states[point["id"]]
        if state["state"] == "mastered":
            continue
        if state["state"] == "not_started":
            learn_day = store.today + timedelta(days=waiting // per_day(store))
            waiting += 1
            done = learn_day + timedelta(days=REVIEW_GAPS[0] + REVIEW_GAPS[1])
        else:
            first = max(state["due"], store.today)
            done = first if state["streak"] >= MASTERED_AT - 1 else first + timedelta(days=REVIEW_GAPS[1])
        last = done if last is None or done > last else last
    return last


def exam_report(store: Store, exam: dict, points: list[dict], states: dict) -> dict:
    covered = [point for point in points if in_scope(point, exam)]
    mastered = sum(1 for point in covered if states[point["id"]]["state"] == "mastered")
    day = parse_day(exam["date"])
    finish = earliest_finish(store, covered, states)
    return {
        "name": exam["name"],
        "date": exam["date"],
        "days_left": (day - store.today).days,
        "mastered": mastered,
        "total": len(covered),
        "earliest_finish": finish.isoformat() if finish else None,
        "can_finish": finish is None or finish < day,
    }


def finish_sentence(store: Store, exam: dict) -> str:
    head = f"{exam['name']} on {exam['date']} ({days_text(exam['days_left'])} away): {exam['mastered']} of {exam['total']} mastered."
    if exam["earliest_finish"] is None:
        return head + " Everything in it is Mastered."
    minutes = store.student()["daily_minutes"]
    tail = "before the exam" if exam["can_finish"] else "which is not before the exam"
    return head + f" At {minutes} minutes a day, the earliest it can all be Mastered is {exam['earliest_finish']}, {tail}."


def progress(store: Store, args, go: bool) -> dict:
    label, points = scoped(store, args.scope)
    states = all_states(store, points)
    chapters: dict = {}
    for point in points:
        row = chapters.setdefault(point["chapter_id"], {"title": point["chapter"], "mastered": 0, "learning": 0, "not_started": 0})
        row[states[point["id"]]["state"]] += 1
    exams = upcoming(store)
    if args.scope.startswith("exam:"):
        exams = [exam for exam in exams if exam["name"].lower() == args.scope[5:].lower()]
    everything = store.points()
    reports = [exam_report(store, exam, everything, all_states(store, everything)) for exam in exams]
    mastered = sum(row["mastered"] for row in chapters.values())
    lines = [f"Scope: {label}."]
    if mastered == 0:
        lines.append(
            f"Nothing is Mastered yet. A point needs an unaided correct answer on {MASTERED_AT} different days, "
            "and its first counted question comes the day after it is studied."
        )
    else:
        lines.append(f"Mastered {mastered} of {len(points)}. Only unaided correct answers count.")
    for row in chapters.values():
        lines.append(f"  {row['title']}: {row['mastered']} mastered, {row['learning']} studied, {row['not_started']} not started")
    lines += [finish_sentence(store, report) for report in reports]
    lines.append("This covers only the files in this folder. It says nothing about a score.")
    return {"scope": label, "mastered": mastered, "total": len(points), "chapters": list(chapters.values()), "exams": reports, "text": "\n".join(lines)}


def opener(store: Store, events: list[dict], due_count: int, exams: list[dict]) -> str:
    """One fixed sentence when something changed. At most one a day, never the same news twice."""
    day = store.today.isoformat()
    shown = [event for event in events if event["type"] == "opener"]
    if any(event["date"] == day for event in shown):
        return ""
    candidates: list[tuple[str, str, str]] = []
    attempts = [event["date"] for event in events if event["type"] == "attempt"]
    if attempts:
        away = (store.today - date.fromisoformat(max(attempts))).days
        if away >= AWAY_DAYS:
            text = f"You were away {away} days. Questions due today: {due_count}."
            if exams:
                text += " " + finish_sentence(store, exams[0])
            candidates.append(("back", max(attempts), text))
    if exams and not exams[0]["can_finish"]:
        candidates.append(("behind", f"{exams[0]['name']}|{exams[0]['earliest_finish']}", finish_sentence(store, exams[0])))
    if exams and exams[0]["days_left"] == 7:
        text = f"{exams[0]['name']} is in 7 days. Mastered: {exams[0]['mastered']} of {exams[0]['total']}."
        candidates.append(("seven", exams[0]["name"], text))
    for exam in store.student()["exams"]:
        if parse_day(exam["date"]) < store.today:
            text = f"{exam['name']} was on {exam['date']}. It is a past exam now."
            text += f" Next: {exams[0]['name']}, {days_text(exams[0]['days_left'])} away." if exams else " There is no upcoming exam."
            candidates.append(("passed", exam["name"], text))
    for key, signature, text in candidates:
        if any(event.get("key") == key and event.get("signature") == signature for event in shown):
            continue
        store.append({"date": day, "type": "opener", "key": key, "signature": signature})
        return text
    return ""


def where(point: dict) -> str:
    return f"{point['id']} {point.get('name', '')} ({point['chapter']}; {point.get('source', '')}, {point.get('locator', '')})"


def today(store: Store, args, go: bool) -> dict:
    points = store.points()
    events = store.events()
    day = store.today.isoformat()
    states = {point["id"]: point_state(events, point["id"]) for point in points}
    exams_now = upcoming(store)
    order = {point["id"]: index for index, point in enumerate(points)}
    answered = {e["point"] for e in events if e["type"] == "attempt" and e.get("kind") in COUNTING_KINDS and e["date"] == day}
    studied = {e["point"] for e in events if e["type"] == "learned" and e["date"] == day}

    due = [p for p in points if states[p["id"]]["due"] and states[p["id"]]["due"] <= store.today and p["id"] not in answered]
    due.sort(key=lambda p: (exam_day_for(p, exams_now), states[p["id"]]["due"], order[p["id"]]))
    due = due[:DAILY_QUESTION_CAP]

    room = max(0, per_day(store) - len(studied))
    fresh = [p for p in points if states[p["id"]]["state"] == "not_started"]
    fresh.sort(key=lambda p: (exam_day_for(p, exams_now), order[p["id"]]))
    fresh = fresh[:room]

    reports = [exam_report(store, exam, points, states) for exam in exams_now]
    cards = []
    for point in due:
        cards.append({"point": point["id"], "do": "practice", "where": where(point), "why": f"due since {states[point['id']]['due'].isoformat()}"})
    for point in fresh:
        exam = exam_for(point, exams_now)
        why = "next in the path" + (f", for {exam['name']}" if exam else "")
        cards.append({"point": point["id"], "do": "study", "where": where(point), "why": why})

    lines = []
    first = opener(store, events, len(due), reports)
    if first:
        lines.append(first)
    if due:
        lines.append(f"Practice, {len(due)} due. Ask them before anything new, and do not explain a point before asking it.")
    elif answered:
        lines.append(f"Practice is done for today. Answered: {len(answered)}.")
    else:
        lines.append("No question is due today. A point's first counted question comes the day after it is studied.")
    lines += [f"  {item['where']}: {item['why']}" for item in cards if item["do"] == "practice"]
    if fresh:
        lines.append("Then study:")
        lines += [f"  {item['where']}: {item['why']}" for item in cards if item["do"] == "study"]
    elif studied:
        lines.append(f"Today's study is done. Points studied: {len(studied)}. More is optional.")
    elif not due and not answered:
        lines.append("Every point has been studied. Add material, or add an exam so the plan has a date to work toward.")
    for report in reports:
        lines.append(f"{report['name']}: {days_text(report['days_left'])} away, {report['mastered']} of {report['total']} mastered.")
    return {
        "opener": first,
        "practice": [p["id"] for p in due],
        "study": [p["id"] for p in fresh],
        "cards": cards,
        "exams": reports,
        "text": "\n".join(lines),
    }


# --- changes: a card first, the change only after the student confirms ----------


def days_phrase(store: Store, day: date) -> str:
    return f"{day.isoformat()}, {days_text((day - store.today).days)} away"


def check_sources(store: Store, sources: list[str]) -> None:
    known = {point.get("source") for point in store.points()}
    missing = [source for source in sources if source not in known]
    if missing:
        raise Refused("These files are not in the path: " + ", ".join(missing))


def covers(sources: list[str]) -> str:
    return ", ".join(sources) if sources else "every file in the path"


def exam_add(store: Store, args, go: bool) -> dict:
    student = store.student()
    day = parse_day(args.date)
    if any(exam["name"].lower() == args.name.lower() for exam in student["exams"]):
        raise Refused(f"An exam named '{args.name}' already exists. Move it instead.")
    if day < store.today:
        raise Refused(f"{day.isoformat()} is in the past.")
    check_sources(store, args.sources)
    if not go:
        return {"changed": False, "text": card(f"Add exam: {args.name}", [f"date: {days_phrase(store, day)}", "covers: " + covers(args.sources)])}
    student["exams"].append({"name": args.name, "date": day.isoformat(), "sources": args.sources})
    store.write_json("student.json", student)
    return {"changed": True, "text": f"DONE. Added exam {args.name} on {day.isoformat()}. Today's plan follows it."}


def exam_move(store: Store, args, go: bool) -> dict:
    student = store.student()
    exam = find_exam(student, args.name)
    day = parse_day(args.date)
    if day < store.today:
        raise Refused(f"{day.isoformat()} is in the past.")
    before = parse_day(exam["date"])
    if not go:
        return {"changed": False, "text": card(f"Move exam: {exam['name']}", [f"date: {days_phrase(store, before)}  ->  {days_phrase(store, day)}"])}
    exam["date"] = day.isoformat()
    store.write_json("student.json", student)
    return {"changed": True, "text": f"DONE. {exam['name']} moved from {before.isoformat()} to {day.isoformat()}. Today's plan follows it."}


def exam_scope(store: Store, args, go: bool) -> dict:
    student = store.student()
    exam = find_exam(student, args.name)
    check_sources(store, args.sources)
    points = store.points()
    before = sum(1 for point in points if in_scope(point, exam))
    after = sum(1 for point in points if in_scope(point, {"sources": args.sources}))
    if not go:
        rows = [f"covers: {covers(exam.get('sources', []))}  ->  {covers(args.sources)}", f"points counted for it: {before}  ->  {after}"]
        return {"changed": False, "text": card(f"Change what an exam covers: {exam['name']}", rows)}
    exam["sources"] = args.sources
    store.write_json("student.json", student)
    return {"changed": True, "text": f"DONE. {exam['name']} now covers {covers(args.sources)}: {after} points."}


def exam_remove(store: Store, args, go: bool) -> dict:
    student = store.student()
    exam = find_exam(student, args.name)
    if not go:
        return {"changed": False, "text": card(f"Remove exam: {exam['name']}", [f"date: {exam['date']}", "the path and the log stay"])}
    student["exams"].remove(exam)
    store.write_json("student.json", student)
    return {"changed": True, "text": f"DONE. Removed exam {exam['name']}. The path and the log are untouched."}


def daily(store: Store, args, go: bool) -> dict:
    if not 5 <= args.minutes <= 600:
        raise Refused("Daily time must be between 5 and 600 minutes.")
    student = store.student()
    before = student["daily_minutes"]
    if not go:
        rows = [f"daily time: {before} min  ->  {args.minutes} min", f"new points a day: {per_day(store)}  ->  {max(1, args.minutes // MINUTES_PER_POINT)}"]
        return {"changed": False, "text": card("Change daily time", rows)}
    student["daily_minutes"] = args.minutes
    store.write_json("student.json", student)
    return {"changed": True, "text": f"DONE. Daily time is {args.minutes} minutes, was {before}."}


def quiz_make(store: Store, args, go: bool) -> dict:
    label, points = scoped(store, args.scope)
    if args.count < 1:
        raise Refused("A quiz needs at least one question.")
    states = all_states(store, points)

    def rank(point: dict) -> int:
        state = states[point["id"]]
        if state["due"] and state["due"] <= store.today:
            return 0
        return {"learning": 1, "not_started": 2, "mastered": 3}[state["state"]]

    picked = sorted(points, key=rank)[: args.count]
    if not go:
        rows = [f"scope: {label}", f"questions: {len(picked)}, out of {len(points)} in scope", "answers count toward Mastered under the usual rules"]
        return {"changed": False, "text": card("Make a quiz", rows)}
    folder = store.dir / "quizzes"
    number = len(list(folder.glob("quiz-*.json"))) + 1 if folder.exists() else 1
    name = f"quiz-{number}"
    ids = [point["id"] for point in picked]
    store.write_json(f"quizzes/{name}.json", {"id": name, "date": store.today.isoformat(), "scope": label, "points": ids})
    text = f"DONE. {name}, scope {label}: " + ", ".join(ids) + ". Ask them one at a time. Log each answer with attempt --kind quiz."
    return {"changed": True, "quiz": name, "points": ids, "text": text}


def flashcards_make(store: Store, args, go: bool) -> dict:
    label, points = scoped(store, args.scope)
    slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    target = f"flashcards/{slug}.tsv"
    if not go:
        rows = [f"scope: {label}", f"cards: {len(points)}", f"file: .tutor/{target} (front, tab, back)", "flipping a card is help: that point's answers do not count that day"]
        return {"changed": False, "text": card("Write flashcards", rows)}
    lines = []
    for point in points:
        back = f"{point.get('statement', '')} | \"{point.get('quote', '')}\" ({point.get('source', '')}, {point.get('locator', '')})"
        lines.append(normalize(point.get("name", "")) + "\t" + normalize(back))
    file = store.dir / target
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"changed": True, "file": str(file), "cards": len(points), "text": f"DONE. {len(points)} cards in .tutor/{target}. When the student flips one, log help --how flashcard."}


# --- the gate -----------------------------------------------------------------


def spec_point(parser):
    parser.add_argument("--point", required=True)


def spec_help(parser):
    parser.add_argument("--point", required=True)
    parser.add_argument("--how", choices=["explained", "asked", "source", "flashcard"], required=True)


def spec_attempt(parser):
    parser.add_argument("--point", required=True)
    result = parser.add_mutually_exclusive_group(required=True)
    result.add_argument("--correct", action="store_true")
    result.add_argument("--wrong", action="store_true")
    parser.add_argument("--kind", choices=["practice", "quiz", "check"], default="practice")


def spec_scope(parser):
    parser.add_argument("--scope", default="all")


def spec_quiz(parser):
    parser.add_argument("--scope", default="all")
    parser.add_argument("--count", type=int, default=10)


def spec_exam(parser, date_needed=False, sources=False):
    parser.add_argument("--name", required=True)
    if date_needed:
        parser.add_argument("--date", required=True)
    if sources:
        parser.add_argument("--sources", nargs="*", default=[])


# name: (how to read its arguments, the function, whether it draws its own confirm card)
BUILTIN = {
    "registry": (None, show_registry, False),
    "today": (None, today, False),
    "progress": (spec_scope, progress, False),
    "check-quotes": (lambda parser: parser.add_argument("--fix", action="store_true"), check_quotes, False),
    "learned": (spec_point, log_learned, False),
    "help": (spec_help, log_help, False),
    "attempt": (spec_attempt, log_attempt, False),
    "exam-add": (lambda parser: spec_exam(parser, date_needed=True, sources=True), exam_add, True),
    "exam-move": (lambda parser: spec_exam(parser, date_needed=True), exam_move, True),
    "exam-scope": (lambda parser: spec_exam(parser, sources=True), exam_scope, True),
    "exam-remove": (spec_exam, exam_remove, True),
    "daily": (lambda parser: parser.add_argument("--minutes", type=int, required=True), daily, True),
    "quiz-make": (spec_quiz, quiz_make, True),
    "flashcards-make": (spec_scope, flashcards_make, True),
}


def split(argv: list[str]) -> tuple[dict, str, list[str]]:
    options = {"dir": ".tutor", "today": "", "registry": "", "json": False}
    function, rest, index = "", [], 0
    while index < len(argv):
        token = argv[index]
        if not function and token in ("--dir", "--today", "--registry") and index + 1 < len(argv):
            options[token[2:]] = argv[index + 1]
            index += 2
            continue
        if token == "--json":
            options["json"] = True
        elif not function and not token.startswith("-"):
            function = token
        else:
            rest.append(token)
        index += 1
    return options, function, rest


def run(argv: list[str]) -> dict:
    options, function, rest = split(argv)
    table = load_registry(Path(options["registry"]) if options["registry"] else SKILL_DIR / "registry.json")
    store = Store(Path(options["dir"]), parse_day(options["today"]) if options["today"] else date.today(), table)
    row = table.get(function)
    if row is None:
        text = f"NOT IN THIS VERSION. There is no function '{function}' in the registry. Tell the student it cannot be done here. Do not do it some other way."
        return {"level": "none", "changed": False, "text": text}
    if row["level"] == "link":
        return {"level": "link", "changed": False, "text": f"LINK ONLY. The tutor does not do this: {row['does']} {row['where']}"}
    if row["level"] == "never":
        return {"level": "never", "changed": False, "text": f"NEVER. {row['does']} That is the student's part. Offer instead: {row['instead']}."}

    go = row["level"] == "do" or "--confirmed" in rest
    rest = [token for token in rest if token != "--confirmed"]
    if "run" in row:
        return {"level": row["level"], **run_custom(store, row, rest, go)}
    if function not in BUILTIN:
        raise Refused(f"Registry row '{function}' has no \"run\" command and is not built in.")
    spec, handler, own_card = BUILTIN[function]
    parser = argparse.ArgumentParser(prog=function)
    if spec:
        spec(parser)
    args = parser.parse_args(rest)
    if not go and not own_card:
        return {"level": "confirm", "changed": False, "text": card(f"Run: {function}", [row["does"], "arguments: " + (" ".join(rest) or "none")])}
    return {"level": row["level"], **handler(store, args, go)}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    wants_json = "--json" in sys.argv
    try:
        result = run(sys.argv[1:])
    except Refused as refusal:
        print(json.dumps({"refused": str(refusal)}) if wants_json else f"REFUSED. {refusal}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2, default=str) if wants_json else result["text"])
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
