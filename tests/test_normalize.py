from sync import normalize as nz


def test_street_spellings_compare_equal():
    assert nz.norm_street("4850 Northwest Sylvania Avenue") == nz.norm_street("4850 NW Sylvania Ave")
    assert nz.norm_street("199 Barks Road West") == nz.norm_street("199 Barks Rd W")
    assert nz.norm_street("3313 Wilmington Pk") == nz.norm_street("3313 Wilmington Pike")
    assert nz.norm_street("45 St Lawrence Dr") == nz.norm_street("45 St. Lawrence Drive")
    assert nz.norm_street("118 Union Square Dr") != nz.norm_street("240 Market St")


def test_names():
    assert nz.name_similarity("Bellhaven Healthcare Centre of Ashland", "Bellhaven Health Care Center of Ashland") == 1.0
    assert nz.name_similarity("The Arbors at Bellhaven - Dayton", "Arbors at Bellhaven Dayton") == 1.0
    assert nz.name_similarity("Bellhaven of Chagrin Falls", "Riverbend Manor Care Center") < 0.5


def test_zip_typo_and_po_box():
    assert nz.zip_looks_like_typo("45662", "45626")
    assert not nz.zip_looks_like_typo("45662", "44870")
    assert nz.is_po_box("PO Box 517") and nz.is_po_box("P.O. Box 9") and not nz.is_po_box("12 Box Elder Rd")
