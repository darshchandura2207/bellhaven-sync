"""Turn match results into proposals a reviewer can approve or reject.

One proposal = one decision. A proposal carries its evidence, the exact API
steps that approval would run, and the values it expects to find in the CRM at
that moment (so a stale proposal is refused rather than applied).

The billing SOP lives in `billing_locked` and is applied in `_ownership`.
"""
import hashlib
import json
from collections import Counter

from . import normalize as nz
from .matcher import has_billing_history

PHYSICAL_ADDRESS_MARK = "Physical address per operator website:"
OFF_SITE_MARK = "no longer listed on the operator website"
OFF_SITE_STATUS = "Needs Review"   # status for an account that left the operator's website

# Website wording -> CRM care_type picklist value.
CARE_TYPE_MAP = {
    "assisted living": "Assisted Living",
    "memory support": "Memory Care",
    "memory care": "Memory Care",
    "short-term rehabilitation & nursing": "Skilled Nursing",
    "skilled nursing": "Skilled Nursing",
    "independent living": "Independent Living",
}

SNAPSHOT_FIELDS = ("account_id", "name", "parent_id", "parent_name", "billing_street", "billing_city",
                   "billing_state", "billing_zip", "care_type", "status", "phone", "lifetime_revenue",
                   "outstanding_ar", "chow_current_account", "duplicate_of_account", "note")


def billing_locked(account):
    """THE SOP. Revenue history AND outstanding AR > 0 means billing needs the
    account preserved: its parent must not change."""
    return (account.get("lifetime_revenue") or 0) > 0 and (account.get("outstanding_ar") or 0) > 0


def money(value):
    return f"${(value or 0):,.0f}"


def _sop(account, decision):
    return {"lifetime_revenue": account.get("lifetime_revenue") or 0,
            "outstanding_ar": account.get("outstanding_ar") or 0,
            "locked": billing_locked(account), "decision": decision}


def _snapshot(account, role):
    return {"role": role, **{k: account.get(k) for k in SNAPSHOT_FIELDS}}


def _fingerprint(*parts):
    return hashlib.sha1(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def _proposal(kind, key, title, summary, confidence, evidence, steps, expect, location=None,
              account=None, accounts=(), changes=(), sop=None):
    # The card must show everything an approval writes, notes included.
    names = {a["account_id"]: a["name"] for a in accounts}
    changes = list(changes)
    for step in steps:
        if step["op"] == "create" and step["fields"].get("note"):
            changes.append({"account_id": "(new)", "account_name": "(new account)", "field": "note",
                            "old": "", "new": step["fields"]["note"]})
        elif step.get("append_note"):
            changes.append({"account_id": step["account_id"], "account_name": names.get(step["account_id"], step["account_id"]),
                            "field": "note (added to)", "old": "", "new": step["append_note"]})
    return {
        "fingerprint": _fingerprint(kind, *key), "kind": kind, "title": title, "summary": summary,
        "confidence": confidence, "evidence": list(evidence), "steps": list(steps), "expect": expect,
        "location_slug": location.slug if location else None,
        "website": location.to_dict() if location else None,
        "account_id": account["account_id"] if account else None,
        "accounts": list(accounts), "changes": list(changes), "sop": sop,
    }


def _change(account, field, new, old=None, label=None):
    return {"account_id": account["account_id"] if account else "(new)", "account_name": account["name"] if account else "(new account)",
            "field": label or field, "old": account.get(field) if account and old is None else old, "new": new}


def _new_account_changes(fields, op_name):
    shown = {**fields, "parent_id": f"{op_name} ({fields['parent_id']})"}
    return [_change(None, k, v, old="", label="parent" if k == "parent_id" else k) for k, v in shown.items() if k != "note"]


def mapped_care_types(location):
    return [CARE_TYPE_MAP[o.lower()] for o in location.care_offerings if o.lower() in CARE_TYPE_MAP]


def new_account_fields(location, operator, note):
    care = mapped_care_types(location)
    return {
        "name": location.name, "parent_id": operator["account_id"],
        "billing_street": location.street, "billing_city": location.city,
        "billing_state": location.state, "billing_zip": location.zip,
        "care_type": care[0] if care else "", "status": "Active", "phone": location.phone, "note": note,
    }


def clean_parent(name):
    return (name or "").replace(" (Parent Account)", "").strip()


def _lineage(parent_name, predecessors, op_name):
    """One evidence line about whether the operator's own website names this parent company."""
    parent = clean_parent(parent_name)
    if not parent or parent == op_name:
        return None
    if parent in predecessors:
        return (f"{parent} is named on the {op_name} website (home or About page), which is consistent with "
                f"a change of ownership between {parent} and {op_name}")
    return f"{parent} is not named on the {op_name} website's home or About page"


def build(result, operator, today, contacts=(), predecessors=()):
    """Return (proposals, verified).

    `verified` are locations whose CRM account is correct as it stands.
    `predecessors` are parent companies the operator's own website names (for
    example as acquired). They are used as evidence only, never to decide a match.
    """
    proposals, verified = [], []
    predecessors = set(predecessors)
    op_id, op_name = operator["account_id"], clean_parent(operator["name"])
    contacts_on = {}
    for contact in contacts:
        if contact.get("is_active", True):
            contacts_on.setdefault(contact["account_id"], []).append(contact)
    # Website communities that share one street address (one campus, two communities).
    per_address = Counter((nz.norm_street(lm.location.street), lm.location.zip) for lm in result.locations)

    for lm in result.locations:
        loc = lm.location
        shared = per_address[(nz.norm_street(loc.street), loc.zip)] > 1
        before = len(proposals)

        if not lm.matches:
            proposals.append(_create(lm, operator, op_name, today, predecessors))
        else:
            survivor = lm.matches[0]
            acct = survivor.account
            survivor_is_replaced = False

            # --- ownership (parent) ---------------------------------------
            if acct["parent_id"] != op_id:
                if billing_locked(acct):
                    proposals.append(_chow_new(lm, survivor, operator, op_name, today, predecessors))
                    survivor_is_replaced = True
                else:
                    proposals.append(_fix_parent(lm, survivor, operator, op_name, today, predecessors))

            # --- field fixes. Skipped when billing wants the account left alone, and when
            #     two website communities share the address (each would rename it to itself).
            if not survivor_is_replaced and not shared:
                proposals.extend(_field_fixes(lm, survivor, today))

            survivor_is_correct = len(proposals) == before

            # --- extra accounts for the same facility ----------------------
            for other in lm.matches[1:]:
                if survivor_is_replaced:
                    continue  # wait until the new account exists; the next run handles these
                extra = [line for line in [_lineage(other.account["parent_name"], predecessors, op_name)] if line]
                if billing_locked(other.account) and other.account["parent_id"] != acct["parent_id"]:
                    # A previous owner's record that billing still needs: preserve and link (the SOP).
                    proposals.append(_chow_link(other.account, acct, loc, today, other.evidence + extra))
                else:
                    proposals.append(_duplicate(other.account, acct, loc, today, other.evidence + extra, op_name, predecessors,
                                                contacts=contacts_on.get(other.account["account_id"], [])))

            if survivor_is_correct:
                verified.append({"slug": loc.slug, "location_name": loc.name, "account_id": acct["account_id"],
                                 "account_name": acct["name"], "evidence": survivor.evidence,
                                 "note": _verified_note(loc, survivor, len(lm.matches) - 1, shared)})

        # --- anything that makes this location's proposals less certain --------
        for p in proposals[before:]:
            if lm.tie_break_used:
                p["confidence"] = "medium"
                p["evidence"].append(TIE_NOTE.format(n=len(lm.matches)))
            if shared:
                p["confidence"] = "medium"
                p["evidence"].append("Another community on the website has this same street address. This may be one "
                                     "campus with two communities, which this tool does not resolve. Check before approving.")

    for account, successor in result.unlisted:
        if account["status"] != "Active":
            continue  # already flagged or inactive: nothing new to say
        # The direction of the sale is inferred (the operator stopped listing it and
        # another parent has an account at the address), so these are medium confidence.
        evidence = _successor_evidence(account, successor, op_name, predecessors) if successor else None
        if successor and billing_locked(account):
            proposals.append(_chow_link(account, successor, None, today, evidence, confidence="medium"))
        elif successor:
            proposals.append(_duplicate(account, successor, None, today, evidence, op_name, predecessors,
                                        contacts=contacts_on.get(account["account_id"], []), confidence="medium"))
        else:
            proposals.append(_not_on_website(account, op_name, today))
    return proposals, verified


# ---- individual proposal builders ---------------------------------------

def _lookalike_line(loc, cand, predecessors, op_name):
    a, c = cand.account, cand.checks
    facts = [f"SAME HOUSE NUMBER AND ZIP as this location, street text differs ('{a['billing_street']}'): "
             "check this is not the same building before creating" if c["near_address"]
             else f"different street ('{a['billing_street']}')" if not c["street"] else "same street",
             "same city" if c["city_state"] else f"different city/state ({a['billing_city']}, {a['billing_state']})"]
    if nz.norm_phone(a["phone"]) and nz.norm_phone(loc.phone) and not c["phone"]:
        facts.append("different phone")
    if loc.administrator and not c["admin"]:
        facts.append(f"website administrator {loc.administrator} is not a contact on it")
    lineage = _lineage(a["parent_name"], predecessors, op_name)
    if lineage and clean_parent(a["parent_name"]) not in predecessors:
        facts.append(f"its parent {lineage}")
    return (f"Look-alike ruled out: '{a['name']}' ({short_id(a)}, parent {clean_parent(a['parent_name']) or 'none'}): "
            + "; ".join(facts) + ". A similar name is not enough without a matching address.")


def _create(lm, operator, op_name, today, predecessors=()):
    loc = lm.location
    note = f"{today} sync: created from the operator website; no CRM account existed at this address."
    fields = new_account_fields(loc, operator, note)
    evidence = [f"Website lists '{loc.name}' at {loc.street}, {loc.city}, {loc.state} {loc.zip}",
                "No CRM account has this street address, and no account matches on name + city + phone/administrator"]
    close_lookalike = False
    for cand in lm.lookalikes:
        a = cand.account
        evidence.append(_lookalike_line(loc, cand, predecessors, op_name))
        close_lookalike = close_lookalike or cand.checks["city_state"] or cand.checks["near_address"]
    unmapped = [o for o in loc.care_offerings if o.lower() not in CARE_TYPE_MAP]
    if unmapped:
        evidence.append(f"Website care offering(s) with no CRM care type: {', '.join(unmapped)}. "
                        f"care_type will be '{fields['care_type'] or 'blank'}'.")
    return _proposal(
        # Keyed on the website's own text, not on our normalisation: improving the
        # normaliser later must not change the identity of a decision already made.
        "create_account", (loc.slug, loc.street.strip().lower(), loc.zip),
        f"Create account: {loc.name}",
        f"On the website, not in the CRM. Create it under {op_name}.",
        "medium" if close_lookalike else "high", evidence,
        steps=[{"op": "create", "fields": fields}], expect={}, location=loc,
        accounts=[_snapshot(c.account, "look-alike (not this facility)") for c in lm.lookalikes],
        changes=_new_account_changes(fields, op_name),
    )


def _fix_parent(lm, survivor, operator, op_name, today, predecessors=()):
    loc, acct = lm.location, survivor.account
    old_parent = clean_parent(acct["parent_name"]) or "no parent"
    note = f"{today} sync: parent changed from {old_parent} to {op_name} (facility is on the {op_name} website)."
    revenue, ar = acct.get("lifetime_revenue") or 0, acct.get("outstanding_ar") or 0
    if ar > 0:   # and so revenue == 0, or this account would be locked
        decision = (f"Outstanding AR {money(ar)} but no revenue history. The SOP locks an account only when it has "
                    "both, so re-parenting is allowed. Worth a word with billing first.")
    elif revenue > 0:
        decision = (f"Lifetime revenue {money(revenue)}, no outstanding AR. "
                    "The SOP allows re-parenting this account directly.")
    else:
        decision = "No revenue history and no outstanding AR, so the SOP allows re-parenting this account directly."
    evidence = list(survivor.evidence) + [f"CRM parent is '{old_parent}', but the facility is on the {op_name} website"]
    lineage = _lineage(acct["parent_name"], predecessors, op_name)
    unknown_lineage = bool(lineage) and clean_parent(acct["parent_name"]) not in predecessors
    if lineage:
        evidence.append(lineage)
    return _proposal(
        "fix_parent", (acct["account_id"], operator["account_id"]),
        f"Re-parent: {acct['name']} -> {op_name}",
        f"Currently under {old_parent}. Move to {op_name}.",
        "medium" if unknown_lineage or ar > 0 else "high", evidence,
        steps=[{"op": "update", "account_id": acct["account_id"], "fields": {"parent_id": operator["account_id"]}, "append_note": note}],
        expect={acct["account_id"]: {"parent_id": acct["parent_id"]}},
        location=loc, account=acct, accounts=[_snapshot(acct, "account to change")],
        changes=[_change(acct, "parent_id", f"{op_name} ({operator['account_id']})", old=f"{old_parent} ({acct['parent_id'] or '-'})", label="parent")],
        sop=_sop(acct, decision),
    )


def _chow_new(lm, survivor, operator, op_name, today, predecessors=()):
    loc, acct = lm.location, survivor.account
    old_parent = clean_parent(acct["parent_name"]) or "no parent"
    lineage = [line for line in [_lineage(acct["parent_name"], predecessors, op_name)] if line]
    note = (f"{today} sync: created for a change of ownership from {old_parent}. "
            f"Old account {acct['account_id']} is kept unchanged for billing (open AR {money(acct['outstanding_ar'])}).")
    fields = new_account_fields(loc, operator, note)
    decision = (f"Lifetime revenue {money(acct['lifetime_revenue'])} AND outstanding AR {money(acct['outstanding_ar'])}. "
                "The SOP forbids changing this account's parent. Leave it exactly as it is, create a new account "
                f"under {op_name}, and point chow_current_account on the old account to the new one.")
    return _proposal(
        "chow_new_account", (acct["account_id"], loc.slug),
        f"Change of ownership: {loc.name} (new account, old one preserved)",
        f"Under {old_parent} with open AR. Do not re-parent. Create a new account under {op_name} and link the old one to it.",
        "high", list(survivor.evidence) + [f"CRM parent is '{old_parent}', but the facility is on the {op_name} website"] + lineage,
        steps=[{"op": "create", "fields": fields},
               {"op": "update", "account_id": acct["account_id"], "fields": {"chow_current_account": "$created"}}],
        expect={acct["account_id"]: {"parent_id": acct["parent_id"], "chow_current_account": ""}},
        location=loc, account=acct, accounts=[_snapshot(acct, "old account (stays as is)")],
        changes=_new_account_changes(fields, op_name) + [_change(acct, "chow_current_account", "(id of the new account)")],
        sop=_sop(acct, decision),
    )


def _field_fixes(lm, survivor, today):
    loc, acct, checks = lm.location, survivor.account, survivor.checks
    out = []

    def fix(field, new, title, summary, note=None, confidence="high", extra=()):
        step = {"op": "update", "account_id": acct["account_id"], "fields": {field: new}}
        if note:
            step["append_note"] = note
        out.append(_proposal(
            "fix_field", (acct["account_id"], field, new), title, summary, confidence,
            list(survivor.evidence) + list(extra), steps=[step], expect={acct["account_id"]: {field: acct[field]}},
            location=loc, account=acct, accounts=[_snapshot(acct, "account to change")],
            changes=[_change(acct, field, new)]))

    if acct["name"].strip() != loc.name.strip():
        rebrand = checks["name_sim"] < 0.8
        fix("name", loc.name,
            f"{'Rename (outdated name)' if rebrand else 'Name tidy-up'}: {acct['name']} -> {loc.name}",
            "CRM name is outdated. Use the name on the operator website." if rebrand
            else "Same facility, small spelling difference. Use the exact name on the operator website.",
            note=f"{today} sync: renamed from '{acct['name']}' to match the operator website.")

    # A facility we flagged as gone is listed again (a sale that fell through, or a
    # website glitch that got approved). Offer to undo our own flag, and only our own:
    # any other non-Active status may be about the sales relationship, so it is left alone.
    if acct["status"] == OFF_SITE_STATUS and OFF_SITE_MARK in (acct.get("note") or ""):
        fix("status", "Active", f"Back on the website: {acct['name']}",
            "This account was flagged as gone from the operator website. It is listed again.",
            note=f"{today} sync: listed on the operator website again; status restored to Active.", confidence="medium")

    if survivor.kind == "address":
        if not checks["zip"]:
            fix("billing_zip", loc.zip, f"Fix ZIP: {acct['name']} ({acct['billing_zip']} -> {loc.zip})",
                "Street and city match the website; the ZIP does not.",
                confidence="high" if checks["zip_typo"] else "medium")
        if nz.norm_city(loc.city) != nz.norm_city(acct["billing_city"]):
            fix("billing_city", loc.city, f"Fix city: {acct['name']} ({acct['billing_city']} -> {loc.city})",
                "Street and ZIP match the website; the city does not.", confidence="medium")
        if loc.state.upper() != (acct["billing_state"] or "").upper():
            fix("billing_state", loc.state, f"Fix state: {acct['name']} ({acct['billing_state']} -> {loc.state})",
                "Street and ZIP match the website; the state does not.", confidence="medium")
    elif not checks["po_box"]:
        fix("billing_street", loc.street, f"Fix street: {acct['name']}",
            "Matched on name, city and phone/administrator, but the street differs from the website.", confidence="medium")
    elif PHYSICAL_ADDRESS_MARK not in (acct.get("note") or ""):
        # The CRM holds a PO Box. Do not overwrite billing's address on an inference;
        # record the physical address in the note so reps (and people) can find the building.
        physical = f"{loc.street}, {loc.city}, {loc.state} {loc.zip}"
        note = f"{PHYSICAL_ADDRESS_MARK} {physical} ({today}). Billing address on file is a PO Box and was left unchanged."
        out.append(_proposal(
            "add_note", (acct["account_id"], "physical_address", loc.street.strip().lower()),
            f"Record physical address: {acct['name']}",
            "CRM billing address is a PO Box. Keep it, and add the website's physical address to the note.",
            "high", list(survivor.evidence),
            steps=[{"op": "update", "account_id": acct["account_id"], "fields": {}, "append_note": note}],
            expect={acct["account_id"]: {"billing_street": acct["billing_street"]}},
            location=loc, account=acct, accounts=[_snapshot(acct, "account to annotate")],
            changes=[_change(acct, "note", f"(adds) {PHYSICAL_ADDRESS_MARK} {physical}", old=acct.get("note") or "")]))

    care = mapped_care_types(loc)
    if care and acct["care_type"] not in care:
        fix("care_type", care[0], f"Fix care type: {acct['name']} ({acct['care_type'] or 'blank'} -> {care[0]})",
            f"Website care offerings are {', '.join(loc.care_offerings)}; CRM says {acct['care_type'] or 'blank'}.",
            extra=[f"Website care offerings: {', '.join(loc.care_offerings)} (mapped to CRM values: {', '.join(care)})"])
    return out


TIE_NOTE = ("{n} CRM accounts share this address and nothing separates them (no revenue, contacts or phone "
            "match). The survivor was picked by the last-resort rule (lowest account id). If you prefer another, "
            "set the parent on your preferred account in the CRM: the next run will follow your choice and "
            "withdraw these proposals.")


def short_id(account):
    return "..." + account["account_id"][-6:]


def _duplicate(loser, survivor, loc, today, evidence, op_name, predecessors=(), contacts=(), confidence=None):
    note = f"{today} sync: duplicate of {survivor['account_id']} ({survivor['name']}), same facility address."
    revenue, ar = loser.get("lifetime_revenue") or 0, loser.get("outstanding_ar") or 0
    evidence = list(evidence) + [
        f"Surviving account: '{survivor['name']}' ({survivor['account_id']}), parent {clean_parent(survivor['parent_name']) or 'none'}"]
    uncertain = False
    if revenue > 0 and ar > 0:
        # Only reached when both copies sit under the same parent: no ownership change is involved.
        evidence.append(f"This copy has lifetime revenue {money(revenue)} AND open AR {money(ar)}. It is under the same parent "
                        "as the survivor, so the SOP (which is about changing parent) does not apply, but confirm with "
                        "billing before retiring it.")
        uncertain = True
    elif ar > 0:
        evidence.append(f"This copy has open AR {money(ar)} but no revenue history. Confirm with billing before retiring it.")
        uncertain = True
    elif revenue > 0:
        evidence.append(f"This copy has lifetime revenue {money(revenue)} and no open AR.")
    else:
        evidence.append("This copy has no revenue history and no open AR.")
    parent = clean_parent(loser["parent_name"])
    if parent and parent != op_name and parent not in predecessors and loser["parent_id"] != survivor["parent_id"]:
        evidence.append(f"Caution: this copy belongs to {parent}, which the {op_name} website does not name. Two operators "
                        "can share an address (one campus, a medical building). Confirm it is the same facility.")
        uncertain = True

    steps = [{"op": "update", "account_id": loser["account_id"],
              "fields": {"duplicate_of_account": survivor["account_id"], "status": "Inactive"}, "append_note": note}]
    changes = [_change(loser, "duplicate_of_account", survivor["account_id"]), _change(loser, "status", "Inactive")]
    # There is no merge in the API. Contacts on the retired copy would be stranded, so they move with it.
    for contact in contacts:
        who = f"{contact['name']} ({contact.get('title') or 'no title'})"
        steps.append({"op": "update_contact", "contact_id": contact["contact_id"], "label": who,
                      "from_account_id": loser["account_id"], "fields": {"account_id": survivor["account_id"]}})
        changes.append({"account_id": survivor["account_id"], "account_name": f"contact {who}", "field": "account",
                        "old": f"{loser['name']} ({short_id(loser)})", "new": f"{survivor['name']} ({short_id(survivor)})"})
        evidence.append(f"{who} is a contact on this copy only. Moved to the survivor so the contact is not lost.")
    return _proposal(
        "mark_duplicate", (loser["account_id"], survivor["account_id"]),
        f"Duplicate: {loser['name']} ({short_id(loser)}) -> keep {survivor['name']} ({short_id(survivor)})",
        "Two CRM accounts for one facility. Point this one at the survivor and mark it Inactive.",
        confidence or ("medium" if uncertain else "high"), evidence, steps=steps,
        expect={loser["account_id"]: {"duplicate_of_account": "", "chow_current_account": ""},
                survivor["account_id"]: {"duplicate_of_account": "", "chow_current_account": "", "status": survivor["status"]}},
        location=loc, account=loser,
        accounts=[_snapshot(loser, "duplicate (to mark Inactive)"), _snapshot(survivor, "survivor (kept)")],
        changes=changes,
    )


def _chow_link(old, current, loc, today, evidence, confidence="high"):
    decision = (f"Lifetime revenue {money(old['lifetime_revenue'])} AND outstanding AR {money(old['outstanding_ar'])}. "
                "The SOP forbids changing this account's parent, and billing needs it preserved. An account for this "
                f"facility under the current owner already exists ({current['account_id']}), so no new account is "
                "created: only chow_current_account is set on the old one.")
    return _proposal(
        "chow_link", (old["account_id"], current["account_id"]),
        f"Change of ownership: link {old['name']} -> {current['name']}",
        "Same facility now has an account under its current owner. Preserve this one for billing and link it.",
        confidence, list(evidence),
        steps=[{"op": "update", "account_id": old["account_id"], "fields": {"chow_current_account": current["account_id"]}}],
        expect={old["account_id"]: {"parent_id": old["parent_id"], "chow_current_account": "", "duplicate_of_account": ""},
                current["account_id"]: {"duplicate_of_account": "", "chow_current_account": ""}},
        location=loc, account=old,
        accounts=[_snapshot(old, "old account (stays as is)"), _snapshot(current, "current owner's account")],
        changes=[_change(old, "chow_current_account", current["account_id"])],
        sop=_sop(old, decision),
    )


def _successor_evidence(account, successor, op_name, predecessors=()):
    parent = clean_parent(successor["parent_name"])
    lines = [f"'{account['name']}' is under {op_name} in the CRM but is not on the {op_name} website",
             f"Another active account has the same address: '{successor['name']}' ({successor['account_id']}), parent {parent}",
             f"Same street and ZIP: {account['billing_street']}, {account['billing_city']} {account['billing_zip']}"]
    if parent in predecessors:
        lines.append(f"Caution: the {op_name} website names {parent} as a company whose communities joined {op_name}, "
                     f"so {parent} may be the PREVIOUS owner, not the current one. Check before approving.")
    else:
        lines.append(f"{parent} is not named on the {op_name} website as a previous operator, which fits {parent} being the buyer")
    lines.append(f"The direction is inferred: {op_name} stopped listing the facility and {parent} holds an active "
                 "account at the address. That is why this is medium confidence.")
    return lines


def _not_on_website(account, op_name, today):
    note = (f"{today} sync: {OFF_SITE_MARK} ({op_name}). Likely sold or closed. "
            "Confirm the current operator before corporate outreach.")
    evidence = [f"'{account['name']}' is under {op_name} in the CRM",
                f"No community on the {op_name} website has this address ({account['billing_street']}, "
                f"{account['billing_city']}, {account['billing_state']} {account['billing_zip']})",
                "No other CRM account shares the address, so the new operator is unknown",
                f"Lifetime revenue {money(account['lifetime_revenue'])}, outstanding AR {money(account['outstanding_ar'])}. "
                "The parent is left unchanged: we know it left the website, not who owns it now."]
    return _proposal(
        "flag_not_on_website", (account["account_id"],),
        f"No longer on website: {account['name']}",
        f"Under the operator in the CRM but gone from their website. Set status to {OFF_SITE_STATUS} with a note.",
        "medium", evidence,
        steps=[{"op": "update", "account_id": account["account_id"], "fields": {"status": OFF_SITE_STATUS}, "append_note": note}],
        expect={account["account_id"]: {"status": "Active", "parent_id": account["parent_id"]}},
        account=account, accounts=[_snapshot(account, "account to flag")],
        changes=[_change(account, "status", OFF_SITE_STATUS)],
    )


def _verified_note(loc, survivor, extra_accounts=0, shared=False):
    notes = []
    if shared:
        notes.append("Another website community has this same street address. Name and details are not changed "
                     "automatically: one account cannot carry two communities' names.")
    if survivor.checks["po_box"]:
        notes.append("CRM billing address is a PO Box; the match is confirmed by name, city and phone/administrator.")
    if extra_accounts:
        notes.append(f"This is the surviving account. {extra_accounts} other account(s) for the same facility are in the queue as duplicates.")
    if survivor.account["status"] != "Active":
        notes.append(f"CRM status is '{survivor.account['status']}'. Left alone: that status was not set by this sync and "
                     "may describe the sales relationship, not whether the facility is open.")
    return " ".join(notes)
