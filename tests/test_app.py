"""The review app's own guarantees: nothing writes without an approval from its own form."""
import pytest

from conftest import by_name
from sync.crm import CRMError


@pytest.fixture
def client(run_pipeline, store, crm, monkeypatch):
    import app as review_app
    monkeypatch.setattr(review_app, "store", store)

    def make_crm(on_write=None):
        crm.on_write = on_write
        return crm
    monkeypatch.setattr(review_app.pipeline, "make_crm", make_crm)
    run_pipeline()
    web = review_app.app.test_client()

    def post(path, proposal=None, follow_redirects=False, **form):
        form.setdefault("token", review_app.FORM_TOKEN)
        if proposal is not None:
            form.setdefault("seen", review_app.seen_hash(store.proposal(proposal["id"])["payload"]))
        return web.post(path, data=form, follow_redirects=follow_redirects)
    return web, post


def pending(store, kind=None, name=None, accounts=None):
    return next(p for p in store.proposals(("pending",))
                if (kind is None or p["kind"] == kind)
                and (name is None or p["account_id"] == by_name(accounts, name)["account_id"]))


def test_queue_page_lists_every_pending_proposal(client):
    web, _ = client
    assert web.get("/").data.count(b"<article") == 31


def test_card_shows_every_value_an_approval_writes_including_the_note(client, store, accounts):
    web, _ = client
    page = web.get("/?kind=flag_not_on_website").data.decode()
    flag = pending(store, "flag_not_on_website")
    assert "note (added to)" in page and flag["payload"]["steps"][0]["append_note"] in page


def test_a_post_without_the_apps_form_token_is_refused_and_writes_nothing(client, store, crm):
    web, post = client
    target = store.proposals(("pending",))[0]
    assert web.post(f"/proposals/{target['id']}/approve").status_code == 403
    assert post(f"/proposals/{target['id']}/approve", target, token="guess").status_code == 403
    assert post(f"/proposals/{target['id']}/approve", target, token="caf\u00e9").status_code == 403
    assert store.proposal(target["id"])["status"] == "pending" and store.audit_log() == []


def test_the_app_only_answers_as_localhost(client):
    web, _ = client
    assert web.get("/", headers={"Host": "evil.example"}).status_code == 403
    assert web.get("/", headers={"Host": "127.0.0.1:5050"}).status_code == 200


def test_approve_is_recorded_once_and_a_second_press_is_refused(client, store, crm):
    web, post = client
    create = pending(store, "create_account")
    post(f"/proposals/{create['id']}/approve", create)
    page = post(f"/proposals/{create['id']}/approve", create, follow_redirects=True).data.decode()
    assert "already decided" in page
    assert store.proposal(create["id"])["status"] == "applied"
    assert sum(a["created_by_candidate"] for a in crm.list_accounts()) == 1
    assert [a["method"] for a in store.audit_log()] == ["POST"]


def test_a_card_that_changed_after_the_page_was_opened_is_not_written(client, store, crm, accounts):
    web, post = client
    create = pending(store, "create_account")
    seen_when_opened = __import__("app").seen_hash(create["payload"])
    changed = dict(create["payload"], steps=[{"op": "create", "fields": dict(create["payload"]["steps"][0]["fields"], name="Something Else")}])
    store.db.execute("UPDATE proposals SET payload=? WHERE id=?", (__import__("json").dumps(changed), create["id"]))
    store.db.commit()
    post(f"/proposals/{create['id']}/approve", seen=seen_when_opened)
    assert store.proposal(create["id"])["status"] == "pending"
    assert sum(a["created_by_candidate"] for a in crm.list_accounts()) == 0


def test_reject_writes_nothing_and_records_the_reason(client, store, crm, accounts):
    web, post = client
    target = store.proposals(("pending",))[0]
    post(f"/proposals/{target['id']}/reject", note="not convinced")
    row = store.proposal(target["id"])
    assert (row["status"], row["decision_note"]) == ("rejected", "not convinced")
    assert store.audit_log() == [] and crm.list_accounts() == accounts


def test_sop_block_at_approval_is_shown_and_nothing_is_written(client, store, crm, accounts):
    web, post = client
    lima = pending(store, "fix_parent", "Bellhaven Crossings of Lima", accounts)
    crm.update_account(lima["account_id"], {"outstanding_ar": 2500})
    crm.on_write = None
    page = post(f"/proposals/{lima['id']}/approve", lima, follow_redirects=True).data.decode()
    assert "Blocked by the billing SOP" in page
    assert store.proposal(lima["id"])["status"] == "stale" and store.audit_log() == []
    assert crm.get_account(lima["account_id"])["parent_id"] == by_name(accounts, "Bellhaven Crossings of Lima")["parent_id"]


def test_crm_failure_leaves_the_card_retryable(client, store, crm, accounts):
    web, post = client
    zip_fix = pending(store, "fix_field", "Bellhaven of Portsmouth", accounts)
    real = crm.update_account

    def down(account_id, fields):
        raise CRMError("PATCH -> 503")
    crm.update_account = down
    page = post(f"/proposals/{zip_fix['id']}/approve", zip_fix, follow_redirects=True).data.decode()
    assert "The CRM write failed" in page and store.proposal(zip_fix["id"])["status"] == "failed"
    crm.update_account = real
    post(f"/proposals/{zip_fix['id']}/approve", zip_fix)
    assert store.proposal(zip_fix["id"])["status"] == "applied"
    assert crm.get_account(zip_fix["account_id"])["billing_zip"] == "45662"


def test_history_and_verified_pages_render(client, store):
    web, post = client
    target = store.proposals(("pending",))[0]
    post(f"/proposals/{target['id']}/reject")
    history = web.get("/history").data.decode()
    assert "Reopen" in history and "rejected" in history
    assert web.get("/verified").data.count(b'<ul class="evidence">') == 16
