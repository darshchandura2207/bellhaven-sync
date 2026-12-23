import json
import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

# Tests must never reach the real CRM or the real review queue, even by mistake.
# These are set before anything from `sync` is imported.
os.environ["CRM_TOKEN"] = "test-token"
os.environ["CRM_API_URL"] = "http://crm.invalid/api/v1"
os.environ["SYNC_DB"] = str(Path(tempfile.mkdtemp()) / "unused.db")
os.environ.pop("REHEARSAL", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sync import pipeline  # noqa: E402
from sync.fake_crm import FakeCRM  # noqa: E402
from sync.scraper import scrape  # noqa: E402
from sync.store import Store  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
SITE = "https://site.test"
TODAY = "2026-12-23"


class FakeResponse:
    def __init__(self, text, status=200):
        self.text, self.status_code = text, status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"{self.status_code}")


class FakeSite:
    """Serves the saved copy of the Bellhaven website, including its quirk that
    any directory page past the last one returns the last page again."""

    def __init__(self, broken=()):
        self.broken = set(broken)
        self.requests = []

    def get(self, url, **_):
        self.requests.append(url)
        path = url.replace(SITE, "") or "/"
        folder = FIXTURES / "site"
        if path == "/":
            return FakeResponse((folder / "home.html").read_text())
        if path == "/about":
            return FakeResponse((folder / "about.html").read_text())
        m = re.match(r"^/communities(?:\?page=(\d+))?$", path)
        if m:
            page = min(int(m.group(1) or 1), 3)
            return FakeResponse((folder / f"communities_p{page}.html").read_text())
        slug = path.rsplit("/", 1)[-1]
        if slug in self.broken:
            return FakeResponse("<html><body><h1>Oops</h1></body></html>")
        file = folder / f"{slug}.html"
        return FakeResponse(file.read_text()) if file.exists() else FakeResponse("not found", 404)


@pytest.fixture(scope="session")
def locations():
    found, _ = scrape(SITE, session=FakeSite())
    return found


@pytest.fixture(scope="session")
def site_text():
    return scrape(SITE, session=FakeSite())[1]["site_text"]


@pytest.fixture
def accounts():
    return json.loads((FIXTURES / "accounts.json").read_text())


@pytest.fixture
def contacts():
    return json.loads((FIXTURES / "contacts.json").read_text())


@pytest.fixture
def crm(accounts, contacts):
    return FakeCRM(accounts, contacts)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "sync.db")


@pytest.fixture
def proposals(locations, accounts, contacts, site_text):
    found, _ = pipeline.analyse(locations, accounts, contacts, today=TODAY, site_text=site_text)
    return found


@pytest.fixture
def run_pipeline(store, crm, monkeypatch):
    monkeypatch.setattr("sync.config.SITE_URL", SITE)

    def _run(site=None):
        return pipeline.run(store, crm=crm, session=site or FakeSite())
    return _run


def by_name(accounts, name, parent=None):
    hits = [a for a in accounts if a["name"] == name and (parent is None or parent in a["parent_name"])]
    assert len(hits) == 1, f"{name}: {len(hits)} accounts"
    return hits[0]


def find(proposals, kind=None, account=None, slug=None):
    return [p for p in proposals
            if (kind is None or p["kind"] == kind)
            and (account is None or p["account_id"] == account["account_id"])
            and (slug is None or p["location_slug"] == slug)]
