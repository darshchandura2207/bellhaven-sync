# Writeup

**Result.** 35 locations on the website, 121 CRM accounts. 16 were already right. I approved fixes for the rest: 9 names, 4 re-parents, 2 change-of-ownership accounts, 7 duplicates, 4 new accounts, 2 facilities flagged as gone, plus Sandusky, a ZIP and a PO Box note. All 31 proposals are applied, and a fresh run finds all 35 locations correct with nothing left to propose.

**Matching approach.** I match on street address, not name, because a sale changes the name and the building stays put. I tested the alternative on this data: even with city added, name matching finds 27 of the 38 true pairs and misses every rebranded facility, so it would have created five second accounts. A similar name alone never matches; the Amberly Manor in Colorado and the Union Square on another street are shown as look-alikes and left alone.

**The SOP.** An account with revenue and open AR stays exactly as it is. Marietta and Tiffin get a new Bellhaven account and a `chow_current_account` link. Sandusky went the other way (sold to Millstone, which already has an account), so I link and create nothing.

**Judgment calls.** I approached this as an analyst on the team would, so the goal was a correct CRM, not a tool. Facilities gone from the website are Needs Review, not Inactive: likely still open and still a prospect. Kettering has three records; I keep the one with no parent and retire the two under former owners. The Owosso duplicate held a contact, so it moves with the approval.

**How I used AI tools.** Built with Claude Code, run as a process and not a single prompt.
- *Answer first.* It worked out the right answer per location by hand before writing code, then turned each tricky case into a test.
- *Three verification passes.* I sent it back twice to re-check everything from a different angle and to defend each choice against the alternatives with data. The name-matching comparison came from that.
- *Independent review agents.* Two separate agents that had not written the code: one attacked it, one graded it against this brief. They found real problems: a gap in the stale check that could have created an unwanted account, a comparison that was unfair to name matching, a schedule file that would have lost reviewer decisions, and safeguards with no test. All fixed.
- *Guardrails.* Nothing writes without approval. The SOP is checked again on live numbers at approval. A card that changed since it was shown is not written. The scrape aborts if the site looks broken. Decided items are never re-proposed. 32 safeguards each fail a test when removed. Every approval was rehearsed on a local stand-in CRM before the real one.

**What I'd build next.** Administrator sync (11 of 31 accounts lack the website's administrator), a parent-level flag (Harborview has no active facilities left), and a two-day wait before calling a facility gone.
