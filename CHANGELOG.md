# Changelog

All notable changes to this project will be documented in this file.

The format is based on **Keep a Changelog** (https://keepachangelog.com/en/1.1.0/),
and this project adheres to **Semantic Versioning** (https://semver.org/).

## [0.5.0] - 2026-12-02

### Changed

- **Session B reviews on its own first** — In code and spec reviews, Session B's first turn looks for problems on its own, from the handoff, while Codex reviews. Neither sees the other's review until both are done; then Session B rebuts Codex's review in its second turn. A code review's first message to Session B changed on purpose.
- **One failed first review keeps the other** — If Codex's review or Session B's own review fails, the other finishes and is kept, and a retry sends only the one that failed.
- **Status shows both reviewers** — While Codex and Session B review side by side, `xreview status` shows each one's time, tool count and last actions.

### Fixed

- **Stash advice in spec reviews** — When other tracked files have uncommitted changes, a spec review names only those files to stash, so a plain `git stash` can't take the spec's own edits with it.
- **A failed Codex turn is failed, not uncertain** — When Codex reports that its turn failed, the call exits 3, and a plain rerun retries it.
- **Codex's error is shown** — A failed Codex call's message ends with the last error Codex reported, which it may not print on stderr.

## [0.4.0] - 2026-11-28

### Added

- **Spec review** — `/xreview:spec-review <spec-path>` runs the Claude and Codex debate on one spec, against the code it builds on, with the developer's spec review prompts. The spec can be tracked or untracked, in the repo or in another folder or repo. A copy saved at the start is what the review covers, and a change to the spec, HEAD or a tracked file ends its stops.
- **`/xreview:spec-resume <review-name>`** — Picks up a spec review from any conversation.
- **`/xreview:spec-revise <review-name>`** — Makes the Decided Plan's edits to the spec, adds its deferred items, and records Final Changes. It never stages or commits.
- **`xreview prepare --spec <path>`** — Starts a spec review from the command line.

### Changed

- **Reviews record their type** — `state.json` has a `type`. A review started on 0.3.0 has none and runs as a code review.

## [0.3.0] - 2026-11-18

### Added

- **One-session review** — `/xreview:code-review <base-commit>` runs the whole review from the session that wrote the code, through `xreview run` in the background: Codex's review, a sandboxed headless Claude session's rebuttal, Codex's response, Claude's plan and a first ranking round. At each stop, the session only carries the developer's exact words to both reviewers.
- **`/xreview:code-resume <review-name>`** — Picks up a review from any conversation.
- **Stop commands** — `xreview status`, `ask-claude`, `ask-codex [--decisions]`, `rank` and `finalize`.
- **`--claude-model` and `--claude-effort`** — Set the second Claude session's model and effort.
- **Recovery** — A rerun after an interruption waits for a live reviewer or reuses a finished answer. A call that may have run (exit code 4) is sent again only with `--retry-uncertain`.

### Changed

- **BREAKING** — **Install name is now `xreview@xreview`** — The repo and its marketplace are renamed `xreview`. Remove the `cross-model-review-loop` marketplace, add `betsyhcamp/xreview`, and install `xreview@xreview`.
- **BREAKING** — **The second Claude session needs Claude Code's sandbox and Auto mode** — It has only read, shell and web tools and can't write to the repo. Without the sandbox or Auto mode, the review stops before calling Codex (exit code 3).
- **Blind ranking is enforced** — Codex ranks first, and Claude's ranking turn can't read Codex's ranking.
- **The plugin has a version** — GitHub installs update only when a release raises it.
- **`code-implement` commit subjects** — Each group's title follows the repo's prefix, with no review labels.

### Removed

- **BREAKING** — **`code-prepare` skill** — `/xreview:code-review` now does its work and takes a base commit, not a review name.
- **BREAKING** — **`xreview start` and `xreview continue`** — Replaced by `xreview run` and the stop commands.

## [0.2.0] - 2026-11-08

### Added

- **`--no-decision-rounds`** — Skips Codex's ranking; the plan ends with Claude's own ranked options.
- **Find out first** — Both models read code, run harmless checks or search public sources before asking the developer.
- **Blocked decisions** — Options name what only the developer knows. An unanswered blocked decision is deferred unchanged.

### Changed

- **The first ranking round runs automatically** — After the plan, both models rank options for every open decision. Later rounds run on request.
- **Merged options replace the top-pick comparison** — Claude merges both rankings into one ranked set, each option tagged by source, with pros, cons and a recommendation.
- **The open-decision list has no options** — It describes each decision without hints, so Codex proposes its own options.
- **Finalizing** — Unanswered decisions take the latest recommendation.

## [0.1.0] - 2026-10-10

### Added

- **xreview plugin** — Codex reviews the committed changes, a fresh Claude session rebuts, Codex responds, and Claude writes a plan. After the developer decides the open items, Claude implements it as one commit per group. The repo is its own marketplace.
- **Skills** — `code-prepare` writes Codex's prompt and a handoff; `code-review` runs the review, optional decision rounds and the Decided Plan; `code-implement` makes one commit per plan group, then runs the tests.
- **Runner** — `bin/xreview` (Python 3.10+, standard library only) with `prepare`, `check`, `start`, `continue`, `prompt` and `append`. Each review keeps an append-only Markdown transcript in `.reviews/<name>/`.
- **Codex adapter** — Read-only sandbox, one resumed session for every exchange. A response is rejected if its event stream is malformed, it comes from a different session, or HEAD or a tracked file changed during it.

<!--
Guidelines:
- Keep entries user-facing: what changed, not how.
- Group changes under Added/Changed/Deprecated/Removed/Fixed/Security, and mark breaking changes **BREAKING**.
- Every merge to main is a release: the PR adds its version section, with the date it merges, and bumps "version" in .claude-plugin/plugin.json.
-->

[0.1.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.1.0
[0.2.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.2.0
[0.3.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.3.0
[0.4.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.4.0
[0.5.0]: https://github.com/betsyhcamp/xreview/releases/tag/v0.5.0
