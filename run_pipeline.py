#!/usr/bin/env python3
"""Daily entry point.

    python run_pipeline.py            scrape, match, queue new proposals
    python run_pipeline.py --dry-run  print what it would propose, save nothing

    REHEARSAL=1 python run_pipeline.py        same, against a local fake CRM
    python run_pipeline.py --reset-rehearsal  wipe the fake CRM and its queue

Never writes to the CRM. Exit code is non-zero if the run was aborted, so cron
or GitHub Actions can alert on it.
"""
import argparse
import os
import sys

from sync import config, pipeline
from sync.store import Store


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dry-run", action="store_true", help="print findings, do not save them")
    parser.add_argument("--reset-rehearsal", action="store_true", help="wipe the rehearsal CRM copy and its queue")
    args = parser.parse_args()

    if args.reset_rehearsal:
        for name in ("rehearsal.db", "rehearsal_crm.json"):
            (config.ROOT / "data" / name).unlink(missing_ok=True)
        print("Rehearsal data wiped. The real queue and the real CRM were not touched.")
        return 0

    store = Store(config.DB_PATH)
    try:
        stats = pipeline.run(store, dry_run=args.dry_run)
    except Exception as exc:  # the run already recorded itself as aborted
        print(f"RUN ABORTED: {exc}", file=sys.stderr)
        return 1

    text = pipeline.summary_text(stats)
    print(("REHEARSAL (fake CRM)\n" if config.REHEARSAL else "") + text)
    if args.dry_run:
        for p in stats["proposals"]:
            print(f"\n[{p['kind']}] ({p['confidence']}) {p['title']}\n    {p['summary']}")
    else:
        pending = store.counts().get("pending", 0)
        print(f"\n{pending} proposal(s) waiting for review. Start the review app: python app.py")

    # In GitHub Actions, put the same summary on the run page.
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write("### Bellhaven sync\n```\n" + text + "\n```\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
