"""The write path against a CRM that misbehaves. Creates cannot be undone, so these matter most."""
import pytest

from conftest import by_name
from sync import apply as applier
from sync.crm import CRM, CRMError


def pending(store, kind=None, name=None, accounts=None):
    return next(p for p in store.proposals(("pending",))
                if (kind is None or p["kind"] == kind)
                and (name is None or p["account_id"] == by_name(accounts, name)["account_id"]))


def created(crm):
    return [a for a in crm.list_accounts() if a["created_by_candidate"]]


# ---- change of ownership -----------------------------------------------------

def test_link_set_by_someone_else_makes_the_card_stale_and_nothing_is_created(run_pipeline, store, crm, accounts):
    run_pipeline()
    tiffin = pending(store, "chow_new_account", "Bellhaven of Tiffin", accounts)
    other = by_name(accounts, "Millstone Care of Sandusky")["account_id"]
    crm.update_account(tiffin["account_id"], {"chow_current_account": other})  # a colleague linked it by hand
    with pytest.raises(applier.StaleProposal):
        applier.apply(crm, store, tiffin)
    assert created(crm) == []
    assert crm.get_account(tiffin["account_id"])["chow_current_account"] == other


def test_create_that_succeeded_but_whose_reply_was_lost_is_not_repeated(run_pipeline, store, crm, accounts):
    run_pipeline()
    batavia = pending(store, "create_account")
    real_create = crm.create_account

    def reply_lost(fields):
        real_create(fields)
        raise CRMError("POST /accounts failed: read timed out")
    crm.create_account = reply_lost
    with pytest.raises(CRMError):
        applier.apply(crm, store, batavia)
    crm.create_account = real_create
    applier.apply(crm, store, store.proposal(batavia["id"]))  # retry
    assert len(created(crm)) == 1


def test_create_that_ignores_a_field_is_repaired_and_checked(run_pipeline, store, crm, accounts):
    # We do not know which fields the real create accepts. If it drops the parent, we must notice.
    run_pipeline()
    proposal = pending(store, "create_account")
    real_create = crm.create_account
    crm.create_account = lambda fields: real_create({k: v for k, v in fields.items() if k not in ("parent_id", "status")})
    applier.apply(crm, store, proposal)
    account = created(crm)[0]
    assert account["parent_id"] == by_name(accounts, "Bellhaven Senior Living (Parent Account)")["account_id"]
    assert len(created(crm)) == 1


def test_create_whose_fields_never_save_fails_loudly_and_a_retry_does_not_create_again(run_pipeline, store, crm, accounts):
    run_pipeline()
    proposal = pending(store, "create_account")
    real_create, real_update = crm.create_account, crm.update_account
    crm.create_account = lambda fields: real_create({k: v for k, v in fields.items() if k != "parent_id"})
    crm.update_account = lambda account_id, fields: real_update(account_id, {k: v for k, v in fields.items() if k != "parent_id"})
    for _ in range(2):
        with pytest.raises(CRMError, match="did not save"):
            applier.apply(crm, store, store.proposal(proposal["id"]))
    assert len(created(crm)) == 1


def test_account_already_at_the_address_under_another_name_stops_a_create(run_pipeline, store, crm, accounts):
    run_pipeline()
    proposal = pending(store, "create_account")
    fields = proposal["payload"]["steps"][0]["fields"]
    crm.create_account({**fields, "name": "Entered By A Rep This Morning"})
    with pytest.raises(applier.StaleProposal, match="already exists at this address"):
        applier.apply(crm, store, proposal)
    assert len(created(crm)) == 1


# ---- updates -------------------------------------------------------------------

def test_update_the_crm_accepts_but_does_not_store_is_reported_not_recorded_as_done(run_pipeline, store, crm, accounts):
    run_pipeline()
    zip_fix = pending(store, "fix_field", "Bellhaven of Portsmouth", accounts)
    crm.update_account = lambda account_id, fields: {"ok": True}   # says yes, stores nothing
    with pytest.raises(CRMError, match="now shows"):
        applier.apply(crm, store, zip_fix)


def test_change_of_ownership_is_refused_once_the_ar_is_paid(run_pipeline, store, crm, accounts):
    run_pipeline()
    tiffin = pending(store, "chow_new_account", "Bellhaven of Tiffin", accounts)
    crm.update_account(tiffin["account_id"], {"outstanding_ar": 0})
    with pytest.raises(applier.StaleProposal, match="direct"):
        applier.apply(crm, store, tiffin)
    assert created(crm) == []


def test_run_leaves_a_write_in_progress_alone(run_pipeline, store):
    run_pipeline()
    target = store.proposals(("pending",))[0]
    store.claim(target["id"], ("pending",))
    run_pipeline()
    assert store.proposal(target["id"])["status"] == "applying"


# ---- the API client itself -------------------------------------------------------

class Reply:
    def __init__(self, status=200, body=None):
        self.status_code, self._body, self.text = status, body or {}, str(body)

    def json(self):
        return self._body


class Session:
    """Scripted stand-in for requests.Session."""
    def __init__(self, script):
        self.script, self.calls, self.headers = list(script), [], {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get("params", {}).get("page")))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


def client(script, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    session = Session(script)
    return CRM("http://crm.invalid/api/v1", "t", session=session), session


def test_a_create_is_never_sent_twice_by_the_client(monkeypatch):
    import requests
    crm, session = client([Reply(503, {"detail": "busy"})], monkeypatch)
    with pytest.raises(CRMError):
        crm.create_account({"name": "x"})
    crm, session2 = client([requests.ConnectionError("reset")], monkeypatch)
    with pytest.raises(CRMError):
        crm.create_account({"name": "x"})
    assert len(session.calls) == 1 and len(session2.calls) == 1


def test_reads_and_updates_are_retried(monkeypatch):
    crm, session = client([Reply(503), Reply(200, {"account_id": "1"})], monkeypatch)
    assert crm.get_account("1") == {"account_id": "1"}
    assert len(session.calls) == 2


def rows(start, count):
    return [{"account_id": str(i)} for i in range(start, start + count)]


def test_paging_reads_every_page(monkeypatch):
    crm, session = client([Reply(200, {"data": rows(0, 100), "total": 250}), Reply(200, {"data": rows(100, 100), "total": 250}),
                           Reply(200, {"data": rows(200, 50), "total": 250})], monkeypatch)
    assert len(crm.list_accounts()) == 250 and [page for _, _, page in session.calls] == [1, 2, 3]


def test_a_short_read_is_an_error_not_a_smaller_crm(monkeypatch):
    # If the API ignores ?page and repeats page 1, we must not treat 100 rows as the whole CRM.
    crm, _ = client([Reply(200, {"data": rows(0, 100), "total": 250}), Reply(200, {"data": rows(0, 100), "total": 250})], monkeypatch)
    with pytest.raises(CRMError, match="100 of 250"):
        crm.list_accounts()
