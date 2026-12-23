"""A stand-in for the CRM with the same methods as `crm.CRM`.

Used by the tests, and by rehearsal mode (REHEARSAL=1) so the whole
review-and-approve flow can be practised without writing to the real sandbox.
State is kept in a JSON file when a path is given.
"""
import copy
import json
import random
import string
from pathlib import Path

from .crm import CRMError

FIXTURES = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
VALID_STATUS = ("Active", "Inactive", "Needs Review")


class FakeCRM:
    def __init__(self, accounts=None, contacts=None, path=None, on_write=None):
        self.path = Path(path) if path else None
        self.on_write = on_write
        if self.path and self.path.exists():
            state = json.loads(self.path.read_text())
            self.accounts, self.contacts = state["accounts"], state["contacts"]
        else:
            self.accounts = copy.deepcopy(accounts if accounts is not None else json.loads((FIXTURES / "accounts.json").read_text()))
            self.contacts = copy.deepcopy(contacts if contacts is not None else json.loads((FIXTURES / "contacts.json").read_text()))
            self._save()

    def _save(self):
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps({"accounts": self.accounts, "contacts": self.contacts}, indent=1))

    def _log(self, method, path, payload, status, body):
        if self.on_write:
            self.on_write(method, path, payload, status, body)

    # ---- reads -----------------------------------------------------------
    def list_accounts(self, **filters):
        def keep(a):
            return all([
                not filters.get("parent_id") or a["parent_id"] == filters["parent_id"],
                not filters.get("zip") or a["billing_zip"] == filters["zip"],
                not filters.get("city") or a["billing_city"].lower() == filters["city"].lower(),
            ])
        return [copy.deepcopy(a) for a in self.accounts if keep(a)]

    def list_contacts(self, account_id=None):
        return [copy.deepcopy(c) for c in self.contacts if not account_id or c["account_id"] == account_id]

    def get_account(self, account_id):
        for a in self.accounts:
            if a["account_id"] == account_id:
                return copy.deepcopy(a)
        raise CRMError(f"GET /accounts/{account_id} -> 404", 404)

    # ---- writes ----------------------------------------------------------
    def _validate(self, fields):
        if "status" in fields and fields["status"] not in VALID_STATUS:
            raise CRMError(f"422: status must be one of {VALID_STATUS}", 422)
        for key in ("parent_id", "duplicate_of_account", "chow_current_account"):
            if fields.get(key) and not any(a["account_id"] == fields[key] for a in self.accounts):
                raise CRMError(f"422: {key} {fields[key]} does not exist", 422)

    def _parent_name(self, parent_id):
        return next((a["name"] for a in self.accounts if a["account_id"] == parent_id), "")

    def create_account(self, fields):
        self._validate(fields)
        account = {
            "account_id": "001" + "".join(random.choices(string.ascii_uppercase + string.digits, k=15)),
            "name": "", "parent_id": "", "parent_name": "", "billing_street": "", "billing_city": "",
            "billing_state": "", "billing_zip": "", "care_type": "", "status": "Active", "phone": "",
            "lifetime_revenue": 0, "outstanding_ar": 0, "chow_current_account": "", "duplicate_of_account": "",
            "note": "", "created_by_candidate": True, "updated_at": "",
        }
        account.update(fields)
        account["parent_name"] = self._parent_name(account["parent_id"])
        self.accounts.append(account)
        self._save()
        self._log("POST", "/accounts", fields, 201, account)
        return copy.deepcopy(account)

    def update_account(self, account_id, fields):
        self._validate(fields)
        for account in self.accounts:
            if account["account_id"] == account_id:
                account.update(fields)
                account["parent_name"] = self._parent_name(account["parent_id"])
                self._save()
                self._log("PATCH", f"/accounts/{account_id}", fields, 200, account)
                return copy.deepcopy(account)
        raise CRMError(f"PATCH /accounts/{account_id} -> 404", 404)

    def update_contact(self, contact_id, fields):
        if fields.get("account_id") and not any(a["account_id"] == fields["account_id"] for a in self.accounts):
            raise CRMError(f"422: account {fields['account_id']} does not exist", 422)
        for contact in self.contacts:
            if contact["contact_id"] == contact_id:
                contact.update(fields)
                self._save()
                self._log("PATCH", f"/contacts/{contact_id}", fields, 200, contact)
                return copy.deepcopy(contact)
        raise CRMError(f"PATCH /contacts/{contact_id} -> 404", 404)
