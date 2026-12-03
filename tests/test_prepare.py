"""Tests for prepare, check, prompt and the launcher.

They run bin/xreview against real temporary git repos with a fake codex.
There are no model calls.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import textwrap

import pytest

from xreview import cli

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ROOT / "tests" / "fixtures" / "code-review"
BLOCK = cli.simplification_block()


# --- prepare ----------------------------------------------------------------


def test_creates_state_header_and_summary(repo):
    result = repo.xreview("prepare", repo.base[:7])
    assert result.returncode == 0, result.stderr
    review = repo.path / ".reviews" / "main"
    state = json.loads((review / "state.json").read_text())
    assert state == {
        "type": "code",
        "base": repo.base,
        "reviewed_head": repo.head,
        "reviewer_session_id": None,
    }
    assert (review / "messages").is_dir()
    header = (review / "transcript.md").read_text()
    assert header.startswith(
        "# Review transcript — main\n\n"
        "- Review type: code\n"
        "- Reviewer: Codex (codex-cli 0.0.0-fake)\n"
        f"- Base: {repo.base} — Base commit\n"
        f"- Reviewed head: {repo.head} — Extend a\n"
        "- Started: "
    ), header
    assert header.endswith("\n\n---\n\n")
    for expected in (
        "`.reviews/main/`",
        "Add b",
        "Extend a",
        "A\tb.txt",
        "M\ta.txt",
    ):
        assert expected in result.stdout


def test_works_from_a_subfolder(repo):
    (repo.path / "sub").mkdir()
    result = repo.xreview("prepare", repo.base, cwd=repo.path / "sub")
    assert result.returncode == 0, result.stderr
    assert (repo.path / ".reviews/main/state.json").is_file()


def test_untracked_files_are_listed_and_not_included(repo):
    (repo.path / "notes").mkdir()
    (repo.path / "notes" / "spec.md").write_text("draft\n")
    repo.prepare()
    result = repo.xreview("prepare", repo.base)
    assert result.returncode == 0, result.stderr
    untracked = result.stdout.split("not included in this review")[1]
    assert "- `notes/spec.md`" in untracked
    assert ".reviews" not in untracked


@pytest.mark.parametrize("staged", [False, True], ids=["unstaged", "staged"])
def test_uncommitted_tracked_edits_are_refused(repo, staged):
    (repo.path / "a.txt").write_text("edited\n")
    if staged:
        repo.git("add", "a.txt")
    result = repo.xreview("prepare", repo.base)
    assert result.returncode == 1
    assert "commit or stash" in result.stderr
    assert not (repo.path / ".reviews").exists()


@pytest.mark.parametrize(
    "case, reason",
    [("missing", "not found on PATH"), ("broken", "broken install")],
)
def test_codex_missing_or_broken_is_refused(repo, case, reason):
    env = {
        "missing": {"PATH": str(repo.tools)},
        "broken": {"FAKE_CODEX_CASE": "exit"},
    }[case]
    result = repo.xreview("prepare", repo.base, **env)
    assert result.returncode == 1
    assert reason in result.stderr
    assert "brew install --cask codex" in result.stderr


def without_claude(repo) -> str:
    """The test PATH with the claude shim taken out."""
    folders = repo.env["PATH"].split(":")
    return ":".join(f for f in folders if f != str(repo.claude_bin))


def test_claude_missing_is_refused_with_setup_instructions(repo):
    result = repo.xreview("prepare", repo.base, PATH=without_claude(repo))
    assert result.returncode == 1
    assert "Claude Code CLI not found" in result.stderr
    assert "doesn't put `claude` on your PATH" in result.stderr
    assert not (repo.path / ".reviews").exists()


def test_claude_found_only_through_the_session_is_used_with_a_note(repo):
    shim = str(repo.claude_bin / "claude")
    result = repo.xreview(
        "prepare",
        repo.base,
        PATH=without_claude(repo),
        CLAUDE_CODE_EXECPATH=shim,
    )
    assert result.returncode == 0, result.stderr
    assert f"use this session's Claude Code, `{shim}`" in result.stdout
    assert "put `claude` on your PATH" in result.stdout


def test_claude_on_path_needs_no_note(repo):
    result = repo.xreview("prepare", repo.base)
    assert result.returncode == 0, result.stderr
    assert "isn't on your PATH" not in result.stdout


def test_outside_a_git_repo_is_refused(repo):
    result = repo.xreview("prepare", repo.base, cwd=repo.tmp)
    assert result.returncode == 1
    assert "not inside a git repository" in result.stderr


def test_bad_base_is_refused(repo):
    result = repo.xreview("prepare", "no-such-ref")
    assert result.returncode == 1
    assert "is not a commit" in result.stderr


def test_base_that_is_not_an_ancestor_is_refused(repo):
    repo.git("checkout", "-q", "-b", "side", repo.base)
    side = repo.commit("c.txt", "side\n", "Side commit")
    repo.git("checkout", "-q", "main")
    result = repo.xreview("prepare", side)
    assert result.returncode == 1
    assert "not an ancestor of HEAD" in result.stderr


def test_empty_range_is_refused(repo):
    result = repo.xreview("prepare", "HEAD")
    assert result.returncode == 1
    assert "no commits after" in result.stderr


def test_names_get_suffixes_and_exclude_entry_is_added_once(repo):
    names = [repo.prepare().name for _ in range(3)]
    names += [repo.prepare("--name", "fix").name for _ in range(2)]
    assert names == ["main", "main-2", "main-3", "fix", "fix-2"]
    exclude = (repo.path / ".git/info/exclude").read_text().splitlines()
    assert exclude.count(".reviews/") == 1


def test_exclude_entry_goes_on_its_own_line(repo):
    exclude = repo.path / ".git/info/exclude"
    exclude.write_text("*.log")
    repo.prepare()
    assert exclude.read_text() == "*.log\n.reviews/\n"


def test_detached_head_gets_a_name(repo):
    repo.git("checkout", "-q", "--detach")
    short = repo.git("rev-parse", "--short", "HEAD").strip()
    assert repo.prepare().name == f"review-{short}"


@pytest.mark.parametrize("name", ["../x", "a/b", "-x", ".hidden", "x y"])
def test_names_outside_the_pattern_are_refused(repo, name):
    result = repo.xreview("prepare", repo.base, f"--name={name}")
    assert result.returncode == 1
    assert not (repo.path / ".reviews").exists()


def test_a_branch_name_outside_the_pattern_needs_a_name(repo):
    repo.git("checkout", "-q", "-b", "fix/a+b")
    result = repo.xreview("prepare", repo.base)
    assert result.returncode == 1
    assert "--name" in result.stderr
    assert repo.prepare("--name", "fix-ab").name == "fix-ab"


# --- prepare --spec ---------------------------------------------------------

SPEC_TEXT = "# Retry plan\n\nRetry twice, then stop.\n"


def run_git(folder: Path, env: dict, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=folder,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def place_spec(repo, setup: str) -> Path:
    """Write a spec in one of the setups spec review must work in."""
    folder = {
        "outside": repo.tmp / "specs",
        "other repo": repo.tmp / "specs-repo",
        "tracked, spaces": repo.path / "my notes",
    }.get(setup, repo.path / "docs")
    folder.mkdir(parents=True, exist_ok=True)
    name = "retry [draft].md" if setup == "tracked, spaces" else "retry.md"
    spec = folder / name
    spec.write_text(SPEC_TEXT)
    if setup == "other repo":
        run_git(folder, repo.env, "init", "-q", "-b", "main")
        run_git(folder, repo.env, "add", name)
        run_git(folder, repo.env, "commit", "-q", "-m", "Add spec")
    elif setup == "staged":
        repo.git("add", str(spec))
    elif setup.startswith("tracked"):
        repo.commit(str(spec.relative_to(repo.path)), SPEC_TEXT, "Add spec")
        if setup != "tracked, clean":
            spec.write_text(SPEC_TEXT + "\nEdited, not committed.\n")
    return spec


def prepare_spec(repo, spec, *args: str, **kwargs) -> Path:
    result = repo.xreview("prepare", "--spec", str(spec), *args, **kwargs)
    assert result.returncode == 0, result.stderr
    (review,) = (repo.path / ".reviews").glob("*")
    return review


@pytest.mark.parametrize(
    "setup, where",
    [
        ("untracked", "untracked in this repo"),
        ("tracked, clean", "tracked in this repo"),
        ("tracked, edited", "tracked in this repo"),
        ("staged", "tracked in this repo"),
        ("tracked, spaces", "tracked in this repo"),
        ("outside", "outside this repo"),
        ("other repo", "outside this repo"),
    ],
)
def test_prepare_spec_works_wherever_the_spec_is(repo, setup, where):
    spec = place_spec(repo, setup).resolve()
    result = repo.xreview("prepare", "--spec", str(spec))
    assert result.returncode == 0, result.stderr
    name = "spec-retry--draft-" if setup == "tracked, spaces" else "spec-retry"
    review = repo.path / ".reviews" / name
    assert (review / "spec-reviewed.md").read_bytes() == spec.read_bytes()
    head = repo.git("rev-parse", "HEAD").strip()
    subject = repo.git("log", "-1", "--format=%s").strip()
    state = json.loads((review / "state.json").read_text())
    assert state == {
        "type": "spec",
        "spec": str(spec),
        "branch": "main",
        "reviewed_head": head,
        "reviewer_session_id": None,
    }
    header = (review / "transcript.md").read_text()
    assert header.startswith(
        f"# Review transcript — {name}\n\n"
        "- Review type: spec\n"
        "- Reviewer: Codex (codex-cli 0.0.0-fake)\n"
        f"- Spec: {spec} — {where}\n"
        "- Branch: main\n"
        f"- Reviewed head: {head} — {subject}\n"
        "- Started: "
    ), header
    assert result.stdout == (
        f"## xreview spec review `{name}`\n\n"
        f"- Folder: `.reviews/{name}/`\n"
        f"- Spec: `{spec}`, {where}\n"
        "- Branch: `main`\n"
        f"- Reviewed head: `{head[:7]}` {subject}\n"
    )


def test_a_spec_review_on_a_detached_head_has_no_branch(repo):
    repo.git("checkout", "-q", "--detach")
    review = prepare_spec(repo, place_spec(repo, "untracked"))
    assert json.loads((review / "state.json").read_text())["branch"] is None
    header = (review / "transcript.md").read_text()
    assert "\n- Branch: none, detached HEAD\n" in header


@pytest.mark.parametrize("where", ["subfolder", "home"])
def test_a_spec_path_is_resolved_from_where_the_command_ran(repo, where):
    home = repo.tmp / "home"
    folder = repo.path / "sub" if where == "subfolder" else home
    folder.mkdir()
    spec = folder / "plan.md"
    spec.write_text(SPEC_TEXT)
    given = "plan.md" if where == "subfolder" else "~/plan.md"
    cwd = folder if where == "subfolder" else repo.path
    review = prepare_spec(repo, given, cwd=cwd, HOME=str(home))
    state = json.loads((review / "state.json").read_text())
    assert state["spec"] == str(spec.resolve())


@pytest.mark.parametrize("case", ["missing", "folder", "under .reviews"])
def test_a_path_that_isnt_a_spec_to_review_is_refused(repo, case):
    if case == "under .reviews":
        review = prepare_spec(repo, place_spec(repo, "untracked"))
        given = review / "spec-reviewed.md"
    else:
        given = repo.path / ("nope.md" if case == "missing" else "docs")
        (repo.path / "docs").mkdir()
    before = sorted((repo.path / ".reviews").glob("*"))
    result = repo.xreview("prepare", "--spec", str(given))
    assert result.returncode == 1
    message = {
        "missing": f"no spec at `{given.resolve()}`.",
        "folder": f"{given.resolve()} is a folder; give the spec's file.",
        "under .reviews": "is inside .reviews/, where xreview keeps its own",
    }[case]
    assert message in result.stderr
    assert sorted((repo.path / ".reviews").glob("*")) == before


def test_a_base_and_a_spec_together_are_a_usage_error(repo):
    spec = place_spec(repo, "untracked")
    for args in (("prepare",), ("prepare", repo.base, "--spec", str(spec))):
        result = repo.xreview(*args)
        assert result.returncode == 2
        assert "give either a base commit or --spec <path>." in result.stderr


def stash_as_told(repo, stderr: str, folder: str = "") -> None:
    """Run the stash command a message gives, as the developer would, from
    folder in the repo."""
    command = re.search(r"`(git stash push[^`]*)`", stderr).group(1)
    subprocess.run(
        shlex.split(command),
        cwd=repo.path / folder,
        env=repo.env,
        check=True,
        capture_output=True,
    )


def test_a_tracked_spec_doesnt_hide_other_uncommitted_files(repo):
    spec = place_spec(repo, "tracked, spaces")
    (repo.path / "a.txt").write_text("edited\n")
    result = repo.xreview("prepare", "--spec", str(spec))
    assert result.returncode == 1
    assert result.stderr == (
        "xreview: uncommitted changes to tracked files; commit them, or stash "
        "only these files, first:\n M a.txt\nTo stash only them: "
        "`git stash push -- :/ ':(top,exclude,literal)my notes/retry [draft]"
        ".md'`\n"
    )
    stash_as_told(repo, result.stderr)
    assert spec.read_text().endswith("Edited, not committed.\n")
    review = prepare_spec(repo, spec)
    assert (review / "spec-reviewed.md").read_text() == spec.read_text()


def test_a_spec_removed_from_the_index_but_in_head_counts_as_tracked(repo):
    spec = place_spec(repo, "tracked, clean")
    repo.git("rm", "-q", "--cached", "docs/retry.md")
    edited = SPEC_TEXT + "\nEdited, not committed.\n"
    spec.write_text(edited)
    (repo.path / "a.txt").write_text("edited\n")
    result = repo.xreview("prepare", "--spec", str(spec))
    assert result.returncode == 1
    assert result.stderr == (
        "xreview: uncommitted changes to tracked files; commit them, or stash "
        "only these files, first:\n M a.txt\nTo stash only them: "
        "`git stash push -- :/ ':(top,exclude,literal)docs/retry.md'`\n"
    )
    stash_as_told(repo, result.stderr)
    assert spec.read_text() == edited
    review = prepare_spec(repo, spec)
    assert (review / "spec-reviewed.md").read_text() == edited


def test_a_code_review_keeps_the_plain_stash_advice(repo):
    (repo.path / "a.txt").write_text("edited\n")
    result = repo.xreview("prepare", repo.base)
    assert result.stderr == (
        "xreview: uncommitted changes to tracked files; commit or stash them "
        "first:\n M a.txt\n"
    )


@pytest.mark.parametrize(
    "file, name",
    [
        ("notes/spec__spec_review.md", "spec__spec_review"),
        ("docs/retry-plan.md", "spec-retry-plan"),
        ("Spec-Draft.md", "Spec-Draft"),
        ("plan (v2).md", "spec-plan--v2-"),
    ],
)
def test_a_spec_review_is_named_after_its_spec(repo, file, name):
    spec = repo.path / file
    spec.parent.mkdir(exist_ok=True)
    spec.write_text(SPEC_TEXT)
    assert prepare_spec(repo, spec).name == name


def test_a_spec_reviews_name_can_be_given_and_repeats_get_a_suffix(repo):
    spec = place_spec(repo, "untracked")
    names = []
    for args in ((), (), ("--name", "mine")):
        result = repo.xreview("prepare", "--spec", str(spec), *args)
        assert result.returncode == 0, result.stderr
        names.append(re.search(r"review `([^`]+)`", result.stdout).group(1))
    assert names == ["spec-retry", "spec-retry-2", "mine"]


# --- check ------------------------------------------------------------------


@pytest.fixture
def review(repo) -> Path:
    return repo.prepare()


def check(repo, review: Path):
    return repo.xreview("check", review.name)


def test_block_is_the_whole_paragraph():
    assert BLOCK.startswith("Simplification. Measure in")
    assert BLOCK.endswith("don't propose it.")


def test_passes_on_a_valid_review(repo, review):
    repo.write_prompt(review, BLOCK)
    result = check(repo, review)
    assert (result.returncode, result.stdout) == (0, "ok\n"), result.stderr


def test_tree_check(repo, review):
    repo.write_prompt(review, BLOCK)
    (repo.path / "scratch.txt").write_text("untracked\n")
    assert check(repo, review).returncode == 0
    (repo.path / "a.txt").write_text("edited\n")
    result = check(repo, review)
    assert result.returncode == 1
    assert "a.txt" in result.stderr
    assert "stash them to keep this review" in result.stderr
    repo.git("checkout", "--", "a.txt")
    later = repo.commit("c.txt", "new\n", "Later commit")
    result = check(repo, review)
    assert result.returncode == 1
    assert (
        f"HEAD has moved since prepare (reviewed {repo.head[:7]}, now "
        f"{later[:7]}). This review covers {repo.head[:7]} only. To "
        "review the new commits, run /xreview:code-review again in the "
        "session that wrote the code."
    ) in result.stderr


@pytest.mark.parametrize("quoted", [False, True], ids=["reflowed", "quoted"])
def test_prompt_check_accepts_reflowed_and_blockquoted_copies(
    repo, review, quoted
):
    intro, *bullets = BLOCK.split(" - ")
    parts = [textwrap.fill(part, 72) for part in [intro, *bullets]]
    block = "\n- ".join(parts)
    if quoted:
        block = "\n".join("> " + line for line in block.splitlines())
    repo.write_prompt(review, block)
    result = check(repo, review)
    assert result.returncode == 0, result.stderr


def test_prompt_check_accepts_seven_character_prefixes(repo, review):
    repo.write_prompt(review, BLOCK, (repo.base[:7], repo.head[:7]))
    assert check(repo, review).returncode == 0


@pytest.mark.parametrize(
    "case, message",
    [
        ("paraphrased", "Simplification block"),
        ("no base", "base commit"),
        ("short base", "base commit"),
    ],
)
def test_prompt_check_rejects_paraphrase_and_missing_commits(
    repo, review, case, message
):
    block, shas = {
        "paraphrased": (BLOCK.replace("deleting them", "removing them"), None),
        "no base": (BLOCK, (repo.head,)),
        "short base": (BLOCK, (repo.base[:6], repo.head)),
    }[case]
    repo.write_prompt(review, block, shas)
    result = check(repo, review)
    assert result.returncode == 1
    assert message in result.stderr


def test_missing_prompt_fails(repo, review):
    result = check(repo, review)
    assert result.returncode == 1
    assert "reviewer-prompt.md is missing" in result.stderr


# --- check, spec reviews ---------------------------------------------------


@pytest.fixture
def spec_review(repo) -> tuple[Path, Path]:
    spec = place_spec(repo, "outside").resolve()
    review = repo.prepare_spec(spec)
    repo.write_spec_prompt(review, f"`{spec}`")
    return review, spec


def test_a_spec_review_with_a_valid_prompt_passes(repo, spec_review):
    review, _ = spec_review
    assert "branch `main`" not in (review / "reviewer-prompt.md").read_text()
    result = check(repo, review)
    assert (result.returncode, result.stdout) == (0, "ok\n"), result.stderr


@pytest.mark.parametrize("missing", range(4))
def test_each_missing_section_fails_and_is_named(repo, spec_review, missing):
    review, spec = spec_review
    sections = cli.spec_sections()
    name = sections.pop(missing).split(".", 1)[0]
    repo.write_spec_prompt(review, f"`{spec}`", sections)
    result = check(repo, review)
    assert result.returncode == 1
    assert (
        f"doesn't contain the {name} section word for word." in result.stderr
    )
    assert result.stderr.count("section word for word") == 1


@pytest.mark.parametrize("quoted", [False, True], ids=["reflowed", "quoted"])
def test_spec_prompt_check_accepts_reflowed_and_quoted_sections(
    repo, spec_review, quoted
):
    review, spec = spec_review
    sections = [
        textwrap.fill(" ".join(s.split()), 60) for s in cli.spec_sections()
    ]
    if quoted:
        sections = [
            "\n".join("> " + line for line in s.splitlines()) for s in sections
        ]
    repo.write_spec_prompt(review, f"`{spec}`", sections)
    result = check(repo, review)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "named, whole",
    [
        ("`{spec}`", True),
        ("at {spec}.", True),
        ("{spec}.bak", False),
        ("{spec}-old", False),
        ("/elsewhere{spec}", False),
        ("retry.md", False),
    ],
)
def test_spec_prompt_check_needs_the_specs_whole_path(
    repo, spec_review, named, whole
):
    review, spec = spec_review
    repo.write_spec_prompt(review, named.format(spec=spec))
    result = check(repo, review)
    assert (result.returncode == 0) == whole, result.stderr
    if not whole:
        assert f"doesn't give the spec's full path, `{spec}`." in result.stderr


def test_spec_prompt_check_takes_a_path_with_spaces(repo):
    spec = place_spec(repo, "tracked, spaces").resolve()
    review = repo.prepare_spec(spec)
    repo.write_spec_prompt(review, f"`{spec}`")
    assert check(repo, review).returncode == 0


@pytest.mark.parametrize("change", ["edited", "deleted"])
def test_a_changed_or_deleted_spec_fails_until_its_copied_back(
    repo, spec_review, change
):
    review, spec = spec_review
    if change == "edited":
        spec.write_text("Changed.\n")
    else:
        spec.unlink()
    result = check(repo, review)
    assert result.returncode == 1
    copy = f".reviews/{review.name}/spec-reviewed.md"
    assert (
        f"The spec has changed since the review started: `{spec}`. This "
        f"review covers the version in `{copy}`. To keep this review, copy "
        f"that file back to `{spec}`. To review the new version instead, run "
        "/xreview:spec-review again in the session that wrote the spec."
    ) in result.stderr
    shutil.copyfile(review / "spec-reviewed.md", spec)
    assert check(repo, review).returncode == 0


def test_a_tracked_specs_own_edits_pass_even_once_staged(repo):
    spec = place_spec(repo, "tracked, spaces").resolve()
    review = repo.prepare_spec(spec)
    repo.write_spec_prompt(review, f"`{spec}`")
    assert check(repo, review).returncode == 0
    repo.git("add", str(spec))
    result = check(repo, review)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "change, folder",
    [
        ("edit", ""),
        ("rename", ""),
        ("delete", ""),
        ("edit", "docs"),
    ],
)
def test_a_spec_reviews_stash_advice_leaves_a_tracked_spec_alone(
    repo, change, folder
):
    spec = place_spec(repo, "tracked, edited")
    review = prepare_spec(repo, spec)
    repo.write_spec_prompt(review, f"`{spec.resolve()}`")
    assert check(repo, review).returncode == 0
    if change == "edit":
        (repo.path / "a.txt").write_text("edited\n")
    elif change == "rename":
        repo.git("mv", "b.txt", "c.txt")
    else:
        repo.git("rm", "-q", "b.txt")
    result = check(repo, review)
    assert result.returncode == 1
    command = "git stash push -- :/ ':(top,exclude,literal)docs/retry.md'"
    assert f"Stash only these files to keep this review: `{command}`." in (
        result.stderr
    )
    stash_as_told(repo, result.stderr, folder)
    assert spec.read_text().endswith("Edited, not committed.\n")
    result = check(repo, review)
    assert result.returncode == 0, result.stderr


def test_a_spec_reviews_stash_advice_leaves_a_spec_in_head_alone(repo):
    spec = place_spec(repo, "tracked, edited")
    review = prepare_spec(repo, spec)
    repo.write_spec_prompt(review, f"`{spec.resolve()}`")
    assert check(repo, review).returncode == 0
    repo.git("rm", "-q", "--cached", "docs/retry.md")
    (repo.path / "a.txt").write_text("edited\n")
    result = check(repo, review)
    assert result.returncode == 1
    command = "git stash push -- :/ ':(top,exclude,literal)docs/retry.md'"
    assert (
        "uncommitted changes to tracked files:\n M a.txt\nStash only these "
        f"files to keep this review: `{command}`."
    ) in result.stderr
    stash_as_told(repo, result.stderr)
    assert spec.read_text().endswith("Edited, not committed.\n")
    result = check(repo, review)
    assert result.returncode == 0, result.stderr


def test_head_or_another_tracked_file_changing_fails_a_spec_review(
    repo, spec_review
):
    review, _ = spec_review
    (repo.path / "a.txt").write_text("edited\n")
    result = check(repo, review)
    assert result.returncode == 1
    assert result.stderr == (
        "xreview: uncommitted changes to tracked files:\n M a.txt\nStash "
        "only these files to keep this review: `git stash push`. A commit "
        "would move HEAD, and a plain `git stash` would also stash the spec's "
        "own edits.\n"
    )
    repo.git("checkout", "--", "a.txt")
    later = repo.commit("c.txt", "new\n", "Later commit")
    result = check(repo, review)
    assert result.returncode == 1
    assert (
        f"HEAD has moved since prepare (reviewed {repo.head[:7]}, now "
        f"{later[:7]}). This review reads the code at {repo.head[:7]} only. "
        "To review the spec against the new commits, run /xreview:spec-review "
        "again in the session that wrote the spec."
    ) in result.stderr


@pytest.mark.usefixtures("review")
@pytest.mark.parametrize("name", ["nosuch", "../.."])
def test_unknown_review_is_refused(repo, name):
    result = repo.xreview("check", name)
    assert result.returncode == 1
    assert "no review named" in result.stderr
    assert (
        "/xreview:code-review or /xreview:spec-review first" in result.stderr
    )


# --- prompt -----------------------------------------------------------------


def test_fills_base_and_head(repo):
    review = repo.prepare()
    result = repo.xreview(
        "prompt", review.name, "--template", "code/reviewer-prompt-guide"
    )
    assert result.returncode == 0, result.stderr
    guide = ROOT / "templates/code/reviewer-prompt-guide.md"
    expected = guide.read_text().replace("{base}", repo.base)
    expected = expected.replace("{head}", repo.head).rstrip("\n") + "\n"
    assert result.stdout == expected


def test_name_needed_only_for_placeholders(repo):
    result = repo.xreview("prompt", "--template", "shared/protocol")
    assert result.returncode == 0, result.stderr
    protocol = ROOT / "templates/shared/protocol.md"
    assert result.stdout == protocol.read_text()
    for template in ("code/reviewer-prompt-guide", "shared/messenger"):
        result = repo.xreview("prompt", "--template", template)
        assert result.returncode == 1
        assert "needs a review name" in result.stderr


def test_a_code_review_gets_0_3_0s_messenger(repo):
    review = repo.prepare()
    result = repo.xreview(
        "prompt", review.name, "--template", "shared/messenger"
    )
    assert result.returncode == 0, result.stderr
    released = (RELEASED / "shared/messenger.md").read_text()
    assert result.stdout == released.rstrip("\n") + "\n"


@pytest.mark.parametrize("detached", [False, True], ids=["branch", "detached"])
def test_spec_guides_name_the_spec_and_the_codes_branch(repo, detached):
    if detached:
        repo.git("checkout", "-q", "--detach")
    spec = place_spec(repo, "outside").resolve()
    review = prepare_spec(repo, spec)
    guide, handoff = (
        repo.xreview("prompt", review.name, "--template", f"spec/{name}")
        for name in ("reviewer-prompt-guide", "claude-handoff-guide")
    )
    assert guide.returncode == handoff.returncode == 0, guide.stderr
    on = (
        f"at detached HEAD `{repo.head[:7]}`"
        if detached
        else "on branch `main`"
    )
    assert f"The spec under review is `{spec}`; give that full path" in (
        guide.stdout
    )
    assert f"builds on is this repository, {on}.\n" in guide.stdout
    assert f"critique of the spec `{spec}`. That session" in handoff.stdout
    assert f"the spec at `{spec}`, and the existing code" in handoff.stdout
    assert "{" not in guide.stdout + handoff.stdout


def test_shared_texts_say_spec_in_a_spec_review(repo):
    review = prepare_spec(repo, place_spec(repo, "untracked"))
    state = json.loads((review / "state.json").read_text())

    def filled(name: str) -> str:
        return cli.normalize(cli.fill(cli.read_template(name), state))

    assert "in a cross-model spec review." in filled("runner/session-b-header")
    assert "review the spec against them." in filled(
        "runner/repo-instructions"
    )
    decision = filled("runner/new-decision")
    assert "the part of the spec and the existing code it affects" in decision
    assert "give facts about the spec, the code and the situation" in decision
    result = repo.xreview(
        "prompt", review.name, "--template", "shared/messenger"
    )
    assert "which it needs to revise the spec." in result.stdout
    assert (
        "**While any xreview command runs,** don't edit tracked files or the "
        "spec, or commit. The review covers the spec and the code as they "
        "were when it started, and a change ends it. The spec is revised "
        "after the Decided Plan, with `/xreview:spec-revise <name>`.\n"
    ) in result.stdout
    assert "usually takes 20 to 30 minutes to its first stop" in result.stdout


def test_every_template_a_skill_names_exists():
    names = set()
    for skill in (ROOT / "skills").glob("*/SKILL.md"):
        text = skill.read_text()
        found = re.findall(r"--template(?:=|\s+)([^\s`]+)", text)
        # Every --template must match, so a form the pattern doesn't know
        # fails here instead of being skipped.
        assert text.count("--template") == len(found), skill
        names.update(found)
    assert len(names) >= 4, names
    for name in sorted(names):
        assert (ROOT / "templates" / f"{name}.md").is_file(), name


def test_every_template_the_runner_names_exists():
    """The runner reads its prompts from templates; a renamed or missing
    one would only fail mid-review."""
    names = set()
    for module in ("runner.py", "status.py"):
        text = (ROOT / "xreview" / module).read_text()
        names.update(
            re.findall(r'"((?:code|spec|shared|runner)/[a-z0-9-]+)"', text)
        )
    assert len(names) >= 15, names
    for name in sorted(names):
        assert (ROOT / "templates" / f"{name}.md").is_file(), name


@pytest.mark.parametrize("kind", ["absolute", "relative", "missing"])
def test_templates_outside_templates_folder_are_refused(repo, kind):
    secret = repo.tmp / "secret"
    secret.with_suffix(".md").write_text("SECRET\n")
    name = {
        "absolute": str(secret),
        "relative": os.path.relpath(secret, ROOT / "templates"),
        "missing": "code/no-such-template",
    }[kind]
    result = repo.xreview("prompt", "--template", name)
    assert result.returncode == 1
    assert "SECRET" not in result.stdout
    assert "no template" in result.stderr


@pytest.mark.parametrize(
    "args", [("prepare",), ("bogus",), ("prompt", "main")]
)
def test_usage_errors_exit_2(repo, args):
    assert repo.xreview(*args).returncode == 2


# --- launcher ---------------------------------------------------------------

TOO_OLD = "#!/bin/sh\nexit 1\n"


def run_with(repo, tools: dict[str, str]):
    """Run `xreview prompt` with PATH holding git and the given tools."""
    folder = repo.tmp / "launcher-bin"
    folder.mkdir()
    (folder / "git").symlink_to(shutil.which("git"))
    for name, text in tools.items():
        (folder / name).write_text(text)
        (folder / name).chmod(0o755)
    return repo.xreview(
        "prompt", "--template", "shared/protocol", PATH=str(folder)
    )


@pytest.mark.parametrize("found", ["python3.N on PATH", "uv's choice"])
def test_skips_a_python_that_is_too_old(repo, found):
    good = f'#!/bin/sh\nexec "{sys.executable}" "$@"\n'
    uv = f'#!/bin/sh\necho "{repo.tools / "python3"}"\n'
    tools = {
        "python3.N on PATH": {"python3.12": good},
        "uv's choice": {"uv": uv},
    }[found]
    result = run_with(repo, {"python3": TOO_OLD, **tools})
    assert result.returncode == 0, result.stderr


def test_reports_when_no_python_is_found(repo):
    result = run_with(repo, {"python3": TOO_OLD})
    assert result.returncode == 1
    assert "needs Python 3.10 or later" in result.stderr
