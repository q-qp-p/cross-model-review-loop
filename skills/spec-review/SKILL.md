---
description: Session A. Run a Claude and Codex review of a spec against the code it builds on, then carry your words to both reviewers at each stop.
argument-hint: <spec-path> [--no-decision-rounds] [--claude-model <model>] [--claude-effort <level>]
disable-model-invocation: true
allowed-tools: Bash(xreview *)
---

# Cross-model spec review (Session A)

Spec: $0
Arguments: $ARGUMENTS

You are the session that wrote the spec under review. The review covers the spec against the code in this repository as it is now. If no spec path was passed to this command, ask the user for one and stop. There is no default. The options, after the spec path, are `--no-decision-rounds`, `--claude-model <model>` and `--claude-effort <level>`. If the arguments hold anything else, tell the user that, and stop.

First run `xreview prompt --template shared/protocol` and follow it.

1. Run `xreview prepare --spec "$0"`. If it fails, show the error and stop. Otherwise show the user its summary, without asking for confirmation. The summary's heading gives the review name, `<name>`.
2. Run `xreview prompt <name> --template spec/reviewer-prompt-guide` and follow it. Write the prompt to `.reviews/<name>/reviewer-prompt.md`. The file contains only the prompt, with no preamble.
3. Run `xreview prompt <name> --template spec/claude-handoff-guide` and follow it. Write the handoff to `.reviews/<name>/claude-handoff.md`.
4. Run `xreview check <name>`. If the prompt check fails, rewrite `reviewer-prompt.md` so it contains the four sections word for word and the spec's full path, and run the check again. If it still fails, or another check fails, show the failure and stop.
5. Run `xreview prompt <name> --template shared/messenger` and follow it for the rest of this review, starting the review with `xreview run <name>`, plus any of those options that were passed.
