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

python -m pytest -q           # 37 tests: matching rules, the billing SOP, safe re-runs
python run_pipeline.py        # scrape + match + queue proposals. Reads the CRM, never writes
python app.py                 # review app at http://127.0.0.1:5050
```

To practise without touching the real sandbox, add `REHEARSAL=1` in front of the last two commands. The pipeline then uses a local copy of the CRM (`python run_pipeline.py --reset-rehearsal` wipes it).

## What it found in the sandbox

35 website locations, 121 CRM accounts.

| Outcome | Count | Examples |
|---|---|---|
| Confident match, nothing to change | 13 | Altoona, Akron, Toledo, Ashtabula |
| Outdated or misspelt name | 9 | Riverbend Manor Care Center is now Bellhaven of Chagrin Falls |
| Wrong parent, re-parent directly | 4 | Lima (Harborview), Zanesville (Cedar Trail), Findlay (no parent), Kettering |
| Wrong parent, but billing says hands off | 2 | Marietta and Tiffin: new account under Bellhaven, old one linked with `chow_current_account` |
| Sold by Bellhaven to another operator | 1 | Sandusky: now Millstone, which already has an account, so link to it |
| Duplicate accounts for one facility | 7 | Monroe and Kettering each have three accounts; Owosso is entered twice |
| On the website, not in the CRM | 4 | Batavia, Carlisle PA, Amberly Manor (Hudson OH), Union Square |
| Under Bellhaven in the CRM, gone from the website | 2 | Alliance, Coldwater |
| Wrong ZIP | 1 | Portsmouth: 45626 should be 45662 |

That is 30 proposals. After all 30 are approved, a re-run finds 35 locations, 35 matching accounts, and nothing to propose. A test asserts exactly that.

## How matching works

The address identifies a facility. Names change every time a facility is sold or rebranded; the building does not move.

1. **Address match.** Streets are normalised first ("4850 Northwest Sylvania Avenue" equals "4850 NW Sylvania Ave"). Same street plus same city/state or ZIP is a match, whatever the account is called.
2. **Identity match when the street cannot be compared.** One CRM account holds a PO Box. It is accepted only because the name, city and state agree and something independent confirms it: the same phone number, and the website's administrator is a contact on the account.
3. **A similar name is never enough.** The CRM has an "Amberly Manor" in Colorado Springs under another parent, a "Union Square Senior Living" at a different street in the same town, and a "New Carlisle" in Ohio next to the website's Carlisle in Pennsylvania. These are shown to the reviewer as look-alikes that were ruled out, and they are never changed.
4. **Several accounts, one facility.** The survivor is picked by a fixed order: already under Bellhaven, has billing history, is Active, phone matches the website, website administrator is a contact, has more contacts, already carries the website name, and last the lowest account id. When it comes down to that last rule (Kettering), the proposals are marked medium confidence and say so.

Every proposal lists its evidence line by line, so the reviewer can see why, not just what.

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
- **A PO Box is a valid billing address.** Ashtabula is confirmed as a match and its billing address is left alone.
- **No phone or address-format changes.** The website number is the public line; the CRM number may be a billing or sales contact. "Rd" versus "Road" is not worth a reviewer's time.
- **Old names go into the note on rename.** A rep who remembers "Riverbend Manor" can still find out what happened to it.
- **One proposal is one decision.** Zanesville's re-parent and its rename are separate cards, so a reviewer can accept one without the other.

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

1. **Contacts.** At four matched facilities the website names a different administrator from the CRM contact, and five have no contacts at all. Same queue, same evidence pattern.
2. **Two-day confirmation before flagging a facility as gone**, so a one-day website glitch never reaches a reviewer.
3. **More operators.** The matcher only needs a list of locations. Each new operator is a new scraper and one config entry.
4. **A morning digest** to the sales ops channel: new proposals, anything aborted, and accounts with open AR that changed owner.
5. **Shared database** in place of the SQLite file once more than one reviewer uses it.
