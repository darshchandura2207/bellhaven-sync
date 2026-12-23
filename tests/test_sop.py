"""The billing SOP: revenue history AND outstanding AR > 0 means never change the parent."""
import pytest

from conftest import TODAY, by_name, find
from sync import apply as applier
from sync import pipeline
from sync.proposals import billing_locked


def test_lock_needs_both_revenue_and_open_ar():
    assert billing_locked({"lifetime_revenue": 84000, "outstanding_ar": 12400})
    assert not billing_locked({"lifetime_revenue": 47000, "outstanding_ar": 0})
    assert not billing_locked({"lifetime_revenue": 0, "outstanding_ar": 500})
    assert not billing_locked({"lifetime_revenue": 0, "outstanding_ar": 0})


@pytest.mark.parametrize("name", ["Bellhaven of Marietta", "Bellhaven of Tiffin"])
def test_billed_account_under_wrong_parent_gets_a_new_account_not_a_reparent(proposals, accounts, name):
    old = by_name(accounts, name)
    assert billing_locked(old)
    assert len(find(proposals, account=old)) == 1  # nothing else touches the old account
    chow = find(proposals, kind="chow_new_account", account=old)[0]
    create, link = chow["steps"]
    assert create["op"] == "create" and "Bellhaven Senior Living" in by_id(accounts, create["fields"]["parent_id"])["name"]
    assert link == {"op": "update", "account_id": old["account_id"], "fields": {"chow_current_account": "$created"}}


@pytest.mark.parametrize("name", ["Bellhaven Crossings of Lima", "Cedar Trail of Zanesville", "Bellhaven Meadows of Findlay"])
def test_account_without_open_ar_is_reparented_directly(proposals, accounts, name):
    acct = by_name(accounts, name)
    assert not billing_locked(acct)
    assert find(proposals, kind="fix_parent", account=acct)
    assert not find(proposals, kind="chow_new_account", account=acct)


def test_facility_sold_to_another_operator_links_to_the_existing_account(proposals, accounts):
    # Sandusky left Bellhaven; Millstone already has an account at the address.
    old, millstone = by_name(accounts, "Bellhaven of Sandusky"), by_name(accounts, "Millstone Care of Sandusky")
    link = find(proposals, account=old)
    assert len(link) == 1 and link[0]["kind"] == "chow_link"
    # Who bought from whom is inferred from the website, so it is not presented as certain.
    assert link[0]["confidence"] == "medium"
    assert any("Millstone Health Partners is not named on the Bellhaven Senior Living website" in line for line in link[0]["evidence"])
    assert link[0]["steps"] == [{"op": "update", "account_id": old["account_id"],
                                 "fields": {"chow_current_account": millstone["account_id"]}}]


def test_no_proposal_ever_changes_the_parent_of_a_billed_account(proposals, accounts):
    locked = {a["account_id"] for a in accounts if billing_locked(a)}
    for p in proposals:
        for step in p["steps"]:
            if step["op"] == "update" and step["account_id"] in locked:
                assert set(step["fields"]) <= {"chow_current_account", "name", "billing_zip", "care_type"}


def test_guard_blocks_a_reparent_if_ar_appeared_after_the_proposal_was_made(proposals, accounts, crm, store):
    lima = by_name(accounts, "Bellhaven Crossings of Lima")
    store.save_proposals(store.start_run(), proposals)
    proposal = next(p for p in store.proposals(("pending",)) if p["kind"] == "fix_parent" and p["account_id"] == lima["account_id"])
    crm.update_account(lima["account_id"], {"outstanding_ar": 2500})  # billing raised an invoice meanwhile
    with pytest.raises(applier.SOPViolation):
        applier.apply(crm, store, proposal)
    assert crm.get_account(lima["account_id"])["parent_id"] == lima["parent_id"]
    # ...and the next run proposes the SOP-compliant route instead.
    again, _ = pipeline.analyse(*site_and_crm(crm), today=TODAY)
    assert find(again, kind="chow_new_account", account=lima)


def by_id(accounts, account_id):
    return next(a for a in accounts if a["account_id"] == account_id)


def site_and_crm(crm):
    from conftest import SITE, FakeSite
    from sync.scraper import scrape
    return scrape(SITE, session=FakeSite())[0], crm.list_accounts(), crm.list_contacts()
