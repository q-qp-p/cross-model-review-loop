---
description: Session A or a fresh session. Make a spec review's Decided Plan edits to the spec, then record Final Changes.
argument-hint: <review-name>
disable-model-invocation: true
allowed-tools: Bash(xreview *)
---

# Revise the spec from the Decided Plan

Review name: $0

This session revises the spec from the Decided Plan of a finished spec review. It may be Session A, the session that wrote the spec, or a fresh session with no history. If no review name was passed to this command, ask the user for it and stop.

First run `xreview prompt --template shared/protocol` and follow it. Never stage, commit or push.

1. Run `xreview check $0`, then read `.reviews/$0/decided-plan.md`. If the file doesn't exist, tell the user and stop. If the check says the spec changed, an earlier run of this command may have edited it: tell the user that copying `.reviews/$0/spec-reviewed.md` back to the spec starts the revision over, and stop. The spec is the file named by `spec` in `.reviews/$0/state.json`.
2. Make the edits under Revise now, in order, to the spec and nothing else. Work from `decided-plan.md`, and read `.reviews/$0/transcript.md` only for background. Where an edit's Change line quotes new text, use it word for word. Elsewhere, write in the spec's own style, and change only what the edit calls for.
3. Add the plan's Deferred to implementation items to the spec, one line each with the plan's reason and the condition that would promote it: in the spec's own open-questions section if it has one, otherwise in a new section at the end headed "Settle during implementation".
4. Write Final Changes to `.reviews/$0/messages/final-changes.md`, then run `xreview append $0 --heading "Final Changes" --file messages/final-changes.md`. List:
   - each edit's number and section, and what changed;
   - the plan's Deferred to implementation and Dropped items, copied from it;
   - any departure from the plan, with its reason.
5. Tell the user the spec is revised and left uncommitted, and that `diff .reviews/$0/spec-reviewed.md <spec path>` shows every change against the version reviewed. If the spec is tracked, they commit it themselves.
