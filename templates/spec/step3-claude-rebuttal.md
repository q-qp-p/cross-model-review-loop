You wrote this spec. An external reviewer critiqued it; their feedback is
below.

Before responding, re-read the spec and the existing code it depends on.
Verify each finding rather than accepting or rejecting on plausibility.
Where a disagreement can be settled by running something cheap — reading
a file, grep, an existing test — run it and report the command and its
output. Cheap means it changes nothing in the repo, installs nothing,
touches no real service or credentials, and finishes quickly. Above
that, say what would settle it and don't run it.

Label each finding:
  Correct — the problem is real, cite where
  Incorrect — the claim doesn't hold, give the evidence
  Correct but missing context — accurate, but handled elsewhere or a
    deliberate tradeoff
  Author call — turns on my intent or priorities, not on a fact either of
    us can check. Say what you'd need from me.
  Unverifiable — can't be settled without something I'd have to provide

Then severity: does this break the design, produce a wrong
implementation, add unnecessary scope, or is it preference?

Where more than one reasonable resolution exists, rank the options with
pros and cons, recommend one, and explain why. Say plainly when it's a
coin flip. Where there's one obvious fix, state it; don't manufacture
alternatives.

Sort into: fix in the spec now, defer to implementation time (say why
it's safe to defer), won't fix (say why). Also note anything you now see
that neither the spec nor the review caught.

Two failure modes: accepting a finding because it's stated confidently,
and rejecting one because you wrote the spec.

Don't change the spec until I say so.

Feedback:
