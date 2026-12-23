import pytest

from conftest import SITE, FakeSite
from sync.scraper import ScrapeError, scrape


def test_finds_every_community_including_the_one_missing_from_the_directory():
    locations, stats = scrape(SITE, session=FakeSite())
    assert len(locations) == 35
    assert stats["directory_listed_count"] == 34 and stats["home_page_count"] == 35
    # Findlay is only linked from the home page banner.
    assert stats["not_in_directory"] == ["bellhaven-meadows-of-findlay"]


def test_pagination_stops_even_though_the_site_never_returns_an_empty_page():
    site = FakeSite()
    scrape(SITE, session=site)
    directory_requests = [u for u in site.requests if "/communities" in u and "/communities/" not in u]
    assert len(directory_requests) == 3


def test_parses_all_fields(locations):
    erie = next(l for l in locations if l.slug == "bellhaven-shores-of-erie")
    assert (erie.name, erie.street, erie.city, erie.state, erie.zip) == (
        "Bellhaven Shores of Erie", "4930 W Lake Rd", "Erie", "PA", "16505")
    assert erie.care_offerings == ["Assisted Living", "Memory Support"]
    assert erie.administrator == "Angela Quinn" and erie.phone == "(614) 792-9343"
    grove = next(l for l in locations if "grove-city" in l.slug)
    assert grove.name == "Bellhaven Rehabilitation & Nursing of Grove City"  # &amp; decoded


def test_a_page_that_cannot_be_read_stops_the_run():
    # Otherwise the missing location would look like "this facility left Bellhaven".
    with pytest.raises(ScrapeError):
        scrape(SITE, session=FakeSite(broken=["bellhaven-of-tiffin"]))
