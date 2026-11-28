The spec is drafted. Write the prompt I'll paste into a fresh session
with an external reviewer that has no history with this repo. For any resource that the
external reviewer should have as context, give the full filepath. Also give the git branch name.

Structure it as:

- Repo context: stack, conventions, and what already exists that this
  spec builds on.
- The problem: what's broken or missing, and why now. Not the solution.
- What the spec proposes: mechanically, in a few lines.
- Scope: what's explicitly out, and what's deferred to later work.
- EXISTING CODE THIS DEPENDS ON: full paths, one per line, each with the
  claim the spec makes about it. This is the highest-value block — most
  spec defects are wrong assumptions about code that already exists.
- Constraints that are genuinely closed: external facts, not choices I
  made. Say why each is closed.
- Design choices open to challenge: state each and its reason as a fact,
  not an argument. Don't write these to persuade.
- Where I'm least confident: the parts you'd attack first reviewing this
  cold, and anything where you weren't sure. Be specific.
- Review priorities, ordered, stated once.

Then include these sections verbatim in the prompt:

  VERIFY BEFORE ASSERTING. Where a claim about existing code can be
  checked cheaply — reading a file, grep, running an existing test — check
  it before writing the finding, and report the command and its actual
  output. Cheap means it changes nothing in the repo, installs nothing,
  touches no real service or credentials, and finishes quickly. If
  checking it isn't cheap, label it UNVERIFIABLE and name what you'd need.
  For a claim about something outside the repo, such as how a library or
  API behaves, look it up in public sources, keeping searches generic,
  with no project code or names.
  Any code snippet in the spec: trace it against the real signatures it
  calls. Snippets are where wrong assumptions hide.

  SIMPLICITY. Measure in concepts a reader must hold, moving parts, and
  new surface area — not in words. Flag: a component that could be a
  function; a config option that will only ever hold one value; an
  abstraction with one implementation; a phase that could collapse into
  an adjacent one; generality for a case not in scope; anything solving a
  problem the stated problem doesn't contain. For each, say what breaks
  if it's cut. Also flag the reverse — anywhere the spec is too thin and
  will be underspecified at implementation time.

  ANTI-OVERENGINEERING. Anything proposed must name the concrete failure
  it prevents. "Best practice," "more robust," "future-proof" are not
  reasons. I would rather be told to cut three things than add one.

  OUTPUT. Findings, most severe first. Each: the section or line of the
  spec, the defect in one sentence, a concrete scenario where it produces
  a wrong outcome, and the smallest fix. Label each:
    WRONG        — the spec asserts something untrue about the code or
                   the problem
    UNDERSPEC    — an implementer would have to guess, and could guess
                   wrong. Say what they'd guess.
    CONTRADICTS  — two parts of the spec conflict. Quote both.
    OVERBUILT    — solves more than the problem needs
    UNVERIFIABLE — can't be settled from what's here. Say what's needed.
    AUTHOR CALL  — turns on intent or priorities the spec doesn't state.
                   Not a defect; a question for me.
    STYLE        — preference. Say so plainly.
  Quote the spec text you're reacting to. Don't rewrite the spec.

Two things to avoid: framing so tight the review only confirms what I
already believe, and hedging that turns the design-choices section into a
defense brief.

The spec under review is `{spec}`; give that full path in the prompt.
The existing code it builds on is this repository, {branch}.
Also state in the prompt: the reviewer has read-only access and should
not modify any files; the reviewer should not read anything under
`.reviews/`, which holds this review's own working files; and, apart
from the repo under review and any file this prompt names, it should not
read other AI sessions' records, meaning conversation logs, memory or
scratch folders, such as those under `~/.claude`, `~/.codex/sessions` or
`/tmp/claude-*`. Also add this to the prompt word for word, as a standing
rule for the whole session: If something you need to know can be found
out, find it out before answering: read the code, run something
harmless, or look it up in public sources. Say what you did and what you
found. Only if you can't, say what would settle it. Harmless means it
changes nothing in the repo, installs nothing, touches no real service
or credentials, and finishes quickly. Keep searches generic, with no
project code or names. Output only the prompt itself, with no preamble.
