"""Scrape every Bellhaven community from the public website.

Discovery is link-based, not just "walk the directory pages":
- the directory is paginated, and asking for a page past the end returns the
  last page again, so we stop when a page adds nothing new;
- a location can be live on the site without being in the directory (a newly
  added community was only linked from the home page banner), so we also
  collect community links from the home and about pages.
"""
import re
import time
from dataclasses import dataclass, asdict, field
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

DETAIL_LINK = re.compile(r"^/communities/([a-z0-9][a-z0-9-]*)/?$")
MAX_DIRECTORY_PAGES = 50


class ScrapeError(Exception):
    """The scrape is not trustworthy. The run must stop."""


@dataclass
class Location:
    slug: str
    url: str
    name: str
    street: str
    city: str
    state: str
    zip: str
    care_offerings: list = field(default_factory=list)
    administrator: str = ""
    phone: str = ""

    def to_dict(self):
        return asdict(self)


def _get(session, url, tries=3):
    for attempt in range(tries):
        try:
            response = session.get(url, timeout=30, headers={"User-Agent": "bellhaven-sync/1.0"})
            response.raise_for_status()
            return response.text
        except requests.RequestException:
            if attempt == tries - 1:
                raise  # one flaky request should not cost the day's run; three in a row should
            time.sleep(2 * (attempt + 1))


def _detail_slugs(html, site_host=""):
    soup = BeautifulSoup(html, "html.parser")
    slugs = []
    for a in soup.find_all("a", href=True):
        link = urlparse(a["href"])
        if link.netloc and site_host and link.netloc != site_host:
            continue  # a link to some other website is not one of this operator's communities
        m = DETAIL_LINK.match(link.path)
        if m and m.group(1) not in slugs:
            slugs.append(m.group(1))
    return slugs


def _next_page(html, current_url):
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.select(".pager a[href]"):
        if "next" in a.get_text().lower():
            return urljoin(current_url, a["href"])
    return None


def parse_detail(html, slug, url):
    """Turn one community page into a Location. Raises ValueError if it can't."""
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if not h1:
        raise ValueError("no <h1> name")
    fields = {}
    for dt in soup.select("dl.detail dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            fields[dt.get_text(strip=True).lower()] = dd
    if "address" not in fields:
        raise ValueError("no address block")

    lines = [s.strip() for s in fields["address"].get_text("\n").split("\n") if s.strip()]
    m = re.match(r"^(.*?),\s*([A-Z]{2})\s+(\d{5})(?:-\d{4})?$", lines[-1]) if len(lines) >= 2 else None
    if not m:
        raise ValueError(f"cannot read address {lines!r}")

    care = fields.get("care offerings")
    offerings = [b.get_text(strip=True) for b in care.select(".badge")] if care else []

    def text(key):
        return fields[key].get_text(" ", strip=True) if key in fields else ""

    return Location(
        slug=slug, url=url, name=h1.get_text(" ", strip=True),
        street=" ".join(lines[:-1]), city=m.group(1).strip(), state=m.group(2), zip=m.group(3),
        care_offerings=offerings, administrator=text("administrator"), phone=text("phone"),
    )


def scrape(site_url, session=None):
    """Return (locations, stats). Raises ScrapeError if the result can't be trusted."""
    session = session or requests.Session()
    site_url = site_url.rstrip("/")
    slugs, in_directory = [], set()
    warnings = []

    def collect(html, from_directory=False):
        for slug in _detail_slugs(html, urlparse(site_url).netloc):
            if slug not in slugs:
                slugs.append(slug)
            if from_directory:
                in_directory.add(slug)

    # 1. Directory, following "Next" until a page adds nothing new.
    url, pages, listed_count = site_url + "/communities", 0, None
    seen_urls = set()
    while url and url not in seen_urls and pages < MAX_DIRECTORY_PAGES:
        seen_urls.add(url)
        html = _get(session, url)
        pages += 1
        before = len(slugs)
        collect(html, from_directory=True)
        m = re.search(r"(\d+)\s+communities listed", html)
        if m:
            listed_count = int(m.group(1))
        if len(slugs) == before and pages > 1:
            break
        url = _next_page(html, url)

    # 2. Other pages that link to communities. Their text is kept too: the About
    #    page names the operators Bellhaven acquired, which is evidence for the matcher.
    home_html = _get(session, site_url + "/")
    collect(home_html)
    about_html = ""
    try:
        about_html = _get(session, site_url + "/about")
        collect(about_html)
    except requests.RequestException as exc:
        warnings.append(f"about page not read: {exc}")
    site_text = " ".join(BeautifulSoup(html, "html.parser").get_text(" ", strip=True) for html in (home_html, about_html) if html)
    m = re.search(r"serve\s+(\d+)\s+communities", home_html)
    home_count = int(m.group(1)) if m else None

    # 3. Each community page.
    locations = []
    for slug in slugs:
        page_url = f"{site_url}/communities/{slug}"
        try:
            locations.append(parse_detail(_get(session, page_url), slug, page_url))
        except (requests.RequestException, ValueError) as exc:
            warnings.append(f"{slug}: {exc}")

    stats = {
        "directory_pages": pages,
        "directory_listed_count": listed_count,
        "home_page_count": home_count,
        "found": len(locations),
        "not_in_directory": [s for s in slugs if s not in in_directory],
        "site_text": site_text,
        "warnings": warnings,
    }

    # 4. Refuse to continue on a scrape we cannot trust. A half-read website
    #    would otherwise look like "these facilities left Bellhaven".
    if not locations:
        raise ScrapeError("no communities found on the website")
    if len(locations) < len(slugs):
        raise ScrapeError(f"{len(slugs) - len(locations)} community pages could not be read: {warnings}")
    if listed_count and len(in_directory) < listed_count:
        raise ScrapeError(f"directory says {listed_count} communities but only {len(in_directory)} were found")
    if home_count and len(locations) != home_count:
        warnings.append(f"home page says {home_count} communities, scraper found {len(locations)}")
    return locations, stats
