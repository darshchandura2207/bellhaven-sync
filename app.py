#!/usr/bin/env python3
"""Review app. Run:  python app.py   then open http://127.0.0.1:5050

A reviewer sees each proposal with its evidence and approves or rejects it.
Approve is the only thing in this project that writes to the CRM.
"""
import hashlib
import json
import secrets

from flask import Flask, abort, flash, redirect, render_template, request, url_for

from sync import apply as applier
from sync import config, pipeline
from sync.crm import CRMError
from sync.store import Store

app = Flask(__name__)
app.secret_key = secrets.token_hex(16)  # only signs flash messages; new on every start
store = Store(config.DB_PATH)
store.recover_interrupted()

# Every form carries this token. Without it, any web page open in the same
# browser could post to localhost and "approve" a write behind the reviewer's back.
FORM_TOKEN = secrets.token_hex(16)


LOCAL_HOSTS = ("127.0.0.1", "localhost")


@app.before_request
def only_this_apps_forms_may_post():
    if request.host.split(":")[0] not in LOCAL_HOSTS:
        abort(403)  # the app answers only as localhost, so no other site name can read its pages
    token = request.form.get("token", "").encode()
    if request.method == "POST" and not secrets.compare_digest(token, FORM_TOKEN.encode()):
        abort(403)


def seen_hash(payload):
    """What the reviewer was shown. If the card changes before they click, the approval is refused."""
    shown = {key: payload.get(key) for key in ("steps", "changes", "title")}
    return hashlib.sha1(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:16]

KIND_LABELS = {
    "chow_new_account": "Change of ownership: new account",
    "chow_link": "Change of ownership: link",
    "fix_parent": "Re-parent",
    "create_account": "New account",
    "mark_duplicate": "Duplicate",
    "fix_field": "Field fix",
    "flag_not_on_website": "Not on website",
    "move_contact": "Move contact",
    "add_note": "Add note",
}
OPEN_STATUSES = ("pending", "failed", "stale")


@app.context_processor
def shared():
    def account_url(account_id):
        template = config.CRM_BROWSER_ACCOUNT_URL
        return template.replace("{id}", account_id) if template and account_id else ""
    return {"kind_labels": KIND_LABELS, "counts": store.counts(), "rehearsal": config.REHEARSAL, "form_token": FORM_TOKEN,
            "account_url": account_url, "last_run": store.last_run(), "seen_hash": seen_hash}


@app.get("/")
def queue():
    kind = request.args.get("kind", "")
    items = store.proposals(OPEN_STATUSES)
    by_kind = {}
    for p in items:
        by_kind[p["kind"]] = by_kind.get(p["kind"], 0) + 1
    shown = [p for p in items if not kind or p["kind"] == kind]
    return render_template("queue.html", proposals=shown, by_kind=by_kind, kind=kind, total=len(items))


@app.post("/proposals/<int:proposal_id>/approve")
def approve(proposal_id):
    proposal = store.proposal(proposal_id)
    if proposal and request.form.get("seen") != seen_hash(proposal["payload"]):
        flash("This card changed after you opened it (a new run updated it). Nothing was written. Review it again.", "warn")
        return redirect(url_for("queue"))
    # Claim it first. A double-click sends two requests; only one may write,
    # because a second create could not be undone (the API has no delete).
    if not proposal or not store.claim(proposal_id, OPEN_STATUSES):
        flash("That proposal is already decided or being written.", "warn")
        return redirect(url_for("queue"))

    def audit(method, path, payload, status_code, body):
        store.audit(proposal_id, method, path, payload, status_code, body)

    try:
        result = applier.apply(pipeline.make_crm(on_write=audit), store, proposal)
    except applier.StaleProposal as exc:
        store.set_status(proposal_id, "stale", by=config.REVIEWER, note=str(exc))
        flash(f"Not written. {exc}", "warn")
    except applier.SOPViolation as exc:
        store.set_status(proposal_id, "stale", by=config.REVIEWER, note=str(exc))
        flash(f"Blocked by the billing SOP. Nothing was written. {exc}", "warn")
    except CRMError as exc:
        store.set_status(proposal_id, "failed", by=config.REVIEWER, note=str(exc))
        flash(f"The CRM write failed. Use Retry on the card once the cause is fixed. {exc}", "error")
    except Exception as exc:  # never leave a proposal stuck in 'applying'
        store.set_status(proposal_id, "failed", by=config.REVIEWER, note=f"{type(exc).__name__}: {exc}")
        flash(f"Unexpected error, the proposal is marked failed and can be retried. {type(exc).__name__}: {exc}", "error")
    else:
        store.set_status(proposal_id, "applied", by=config.REVIEWER, note=request.form.get("note", ""), result=result)
        done = "; ".join(f"{w['action']} {w['name']} ({w['account_id']})" for w in result["written"])
        flash(f"Approved and written to the CRM: {done}", "ok")
        for warning in result.get("warnings", []):
            flash(warning, "warn")
    return redirect(url_for("queue", kind=request.form.get("kind", "")))


@app.post("/proposals/<int:proposal_id>/reject")
def reject(proposal_id):
    proposal = store.proposal(proposal_id)
    if proposal and proposal["status"] in OPEN_STATUSES:
        store.set_status(proposal_id, "rejected", by=config.REVIEWER, note=request.form.get("note", ""))
        flash(f"Rejected: {proposal['title']}. It will not be proposed again.", "ok")
    return redirect(url_for("queue", kind=request.form.get("kind", "")))


@app.post("/proposals/<int:proposal_id>/reopen")
def reopen(proposal_id):
    if store.reopen(proposal_id):
        flash("Reopened. It is back in the review queue.", "ok")
    return redirect(url_for("history"))


@app.post("/run")
def run_now():
    try:
        stats = pipeline.run(store)
        queue_counts = stats["queue"]
        flash(f"Pipeline ran: {stats['scrape']['found']} locations scraped, {queue_counts['new']} new proposals, "
              f"{queue_counts['already_decided']} already decided and not re-proposed, "
              f"{queue_counts['still_pending']} still pending.", "ok")
    except Exception as exc:
        flash(f"Run aborted, nothing was proposed. {exc}", "error")
    return redirect(url_for("queue"))


@app.get("/verified")
def verified():
    run = store.last_run(status="ok")
    return render_template("verified.html", run=run, matches=(run or {}).get("stats", {}).get("verified", []))


@app.get("/history")
def history():
    decided = store.proposals(("applied", "rejected", "superseded"))
    decided.sort(key=lambda p: p["decided_at"] or "", reverse=True)
    return render_template("history.html", decided=decided, audit=store.audit_log())


if __name__ == "__main__":
    # Localhost only, one request at a time: approvals are written to the CRM in order.
    app.run(host="127.0.0.1", port=5050, debug=False, threaded=False)
