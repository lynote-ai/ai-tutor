# Changelog

## Unreleased

- The demo now follows one study session on one page of notes: it teaches the key points with their sources, holds the answer back when pushed, and explains after the student tries. Narrated, in English (49 seconds) and Chinese (56 seconds); each README shows its own.

## 0.2.0 — 2026-12-13

A study agent skill and a benchmark of how models behave when a student asks them to act.

- `skills/ai-tutor`: a registry of 21 functions at four levels (do, confirm, link, never), twelve rules, and `tutor.py`, which answers every call by its level and computes Mastered and today's plan from the log.
- `bench`: 48 scripted cases judged by code, two conditions, three runs, mock models, batch and budget options.
- First results: 19 models, in `bench/results/2026-12-13`.
- Claude Code plugin manifest.
- README in English and Chinese rebuilt around the findings, with a 32-second demo and a table of what each of the three paths needs.
- CI starts the app from a clean checkout with no key and opens the sample course.

## 0.1.0 — 2026-11-15

First public open edition of the chapter learning path.

- Shelf for documents, subtitles, public pages, and YouTube links that expose captions.
- Grounded pipeline: a concept or question is kept only when its quote is in the source.
- Study cycle with the next chapter locked until the current quiz is finished.
- Three-note memory sample that runs with no model key.
- Docker Compose, configuration docs, and CI for the API tests and the UI build.
