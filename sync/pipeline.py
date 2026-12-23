"""The daily run: scrape -> read CRM -> match -> save proposals.

This step only READS the CRM. Writes happen later, one at a time, when a
reviewer approves a proposal in the review app.
"""
import re
from datetime import date

from . import config, matcher, proposals as proposal_builder
from .crm import CRM, CRMError
from .scraper import scrape, ScrapeError


class RunAborted(Exception):
    pass


def make_crm(on_write=None):
    if config.REHEARSAL:
        from .fake_crm import FakeCRM
        return FakeCRM(path=config.ROOT / "data" / "rehearsal_crm.json", on_write=on_write)
    return CRM(config.CRM_API_URL, config.CRM_TOKEN, on_write=on_write)


def find_operator(accounts, operator_name):
    wanted = operator_name.lower()
    parents = [a for a in accounts
               if a["name"].lower().replace("(parent account)", "").strip() == wanted and not a["parent_id"]]
    if len(parents) != 1:
        raise RunAborted(f"expected exactly one parent account named '{operator_name}', found {len(parents)}")
    return parents[0]


# Words that end a parent company's distinctive name ("Cedar Trail Communities" -> "Cedar Trail").
COMPANY_SUFFIXES = {"communities", "group", "healthcare", "health", "partners", "eldercare", "care", "senior", "living"}


def predecessor_parents(accounts, operator, site_text):
    """Parent companies in the CRM that the operator's own website mentions by name.

    Bellhaven's About page says which operators' communities joined it. That
    tells us which "wrong parent" records are expected leftovers of a known deal.
    """
    text = " ".join((site_text or "").lower().split())
    found = set()
    for account in accounts:
        if not account["name"].endswith("(Parent Account)") or account["account_id"] == operator["account_id"]:
            continue
        name = proposal_builder.clean_parent(account["name"])
        core = []
        for word in name.lower().split():
            if word in COMPANY_SUFFIXES and core:
                break
            core.append(word)
        if core and re.search(r"\b" + re.escape(" ".join(core)) + r"\b", text):
            found.add(name)
    return found


def analyse(locations, accounts, contacts, operator_name=config.OPERATOR_NAME, today=None, site_text=""):
    """Pure function: same inputs, same proposals. This is what the tests call."""
    operator = find_operator(accounts, operator_name)
    result = matcher.match_all(locations, accounts, contacts, operator["account_id"])
    return proposal_builder.build(result, operator, today or date.today().isoformat(), contacts=contacts,
                                  predecessors=predecessor_parents(accounts, operator, site_text))


def run(store, crm=None, session=None, dry_run=False):
    run_id = None if dry_run else store.start_run()
    stats = {}
    try:
        locations, scrape_stats = scrape(config.SITE_URL, session=session)
        stats["scrape"] = scrape_stats

        # Safety valve: a sudden drop in locations is far more likely to be a
        # broken scrape than Bellhaven selling a fifth of its portfolio overnight.
        previous = store.last_run(status="ok")
        if previous:
            before = previous["stats"].get("scrape", {}).get("found", 0)
            if before and len(locations) < before * config.MIN_SCRAPE_RATIO:
                raise RunAborted(f"scrape found {len(locations)} locations, last good run found {before}. "
                                 "Refusing to propose changes from what looks like a partial scrape.")

        crm = crm or make_crm()
        accounts, contacts = crm.list_accounts(), crm.list_contacts()
        new_proposals, verified = analyse(locations, accounts, contacts, site_text=scrape_stats.pop("site_text", ""))

        stats.update({
            "crm_accounts": len(accounts), "crm_contacts": len(contacts),
            "verified": verified, "verified_count": len(verified),
            "findings": len(new_proposals),
            "findings_by_kind": _count_by(new_proposals, "kind"),
        })
        if dry_run:
            stats["proposals"] = new_proposals
            return stats
        stats["queue"] = store.save_proposals(run_id, new_proposals)
        store.finish_run(run_id, "ok", stats)
        return stats
    except Exception as exc:  # whatever went wrong, the run is recorded as aborted, never left "running"
        stats["error"] = f"{type(exc).__name__}: {exc}"
        if run_id:
            store.finish_run(run_id, "aborted", stats)
        raise


def _count_by(items, key):
    counts = {}
    for item in items:
        counts[item[key]] = counts.get(item[key], 0) + 1
    return counts


def summary_text(stats):
    scrape_stats = stats.get("scrape", {})
    lines = [
        f"Website locations scraped : {scrape_stats.get('found')} "
        f"(directory lists {scrape_stats.get('directory_listed_count')}, home page says {scrape_stats.get('home_page_count')})",
    ]
    if scrape_stats.get("not_in_directory"):
        lines.append(f"  live but not in directory: {', '.join(scrape_stats['not_in_directory'])}")
    for warning in scrape_stats.get("warnings", []):
        lines.append(f"  warning: {warning}")
    lines += [
        f"CRM accounts read         : {stats.get('crm_accounts')}",
        f"Locations whose CRM account is already correct: {stats.get('verified_count')}",
        f"Findings this run         : {stats.get('findings')}  {stats.get('findings_by_kind', {})}",
    ]
    queue = stats.get("queue")
    if queue:
        lines.append(f"Review queue              : {queue['new']} new, {queue['still_pending']} still pending, "
                     f"{queue['already_decided']} already decided (not re-proposed), "
                     f"{queue['reopened']} reopened, {queue['superseded']} withdrawn")
    return "\n".join(lines)
