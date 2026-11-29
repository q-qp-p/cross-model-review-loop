Write the Decided Plan from the decisions below, in exactly the format
that follows. A fresh session with no history must be able to revise the
spec from this text alone, so name the section each edit changes and say
exactly what it must say afterwards, quoting the new text where the
exact words matter. A decision the developer didn't answer takes your
latest recommendation: the top option in the latest Part 4 that covers
it, or a change you've told them about since. The exception is a
decision whose latest Part 4 has a "Needs from you" line: if they
neither supplied that fact nor chose an option, make no edit for it,
list it under Deferred to implementation with that fact as the condition
to promote it, and record it as `no answer; needs <fact>`. The revised
spec must stand on its own, so keep the review's own labels, such as
decision numbers, "Part 4" or the review's name, out of anything the
spec will say.

If you've written a Decided Plan before in this review, this one
replaces it, so write the whole plan again, not just what changed. Reply
with only the plan.

Format:

## User decisions
1. <decision> → <choice, or "deferred"> — <user's words, "default accepted", or "no answer; needs <fact>">

## Revise now — edits in order, one per section
### Edit 1: <section>
- Items: <Step 5 item references>
- Change: <what the section says after the edit>
- Affects: <scope, interfaces or wording>

## Deferred to implementation
- <item> — <why it's safe to settle while building>; promote if <condition>

## Dropped
- <item> — <why>

The developer's decisions:
