# Bellhaven sync

Keeps the CRM's record of which parent company owns each Bellhaven facility in line with Bellhaven's own website.

A daily job scrapes the website, compares it with the CRM, and queues proposed fixes. A reviewer sees each one with its evidence and approves or rejects it. Only an approval writes to the CRM.

## Run it

```bash
pip install -r requirements.txt
cp .env.example .env          # add your CRM token

python -m pytest -q           # 97 offline tests
python run_pipeline.py        # scrape, match, queue proposals. Reads the CRM, never writes
python app.py                 # review app at http://127.0.0.1:5050
```

`REHEARSAL=1` in front of the last two commands runs everything against a local copy of the CRM instead of the sandbox.

## What it found

35 website locations, 121 CRM accounts. 16 locations already have a correct account, 15 have an account that needs a fix, 4 have no account. That is 31 proposals:

| Proposal | Count | Example |
|---|---|---|
| Outdated or misspelt name | 9 | Riverbend Manor Care Center is now Bellhaven of Chagrin Falls |
| Wrong parent, re-parent directly | 4 | Lima, Zanesville, Findlay, Kettering (none has open AR) |
| Wrong parent, billing SOP applies | 2 | Marietta, Tiffin: new account under Bellhaven, old one linked |
| Sold by Bellhaven | 1 | Sandusky: Millstone already has an account there, so link to it |
| Duplicate account | 7 | Monroe and Kettering have three accounts each; Owosso is entered twice |
| On the website, not in the CRM | 4 | Batavia, Carlisle PA, Amberly Manor (Hudson OH), Union Square |
| Under Bellhaven, gone from the website | 2 | Alliance, Coldwater |
| Wrong ZIP | 1 | Portsmouth |
| PO Box on file | 1 | Ashtabula: keep it, add the physical address to the note |

After all 31 are approved, a re-run finds 35 locations, 35 correct accounts and nothing to propose. A test asserts that.

## How matching works

**The street address identifies a facility.** A sale or a rebrand changes the name; the building stays where it is.

1. Streets are normalised ("4850 Northwest Sylvania Avenue" = "4850 NW Sylvania Ave", suite numbers dropped). Same street plus same city/state or ZIP is a match, whatever the account is called.
2. If the street cannot be compared (one account holds a PO Box), a match needs the same name and city plus one confirmation: same phone, the website's administrator as a contact, or the account already under Bellhaven.
3. A similar name alone is never a match. The CRM has an Amberly Manor in Colorado and a Union Square Senior Living at a different street. Both are shown to the reviewer as look-alikes and left untouched.
4. When several accounts are one facility, a fixed order picks the survivor (`survivor_rank` in `sync/matcher.py`): already under Bellhaven, has billing history, Active, phone match, administrator match, more contacts, then a record with no parent before a record under another operator. Records under another operator are that owner's old entries, and they are the ones retired.

**Why not match on names?** I tested it on this data. 38 location-to-account pairs share an address.

| Approach | Pairs found | Wrong pairs | Facilities left unmatched |
|---|---|---|---|
| Name similarity 0.85 or higher | 27 | 2 | 5 |
| Same, plus same city and state | 27 | 0 | 5 |
| Name 0.70 or higher, plus same city and state | 28 | 0 | 5 |
| Address | 38 | 0 | 0 |

Adding the city removes the wrong matches, but names still miss 10 or 11 of the 38 pairs. The five unmatched facilities are the rebranded ones (Chagrin Falls, Chesterton, Kettering, Zanesville, Willow Creek). A name matcher would have created a second account for each. The other missed pairs are previous owners' records, which would never have been found as duplicates. The address row is 38 of 38 by definition, because the address is how I decided what a true pair is. The table shows what names would have missed.

## The billing SOP

Revenue history and outstanding AR both above zero: the parent must not change. Create a new account under the right parent and set `chow_current_account` on the old one.

- Marietta and Tiffin are under Cedar Trail with revenue and open AR. Each gets a new Bellhaven account and a link. The old account is otherwise untouched: no rename, no note, no status change.
- Lima, Zanesville, Findlay and Kettering have no open AR and are re-parented directly.
- Sandusky is the reverse case: under Bellhaven in the CRM, gone from the website, $130,000 revenue and $5,200 open AR, and Millstone already has an account at that address. The old account is preserved and linked to the existing Millstone account. Creating another would have made a duplicate.

The rule is one function, `billing_locked` in `sync/proposals.py`. It is checked when a proposal is built and again on live revenue and AR when the reviewer clicks approve, so an invoice raised in between cannot slip through.

## Re-runs

- A proposal's identity is a fingerprint of what it would change, not the date or the wording.
- A decided proposal, approved or rejected, is never proposed again. A reviewer can reopen one from the History page.
- An approved fix is also gone at the source: the CRM is right, so the next run does not find it.
- A pending proposal that stops being true is withdrawn by the next run.
- If any community page cannot be read, the directory count does not add up, or the scrape finds under 80% of the last good run, the run aborts. A half-loaded website must not look like facilities leaving Bellhaven.

## Schedule

- `ops/crontab.txt`: one line, daily at 06:15, on the machine that hosts the review app. This is the one I would use.
- `.github/workflows/daily-sync.yml`: the same job as a workflow. Not live; skipped unless a repository variable turns it on.

Both keep reviewer decisions in one `sync.db` shared with the review app. That shared file is what makes "do not re-propose" hold.

## Layout

```
run_pipeline.py        daily entry point (reads only)
app.py                 review app
sync/scraper.py        website -> locations
sync/normalize.py      street, name, phone, ZIP normalisation
sync/matcher.py        which CRM account is this location?
sync/proposals.py      what should change, and the billing SOP
sync/apply.py          the only code that writes
sync/store.py          SQLite: proposals, decisions, runs, audit log
sync/crm.py            CRM API client
sync/fake_crm.py       stand-in CRM for tests and rehearsal
```

## More

[docs/DECISIONS.md](docs/DECISIONS.md) has the judgment calls and the alternatives I weighed, the assumptions I would confirm with the team, the safeguards on the write, and the known limits.

## What I would build next

1. **Administrator sync.** 11 of the 31 matched accounts do not have the website's administrator as a contact.
2. **Parent-level review.** After this sync Harborview Care Group has no active facilities left in the CRM, and Bellhaven's site says its communities joined Bellhaven. Corporate outreach should not be routed there. I would flag that parent for the team instead of changing it unasked.
3. **Two-day confirmation** before flagging a facility as gone.
4. **More operators.** The matcher only needs a list of locations; each operator is a new scraper.
5. **A morning digest** to sales ops: new proposals, aborted runs, accounts with open AR that changed owner.
