# Decisions, assumptions and limits

## Judgment calls and the alternatives

| Decision | Alternative | Why I did not take it |
|---|---|---|
| Sandusky: link the old account to the existing Millstone account | Needs Review, like Alliance and Coldwater | Unlike those two, the new owner is known: another parent has an active account at the same address. |
| | Mark it a duplicate and set it Inactive | It has $130,000 of revenue and $5,200 of open AR. Billing needs it preserved. |
| | Create a new Millstone account, as the SOP words it | One already exists at that address. A second would be a duplicate I created myself. |
| Alliance, Coldwater: Needs Review, parent unchanged | Inactive | They are gone from the site, so they left Bellhaven. That does not mean they closed. An Inactive facility drops out of prospecting. |
| | Clear the parent | We know who no longer owns them, not who does. The brief names status and note as the tools for this. |
| Old-owner records at a Bellhaven address: duplicates | Treat as change of ownership and set `chow_current_account` | That field is for accounts billing needs preserved. All six have $0 revenue, $0 AR and no contacts. |
| Kettering: keep the record with no parent, retire the Harborview and Cedar Trail records | Keep the Harborview record | Records under another operator are that owner's old entries. They are the copies retired at Monroe, Erie and Port Clinton, so the same rule applies here. All three have $0 revenue, $0 AR and no contacts, so nothing is lost either way. |
| Owosso: keep the copy whose phone matches | Keep the other copy | The first has the website's phone and the website's administrator as a contact. The other has neither. Its one contact moves to the survivor as part of the same approval, because the API has no merge. |
| Union Square: create a new account | Treat "Union Square Senior Living" as the same facility, renamed | They share a two-word name, the town, the ZIP and the care type. They differ on street, phone and administrator, and Juniper Point is not named on Bellhaven's site. The fields that identify a facility differ. It is marked medium confidence so a person looks. |
| Ashtabula: keep the PO Box, add a note | Overwrite with the website address | Overwriting billing's address on an inference risks invoices going astray. Leaving it costs nothing because the match is already confirmed. |
| Small name differences: propose the website spelling | Leave them | Reps search by the name on the operator's site. Each is its own card, so a reviewer who finds one cosmetic can reject just that one. |
| Phone numbers: not changed | Sync to the website | They agree on only 14 of 31 matched accounts. The website number is the public line; the CRM number may be a billing or sales contact. |

## Assumptions I would confirm with the team

1. **Needs Review is the right status for a facility that left the operator's website.** If the team uses Inactive, it is one constant (`OFF_SITE_STATUS` in `sync/proposals.py`).
2. **`billing_street` is billing's field.** In this CRM it doubles as the facility's physical address, which is why I match on it but will not overwrite a PO Box.
3. **An old change-of-ownership account keeps its status.** The SOP says to leave it exactly as it is, so I set only `chow_current_account`. Sandusky therefore stays Active under Bellhaven with the link filled in.
4. **Inactive duplicates keep their old parent.** I set `duplicate_of_account` and Inactive, as the brief says, and nothing else.
5. **The website is the source of truth for the name.**
6. **Open AR with no revenue history is not locked.** The SOP needs both. The code follows that literally and marks such a re-parent medium confidence with a prompt to ask billing. Not in today's data.

## Safeguards on the write

The API has no delete and no merge, so a wrong create is permanent.

- Before any write the app re-reads the account. If it changed since the proposal was made, the write is refused as stale. If it already holds the value the proposal wanted, that counts as done.
- The SOP is re-checked on live revenue and AR.
- A proposal is claimed before it is written, so a second click cannot write twice.
- Before creating an account it checks that none exists at that address under that parent. If one exists under a different name, it refuses.
- After a create, the new account is read back. Any field the CRM did not store is set and checked again.
- A change of ownership is two API calls. If the second fails, retry resumes there and does not create the account twice.
- Before proposing a new account it looks for a CRM account with the same house number and ZIP on a street written differently, and shows it to the reviewer.
- If a card changed after the reviewer opened the page, the approval is refused and they are asked to look again.
- The card lists every value that will be written, notes included.
- Every form carries a token and the app answers only as localhost, so another page in the same browser cannot post an approval.
- Every write is in the audit log with what was sent and what came back.

## Known limits

- The API's OpenAPI document lists no request body for create or update. I send the field names the API returns and read every write back.
- A decision is permanent until reopened. If the same change legitimately happens twice (flagged as gone, restored, gone again), it is not proposed a second time on its own; the reviewer reopens it from History. The better design keys a decision to the event, not only to the change.
- The scraper reads this site's HTML. Any community page it cannot read aborts the run. That is deliberate, but one broken link on the site stops the day.
- Two communities at one street address are left for a person. One account cannot carry two names.
- The first ever run has no previous run to compare with; it relies on the directory's own count.
- Ownership history is a name search on the home and About pages. It cannot tell "acquired" from "sold to", so it is evidence on the card and never decides a match.
- SQLite and one reviewer at a time.

## Things in the data worth knowing

- Bellhaven Meadows of Findlay is live but missing from the directory; it is only linked from the home page banner (the directory says 34 communities, the home page says 35). The scraper collects community links from every page.
- A directory page past the last one returns the last page again. A scraper that counts pages up until one comes back empty would never stop. This one follows the Next link and also stops when a page adds nothing new.
- $21,400 of open AR sits on the three accounts the SOP protects (Marietta $3,800, Tiffin $12,400, Sandusky $5,200). None has its parent changed.
- Bellhaven's About page names Harborview and Cedar Trail. All ten CRM accounts that sit under another operator at a Bellhaven address belong to those two.

## How it was checked

- 97 tests, all offline, against a saved copy of the website and the sandbox.
- 32 safeguards were removed one at a time. Each removal makes at least one test fail.
- Every approval was rehearsed through the review app against a local stand-in CRM before any real write.
