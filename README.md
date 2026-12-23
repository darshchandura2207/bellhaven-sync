# Bellhaven sync

Keeps the CRM's picture of who owns which Bellhaven facility in line with Bellhaven's own website.

Every day it scrapes the operator's website, compares it with the CRM, and puts proposed fixes in a review queue. A person approves or rejects each one. Only an approval writes to the CRM.

```
website  ->  scraper  ->  matcher  ->  proposals (with evidence)  ->  review app  ->  CRM API
                 CRM API (read) ->                                    approve = write
```

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env          # add your CRM token

python -m pytest -q           # 42 tests: matching rules, the billing SOP, safe re-runs
python run_pipeline.py        # scrape + match + queue proposals. Reads the CRM, never writes
python app.py                 # review app at http://127.0.0.1:5050
```

To practise without touching the real sandbox, add `REHEARSAL=1` in front of the last two commands. The pipeline then uses a local copy of the CRM (`python run_pipeline.py --reset-rehearsal` wipes it).

## What it found in the sandbox

35 website locations, 121 CRM accounts. Every location is accounted for: 16 already have a correct account, 15 have an account that needs a fix, 4 have no account.

That produces 32 proposals:

| Proposal | Count | Examples |
|---|---|---|
| Outdated or misspelt name | 9 | Riverbend Manor Care Center is now Bellhaven of Chagrin Falls |
| Wrong parent, re-parent directly | 4 | Lima (Harborview), Zanesville (Cedar Trail), Findlay (no parent), Kettering |
| Wrong parent, but billing says hands off | 2 | Marietta and Tiffin: new account under Bellhaven, old one linked with `chow_current_account` |
| Sold by Bellhaven to another operator | 1 | Sandusky: now Millstone, which already has an account, so link to it |
| Duplicate accounts for one facility | 7 | Monroe and Kettering each have three accounts; Owosso is entered twice |
| On the website, not in the CRM | 4 | Batavia, Carlisle PA, Amberly Manor (Hudson OH), Union Square |
| Under Bellhaven in the CRM, gone from the website | 2 | Alliance, Coldwater |
| Wrong ZIP | 1 | Portsmouth: 45626 should be 45662 |
| Contact stranded on a duplicate | 1 | Owosso: the losing copy holds a contact the survivor lacks, so move it |
| PO Box on file | 1 | Ashtabula: keep the PO Box, add the physical address to the note |

After all 32 are approved, a re-run finds 35 locations, 35 correct accounts, and nothing to propose. A test asserts exactly that.

## How matching works

The address identifies a facility. Names change every time a facility is sold or rebranded; the building does not move.

1. **Address match.** Streets are normalised first ("4850 Northwest Sylvania Avenue" equals "4850 NW Sylvania Ave"). Same street plus same city/state or ZIP is a match, whatever the account is called.
2. **Identity match when the street cannot be compared.** One CRM account holds a PO Box. It is accepted only because the name, city and state agree and something independent confirms it: the same phone number, and the website's administrator is a contact on the account.
3. **A similar name is never enough.** The CRM has an "Amberly Manor" in Colorado Springs under another parent, a "Union Square Senior Living" at a different street in the same town, and a "New Carlisle" in Ohio next to the website's Carlisle in Pennsylvania. These are shown to the reviewer as look-alikes that were ruled out, and they are never changed.
4. **Several accounts, one facility.** The survivor is picked by a fixed order: already under Bellhaven, has billing history, is Active, phone matches the website, website administrator is a contact, has more contacts, already carries the website name, and last the lowest account id. When it comes down to that last rule (Kettering), the proposals are marked medium confidence and say so.

5. **Ownership history as supporting evidence.** Bellhaven's About page names the operators whose communities joined it (Harborview in 2025, Cedar Trail in 2026). The pipeline reads that and checks it against CRM parent names. All ten CRM accounts that sit under another operator at a Bellhaven address belong to exactly those two. Juniper Point and Stonebridge, which own the look-alikes, are named nowhere on the site. This never decides a match; it is one more line of evidence on the card.

Every proposal lists its evidence line by line, so the reviewer can see why, not just what.

### Why address and not name, in numbers

I tested name-only matching against the address-confirmed pairs in this data (38 location-to-account pairs across 31 locations).

| Name similarity threshold | Correct pairs found | Wrong pairs | Locations left with no match |
|---|---|---|---|
| 0.85 or higher | 27 of 38 | 2 | 5 |
| 0.80 or higher | 27 of 38 | 15 | 5 |
| 0.70 or higher | 28 of 38 | 127 | 5 |

No threshold works. At 0.85 it would re-parent an unrelated Colorado facility to Bellhaven, attach Carlisle PA to New Carlisle OH, and create second accounts for five facilities that already have one (Chagrin Falls, Chesterton, Kettering, Zanesville, Willow Creek), because a rebrand changes the name completely. Loosening the threshold to catch those adds wrong matches faster than right ones.

Phone is not a usable key either: it agrees with the website on only 14 of the 31 confirmed matches. It is used as a tie-breaker and as confirmation, never as a requirement, and never overwritten.

## The billing SOP

> Revenue history AND outstanding AR greater than zero: do not change the parent. Create a new account under the correct parent and set `chow_current_account` on the old one.

It is enforced in two places.

- **When proposals are built** (`sync/proposals.py`, `billing_locked`). Marietta and Tiffin get a new account plus a link, and the old account is otherwise untouched: no rename, no note, no status change. Lima, Zanesville, Findlay and Kettering have no open AR, so they are re-parented directly.
- **Again at the moment of writing, on live numbers** (`sync/apply.py`, `check_sop`). If billing raises an invoice between the daily run and the reviewer's click, the write is refused and the next run proposes the new-account route instead. The proposal step and the write step do not trust each other.

Sandusky is the reverse case. It is under Bellhaven in the CRM, is not on the website, and Millstone Health Partners already has an account at the same address. It has revenue and open AR, so the old account is preserved and linked to the existing Millstone account. Creating another account there would have made a duplicate.

## Why re-runs are safe

- Each proposal has a fingerprint made from what it would change, not from the date or the wording. Approved and rejected fingerprints are never proposed again.
- An approved fix also disappears at the source: the CRM is now right, so the next run does not find it.
- Old accounts that were linked (`chow_current_account`) or marked duplicate (`duplicate_of_account`) are ignored by later runs.
- Before any write, the app re-reads the account. If someone changed it since the proposal was made, the write is refused as stale.
- A change of ownership is two API calls. If the second fails, retry picks up where it stopped and does not create the account twice.
- If a community page fails to load, or the scrape finds fewer than 80% of the locations from the last good run, the run aborts. A half-loaded website must not look like facilities leaving Bellhaven.

## Judgment calls

- **Missing from the website means Needs Review, not Inactive.** Alliance and Coldwater probably changed hands. The facility is likely still operating and still a prospect, and the website tells us it left, not who owns it now. The parent is left as is and the note says to confirm the operator before corporate outreach.
- **A PO Box is a valid billing address.** Ashtabula is confirmed as a match and its billing address is left alone. The website's physical address is added to the note, so nothing is overwritten and nothing is lost.
- **Retiring a duplicate must not lose its contacts.** The API has no merge. The losing Owosso copy holds an Admissions Director the survivor does not have, so there is a separate proposal to move that contact.
- **A sale inferred from the website is medium confidence.** For Sandusky the direction (Bellhaven sold to Millstone) is inferred from Bellhaven no longer listing it. The card says so.
- **Two communities at one address are flagged, not auto-fixed.** Assisted living and nursing often share a campus. If two website locations resolve to the same account, the proposals drop to medium confidence and say why. Not in today's data; covered by a test.
- **No phone or address-format changes.** The website number is the public line; the CRM number may be a billing or sales contact. "Rd" versus "Road" is not worth a reviewer's time.
- **Old names go into the note on rename.** A rep who remembers "Riverbend Manor" can still find out what happened to it.
- **One proposal is one decision.** Zanesville's re-parent and its rename are separate cards, so a reviewer can accept one without the other.

## Alternatives I considered

| Decision | Alternative | Why I did not take it |
|---|---|---|
| Sandusky: link the old account to the existing Millstone account | Mark it Needs Review like Alliance and Coldwater | Unlike those two, the new owner is known: another parent has an active account at the same address. |
| | Mark it a duplicate and set it Inactive | It has $130,000 of revenue and $5,200 of open AR. Billing needs it preserved. |
| | Create a new Millstone account, as the SOP says | One already exists at that address. A second would be a duplicate I created myself. |
| Alliance, Coldwater: Needs Review, parent unchanged | Inactive | They are gone from the site (not linked anywhere, and their likely URLs return 404), so they left Bellhaven. That does not mean they closed. An Inactive facility drops out of prospecting. |
| | Clear the parent | We know who no longer owns them, not who does. The brief names status and note as the tools for this. |
| Old-owner records at a Bellhaven address: duplicates | Treat as change of ownership and set `chow_current_account` | That field is for accounts billing needs preserved. All six have $0 revenue, $0 AR and no contacts. |
| Kettering survivor: lowest account id | Prefer the Harborview record, or the one with no parent | All three have $0 revenue, $0 AR and no contacts, so the choice changes nothing in the end state. What matters is that it never flips between runs, and that the card admits it is a tie-break. |
| Owosso survivor: the copy whose phone matches | The other copy | The first has the website's phone and the website's administrator as a contact. Two independent signals against none. |
| Union Square: create a new account | Treat "Union Square Senior Living" as the same facility, renamed | Different street, different phone, different administrator, and a parent that Bellhaven's site never mentions. Four independent differences against one shared word. |
| Ashtabula: keep the PO Box, add a note | Overwrite with the website address | Overwriting billing's address on an inference risks invoices going astray; leaving it costs nothing because the match is already confirmed. |
| Small name differences: propose the website spelling | Leave them | Reps search by the name on the operator's site. Each is its own card, so a reviewer who finds one cosmetic can reject just that one. |

## Things in the data worth knowing

- Bellhaven Meadows of Findlay is live but missing from the directory. It is only linked from the home page banner (the directory says 34 communities, the home page says 35). The scraper follows community links from every page, not just the directory.
- Asking for a directory page past the last one returns the last page again, so "stop when a page is empty" would loop forever. The scraper stops when a page adds nothing new.

## Schedule

- `ops/crontab.txt`: one line, daily at 06:15, on the machine that hosts the review app.
- `.github/workflows/daily-sync.yml`: the same thing as a GitHub Actions workflow. Not live.

The daily job only reads the CRM. It exits non-zero when a run is aborted so the scheduler can alert.

## Layout

```
run_pipeline.py        daily entry point
app.py                 review app (Flask)
sync/scraper.py        website -> locations
sync/crm.py            CRM API client (retries, paging, audit hook)
sync/normalize.py      street, name, phone, ZIP normalisation
sync/matcher.py        which CRM account is this location?  <- matching rules
sync/proposals.py      what should change, and the billing SOP  <- business rules
sync/apply.py          the only code that writes; stale and SOP guards
sync/store.py          SQLite: proposals, decisions, runs, audit log
sync/fake_crm.py       stand-in CRM for tests and rehearsal mode
tests/                 fixtures are a saved copy of the site and the sandbox
```

## What I would build next

1. **Administrator sync.** At four matched facilities the website names a different administrator from the CRM contact, and five have no contacts at all. Same queue, same evidence pattern.
2. **Two-day confirmation before flagging a facility as gone**, so a one-day website glitch never reaches a reviewer.
3. **More operators.** The matcher only needs a list of locations. Each new operator is a new scraper and one config entry.
4. **A morning digest** to the sales ops channel: new proposals, anything aborted, and accounts with open AR that changed owner.
5. **Shared database** in place of the SQLite file once more than one reviewer uses it.
