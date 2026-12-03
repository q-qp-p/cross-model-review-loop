# Portions adapted from claudex-loop
# (https://github.com/chaseai-yt/claudex-loop @ 8cf5e2c), Copyright (c) 2026
# Chase AI, MIT License. See THIRD_PARTY_NOTICES.md.
"""Tests for the Codex adapter, run in-process against the fake codex."""

from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from xreview.providers import codex

SESSION = "01a11457-66e5-73e3-8c89-991f3b54c198"
RESPONSE = "Finding 1: nothing real.\n\nFAKE-RESPONSE-BODY\n"


@pytest.fixture
def run_dir(repo) -> Path:
    path = repo.tmp / "run"
    path.mkdir()
    return path


@pytest.fixture
def call(repo, run_dir, monkeypatch):
    """Run codex.start, or codex.resume given a session, in run_dir.

    The fake codex logs each call to codex-calls.jsonl in the test's folder.
    """

    def run(
        case: str = "ok",
        session: str | None = None,
        prompt: str = "Review this.\n",
        **env: str,
    ):
        env = {
            "PATH": repo.env["PATH"],
            "FAKE_CODEX_CASE": case,
            "FAKE_CODEX_LOG": str(repo.tmp / "codex-calls.jsonl"),
            **env,
        }
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        if session:
            return codex.resume(session, prompt, repo.path, run_dir)
        return codex.start(prompt, repo.path, run_dir)

    return run


def last_call(repo) -> dict:
    log = repo.tmp / "codex-calls.jsonl"
    return json.loads(log.read_text().splitlines()[-1])


def test_start_sends_stdin_read_only_and_returns_session(repo, run_dir, call):
    assert call(prompt="Line 1\nLine 2\n") == (SESSION, RESPONSE)
    logged = last_call(repo)
    assert logged["argv"] == [
        "exec",
        "-s",
        "read-only",
        "-c",
        'approval_policy="never"',
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    assert logged["stdin"] == "Line 1\nLine 2\n"
    assert Path(logged["cwd"]) == repo.path


def test_resume_keeps_read_only_and_the_explicit_session(repo, run_dir, call):
    assert call(session=SESSION) == RESPONSE
    logged = last_call(repo)
    assert logged["argv"] == [
        "exec",
        "resume",
        SESSION,
        "-c",
        'sandbox_mode="read-only"',
        "-c",
        'approval_policy="never"',
        "--json",
        "-o",
        str(run_dir / "response.md"),
        "-",
    ]
    assert Path(logged["cwd"]) == repo.path


def test_wrong_session_is_refused_as_uncertain(call):
    with pytest.raises(codex.CallUncertain, match="different session"):
        call("wrong_thread", session=SESSION)


@pytest.mark.parametrize(
    "case, message",
    [
        ("no_thread", "0 thread.started"),
        ("bad_uuid", "valid session UUID"),
        ("dup_thread", "2 thread.started"),
        ("dup_completed", "2 turn.completed"),
        ("incomplete", "0 turn.completed"),
        ("nonjson", "isn't JSON"),
        ("empty", "empty response"),
    ],
)
def test_a_missing_or_unreadable_result_is_uncertain(
    run_dir, call, case, message
):
    with pytest.raises(codex.CallUncertain, match=message):
        call(case)
    assert (run_dir / "events.jsonl").exists()


def test_a_turn_codex_reports_as_failed_is_failed(call):
    with pytest.raises(codex.CallFailed, match="failed turn: quota exceeded"):
        call("turn_failed")


def test_error_event_followed_by_completion_is_accepted(call):
    assert call("nonfatal_error") == (SESSION, RESPONSE)


def test_nonzero_exit_before_the_turn_is_failed_with_the_stderr_tail(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("exit")
    lines = str(caught.value).splitlines()
    assert "Codex exited with code 7. Last lines of stderr:" in lines
    assert lines[-20:-18] == ["stderr line 7", "stderr line 8"]
    assert lines[-1] == "Authentication failed"
    assert "stderr line 6" not in lines


def test_nonzero_exit_after_the_turn_started_is_uncertain(call):
    with pytest.raises(codex.CallUncertain, match="started the turn"):
        call("exit_after_start")


def test_a_refused_second_writer_is_failed(call):
    with pytest.raises(codex.CallFailed, match="another Codex process"):
        call("active_writer", session=SESSION)


def test_timeout_kills_the_process_group(
    repo, call, monkeypatch, process_gone
):
    pids = repo.tmp / "pids"
    monkeypatch.setattr(codex, "TIMEOUT_SECONDS", 1)
    with pytest.raises(codex.CallUncertain, match="timed out"):
        call("timeout", FAKE_CODEX_PIDS=str(pids))
    for pid in map(int, pids.read_text().split()):
        assert process_gone(pid), f"process {pid} survived"


def test_progress_lines_show_only_time_and_commands_run(
    call, monkeypatch, capsys
):
    monkeypatch.setattr(codex, "PROGRESS_SECONDS", 0.25)
    assert call("slow") == (SESSION, RESPONSE)
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) >= 2, lines
    for line in lines:
        assert re.search(
            r"^xreview: Codex still working — 0m \ds, "
            r"(0 commands|1 command) run$",
            line,
        ), line
    assert lines[-1].endswith(", 1 command run")


def test_codex_missing_is_failed(repo, call):
    with pytest.raises(codex.CallFailed, match="not found"):
        call(PATH=str(repo.tools))


def test_codex_that_cant_be_started_is_failed(repo, call):
    broken = repo.tmp / "broken-bin"
    broken.mkdir()
    (broken / "codex").write_text("#!/nonexistent/interpreter\n")
    (broken / "codex").chmod(0o755)
    with pytest.raises(codex.CallFailed, match="couldn't be started"):
        call(PATH=f"{broken}:{repo.tools}")


# --- the start and finish halves ---------------------------------------------


@pytest.mark.parametrize(
    "case, error, message",
    [
        ("ok", None, None),
        ("exit", codex.CallFailed, "exited with code 7"),
        ("exit_after_start", codex.CallUncertain, "started the turn"),
        ("timeout", codex.CallUncertain, "timed out after"),
    ],
)
def test_the_finish_half_reads_how_the_call_ended(
    repo, run_dir, monkeypatch, case, error, message
):
    from xreview import procs

    monkeypatch.setattr(codex, "TIMEOUT_SECONDS", 1)
    monkeypatch.setenv("PATH", repo.env["PATH"])
    monkeypatch.setenv("FAKE_CODEX_CASE", case)
    with procs.Calls() as calls:
        started = codex.launch(calls, "Review this.\n", repo.path, run_dir)
        calls.wait()
    if error is None:
        assert codex.finish(started, run_dir) == (SESSION, RESPONSE)
        return
    with pytest.raises(error, match=message):
        codex.finish(started, run_dir)


def test_a_turn_reported_as_failed_is_failed_whatever_the_exit_code(call):
    # codex-cli 0.160.1 exits 1 after reporting turn.failed.
    with pytest.raises(codex.CallFailed, match="reported a failed turn"):
        call("turn_failed_exit")


def test_a_turn_that_also_completed_isnt_taken_as_failed(run_dir):
    events = [
        {"type": "turn.started"},
        {"type": "turn.failed", "error": {"message": "x"}},
        {"type": "turn.completed"},
    ]
    (run_dir / "events.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events)
    )
    assert codex.failed_turn(run_dir) is None


REFUSED = (
    "The 'gpt-6.2-sol' model is not supported when using Codex with a "
    "ChatGPT account."
)


def test_a_failed_turn_gives_the_apis_own_words(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("turn_failed_exit")
    assert str(caught.value) == f"Codex reported a failed turn: {REFUSED}"


def test_a_silent_exit_shows_codexs_last_reported_error(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("silent_error")
    assert str(caught.value) == (
        "Codex exited with code 1. Last lines of stderr: (none)\n"
        "Codex's last reported error: Something went wrong."
    )


def test_the_last_reported_error_follows_the_stderr_tail(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("exit_with_errors")
    assert str(caught.value).splitlines() == [
        "Codex exited with code 7. Last lines of stderr:",
        "stderr line 1",
        "stderr line 2",
        "Codex's last reported error: Something went wrong.",
    ]


@pytest.mark.parametrize(
    "given, shown",
    [
        ('{"type":"error","error":{"message":"No model."}}', "No model."),
        ('{"message":"Rate limited."}', "Rate limited."),
        ("Plain words.", "Plain words."),
        ('["not", "an object"]', '["not", "an object"]'),
    ],
)
def test_an_api_error_in_json_is_cut_down_to_its_message(given, shown):
    assert codex.plain(given) == shown


def test_a_config_warning_isnt_shown_as_the_error(call):
    with pytest.raises(codex.CallFailed) as caught:
        call("only_warning")
    assert str(caught.value) == (
        "Codex exited with code 1. Last lines of stderr: (none)"
    )
