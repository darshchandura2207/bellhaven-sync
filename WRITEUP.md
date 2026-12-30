# Writeup

**Result.** 35 locations on the website, 121 CRM accounts. 16 were already right. I approved fixes for the rest: 9 names, 4 re-parents, 2 change-of-ownership accounts, 7 duplicates, 4 new accounts, 2 facilities flagged as gone, plus Sandusky, a ZIP and a PO Box note. All 31 proposals are applied, and a fresh run now finds all 35 locations correct in the CRM with nothing left to propose.

**Matching.** I match on street address, not name, because a sale changes the name and the building stays put. I tested names on this data: even with city added, name matching finds 27 of the 38 true pairs and misses every rebranded facility, so it would have created five second accounts. A similar name alone never matches; the CRM has an Amberly Manor in Colorado and a Union Square at another street, and both are left alone.

**The SOP.** Billing needs an account with revenue and open AR preserved, so it must stay as it is. Marietta and Tiffin get a new Bellhaven account and a `chow_current_account` link, nothing else. Sandusky went the other way (sold to Millstone, which already has an account), so I link to it and create nothing. The rule is checked again on live numbers at approval.

**Judgment calls.** Facilities gone from the website are Needs Review, not Inactive: likely still open and still a prospect. Kettering has three records; I keep the one with no parent and retire the two under former owners, the same rule as everywhere else. The Owosso duplicate held a contact, so it moves with the approval.

**AI tools.** Built with Claude Code. I had it work out the right answer per location by hand before writing code, then turn each tricky case into a test. I then ran two independent AI reviews, one attacking the code and one grading against this brief. They found real problems: a gap in the stale check that could have created an unwanted account, a name-matching comparison that was unfair to the alternative, a schedule file that would have lost reviewer decisions, and safeguards with no test. All fixed; 32 safeguards now each fail a test when removed. Every approval was rehearsed on a local stand-in CRM before I ran it against the real one. In the demo I reject one cosmetic rename to show that path, then reopen and approve it so the CRM carries the website's exact name.

**Next.** Administrator sync (11 of 31 accounts lack the website's administrator), a parent-level flag (Harborview has no active facilities left), and a two-day wait before calling a facility gone.
