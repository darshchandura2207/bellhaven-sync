"""Thin client for the CRM sandbox API.

Every write goes through `create_account` / `update_account`, and both call the
`on_write` hook so the caller can keep an audit log.
"""
import time

import requests


class CRMError(Exception):
    def __init__(self, message, status_code=None, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class CRM:
    def __init__(self, api_url, token, session=None, on_write=None):
        if not token:
            raise CRMError("CRM_TOKEN is not set. Copy .env.example to .env and add your token.")
        self.api_url = api_url.rstrip("/")
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {token}"})
        self.on_write = on_write  # callable(method, path, payload, status_code, response_json)

    def _request(self, method, path, retries=3, **kwargs):
        url = self.api_url + path
        last_error = None
        for attempt in range(retries):
            try:
                response = self.session.request(method, url, timeout=30, **kwargs)
            except requests.RequestException as exc:
                # A POST that timed out may or may not have landed, so never
                # resend it blindly. The caller checks before creating again.
                if method == "POST":
                    raise CRMError(f"{method} {path} failed: {exc}") from exc
                last_error = exc
            else:
                if response.status_code in (429, 500, 502, 503, 504) and method != "POST":
                    last_error = CRMError(f"{method} {path} -> {response.status_code}", response.status_code, response.text)
                elif response.status_code >= 400:
                    raise CRMError(f"{method} {path} -> {response.status_code}: {response.text[:300]}",
                                   response.status_code, response.text)
                else:
                    return response
            time.sleep(1.5 * (attempt + 1))
        raise CRMError(f"{method} {path} failed after {retries} tries: {last_error}")

    # ---- reads -----------------------------------------------------------
    def _list(self, path, params=None):
        items, seen, page = [], set(), 1
        id_key = "contact_id" if "contact" in path else "account_id"
        while True:
            data = self._request("GET", path, params={**(params or {}), "page": page, "page_size": 100}).json()
            fresh = [row for row in data["data"] if row[id_key] not in seen]
            seen.update(row[id_key] for row in fresh)
            items.extend(fresh)
            total = data.get("total")
            if not fresh or len(data["data"]) < 100 or (total is not None and len(items) >= total):
                break
            page += 1
        # A short read would look like "these accounts do not exist" and lead to duplicate creates.
        if total is not None and len(items) < total:
            raise CRMError(f"GET {path} returned {len(items)} of {total} rows")
        return items

    def list_accounts(self, **filters):
        return self._list("/accounts", filters)

    def list_contacts(self, **filters):
        return self._list("/contacts", filters)

    def get_account(self, account_id):
        return self._request("GET", f"/accounts/{account_id}").json()

    # ---- writes ----------------------------------------------------------
    def _write(self, method, path, payload):
        try:
            response = self._request(method, path, json=payload)
        except CRMError as exc:
            if self.on_write:
                self.on_write(method, path, payload, exc.status_code, {"error": str(exc)})
            raise
        body = response.json()
        if self.on_write:
            self.on_write(method, path, payload, response.status_code, body)
        return body

    def create_account(self, fields):
        return self._write("POST", "/accounts", fields)

    def update_account(self, account_id, fields):
        return self._write("PATCH", f"/accounts/{account_id}", fields)

    def update_contact(self, contact_id, fields):
        return self._write("PATCH", f"/contacts/{contact_id}", fields)
