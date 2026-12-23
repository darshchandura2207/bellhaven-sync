"""The tricky cases in the data, written down as expectations."""
from conftest import by_name, find


def test_overall_shape(proposals):
    kinds = {}
    for p in proposals:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    assert kinds == {"fix_field": 10, "mark_duplicate": 7, "fix_parent": 4, "create_account": 4,
                     "chow_new_account": 2, "flag_not_on_website": 2, "chow_link": 1}
    assert len({p["fingerprint"] for p in proposals}) == len(proposals)


def test_same_name_in_another_state_is_not_a_match(proposals, accounts):
    # CRM has an "Amberly Manor" in Colorado Springs under another parent.
    colorado = by_name(accounts, "Amberly Manor")
    assert not find(proposals, account=colorado)
    create = find(proposals, kind="create_account", slug="amberly-manor")
    assert len(create) == 1 and create[0]["steps"][0]["fields"]["billing_city"] == "Hudson"
    assert any("Look-alike ruled out" in line for line in create[0]["evidence"])


def test_similar_name_same_city_different_street_is_not_a_match(proposals, accounts):
    assert not find(proposals, account=by_name(accounts, "Union Square Senior Living"))
    create = find(proposals, kind="create_account", slug="bellhaven-at-union-square")[0]
    assert create["confidence"] == "medium"  # a look-alike in the same city deserves a human look


def test_carlisle_pa_is_not_new_carlisle_oh(proposals, accounts):
    assert find(proposals, kind="create_account", slug="bellhaven-of-carlisle")
    assert not find(proposals, account=by_name(accounts, "Bellhaven of New Carlisle"))


def test_rebranded_facilities_match_on_address(proposals, accounts):
    for old, new in [("Riverbend Manor Care Center", "Bellhaven of Chagrin Falls"),
                     ("Sunny Acres Retirement Home", "Bellhaven Willow Creek"),
                     ("Chesterton Senior Commons", "Bellhaven of Chesterton")]:
        fixes = find(proposals, kind="fix_field", account=by_name(accounts, old))
        assert [p["steps"][0]["fields"] for p in fixes] == [{"name": new}]


def test_po_box_account_matches_and_its_billing_address_is_left_alone(proposals, accounts):
    assert not find(proposals, account=by_name(accounts, "Bellhaven of Ashtabula"))
    assert not find(proposals, kind="create_account", slug="bellhaven-of-ashtabula")


def test_zip_typo_is_fixed(proposals, accounts):
    fix = find(proposals, account=by_name(accounts, "Bellhaven of Portsmouth"))
    assert [p["steps"][0]["fields"] for p in fix] == [{"billing_zip": "45662"}]


def test_cosmetic_address_differences_are_not_proposed(proposals):
    street_changes = [p for p in proposals if p["kind"] == "fix_field" and "billing_street" in p["steps"][0]["fields"]]
    assert street_changes == []


def test_exact_duplicate_keeps_the_copy_whose_phone_matches_the_website(proposals, accounts):
    owosso = [a for a in accounts if a["name"] == "Bellhaven of Owosso"]
    keep = next(a for a in owosso if a["phone"] == "(734) 503-1363")
    lose = next(a for a in owosso if a is not keep)
    dup = find(proposals, kind="mark_duplicate", account=lose)[0]
    assert dup["steps"][0]["fields"] == {"duplicate_of_account": keep["account_id"], "status": "Inactive"}
    assert not find(proposals, account=keep)


def test_old_owner_records_at_the_same_address_are_duplicates_of_the_bellhaven_account(proposals, accounts):
    monroe = by_name(accounts, "Bellhaven Gardens of Monroe")
    for name in ("Monroe Gardens Care Center", "Cedar Trail of Monroe"):
        dup = find(proposals, kind="mark_duplicate", account=by_name(accounts, name))[0]
        assert dup["steps"][0]["fields"]["duplicate_of_account"] == monroe["account_id"]


def test_three_accounts_and_none_under_bellhaven(proposals, accounts):
    # Kettering: one survivor is re-parented and renamed, the other two become duplicates of it.
    kettering = [a for a in accounts if a["billing_street"].startswith("3313 Wilmington")]
    assert len(kettering) == 3
    reparent = find(proposals, kind="fix_parent", slug="bellhaven-of-kettering")
    assert len(reparent) == 1 and reparent[0]["confidence"] == "medium"
    survivor_id = reparent[0]["account_id"]
    dups = find(proposals, kind="mark_duplicate", slug="bellhaven-of-kettering")
    assert {d["account_id"] for d in dups} == {a["account_id"] for a in kettering} - {survivor_id}
    assert all(d["steps"][0]["fields"]["duplicate_of_account"] == survivor_id for d in dups)


def test_bellhaven_accounts_missing_from_the_website_are_flagged_not_deleted(proposals, accounts):
    for name in ("Bellhaven Care Center of Alliance", "Bellhaven of Coldwater"):
        flag = find(proposals, kind="flag_not_on_website", account=by_name(accounts, name))[0]
        assert flag["steps"][0]["fields"] == {"status": "Needs Review"}
        assert "not listed" in flag["steps"][0]["append_note"]


def test_unrelated_accounts_are_never_touched(proposals, accounts):
    untouchable = {a["account_id"] for a in accounts
                   if "Juniper Point" in a["parent_name"] or "Stonebridge" in a["parent_name"]}
    for p in proposals:
        for step in p["steps"]:
            assert step.get("account_id") not in untouchable
