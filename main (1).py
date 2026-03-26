"""
MWC Auto-Callback System
Watches https://mwc.twomen.com/MVC/HomeV2/HomeTiles for new leads
and auto-calls them back via Dialpad API.
"""

import os
import time
import logging
import sqlite3
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

# ── Configuration (set via environment variables) ──────────────────────────────
MWC_USERNAME     = os.environ["MWC_USERNAME"]
MWC_PASSWORD     = os.environ["MWC_PASSWORD"]
DIALPAD_API_KEY  = os.environ["DIALPAD_API_KEY"]
DIALPAD_NUMBER   = os.environ["DIALPAD_NUMBER"]   # Your Dialpad caller ID, e.g. +18015550100
TWILIO_SID       = os.environ.get("TWILIO_SID")   # Optional: for SMS
TWILIO_TOKEN     = os.environ.get("TWILIO_TOKEN")
TWILIO_FROM      = os.environ.get("TWILIO_FROM")

# Round-robin rep Dialpad user IDs (add all 7+ reps)
REPS = [
    os.environ.get("REP_1_DIALPAD_ID", ""),
    os.environ.get("REP_2_DIALPAD_ID", ""),
    os.environ.get("REP_3_DIALPAD_ID", ""),
    os.environ.get("REP_4_DIALPAD_ID", ""),
    os.environ.get("REP_5_DIALPAD_ID", ""),
    os.environ.get("REP_6_DIALPAD_ID", ""),
    os.environ.get("REP_7_DIALPAD_ID", ""),
]
REPS = [r for r in REPS if r]  # Remove empty entries

TIMEZONE        = ZoneInfo("America/Denver")   # MT — change if needed
BUSINESS_DAYS   = {0, 1, 2, 3, 4, 5}          # Mon=0 … Sat=5
BUSINESS_START  = 8                             # 8 AM
BUSINESS_END    = 20                            # 8 PM — update to your closing hour
POLL_INTERVAL   = 60                            # seconds between checks
LOGIN_URL       = "https://mwc.twomen.com/MVC/Account/Login"
DASHBOARD_URL   = "https://mwc.twomen.com/MVC/HomeV2/HomeTiles"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# ── Database ────────────────────────────────────────────────────────────────────
def init_db(path="leads.db"):
    con = sqlite3.connect(path)
    con.execute("""
        CREATE TABLE IF NOT EXISTS seen_leads (
            phone TEXT PRIMARY KEY,
            first_seen TEXT,
            called_at  TEXT,
            rep_id     TEXT,
            queued     INTEGER DEFAULT 0
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS rep_pointer (
            id      INTEGER PRIMARY KEY CHECK (id = 1),
            pointer INTEGER DEFAULT 0
        )
    """)
    con.execute("INSERT OR IGNORE INTO rep_pointer (id, pointer) VALUES (1, 0)")
    con.commit()
    return con


def is_new_lead(con, phone: str) -> bool:
    row = con.execute("SELECT 1 FROM seen_leads WHERE phone=?", (phone,)).fetchone()
    return row is None


def mark_seen(con, phone: str, called: bool, rep_id: str = "", queued: bool = False):
    now = datetime.now(TIMEZONE).isoformat()
    con.execute("""
        INSERT OR IGNORE INTO seen_leads (phone, first_seen, called_at, rep_id, queued)
        VALUES (?, ?, ?, ?, ?)
    """, (phone, now, now if called else None, rep_id, 1 if queued else 0))
    con.commit()


def next_rep(con) -> str:
    row = con.execute("SELECT pointer FROM rep_pointer WHERE id=1").fetchone()
    idx = row[0] % len(REPS)
    next_idx = (idx + 1) % len(REPS)
    con.execute("UPDATE rep_pointer SET pointer=? WHERE id=1", (next_idx,))
    con.commit()
    return REPS[idx]


def get_queued_leads(con):
    return con.execute(
        "SELECT phone FROM seen_leads WHERE queued=1 AND called_at IS NULL"
    ).fetchall()


def mark_called(con, phone: str, rep_id: str):
    now = datetime.now(TIMEZONE).isoformat()
    con.execute(
        "UPDATE seen_leads SET called_at=?, rep_id=?, queued=0 WHERE phone=?",
        (now, rep_id, phone)
    )
    con.commit()


# ── Business Hours ──────────────────────────────────────────────────────────────
def is_business_hours() -> bool:
    now = datetime.now(TIMEZONE)
    return now.weekday() in BUSINESS_DAYS and BUSINESS_START <= now.hour < BUSINESS_END


# ── Dialpad API ─────────────────────────────────────────────────────────────────
def dialpad_call(to_phone: str, rep_id: str) -> bool:
    """Initiate an outbound call via Dialpad API connecting rep → lead."""
    url = "https://dialpad.com/api/v2/call"
    headers = {
        "Authorization": f"Bearer {DIALPAD_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "phone_number": to_phone,
        "caller_id":    DIALPAD_NUMBER,
        "target": {
            "type": "user",
            "id":   rep_id,
        },
    }
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=10)
        resp.raise_for_status()
        log.info(f"📞  Dialpad call initiated → {to_phone} via rep {rep_id}")
        return True
    except requests.RequestException as e:
        log.error(f"Dialpad API error: {e}")
        return False


def send_sms(to_phone: str, body: str):
    """Send SMS via Twilio (optional). Skipped if creds not set."""
    if not (TWILIO_SID and TWILIO_TOKEN and TWILIO_FROM):
        return
    try:
        from twilio.rest import Client
        client = Client(TWILIO_SID, TWILIO_TOKEN)
        client.messages.create(to=to_phone, from_=TWILIO_FROM, body=body)
        log.info(f"💬  SMS sent → {to_phone}")
    except Exception as e:
        log.error(f"SMS error: {e}")


# ── Browser Scraper ─────────────────────────────────────────────────────────────
class MWCScraper:
    def __init__(self):
        self._pw   = None
        self._browser = None
        self._page    = None

    def start(self):
        self._pw      = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._page    = self._browser.new_page()
        self._login()

    def _login(self):
        log.info("🔐  Logging into Movers Who Care…")
        self._page.goto(LOGIN_URL, wait_until="networkidle")
        self._page.fill('input[name="UserName"], input[type="text"]',  MWC_USERNAME)
        self._page.fill('input[name="Password"], input[type="password"]', MWC_PASSWORD)
        self._page.click('input[type="submit"], button[type="submit"]')
        self._page.wait_for_url("**/HomeTiles**", timeout=15_000)
        log.info("✅  Logged in successfully")

    def get_queue_counts(self) -> dict:
        """
        Returns {"online_leads": N, "quick_estimates": N}
        Refreshes the page each call.
        """
        try:
            self._page.goto(DASHBOARD_URL, wait_until="networkidle", timeout=20_000)
        except PlaywrightTimeout:
            log.warning("Page load timeout — retrying login")
            self._login()
            self._page.goto(DASHBOARD_URL, wait_until="networkidle", timeout=20_000)

        counts = {"online_leads": 0, "quick_estimates": 0}

        # --- Online Lead Queue ---
        # Searches for a tile/badge containing "online lead" text and reads its number
        try:
            online_el = self._page.locator(
                "text=/online lead/i"
            ).first
            tile = online_el.locator("..").locator("..")   # walk up to tile container
            badge_text = tile.inner_text()
            for token in badge_text.split():
                if token.isdigit():
                    counts["online_leads"] = int(token)
                    break
        except Exception:
            pass

        # --- Quick Estimates Queue ---
        try:
            qe_el = self._page.locator(
                "text=/quick estimate/i"
            ).first
            tile = qe_el.locator("..").locator("..")
            badge_text = tile.inner_text()
            for token in badge_text.split():
                if token.isdigit():
                    counts["quick_estimates"] = int(token)
                    break
        except Exception:
            pass

        log.info(f"📊  Queue counts — Online leads: {counts['online_leads']}  "
                 f"Quick estimates: {counts['quick_estimates']}")
        return counts

    def get_lead_phones(self, queue: str) -> list[str]:
        """
        Clicks into the given queue tile and scrapes phone numbers.
        queue: "online_leads" or "quick_estimates"
        Returns list of E.164-formatted phone strings.
        """
        phones = []
        try:
            keyword = "online lead" if queue == "online_leads" else "quick estimate"
            tile = self._page.locator(f"text=/{keyword}/i").first.locator("..").locator("..")
            tile.click()
            self._page.wait_for_load_state("networkidle", timeout=10_000)

            # Grab all phone-number-looking text on the resulting page
            content = self._page.content()
            import re
            raw = re.findall(r"\(?\d{3}\)?[\s.\-]?\d{3}[\s.\-]?\d{4}", content)
            for r in raw:
                digits = re.sub(r"\D", "", r)
                if len(digits) == 10:
                    phones.append(f"+1{digits}")
                elif len(digits) == 11 and digits.startswith("1"):
                    phones.append(f"+{digits}")
        except Exception as e:
            log.error(f"Error scraping {queue}: {e}")
        finally:
            self._page.go_back()
            self._page.wait_for_load_state("networkidle", timeout=10_000)

        return list(set(phones))   # dedupe

    def stop(self):
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()


# ── Main Loop ───────────────────────────────────────────────────────────────────
def process_lead(con, phone: str):
    rep_id = next_rep(con)
    success = dialpad_call(phone, rep_id)
    if success:
        mark_called(con, phone, rep_id)
        send_sms(phone, "Hi! This is Two Men and a Truck. We're calling you right now about your moving quote. Talk soon!")
    else:
        log.error(f"Call failed for {phone} — will retry next cycle")


def main():
    con     = init_db()
    scraper = MWCScraper()

    try:
        scraper.start()
        log.info("🚀  Auto-callback watcher started")

        while True:
            if not is_business_hours():
                log.info("🌙  Outside business hours — sleeping 5 min")
                time.sleep(300)
                continue

            # Process any leads that came in after hours and were queued
            for (phone,) in get_queued_leads(con):
                log.info(f"⏰  Processing queued after-hours lead: {phone}")
                process_lead(con, phone)
                time.sleep(5)

            # Check live queues
            counts = scraper.get_queue_counts()
            for queue in ("online_leads", "quick_estimates"):
                if counts[queue] > 0:
                    phones = scraper.get_lead_phones(queue)
                    for phone in phones:
                        if is_new_lead(con, phone):
                            log.info(f"🆕  New lead detected: {phone}")
                            mark_seen(con, phone, called=False)
                            process_lead(con, phone)
                            time.sleep(3)  # small gap between calls

            time.sleep(POLL_INTERVAL)

    except KeyboardInterrupt:
        log.info("Shutting down…")
    finally:
        scraper.stop()
        con.close()


if __name__ == "__main__":
    main()
