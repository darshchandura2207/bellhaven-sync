"""Write an approved proposal to the CRM. This is the only code that writes.

Before any write it re-reads the live accounts and checks three things:
1. Nothing the proposal relied on has changed since it was made (else: stale).
   A field that already holds the value we were going to write is fine: that
   is a retry, or someone made the same fix by hand.
2. The billing SOP still points the same way, using LIVE revenue and AR
   numbers, not the ones seen when the proposal was created.
3. A create step has not already been done (a retry must not create twice,
   because the API has no delete).
"""
from . import normalize as nz
from .crm import CRMError
from .proposals import billing_locked, money


class StaleProposal(Exception):
    """The CRM no longer looks the way it did when this was proposed."""


class SOPViolation(Exception):
    """Applying this would break the billing SOP."""


def check_preconditions(crm, payload, result=None):
    result = result or {}
    targets = {}  # account id -> the values this proposal is about to write
    for step in payload["steps"]:
        if step["op"] == "update" and step["account_id"] != "$created":
            targets.setdefault(step["account_id"], {}).update(step["fields"])
    live = {}
    for account_id, expected in payload.get("expect", {}).items():
        account = crm.get_account(account_id)
        live[account_id] = account
        for field, value in expected.items():
            now = account.get(field) or ""
            target = targets.get(account_id, {}).get(field)
            if target == "$created":
                target = result.get("created_id")  # only an account THIS proposal created counts
            already_done = bool(now) and now == target
            if now != (value or "") and not already_done:
                raise StaleProposal(
                    f"{account['name']} ({account_id}): {field} is now '{account.get(field)}', "
                    f"but this proposal was made when it was '{value}'. Run the pipeline again.")
    return live


def check_sop(crm, payload, live):
    """Hard guard, independent of how the proposal was built."""
    for step in payload["steps"]:
        if step["op"] != "update" or step["account_id"] == "$created":
            continue  # creates and contact moves never change an account's parent
        account = live.get(step["account_id"]) or crm.get_account(step["account_id"])
        if "parent_id" in step["fields"] and billing_locked(account):
            raise SOPViolation(
                f"{account['name']} has revenue {money(account['lifetime_revenue'])} and outstanding AR "
                f"{money(account['outstanding_ar'])}. Its parent must not change. Run the pipeline again: "
                "it will propose a new account plus a change-of-ownership link instead.")
    if payload["kind"] in ("chow_new_account", "chow_link"):
        old = live[payload["account_id"]]
        if not billing_locked(old) and not old.get("chow_current_account"):
            raise StaleProposal(
                f"{old['name']} no longer has both revenue and outstanding AR, so the SOP now allows a direct "
                "change. Run the pipeline again.")
    if payload["kind"] == "mark_duplicate":
        loser = live[payload["account_id"]]
        survivor_id = payload["steps"][0]["fields"]["duplicate_of_account"]
        if billing_locked(loser) and loser["parent_id"] != live[survivor_id]["parent_id"]:
            raise SOPViolation(
                f"{loser['name']} is another owner's record and now has revenue {money(loser['lifetime_revenue'])} "
                f"and outstanding AR {money(loser['outstanding_ar'])}. Billing needs it preserved. "
                "Run the pipeline again: it will propose a change-of-ownership link instead.")


def _find_existing(crm, fields):
    """Has this exact account already been created (for example by a retry)?"""
    for account in crm.list_accounts(parent_id=fields["parent_id"], zip=fields["billing_zip"]):
        if (account.get("parent_id") == fields["parent_id"]
                and nz.norm_street(account["billing_street"]) == nz.norm_street(fields["billing_street"])
                and nz.norm_zip(account["billing_zip"]) == nz.norm_zip(fields["billing_zip"])
                and not account.get("duplicate_of_account") and not account.get("chow_current_account")):
            return account
    return None


def _created(crm, body, fields):
    """Find the new account in the create response, or by looking it up."""
    for candidate in (body, body.get("data") if isinstance(body, dict) else None):
        if isinstance(candidate, dict) and candidate.get("account_id"):
            return candidate
    # The response had no id. Look for it by address, whatever parent it ended up under.
    for account in crm.list_accounts(zip=fields["billing_zip"]):
        if account.get("created_by_candidate") and \
                nz.norm_street(account["billing_street"]) == nz.norm_street(fields["billing_street"]):
            return account
    raise CRMError(f"CRM accepted the create but the new account cannot be found: {body}")


def _create_account(crm, store, proposal, result, fields):
    """Create once, then read back and make sure the CRM stored what the card showed."""
    if not result.get("created_id"):
        existing = _find_existing(crm, fields)
        if existing and nz.norm_name(existing["name"]) != nz.norm_name(fields["name"]):
            raise StaleProposal(
                f"An account already exists at this address under this parent: '{existing['name']}' "
                f"({existing['account_id']}). Not creating a second one. Run the pipeline again.")
        account = existing or _created(crm, crm.create_account(fields), fields)
        result["created_id"] = account["account_id"]
        result["created_how"] = "already existed, reused" if existing else "created"
        store.save_result(proposal["id"], result)  # remember the id before anything else can fail
    account_id = result["created_id"]

    def not_saved():
        account = crm.get_account(account_id)
        return {k: v for k, v in fields.items() if k != "note" and (account.get(k) or "") != (v or "")}

    missing = not_saved()
    if missing:  # the create ignored some fields: set them, then check again
        crm.update_account(account_id, missing)
        missing = not_saved()
        if missing:
            raise CRMError(f"Account {account_id} was created but these fields did not save: {missing}")
    result["written"].append({"account_id": account_id, "name": fields["name"], "action": result["created_how"]})


def _move_contact(crm, step, result, live):
    """Move one contact to the surviving account. The account change has already been
    written, so a problem here is reported as a warning, not as a failed approval."""
    contact_id, target = step["contact_id"], step["fields"]["account_id"]

    def where():  # checked on our side: do not rely on the API's filter
        return next((c["account_id"] for c in crm.list_contacts() if c["contact_id"] == contact_id), None)

    try:
        if where() == step["from_account_id"]:
            crm.update_contact(contact_id, step["fields"])
        if where() != target:
            raise CRMError("the contact is not on the surviving account")
        result["written"].append({"account_id": target, "name": live[target]["name"], "action": f"moved contact {step['label']} to"})
    except CRMError as exc:
        result.setdefault("warnings", []).append(
            f"Contact {step['label']} could not be moved to the surviving account and is still on the retired "
            f"copy. Move it by hand in the CRM. ({exc})")


def apply(crm, store, proposal):
    """Run the proposal's steps. Returns a result dict; raises on refusal or failure."""
    payload = proposal["payload"]
    result = proposal.get("result") or {}
    result.setdefault("written", [])

    live = check_preconditions(crm, payload, result)
    check_sop(crm, payload, live)

    for index, step in enumerate(payload["steps"]):
        if index < result.get("steps_done", 0):
            continue  # finished in an earlier attempt
        if step["op"] == "create":
            _create_account(crm, store, proposal, result, step["fields"])
        elif step["op"] == "update_contact":
            _move_contact(crm, step, result, live)
        else:
            account_id = result["created_id"] if step["account_id"] == "$created" else step["account_id"]
            fields = {k: (result["created_id"] if v == "$created" else v) for k, v in step["fields"].items()}
            note = step.get("append_note")
            if note:
                current = crm.get_account(account_id).get("note") or ""
                if note not in current:
                    fields["note"] = (current + " | " if current else "") + note
            if fields:
                crm.update_account(account_id, fields)
            # Trust but verify: read the account back and confirm the change landed.
            account = crm.get_account(account_id)
            wrong = {k: account.get(k) for k, v in fields.items() if k != "note" and account.get(k) != v}
            if wrong:
                raise CRMError(f"CRM accepted the update to {account_id} but the account now shows: {wrong}")
            if note and note not in (account.get("note") or ""):
                if not step["fields"]:  # the note IS the change
                    raise CRMError(f"CRM accepted the note on {account_id} but it was not saved as written")
                result.setdefault("warnings", []).append(f"{account_id}: fields saved, but the note was not saved as written")
            result["written"].append({"account_id": account_id, "name": account.get("name", ""), "action": "updated",
                                      "fields": {k: v for k, v in fields.items() if k != "note"}})
        result["steps_done"] = index + 1
        store.save_result(proposal["id"], result)  # so a retry resumes here
    return result
