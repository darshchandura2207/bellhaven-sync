"""The safety valves that stop a bad scrape or a crash from turning into proposals."""
import pytest

from conftest import SITE, FakeSite, FakeResponse
from sync import pipeline
from sync.scraper import ScrapeError, scrape


class HalfTheDirectory(FakeSite):
    """Page 1 only, and the page itself now claims 16 communities: internally consistent, but half the site."""
    def get(self, url, **kw):
        response = super().get(url, **kw)
        if "/communities" in url and "/communities/" not in url:
            response = FakeSite.get(self, SITE + "/communities")
            response.text = response.text.replace("34 communities listed", "16 communities listed")
            response.text = response.text.replace('href="/communities?page=2"', 'href="#"')
        if url.rstrip("/") == SITE:
            response.text = response.text.replace('href="/communities/bellhaven-meadows-of-findlay"', 'href="#"')
        return response


def test_sudden_drop_in_locations_aborts_instead_of_flagging_half_the_portfolio(run_pipeline, store):
    run_pipeline()
    with pytest.raises(pipeline.RunAborted, match="partial scrape"):
        run_pipeline(site=HalfTheDirectory())
    assert store.last_run()["status"] == "aborted"
    assert not [p for p in store.proposals(("pending",)) if p["kind"] == "flag_not_on_website" and p["last_run"] == store.last_run()["id"]]
    assert len(store.proposals(("pending",))) == 31  # yesterday's queue is untouched


def test_directory_that_says_more_than_it_lists_aborts():
    class OneCardMissing(FakeSite):
        def get(self, url, **kw):
            response = super().get(url, **kw)
            response.text = response.text.replace('href="/communities/bellhaven-of-wooster"', 'href="#"')
            return response
    with pytest.raises(ScrapeError, match="directory says 34"):
        scrape(SITE, session=OneCardMissing())


def test_a_site_with_no_communities_aborts():
    class Empty(FakeSite):
        def get(self, url, **kw):
            return FakeResponse("<html><body><h1>Maintenance</h1></body></html>")
    with pytest.raises(ScrapeError, match="no communities"):
        scrape(SITE, session=Empty())


def test_pagination_ends_even_if_every_page_offers_a_next_link():
    class EndlessNext(FakeSite):
        def get(self, url, **kw):
            response = super().get(url, **kw)
            if "/communities" in url and "/communities/" not in url and "Next" not in response.text:
                page = int(url.split("page=")[1]) if "page=" in url else 1
                response.text = response.text.replace("</div>\n</div>", f'<a href="/communities?page={page + 1}">Next &rarr;</a></div>\n</div>', 1)
            return response
    site = EndlessNext()
    locations, _ = scrape(SITE, session=site)
    directory_requests = [u for u in site.requests if "/communities" in u and "/communities/" not in u]
    assert len(locations) == 35 and len(directory_requests) == 4  # stops at the first page that adds nothing


def test_links_to_other_websites_are_not_communities():
    class WithOutsideLink(FakeSite):
        def get(self, url, **kw):
            response = super().get(url, **kw)
            if url.rstrip("/") == SITE:
                response.text = response.text.replace("<footer>", '<a href="https://partner.example/communities/their-place">Partner</a><footer>')
            return response
    locations, _ = scrape(SITE, session=WithOutsideLink())
    assert len(locations) == 35


def test_a_flaky_request_is_retried(monkeypatch):
    import requests
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    class FailsOnce(FakeSite):
        failed = False

        def get(self, url, **kw):
            if url.endswith("bellhaven-of-tiffin") and not self.failed:
                self.failed = True
                raise requests.ConnectionError("reset")
            return super().get(url, **kw)
    assert len(scrape(SITE, session=FailsOnce())[0]) == 35


def test_any_crash_is_recorded_as_an_aborted_run(run_pipeline, store, crm):
    crm.list_contacts = lambda: 1 / 0
    with pytest.raises(ZeroDivisionError):
        run_pipeline()
    assert store.last_run()["status"] == "aborted" and "ZeroDivisionError" in store.last_run()["stats"]["error"]


def test_two_parent_accounts_with_the_operators_name_abort(run_pipeline, crm):
    crm.accounts.append({**next(a for a in crm.accounts if a["name"] == "Bellhaven Senior Living (Parent Account)"), "account_id": "001TWIN"})
    with pytest.raises(pipeline.RunAborted, match="exactly one parent"):
        run_pipeline()
