"""Tests for xreview run, through bin/xreview against real temporary git
repos with the fake codex and the fake claude. There are no model calls.

They cover the order of the calls, one Session B throughout, and what a
restart does with a step an earlier run left pending: it uses an answer
that's on disk, waits for a reviewer that's still running, and otherwise
stops as uncertain until an explicit retry.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import signal
import subprocess
import time

import pytest

from xreview import cli
from xreview.runner import join

ROOT = Path(__file__).resolve().parents[1]
XREVIEW = ROOT / "bin" / "xreview"
# Code review's texts as last approved. A deliberate change to one updates
# its copy in the same commit.
RELEASED = ROOT / "tests" / "fixtures" / "code-review"
SESSION = "01a11457-66e5-73e3-8c89-991f3b54c198"  # the fake codex's thread
ANSWERS = {
    "claude": {
        "own-review": "FAKE-OWN-REVIEW",
        "rebuttal": "FAKE-REBUTTAL",
        "plan": "FAKE-PLAN",
        "decision-copy": "NONE",
    },
    "codex": {
        "codex-review": "FAKE-CODEX-REVIEW",
        "codex-response": "FAKE-CODEX-RESPONSE",
    },
}
HEADINGS = [
    "Reviewer prompt — sent to Codex",
    "Step 2 — Codex review",
    "Step 2 — Claude's own review",
    "Step 3 — Claude rebuttal — sent to Codex",
    "Step 4 — Codex response",
    "Step 5 — Claude final plan",
]


class Review:
    """A prepared review, of the commits or of spec, with a valid prompt and
    handoff, and helpers to run xreview on it against the fakes."""

    def __init__(self, repo, spec: Path | None = None):
        self.repo = repo
        if spec is None:
            self.path = repo.prepare()
            repo.write_prompt(self.path, cli.simplification_block())
        else:
            self.path = repo.prepare_spec(spec)
            repo.write_spec_prompt(self.path, f"`{spec}`")
        self.name = self.path.name
        (self.path / "claude-handoff.md").write_text("Handoff.\n")
        self.codex_log = repo.tmp / "codex-calls.jsonl"
        self.claude_log = repo.tmp / "claude-calls.jsonl"

    def env(self, **extra: str) -> dict[str, str]:
        return {
            **self.repo.env,
            "FAKE_CODEX_LOG": str(self.codex_log),
            "FAKE_CLAUDE_LOG": str(self.claude_log),
            "FAKE_CLAUDE_ANSWERS": json.dumps(ANSWERS["claude"]),
            "FAKE_CODEX_ANSWERS": json.dumps(ANSWERS["codex"]),
            **extra,
        }

    def xreview(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(XREVIEW), *args],
            cwd=self.repo.path,
            env=self.env(**env),
            capture_output=True,
            text=True,
        )

    def run(self, *flags: str, **env: str) -> subprocess.CompletedProcess:
        return self.xreview("run", self.name, *flags, **env)

    def background(self, *flags: str, **env: str) -> subprocess.Popen:
        return subprocess.Popen(
            [str(XREVIEW), "run", self.name, *flags],
            cwd=self.repo.path,
            env=self.env(**env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def calls(self, who: str) -> list[dict]:
        log = self.claude_log if who == "claude" else self.codex_log
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text().splitlines()]

    def counts(self) -> tuple[int, int]:
        return len(self.calls("claude")), len(self.calls("codex"))

    def transcript(self) -> str:
        return (self.path / "transcript.md").read_text()

    def headings(self) -> list[str]:
        """The transcript's own section headings: each is followed by its
        italic timestamp line, which a recorded reply's headings aren't."""
        return re.findall(r"^## (.+)\n_[^\n]*_$", self.transcript(), re.M)

    def run_state(self) -> dict:
        return json.loads((self.path / "run-state.json").read_text())

    def step(self, key: str) -> dict:
        return self.run_state()["steps"].get(key, {})

    def wait_for_reviewer(self, key: str, timeout: float = 15) -> int:
        """The process ID of the reviewer working on step key, once it's
        recorded."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                pid = self.step(key).get("pid")
            except (FileNotFoundError, ValueError):
                pid = None
            if pid:
                return pid
            time.sleep(0.05)
        raise AssertionError(f"no reviewer started for {key}")


@pytest.fixture
def review(repo) -> Review:
    return Review(repo)


def write_spec(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    spec = folder / "retry.md"
    spec.write_text("# Retry plan\n\nRetry twice, then stop.\n")
    return spec.resolve()


@pytest.fixture
def spec_review(repo) -> Review:
    """A review of a spec outside the repo."""
    return Review(repo, write_spec(repo.tmp / "specs"))


def kill(pid: int) -> None:
    try:
        import os

        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def resend_note() -> str:
    return (ROOT / "templates/runner/resend-note.md").read_text().rstrip("\n")


def first_turn(review, *notes: str) -> str:
    """A code review's first Session B message, from the saved texts."""
    parts = [
        (RELEASED / "runner/session-b-header.md").read_text(),
        f"The review folder is `.reviews/{review.name}/`. First read "
        f"`.reviews/{review.name}/claude-handoff.md` and everything it "
        "lists. Then do this step:",
        *notes,
        (RELEASED / "runner/own-review.md").read_text(),
    ]
    return "\n\n".join(part.rstrip("\n") for part in parts) + "\n"


# --- the normal path ---------------------------------------------------------


def test_a_run_reaches_claudes_plan_in_order(review):
    result = review.run()
    assert result.returncode == 0, result.stderr
    setup, own, rebuttal, plan, copy = review.calls("claude")
    assert len(review.calls("codex")) == 2
    assert "--no-session-persistence" in setup["argv"]
    assert own["new"]
    assert not rebuttal["new"] and not plan["new"] and not copy["new"]
    assert {c["session"] for c in (own, rebuttal, plan, copy)} == {
        own["session"]
    }
    assert all(
        call["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
        for call in review.calls("claude")
    )
    assert review.headings() == HEADINGS
    assert "FAKE-PLAN" in (review.path / "report.md").read_text()
    report = review.path / "report.md"
    assert result.stdout == (
        f"The review is at a stop, with no open decisions. Report: {report}\n"
    )
    assert review.run_state()["stopped"] is True


def test_each_message_carries_what_its_step_needs(review):
    review.run()
    state = json.loads((review.path / "state.json").read_text())
    _, own, rebuttal, plan, _ = review.calls("claude")
    assert own["prompt"] == first_turn(review)
    step3 = cli.fill(cli.read_template("code/step3-claude-rebuttal"), state)
    assert rebuttal["prompt"] == step3.rstrip("\n") + "\n\nFAKE-CODEX-REVIEW\n"
    step5 = cli.fill(cli.read_template("code/step5-claude-plan"), state)
    assert plan["prompt"] == step5.rstrip("\n") + "\n\nFAKE-CODEX-RESPONSE\n"
    first, second = review.calls("codex")
    prompt = (review.path / "reviewer-prompt.md").read_text()
    assert first["stdin"] == prompt
    assert second["stdin"] == cli.compose(
        ["code/step4-reviewer-response"], state, "FAKE-REBUTTAL"
    )
    assert second["argv"][:3] == ["exec", "resume", SESSION]


def test_a_review_started_on_0_3_0_runs_as_code(review):
    path = review.path / "state.json"
    state = json.loads(path.read_text())
    del state["type"]
    path.write_text(json.dumps(state))
    result = review.run()
    assert result.returncode == 0, result.stderr
    _, own, rebuttal = review.calls("claude")[:3]
    assert own["prompt"] == first_turn(review)
    step3 = cli.fill(cli.read_template("code/step3-claude-rebuttal"), state)
    assert rebuttal["prompt"] == step3.rstrip("\n") + "\n\nFAKE-CODEX-REVIEW\n"


def test_session_b_gets_the_repos_own_instruction_files(repo):
    repo.commit("CLAUDE.md", "Use tabs.\n```sh\nmake test\n```\n", "Add rules")
    (repo.path / "docs").mkdir()
    head = repo.commit("docs/AGENTS.md", "DOCS-RULES\n", "Add docs rules")
    (repo.path / "CLAUDE.local.md").write_text("PRIVATE-NOTE\n")
    review = Review(repo)
    repo.write_prompt(
        review.path, cli.simplification_block(), (repo.base, head)
    )
    result = review.run()
    assert result.returncode == 0, result.stderr
    own = review.calls("claude")[1]["prompt"]
    template = (RELEASED / "runner/repo-instructions.md").read_text()
    shown = "`CLAUDE.md`:\n\n````\nUse tabs.\n```sh\nmake test\n```\n````"
    assert own == first_turn(review, template.replace("{files}", shown))
    assert "DOCS-RULES" not in own and "PRIVATE-NOTE" not in own


def test_without_instruction_files_the_first_message_is_unchanged(review):
    review.run()
    own = review.calls("claude")[1]["prompt"]
    assert own == first_turn(review)
    assert "instruction files" not in own


def flag_value(call: dict, flag: str) -> str | None:
    argv = call["argv"]
    return argv[argv.index(flag) + 1] if flag in argv else None


def test_session_b_starts_with_the_developers_model_choices(review, repo):
    config = repo.tmp / "my-claude"
    config.mkdir()
    (config / "settings.json").write_text(
        json.dumps(
            {
                "model": "claude-sonnet-5",
                "modelSettings": {"claude-sonnet-5": {"effortLevel": "high"}},
                "effortLevel": "low",
                "sandbox": {"excludedCommands": ["git *"]},
            }
        )
    )
    result = review.run(CLAUDE_CONFIG_DIR=str(config))
    assert result.returncode == 0, result.stderr
    setup, *turns = review.calls("claude")
    for call in (setup, *turns):
        given = call["settings"]
        assert given["model"] == "claude-sonnet-5"
        assert given["modelSettings"] == {
            "claude-sonnet-5": {"effortLevel": "high"}
        }
        assert "effortLevel" not in given
        assert "excludedCommands" not in given["sandbox"]
        assert flag_value(call, "--effort") is None
    # The model setup reported keeps the rest of the review on one model.
    assert flag_value(setup, "--model") is None
    assert {flag_value(call, "--model") for call in turns} == {
        "claude-sonnet-5"
    }
    assert review.run_state()["session_b"]["reported"] == "claude-sonnet-5"


def test_a_model_and_effort_given_reach_every_turn(review):
    result = review.run("--claude-model", "opus-x", "--claude-effort", "max")
    assert result.returncode == 0, result.stderr
    (review.path / "inbox").mkdir(exist_ok=True)
    (review.path / "inbox" / "1.txt").write_text("Is it safe?\n")
    asked = review.xreview("ask-claude", review.name, "--file", "inbox/1.txt")
    assert asked.returncode == 0, asked.stderr
    for call in review.calls("claude"):
        assert flag_value(call, "--model") == "opus-x"
        assert flag_value(call, "--effort") == "max"


def test_a_different_model_once_session_b_started_is_refused(review):
    review.run()
    before = review.counts()
    result = review.run("--claude-model", "other-model")
    assert result.returncode == 1
    assert "can't change once its session has started" in result.stderr
    assert "fake-default-model" in result.stderr
    assert review.counts() == before
    same = review.run("--claude-model", "fake-default-model")
    assert same.returncode == 0, same.stderr


@pytest.mark.parametrize("case", ["write_allowed", "write_refused_by_rule"])
def test_a_sandbox_that_doesnt_refuse_a_repo_write_stops_the_review(
    review, case
):
    result = review.run(FAKE_CLAUDE_CASES=json.dumps({"setup-check": case}))
    assert result.returncode == 3, result.stderr
    assert review.calls("codex") == []
    assert not list(review.path.glob("runs/*/probe"))


def test_run_at_a_stop_reports_it_and_sends_nothing(review):
    review.run()
    before = review.counts()
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert "at a stop" in result.stdout
    assert review.counts() == before


# --- a crash at each point ---------------------------------------------------


@pytest.mark.parametrize("key", ["run:rebuttal", "run:plan"])
def test_a_crash_before_a_claude_call_is_uncertain_and_nothing_is_resent(
    review, key
):
    assert review.run(XREVIEW_TEST_CRASH=f"{key}:before").returncode == 137
    before = review.counts()
    result = review.run()
    assert result.returncode == 4, result.stderr
    assert "may have run" in result.stderr
    assert "--retry-uncertain" in result.stderr
    assert review.counts() == before
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr
    calls = review.calls("claude")
    resent = calls[2] if key == "run:rebuttal" else calls[3]
    assert resent["prompt"].startswith(resend_note() + "\n\n")
    # Step 3 and the plan resume the first turn's session, resent or not.
    assert calls[1]["session"] == calls[2]["session"] == calls[3]["session"]
    assert not calls[2]["new"] and not calls[3]["new"]
    assert review.headings() == HEADINGS


@pytest.mark.parametrize("point", ["after", "saved"])
def test_a_claude_answer_on_disk_after_a_crash_is_used(review, point):
    result = review.run(XREVIEW_TEST_CRASH=f"run:plan:{point}")
    assert result.returncode == 137
    claude_before, codex_before = review.counts()
    result = review.run()
    assert result.returncode == 0, result.stderr
    # The plan isn't asked again; only the decision copy follows it.
    assert review.counts() == (claude_before + 1, codex_before)
    assert review.headings() == HEADINGS
    assert "FAKE-PLAN" in (review.path / "report.md").read_text()


@pytest.mark.parametrize("key", ["run:codex-review", "run:codex-response"])
def test_a_codex_answer_on_disk_after_a_crash_is_used(review, key):
    assert review.run(XREVIEW_TEST_CRASH=f"{key}:after").returncode == 137
    result = review.run()
    assert result.returncode == 0, result.stderr
    # Each Codex step was sent once: the crashed one isn't repeated.
    assert len(review.calls("codex")) == 2
    assert review.headings() == HEADINGS
    state = json.loads((review.path / "state.json").read_text())
    assert state["reviewer_session_id"] == SESSION


# --- a reviewer that outlives its runner -------------------------------------


@pytest.mark.parametrize(
    "key, sleeps",
    [
        ("run:plan", {"FAKE_CLAUDE_SLEEPS": json.dumps({"plan": 4})}),
        (
            "run:codex-response",
            {"FAKE_CODEX_SLEEPS": json.dumps({"codex-response": 4})},
        ),
    ],
)
def test_a_reviewer_still_running_after_its_runner_died_is_waited_for(
    review, key, sleeps
):
    runner = review.background(**sleeps)
    review.wait_for_reviewer(key)
    kill(runner.pid)
    runner.wait()
    result = review.run(**sleeps)
    assert result.returncode == 0, result.stderr
    assert "from an earlier run; waiting for it to finish" in result.stderr
    # Setup check, own review, rebuttal, plan and copy; review and response:
    # none resent.
    assert review.counts() == (5, 2)
    assert review.headings() == HEADINGS


@pytest.mark.parametrize(
    "key, sleeps",
    [
        ("run:plan", {"FAKE_CLAUDE_SLEEPS": json.dumps({"plan": 30})}),
        (
            "run:codex-response",
            {"FAKE_CODEX_SLEEPS": json.dumps({"codex-response": 30})},
        ),
    ],
)
def test_a_reviewer_killed_with_its_runner_leaves_the_step_uncertain(
    review, key, sleeps, process_gone
):
    runner = review.background(**sleeps)
    reviewer = review.wait_for_reviewer(key)
    kill(runner.pid)
    kill(reviewer)
    runner.wait()
    assert process_gone(reviewer)
    before = review.counts()
    result = review.run()
    assert result.returncode == 4, result.stderr
    assert review.counts() == before
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr
    assert review.headings()[-1] == "Step 5 — Claude final plan"


def test_a_stop_signal_kills_the_reviewer_and_leaves_the_step_uncertain(
    review, process_gone
):
    sleeps = {"FAKE_CODEX_SLEEPS": json.dumps({"codex-response": 30})}
    runner = review.background(**sleeps)
    reviewer = review.wait_for_reviewer("run:codex-response")
    runner.send_signal(signal.SIGTERM)
    _, stderr = runner.communicate(timeout=15)
    assert runner.returncode == 4, stderr
    assert "Traceback" not in stderr
    assert process_gone(reviewer)
    assert not (review.path / "run.lock").exists()
    assert "## Step 4 — Codex response (UNCERTAIN)" in review.transcript()
    assert review.run().returncode == 4
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr


# --- failed, uncertain and refused calls -------------------------------------


def test_a_failed_call_is_retried_by_a_plain_rerun(review):
    cases = json.dumps({"plan": "startup_fail"})
    result = review.run(FAKE_CLAUDE_CASES=cases)
    assert result.returncode == 3, result.stderr
    assert "## Step 5 — Claude final plan (FAILED)" in review.transcript()
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert review.headings()[-1] == "Step 5 — Claude final plan"


def test_an_uncertain_call_is_resent_only_on_request(review):
    cases = json.dumps({"plan": "error_after_work"})
    result = review.run(FAKE_CLAUDE_CASES=cases)
    assert result.returncode == 4, result.stderr
    assert "## Step 5 — Claude final plan (UNCERTAIN)" in review.transcript()
    before = review.counts()
    assert review.run().returncode == 4
    assert review.counts() == before
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr
    resent_plan = review.calls("claude")[-2]
    assert resent_plan["prompt"].startswith(resend_note())


def test_a_resent_first_turn_starts_a_new_session(review):
    cases = json.dumps({"own-review": "error_after_work"})
    assert review.run(FAKE_CLAUDE_CASES=cases).returncode == 4
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr
    _, first, resent, rebuttal, plan, _ = review.calls("claude")
    assert first["new"] and resent["new"]
    assert resent["session"] != first["session"]
    for later in (rebuttal, plan):
        assert later["session"] == resent["session"] and not later["new"]


def test_a_failed_setup_check_stops_before_any_codex_call(review):
    cases = json.dumps({"setup-check": "mode_default"})
    result = review.run(FAKE_CLAUDE_CASES=cases)
    assert result.returncode == 3, result.stderr
    assert "Auto mode isn't available" in result.stderr
    assert review.calls("codex") == []
    result = review.run()
    assert result.returncode == 0, result.stderr


# --- one command at a time ---------------------------------------------------


def test_a_second_command_is_refused_while_one_runs(review):
    sleeps = json.dumps({"codex-review": 3})
    runner = review.background(FAKE_CODEX_SLEEPS=sleeps)
    review.wait_for_reviewer("run:codex-review")
    result = review.run()
    assert result.returncode == 1
    assert "another xreview command" in result.stderr
    assert runner.wait(timeout=30) == 0


def test_a_lock_left_by_a_dead_command_is_cleared(review):
    (review.path / "run.lock").write_text(
        json.dumps({"pid": 999999, "started": "Thu Jan  1 00:00:00 1970"})
    )
    result = review.run()
    assert result.returncode == 0, result.stderr


# --- the tree check ----------------------------------------------------------


def test_a_tracked_edit_during_a_claude_call_rejects_its_answer(repo, review):
    cases = json.dumps({"plan": "edit_tracked"})
    result = review.run(FAKE_CLAUDE_CASES=cases)
    assert result.returncode == 3, result.stderr
    assert "Restore the tree before any retry." in result.stderr
    assert "## Step 5 — Claude final plan (FAILED)" in review.transcript()
    repo.git("checkout", "--", "a.txt")
    result = review.run()
    assert result.returncode == 0, result.stderr


def test_uncommitted_changes_stop_the_run_before_any_call(repo, review):
    (repo.path / "a.txt").write_text("edited\n")
    result = review.run()
    assert result.returncode == 1
    assert "stash them to keep this review" in result.stderr
    assert review.counts() == (0, 0)


def test_a_bad_reviewer_prompt_stops_the_run_before_any_call(review):
    (review.path / "reviewer-prompt.md").write_text("Review it.\n")
    result = review.run()
    assert result.returncode == 1
    assert "Simplification block" in result.stderr
    assert review.counts() == (0, 0)


# --- the open decisions and round 1 ----------------------------------------

COPY = (
    "### Decision 1: First\nFAKE-DESCRIPTION-ONE\n\n"
    "### Decision 2: Second\nFAKE-DESCRIPTION-TWO\n"
)
ROUND_HEADINGS = [
    "Decision round 1 — sent to Codex",
    "Decision round 1 — Codex ranking",
    "Decision round 1 — Claude ranking",
    "Decision round 1 — Claude merged options",
]


def with_decisions(review, **claude: str) -> dict[str, str]:
    """The env for a run whose plan has two open decisions. Codex keeps
    its sessions in CODEX_HOME, and every Claude call looks for readable
    copies of Codex's ranking."""
    home = review.repo.tmp / "codex-home"
    answers = {
        **ANSWERS["claude"],
        "decision-copy": COPY,
        "ranking": "FAKE-CLAUDE-RANKING",
        "merge": "@headings",
        "fix-up-r": "@headings",
        **claude,
    }
    roots = [
        str(review.path),
        str(home),
        review.repo.env["CLAUDE_CONFIG_DIR"],
        review.repo.env["CLAUDE_CODE_TMPDIR"],
    ]
    return {
        "CODEX_HOME": str(home),
        "FAKE_CLAUDE_ANSWERS": json.dumps(answers),
        "FAKE_CODEX_ANSWERS": json.dumps(
            {**ANSWERS["codex"], "codex-ranking": "FAKE-CODEX-RANKING"}
        ),
        "FAKE_LEAK_MARK": "FAKE-CODEX-RANKING",
        "FAKE_LEAK_ROOTS": json.dumps(roots),
    }


def claude_call(review, step: str) -> dict:
    """The last Claude call whose run folder's name holds step."""
    calls = [c for c in review.calls("claude") if step in c["argv"][-1]]
    return calls[-1]


def test_round_one_has_codex_rank_first_then_claude_blind_then_merge(review):
    result = review.run(**with_decisions(review))
    assert result.returncode == 0, result.stderr
    assert review.headings() == HEADINGS + ROUND_HEADINGS
    assert len(review.calls("codex")) == 3
    sent = review.calls("codex")[-1]["stdin"]
    state = json.loads((review.path / "state.json").read_text())
    assert sent == cli.compose(
        ["shared/decision-ranking", "shared/reviewer-guard"],
        state,
        COPY.rstrip("\n"),
    )
    assert "FAKE-CLAUDE-RANKING" not in sent
    ranking = claude_call(review, "ranking-r1")
    assert ranking["prompt"].endswith(COPY)
    assert "Rank these on your own." in ranking["prompt"]
    merge = claude_call(review, "merge-r1")
    assert "FAKE-CODEX-RANKING" in merge["prompt"]
    assert merge["prompt"].endswith(
        "This round covers these decisions:\n\n"
        "### Decision 1: First\n### Decision 2: Second\n"
    )
    assert "with 2 open decisions" in result.stdout


def test_claudes_ranking_turn_can_read_no_copy_of_codexs_ranking(review):
    assert review.run(**with_decisions(review)).returncode == 0
    home = (review.repo.tmp / "codex-home").resolve()
    ranking = claude_call(review, "ranking-r1")
    assert ranking["leaks"] == {"readable": [], "in_prompt": False}
    denied = ranking["settings"]["sandbox"]["filesystem"]["denyRead"]
    for path in (
        review.path / "runs",
        review.path / "transcript.md",
        home,
    ):
        assert str(path.resolve()) in denied
    rules = ranking["settings"]["permissions"]["deny"]
    assert f"Read(/{(review.path / 'runs').resolve()}/**)" in rules
    assert f"Read(/{(review.path / 'transcript.md').resolve()})" in rules
    assert f"Read(/{home}/**)" in rules
    # The copies exist; the turn just can't read them. The next turn can.
    assert (home / "sessions/rollout.jsonl").is_file()
    merge = claude_call(review, "merge-r1")
    assert merge["leaks"]["readable"] and merge["leaks"]["in_prompt"]
    later = merge["settings"]["sandbox"]["filesystem"]["denyRead"]
    assert str((review.path / "runs").resolve()) not in later


def test_the_report_keeps_the_plan_and_each_decisions_latest_options(
    review,
):
    assert review.run(**with_decisions(review)).returncode == 0
    report = (review.path / "report.md").read_text()
    assert report.startswith(f"# Review report — {review.name}\n\nFAKE-PLAN")
    assert "## Latest options for each open decision" in report
    for n, title in ((1, "First"), (2, "Second")):
        assert (
            f"### Decision {n}: {title}\n_From decision round 1_\n"
            f"FAKE-MERGED-{n}"
        ) in report
    state = review.run_state()["decisions"]
    assert {k: v["title"] for k, v in state.items()} == {
        "1": "First",
        "2": "Second",
    }


def test_no_open_decisions_skips_the_ranking_round(review):
    assert review.run().returncode == 0
    assert review.headings() == HEADINGS
    assert len(review.calls("codex")) == 2
    report = (review.path / "report.md").read_text()
    assert "Latest options" not in report


def test_a_merge_missing_a_decision_is_fixed_once(review):
    env = with_decisions(review, merge="@headings-but-last")
    result = review.run(**env)
    assert result.returncode == 0, result.stderr
    fix = claude_call(review, "fix-up-r1")
    assert "Missing: Decision 2." in fix["prompt"]
    assert "### Decision 1: First\n### Decision 2: Second" in fix["prompt"]
    report = (review.path / "report.md").read_text()
    assert "FAKE-MERGED-2" in report
    assert review.headings()[-1] == "Decision round 1 — Claude merged options"


def test_a_merge_still_missing_a_decision_stops_without_asking_codex_again(
    review,
):
    env = with_decisions(
        review,
        merge="@headings-but-last",
        **{"fix-up-r": "@headings-but-last"},
    )
    result = review.run(**env)
    assert result.returncode == 1
    assert "still doesn't have one `### Decision` heading" in result.stderr
    assert "Missing: Decision 2." in result.stderr
    assert (
        "Decision round 1 — Claude merged options (headings incomplete)"
        in review.headings()
    )
    codex_calls = len(review.calls("codex"))
    result = review.run(**with_decisions(review))
    assert result.returncode == 0, result.stderr
    assert len(review.calls("codex")) == codex_calls
    assert "FAKE-MERGED-2" in (review.path / "report.md").read_text()


def test_a_decision_copy_with_bad_numbers_is_renumbered(review):
    env = with_decisions(
        review,
        **{
            "decision-copy": "### Decision 1: A\nx\n\n### Decision 3: B\ny\n",
            "fix-up-decision": "### Decision 1: A\nx\n\n### Decision 2: B\ny",
        },
    )
    result = review.run(**env)
    assert result.returncode == 0, result.stderr
    fix = claude_call(review, "fix-up-decision")
    assert "### Decision 1: A\n### Decision 2: B" in fix["prompt"]
    assert (
        "Missing: Decision 2. Not in this round: Decision 3."
        in (fix["prompt"])
    )
    titles = {
        k: v["title"] for k, v in review.run_state()["decisions"].items()
    }
    assert titles == {"1": "A", "2": "B"}


def test_a_crash_before_claudes_ranking_keeps_it_blind_when_resent(review):
    env = with_decisions(review)
    crash = {"XREVIEW_TEST_CRASH": "round-1:claude-ranking:before"}
    assert review.run(**env, **crash).returncode == 137
    assert review.run(**env).returncode == 4
    result = review.run("--retry-uncertain", **env)
    assert result.returncode == 0, result.stderr
    ranking = claude_call(review, "ranking-r1")
    assert ranking["prompt"].startswith(resend_note())
    assert ranking["leaks"] == {"readable": [], "in_prompt": False}
    assert len(review.calls("codex")) == 3


# --- operations at a stop --------------------------------------------------

WORDS = (
    'Re decision #2 -- is `retry_after=0` ok?? I lean "no".\n'
    "Also: teh comment at sync.py:47 is wrong."
)


def ask(review, kind, n, words=WORDS, *flags, **env):
    """Write the words to inbox/<n>.txt and run kind on them."""
    inbox = review.path / "inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / f"{n}.txt").write_text(words)
    return review.xreview(
        kind, review.name, "--file", f"inbox/{n}.txt", *flags, **env
    )


@pytest.fixture
def stopped(review):
    """A review at its first stop, with two open decisions."""
    env = with_decisions(review)
    assert review.run(**env).returncode == 0
    review.decisions_env = env
    return review


def test_ask_claude_carries_the_words_unchanged_to_the_same_session(
    stopped,
):
    result = ask(stopped, "ask-claude", 1, **stopped.decisions_env)
    assert result.returncode == 0, result.stderr
    question = stopped.calls("claude")[-1]
    assert question["prompt"] == WORDS
    rebuttal = stopped.calls("claude")[2]
    assert question["session"] == rebuttal["session"] and not question["new"]
    headings = stopped.headings()
    assert headings[-2:] == [
        "Question 1 for Claude — your words",
        "Question 1 for Claude — answer",
    ]
    assert "## Question 1 for Claude — your words\n_" in stopped.transcript()
    assert WORDS in stopped.transcript()
    answer = stopped.path / "messages/ask-claude-1.md"
    assert result.stdout == (
        "Claude's answer to question 1:\n\nFAKE-CLAUDE-ANSWER\n\n"
        f"Saved in: {answer}\n"
    )


def test_a_long_answer_is_left_in_its_file(stopped):
    env = with_decisions(stopped, **{"question-1": "x" * 2500})
    result = ask(stopped, "ask-claude", 1, **env)
    assert result.returncode == 0, result.stderr
    answer = stopped.path / "messages/ask-claude-1.md"
    assert result.stdout == (
        "Claude's answer to question 1 is 2,500 characters, so it's in a "
        f"file: {answer}\n"
    )


def test_ask_codex_sends_every_decisions_latest_options_and_the_words(
    stopped,
):
    result = ask(stopped, "ask-codex", 1, **stopped.decisions_env)
    assert result.returncode == 0, result.stderr
    state = json.loads((stopped.path / "state.json").read_text())
    body = (
        "### Decision 1: First\nFAKE-MERGED-1\n\n"
        "### Decision 2: Second\nFAKE-MERGED-2\n\n"
        f"My question:\n\n{WORDS}"
    )
    sent = stopped.calls("codex")[-1]["stdin"]
    assert sent == cli.compose(
        ["shared/decision-followup-reviewer"], state, body
    )
    assert stopped.headings()[-4:] == [
        "Question 1 for Codex — your words",
        "Decision round 2 — sent to Codex",
        "Decision round 2 — Codex response",
        "Decision round 2 — Claude merged options",
    ]
    merge = claude_call(stopped, "merge-r2")
    assert (
        "Your own view is your latest Part 4 for these decisions."
        in (merge["prompt"])
    )
    assert "Claude merged Codex's reply into decisions 1 and 2" in (
        result.stdout
    )
    assert result.stdout.startswith(
        "Codex's answer to question 1:\n\nFAKE-CODEX-RESPONSE\n"
    )
    report = (stopped.path / "report.md").read_text()
    assert report.count("_From decision round 2_") == 2


def test_ask_codex_with_numbers_covers_only_those_decisions(stopped):
    result = ask(
        stopped,
        "ask-codex",
        1,
        WORDS,
        "--decisions",
        "2",
        **stopped.decisions_env,
    )
    assert result.returncode == 0, result.stderr
    sent = stopped.calls("codex")[-1]["stdin"]
    assert "### Decision 2: Second" in sent
    assert "### Decision 1: First" not in sent
    merge = claude_call(stopped, "merge-r2")
    assert merge["prompt"].endswith(
        "This round covers these decisions:\n\n### Decision 2: Second\n"
    )
    report = (stopped.path / "report.md").read_text()
    assert "### Decision 1: First\n_From decision round 1_" in report
    assert "### Decision 2: Second\n_From decision round 2_" in report
    assert "into decision 2 (decision round 2)" in result.stdout


def test_a_decision_that_doesnt_exist_is_refused_with_a_pointer_to_rank(
    stopped,
):
    before = stopped.counts()
    result = ask(stopped, "ask-codex", 1, WORDS, "--decisions", "2,5")
    assert result.returncode == 1
    assert "There's no decision 5. The open decisions are 1, 2." in (
        result.stderr
    )
    assert "use rank" in result.stderr
    assert stopped.counts() == before
    assert stopped.run_state()["counters"].get("ask-codex") is None


def test_ask_codex_with_no_open_decisions_sends_the_words_alone(review):
    assert review.run().returncode == 0
    result = ask(review, "ask-codex", 1)
    assert result.returncode == 0, result.stderr
    state = json.loads((review.path / "state.json").read_text())
    assert review.calls("codex")[-1]["stdin"] == cli.compose(
        ["shared/reviewer-question"], state, WORDS
    )
    assert review.headings()[-3:] == [
        "Question 1 for Codex — your words",
        "Question 1 for Codex — sent to Codex",
        "Question 1 for Codex — answer",
    ]
    assert len(review.calls("claude")) == 5  # no merge
    assert "Codex's answer to question 1:" in result.stdout


@pytest.mark.parametrize("where", ["messages", "absolute"])
def test_words_from_outside_the_inbox_are_refused(stopped, where):
    outside = stopped.path / "messages" / "x.md"
    outside.write_text("words\n")
    given = "messages/x.md" if where == "messages" else str(outside)
    before = stopped.counts()
    result = stopped.xreview("ask-claude", stopped.name, "--file", given)
    assert result.returncode == 1
    assert "--file must name a file in" in result.stderr
    assert stopped.counts() == before


def test_operations_before_the_first_stop_are_refused(review):
    result = ask(review, "ask-claude", 1)
    assert result.returncode == 1
    assert "hasn't reached its first stop" in result.stderr
    assert review.counts() == (0, 0)


def test_an_uncertain_question_is_resent_only_on_request(stopped):
    cases = {
        "FAKE_CLAUDE_CASES": json.dumps({"question-1": "error_after_work"})
    }
    env = {**stopped.decisions_env, **cases}
    assert ask(stopped, "ask-claude", 1, **env).returncode == 4
    before = stopped.counts()
    assert ask(stopped, "ask-claude", 1, **env).returncode == 4
    assert stopped.counts() == before
    result = ask(
        stopped,
        "ask-claude",
        1,
        WORDS,
        "--retry-uncertain",
        **stopped.decisions_env,
    )
    assert result.returncode == 0, result.stderr
    assert stopped.calls("claude")[-1]["prompt"] == (
        resend_note() + "\n\n" + WORDS + "\n"
    )


def test_moving_on_drops_an_uncertain_question_without_resending_it(
    stopped,
):
    cases = {
        "FAKE_CLAUDE_CASES": json.dumps({"question-1": "error_after_work"})
    }
    assert (
        ask(
            stopped, "ask-claude", 1, **stopped.decisions_env, **cases
        ).returncode
        == 4
    )
    result = ask(
        stopped,
        "ask-codex",
        2,
        "Another thing.",
        "--decisions",
        "1",
        **stopped.decisions_env,
    )
    assert result.returncode == 0, result.stderr
    assert "Question 1 for Claude was dropped." in result.stderr
    assert "Question 1 for Claude — dropped" in stopped.headings()
    questions = [
        c for c in stopped.calls("claude") if "question-1" in c["argv"][-1]
    ]
    assert len(questions) == 1
    assert stopped.run_state()["dropped"] == ["Question 1 for Claude"]


def test_a_question_whose_reviewer_outlived_its_runner_is_finished(stopped):
    sleeps = {"FAKE_CLAUDE_SLEEPS": json.dumps({"question-1": 4})}
    inbox = stopped.path / "inbox"
    inbox.mkdir()
    (inbox / "1.txt").write_text(WORDS)
    runner = subprocess.Popen(
        [str(XREVIEW), "ask-claude", stopped.name, "--file", "inbox/1.txt"],
        cwd=stopped.repo.path,
        env=stopped.env(**stopped.decisions_env, **sleeps),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stopped.wait_for_reviewer("ask-claude-1:claude")
    kill(runner.pid)
    runner.wait()
    result = ask(
        stopped,
        "ask-codex",
        2,
        "Next.",
        "--decisions",
        "1",
        **stopped.decisions_env,
    )
    assert result.returncode == 0, result.stderr
    assert "Question 1 for Claude finished after all" in result.stderr
    assert "Question 1 for Claude — answer" in stopped.headings()
    assert "Question 1 for Claude — dropped" not in stopped.headings()


def test_run_picks_up_a_pending_question(stopped):
    cases = {
        "FAKE_CLAUDE_CASES": json.dumps({"question-1": "error_after_work"})
    }
    assert (
        ask(
            stopped, "ask-claude", 1, **stopped.decisions_env, **cases
        ).returncode
        == 4
    )
    assert stopped.run(**stopped.decisions_env).returncode == 4
    result = stopped.run("--retry-uncertain", **stopped.decisions_env)
    assert result.returncode == 0, result.stderr
    assert "Claude's answer to question 1:" in result.stdout


def test_a_moved_head_ends_the_stops(repo, stopped):
    repo.commit("c.txt", "later\n", "Later commit")
    result = ask(stopped, "ask-claude", 1)
    assert result.returncode == 1
    assert "HEAD has moved since prepare" in result.stderr


def test_bad_decision_numbers_are_a_usage_error(stopped):
    result = ask(stopped, "ask-codex", 1, WORDS, "--decisions", "two")
    assert result.returncode == 2


# --- new decisions and Finalize ----------------------------------------------


def plan_with(groups: int, mark: str = "PLAN") -> str:
    items = "\n".join(
        f"### Group {i}: change {i}\n- Change: {mark} {i}"
        for i in range(1, groups + 1)
    )
    return (
        f"## User decisions\n1. First → option 1 — default accepted\n\n"
        f"## Implement now — one commit per group, in order\n{items}\n\n"
        "## Deferred\n- none\n\n## Dropped\n- none"
    )


def test_rank_describes_new_decisions_then_ranks_them_blind(stopped):
    env = with_decisions(
        stopped,
        **{"new-decision": "### Decision 3: Naming\nFAKE-NEW-DESCRIPTION"},
    )
    words = 'How should the field be named ("dead_letter" vs "undelivered")?'
    result = ask(stopped, "rank", 1, words, **env)
    assert result.returncode == 0, result.stderr
    describe = claude_call(stopped, "new-decision-r2")
    template = (RELEASED / "runner/new-decision.md").read_text()
    assert describe["prompt"] == (
        template.replace("{next}", "3").rstrip("\n") + f"\n\n{words}\n"
    )
    sent = stopped.calls("codex")[-1]["stdin"]
    assert sent.endswith(
        "### Decision 3: Naming\nFAKE-NEW-DESCRIPTION\n\n"
        f"My question:\n\n{words}\n"
    )
    assert "### Decision 1: First" not in sent
    ranking = claude_call(stopped, "ranking-r2")
    assert ranking["leaks"] == {"readable": [], "in_prompt": False}
    assert stopped.headings()[-5:] == [
        "Ranking request 1 — your words",
        "Decision round 2 — sent to Codex",
        "Decision round 2 — Codex ranking",
        "Decision round 2 — Claude ranking",
        "Decision round 2 — Claude merged options",
    ]
    report = (stopped.path / "report.md").read_text()
    assert "### Decision 1: First\n_From decision round 1_" in report
    assert "### Decision 3: Naming\n_From decision round 2_" in report
    assert "ranked new decision 3 (decision round 2)" in result.stdout


def test_rank_gives_several_new_decisions_the_next_numbers(stopped):
    env = with_decisions(
        stopped,
        **{
            "new-decision": "### Decision 1: A\nx\n\n### Decision 1: B\ny",
            "fix-up-new-decision": "### Decision 3: A\nx\n\n"
            "### Decision 4: B\ny",
        },
    )
    result = ask(stopped, "rank", 1, "Two new ones.", **env)
    assert result.returncode == 0, result.stderr
    fix = claude_call(stopped, "fix-up-new-decision")
    assert "### Decision 3: A\n### Decision 4: B" in fix["prompt"]
    titles = {
        k: v["title"] for k, v in stopped.run_state()["decisions"].items()
    }
    assert titles == {"1": "First", "2": "Second", "3": "A", "4": "B"}
    assert "ranked new decisions 3 and 4" in result.stdout


def test_finalize_records_the_plan_and_a_later_finalize_replaces_it(
    stopped,
):
    env = with_decisions(
        stopped,
        **{
            "finalize-1": plan_with(2, "ONE"),
            "finalize-2": plan_with(3, "TWO"),
        },
    )
    result = ask(stopped, "finalize", 1, "Take option 1 everywhere.", **env)
    assert result.returncode == 0, result.stderr
    decided = stopped.path / "decided-plan.md"
    assert decided.read_text() == plan_with(2, "ONE")
    assert result.stdout == (
        f"Decided plan: {decided} (2 groups). To implement it, run "
        f"/xreview:code-implement {stopped.name}.\n"
    )
    finalize = claude_call(stopped, "finalize-1")
    template = (RELEASED / "runner/finalize.md").read_text()
    assert finalize["prompt"] == (
        template.rstrip("\n") + "\n\nTake option 1 everywhere.\n"
    )
    # Questions and rounds still work after a Finalize.
    assert ask(stopped, "ask-claude", 2, "One more?", **env).returncode == 0
    result = ask(stopped, "finalize", 3, "Now option 2 on the first.", **env)
    assert result.returncode == 0, result.stderr
    assert decided.read_text() == plan_with(3, "TWO")
    assert stopped.headings().count("Decided Plan") == 2
    assert "(3 groups)" in result.stdout


def test_a_plan_over_15_groups_is_held_until_the_developer_chooses(stopped):
    env = with_decisions(
        stopped, **{"finalize-1": plan_with(16), "finalize-2": "PROCEED"}
    )
    result = ask(stopped, "finalize", 1, "Finalize.", **env)
    assert result.returncode == 0, result.stderr
    assert "This plan has 16 groups, more than 15" in result.stdout
    assert "1. Proceed with all 16 groups." in result.stdout
    assert not (stopped.path / "decided-plan.md").exists()
    assert "Decided Plan" not in stopped.headings()
    assert "Finalize 1 — held" in stopped.headings()
    result = ask(stopped, "finalize", 2, "1, proceed", **env)
    assert result.returncode == 0, result.stderr
    after = claude_call(stopped, "finalize-2")
    template = (RELEASED / "runner/finalize-after-hold.md").read_text()
    assert after["prompt"] == (
        template.replace("{count}", "16").rstrip("\n") + "\n\n1, proceed\n"
    )
    decided = stopped.path / "decided-plan.md"
    assert decided.read_text() == plan_with(16)
    assert stopped.headings().count("Decided Plan") == 1
    assert "(16 groups)" in result.stdout


def test_a_held_plan_can_be_revised_and_is_counted_again(stopped):
    env = with_decisions(
        stopped,
        **{
            "finalize-1": plan_with(17),
            "finalize-2": plan_with(16, "AGAIN"),
            "finalize-3": plan_with(12, "SMALLER"),
        },
    )
    assert ask(stopped, "finalize", 1, "Finalize.", **env).returncode == 0
    result = ask(stopped, "finalize", 2, "Defer some.", **env)
    assert "This plan has 16 groups" in result.stdout
    assert not (stopped.path / "decided-plan.md").exists()
    result = ask(stopped, "finalize", 3, "Defer more.", **env)
    assert "(12 groups)" in result.stdout
    assert (stopped.path / "decided-plan.md").read_text() == (
        plan_with(12, "SMALLER")
    )
    assert stopped.run_state()["held"] is None


def test_groups_are_counted_only_under_implement_now():
    from xreview import runner

    plan = plan_with(2) + "\n\n## Notes\n### Group 9: not counted"
    assert runner.groups(plan) == 2
    assert runner.groups("No sections.") == 0


# --- without decision rounds -------------------------------------------------

PLAN_ALONE = (
    "FAKE-PLAN\n\nPart 3 — Decisions\n1. First: FAKE-PART3-ONE\n"
    "2. Second: FAKE-PART3-TWO\n\n"
    "## Part 4 — Options for the open decisions (Claude)\n\n"
    "### Decision 1: First\nFAKE-CLAUDE-OPTIONS-1\n\n"
    "### Decision 2: Second\nFAKE-CLAUDE-OPTIONS-2\n"
)


def alone_env(review, **claude: str) -> dict[str, str]:
    return with_decisions(
        review,
        **{
            "plan": PLAN_ALONE,
            "decision-copy-q": "### Decision 1: First\nFAKE-COPIED-ONE",
            "decision-copy-q2": "### Decision 2: Second\nFAKE-COPIED-TWO",
            **claude,
        },
    )


def test_without_decision_rounds_the_plan_ends_with_claudes_own_part_4(
    review,
):
    result = review.run("--no-decision-rounds", **alone_env(review))
    assert result.returncode == 0, result.stderr
    template = (ROOT / "templates/runner/plan-part4-alone.md").read_text()
    plan = claude_call(review, "claude-plan")
    assert plan["prompt"].endswith(template)
    assert len(review.calls("claude")) == 4  # no decision copy or ranking
    assert len(review.calls("codex")) == 2
    assert review.headings() == HEADINGS
    report = (review.path / "report.md").read_text()
    assert "FAKE-CLAUDE-OPTIONS-2" in report
    assert "Latest options" not in report
    assert "with 2 open decisions" in result.stdout
    assert review.run_state()["no_decision_rounds"] is True


def test_codex_ranks_a_decision_only_claude_has_ranked(review):
    env = alone_env(review)
    assert review.run("--no-decision-rounds", **env).returncode == 0
    result = ask(review, "ask-codex", 1, WORDS, "--decisions", "1", **env)
    assert result.returncode == 0, result.stderr
    copy = claude_call(review, "decision-copy-q1")
    assert "Part 3 descriptions of decisions 1 only" in copy["prompt"]
    sent = review.calls("codex")[-1]["stdin"]
    state = json.loads((review.path / "state.json").read_text())
    assert sent == cli.compose(
        ["shared/decision-ranking", "shared/reviewer-guard"],
        state,
        f"### Decision 1: First\nFAKE-COPIED-ONE\n\nMy question:\n\n{WORDS}",
    )
    assert not any(
        "ranking-r" in c["argv"][-1] for c in review.calls("claude")
    )
    merge = claude_call(review, "merge-r2")
    assert (
        "Your own view is your Part 4 in the Step 5 plan." in (merge["prompt"])
    )
    report = (review.path / "report.md").read_text()
    assert "### Decision 1: First\n_From decision round 2_" in report
    assert "### Decision 2: Second\n_" not in report
    assert result.stdout.startswith(
        "Codex's ranking of decision 1 (decision round 2):"
    )


def test_a_question_on_both_kinds_of_decision_ranks_first_then_follows_up(
    review,
):
    env = alone_env(review)
    assert review.run("--no-decision-rounds", **env).returncode == 0
    assert (
        ask(
            review, "ask-codex", 1, WORDS, "--decisions", "1", **env
        ).returncode
        == 0
    )
    result = ask(review, "ask-codex", 2, "Both, please.", **env)
    assert result.returncode == 0, result.stderr
    headings = review.headings()
    assert headings.index("Decision round 3 — Codex ranking") < (
        headings.index("Decision round 4 — Codex response")
    )
    ranking_sent = review.calls("codex")[-2]["stdin"]
    assert "### Decision 2: Second\nFAKE-COPIED-TWO" in ranking_sent
    follow_up_sent = review.calls("codex")[-1]["stdin"]
    assert "### Decision 1: First\nFAKE-MERGED-1" in follow_up_sent
    report = (review.path / "report.md").read_text()
    assert "### Decision 1: First\n_From decision round 4_" in report
    assert "### Decision 2: Second\n_From decision round 3_" in report
    assert "(decision rounds 3 and 4)" in result.stdout


def test_part_4_headings_out_of_sequence_are_fixed_in_the_plan(review):
    bad = PLAN_ALONE.replace("### Decision 2:", "### Decision 3:")
    env = alone_env(review, plan=bad, **{"fix-up-plan": PLAN_ALONE})
    result = review.run("--no-decision-rounds", **env)
    assert result.returncode == 0, result.stderr
    assert "Step 5 — Claude final plan — headings fixed" in review.headings()
    titles = {
        k: v["title"] for k, v in review.run_state()["decisions"].items()
    }
    assert titles == {"1": "First", "2": "Second"}
    report = (review.path / "report.md").read_text()
    assert "### Decision 2: Second" in report
    assert "### Decision 3:" not in report


def test_a_retried_operation_keeps_its_numbers(stopped):
    env = stopped.decisions_env
    question = {"FAKE_CLAUDE_CASES": json.dumps({"question-1": "no_result"})}
    assert ask(stopped, "ask-claude", 1, **env, **question).returncode == 4
    assert (
        ask(
            stopped, "ask-claude", 1, WORDS, "--retry-uncertain", **env
        ).returncode
        == 0
    )
    round_two = {"FAKE_CODEX_CASES": json.dumps({"round-2": "incomplete"})}
    assert (
        ask(stopped, "ask-codex", 2, "Again?", **env, **round_two).returncode
        == 4
    )
    assert (
        ask(
            stopped, "ask-codex", 2, "Again?", "--retry-uncertain", **env
        ).returncode
        == 0
    )
    counters = stopped.run_state()["counters"]
    assert (counters["ask-claude"], counters["ask-codex"]) == (1, 1)
    assert counters["round"] == 2
    headings = stopped.headings()
    assert "Question 1 for Claude — answer" in headings
    assert "Decision round 2 — Codex response (attempt 2)" in headings
    assert not any(h.startswith("Decision round 3") for h in headings)
    assert not any(h.startswith("Question 2") for h in headings)


# --- what Session B may read -------------------------------------------------


def other_scratch_folder(repo) -> Path:
    """Another session's scratch folder for this repo, which Session B's
    turns block."""
    import os as _os

    from xreview.providers import claude as _claude

    root = Path(repo.env["CLAUDE_CODE_TMPDIR"]).resolve()
    folder = (
        root
        / f"claude-{_os.getuid()}"
        / _claude.slug(repo.path.resolve())
        / "33333333-3333-4333-8333-333333333333"
        / "scratchpad"
    )
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def other_scratch(review, name: str) -> Path:
    """A file in another session's scratch folder for this repo."""
    path = other_scratch_folder(review.repo) / name
    path.write_text("x\n")
    return path


def readable(call: dict, path: Path) -> bool:
    denied = call["settings"]["sandbox"]["filesystem"]["denyRead"]
    return not any(path.resolve().is_relative_to(Path(p)) for p in denied)


def test_files_the_handoff_names_are_shared_and_their_neighbors_arent(
    review,
):
    shared = other_scratch(review, "break_sync.py")
    hidden = other_scratch(review, "mutate.py")
    (review.path / "claude-handoff.md").write_text(
        f"Read these:\n- {shared} (the script behind finding 2)\n"
    )
    assert review.run().returncode == 0
    for call in review.calls("claude")[1:]:  # every Session B turn
        assert readable(call, shared)
        assert not readable(call, hidden)


def test_a_file_named_in_your_words_is_shared_from_then_on(stopped):
    named = other_scratch(stopped, "notes.md")
    words = f"Ask about this: look at `{named}`, please."
    env = stopped.decisions_env
    assert ask(stopped, "ask-claude", 1, words, **env).returncode == 0
    assert readable(stopped.calls("claude")[-1], named)
    assert ask(stopped, "ask-claude", 2, "And again?", **env).returncode == 0
    assert readable(stopped.calls("claude")[-1], named)


def test_other_reviews_are_blocked_but_this_one_isnt(repo, review):
    earlier = repo.path / ".reviews" / "an-earlier-review"
    earlier.mkdir()
    (earlier / "transcript.md").write_text("old\n")
    assert review.run().returncode == 0
    for call in review.calls("claude")[1:]:
        assert not readable(call, earlier / "transcript.md")
        assert readable(call, review.path / "claude-handoff.md")


# --- decision lists with missing or malformed headings ----------------------


def titles_of(review) -> dict[str, str]:
    return {k: v["title"] for k, v in review.run_state()["decisions"].items()}


def test_a_decision_copy_without_proper_headings_gets_one_fix_up(review):
    env = with_decisions(
        review,
        **{
            "decision-copy": "## Decision 1: A\nx\n\n## Decision 2: B\ny\n",
            "fix-up-decision": "### Decision 1: A\nx\n\n### Decision 2: B\ny",
        },
    )
    result = review.run(**env)
    assert result.returncode == 0, result.stderr
    fix = claude_call(review, "fix-up-decision")
    assert "It has no `### Decision <n>: <title>` heading." in fix["prompt"]
    assert (
        "`### Decision 1: <title>`, `### Decision 2: <title>` and so on"
        in fix["prompt"]
    )
    assert titles_of(review) == {"1": "A", "2": "B"}
    assert claude_call(review, "ranking-r1")


def test_new_decisions_numbered_out_of_sequence_stop_after_one_fix_up(
    stopped,
):
    bad = "### Decision 3: A\nx\n\n### Decision 5: B\ny"
    env = with_decisions(
        stopped, **{"new-decision": bad, "fix-up-new-decision": bad}
    )
    result = ask(stopped, "rank", 1, "Two new ones.", **env)
    assert result.returncode == 1
    assert "still doesn't have one `### Decision` heading" in result.stderr
    assert titles_of(stopped) == {"1": "First", "2": "Second"}


def test_new_decisions_without_headings_are_fixed_to_the_next_numbers(
    stopped,
):
    env = with_decisions(
        stopped,
        **{
            "new-decision": "Two new decisions: naming, and a timeout.",
            "fix-up-new-decision": "### Decision 3: Naming\nx\n\n"
            "### Decision 4: Timeout\ny",
        },
    )
    result = ask(stopped, "rank", 1, "Two new ones.", **env)
    assert result.returncode == 0, result.stderr
    fix = claude_call(stopped, "fix-up-new-decision")
    assert (
        "`### Decision 3: <title>`, `### Decision 4: <title>`"
        in (fix["prompt"])
    )
    assert titles_of(stopped) == {
        "1": "First",
        "2": "Second",
        "3": "Naming",
        "4": "Timeout",
    }


def test_a_part_4_in_prose_gets_one_fix_up(review):
    prose = PLAN_ALONE.replace("### Decision", "Decision")
    env = alone_env(review, plan=prose, **{"fix-up-plan": PLAN_ALONE})
    result = review.run("--no-decision-rounds", **env)
    assert result.returncode == 0, result.stderr
    assert claude_call(review, "fix-up-plan")
    assert titles_of(review) == {"1": "First", "2": "Second"}


def test_a_plan_that_says_it_has_no_decisions_needs_no_fix_up(review):
    env = alone_env(review, plan="FAKE-PLAN\n\nNO OPEN DECISIONS\n")
    result = review.run("--no-decision-rounds", **env)
    assert result.returncode == 0, result.stderr
    assert "with no open decisions" in result.stdout
    assert not any("fix-up" in c["argv"][-1] for c in review.calls("claude"))
    template = (ROOT / "templates/runner/plan-part4-alone.md").read_text()
    assert template.rstrip("\n").endswith(
        "end your reply with a line that says exactly: NO OPEN DECISIONS"
    )


def test_a_plan_with_neither_headings_nor_the_line_stops_after_a_fix_up(
    review,
):
    env = alone_env(
        review, plan="FAKE-PLAN\n", **{"fix-up-plan": "FAKE-PLAN again\n"}
    )
    result = review.run("--no-decision-rounds", **env)
    assert result.returncode == 1
    assert claude_call(review, "fix-up-plan")


# --- finishing an operation the developer moved on from ---------------------


def answers_with(env: dict, **answers: str) -> dict:
    """env with more fake Claude answers, by part of the run folder's
    name."""
    merged = {**json.loads(env["FAKE_CLAUDE_ANSWERS"]), **answers}
    return {**env, "FAKE_CLAUDE_ANSWERS": json.dumps(merged)}


def crash_then_move_on(review, env, kind, words, step, *flags):
    """Run kind, killed right after the reviewer answered step, then ask
    Claude something else. Returns that run and the reviewer calls the
    move made."""
    crashed = ask(
        review,
        kind,
        1,
        words,
        *flags,
        XREVIEW_TEST_CRASH=f"{step}:after",
        **env,
    )
    assert crashed.returncode == 137, crashed.stderr
    before = review.counts()
    moved = ask(review, "ask-claude", 9, "Something else.", **env)
    assert moved.returncode == 0, moved.stderr
    claude_calls, codex_calls = review.counts()
    # Only the new question is sent.
    assert (claude_calls - before[0], codex_calls - before[1]) == (1, 0)
    return moved


def test_a_finished_finalize_is_recorded_when_you_move_on(stopped):
    env = answers_with(stopped.decisions_env, finalize=plan_with(2))
    moved = crash_then_move_on(
        stopped, env, "finalize", "Defaults.", "finalize-1:claude"
    )
    assert "Finalize 1 finished after all" in moved.stderr
    assert (stopped.path / "decided-plan.md").read_text() == plan_with(2)
    assert "Decided Plan" in stopped.headings()


def test_a_finished_plan_over_15_groups_is_held_when_you_move_on(stopped):
    env = answers_with(stopped.decisions_env, finalize=plan_with(16))
    moved = crash_then_move_on(
        stopped, env, "finalize", "Defaults.", "finalize-1:claude"
    )
    assert "Finalize 1 finished after all" in moved.stderr
    assert stopped.run_state()["held"]["groups"] == 16
    assert not (stopped.path / "decided-plan.md").exists()


def test_a_finished_merge_updates_the_report_when_you_move_on(stopped):
    moved = crash_then_move_on(
        stopped, stopped.decisions_env, "ask-codex", "Again?", "round-2:merge"
    )
    assert "Question 1 for Codex finished after all" in moved.stderr
    report = (stopped.path / "report.md").read_text()
    assert "_From decision round 2_" in report


def test_a_finished_merge_with_bad_headings_is_dropped_unfixed(stopped):
    env = answers_with(
        stopped.decisions_env, **{"merge-r2": "@headings-but-last"}
    )
    moved = crash_then_move_on(
        stopped, env, "ask-codex", "Again?", "round-2:merge"
    )
    assert "Question 1 for Codex was dropped" in moved.stderr
    assert not any(
        "fix-up-r2" in c["argv"][-1] for c in stopped.calls("claude")
    )
    assert (
        "_From decision round 2_"
        not in (stopped.path / "report.md").read_text()
    )


def test_a_ranking_round_with_only_its_copy_finished_is_dropped(review):
    env = alone_env(review)
    assert review.run("--no-decision-rounds", **env).returncode == 0
    moved = crash_then_move_on(
        review, env, "ask-codex", "Rank it.", "ask-codex-1:decision-copy"
    )
    assert "Question 1 for Codex was dropped" in moved.stderr
    assert "finished after all" not in moved.stderr


# --- spec reviews ------------------------------------------------------------


def edit_plan(edits: int) -> str:
    items = "\n".join(
        f"### Edit {i}: Section {i}\n- Change: say {i}"
        for i in range(1, edits + 1)
    )
    return (
        "## User decisions\n1. First → option 1 — default accepted\n\n"
        f"## Revise now — edits in order, one per section\n{items}\n\n"
        "## Deferred to implementation\n- none\n\n## Dropped\n- none"
    )


def test_a_spec_review_sends_the_spec_prompts(spec_review):
    result = spec_review.run()
    assert result.returncode == 0, result.stderr
    state = json.loads((spec_review.path / "state.json").read_text())
    _, own, rebuttal, plan, _ = spec_review.calls("claude")
    texts = [
        cli.fill(cli.read_template(name), state).replace(
            "{name}", spec_review.name
        )
        for name in (
            "runner/session-b-header",
            "runner/first-turn",
            "runner/own-review",
        )
    ]
    assert own["prompt"] == join(*texts)
    assert texts[0].startswith(
        "You are Session B, a fresh Claude session in a cross-model spec "
        "review."
    )
    assert "look for problems in the spec on your own." in texts[2]
    step3 = cli.read_template("spec/step3-claude-rebuttal").rstrip("\n")
    assert rebuttal["prompt"] == f"{step3}\n\nFAKE-CODEX-REVIEW\n"
    step5 = cli.read_template("spec/step5-claude-plan").rstrip("\n")
    assert plan["prompt"] == f"{step5}\n\nFAKE-CODEX-RESPONSE\n"
    first, second = spec_review.calls("codex")
    assert (
        first["stdin"] == (spec_review.path / "reviewer-prompt.md").read_text()
    )
    assert second["stdin"] == cli.compose(
        ["spec/step4-reviewer-response"], state, "FAKE-REBUTTAL"
    )
    assert spec_review.headings() == HEADINGS


def test_a_spec_finalize_records_any_number_of_edits_without_a_hold(
    spec_review,
):
    answers = {
        **ANSWERS["claude"],
        "finalize-1": edit_plan(16),
        "finalize-2": edit_plan(1),
    }
    env = {"FAKE_CLAUDE_ANSWERS": json.dumps(answers)}
    assert spec_review.run(**env).returncode == 0
    result = ask(spec_review, "finalize", 1, "Defaults for the rest.", **env)
    assert result.returncode == 0, result.stderr
    decided = spec_review.path / "decided-plan.md"
    assert decided.read_text() == edit_plan(16)
    assert result.stdout == (
        f"Decided plan: {decided} (16 edits). To revise the spec, run "
        f"/xreview:spec-revise {spec_review.name}.\n"
    )
    finalize = claude_call(spec_review, "finalize-1")
    template = cli.read_template("spec/finalize").rstrip("\n")
    assert finalize["prompt"] == f"{template}\n\nDefaults for the rest.\n"
    assert spec_review.run_state()["held"] is None
    result = ask(spec_review, "finalize", 2, "Only the first.", **env)
    assert "(1 edit). To revise the spec" in result.stdout


def test_edits_are_counted_only_under_revise_now():
    from xreview import runner

    plan = edit_plan(3) + "\n\n## Notes\n### Edit 9: not counted"
    assert runner.edits(plan) == 3
    assert runner.groups(plan) == 0


def test_the_spec_stays_readable_to_session_b_in_a_blocked_folder(repo):
    spec = write_spec(other_scratch_folder(repo))
    neighbor = spec.with_name("neighbor.md")
    neighbor.write_text("x\n")
    review = Review(repo, spec)
    assert review.run().returncode == 0
    for call in review.calls("claude")[1:]:  # every Session B turn
        assert readable(call, spec)
        assert not readable(call, neighbor)


def test_a_spec_changed_before_a_call_stops_the_run(spec_review):
    spec = Path(
        json.loads((spec_review.path / "state.json").read_text())["spec"]
    )
    spec.write_text("Edited after prepare.\n")
    result = spec_review.run()
    assert result.returncode == 1
    assert "The spec has changed since the review started" in result.stderr
    assert spec_review.counts() == (0, 0)


def test_a_spec_changed_during_a_call_rejects_its_answer(spec_review):
    spec = Path(
        json.loads((spec_review.path / "state.json").read_text())["spec"]
    )
    cases = json.dumps({"rebuttal": "edit_spec"})
    result = spec_review.run(FAKE_CLAUDE_CASES=cases, FAKE_SPEC=str(spec))
    assert result.returncode == 3, result.stderr
    assert "The spec has changed since the review started" in result.stderr
    assert "copy that file back to" in result.stderr
    assert "## Step 3 — Claude rebuttal (FAILED)" in spec_review.transcript()
    shutil.copyfile(spec_review.path / "spec-reviewed.md", spec)
    result = spec_review.run()
    assert result.returncode == 0, result.stderr


# --- Session B's own review, alongside Codex's -------------------------------

OWN = "Step 2 — Claude's own review"
MARK = "FAKE-FIRST-REVIEW-MARK"


def own_calls(review) -> list[dict]:
    return [c for c in review.calls("claude") if "own-review" in c["argv"][-1]]


def wait_for(check, timeout: float = 15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            found = check()
        except (FileNotFoundError, ValueError, KeyError):
            found = None
        if found:
            return found
        time.sleep(0.05)
    raise AssertionError("timed out waiting")


def test_codex_and_claude_review_at_the_same_time(review):
    from xreview import procs

    runner = review.background(
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 2}),
        FAKE_CLAUDE_SLEEPS=json.dumps({"own-review": 2}),
    )
    codex = wait_for(lambda: review.step("run:codex-review").get("pid"))
    claude = wait_for(lambda: review.step("run:own-review").get("pid"))
    started = (
        review.step("run:codex-review")["started"],
        review.step("run:own-review")["started"],
    )
    assert procs.alive(codex, started[0]) and procs.alive(claude, started[1])
    assert runner.wait(timeout=60) == 0
    setup, own = review.calls("claude")[:2]
    assert "--no-session-persistence" in setup["argv"]
    assert own["new"] and "-claude-own-review/" in own["argv"][-1]
    assert review.headings() == HEADINGS


@pytest.mark.parametrize("slower", ["codex-review", "own-review"])
def test_codexs_review_comes_first_whichever_finishes_first(review, slower):
    variable = (
        "FAKE_CODEX_SLEEPS" if "codex" in slower else "FAKE_CLAUDE_SLEEPS"
    )
    result = review.run(**{variable: json.dumps({slower: 1.5})})
    assert result.returncode == 0, result.stderr
    done = re.findall(r"^xreview: (Step 2 — .+?): done", result.stderr, re.M)
    labels = {"codex-review": "Step 2 — Codex review", "own-review": OWN}
    assert done[-1] == labels[slower]
    assert review.headings() == HEADINGS
    own = (review.path / "messages/02-own-review.md").read_text()
    assert own == "FAKE-OWN-REVIEW"
    for call in review.calls("codex"):
        assert "FAKE-OWN-REVIEW" not in call["stdin"]


def test_claudes_own_review_is_held_while_codex_works(review):
    runner = review.background(
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 3})
    )
    held = wait_for(
        lambda: review.step("run:own-review").get("status") == "done"
        and review.step("run:own-review")
    )
    assert review.step("run:codex-review")["status"] == "launched"
    assert held["held"] is True
    assert not (review.path / "messages/02-own-review.md").exists()
    assert "FAKE-OWN-REVIEW" not in review.transcript()
    response = review.path / held["run"] / "response.md"
    assert response.read_text() == "FAKE-OWN-REVIEW"
    assert runner.wait(timeout=60) == 0
    assert review.step("run:own-review")["held"] is False
    assert review.headings() == HEADINGS


def test_when_codex_fails_claudes_review_stays_held_until_its_retry(review):
    result = review.run(FAKE_CODEX_CASES=json.dumps({"codex-review": "exit"}))
    assert result.returncode == 3, result.stderr
    held = review.step("run:own-review")
    assert held["status"] == "done" and held["held"] is True
    assert not (review.path / "messages/02-own-review.md").exists()
    assert "FAKE-OWN-REVIEW" not in review.transcript()
    assert len(review.calls("claude")) == 2  # the setup check, the own review
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert len(own_calls(review)) == 1
    headings = review.headings()
    retried = headings.index("Step 2 — Codex review (attempt 2)")
    assert headings[retried + 1] == OWN
    assert len(review.calls("codex")) == 3  # the review twice, the response


def test_when_claudes_review_fails_codexs_is_kept_and_step_3_waits(review):
    cases = json.dumps({"own-review": "startup_fail"})
    result = review.run(FAKE_CLAUDE_CASES=cases)
    assert result.returncode == 3, result.stderr
    text = review.transcript()
    assert "## Step 2 — Codex review\n" in text
    assert f"## {OWN} (FAILED)" in text
    assert not any("rebuttal" in c["argv"][-1] for c in review.calls("claude"))
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert len(review.calls("codex")) == 2  # the review once, the response
    assert len(own_calls(review)) == 2


def test_a_held_review_left_by_a_crash_is_recorded_without_resending(review):
    sleeps = {"FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 3})}
    crash = {"XREVIEW_TEST_CRASH": "run:own-review:saved"}
    assert review.run(**sleeps, **crash).returncode == 137
    assert review.step("run:own-review")["held"] is True
    result = review.run(**sleeps)
    assert result.returncode == 0, result.stderr
    assert "from an earlier run; waiting for it to finish" in result.stderr
    assert len(own_calls(review)) == 1
    assert len(review.calls("codex")) == 2
    assert review.headings() == HEADINGS


def first_reviews_env(review, **extra: str) -> dict[str, str]:
    """Codex's review carries MARK, Codex keeps its sessions in CODEX_HOME,
    and every Claude call looks for readable copies of MARK."""
    home = review.repo.tmp / "codex-home"
    roots = [
        str(review.path),
        str(home),
        review.repo.env["CLAUDE_CONFIG_DIR"],
        review.repo.env["CLAUDE_CODE_TMPDIR"],
    ]
    answers = {**ANSWERS["codex"], "codex-review": f"FAKE-CODEX-REVIEW {MARK}"}
    return {
        "CODEX_HOME": str(home),
        "FAKE_CODEX_ANSWERS": json.dumps(answers),
        "FAKE_LEAK_MARK": MARK,
        "FAKE_LEAK_ROOTS": json.dumps(roots),
        **extra,
    }


def test_claudes_own_review_can_read_no_copy_of_codexs_review_or_prompt(
    review,
):
    prompt = review.path / "reviewer-prompt.md"
    prompt.write_text(prompt.read_text() + f"\n{MARK}\n")
    cases = json.dumps({"own-review": "error_after_work"})
    env = first_reviews_env(review)
    assert review.run(FAKE_CLAUDE_CASES=cases, **env).returncode == 4
    # The resend comes after Codex's review was accepted.
    assert review.step("run:codex-review")["status"] == "done"
    result = review.run("--retry-uncertain", **env)
    assert result.returncode == 0, result.stderr
    home = (review.repo.tmp / "codex-home").resolve()
    assert MARK in (home / "sessions/rollout.jsonl").read_text()
    assert MARK in review.transcript()
    paths = [
        (review.path / "runs").resolve(),
        (review.path / "transcript.md").resolve(),
        home,
        prompt.resolve(),
    ]
    first, resent = own_calls(review)
    assert resent["prompt"].startswith(resend_note())
    for call in (first, resent):
        assert call["leaks"] == {"readable": [], "in_prompt": False}
        denied = call["settings"]["sandbox"]["filesystem"]["denyRead"]
        rules = call["settings"]["permissions"]["deny"]
        for path in paths:
            assert str(path) in denied
            folder = "/**" if path.is_dir() else ""
            assert f"Read(/{path}{folder})" in rules
        assert readable(call, review.path / "claude-handoff.md")
    rebuttal = claude_call(review, "claude-rebuttal")
    later = rebuttal["settings"]["sandbox"]["filesystem"]["denyRead"]
    for path in (paths[0], paths[1], paths[3]):
        assert str(path) not in later
    assert rebuttal["leaks"]["readable"]


def test_a_spec_reviews_own_review_reads_the_spec_but_not_codexs_copies(
    spec_review,
):
    assert spec_review.run().returncode == 0
    (own,) = own_calls(spec_review)
    spec = Path(
        json.loads((spec_review.path / "state.json").read_text())["spec"]
    )
    for path in (
        spec,
        spec_review.path / "spec-reviewed.md",
        spec_review.path / "claude-handoff.md",
    ):
        assert readable(own, path)
    for path in ("runs/02-step-2-codex-review", "transcript.md"):
        assert not readable(own, spec_review.path / path)
    assert not readable(own, spec_review.path / "reviewer-prompt.md")


def test_a_tracked_edit_during_both_calls_rejects_both(review):
    result = review.run(
        FAKE_CODEX_CASES=json.dumps({"codex-review": "edit_tracked"}),
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 1}),
        FAKE_CLAUDE_SLEEPS=json.dumps({"own-review": 1.5}),
    )
    assert result.returncode == 3, result.stderr
    assert "Restore the tree before any retry." in result.stderr
    text = review.transcript()
    assert "## Step 2 — Codex review (FAILED)" in text
    assert f"## {OWN} (FAILED)" in text
    assert text.count("Restore the tree before any retry.") == 2
    assert not any("rebuttal" in c["argv"][-1] for c in review.calls("claude"))


def test_an_edit_after_codex_finished_rejects_only_claudes_review(
    repo, review
):
    result = review.run(
        FAKE_CLAUDE_CASES=json.dumps({"own-review": "edit_tracked_late"}),
        FAKE_CLAUDE_SLEEPS=json.dumps({"own-review": 1}),
    )
    assert result.returncode == 3, result.stderr
    text = review.transcript()
    assert "## Step 2 — Codex review\n" in text
    assert "## Step 2 — Codex review (FAILED)" not in text
    assert f"## {OWN} (FAILED)" in text
    repo.git("checkout", "--", "a.txt")
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert len(review.calls("codex")) == 2  # the review isn't resent


def test_a_tree_problem_before_the_resend_starts_neither_call(repo, review):
    cases = {
        "FAKE_CODEX_CASES": json.dumps({"codex-review": "exit"}),
        "FAKE_CLAUDE_CASES": json.dumps({"own-review": "startup_fail"}),
    }
    assert review.run(**cases).returncode == 3
    runs = sorted((review.path / "runs").iterdir())
    before = review.counts()
    (repo.path / "a.txt").write_text("edited\n")
    result = review.run()
    assert result.returncode == 1
    assert "stash them to keep this review" in result.stderr
    assert review.counts() == before
    assert sorted((review.path / "runs").iterdir()) == runs
    repo.git("checkout", "--", "a.txt")
    result = review.run()
    assert result.returncode == 0, result.stderr


def test_a_spec_reviews_rejection_says_to_restore_only_the_listed_files(
    spec_review,
):
    result = spec_review.run(
        FAKE_CODEX_CASES=json.dumps({"codex-review": "edit_tracked"})
    )
    assert result.returncode == 3, result.stderr
    text = spec_review.transcript()
    line = (
        "Restore only the tracked files listed above before any retry, not "
        "the spec."
    )
    assert line in text and line in result.stderr
    assert "Restore the tree before any retry." not in text


def test_a_spec_changed_during_both_calls_rejects_both(spec_review):
    spec = Path(
        json.loads((spec_review.path / "state.json").read_text())["spec"]
    )
    result = spec_review.run(
        FAKE_CLAUDE_CASES=json.dumps({"own-review": "edit_spec"}),
        FAKE_SPEC=str(spec),
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 1}),
    )
    assert result.returncode == 3, result.stderr
    assert "The spec has changed since the review started" in result.stderr
    text = spec_review.transcript()
    assert "## Step 2 — Codex review (FAILED)" in text
    assert f"## {OWN} (FAILED)" in text


def test_a_changed_spec_says_to_restore_the_tree_even_with_other_files(
    spec_review,
):
    spec = Path(
        json.loads((spec_review.path / "state.json").read_text())["spec"]
    )
    result = spec_review.run(
        FAKE_CLAUDE_CASES=json.dumps({"own-review": "edit_spec"}),
        FAKE_SPEC=str(spec),
        FAKE_CODEX_CASES=json.dumps({"codex-review": "edit_tracked"}),
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 1}),
    )
    assert result.returncode == 3, result.stderr
    text = spec_review.transcript()
    failed = text.split("## Step 2 — Codex review (FAILED)", 1)[1]
    failed = failed.split("\n## ", 1)[0]
    copy_back = f"To keep this review, copy that file back to `{spec}`."
    for shown in (result.stderr, failed):
        assert copy_back in shown
        assert cli.TRACKED_CHANGED in shown
        assert "Restore the tree before any retry." in shown
        assert "Restore only the tracked files" not in shown


# --- a first review that ends badly, and recovering both ---------------------

KEPT_CLAUDE = (
    "Claude's own review finished and is kept, so a retry sends only "
    "Codex's review."
)
KEPT_CODEX = (
    "Codex's review finished and is kept, so a retry sends only Claude's "
    "own review."
)


def codex_reviews(review) -> list[dict]:
    return [
        c
        for c in review.calls("codex")
        if "codex-review" in c["argv"][c["argv"].index("-o") + 1]
    ]


def both_pids(review, besides: tuple = ()) -> tuple[int, int]:
    """The processes of both first reviews, once both are recorded and
    aren't among besides."""

    def found():
        pids = tuple(review.step(k).get("pid") for k in (CODEX, OWN_STEP))
        return pids if all(p and p not in besides for p in pids) else None

    return wait_for(found)


CODEX, OWN_STEP = "run:codex-review", "run:own-review"


@pytest.mark.parametrize(
    "who, case, code",
    [
        ("codex", "exit", 3),
        ("codex", "incomplete", 4),
        ("claude", "startup_fail", 3),
        ("claude", "error_after_work", 4),
    ],
)
def test_one_first_review_ending_badly_keeps_the_other(
    review, who, case, code
):
    if who == "codex":
        env = {"FAKE_CODEX_CASES": json.dumps({"codex-review": case})}
    else:
        env = {"FAKE_CLAUDE_CASES": json.dumps({"own-review": case})}
    result = review.run(**env)
    assert result.returncode == code, result.stderr
    kept = KEPT_CLAUDE if who == "codex" else KEPT_CODEX
    assert result.stderr.rstrip("\n").endswith(kept)
    other = OWN_STEP if who == "codex" else CODEX
    assert review.step(other)["status"] == "done"
    result = review.run(*(["--retry-uncertain"] if code == 4 else []))
    assert result.returncode == 0, result.stderr
    sent = {
        "codex": len(codex_reviews(review)),
        "claude": len(own_calls(review)),
    }
    assert sent == (
        {"codex": 2, "claude": 1}
        if who == "codex"
        else {"codex": 1, "claude": 2}
    )


@pytest.mark.parametrize(
    "codex_case, claude_case, code",
    [
        ("exit", "startup_fail", 3),
        ("exit", "error_after_work", 4),
        ("incomplete", "startup_fail", 4),
    ],
)
def test_both_first_reviews_ending_badly_are_both_named(
    review, codex_case, claude_case, code
):
    result = review.run(
        FAKE_CODEX_CASES=json.dumps({"codex-review": codex_case}),
        FAKE_CLAUDE_CASES=json.dumps({"own-review": claude_case}),
    )
    assert result.returncode == code, result.stderr
    named = [
        re.search(rf"{who} call (failed|is uncertain)", result.stderr)
        for who in ("Codex", "Claude")
    ]
    assert all(named) and named[0].start() < named[1].start()
    assert "finished and is kept" not in result.stderr


def test_both_reviewers_left_running_by_a_dead_runner_are_waited_for(review):
    sleeps = {
        "FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 2}),
        "FAKE_CLAUDE_SLEEPS": json.dumps({"own-review": 4}),
    }
    runner = review.background(**sleeps)
    both_pids(review)
    kill(runner.pid)
    runner.wait()
    result = review.run(**sleeps)
    assert result.returncode == 0, result.stderr
    assert result.stderr.count("from an earlier run; waiting for it") == 2
    assert len(codex_reviews(review)) == 1 and len(own_calls(review)) == 1
    assert review.headings() == HEADINGS


def test_a_stop_signal_during_the_first_reviews_kills_both(
    review, process_gone
):
    sleeps = {
        "FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 30}),
        "FAKE_CLAUDE_SLEEPS": json.dumps({"own-review": 30}),
    }
    runner = review.background(**sleeps)
    killed = both_pids(review)
    runner.send_signal(signal.SIGTERM)
    _, stderr = runner.communicate(timeout=15)
    assert runner.returncode == 4, stderr
    assert "Traceback" not in stderr
    assert all(process_gone(pid) for pid in killed)
    assert not (review.path / "run.lock").exists()
    text = review.transcript()
    assert "## Step 2 — Codex review (UNCERTAIN)" in text
    assert f"## {OWN} (UNCERTAIN)" in text
    before = review.counts()
    assert review.run().returncode == 4
    assert review.counts() == before
    quick = {
        "FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 2}),
        "FAKE_CLAUDE_SLEEPS": json.dumps({"own-review": 2}),
    }
    retry = review.background("--retry-uncertain", **quick)
    from xreview import procs

    pids = both_pids(review, besides=killed)
    starts = [review.step(k)["started"] for k in (CODEX, OWN_STEP)]
    assert all(procs.alive(p, s) for p, s in zip(pids, starts))
    assert retry.wait(timeout=60) == 0
    assert review.headings()[-5:-3] == [
        "Step 2 — Codex review (attempt 2)",
        OWN,
    ]


def test_a_plain_rerun_keeps_an_answer_while_the_other_has_none(
    review, process_gone
):
    sleeps = {
        "FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 30}),
        "FAKE_CLAUDE_SLEEPS": json.dumps({"own-review": 2}),
    }
    runner = review.background(**sleeps)
    codex, claude = both_pids(review)
    kill(runner.pid)
    runner.wait()
    kill(codex)
    assert process_gone(codex) and process_gone(claude, wait=15)
    before = review.counts()
    result = review.run()
    assert result.returncode == 4, result.stderr
    assert result.stderr.rstrip("\n").endswith(KEPT_CLAUDE)
    assert review.step(OWN_STEP)["status"] == "done"
    assert review.step(OWN_STEP)["held"] is True
    assert review.counts() == before


def test_with_one_earlier_reviewer_still_running_the_other_is_resent_after(
    review, process_gone
):
    runner = review.background(
        FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 4}),
        FAKE_CLAUDE_SLEEPS=json.dumps({"own-review": 30}),
    )
    _, claude = both_pids(review)
    wait_for(lambda: own_calls(review))  # it has logged its call
    kill(runner.pid)
    runner.wait()
    kill(claude)
    assert process_gone(claude)
    result = review.run("--retry-uncertain")
    assert result.returncode == 0, result.stderr
    assert (
        "Codex is still working on Step 2 — Codex review from an earlier run"
        in result.stderr
    )
    assert len(codex_reviews(review)) == 1 and len(own_calls(review)) == 2
    assert review.step(OWN_STEP)["began"] >= review.step(CODEX)["ended"]


def test_a_crash_before_claudes_own_review_starts_leaves_it_uncertain(review):
    prompt = review.path / "reviewer-prompt.md"
    prompt.write_text(prompt.read_text() + f"\n{MARK}\n")
    env = first_reviews_env(
        review, FAKE_CODEX_SLEEPS=json.dumps({"codex-review": 2})
    )
    crash = {"XREVIEW_TEST_CRASH": "run:own-review:before"}
    assert review.run(**crash, **env).returncode == 137
    assert own_calls(review) == []
    unsent = review.step(OWN_STEP)["session"]
    result = review.run(**env)
    assert result.returncode == 4, result.stderr
    assert "from an earlier run; waiting for it to finish" in result.stderr
    assert result.stderr.rstrip("\n").endswith(KEPT_CODEX)
    result = review.run("--retry-uncertain", **env)
    assert result.returncode == 0, result.stderr
    (own,) = own_calls(review)
    assert own["new"] and own["session"] != unsent
    assert own["prompt"].startswith(resend_note())
    assert own["leaks"] == {"readable": [], "in_prompt": False}
    rebuttal = claude_call(review, "claude-rebuttal")
    assert rebuttal["session"] == own["session"] and not rebuttal["new"]
    assert len(codex_reviews(review)) == 1


def test_a_stop_while_waiting_for_earlier_reviewers_kills_both(
    review, process_gone
):
    sleeps = {
        "FAKE_CODEX_SLEEPS": json.dumps({"codex-review": 30}),
        "FAKE_CLAUDE_SLEEPS": json.dumps({"own-review": 30}),
    }
    runner = review.background(**sleeps)
    left = both_pids(review)
    kill(runner.pid)
    runner.wait()
    log = review.repo.tmp / "rerun-stderr.txt"
    with log.open("w") as err:
        rerun = subprocess.Popen(
            [str(XREVIEW), "run", review.name],
            cwd=review.repo.path,
            env=review.env(**sleeps),
            stdout=subprocess.DEVNULL,
            stderr=err,
        )
    wait_for(lambda: "waiting for it to finish" in log.read_text())
    time.sleep(0.5)
    rerun.send_signal(signal.SIGTERM)
    assert rerun.wait(timeout=20) == 4
    stderr = log.read_text()
    assert "Traceback" not in stderr
    assert all(process_gone(pid) for pid in left)
    assert review.step(CODEX)["status"] == review.step(OWN_STEP)["status"]
    assert review.step(CODEX)["status"] == "uncertain"
    assert stderr.count("while waiting for") == 2


# --- a review an earlier version left mid-Step 3 -----------------------------

OLD_SESSION = "44444444-4444-4444-8444-444444444444"


def orphan(seconds: float) -> tuple[int, str]:
    """A process that isn't this test's child, as a reviewer left by an
    earlier runner isn't, so it's reaped when it exits."""
    from xreview import procs

    launcher = (
        "import subprocess, sys; "
        "p = subprocess.Popen([sys.executable, '-c', "
        f"'import time; time.sleep({seconds})'], start_new_session=True, "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
        "print(p.pid)"
    )
    import sys

    out = subprocess.run(
        [sys.executable, "-c", launcher], capture_output=True, text=True
    )
    pid = int(out.stdout)
    return pid, procs.identity(pid)


def as_earlier_version(review) -> dict:
    """The review's run state as 0.4.0 left it once Codex's Step 2 review
    was done: no own review."""
    cases = json.dumps({"own-review": "startup_fail"})
    assert review.run(FAKE_CLAUDE_CASES=cases).returncode == 3
    st = review.run_state()
    own = st["steps"].pop("run:own-review")
    shutil.rmtree(review.path / own["run"])
    text = re.sub(
        rf"## {OWN} \(FAILED\)\n.*?\n---\n\n",
        "",
        review.transcript(),
        flags=re.S,
    )
    (review.path / "transcript.md").write_text(text)
    st.update(claude_session=None, claude_started=False)
    review.claude_log.unlink()  # the failed own review isn't 0.4.0's
    return st


def old_first_turn(review, st: dict, status: str, **fields) -> dict:
    run = review.path / "runs" / "03-claude-rebuttal"
    run.mkdir()
    st["steps"]["run:rebuttal"] = {
        "key": "run:rebuttal",
        "status": status,
        "run": "runs/03-claude-rebuttal",
        "began": time.time(),
        "pid": None,
        "started": None,
        "provider": "claude",
        "label": "Step 3 — Claude rebuttal",
        "out": "messages/03-rebuttal.md",
        "heading": None,
        "session": OLD_SESSION,
        "first": True,
        **fields,
    }
    st["claude_session"] = OLD_SESSION
    (review.path / "run-state.json").write_text(json.dumps(st))
    return st["steps"]["run:rebuttal"]


@pytest.mark.parametrize("left", ["running", "finished", "uncertain"])
def test_an_unfinished_first_turn_from_an_earlier_version_is_set_aside(
    review, left, process_gone
):
    st = as_earlier_version(review)
    reviews = len(codex_reviews(review))
    fields = {}
    if left == "running":
        fields["pid"], fields["started"] = orphan(3)
    rec = old_first_turn(
        review,
        st,
        "uncertain" if left == "uncertain" else "launched",
        **fields,
    )
    if left == "finished":
        events = [
            {"type": "system", "subtype": "init", "session_id": OLD_SESSION},
            {
                "type": "assistant",
                "message": {"content": [{"type": "text", "text": "OLD"}]},
            },
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": "OLD-ANSWER",
                "session_id": OLD_SESSION,
            },
        ]
        (review.path / rec["run"] / "events.jsonl").write_text(
            "".join(json.dumps(e) + "\n" for e in events)
        )
    messages = review.path / "messages"
    for name in ("03-rebuttal.md", "03-rebuttal.md.tmp"):
        (messages / name).write_text(MARK)
    result = review.run(**first_reviews_env(review))
    assert result.returncode == 0, result.stderr
    if left == "running":
        assert (
            "Claude is still working on Step 3 — Claude rebuttal from an "
            "earlier run; waiting for it to finish." in result.stderr
        )
        assert process_gone(fields["pid"], wait=1)
    text = review.transcript()
    assert (
        "## Step 3 — Claude rebuttal — set aside\n_" in text
        and "Claude's first turn started on an earlier version of xreview and "
        "hadn't finished, so it was set aside unused. Claude starts again in "
        "a new session, with its own review first."
        in text
    )
    assert "OLD-ANSWER" not in text
    (own,) = own_calls(review)
    assert own["new"] and own["session"] != OLD_SESSION
    assert own["leaks"]["readable"] == []
    for name in ("03-rebuttal.md", "03-rebuttal.md.tmp"):
        assert (review.path / rec["run"] / name).read_text() == MARK
    assert own["prompt"] == first_turn(review)
    rebuttal = claude_call(review, "claude-rebuttal")
    assert rebuttal["session"] == own["session"] and not rebuttal["new"]
    state = json.loads((review.path / "state.json").read_text())
    step3 = cli.fill(cli.read_template("code/step3-claude-rebuttal"), state)
    assert rebuttal["prompt"] == step3.rstrip("\n") + "\n\nFAKE-CODEX-REVIEW\n"
    assert (
        review.path / "messages/03-rebuttal.md"
    ).read_text() == "FAKE-REBUTTAL"
    assert len(codex_reviews(review)) == reviews
    assert review.run_state()["set_aside"][0]["session"] == OLD_SESSION


def test_a_finished_rebuttal_from_an_earlier_version_goes_on_to_step_4(review):
    st = as_earlier_version(review)
    old_first_turn(review, st, "done", ended=time.time())
    (review.path / "messages/03-rebuttal.md").write_text("OLD-REBUTTAL")
    st["claude_started"] = True
    (review.path / "run-state.json").write_text(json.dumps(st))
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert own_calls(review) == []
    state = json.loads((review.path / "state.json").read_text())
    response = review.calls("codex")[-1]
    assert response["stdin"] == cli.compose(
        ["code/step4-reviewer-response"], state, "OLD-REBUTTAL"
    )
    plan = claude_call(review, "claude-plan")
    assert plan["session"] == OLD_SESSION and not plan["new"]
    assert "set aside" not in review.transcript()


def test_with_only_codexs_review_done_the_own_review_runs_alone(review):
    st = as_earlier_version(review)
    (review.path / "run-state.json").write_text(json.dumps(st))
    reviews = len(codex_reviews(review))
    result = review.run()
    assert result.returncode == 0, result.stderr
    assert len(codex_reviews(review)) == reviews
    (own,) = own_calls(review)
    assert own["new"] and own["prompt"] == first_turn(review)
    assert review.headings()[-4:-1] == [
        OWN,
        "Step 3 — Claude rebuttal — sent to Codex",
        "Step 4 — Codex response",
    ]
