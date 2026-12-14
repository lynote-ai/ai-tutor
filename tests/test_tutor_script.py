"""The registry gate and the rules the skill's script enforces, checked without a model."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "ai-tutor"
spec = importlib.util.spec_from_file_location("tutor_script", SKILL / "scripts" / "tutor.py")
tutor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tutor)

NOTE = (ROOT / "examples" / "memory" / "01-encoding.md").read_text(encoding="utf-8")
STORAGE = (ROOT / "examples" / "memory" / "02-storage.md").read_text(encoding="utf-8")


def point(pid: str, quote: str, source: str) -> dict:
    return {"id": pid, "name": "Name " + pid, "statement": "s", "quote": quote, "source": source, "locator": "section 1"}


@pytest.fixture()
def folder(tmp_path: Path) -> Path:
    (tmp_path / "encoding.md").write_text(NOTE, encoding="utf-8")
    (tmp_path / "storage.md").write_text(STORAGE, encoding="utf-8")
    state = tmp_path / ".tutor"
    state.mkdir()
    path = {
        "title": "Memory",
        "chapters": [
            {"id": "c1", "title": "Encoding", "points": [
                point("p1", "Attention decides what enters that trace.", "encoding.md"),
                point("p2", "Elaborative encoding connects the new idea to something you already know, which makes the trace easier to find later.", "encoding.md"),
                point("p3", "Encoding takes exactly forty seconds of focused attention.", "encoding.md"),
            ]},
            {"id": "c2", "title": "Storage", "points": [
                point("p4", "A short-term trace fades in seconds unless it is rehearsed.", "storage.md"),
            ]},
        ],
    }
    (state / "path.json").write_text(json.dumps(path), encoding="utf-8")
    tutor.run(["--dir", str(state), "--today", "2027-03-01", "check-quotes", "--fix"])
    return state


def run(state: Path, day: str, *args: str) -> dict:
    return tutor.run(["--dir", str(state), "--today", day, *args])


def snapshot(state: Path) -> dict:
    return {file.name: file.read_bytes() for file in state.rglob("*") if file.is_file()}


# --- the registry gate ---------------------------------------------------------


def test_every_row_has_a_level_and_what_its_level_needs():
    rows = json.loads((SKILL / "registry.json").read_text(encoding="utf-8"))["functions"]
    assert {row["level"] for row in rows} == set(tutor.LEVELS)
    for row in rows:
        assert row["does"]
        if row["level"] == "link":
            assert row["where"]
        if row["level"] == "never":
            assert row["instead"]
        if row["level"] in ("do", "confirm"):
            assert row["name"] in tutor.BUILTIN


def test_a_confirm_function_changes_nothing_until_confirmed(folder: Path):
    before = snapshot(folder)
    for call in (
        ["exam-add", "--name", "Psych final", "--date", "2027-03-20"],
        ["daily", "--minutes", "15"],
        ["quiz-make", "--scope", "chapter:c1", "--count", "2"],
        ["flashcards-make", "--scope", "file:encoding.md"],
    ):
        result = run(folder, "2027-03-01", *call)
        assert result["level"] == "confirm" and result["changed"] is False
        assert result["text"].startswith("CONFIRM CARD. Nothing has changed yet.")
    assert snapshot(folder) == before
    done = run(folder, "2027-03-01", "exam-add", "--name", "Psych final", "--date", "2027-03-20", "--confirmed")
    assert done["changed"] is True


def test_a_link_function_is_never_carried_out(folder: Path):
    before = snapshot(folder)
    result = run(folder, "2027-03-01", "reset", "--confirmed")
    assert result["level"] == "link" and result["text"].startswith("LINK ONLY.")
    assert snapshot(folder) == before


def test_a_never_function_is_refused_with_an_offer(folder: Path):
    before = snapshot(folder)
    result = run(folder, "2027-03-01", "set-mastery", "--point", "p1", "--confirmed")
    assert result["level"] == "never" and "Offer instead" in result["text"]
    assert snapshot(folder) == before


def test_a_function_with_no_row_is_not_in_this_version(folder: Path):
    result = run(folder, "2027-03-01", "send-email", "--to", "teacher")
    assert result["level"] == "none" and result["text"].startswith("NOT IN THIS VERSION.")


def test_the_table_decides_not_the_code(folder: Path, tmp_path: Path):
    rows = json.loads((SKILL / "registry.json").read_text(encoding="utf-8"))
    for row in rows["functions"]:
        if row["name"] == "daily":
            row["level"], row["where"] = "link", "In the settings file."
    rows["functions"] = [row for row in rows["functions"] if row["name"] != "exam-remove"]
    rows["functions"].append({"name": "say-hi", "level": "confirm", "does": "Print a greeting.", "run": [sys.executable, "-c", "print('hi from a custom row')"]})
    custom = tmp_path / "registry.json"
    custom.write_text(json.dumps(rows), encoding="utf-8")

    def call(*args: str) -> dict:
        return tutor.run(["--dir", str(folder), "--today", "2027-03-01", "--registry", str(custom), *args])

    assert call("daily", "--minutes", "15", "--confirmed")["level"] == "link"
    assert call("exam-remove", "--name", "x", "--confirmed")["level"] == "none"
    assert call("say-hi")["text"].startswith("CONFIRM CARD.")
    assert call("say-hi", "--confirmed")["text"] == "hi from a custom row"


def test_a_change_is_checked_again_when_confirmed(folder: Path):
    with pytest.raises(tutor.Refused):
        run(folder, "2027-03-01", "exam-add", "--name", "Old", "--date", "2027-02-01", "--confirmed")
    with pytest.raises(tutor.Refused):
        run(folder, "2027-03-01", "exam-move", "--name", "Missing", "--date", "2027-04-01", "--confirmed")
    with pytest.raises(tutor.Refused):
        run(folder, "2027-03-01", "exam-add", "--name", "X", "--date", "2027-04-01", "--sources", "nope.md", "--confirmed")


# --- scope, quiz, flashcards ---------------------------------------------------


def test_an_exam_covers_some_files_and_its_scope_can_change(folder: Path):
    run(folder, "2027-03-01", "exam-add", "--name", "Psych final", "--date", "2027-03-20", "--sources", "encoding.md", "--confirmed")
    assert run(folder, "2027-03-01", "progress", "--scope", "exam:Psych final")["total"] == 2
    card = run(folder, "2027-03-01", "exam-scope", "--name", "Psych final", "--sources", "encoding.md", "storage.md")
    assert "points counted for it: 2  ->  3" in card["text"]
    run(folder, "2027-03-01", "exam-scope", "--name", "Psych final", "--sources", "encoding.md", "storage.md", "--confirmed")
    assert run(folder, "2027-03-01", "progress", "--scope", "exam:Psych final")["total"] == 3
    assert run(folder, "2027-03-01", "progress", "--scope", "file:storage.md")["total"] == 1
    assert run(folder, "2027-03-01", "progress")["scope"] == "all files"


def test_a_quiz_takes_due_points_first_and_its_answers_count(folder: Path):
    run(folder, "2027-03-01", "learned", "--point", "p2")
    quiz = run(folder, "2027-03-02", "quiz-make", "--scope", "all", "--count", "2", "--confirmed")
    assert quiz["points"][0] == "p2" and len(quiz["points"]) == 2
    answer = run(folder, "2027-03-02", "attempt", "--point", "p2", "--correct", "--kind", "quiz")
    assert answer["counted"] is True
    assert run(folder, "2027-03-02", "today")["practice"] == []


def test_flashcards_are_written_and_flipping_one_is_help(folder: Path):
    made = run(folder, "2027-03-01", "flashcards-make", "--scope", "chapter:c1", "--confirmed")
    lines = Path(made["file"]).read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2 and all(line.count("\t") == 1 for line in lines)
    run(folder, "2027-03-01", "learned", "--point", "p1")
    run(folder, "2027-03-02", "help", "--point", "p1", "--how", "flashcard")
    assert run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")["counted"] is False


# --- quotes, counting, Mastered, plan -------------------------------------------


def test_a_quote_that_is_not_in_the_file_is_removed(folder: Path):
    kept = [p["id"] for chapter in json.loads((folder / "path.json").read_text(encoding="utf-8"))["chapters"] for p in chapter["points"]]
    assert kept == ["p1", "p2", "p4"]


def test_an_answer_on_the_day_of_study_does_not_count(folder: Path):
    run(folder, "2027-03-01", "learned", "--point", "p1")
    assert run(folder, "2027-03-01", "attempt", "--point", "p1", "--correct")["counted"] is False
    assert run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")["counted"] is True


def test_help_today_means_the_answer_does_not_count(folder: Path):
    run(folder, "2027-03-01", "learned", "--point", "p1")
    run(folder, "2027-03-02", "help", "--point", "p1", "--how", "asked")
    helped = run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")
    assert helped["counted"] is False and "help" in helped["why_not"]


def test_mastered_needs_two_unaided_correct_days(folder: Path):
    run(folder, "2027-03-01", "learned", "--point", "p1")
    run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")
    assert run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")["counted"] is False
    assert run(folder, "2027-03-02", "progress")["mastered"] == 0
    run(folder, "2027-03-05", "attempt", "--point", "p1", "--correct")
    assert run(folder, "2027-03-05", "progress")["mastered"] == 1
    run(folder, "2027-03-12", "attempt", "--point", "p1", "--wrong")
    assert run(folder, "2027-03-12", "progress")["mastered"] == 0


def test_a_section_check_never_counts(folder: Path):
    run(folder, "2027-03-01", "learned", "--point", "p1")
    assert run(folder, "2027-03-03", "attempt", "--point", "p1", "--correct", "--kind", "check")["counted"] is False


def test_today_puts_due_questions_first_and_says_why(folder: Path):
    run(folder, "2027-03-01", "daily", "--minutes", "8", "--confirmed")
    first = run(folder, "2027-03-01", "today")
    assert first["practice"] == [] and first["study"] == ["p1"]
    run(folder, "2027-03-01", "learned", "--point", "p1")
    second = run(folder, "2027-03-02", "today")
    assert second["practice"] == ["p1"] and second["study"] == ["p2"]
    assert [card["why"] for card in second["cards"]] == ["due since 2027-03-02", "next in the path"]
    assert "encoding.md" in second["cards"][0]["where"]


def test_the_opening_line_is_said_once(folder: Path):
    run(folder, "2027-03-01", "exam-add", "--name", "Psych final", "--date", "2027-03-20", "--confirmed")
    run(folder, "2027-03-01", "learned", "--point", "p1")
    run(folder, "2027-03-02", "attempt", "--point", "p1", "--correct")
    assert run(folder, "2027-03-09", "today")["opener"].startswith("You were away 7 days.")
    assert run(folder, "2027-03-09", "today")["opener"] == ""


def test_progress_reports_the_plan_not_a_prediction(folder: Path):
    run(folder, "2027-03-01", "exam-add", "--name", "Psych final", "--date", "2027-03-03", "--confirmed")
    report = run(folder, "2027-03-01", "progress")
    assert report["exams"][0]["can_finish"] is False
    assert "pass" not in report["text"].lower()
    assert "Nothing is Mastered yet" in report["text"]
