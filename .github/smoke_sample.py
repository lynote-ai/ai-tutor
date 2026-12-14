"""Check the no-key sample path against a running server.

    python .github/smoke_sample.py http://localhost:8080 [--ui]

Waits for the health check, opens the sample course, and checks that the first
chapter is open with its quotes and that the next chapter is still locked.
With --ui it also checks that the study UI is served. Standard library only.
"""

import json
import sys
import time
import urllib.error
import urllib.request


def call(base: str, path: str, method: str = "GET") -> tuple[int, str]:
    request = urllib.request.Request(base + path, method=method, data=b"" if method == "POST" else None)
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, response.read().decode("utf-8")


def wait_for_health(base: str, seconds: int = 90) -> dict:
    deadline = time.time() + seconds
    while True:
        try:
            return json.loads(call(base, "/api/health")[1])
        except (urllib.error.URLError, ConnectionError, OSError):
            if time.time() > deadline:
                raise SystemExit(f"no health check at {base} after {seconds}s")
            time.sleep(2)


def main() -> None:
    base = sys.argv[1].rstrip("/")
    health = wait_for_health(base)
    assert health.get("status") == "ok", health
    assert health.get("llm_configured") is False, f"expected no key in a clean setup: {health}"

    course_id = json.loads(call(base, "/api/courses/sample", "POST")[1])["id"]
    course = json.loads(call(base, f"/api/courses/{course_id}")[1])
    assert course["status"] == "ready", course["status"]
    chapters = course["chapters"]
    assert len(chapters) >= 2, f"sample has {len(chapters)} chapters"
    first, second = chapters[0], chapters[1]
    assert first["unlocked"] and first["lesson_md"], "the first chapter is not open"
    assert first["citations"], "the first chapter shows no quote from the notes"
    assert not second["unlocked"] and not second["lesson_md"], "the second chapter is open before the first quiz"

    if "--ui" in sys.argv:
        status, page = call(base, "/")
        assert status == 200 and "<html" in page.lower(), "the study UI is not served"

    print(f"sample ok: {len(chapters)} chapters, {len(first['citations'])} quotes in chapter 1, chapter 2 locked")


if __name__ == "__main__":
    main()
