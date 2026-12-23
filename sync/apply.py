"""Write an approved proposal to the CRM. This is the only code that writes.

Before any write it re-reads the live accounts and checks three things:
1. Nothing the proposal relied on has changed since it was made (else: stale).
2. The billing SOP still points the same way, using LIVE revenue and AR
   numbers, not the ones seen when the proposal was created.
3. A create step has not already been done (a retry must not create twice).
"""
from . import normalize as nz
from .crm import CRMError
from .proposals import billing_locked, money


class StaleProposal(Exception):
    """The CRM no longer looks the way it did when this was proposed."""


class SOPViolation(Exception):
    """Applying this would break the billing SOP."""


def check_preconditions(crm, payload):
    live = {}
    for account_id, expected in payload.get("expect", {}).items():
        account = crm.get_account(account_id)
        live[account_id] = account
        for field, value in expected.items():
            if (account.get(field) or "") != (value or ""):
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
        if not billing_locked(old):
            raise StaleProposal(
                f"{old['name']} no longer has both revenue and outstanding AR, so the SOP now allows a direct "
                "change. Run the pipeline again.")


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
    """Find the new account in the create response, or by reading it back."""
    for candidate in (body, body.get("data") if isinstance(body, dict) else None):
        if isinstance(candidate, dict) and candidate.get("account_id"):
            return candidate
    account = _find_existing(crm, fields)
    if not account:
        raise CRMError(f"CRM accepted the create but the new account cannot be found: {body}")
    return account


def apply(crm, store, proposal):
    """Run the proposal's steps. Returns a result dict; raises on refusal or failure."""
    payload = proposal["payload"]
    result = proposal.get("result") or {}
    result.setdefault("written", [])

    live = check_preconditions(crm, payload)
    check_sop(crm, payload, live)

    for index, step in enumerate(payload["steps"]):
        if index < result.get("steps_done", 0):
            continue  # finished in an earlier attempt
        if step["op"] == "create":
            existing = _find_existing(crm, step["fields"])
            account = existing or _created(crm, crm.create_account(step["fields"]), step["fields"])
            result["created_id"] = account["account_id"]
            result["written"].append({"account_id": account["account_id"], "name": account["name"],
                                      "action": "already existed, reused" if existing else "created"})
        elif step["op"] == "update_contact":
            contact_id, target = step["contact_id"], step["fields"]["account_id"]
            if any(c["contact_id"] == contact_id for c in crm.list_contacts(account_id=target)):
                pass  # already moved (retry, or someone did it by hand)
            elif not any(c["contact_id"] == contact_id for c in crm.list_contacts(account_id=step["from_account_id"])):
                raise StaleProposal("The contact is no longer on the duplicate account. Run the pipeline again.")
            else:
                crm.update_contact(contact_id, step["fields"])
                if not any(c["contact_id"] == contact_id for c in crm.list_contacts(account_id=target)):
                    raise CRMError(f"CRM accepted the contact move but contact {contact_id} is not on account {target}")
            result["written"].append({"account_id": target, "name": live[target]["name"], "action": "contact moved to"})
        else:
            account_id = result["created_id"] if step["account_id"] == "$created" else step["account_id"]
            fields = {k: (result["created_id"] if v == "$created" else v) for k, v in step["fields"].items()}
            if step.get("append_note"):
                current = (live.get(account_id) or crm.get_account(account_id)).get("note") or ""
                if step["append_note"] not in current:
                    fields["note"] = (current + " | " if current else "") + step["append_note"]
            if fields:
                crm.update_account(account_id, fields)
            # Trust but verify: read the account back and confirm the change landed.
            account = crm.get_account(account_id)
            wrong = {k: account.get(k) for k, v in fields.items() if account.get(k) != v}
            if wrong:
                raise CRMError(f"CRM accepted the update to {account_id} but the account now shows: {wrong}")
            result["written"].append({"account_id": account_id, "name": account.get("name", ""), "action": "updated",
                                      "fields": {k: v for k, v in fields.items() if k != "note"}})
        result["steps_done"] = index + 1
        store.save_result(proposal["id"], result)  # so a retry resumes here
    return result
