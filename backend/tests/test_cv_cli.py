"""Unit tests for the stdlib-only `cv` CLI (cli/cv) — no server required."""

import importlib.machinery
import importlib.util
import json
from pathlib import Path

import pytest

CLI_PATH = Path(__file__).resolve().parents[2] / "cli" / "cv"

loader = importlib.machinery.SourceFileLoader("cv_cli", str(CLI_PATH))
spec = importlib.util.spec_from_loader("cv_cli", loader)
cv = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(cv)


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
