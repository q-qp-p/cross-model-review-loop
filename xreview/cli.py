"""xreview command line: prepare and check a review, run it, carry the
developer's words at its stops (ask-claude, ask-codex, rank, finalize),
show its status, and print or record Claude's own text (prompt, append).

Exit codes: 0 success, 1 failed precondition or check, 2 usage error
(argparse's own code), 3 the reviewer call failed or its response was
rejected, 4 the reviewer call is uncertain: it may have run its turn.
Error messages go to stderr, prefixed "xreview:".
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys

from . import runner, status, transcript
from .providers import claude, codex

TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
REVIEWS = Path(".reviews")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
BLOCK_MARKER = "Add this block to the prompt verbatim:"
SECTIONS_START = "Then include these sections verbatim in the prompt:"
SECTIONS_END = "Two things to avoid:"
SHA_LIKE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{7,40}(?![0-9A-Fa-f])")
# The words of the shared texts that differ by review type. A code review's
# are 0.3.0's, word for word.
WORDS = {
    "code": {
        "type": "code",
        "affected": "the code and behavior",
        "facts_about": "the code",
        "after_review": "implement the fixes",
        "while_running": (
            "don't edit tracked files or commit. The review covers the code "
            "as committed, and a change ends it. Implementation starts after "
            "the Decided Plan, with `/xreview:code-implement <name>`."
        ),
        "first_stop": "20 to 30 minutes",
    },
    "spec": {
        "type": "spec",
        "affected": "the part of the spec and the existing code",
        "facts_about": "the spec, the code",
        "after_review": "revise the spec",
        "while_running": (
            "don't edit tracked files or the spec, or commit. The review "
            "covers the spec and the code as they were when it started, and a "
            "change ends it. The spec is revised after the Decided Plan, with "
            "`/xreview:spec-revise <name>`."
        ),
        "first_stop": "20 to 30 minutes",
    },
}
TRACKED_CHANGED = "Tracked files changed during the call:"
SPEC_CHANGED = "The spec has changed since the review started"
# Every placeholder a template can hold that only a review can fill.
PLACEHOLDERS = {"base", "head", "spec", "branch", *WORDS["code"]}


class CheckFailed(Exception):
    """A failed precondition or check; exits 1."""


def git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def git_out(*args: str) -> str:
    result = git(*args)
    if result.returncode != 0:
        raise CheckFailed(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout


def enter_repo() -> None:
    """Change to the repo root, so every subcommand works from a subfolder."""
    result = git("rev-parse", "--show-toplevel")
    if result.returncode != 0:
        raise CheckFailed("not inside a git repository.")
    os.chdir(result.stdout.strip())


def review_dir(name: str) -> Path:
    review = REVIEWS / name
    if not NAME.fullmatch(name) or not (review / transcript.STATE).is_file():
        raise CheckFailed(
            f"no review named {name!r} in {REVIEWS}/; run "
            "/xreview:code-review or /xreview:spec-review first."
        )
    return review


def read_template(name: str) -> str:
    """Read templates/<name>.md. A name resolving outside it is refused."""
    path = (TEMPLATES / f"{name}.md").resolve()
    if not path.is_relative_to(TEMPLATES) or not path.is_file():
        raise CheckFailed(f"no template {name!r} in templates/.")
    return path.read_text(encoding="utf-8")


def review_type(state: dict) -> str:
    """ "code" or "spec". A review started on 0.3.0 has no type: it's code."""
    return state.get("type", "code")


def fill(text: str, state: dict) -> str:
    kind = review_type(state)
    found = dict(WORDS[kind])
    if kind == "code":
        found.update(base=state["base"], head=state["reviewed_head"])
    else:
        on = state["branch"]
        found["spec"] = state["spec"]
        found["branch"] = (
            f"on branch `{on}`"
            if on
            else f"at detached HEAD `{state['reviewed_head'][:7]}`"
        )
    for key, value in found.items():
        text = text.replace("{" + key + "}", value)
    return text


def review_file(review: Path, given: str) -> Path:
    """Resolve a --body or --file path against the review folder.

    A path outside the folder is refused, so the recommended allow rule
    can't be used to send any local file to Codex without a prompt.
    """
    path = (review / given).resolve()
    if not path.is_relative_to(review.resolve()) or not path.is_file():
        raise CheckFailed(f"{given!r} isn't a file inside {review}/.")
    return path


def subject(sha: str) -> str:
    return git_out("log", "-1", "--format=%s", sha).strip()


def head() -> str:
    return git_out("rev-parse", "HEAD").strip()


def branch() -> str | None:
    """The current branch, or None on a detached HEAD."""
    found = git("symbolic-ref", "--quiet", "--short", "HEAD")
    return found.stdout.strip() if found.returncode == 0 else None


def tracked(spec: Path) -> str | None:
    """The spec's path in this repo if the index or HEAD has it (a staged
    spec counts), or None. Run from the repo root."""
    root = Path.cwd().resolve()
    if not spec.is_relative_to(root):
        return None
    path = str(spec.relative_to(root))
    listed = git_out("ls-files", "-z", "--", f":(literal){path}")
    if path in listed.split("\0"):
        return path
    # git(), not git_out(): a repo without a HEAD has nothing there.
    head = git(
        "ls-tree", "-z", "--name-only", "HEAD", "--", f":(literal){path}"
    )
    found = head.returncode == 0 and path in head.stdout.split("\0")
    return path if found else None


def uncommitted(spec: Path | None = None) -> str:
    """The `git status` lines of tracked files with uncommitted changes (D7),
    or "" if there are none. Untracked files are ignored, and so is a spec
    this repo tracks: the spec check covers it."""
    args = ["status", "--porcelain", "--untracked-files=no"]
    path = tracked(spec) if spec else None
    if path:
        args += ["--", ".", f":(exclude,literal){path}"]
    return git_out(*args).rstrip()


def stash_command(spec: Path) -> str:
    """The command that stashes what uncommitted() lists, never a spec this
    repo tracks, quoted for the shell. Its paths are read from the repo's
    top folder, so it works from any folder; a `.` would take a spec in the
    folder it's run from. A plain stash can't touch an untracked spec."""
    path = tracked(spec)
    if not path:
        return "git stash push"
    keep = shlex.quote(f":(top,exclude,literal){path}")
    return f"git stash push -- :/ {keep}"


def refuse_uncommitted(spec: Path | None = None) -> None:
    changes = uncommitted(spec)
    if not changes:
        return
    if spec is None:
        raise CheckFailed(
            "uncommitted changes to tracked files; commit or stash them "
            f"first:\n{changes}"
        )
    # A plain `git stash` would take a tracked spec's own edits too.
    raise CheckFailed(
        "uncommitted changes to tracked files; commit them, or stash only "
        f"these files, first:\n{changes}\nTo stash only them: "
        f"`{stash_command(spec)}`"
    )


# --- prepare ----------------------------------------------------------------


def prepare(base: str | None, spec: str | None, name: str | None) -> None:
    """Start a code review of the commits after base, or a review of spec."""
    try:
        reviewer = f"{codex.DISPLAY_NAME} ({codex.version()})"
    except codex.CallFailed as exc:
        raise CheckFailed(
            f"{exc} Install with `brew install --cask codex`, "
            "then `codex login`."
        ) from exc
    claude_path, found_by = claude.locate()
    if not claude_path:
        raise CheckFailed(claude.SETUP)
    path = spec_path(spec) if spec is not None else None
    enter_repo()
    if path:
        prepare_spec(path, name, reviewer)
    else:
        prepare_code(base, name, reviewer)
    if found_by == "fallback":
        print(
            "\n**Note:** `claude` isn't on your PATH, so the review's Claude "
            f"session will use this session's Claude Code, `{claude_path}`. "
            "To use your own install instead, put `claude` on your PATH."
        )


def new_review(name: str) -> Path:
    exclude_reviews()
    review = REVIEWS / name
    review.mkdir(parents=True)
    (review / "messages").mkdir()
    return review


def prepare_code(base: str, name: str | None, reviewer: str) -> None:
    resolved = git("rev-parse", "--verify", "--quiet", f"{base}^{{commit}}")
    if resolved.returncode != 0:
        raise CheckFailed(f"{base!r} is not a commit.")
    base_sha = resolved.stdout.strip()
    if git("merge-base", "--is-ancestor", base_sha, "HEAD").returncode != 0:
        raise CheckFailed(f"{base} is not an ancestor of HEAD.")
    if int(git_out("rev-list", "--count", f"{base_sha}..HEAD")) == 0:
        raise CheckFailed(f"there are no commits after {base}.")
    refuse_uncommitted()

    review = new_review(unused_name(name or default_name()))
    head_sha = head()
    base_commit = (base_sha, subject(base_sha))
    head_commit = (head_sha, subject(head_sha))
    transcript.create(
        review,
        reviewer,
        {"type": "code", "base": base_sha, "reviewed_head": head_sha},
        [
            f"Base: {base_sha} — {base_commit[1]}",
            f"Reviewed head: {head_sha} — {head_commit[1]}",
        ],
    )
    print_summary(review, base_commit, head_commit)


def spec_path(given: str) -> Path:
    """The spec's full path, from the folder the command ran from. A leading
    ~ is expanded here, because the skill quotes the path for the shell."""
    path = (Path.cwd() / os.path.expanduser(given)).resolve()
    if not path.exists():
        raise CheckFailed(f"no spec at `{path}`.")
    if path.is_dir():
        raise CheckFailed(f"{path} is a folder; give the spec's file.")
    return path


def spec_name(spec: Path) -> str:
    """The spec's file name without its extension, with "spec-" in front
    unless it starts with "spec"."""
    stem = re.sub(r"[^A-Za-z0-9._-]", "-", spec.stem)
    return stem if stem.lower().startswith("spec") else f"spec-{stem}"


def place(spec: Path) -> str:
    if tracked(spec):
        return "tracked in this repo"
    if spec.is_relative_to(Path.cwd().resolve()):
        return "untracked in this repo"
    return "outside this repo"


def prepare_spec(spec: Path, name: str | None, reviewer: str) -> None:
    if spec.is_relative_to((Path.cwd() / REVIEWS).resolve()):
        raise CheckFailed(
            f"{spec} is inside .reviews/, where xreview keeps its own files. "
            "Give the path of the spec itself."
        )
    refuse_uncommitted(spec)

    review = new_review(unused_name(name or spec_name(spec)))
    shutil.copyfile(spec, review / transcript.SPEC_COPY)
    head_sha, where, on = head(), place(spec), branch()
    head_commit = (head_sha, subject(head_sha))
    state = {
        "type": "spec",
        "spec": str(spec),
        "branch": on,
        "reviewed_head": head_sha,
    }
    transcript.create(
        review,
        reviewer,
        state,
        [
            f"Spec: {spec} — {where}",
            f"Branch: {on or 'none, detached HEAD'}",
            f"Reviewed head: {head_sha} — {head_commit[1]}",
        ],
    )
    print(f"## xreview spec review `{review.name}`\n")
    print(f"- Folder: `{review}/`")
    print(f"- Spec: `{spec}`, {where}")
    print(f"- Branch: {f'`{on}`' if on else 'none, detached HEAD'}")
    print(f"- Reviewed head: `{head_sha[:7]}` {head_commit[1]}")


def default_name() -> str:
    """The branch name with / replaced by -; review-<shortsha> if detached."""
    on = branch()
    if on is None:
        return "review-" + git_out("rev-parse", "--short", "HEAD").strip()
    return on.replace("/", "-")


def unused_name(name: str) -> str:
    if not NAME.fullmatch(name):
        raise CheckFailed(
            f"review name {name!r} must match {NAME.pattern}; "
            "pass a valid --name."
        )
    candidate, n = name, 2
    while (REVIEWS / candidate).exists():
        candidate, n = f"{name}-{n}", n + 1
    return candidate


def exclude_reviews() -> None:
    """List .reviews/ in the repo's info/exclude, once (D17).

    git rev-parse --git-path gives the right file in linked worktrees too.
    """
    exclude = Path(git_out("rev-parse", "--git-path", "info/exclude").strip())
    text = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    if ".reviews/" in text.splitlines():
        return
    exclude.parent.mkdir(parents=True, exist_ok=True)
    separator = "\n" if text and not text.endswith("\n") else ""
    with exclude.open("a", encoding="utf-8") as f:
        f.write(separator + ".reviews/\n")


def print_summary(
    review: Path, base: tuple[str, str], head: tuple[str, str]
) -> None:
    span = f"{base[0]}..{head[0]}"
    commits = git_out("log", "--oneline", span).rstrip("\n")
    files = git_out("diff", "--name-status", span).rstrip("\n")
    untracked = git_out("ls-files", "--others", "--exclude-standard")
    print(f"## xreview review `{review.name}`\n")
    print(f"- Folder: `{review}/`")
    print(f"- Base: `{base[0][:7]}` {base[1]}")
    print(f"- Reviewed head: `{head[0][:7]}` {head[1]}\n")
    print(f"### Commits ({len(commits.splitlines())})\n")
    print(f"```\n{commits}\n```\n")
    print(f"### Changed files\n\n```\n{files}\n```\n")
    print("### Untracked files: not included in this review\n")
    paths = untracked.splitlines()
    print("\n".join(f"- `{path}`" for path in paths) if paths else "None.")


# --- check ------------------------------------------------------------------


def check(name: str) -> None:
    enter_repo()
    review = review_dir(name)
    state = transcript.read_state(review)
    problems = tree_problems(review, state) + prompt_problems(review, state)
    if problems:
        raise CheckFailed("\n".join(problems))
    print("ok")


def frozen_spec(state: dict) -> Path | None:
    return Path(state["spec"]) if review_type(state) == "spec" else None


def spec_changed(review: Path, state: dict) -> str | None:
    """The spec check: what to do if the spec differs from the copy saved
    at prepare or is gone, else None."""
    spec = frozen_spec(state)
    if spec is None:
        return None
    copy = review / transcript.SPEC_COPY
    try:
        if spec.read_bytes() == copy.read_bytes():
            return None
    except OSError:
        pass
    return (
        f"{SPEC_CHANGED}: `{spec}`. This "
        f"review covers the version in `{copy}`. To keep this review, copy "
        f"that file back to `{spec}`. To review the new version instead, run "
        "/xreview:spec-review again in the session that wrote the spec."
    )


def tree_problems(review: Path, state: dict) -> list[str]:
    """The tree check (§8.4) on an existing review: HEAD is still the
    reviewed head, tracked files are clean, and a spec is unchanged. Each
    problem says what to do about it."""
    problems = []
    reviewed, now = state["reviewed_head"], head()
    if now != reviewed and review_type(state) == "spec":
        problems.append(
            f"HEAD has moved since prepare (reviewed {reviewed[:7]}, now "
            f"{now[:7]}). This review reads the code at {reviewed[:7]} only. "
            "To review the spec against the new commits, run "
            "/xreview:spec-review again in the session that wrote the spec."
        )
    elif now != reviewed:
        problems.append(
            f"HEAD has moved since prepare (reviewed {reviewed[:7]}, now "
            f"{now[:7]}). This review covers {reviewed[:7]} only. To review "
            "the new commits, run /xreview:code-review again in the session "
            "that wrote the code."
        )
    problems += filter(None, [spec_changed(review, state)])
    spec = frozen_spec(state)
    changes = uncommitted(spec)
    if changes and spec is None:
        problems.append(
            "uncommitted changes to tracked files; stash them to keep this "
            f"review (a commit would move HEAD):\n{changes}"
        )
    elif changes:
        problems.append(
            f"uncommitted changes to tracked files:\n{changes}\nStash only "
            f"these files to keep this review: `{stash_command(spec)}`. A "
            "commit would move HEAD, and a plain `git stash` would also "
            "stash the spec's own edits."
        )
    return problems


def tree_changes(review: Path, state: dict) -> list[str]:
    """What changed during a reviewer call (D21), with no remedy: the change
    may be the reviewer's, so committing it would be wrong. A changed spec
    gets the spec check's own message, since copying it back is right
    either way."""
    changes = []
    reviewed, now = state["reviewed_head"], head()
    if now != reviewed:
        changes.append(
            f"HEAD moved during the call (was {reviewed[:7]}, now {now[:7]})."
        )
    changes += filter(None, [spec_changed(review, state)])
    lines = uncommitted(frozen_spec(state))
    if lines:
        changes.append(f"Tracked files changed during the call:\n{lines}")
    return changes


def prompt_problems(review: Path, state: dict) -> list[str]:
    """The prompt check (§8.4): the Simplification block word for word, and
    both commit SHAs."""
    path = review / "reviewer-prompt.md"
    if not path.is_file():
        return [f"{path} is missing."]
    text = path.read_text(encoding="utf-8")
    if review_type(state) == "spec":
        return spec_prompt_problems(path, normalize(text), state["spec"])
    problems = []
    if normalize(simplification_block()) not in normalize(text):
        problems.append(
            f"{path} doesn't contain the Simplification block word for word."
        )
    named = {h.lower() for h in SHA_LIKE.findall(text)}
    commits = (("base", state["base"]), ("head", state["reviewed_head"]))
    for label, sha in commits:
        if not any(sha.startswith(h) for h in named):
            problems.append(
                f"{path} doesn't name the {label} commit ({sha[:7]}) in full "
                "or as a prefix of at least 7 characters."
            )
    return problems


def spec_prompt_problems(path: Path, text: str, spec: str) -> list[str]:
    """The spec prompt check: each section the guide says to include
    verbatim, and the spec's full path. text is normalized."""
    problems = [
        f"{path} doesn't contain the {section.split('.', 1)[0]} section word "
        "for word."
        for section in spec_sections()
        if normalize(section) not in text
    ]
    if not names_path(text, normalize(spec)):
        problems.append(f"{path} doesn't give the spec's full path, `{spec}`.")
    return problems


def spec_sections() -> list[str]:
    """The sections the spec reviewer-prompt guide says to include
    verbatim, one per blank-line-separated block."""
    guide = read_template("spec/reviewer-prompt-guide")
    text = guide.split(SECTIONS_START, 1)[1].split(SECTIONS_END, 1)[0]
    return [block.strip() for block in text.split("\n\n") if block.strip()]


def names_path(text: str, path: str) -> bool:
    """Whether text holds path whole: with no character that could continue
    a path right before or after it, though a full stop may end a sentence
    after it."""
    whole = rf"(?<![\w./~-]){re.escape(path)}(?![\w/~-]|\.[\w/~-])"
    return re.search(whole, text) is not None


def simplification_block() -> str:
    """The text after the marker in the reviewer-prompt guide, to the end of
    that paragraph."""
    guide = read_template("code/reviewer-prompt-guide")
    return guide.split(BLOCK_MARKER, 1)[1].split("\n\n", 1)[0].strip()


def normalize(text: str) -> str:
    """Remove blockquote markers at line starts, then collapse each run of
    whitespace to one space."""
    unquoted = re.sub(r"^[ \t]*(?:>[ \t]?)+", "", text, flags=re.M)
    return " ".join(unquoted.split())


# --- reviewer messages ----------------------------------------------------


def compose(templates: list[str], state: dict, body: str) -> str:
    """The templates in order, then the body, one blank line apart (§8.2).

    Placeholders are filled in the templates only; the body is never changed.
    """
    parts = [fill(read_template(name), state) for name in templates]
    return "\n\n".join(part.rstrip("\n") for part in [*parts, body]) + "\n"


def record_failure(
    review: Path,
    received: str,
    run_dir: Path,
    error: Exception | None,
    changed: list[str],
    who: str = codex.DISPLAY_NAME,
) -> Exception:
    """Append the (FAILED) or (UNCERTAIN) section for a reviewer call that
    raised error, or whose response was rejected because the tree changed,
    and return the exception to raise: CallUncertain if the call may have
    run, otherwise CallFailed."""
    uncertain = isinstance(error, codex.CallUncertain)
    if uncertain:
        summary = f"{who} call is uncertain: {error}"
    elif error:
        summary = f"{who} call failed: {error}"
    else:
        summary = (
            "The response was rejected: the tree changed during the call."
        )
    restore = []
    if changed:
        restore = ["Restore the tree before any retry."]
        spec_review = review_type(transcript.read_state(review)) == "spec"
        if (
            spec_review
            and any(c.startswith(TRACKED_CHANGED) for c in changed)
            and not any(c.startswith(SPEC_CHANGED) for c in changed)
        ):
            restore = [
                "Restore only the tracked files listed above before any "
                "retry, not the spec."
            ]
    details = "\n\n".join(
        [summary, *changed, *restore, f"Diagnostics: `{run_dir}/`"]
    )
    label = "UNCERTAIN" if uncertain else "FAILED"
    run = run_dir.name[:2]
    transcript.append(
        review,
        f"{received} ({label})",
        details,
        f"{transcript.now()} · run {run}",
    )
    kind = codex.CallUncertain if uncertain else codex.CallFailed
    article = "an" if uncertain else "a"
    return kind(
        f"{details}\nThe transcript has {article} ({label}) section for "
        f"run {run}."
    )


def duration(seconds: float) -> str:
    minutes, secs = divmod(round(seconds), 60)
    return f"{minutes}m {secs}s" if minutes else f"{secs}s"


# --- prompt and append ------------------------------------------------------


def prompt(name: str | None, template: str) -> None:
    """Print a template for Claude to follow, filled for the review named."""
    enter_repo()
    text = read_template(template)
    if name is not None:
        text = fill(text, transcript.read_state(review_dir(name)))
    elif any("{" + key + "}" in text for key in PLACEHOLDERS):
        raise CheckFailed(f"template {template!r} needs a review name.")
    print(text.rstrip("\n"))


def append(name: str, heading: str, file: str) -> None:
    """Append one of Claude's sections to the transcript, word for word."""
    enter_repo()
    review = review_dir(name)
    text = review_file(review, file).read_text(encoding="utf-8")
    transcript.append(review, heading, text, transcript.now())
    print(f'Appended "{heading}" to {review / transcript.TRANSCRIPT}.')


def decision_numbers(text: str) -> list[int]:
    """Decision numbers such as "2,4", in the order given, without
    repeats."""
    try:
        numbers = [int(part) for part in text.split(",") if part.strip()]
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"{text!r} isn't a list of decision numbers such as 2,4."
        ) from None
    if not numbers:
        raise argparse.ArgumentTypeError("no decision numbers given.")
    return list(dict.fromkeys(numbers))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="xreview", description="Cross-model review runner."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = preparer = sub.add_parser(
        "prepare", help="check git, create the review folder"
    )
    p.add_argument(
        "base", nargs="?", help="base commit; the review covers <base>..HEAD"
    )
    p.add_argument(
        "--spec", help="the spec to review, instead of a base commit"
    )
    p.add_argument(
        "--name",
        help="review name (default: the branch name, or the spec's file name)",
    )
    p.set_defaults(run=lambda a: prepare(a.base, a.spec, a.name))

    p = sub.add_parser("check", help="run the tree check and the prompt check")
    p.add_argument("name")
    p.set_defaults(run=lambda a: check(a.name))

    p = sub.add_parser(
        "run", help="run the review, or pick it up where it stopped"
    )
    p.add_argument("name")
    p.add_argument(
        "--retry-uncertain",
        action="store_true",
        help="send again a call that may have run",
    )
    p.add_argument(
        "--no-decision-rounds",
        action="store_true",
        help="end the plan with Claude's own ranking, with no Codex round",
    )
    p.add_argument(
        "--claude-model",
        help="Session B's model (default: your Claude Code settings)",
    )
    p.add_argument(
        "--claude-effort",
        help="Session B's effort level (default: your Claude Code settings)",
    )
    p.set_defaults(
        run=lambda a: runner.run(
            a.name,
            a.retry_uncertain,
            a.no_decision_rounds,
            a.claude_model,
            a.claude_effort,
        )
    )

    p = sub.add_parser("status", help="show where a review stands")
    p.add_argument("name")
    p.set_defaults(run=lambda a: status.status(a.name))

    for command, what in (
        ("ask-claude", "send the developer's words to the review's Claude"),
        ("ask-codex", "send the developer's words to the review's Codex"),
        ("rank", "have a new decision ranked by both reviewers"),
        ("finalize", "have Claude write the Decided Plan"),
    ):
        p = sub.add_parser(command, help=what)
        p.add_argument("name")
        p.add_argument(
            "--file",
            required=True,
            help="the developer's words, in inbox/ in the review folder",
        )
        p.add_argument("--retry-uncertain", action="store_true")
        if command == "ask-codex":
            p.add_argument(
                "--decisions",
                type=decision_numbers,
                help="the decisions the words are about, such as 2,4",
            )
        p.set_defaults(
            run=lambda a, kind=command: runner.at_stop(
                kind,
                a.name,
                a.file,
                a.retry_uncertain,
                getattr(a, "decisions", None),
            )
        )

    p = sub.add_parser("prompt", help="print a template for Claude to follow")
    p.add_argument("name", nargs="?")
    p.add_argument(
        "--template", required=True, help="name under templates/, without .md"
    )
    p.set_defaults(run=lambda a: prompt(a.name, a.template))

    p = sub.add_parser("append", help="append Claude's section to transcript")
    p.add_argument("name")
    p.add_argument("--heading", required=True)
    p.add_argument(
        "--file",
        required=True,
        help="Claude's file, relative to .reviews/<name>/",
    )
    p.set_defaults(run=lambda a: append(a.name, a.heading, a.file))

    args = parser.parse_args(argv)
    if args.command == "prepare" and (args.base is None) == (
        args.spec is None
    ):
        preparer.error("give either a base commit or --spec <path>.")
    try:
        args.run(args)
    except CheckFailed as exc:
        print(f"xreview: {exc}", file=sys.stderr)
        return 1
    except codex.CallFailed as exc:
        print(f"xreview: {exc}", file=sys.stderr)
        return 3
    except codex.CallUncertain as exc:
        print(f"xreview: {exc}", file=sys.stderr)
        return 4
    return 0
