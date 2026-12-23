"""The tricky cases in the data, written down as expectations."""
from conftest import by_name, find


def test_overall_shape(proposals):
    kinds = {}
    for p in proposals:
        kinds[p["kind"]] = kinds.get(p["kind"], 0) + 1
    assert kinds == {"fix_field": 10, "mark_duplicate": 7, "fix_parent": 4, "create_account": 4,
                     "chow_new_account": 2, "flag_not_on_website": 2, "chow_link": 1, "add_note": 1}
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
    # Matched without a street match; the PO Box stays; the physical address goes in the note.
    assert not find(proposals, kind="create_account", slug="bellhaven-of-ashtabula")
    only = find(proposals, account=by_name(accounts, "Bellhaven of Ashtabula"))
    assert [p["kind"] for p in only] == ["add_note"]
    step = only[0]["steps"][0]
    assert step["fields"] == {} and "3156 W Prospect Rd, Ashtabula, OH 44004" in step["append_note"]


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



def test_contact_on_the_duplicate_moves_with_it_as_part_of_the_same_decision(proposals, accounts, contacts):
    # The losing Owosso copy holds a real contact the survivor does not have. Retiring the copy
    # and moving its contact are one decision: reject the duplicate and the contact stays put.
    owosso = [a for a in accounts if a["name"] == "Bellhaven of Owosso"]
    keep = next(a for a in owosso if a["phone"] == "(734) 503-1363")
    lose = next(a for a in owosso if a is not keep)
    stranded = [c for c in contacts if c["account_id"] == lose["account_id"]]
    assert [c["name"] for c in stranded] == ["Tricia Lindqvist"]
    dup = find(proposals, kind="mark_duplicate", account=lose)[0]
    assert dup["steps"][1] == {"op": "update_contact", "contact_id": stranded[0]["contact_id"],
                               "label": "Tricia Lindqvist (Admissions Director)",
                               "from_account_id": lose["account_id"], "fields": {"account_id": keep["account_id"]}}
    # No other proposal moves a contact.
    assert sum(step["op"] == "update_contact" for p in proposals for step in p["steps"]) == 1


def test_ownership_history_on_the_website_is_used_as_evidence(locations, accounts, contacts, site_text, proposals):
    from sync import pipeline
    operator = pipeline.find_operator(accounts, "Bellhaven Senior Living")
    # The About page names exactly the two operators behind every wrong-parent record.
    assert pipeline.predecessor_parents(accounts, operator, site_text) == {"Harborview Care Group", "Cedar Trail Communities"}
    lima = find(proposals, kind="fix_parent", account=by_name(accounts, "Bellhaven Crossings of Lima"))[0]
    assert any("Harborview Care Group is named on the Bellhaven Senior Living website" in line for line in lima["evidence"])
    union = find(proposals, kind="create_account", slug="bellhaven-at-union-square")[0]
    lookalike = next(line for line in union["evidence"] if line.startswith("Look-alike"))
    for fact in ("different street", "different phone", "Phil Holloway is not a contact", "Juniper Point Healthcare is not named"):
        assert fact in lookalike


def test_every_location_is_accounted_for(locations, accounts, contacts, site_text):
    from sync import pipeline
    found, verified = pipeline.analyse(locations, accounts, contacts, today="2026-12-23", site_text=site_text)
    correct = {v["slug"] for v in verified}
    needs_fix = {p["location_slug"] for p in found if p["kind"] in ("fix_field", "fix_parent", "chow_new_account", "add_note")}
    no_account = {p["location_slug"] for p in found if p["kind"] == "create_account"}
    assert (len(correct), len(needs_fix), len(no_account)) == (16, 15, 4)
    assert correct | needs_fix | no_account == {l.slug for l in locations}
    assert not (correct & needs_fix) and not (correct & no_account) and not (needs_fix & no_account)



def test_two_website_communities_at_one_address_are_left_for_a_human(locations, accounts, contacts):
    # Not in today's data, but common in senior care: assisted living and nursing on one campus.
    # Auto-renaming would flip the account's name back and forth between the two, every day.
    import copy
    from sync import pipeline
    twin = copy.copy(next(l for l in locations if l.slug == "bellhaven-of-wooster"))
    twin.slug, twin.name = "bellhaven-gardens-of-wooster", "Bellhaven Gardens of Wooster"
    found, verified = pipeline.analyse(list(locations) + [twin], accounts, contacts, today="2026-12-23")
    assert not find(found, slug="bellhaven-gardens-of-wooster") and not find(found, slug="bellhaven-of-wooster")
    notes = [v["note"] for v in verified if "wooster" in v["slug"]]
    assert len(notes) == 2 and all("same street address" in n for n in notes)


def test_two_new_communities_at_one_address_are_not_both_high_confidence(locations, accounts, contacts):
    import copy
    from sync import pipeline
    twin = copy.copy(next(l for l in locations if l.slug == "bellhaven-of-batavia"))
    twin.slug, twin.name = "bellhaven-gardens-of-batavia", "Bellhaven Gardens of Batavia"
    found, _ = pipeline.analyse(list(locations) + [twin], accounts, contacts, today="2026-12-23")
    creates = [p for p in find(found, kind="create_account") if "batavia" in p["location_slug"]]
    assert len(creates) == 2 and all(p["confidence"] == "medium" for p in creates)


def test_a_similar_name_in_the_same_city_under_another_operator_needs_phone_or_administrator(locations, accounts, contacts):
    from sync import pipeline
    # Same name and city as the website's Batavia community, but another operator, another street, no phone.
    accounts.append({**by_name(accounts, "Bellhaven of Wooster"), "account_id": "001LOOK", "name": "Bellhaven of Batavia",
                     "parent_id": by_name(accounts, "Juniper Point Healthcare (Parent Account)")["account_id"],
                     "parent_name": "Juniper Point Healthcare (Parent Account)", "billing_street": "9 Other Rd",
                     "billing_city": "Batavia", "billing_zip": "45103", "phone": ""})
    found, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    assert find(found, kind="create_account", slug="bellhaven-of-batavia")
    assert not [p for p in found if p["account_id"] == "001LOOK"]


def test_same_name_under_this_operator_in_another_city_is_not_a_match(locations, accounts, contacts):
    from sync import pipeline
    accounts.append({**by_name(accounts, "Bellhaven of Wooster"), "account_id": "001ELSE", "name": "Bellhaven of Batavia",
                     "billing_street": "9 Other Rd", "billing_city": "Dayton", "billing_zip": "45402", "phone": ""})
    found, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    assert find(found, kind="create_account", slug="bellhaven-of-batavia")
    assert [p["kind"] for p in found if p["account_id"] == "001ELSE"] == ["flag_not_on_website"]


def test_this_operators_account_with_the_same_name_and_city_but_a_new_street_is_one_card_not_two(locations, accounts, contacts):
    # The facility moved, or the CRM street is simply wrong. It must not become "create a new
    # account" plus "this account left the website": that would leave a permanent duplicate.
    from sync import pipeline
    wooster = by_name(accounts, "Bellhaven of Wooster")
    wooster["billing_street"], wooster["phone"] = "77 Old Mill Rd", ""
    contacts[:] = [c for c in contacts if c["account_id"] != wooster["account_id"]]
    found, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    cards = find(found, slug="bellhaven-of-wooster") + [p for p in found if p["account_id"] == wooster["account_id"] and p["location_slug"] is None]
    assert [(p["kind"], p["confidence"]) for p in cards] == [("fix_field", "medium")]
    assert cards[0]["steps"][0]["fields"] == {"billing_street": "2301 Cleveland Road"}


def test_old_owner_records_at_the_same_address_are_duplicates_of_the_bellhaven_account(proposals, accounts):
    monroe = by_name(accounts, "Bellhaven Gardens of Monroe")
    for name in ("Monroe Gardens Care Center", "Cedar Trail of Monroe"):
        dup = find(proposals, kind="mark_duplicate", account=by_name(accounts, name))[0]
        assert dup["steps"][0]["fields"]["duplicate_of_account"] == monroe["account_id"]



def test_three_accounts_and_none_under_bellhaven(proposals, accounts):
    # Kettering: three records, none under Bellhaven. The two under OTHER operators are those owners'
    # old entries and are retired, exactly as at Monroe, Erie and Port Clinton. The unassigned one survives.
    kettering = [a for a in accounts if a["billing_street"].startswith("3313 Wilmington")]
    assert len(kettering) == 3
    reparent = find(proposals, kind="fix_parent", slug="bellhaven-of-kettering")
    assert len(reparent) == 1 and reparent[0]["account_id"] == by_name(accounts, "Kettering Nursing & Rehabilitation")["account_id"]
    survivor_id = reparent[0]["account_id"]
    dups = find(proposals, kind="mark_duplicate", slug="bellhaven-of-kettering")
    assert {d["account_id"] for d in dups} == {a["account_id"] for a in kettering} - {survivor_id}
    assert all(d["steps"][0]["fields"]["duplicate_of_account"] == survivor_id for d in dups)
    # Decided by a stated rule, not by the last-resort tie-break.
    assert all("last-resort" not in line for p in reparent + dups for line in p["evidence"])


def test_old_owner_records_are_always_the_ones_retired(proposals, accounts):
    bellhaven = by_name(accounts, "Bellhaven Senior Living (Parent Account)")["account_id"]
    by_id = {a["account_id"]: a for a in accounts}
    for dup in find(proposals, kind="mark_duplicate"):
        survivor = by_id[dup["steps"][0]["fields"]["duplicate_of_account"]]
        assert survivor["parent_id"] in ("", bellhaven)


def test_truly_identical_records_are_a_stated_tie_break(locations, accounts, contacts):
    import copy
    from sync import pipeline
    twin = copy.deepcopy(by_name(accounts, "Kettering Nursing & Rehabilitation"))
    twin["account_id"] = "001ZZZTWIN"
    accounts.append(twin)
    found, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    kettering = find(found, slug="bellhaven-of-kettering")
    assert len(kettering) == 5  # re-parent, rename, three duplicates
    assert all(p["confidence"] == "medium" and any("last-resort" in line for line in p["evidence"]) for p in kettering)


def test_bellhaven_accounts_missing_from_the_website_are_flagged_not_deleted(proposals, accounts):
    for name in ("Bellhaven Care Center of Alliance", "Bellhaven of Coldwater"):
        flag = find(proposals, kind="flag_not_on_website", account=by_name(accounts, name))[0]
        assert flag["steps"][0]["fields"] == {"status": "Needs Review"}
        assert "no longer listed on the operator website" in flag["steps"][0]["append_note"]



def test_unrelated_accounts_are_never_touched(proposals, accounts, contacts):
    untouchable = {a["account_id"] for a in accounts
                   if "Juniper Point" in a["parent_name"] or "Stonebridge" in a["parent_name"]}
    bellhaven = by_name(accounts, "Bellhaven Senior Living (Parent Account)")["account_id"]
    contact_home = {c["contact_id"]: c["account_id"] for c in contacts}
    for p in proposals:
        for step in p["steps"]:
            if step["op"] == "create":
                assert step["fields"]["parent_id"] == bellhaven
            elif step["op"] == "update_contact":
                assert contact_home[step["contact_id"]] == step["from_account_id"]
                assert not {step["from_account_id"], step["fields"]["account_id"]} & untouchable
            else:
                assert step["account_id"] not in untouchable




def test_the_same_street_text_in_another_town_is_not_a_match(locations, accounts, contacts):
    # "2000 Hospital Dr" exists in more than one town. Street text alone must never match.
    from sync import pipeline
    accounts.append({**by_name(accounts, "Bellhaven of Wooster"), "account_id": "001FAR", "name": "Riverside Care",
                     "parent_id": by_name(accounts, "Juniper Point Healthcare (Parent Account)")["account_id"],
                     "parent_name": "Juniper Point Healthcare (Parent Account)", "billing_street": "2000 Hospital Drive",
                     "billing_city": "Columbus", "billing_zip": "43215"})
    found, _ = pipeline.analyse(locations, accounts, contacts, today="2026-12-23")
    assert find(found, kind="create_account", slug="bellhaven-of-batavia")
    assert not [p for p in found if p["account_id"] == "001FAR"]
