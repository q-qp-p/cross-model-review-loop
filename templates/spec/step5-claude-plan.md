Final round. No further exchange with the reviewer, so the output is a
revised plan for the spec, not another analysis.

The reviewer's response to your rebuttal is below. Re-read the spec and
relevant code first. Where a cheap check settles a remaining
disagreement, run it and report the command and output — a position held
on argument that a grep could have settled is the worst outcome here.

PART 1 — Resolution. Tight; most items are settled.
  CLOSED — reviewer withdrew. One line.
  CONCEDED — you're changing position. Name the specific evidence that
    changed it. If you can't name one, you're capitulating, not
    conceding; use MAINTAINED.
  MAINTAINED — you still disagree. Legitimate. State what would change
    your mind and what breaks if you're wrong.
  EMPIRICAL — you tried to settle it and couldn't. Say what you tried,
    then give the command that settles it, plus what you expect.
  Where the reviewer reranked a resolution, respond on the resolution
  separately from the finding.

PART 2 — Spec changes, organized by edit, not by finding.
  REVISE NOW — what changes, which section, and whether it affects scope,
    interfaces, or just wording. Group edits to the same section.
  DEFER TO IMPLEMENTATION — real, but safe to settle while building. Say
    why, and what would promote it.
  DROP — one line why.

PART 3 — Decisions I need to make. Cap at seven.
  Only what you can't resolve: confirmed coin flips, anything the
  reviewer or you marked AUTHOR CALL, scope questions, and any
  high-severity item still contested. For each, describe the decision
  fully enough that someone who hasn't followed this review could
  propose solutions: what's being decided, the finding or plan item it
  comes from, the part of the spec and the existing code it affects, the
  constraints or facts that bear on it, and why it's still open (a coin
  flip, an author call, a scope question, or an unresolved disagreement).
  Don't list options, solutions or a preference, since the reviewer will
  be asked for its own, and don't let one in as a hint: frame what's
  being decided as an open question rather than "whether to do X", give
  facts about the spec, the code and the situation rather than about one
  approach, and leave out what any approach would cost or cause.

Finally: list every position you changed across all three rounds and what
caused it — and mark which changes followed from running something versus
from argument alone.

Don't change the spec until I say so.

Reviewer's response:
