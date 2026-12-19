"""Unit tests for the stdlib-only `cv` CLI (cli/cv) — no server required."""

import argparse
import importlib.machinery
import importlib.util
import io
import json
import sqlite3
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

CLI_PATH = Path(__file__).resolve().parents[2] / "cli" / "cv"

loader = importlib.machinery.SourceFileLoader("cv_cli", str(CLI_PATH))
spec = importlib.util.spec_from_loader("cv_cli", loader)
cv = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(cv)


@pytest.fixture(autouse=True)
def _isolated_cv_state(tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTVAULT_STATE_DIR", str(tmp_path / "cv-state"))


def _write_transcript(tmp_path: Path, records: list[dict]) -> Path:
    path = tmp_path / "transcript.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    return path


def test_session_excerpt_extracts_user_and_assistant_text(tmp_path):
    transcript = _write_transcript(
        tmp_path,
        [
            {"type": "user", "message": {"role": "user", "content": "fix the bug"}},
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "fixed it"}],
                },
            },
            {
                "type": "user",
                "message": {"role": "user", "content": "<system-reminder>x</system-reminder>"},
            },
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "name": "Bash"}],
                },
            },
            {"type": "summary", "summary": "ignored"},
        ],
    )
    excerpt = cv.session_excerpt(transcript)
    assert "user: fix the bug" in excerpt
    assert "assistant: fixed it" in excerpt
    assert "system-reminder" not in excerpt
    assert "tool_use" not in excerpt


def test_session_excerpt_reads_only_tail_of_large_transcript(tmp_path):
    records = [
        {"type": "user", "message": {"role": "user", "content": f"old message {i} " + "x" * 1000}}
        for i in range(2000)
    ]
    records.append({"type": "user", "message": {"role": "user", "content": "LATEST MESSAGE"}})
    transcript = _write_transcript(tmp_path, records)
    # Pad beyond the tail window so only recent lines are read.
    excerpt = cv.session_excerpt(transcript)
    assert "LATEST MESSAGE" in excerpt


def test_session_excerpt_missing_file_raises(tmp_path):
    with pytest.raises(cv.CvError):
        cv.session_excerpt(tmp_path / "nope.jsonl")


def _write_devin_db(path: Path, session_id: str, messages: list[dict]) -> None:
    conn = sqlite3.connect(path)
    conn.execute(
        "create table message_nodes "
        "(row_id integer primary key, session_id text, chat_message text)"
    )
    for message in messages:
        conn.execute(
            "insert into message_nodes (session_id, chat_message) values (?, ?)",
            (session_id, json.dumps(message)),
        )
    conn.commit()
    conn.close()


def test_devin_summary_from_db_extracts_request_results_and_final(tmp_path):
    db = tmp_path / "sessions.db"
    final = "FINAL " + ("x" * 1300) + " INTEGRATION CONCLUSION"
    _write_devin_db(
        db,
        "s1",
        [
            {"role": "system", "content": "ignore me"},
            {"role": "user", "content": "verify the integration"},
            {"role": "assistant", "content": "running checks"},
            {"role": "tool", "content": "tool output"},
            {"role": "user", "content": "<system-reminder>hidden</system-reminder>"},
            {"role": "assistant", "content": "test result: 17 passed in 0.08s"},
            {"role": "assistant", "content": final},
        ],
    )
    capture = cv._devin_summary_from_db("s1", db_path=db)
    assert capture is not None
    assert capture["source"] == "devin-db"
    text = capture["text"]
    assert "Request:\nverify the integration" in text
    assert "17 passed in 0.08s" in text
    assert "INTEGRATION CONCLUSION" in text
    assert "ignore me" not in text
    assert "tool output" not in text
    assert "system-reminder" not in text


def test_format_excerpt_redacts_pasted_credentials():
    excerpt = cv._format_excerpt(
        [("user", "use cv_live_abcdef123456_secret and Bearer tok.en-abc")]
    )
    assert "cv_live_abcdef123456_secret" not in excerpt
    assert "tok.en-abc" not in excerpt
    assert "cv_live_[redacted]" in excerpt


def test_devin_summary_from_db_missing_returns_none(tmp_path):
    assert cv._devin_summary_from_db("nope", db_path=tmp_path / "none.db") is None


def test_devin_session_capture_falls_back_to_last_assistant_message(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(cv, "DEVIN_TRANSCRIPTS_DIR", tmp_path / "none-transcripts")
    monkeypatch.setattr(cv, "DEVIN_SESSIONS_DB", tmp_path / "none.db")
    monkeypatch.delenv("DEVIN_PROJECT_DIR", raising=False)
    capture = cv.devin_session_capture(
        "missing",
        tmp_path,
        last_assistant_message="final answer from stop hook",
    )
    assert capture is not None
    assert capture["source"] == "last-assistant-message"
    assert "final answer from stop hook" in capture["text"]


def test_devin_summary_from_transcript_prefers_observations_and_final(tmp_path):
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    (tdir / "s2.json").write_text(
        json.dumps(
            {
                "session_id": "s2",
                "steps": [
                    {
                        "source": "system",
                        "message": "ignore",
                        "timestamp": "2026-01-01T00:00:00Z",
                    },
                    {
                        "source": "user",
                        "message": "please continue",
                        "timestamp": "2026-01-01T00:00:01Z",
                    },
                    {
                        "source": "agent",
                        "message": "implemented the fix",
                        "timestamp": "2026-01-01T00:00:02Z",
                    },
                    {
                        "source": "agent",
                        "message": "Phase 3 conclusion: integration verified",
                        "observation": {
                            "results": [
                                {
                                    "content": (
                                        "Output from command\n"
                                        "........ [100%]\n"
                                        "17 passed in 0.08s\n\n"
                                        "Exit code: 0"
                                    )
                                }
                            ]
                        },
                        "timestamp": "2026-01-01T00:00:03Z",
                    },
                ],
            }
        )
    )
    capture = cv._devin_summary_from_transcript("s2", transcripts_dir=tdir)
    assert capture is not None
    assert capture["source"] == "devin-transcript"
    text = capture["text"]
    assert "Request:\nplease continue" in text
    assert "17 passed in 0.08s" in text
    assert "Phase 3 conclusion: integration verified" in text
    assert "ignore" not in text


def test_devin_summary_redacts_secrets(tmp_path):
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    (tdir / "s-secret.json").write_text(
        json.dumps(
            {
                "session_id": "s-secret",
                "steps": [
                    {"source": "user", "message": "store this"},
                    {
                        "source": "agent",
                        "message": (
                            "used cv_live_abcdef123456_secret and "
                            "Bearer tok.en-abc"
                        ),
                    },
                ],
            }
        )
    )
    capture = cv._devin_summary_from_transcript("s-secret", transcripts_dir=tdir)
    assert capture is not None
    assert "cv_live_abcdef123456_secret" not in capture["text"]
    assert "tok.en-abc" not in capture["text"]
    assert "cv_live_[redacted]" in capture["text"]
    assert "Bearer [redacted]" in capture["text"]


def _stub_hook_target(monkeypatch, project=None):
    project = project or {
        "id": "p1",
        "slug": "demo",
        "name": "Demo",
        "namespace_id": "ns-1",
    }
    monkeypatch.setattr(
        cv,
        "_hook_project_and_namespace",
        lambda cwd, **kwargs: (
            project,
            project.get("namespace_id") if project else None,
        ),
    )
    monkeypatch.setattr(
        cv, "subject_headers", lambda **kwargs: {"X-Subject-Token": "tok"}
    )


def _pending_capture_record(session_id="s-pending", cwd=None, text=None):
    cwd = cwd or Path("/tmp")
    text = text or "Session completed checks: 17 passed"
    record = cv._new_pending_record(session_id, cwd)
    record["session_end"] = {"reason": "exit", "at": cv._utcnow()}
    record["capture"] = {
        "text": text,
        "source": "explicit",
        "session_id": session_id,
        "capture_id": cv._capture_id(session_id, text),
        "chars": len(text),
    }
    assert cv._save_pending(record)
    return record


def _fake_hook_http(monkeypatch, post_impl=None, get_payload=None):
    calls = {"post": [], "get": []}

    def fake_post(path, body, headers=None, **opts):
        calls["post"].append(
            {"path": path, "body": body, "headers": headers, "opts": opts}
        )
        if post_impl:
            return post_impl(path, body, headers, **opts)
        if path == "/v1/memories":
            return {"id": "mem-1", "deduplicated": False}
        if path.endswith("/events"):
            return {"id": "evt-1"}
        return {}

    def fake_get(path, headers=None, **opts):
        calls["get"].append({"path": path, "headers": headers, "opts": opts})
        return (
            get_payload
            if get_payload is not None
            else {"items": [], "has_more": False}
        )

    monkeypatch.setattr(cv, "_post", fake_post)
    monkeypatch.setattr(cv, "_get", fake_get)
    return calls


def _hook_log_events():
    path = cv._state_dir() / "hook-events.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line).get("event")
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def test_hook_stop_records_pending_capture_and_logs(monkeypatch, tmp_path):
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "session_id": "s-stop",
                    "cwd": str(tmp_path),
                    "last_assistant_message": (
                        "final answer cv_live_secret Bearer abc"
                    ),
                    "transcript_path": "/tmp/transcript.json",
                }
            )
        ),
    )
    assert cv.cmd_hook_stop(argparse.Namespace()) == 0
    record = json.loads(cv._pending_path("s-stop").read_text())
    assert record["session_id"] == "s-stop"
    assert record["transcript_path"] == "/tmp/transcript.json"
    assert "cv_live_secret" not in record["last_assistant_message"]
    assert "Bearer abc" not in record["last_assistant_message"]
    assert "cv_live_[redacted]" in record["last_assistant_message"]
    assert "stop_recorded" in _hook_log_events()


def test_hook_session_end_builds_capture_from_devin_transcript(
    monkeypatch, tmp_path
):
    tdir = tmp_path / "transcripts"
    tdir.mkdir()
    (tdir / "s-transcript.json").write_text(
        json.dumps(
            {
                "session_id": "s-transcript",
                "steps": [
                    {"source": "user", "message": "verify the hook"},
                    {
                        "source": "agent",
                        "message": "hook verified",
                        "observation": {
                            "results": [
                                {"content": "17 passed in 0.08s\nExit code: 0"}
                            ]
                        },
                    },
                ],
            }
        )
    )
    monkeypatch.setattr(cv, "DEVIN_TRANSCRIPTS_DIR", tdir)
    monkeypatch.setattr(cv, "DEVIN_SESSIONS_DB", tmp_path / "none.db")
    monkeypatch.delenv("DEVIN_PROJECT_DIR", raising=False)
    _stub_hook_target(monkeypatch)
    calls = _fake_hook_http(monkeypatch)
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "session_id": "s-transcript",
                    "reason": "exit",
                    "cwd": str(tmp_path),
                }
            )
        ),
    )
    assert cv.cmd_hook_session_end(argparse.Namespace(summary=None)) == 0
    memory_posts = [c for c in calls["post"] if c["path"] == "/v1/memories"]
    assert len(memory_posts) == 1
    content = memory_posts[0]["body"]["content"]
    assert "Request:\nverify the hook" in content
    assert "17 passed in 0.08s" in content
    assert "hook verified" in content


def test_hook_session_end_persists_memory_and_event(monkeypatch, tmp_path):
    _stub_hook_target(monkeypatch)
    calls = _fake_hook_http(monkeypatch)
    summary = "Session completed integration checks: 17 passed"
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "session_id": "s-end",
                    "reason": "exit",
                    "cwd": str(tmp_path),
                }
            )
        ),
    )
    rc = cv.cmd_hook_session_end(argparse.Namespace(summary=summary))
    assert rc == 0

    record = json.loads(cv._pending_path("s-end").read_text())
    assert record["persisted"]["completed"] is True
    assert record["persisted"]["memory_id"] == "mem-1"
    assert record["persisted"]["event_id"] == "evt-1"

    memory_posts = [c for c in calls["post"] if c["path"] == "/v1/memories"]
    event_posts = [
        c for c in calls["post"] if c["path"] == "/v1/projects/p1/events"
    ]
    assert len(memory_posts) == 1
    assert len(event_posts) == 1
    capture_id = cv._capture_id("s-end", summary)
    assert memory_posts[0]["headers"]["Idempotency-Key"] == f"{capture_id}:memory"
    assert memory_posts[0]["body"]["metadata"]["capture_id"] == capture_id
    assert event_posts[0]["body"]["payload"]["capture_id"] == capture_id
    assert "17 passed" in memory_posts[0]["body"]["content"]

    events = _hook_log_events()
    assert "session_end" in events
    assert "persist_succeeded" in events
    assert "session_end_done" in events


def test_hook_session_end_retries_failed_memory_without_duplicate_event(
    monkeypatch, tmp_path
):
    _stub_hook_target(monkeypatch)
    _pending_capture_record("s-retry", cwd=tmp_path)
    state = {"memory_calls": 0, "event_posts": 0}

    def post_impl(path, body, headers=None, **opts):
        if path == "/v1/memories":
            state["memory_calls"] += 1
            if state["memory_calls"] == 1:
                raise cv.CvError("boom")
            return {"id": "mem-1", "deduplicated": False}
        if path.endswith("/events"):
            state["event_posts"] += 1
            return {"id": "evt-1"}
        return {}

    calls = _fake_hook_http(monkeypatch, post_impl=post_impl)
    record = json.loads(cv._pending_path("s-retry").read_text())

    first = cv._persist_pending_capture(record, trigger="retry")
    assert first["persisted"]["completed"] is False
    assert first["persisted"]["event_id"] == "evt-1"
    assert "memory: boom" in first["last_error"]

    second = cv._persist_pending_capture(first, trigger="retry")
    assert second["persisted"]["completed"] is True
    assert second["persisted"]["memory_id"] == "mem-1"
    assert second["persisted"]["event_id"] == "evt-1"
    assert state["memory_calls"] == 2
    assert state["event_posts"] == 1
    assert (
        len([c for c in calls["post"] if c["path"].endswith("/events")]) == 1
    )


def test_hook_session_end_duplicate_does_not_duplicate_records(monkeypatch, tmp_path):
    _stub_hook_target(monkeypatch)
    calls = _fake_hook_http(monkeypatch)
    summary = "duplicate-safe summary"
    stdin_payload = json.dumps(
        {"session_id": "s-dup", "reason": "exit", "cwd": str(tmp_path)}
    )
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_payload))
    assert cv.cmd_hook_session_end(argparse.Namespace(summary=summary)) == 0
    post_count = len(calls["post"])
    get_count = len(calls["get"])

    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_payload))
    assert cv.cmd_hook_session_end(argparse.Namespace(summary=summary)) == 0
    assert len(calls["post"]) == post_count
    assert len(calls["get"]) == get_count
    record = json.loads(cv._pending_path("s-dup").read_text())
    assert record["persisted"]["completed"] is True
    assert "persist_skipped" in _hook_log_events()


def test_session_start_flushes_pending_captures(monkeypatch, tmp_path):
    seen = []

    def fake_persist(record, *, trigger, timeout=None, max_attempts=None):
        seen.append(trigger)
        record["persisted"] = {"completed": True}
        return record

    monkeypatch.setattr(cv, "_persist_pending_capture", fake_persist)
    _pending_capture_record("s-old", cwd=tmp_path)
    result = cv._flush_pending_captures(
        current_session_id="s-new", current_cwd=tmp_path
    )
    assert result["persisted"] == 1
    assert seen == ["session_start_flush"]

    flush_calls = []
    monkeypatch.setattr(
        cv,
        "_flush_pending_captures",
        lambda **kwargs: flush_calls.append(kwargs) or {},
    )
    monkeypatch.setattr(cv, "_resolve_project_for_dir", lambda cwd: None)
    monkeypatch.setattr(cv, "subject_headers", lambda **kwargs: {})
    monkeypatch.setattr(
        cv,
        "_get",
        lambda path, headers=None, **opts: {
            "project": None,
            "memories": {"items": [{"content": "remember this", "tags": ["x"]}]},
        },
    )
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(
            json.dumps({"session_id": "s-new", "cwd": str(tmp_path)})
        ),
    )
    assert cv.cmd_hook_session_start(argparse.Namespace()) == 0
    assert flush_calls[0]["current_session_id"] == "s-new"


def test_ref_variants_cover_git_suffix():
    assert cv._ref_variants("https://github.com/o/r") == [
        "https://github.com/o/r",
        "https://github.com/o/r.git",
    ]
    assert cv._ref_variants("https://github.com/o/r.git") == [
        "https://github.com/o/r.git",
        "https://github.com/o/r",
    ]


def test_normalize_ref_handles_scp_style_git_url():
    assert cv._normalize_ref("git@github.com:org/repo.git") == "https://github.com/org/repo.git"
    assert cv._normalize_ref(" https://github.com/org/repo/ ") == "https://github.com/org/repo"


def test_format_briefing_renders_project_and_memories():
    payload = {
        "project": {
            "project": {"id": "p1", "name": "Demo", "status": "active"},
            "state": {
                "objective": "ship it",
                "next_actions": ["write tests"],
                "decisions": [{"title": "use postgres", "details": "already deployed"}],
            },
            "recent_events": [{"event_type": "note_added", "payload": {"summary": "hi"}}],
            "total_events": 1,
        },
        "memories": {"items": [{"content": "remember this", "tags": ["x"]}]},
        "memory_limit": 8,
    }
    out = cv.format_briefing(payload)
    assert "ContextVault briefing — Demo" in out
    assert "objective: ship it" in out
    assert "- use postgres: already deployed" in out
    assert "- write tests" in out
    assert "remember this [x]" in out


def test_format_briefing_without_project():
    out = cv.format_briefing({"project": None, "memories": {"items": []}})
    assert "no project resolved" in out
    assert "memories: none" in out


class _FakeResponse:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_request_env(monkeypatch):
    monkeypatch.setattr(cv, "api_url", lambda: "https://cv.test")
    monkeypatch.setattr(cv, "api_key", lambda: "cv_live_test")
    monkeypatch.setattr(cv.time, "sleep", lambda _s: None)


def test_request_retries_on_timeout_then_succeeds(monkeypatch):
    _patch_request_env(monkeypatch)
    calls = []

    def fake_urlopen(req, timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise TimeoutError("timed out")
        return _FakeResponse({"ok": True})

    monkeypatch.setattr(cv.urllib.request, "urlopen", fake_urlopen)
    status, payload = cv._request("GET", "/v1/ping")
    assert status == 200
    assert payload == {"ok": True}
    assert len(calls) == 2
    assert all(t >= 60 for t in calls)


def test_request_retries_on_503_but_not_400(monkeypatch):
    _patch_request_env(monkeypatch)

    def http_error(code):
        return urllib.error.HTTPError(
            "https://cv.test/x", code, "err", {}, io.BytesIO(b"{}")
        )

    calls = {"n": 0}

    def flaky(req, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise http_error(503)
        return _FakeResponse({"ok": True})

    monkeypatch.setattr(cv.urllib.request, "urlopen", flaky)
    assert cv._request("GET", "/v1/ping")[1] == {"ok": True}
    assert calls["n"] == 3

    calls["n"] = 0

    def bad_request(req, timeout):
        calls["n"] += 1
        raise http_error(400)

    monkeypatch.setattr(cv.urllib.request, "urlopen", bad_request)
    with pytest.raises(cv.CvError, match="HTTP 400"):
        cv._request("GET", "/v1/ping")
    assert calls["n"] == 1


def test_request_gives_up_after_max_attempts(monkeypatch):
    _patch_request_env(monkeypatch)
    calls = {"n": 0}

    def always_timeout(req, timeout):
        calls["n"] += 1
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cv.urllib.request, "urlopen", always_timeout)
    with pytest.raises(cv.CvError, match="cannot reach"):
        cv._request("GET", "/v1/ping")
    assert calls["n"] == cv.HTTP_MAX_ATTEMPTS
