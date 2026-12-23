"""Decide which CRM account (if any) each website location is.

Rules, in plain words:

1. ADDRESS is the identity of a facility. Names change when a facility is
   bought or rebranded; the building does not move. So a CRM account matches a
   location when the normalised street matches and the city/state (or zip) agree.
2. If the street does not match (for example the CRM holds a PO Box), we accept
   a match only when the name is the same, the city/state agree, AND something
   independent confirms it: same phone, or the website's administrator is a
   contact on that account, or the account already sits under this operator.
3. A similar NAME alone is never a match. Those are kept as "look-alikes" and
   shown to the reviewer as ruled out (same name in another state, etc).
4. Several accounts can match one location. They are ranked and the first one
   is the survivor; see `survivor_rank`.
"""
from dataclasses import dataclass, field

from . import normalize as nz

NAME_SAME = 0.90        # name similarity that counts as "the same name"
LOOKALIKE_NAME = 0.85   # similar enough to be worth showing as ruled out
LOOKALIKE_WORDS = 0.6   # or: share of distinctive words in common


@dataclass
class Candidate:
    account: dict
    kind: str                      # "address" | "identity" | "lookalike"
    evidence: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)


@dataclass
class LocationMatch:
    location: object
    matches: list                  # Candidates, survivor first
    lookalikes: list
    tie_break_used: bool = False   # survivor chosen only by the last-resort rule
    shared_survivor: bool = False  # another website location resolved to the same account


@dataclass
class MatchResult:
    locations: list                # LocationMatch per website location
    unlisted: list                 # (operator account not on the website, successor account or None)


def is_superseded(account):
    """Already handled in the CRM: marked as a duplicate, or as the old side of a CHOW."""
    return bool(account.get("duplicate_of_account") or account.get("chow_current_account"))


def has_billing_history(account):
    return (account.get("lifetime_revenue") or 0) > 0 or (account.get("outstanding_ar") or 0) > 0


def compare(location, account, contact_names, operator_parent_id=None):
    """Compare one location with one account. Returns a Candidate or None."""
    c = {
        "same_operator": bool(operator_parent_id) and account["parent_id"] == operator_parent_id,
        "street": nz.norm_street(location.street) == nz.norm_street(account["billing_street"]) != "",
        "city_state": (nz.norm_city(location.city) == nz.norm_city(account["billing_city"])
                       and location.state.upper() == (account["billing_state"] or "").upper()),
        "zip": nz.norm_zip(location.zip) == nz.norm_zip(account["billing_zip"]) != "",
        "zip_typo": nz.zip_looks_like_typo(location.zip, account["billing_zip"]),
        "name_sim": round(nz.name_similarity(location.name, account["name"]), 2),
        "word_overlap": round(nz.distinctive_overlap(location.name, account["name"]), 2),
        "phone": nz.norm_phone(location.phone) == nz.norm_phone(account["phone"]) != "",
        "admin": bool(location.administrator) and location.administrator.lower() in contact_names,
        "po_box": nz.is_po_box(account["billing_street"]),
    }
    # Same house number in the same ZIP but the street text differs ("3313 Wilmington
    # Pike" vs "3313 Wilmington Pike Suite B"): possibly the same building. Never
    # auto-matched, but shown to the reviewer before any new account is created.
    c["near_address"] = (not c["street"] and c["zip"]
                         and nz.house_number(location.street) == nz.house_number(account["billing_street"]) != "")

    if c["street"] and (c["city_state"] or c["zip"]):
        kind = "address"
    elif c["name_sim"] >= NAME_SAME and c["city_state"] and (c["phone"] or c["admin"] or c["same_operator"]):
        kind = "identity"
    elif c["name_sim"] >= LOOKALIKE_NAME or c["word_overlap"] >= LOOKALIKE_WORDS or c["near_address"]:
        kind = "lookalike"
    else:
        return None
    return Candidate(account, kind, _evidence(location, account, c, kind), c)


def _evidence(location, account, c, kind):
    lines = []
    crm_addr = f"{account['billing_street']}, {account['billing_city']}, {account['billing_state']} {account['billing_zip']}"
    if c["street"]:
        lines.append(f"Same street address: website '{location.street}' = CRM '{account['billing_street']}'")
    elif c["po_box"]:
        lines.append(f"CRM holds a PO Box ('{account['billing_street']}'), so street could not be compared")
    else:
        lines.append(f"Different street: website '{location.street}' vs CRM '{account['billing_street']}'")
    if c["city_state"]:
        lines.append(f"Same city and state ({location.city}, {location.state})")
    else:
        lines.append(f"Different city/state: website {location.city}, {location.state} vs CRM {account['billing_city']}, {account['billing_state']}")
    if c["zip"]:
        lines.append(f"Same ZIP ({location.zip})")
    elif c["zip_typo"]:
        lines.append(f"ZIP differs by a likely typo: website {location.zip} vs CRM {account['billing_zip']}")
    if c["phone"]:
        lines.append(f"Same phone number {location.phone}")
    if c["admin"]:
        lines.append(f"Website administrator {location.administrator} is a contact on this CRM account")
    if kind == "identity" and not (c["phone"] or c["admin"]):
        lines.append("Matched without a street, phone or administrator match: the account already sits under this "
                     "operator with the same name in the same city. Check the address before approving.")
    lines.append(f"Name similarity {int(c['name_sim'] * 100)}%: website '{location.name}' vs CRM '{account['name']}'")
    if kind == "lookalike":
        lines.append(f"Ruled out: a similar name is not enough without a matching address (CRM address: {crm_addr})")
    return lines


def survivor_rank(candidate, operator_parent_id, contact_count):
    """Sort key. Lower sorts first, and the first candidate is the survivor.

    1. already under the correct parent
    2. has billing history (never make the billed account the losing copy)
    3. Active before Inactive
    4. phone matches the website
    5. the website's administrator is a contact on it
    6. has more contacts
       then: a record with no parent before a record under ANOTHER operator. Records under
       another operator are that owner's old entries; everywhere else they are the copies
       that get retired, so the same holds here.
    7. already carries the website name
    8. last resort so re-runs never flip the choice: lowest account id
       (when it comes to this, the proposal is marked medium confidence)
    """
    a, c = candidate.account, candidate.checks
    return (
        a["parent_id"] != operator_parent_id,
        not has_billing_history(a),
        a["status"] != "Active",
        not c["phone"],
        not c["admin"],
        -contact_count,
        bool(a["parent_id"]) and a["parent_id"] != operator_parent_id,
        c["name_sim"] < NAME_SAME,
        a["account_id"],
    )


def match_all(locations, accounts, contacts, operator_parent_id):
    parent_ids = {a["parent_id"] for a in accounts if a["parent_id"]}
    facilities = [a for a in accounts
                  if a["account_id"] not in parent_ids and not a["name"].endswith("(Parent Account)")]
    live = [a for a in facilities if not is_superseded(a)]

    contacts_by_account = {}
    for contact in contacts:
        if contact.get("is_active", True):
            contacts_by_account.setdefault(contact["account_id"], []).append(contact["name"].lower())

    results, matched_ids = [], set()
    for location in locations:
        matches, lookalikes = [], []
        for account in live:
            candidate = compare(location, account, contacts_by_account.get(account["account_id"], []), operator_parent_id)
            if candidate is None:
                continue
            (lookalikes if candidate.kind == "lookalike" else matches).append(candidate)

        def rank(cand):
            return survivor_rank(cand, operator_parent_id, len(contacts_by_account.get(cand.account["account_id"], [])))

        matches.sort(key=rank)
        tie = len(matches) > 1 and rank(matches[0])[:-1] == rank(matches[1])[:-1]
        lookalikes.sort(key=lambda cand: (not cand.checks["near_address"], -cand.checks["name_sim"], cand.account["account_id"]))
        results.append(LocationMatch(location, matches, lookalikes[:3], tie))
        matched_ids.update(cand.account["account_id"] for cand in matches)

    # Two website locations at one address would both claim the same account.
    claims = {}
    for lm in results:
        if lm.matches:
            claims.setdefault(lm.matches[0].account["account_id"], []).append(lm)
    for claimants in claims.values():
        if len(claimants) > 1:
            for lm in claimants:
                lm.shared_survivor = True

    # Accounts under the operator's parent that no website location matched.
    unlisted = []
    for account in live:
        if account["parent_id"] != operator_parent_id or account["account_id"] in matched_ids:
            continue
        successor = next(
            (other for other in live
             if other["account_id"] != account["account_id"]
             and other["parent_id"] not in ("", operator_parent_id)
             and other["status"] == "Active"
             and nz.norm_street(other["billing_street"]) == nz.norm_street(account["billing_street"]) != ""
             and nz.norm_zip(other["billing_zip"]) == nz.norm_zip(account["billing_zip"])),
            None)
        unlisted.append((account, successor))
    return MatchResult(results, unlisted)
