Write a handoff for a fresh Claude Code session that will evaluate an
external reviewer's critique of the spec `{spec}`. That session has no
history with this work. Include:

- The problem the spec solves and why now, then what it proposes, in a
  few lines.
- Full paths of everything it should read before the feedback arrives:
  the spec at `{spec}`, and the existing code, tests and docs the spec
  depends on or makes claims about.
- Deliberate decisions and tradeoffs, each with its reason, stated as
  fact, not argument — so the session can recognize findings that are
  correct but missing context.
- Known gaps and anything you weren't sure about. Be specific.
- Any of the developer's standing instructions that bear on the review,
  such as rules for how documents are written, quoted word for word. The
  session won't see the developer's own `CLAUDE.md`.

End with: "Read these now. Don't change any files. The reviewer's
feedback will follow." Output only the handoff itself, with no preamble.
