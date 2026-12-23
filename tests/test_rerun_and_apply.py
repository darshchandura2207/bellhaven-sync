"""Daily re-runs are safe, and approving everything leaves a clean CRM."""
import pytest

from conftest import FakeSite, by_name
from sync import apply as applier
from sync.crm import CRMError
from sync.proposals import billing_locked
from sync.scraper import ScrapeError


def approve_all(store, crm):
    for proposal in store.proposals(("pending",)):
        result = applier.apply(crm, store, proposal)
        store.set_status(proposal["id"], "applied", by="test", result=result)


def test_second_run_proposes_nothing_new(run_pipeline, store):
    first = run_pipeline()
    assert first["queue"]["new"] == 31
    second = run_pipeline()
    assert second["queue"] == {"new": 0, "still_pending": 31, "already_decided": 0, "reopened": 0, "superseded": 0}
    assert len(store.proposals(("pending",))) == 31


def test_rejected_proposal_is_not_proposed_again(run_pipeline, store):
    run_pipeline()
    rejected = store.proposals(("pending",))[0]
    store.set_status(rejected["id"], "rejected", by="test", note="not convinced")
    stats = run_pipeline()
    assert stats["queue"]["new"] == 0 and stats["queue"]["already_decided"] == 1
    assert store.proposal(rejected["id"])["status"] == "rejected"
    assert len(store.proposals(("pending",))) == 30


def test_approving_everything_converges_to_a_clean_crm(run_pipeline, store, crm, accounts):
    run_pipeline()
    approve_all(store, crm)
    after = run_pipeline()
    # Nothing left to say: every location matches one account with nothing to fix.
    assert after["findings"] == 0 and after["verified_count"] == 35
    assert after["queue"]["new"] == 0

    live = {a["account_id"]: a for a in crm.list_accounts()}
    operator = by_name(accounts, "Bellhaven Senior Living (Parent Account)")
    # SOP: no billed account changed parent.
    for before in accounts:
        if billing_locked(before):
            assert live[before["account_id"]]["parent_id"] == before["parent_id"]
    # CHOW: old account untouched except the link, which points at a new Bellhaven account at the same address.
    for name in ("Bellhaven of Marietta", "Bellhaven of Tiffin"):
        before = by_name(accounts, name)
        old = live[before["account_id"]]
        new = live[old["chow_current_account"]]
        assert {k: v for k, v in old.items() if k != "chow_current_account"} == \
               {k: v for k, v in before.items() if k != "chow_current_account"}
        assert new["parent_id"] == operator["account_id"] and new["created_by_candidate"]
        assert new["billing_zip"] == old["billing_zip"] and new["status"] == "Active"
    # Exactly 35 active, non-superseded accounts under Bellhaven: one per website location.
    current = [a for a in live.values() if a["parent_id"] == operator["account_id"] and a["status"] == "Active"
               and not a["duplicate_of_account"] and not a["chow_current_account"]]
    assert len(current) == 35
    # 6 created: 4 with no account before + 2 change-of-ownership.
    assert sum(a["created_by_candidate"] for a in live.values()) == 6
    # No active contact is left behind on an account that was retired as a duplicate.
    retired = {a["account_id"] for a in live.values() if a["duplicate_of_account"]}
    assert len(retired) == 7
    assert not [c for c in crm.list_contacts() if c["account_id"] in retired]
    # The PO Box is still the billing address; the physical address is now in the note.
    ashtabula = live[by_name(accounts, "Bellhaven of Ashtabula")["account_id"]]
    assert ashtabula["billing_street"] == "PO Box 517" and "3156 W Prospect Rd" in ashtabula["note"]



def test_contact_that_cannot_be_moved_is_a_warning_not_a_failed_approval(run_pipeline, store, crm, accounts):
    # The contacts endpoint is the least certain part of the real API. If it refuses,
    # the duplicate must still be retired and the reviewer told what is left to do by hand.
    run_pipeline()
    lose = next(a for a in accounts if a["name"] == "Bellhaven of Owosso" and a["phone"] != "(734) 503-1363")
    proposal = next(p for p in store.proposals(("pending",)) if p["account_id"] == lose["account_id"])

    def refuse(contact_id, fields):
        raise CRMError("PATCH /contacts -> 405")
    crm.update_contact = refuse
    result = applier.apply(crm, store, proposal)
    assert crm.get_account(lose["account_id"])["status"] == "Inactive"
    assert "could not be moved" in result["warnings"][0] and "Tricia Lindqvist" in result["warnings"][0]


def test_stale_proposal_is_refused(run_pipeline, store, crm, accounts):
    run_pipeline()
    riverbend = by_name(accounts, "Riverbend Manor Care Center")
    proposal = next(p for p in store.proposals(("pending",)) if p["account_id"] == riverbend["account_id"])
    crm.update_account(riverbend["account_id"], {"name": "Someone Fixed It By Hand"})
    with pytest.raises(applier.StaleProposal):
        applier.apply(crm, store, proposal)
    assert crm.get_account(riverbend["account_id"])["name"] == "Someone Fixed It By Hand"


def test_retry_after_a_half_finished_change_of_ownership_does_not_create_twice(run_pipeline, store, crm, accounts):
    run_pipeline()
    tiffin = by_name(accounts, "Bellhaven of Tiffin")
    proposal = next(p for p in store.proposals(("pending",)) if p["account_id"] == tiffin["account_id"])
    real_update, calls = crm.update_account, {"n": 0}

    def flaky_update(account_id, fields):
        calls["n"] += 1
        if calls["n"] == 1:
            raise CRMError("PATCH timed out")
        return real_update(account_id, fields)

    crm.update_account = flaky_update
    with pytest.raises(CRMError):
        applier.apply(crm, store, proposal)          # account created, link failed
    applier.apply(crm, store, store.proposal(proposal["id"]))  # retry
    created = [a for a in crm.list_accounts() if a["created_by_candidate"]]
    assert len(created) == 1
    assert crm.get_account(tiffin["account_id"])["chow_current_account"] == created[0]["account_id"]


def test_notes_are_appended_not_overwritten(run_pipeline, store, crm, accounts):
    zanesville = by_name(accounts, "Cedar Trail of Zanesville")
    crm.update_account(zanesville["account_id"], {"note": "Spoke to Dale in March."})
    run_pipeline()
    for proposal in store.proposals(("pending",)):
        if proposal["account_id"] == zanesville["account_id"]:
            applier.apply(crm, store, proposal)
    note = crm.get_account(zanesville["account_id"])["note"]
    assert note.startswith("Spoke to Dale in March. | ")
    assert "renamed from 'Cedar Trail of Zanesville'" in note and "parent changed from Cedar Trail Communities" in note


def test_partial_scrape_aborts_before_anything_is_proposed(run_pipeline, store):
    with pytest.raises(ScrapeError):
        run_pipeline(site=FakeSite(broken=["bellhaven-of-wooster"]))
    assert store.proposals(("pending",)) == []
    assert store.last_run()["status"] == "aborted"


def test_tomorrows_run_produces_the_same_fingerprints(locations, accounts, contacts):
    # Notes carry the date; the identity of a proposal must not.
    from sync import pipeline
    today, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    tomorrow, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-24")
    assert [p["fingerprint"] for p in today] == [p["fingerprint"] for p in tomorrow]
