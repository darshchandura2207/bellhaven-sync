"""Scenarios that are not in today's data but will happen to a job that runs every day."""
import copy

import pytest

from conftest import TODAY, FakeSite, by_name, find
from sync import apply as applier
from sync import normalize as nz
from sync import pipeline
from sync.fake_crm import FakeCRM


def analyse(locations, accounts, contacts):
    return pipeline.analyse(locations, accounts, contacts, today=TODAY)


def approve(store, crm, proposal):
    store.set_status(proposal["id"], "applied", by="test", result=applier.apply(crm, store, proposal))


# ---- before creating an account (creates cannot be undone) -----------------


def test_a_suite_number_does_not_hide_an_existing_account(locations, accounts, contacts):
    accounts.append({**by_name(accounts, "Bellhaven of Wooster"), "account_id": "001SUITE", "name": "Clermont Care Center",
                     "billing_street": "2000 Hospital Drive Suite 200", "billing_city": "Batavia", "billing_zip": "45103", "phone": ""})
    found, _ = analyse(locations, accounts, contacts)
    assert not find(found, kind="create_account", slug="bellhaven-of-batavia")
    assert find(found, kind="fix_field", slug="bellhaven-of-batavia")[0]["steps"][0]["fields"] == {"name": "Bellhaven of Batavia"}


def test_same_house_number_and_zip_is_shown_before_a_new_account_is_created(locations, accounts, contacts):
    # Website: 2000 Hospital Dr, Batavia. The CRM has an account at 2000 on a street written quite differently.
    accounts.append({**by_name(accounts, "Bellhaven of Wooster"), "account_id": "001NEAR", "name": "Clermont Care Center",
                     "parent_id": "", "parent_name": "", "billing_street": "2000 Clermont Hospital Campus",
                     "billing_city": "Batavia", "billing_zip": "45103", "phone": ""})
    found, _ = analyse(locations, accounts, contacts)
    create = find(found, kind="create_account", slug="bellhaven-of-batavia")[0]
    assert create["confidence"] == "medium"
    assert any("SAME HOUSE NUMBER AND ZIP" in line for line in create["evidence"])


def test_normalisation_edge_cases():
    assert nz.norm_street("2301 Cleveland Rd Ste 100") == nz.norm_street("2301 Cleveland Road")
    assert nz.norm_street("55 Ridgewood Ave #4") == nz.norm_street("55 Ridgewood Avenue Unit 4") == nz.norm_street("55 Ridgewood Ave")
    assert nz.norm_street("10 Deer Trail") == nz.norm_street("10 Deer Trl")
    assert nz.norm_street("118 Union Square Dr") != nz.norm_street("118 Union St")
    for box in ("PO Box 5", "P.O. Box 5", "Post Office Box 5", "POB 5", "Attn AP, PO Box 5"):
        assert nz.is_po_box(box)
    assert not nz.is_po_box("12 Box Elder Rd")
    assert nz.norm_phone("614-250-9447 x12") == nz.norm_phone("(614) 250-9447") == nz.norm_phone("+1 614 250 9447")


def test_city_spelling_is_not_a_difference():
    assert nz.norm_city("St. Marys") == nz.norm_city("Saint Marys")
    assert nz.norm_city("Fort Wayne") == nz.norm_city("Ft Wayne")


# ---- a facility that disappears and comes back ------------------------------


def test_flagged_facility_that_returns_to_the_website_is_offered_for_restoring(run_pipeline, store, crm, accounts):
    wooster = by_name(accounts, "Bellhaven of Wooster")

    class WithoutWooster(FakeSite):
        def get(self, url, **kw):
            response = super().get(url, **kw)
            if url.endswith("bellhaven-of-wooster"):
                response.status_code = 404
            response.text = response.text.replace('href="/communities/bellhaven-of-wooster"', 'href="#"')
            response.text = response.text.replace("34 communities listed", "33 communities listed")
            return response

    # Day 1: Wooster is missing from the website. The flag is approved.
    run_pipeline(site=WithoutWooster())
    flag = next(p for p in store.proposals(("pending",)) if p["kind"] == "flag_not_on_website" and p["account_id"] == wooster["account_id"])
    approve(store, crm, flag)
    assert crm.get_account(wooster["account_id"])["status"] == "Needs Review"
    # Day 2: it is back.
    run_pipeline(site=FakeSite())
    back = next(p for p in store.proposals(("pending",)) if p["title"].startswith("Back on the website"))
    assert back["payload"]["steps"][0]["fields"] == {"status": "Active"} and back["confidence"] == "medium"
    approve(store, crm, back)
    assert crm.get_account(wooster["account_id"])["status"] == "Active"
    # Day 3: gone again. That flag was already decided once, so by the brief's rule it is NOT
    # proposed again on its own (a known limit, documented). The reviewer can reopen it by hand.
    stats = run_pipeline(site=WithoutWooster())
    assert stats["queue"]["new"] == 0
    assert store.proposal(flag["id"])["status"] == "applied"
    assert store.reopen(flag["id"])
    run_pipeline(site=WithoutWooster())
    assert store.proposal(flag["id"])["status"] == "pending"


def test_inactive_status_set_by_someone_else_is_left_alone(locations, accounts, contacts):
    by_name(accounts, "Bellhaven of Wooster")["status"] = "Inactive"
    found, verified = analyse(locations, accounts, contacts)
    assert not find(found, slug="bellhaven-of-wooster")
    note = next(v["note"] for v in verified if v["slug"] == "bellhaven-of-wooster")
    assert "Left alone" in note


# ---- decisions --------------------------------------------------------------

def test_rejected_stays_rejected_but_can_be_reopened_by_hand(run_pipeline, store):
    run_pipeline()
    target = store.proposals(("pending",))[0]
    assert not store.reopen(target["id"])  # only a decided proposal can be reopened
    store.set_status(target["id"], "rejected", by="test")
    run_pipeline()
    assert store.proposal(target["id"])["status"] == "rejected"
    assert store.reopen(target["id"])
    run_pipeline()
    assert store.proposal(target["id"])["status"] == "pending"


def test_reviewer_can_choose_a_different_survivor_by_fixing_it_in_the_crm(run_pipeline, store, crm, accounts):
    run_pipeline()
    operator = by_name(accounts, "Bellhaven Senior Living (Parent Account)")
    preferred = by_name(accounts, "Kettering Care Centre")
    first_choice = next(p for p in store.proposals(("pending",)) if p["kind"] == "fix_parent" and p["location_slug"] == "bellhaven-of-kettering")
    assert first_choice["account_id"] != preferred["account_id"]
    crm.update_account(preferred["account_id"], {"parent_id": operator["account_id"]})  # reviewer's own choice
    run_pipeline()
    assert store.proposal(first_choice["id"])["status"] == "superseded"
    dups = [p for p in store.proposals(("pending",)) if p["kind"] == "mark_duplicate" and p["location_slug"] == "bellhaven-of-kettering"]
    assert len(dups) == 2 and all(p["payload"]["steps"][0]["fields"]["duplicate_of_account"] == preferred["account_id"] for p in dups)


# ---- the write itself -------------------------------------------------------

def test_only_one_of_two_simultaneous_approvals_may_write(run_pipeline, store):
    run_pipeline()
    target = store.proposals(("pending",))[0]
    assert store.claim(target["id"], ("pending", "failed", "stale")) is True
    assert store.claim(target["id"], ("pending", "failed", "stale")) is False


def test_interrupted_write_becomes_retryable(run_pipeline, store):
    run_pipeline()
    target = store.proposals(("pending",))[0]
    store.claim(target["id"], ("pending",))
    store.recover_interrupted()
    assert store.proposal(target["id"])["status"] == "failed"


def test_approving_a_fix_someone_already_made_by_hand_is_not_an_error(run_pipeline, store, crm, accounts):
    run_pipeline()
    riverbend = by_name(accounts, "Riverbend Manor Care Center")
    proposal = next(p for p in store.proposals(("pending",)) if p["account_id"] == riverbend["account_id"])
    crm.update_account(riverbend["account_id"], {"name": "Bellhaven of Chagrin Falls"})
    applier.apply(crm, store, proposal)
    assert crm.get_account(riverbend["account_id"])["name"] == "Bellhaven of Chagrin Falls"



def test_old_owner_duplicate_is_not_inactivated_if_it_gained_billing_since_the_proposal(run_pipeline, store, crm, accounts):
    run_pipeline()
    loser = by_name(accounts, "Harborview Shores of Erie")
    proposal = next(p for p in store.proposals(("pending",)) if p["kind"] == "mark_duplicate" and p["account_id"] == loser["account_id"])
    crm.update_account(loser["account_id"], {"lifetime_revenue": 9000, "outstanding_ar": 1200})
    with pytest.raises(applier.SOPViolation):
        applier.apply(crm, store, proposal)
    assert crm.get_account(loser["account_id"])["status"] == "Active"
    # ...and the next run takes the SOP route for it: preserve and link.
    run_pipeline()
    assert [p["kind"] for p in store.proposals(("pending",)) if p["account_id"] == loser["account_id"]] == ["chow_link"]



def test_the_copy_with_billing_history_is_the_one_kept(locations, accounts, contacts):
    # Two Owosso records under the SAME parent. Give the "worse" copy the billing history:
    # it must become the survivor, and the other copy (and its contact) is the one retired.
    owosso = [a for a in accounts if a["name"] == "Bellhaven of Owosso"]
    plain = next(a for a in owosso if a["phone"] == "(734) 503-1363")
    billed = next(a for a in owosso if a is not plain)
    billed["lifetime_revenue"], billed["outstanding_ar"] = 40000, 900
    found, _ = analyse(locations, accounts, contacts)
    assert not [p for p in found if p["account_id"] == billed["account_id"]]
    dup = next(p for p in found if p["account_id"] == plain["account_id"])
    assert dup["steps"][0]["fields"] == {"duplicate_of_account": billed["account_id"], "status": "Inactive"}
    assert dup["steps"][1]["label"].startswith("Gloria Lambert")


def test_two_billed_copies_under_the_same_parent_follow_the_duplicate_rule_with_a_warning(locations, accounts, contacts):
    # Nobody changed owner here, so this is not a change of ownership: the brief's duplicate rule
    # applies. But retiring an account with open AR deserves a word with billing first.
    for a in accounts:
        if a["name"] == "Bellhaven of Owosso":
            a["lifetime_revenue"], a["outstanding_ar"] = 40000, 900
    found, _ = analyse(locations, accounts, contacts)
    cards = find(found, slug="bellhaven-of-owosso")
    assert [(p["kind"], p["confidence"]) for p in cards] == [("mark_duplicate", "medium")]
    assert any("confirm with billing" in line for line in cards[0]["evidence"])


def test_another_operators_account_at_the_same_address_is_not_a_confident_duplicate(locations, accounts, contacts):
    bristol = by_name(accounts, "Bristol Manor Assisted Living")       # Juniper Point, $164,000 revenue
    wooster = by_name(accounts, "Bellhaven of Wooster")
    bristol.update(billing_street=wooster["billing_street"], billing_city="Wooster", billing_zip=wooster["billing_zip"])
    found, _ = analyse(locations, accounts, contacts)
    card = next(p for p in found if p["account_id"] == bristol["account_id"])
    assert (card["kind"], card["confidence"]) == ("mark_duplicate", "medium")
    assert any("Two operators can share an address" in line for line in card["evidence"])
    assert any("lifetime revenue $164,000" in line for line in card["evidence"])


def test_ar_without_revenue_is_described_truthfully(locations, accounts, contacts):
    lima = by_name(accounts, "Bellhaven Crossings of Lima")
    lima["lifetime_revenue"], lima["outstanding_ar"] = 0, 2500
    found, _ = analyse(locations, accounts, contacts)
    card = find(found, kind="fix_parent", account=lima)[0]
    assert "Outstanding AR $2,500 but no revenue history" in card["sop"]["decision"] and card["confidence"] == "medium"


def test_billed_account_being_replaced_gets_no_other_change_even_if_its_name_is_outdated(locations, accounts, contacts):
    # "Leave the existing account exactly as it is": no rename, even when the website name differs.
    old = by_name(accounts, "Bellhaven of Tiffin")
    old["name"] = "Cedar Trail of Tiffin"
    found, _ = analyse(locations, accounts, contacts)
    cards = [p for p in found if p["account_id"] == old["account_id"]]
    assert [p["kind"] for p in cards] == ["chow_new_account"]
    assert cards[0]["steps"][0]["fields"]["name"] == "Bellhaven of Tiffin"          # the NEW account gets the website name
    assert cards[0]["steps"][1]["fields"] == {"chow_current_account": "$created"}    # the old one gets only the link


def test_a_note_the_crm_does_not_keep_does_not_fail_the_field_change(run_pipeline, store, crm, accounts):
    # We do not know the CRM's note length limit. If it cuts a note, the real fix must still count.
    run_pipeline()
    riverbend = by_name(accounts, "Riverbend Manor Care Center")
    proposal = next(p for p in store.proposals(("pending",)) if p["account_id"] == riverbend["account_id"])
    real_update = crm.update_account
    crm.update_account = lambda account_id, fields: real_update(account_id, {**fields, **({"note": fields["note"][:20]} if "note" in fields else {})})
    result = applier.apply(crm, store, proposal)
    assert crm.get_account(riverbend["account_id"])["name"] == "Bellhaven of Chagrin Falls"
    assert result["warnings"]
