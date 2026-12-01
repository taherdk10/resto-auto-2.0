import html
import json
import os
import socket
import sys
import time
import urllib.request
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

# ==========================================
# FORCE IPv4 TO PREVENT [Errno 101] ERRORS
# ==========================================
_old_getaddrinfo = socket.getaddrinfo


def _ipv4_getaddrinfo(*args, **kwargs):
    responses = _old_getaddrinfo(*args, **kwargs)
    ipv4_responses = [r for r in responses if r[0] == socket.AF_INET]
    return ipv4_responses or responses


socket.getaddrinfo = _ipv4_getaddrinfo

# ==========================================
# CONFIGURATION
# ==========================================
TARGET_URL = "https://quickcardcampus.digi-sys.net/dashboard/admin/restaurant.php?page=reservation"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/157.0.0.0 Safari/537.36"
)

GIST_ID = os.environ.get("GIST_ID")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
ADMIN_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

# Dual Bot Tokens (Falls back to TELEGRAM_BOT_TOKEN if single bot is used)
BOT1_TOKEN = os.environ.get("TELEGRAM_BOT1_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")  # System & Session Alerts
BOT2_TOKEN = os.environ.get("TELEGRAM_BOT2_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")  # Reservation Successes


def send_telegram(bot_token, message, target_chat_id):
    if not bot_token or not target_chat_id:
        return

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    payload = json.dumps({
        "chat_id": target_chat_id,
        "text": message,
        "parse_mode": "HTML",
    }).encode("utf-8")

    try:
        req = urllib.request.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception as e:
        print(f"⚠️ Failed to send Telegram alert: {e}")


def send_system_alert(message, target_chat_id):
    """Routes warnings, errors, and expired token alerts through Bot 1."""
    send_telegram(BOT1_TOKEN, message, target_chat_id)


def send_success_alert(message, target_chat_id):
    """Routes successful meal booking confirmations through Bot 2."""
    send_telegram(BOT2_TOKEN, message, target_chat_id)


def alert_admin_and_user(message, user_chat_id=None):
    """Sends a system alert to the admin and, if distinct, to the account owner."""
    if ADMIN_CHAT_ID:
        send_system_alert(message, ADMIN_CHAT_ID)
    if user_chat_id and str(user_chat_id) != str(ADMIN_CHAT_ID):
        send_system_alert(message, user_chat_id)


def fetch_tokens():
    """Fetches sessions.json via GitHub Raw CDN to bypass api.github.com 60 req/hr IP limits."""
    if not GIST_ID:
        print("❌ Missing GIST_ID environment variable.")
        return {}

    raw_url = f"https://gist.githubusercontent.com/raw/{GIST_ID}/sessions.json?t={int(time.time())}"
    try:
        req = urllib.request.Request(
            raw_url,
            headers={
                "User-Agent": "INSAT-Bot",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as raw_err:
        print(f"⚠️ Error fetching tokens from Gist Raw CDN: {raw_err}")
        if not GITHUB_TOKEN:
            return {}

    # Authenticated API fallback (5,000 req/hr quota)
    api_url = f"https://api.github.com/gists/{GIST_ID}"
    try:
        req = urllib.request.Request(
            api_url,
            headers={
                "User-Agent": "INSAT-Bot",
                "Accept": "application/vnd.github.v3+json",
                "Authorization": f"Bearer {GITHUB_TOKEN}",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return json.loads(data["files"]["sessions.json"]["content"])
    except Exception as api_err:
        print(f"⚠️ Error fetching tokens from Gist API fallback: {api_err}")
        return {}


def is_session_expired(page_url, html_content):
    """Unified session-expiration check shared with cloud_keep_alive.py."""
    url_lower = page_url.lower()
    if "login" in url_lower:
        return True
    if "resto.php" in url_lower and "restaurant.php" not in url_lower:
        return True
    if 'id="pseudo"' in html_content or "id='pseudo'" in html_content:
        return True
    return False


def reserve_for_account(page, account_name, user_chat_id):
    safe_name = html.escape(str(account_name))
    print(f"\n📌 Processing: {account_name}")

    # Retry mechanism for page navigation
    max_retries = 3
    for attempt in range(1, max_retries + 1):
        try:
            page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)
            break
        except Exception as e:
            if attempt == max_retries:
                raise e
            print(f"⏳ Attempt {attempt}/{max_retries} failed for {account_name}. Retrying in 5s...")
            time.sleep(5)

    page.wait_for_timeout(3000)

    if is_session_expired(page.url, page.content()):
        err_msg = (
            f"🚨 <b>INSAT Reservation Alert</b>\n"
            f"Session EXPIRED for <b>{safe_name}</b>! Run <code>tokens.py</code> locally to refresh."
        )
        print(f"❌ Session EXPIRED for {account_name}!")
        alert_admin_and_user(err_msg, user_chat_id)
        return False

    checkboxes = page.query_selector_all("input[type='checkbox']")
    if not checkboxes:
        print(f"⚠️ No meal checkboxes found for {account_name}.")
        return True

    selected_count = 0
    for cb in checkboxes:
        if cb.is_visible() and cb.is_enabled() and not cb.is_checked():
            cb.check()
            selected_count += 1

    if selected_count == 0:
        print(f"ℹ️ All available meals were already booked for {account_name}.")
        return True

    submit_btn = page.query_selector(
        "button[type='submit'], input[type='submit'], button:has-text('Enregistrer'), button:has-text('Valider')"
    )
    if not submit_btn:
        warn_msg = (
            f"⚠️ <b>Reservation Warning</b>\n"
            f"Checked <b>{selected_count}</b> meal(s) for <b>{safe_name}</b>, "
            f"but no submit button was found. Site markup may have changed."
        )
        print(f"❌ Submit button not found for {account_name}!")
        send_system_alert(warn_msg, ADMIN_CHAT_ID)
        return False

    submit_btn.wait_for_element_state("visible", timeout=10000)
    submit_btn.wait_for_element_state("enabled", timeout=10000)

    try:
        with page.expect_navigation(wait_until="networkidle", timeout=15000):
            submit_btn.click(timeout=10000)
    except PlaywrightTimeoutError as nav_err:
        if "click" in str(nav_err).lower():
            raise
        # Fallback if page updates via AJAX without a full redirect
        page.wait_for_timeout(3000)

    # Confirm the submit action did not bounce to the login page
    if is_session_expired(page.url, page.content()):
        err_msg = (
            f"🚨 <b>INSAT Reservation Alert</b>\n"
            f"Session EXPIRED during booking submission for <b>{safe_name}</b>! "
            f"Run <code>tokens.py</code> locally to refresh."
        )
        print(f"❌ Session EXPIRED during submission for {account_name}!")
        alert_admin_and_user(err_msg, user_chat_id)
        return False

    success_msg = (
        f"✅ <b>Meals Booked!</b>\n"
        f"Reserved <b>{selected_count}</b> new meal(s) for <b>{safe_name}</b>!"
    )
    print(f"🎉 Reserved {selected_count} new meal(s) for {account_name}!")

    # Sent via Bot 2 (Reservation Successes)
    recipient = user_chat_id if user_chat_id else ADMIN_CHAT_ID
    send_success_alert(success_msg, recipient)
    return True


def run_reserve_all():
    tokens = fetch_tokens()
    if not tokens:
        send_system_alert(
            "❌ Missing session tokens in Gist! Please run <code>tokens.py</code>.",
            ADMIN_CHAT_ID,
        )
        sys.exit(1)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            account_list = list(tokens.items())
            for idx, (name, data) in enumerate(account_list):
                if isinstance(data, dict):
                    phpsessid = data.get("phpsessid")
                    user_chat_id = data.get("chat_id", "")
                else:
                    phpsessid = data
                    user_chat_id = ""

                if not phpsessid:
                    print(f"⚠️ Skipping {name}: missing PHPSESSID.")
                    continue

                context = browser.new_context(user_agent=USER_AGENT)
                context.add_cookies([{
                    "name": "PHPSESSID",
                    "value": phpsessid,
                    "domain": "quickcardcampus.digi-sys.net",
                    "path": "/",
                }])

                page = context.new_page()
                try:
                    reserve_for_account(page, name, user_chat_id)
                except Exception as e:
                    err_str = str(e)
                    safe_name = html.escape(str(name))
                    if "ERR_TIMEDOUT" in err_str or "Timeout" in err_str:
                        clean_err = f"🌐 <b>Server Timeout</b>: DIGISYS server failed to respond for <b>{safe_name}</b>."
                    else:
                        first_line = err_str.splitlines()[0] if err_str else "Unknown Error"
                        safe_err = html.escape(first_line)
                        clean_err = f"⚠️ <b>Script Error ({safe_name})</b>: <code>{safe_err}</code>"

                    print(f"❌ Error for {name}: {err_str.splitlines()[0] if err_str else err_str}")
                    send_system_alert(clean_err, ADMIN_CHAT_ID)
                finally:
                    context.close()

                # Throttle requests by sleeping 3 seconds between accounts
                if idx < len(account_list) - 1:
                    time.sleep(3)
        finally:
            browser.close()


if __name__ == "__main__":
    run_reserve_all()
