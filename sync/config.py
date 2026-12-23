"""Settings. Everything comes from environment variables (or a local .env file)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path=ROOT / ".env"):
    """Tiny .env reader so the project has no extra dependency for this."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv()

SITE_URL = os.environ.get("BELLHAVEN_SITE_URL", "https://analyst-assessment-production.up.railway.app")
CRM_API_URL = os.environ.get("CRM_API_URL", SITE_URL + "/api/v1")
CRM_TOKEN = os.environ.get("CRM_TOKEN", "")

# The operator we are syncing. Its parent account is looked up by this name.
OPERATOR_NAME = os.environ.get("OPERATOR_NAME", "Bellhaven Senior Living")

DB_PATH = Path(os.environ.get("SYNC_DB", ROOT / "data" / "sync.db"))
REVIEWER = os.environ.get("REVIEWER", os.environ.get("USER", "reviewer"))

# Optional. If set, account ids in the review app link to the CRM browser.
# Use {id} where the account id goes, e.g. https://.../crm/accounts/{id}
CRM_BROWSER_ACCOUNT_URL = os.environ.get("CRM_BROWSER_ACCOUNT_URL", "")

# Rehearsal mode: the review app and pipeline talk to a local fake CRM seeded
# from tests/fixtures instead of the real sandbox. Nothing real is written.
REHEARSAL = os.environ.get("REHEARSAL", "") not in ("", "0", "false")
if REHEARSAL:
    DB_PATH = ROOT / "data" / "rehearsal.db"

# Safety valve for the daily run: if today's scrape finds fewer than this share
# of the locations found by the last good run, stop instead of proposing changes.
MIN_SCRAPE_RATIO = float(os.environ.get("MIN_SCRAPE_RATIO", "0.8"))
