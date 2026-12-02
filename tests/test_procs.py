"""Tests for recognizing a reviewer process again: its ID plus its start
time, so a reused ID isn't mistaken for the same process."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

import pytest

from xreview import procs


@pytest.fixture
def sleeper():
    """A process in its own group that sleeps until killed."""
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=True,
    )
    yield proc
    procs.kill_group(proc.pid)
    proc.wait()


def test_a_running_process_is_recognized_by_id_and_start_time(sleeper):
    started = procs.identity(sleeper.pid)
    assert started
    assert procs.alive(sleeper.pid, started)
    assert procs.identity(sleeper.pid) == started


def test_a_reused_id_is_not_the_same_process(sleeper):
    # A later process with the same ID has a different start time.
    assert not procs.alive(sleeper.pid, "Thu Jan  1 00:00:00 1970")
    assert not procs.alive(sleeper.pid, None)


def test_an_exited_process_is_not_alive():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    started = procs.identity(proc.pid)
    proc.wait()
    assert procs.identity(proc.pid) is None
    assert not procs.alive(proc.pid, started)


def test_find_locates_a_process_by_its_command_line(tmp_path):
    marker = str(tmp_path / "run-folder-marker")
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)", marker],
        start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        found = None
        while found is None and time.monotonic() < deadline:
            found = procs.find(marker)
        assert found == (proc.pid, procs.identity(proc.pid))
        assert procs.find(str(tmp_path / "no-such-marker")) is None
    finally:
        procs.kill_group(proc.pid)
        proc.wait()


def orphan(seconds: float) -> int:
    """Start a process that isn't this test's child, as a reviewer left by
    a dead runner isn't, so init reaps it when it exits."""
    launcher = (
        "import subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', "
        f"'import time; time.sleep({seconds})'], start_new_session=True, "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print(p.pid)"
    )
    out = subprocess.run(
        [sys.executable, "-c", launcher], capture_output=True, text=True
    )
    return int(out.stdout)


def test_waiting_for_another_runners_process_ends_when_it_exits(
    monkeypatch,
):
    monkeypatch.setattr(procs, "OTHER_POLL_SECONDS", 0.05)
    pid = orphan(2)
    started = procs.identity(pid)
    lines = []
    began = time.monotonic()
    procs.wait_for_other(pid, started, time.time() + 10, 0.1, lines.append)
    assert time.monotonic() - began < 5
    assert not procs.alive(pid, started)
    assert lines, "no progress was reported while waiting"


def test_waiting_past_the_deadline_kills_the_process(sleeper, monkeypatch):
    monkeypatch.setattr(procs, "OTHER_POLL_SECONDS", 0.05)
    started = procs.identity(sleeper.pid)
    with pytest.raises(procs.TimedOut):
        procs.wait_for_other(
            sleeper.pid, started, time.time() + 0.3, 10, lambda _: None
        )
    assert sleeper.wait(timeout=5) == -signal.SIGKILL


def test_a_call_alone_is_reported_as_it_starts(tmp_path):
    seen = []
    call = procs.alone(
        lambda calls: calls.start(
            [sys.executable, "-c", "import sys; print(sys.stdin.read())"],
            "the prompt\n",
            tmp_path,
            tmp_path,
            timeout=10,
            progress_every=10,
            progress=lambda _: None,
            on_start=lambda pid, started: seen.append((pid, started)),
        )
    )
    assert call.code == 0 and not call.timed_out and not call.stopped
    ((pid, started),) = seen
    assert pid != os.getpid() and started
    assert (tmp_path / "prompt.md").read_text() == "the prompt\n"
    assert (tmp_path / "events.jsonl").read_text() == "the prompt\n\n"


def test_a_ps_that_cant_run_recognizes_no_process(monkeypatch, sleeper):
    def refused(*args, **kwargs):
        raise PermissionError(1, "Operation not permitted", "/bin/ps")

    monkeypatch.setattr(procs.subprocess, "run", refused)
    assert procs.identity(sleeper.pid) is None
    assert not procs.alive(sleeper.pid, "anything")
    assert procs.find("anything") is None


# --- several calls in one loop ----------------------------------------------


def script(tmp_path, name: str, code: str) -> list[str]:
    path = tmp_path / f"{name}.py"
    path.write_text(code)
    return [sys.executable, str(path)]


def folder(tmp_path, name: str):
    path = tmp_path / name
    path.mkdir()
    return path


def start(calls, tmp_path, name, code, timeout=10, every=10, progress=None):
    return calls.start(
        script(tmp_path, name, code),
        "",
        tmp_path,
        folder(tmp_path, f"run-{name}"),
        timeout=timeout,
        progress_every=every,
        progress=progress or (lambda _: None),
    )


SLEEP = "import sys, time\ntime.sleep({seconds})\nsys.exit({code})\n"


def test_two_calls_are_reported_as_they_start_and_run_at_once(tmp_path):
    seen = []
    with procs.Calls() as calls:
        for name in ("a", "b"):
            calls.start(
                script(tmp_path, name, SLEEP.format(seconds=1, code=0)),
                "",
                tmp_path,
                folder(tmp_path, f"run-{name}"),
                timeout=10,
                progress_every=10,
                progress=lambda _: None,
                on_start=lambda pid, started: seen.append((pid, started)),
            )
        a, b = calls.calls
        assert [pid for pid, _ in seen] == [a.pid, b.pid]
        assert all(procs.alive(pid, started) for pid, started in seen)
        calls.wait()


def test_the_wait_ends_with_each_calls_exit_code(tmp_path):
    with procs.Calls() as calls:
        quick = start(calls, tmp_path, "a", SLEEP.format(seconds=0, code=3))
        slow = start(calls, tmp_path, "b", SLEEP.format(seconds=1, code=5))
        ended = []
        calls.wait(on_exit=lambda call: ended.append(call))
    assert (quick.code, slow.code) == (3, 5)
    assert ended == [quick, slow]
    assert not quick.timed_out and not slow.timed_out


def test_a_call_past_its_own_limit_is_killed_while_the_other_runs_on(
    tmp_path,
):
    began = time.monotonic()
    with procs.Calls() as calls:
        stuck = start(
            calls, tmp_path, "a", SLEEP.format(seconds=60, code=0), 0.3
        )
        other = start(calls, tmp_path, "b", SLEEP.format(seconds=1.5, code=0))
        calls.wait()
    assert stuck.timed_out and stuck.code == -signal.SIGKILL
    assert other.code == 0 and not other.timed_out
    assert time.monotonic() - began >= 1.5


CHILD = (
    "import subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-c', 'import time; "
    "time.sleep(60)'])\n"
    "open(sys.argv[1], 'w').write(str(child.pid))\n"
    "time.sleep(60)\n"
)


def test_a_stop_signal_kills_every_group_and_raises_stopped(
    tmp_path, process_gone
):
    import threading

    files = [tmp_path / "child-a", tmp_path / "child-b"]

    def stop_once_started():
        deadline = time.monotonic() + 10
        while not all(f.exists() for f in files):
            if time.monotonic() > deadline:
                return
            time.sleep(0.02)
        os.kill(os.getpid(), signal.SIGTERM)

    with pytest.raises(procs.Stopped, match="SIGTERM"):
        with procs.Calls() as calls:
            for name, child in zip("ab", files):
                calls.start(
                    [*script(tmp_path, name, CHILD), str(child)],
                    "",
                    tmp_path,
                    folder(tmp_path, f"run-{name}"),
                    timeout=30,
                    progress_every=30,
                    progress=lambda _: None,
                )
            threading.Thread(target=stop_once_started).start()
            calls.wait()
    assert [call.stopped for call in calls.calls] == ["SIGTERM", "SIGTERM"]
    for call, child in zip(calls.calls, files):
        assert process_gone(call.pid)
        assert process_gone(int(child.read_text()))
    assert signal.getsignal(signal.SIGTERM) == signal.SIG_DFL


def test_each_call_gets_its_own_progress(tmp_path):
    fast, slow = [], []
    with procs.Calls() as calls:
        start(
            calls,
            tmp_path,
            "a",
            SLEEP.format(seconds=1, code=0),
            10,
            0.1,
            fast.append,
        )
        start(
            calls,
            tmp_path,
            "b",
            SLEEP.format(seconds=1, code=0),
            10,
            0.4,
            slow.append,
        )
        calls.wait()
    assert len(fast) >= 5 and 1 <= len(slow) <= 3
    assert all(b - a >= 0.4 for a, b in zip(slow, slow[1:]))


def test_a_stop_during_on_exit_takes_effect_after_it(tmp_path):
    finished = []

    def on_exit(call):
        if call is quick:
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.2)  # the stop waits for this
            finished.append(call)

    with pytest.raises(procs.Stopped):
        with procs.Calls() as calls:
            quick = start(
                calls, tmp_path, "a", SLEEP.format(seconds=0, code=0)
            )
            slow = start(
                calls, tmp_path, "b", SLEEP.format(seconds=30, code=0)
            )
            calls.wait(on_exit)
    assert finished == [quick] and quick.stopped is None
    assert slow.stopped == "SIGTERM"


@pytest.fixture
def delivered():
    """SIGTERMs this process's own handler received."""
    seen = []
    previous = signal.signal(
        signal.SIGTERM, lambda signum, frame: seen.append(signum)
    )
    yield seen
    signal.signal(signal.SIGTERM, previous)


def test_a_stop_after_the_last_call_ends_is_delivered_not_raised(
    tmp_path, delivered
):
    def on_exit(call):
        if call is slow:
            os.kill(os.getpid(), signal.SIGTERM)

    with procs.Calls() as calls:
        quick = start(calls, tmp_path, "a", SLEEP.format(seconds=0, code=0))
        slow = start(calls, tmp_path, "b", SLEEP.format(seconds=0.5, code=0))
        calls.wait(on_exit)
    assert (quick.code, slow.code) == (0, 0)
    assert quick.stopped is None and slow.stopped is None
    assert delivered == [signal.SIGTERM]


def test_a_stop_after_a_lone_call_ends_is_delivered(
    tmp_path, delivered, monkeypatch
):
    real_sleep = time.sleep
    started = []

    def sleep(seconds):
        real_sleep(seconds)
        if started and started[0].ended and not delivered:
            os.kill(os.getpid(), signal.SIGTERM)

    def begin(calls):
        started.append(
            start(calls, tmp_path, "a", SLEEP.format(seconds=0, code=0))
        )
        return started[0]

    monkeypatch.setattr(procs.time, "sleep", sleep)
    call = procs.alone(begin)
    assert call.code == 0 and call.stopped is None
    assert delivered == [signal.SIGTERM]
