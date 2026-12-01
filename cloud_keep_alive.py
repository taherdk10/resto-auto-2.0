import html
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request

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
GIST_ID = os.environ.get("GIST_ID")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")
ADMIN_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
BOT1_TOKEN = os.environ.get("TELEGRAM_BOT1_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN")

TARGET_URL = "https://quickcardcampus.digi-sys.net/dashboard/admin/restaurant.php?page=reservation"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/157.0.0.0 Safari/537.36"
)

MAX_RETRIES = 3
REQUEST_TIMEOUT = 20  # Seconds to wait for slow SSL handshakes


def send_telegram_alert(message, chat_id=None):
    target_chat = chat_id or ADMIN_CHAT_ID
    if not BOT1_TOKEN or not target_chat:
        return

    url = f"https://api.telegram.org/bot{BOT1_TOKEN}/sendMessage"
    payload = json.dumps({
        "chat_id": target_chat,
        "text": message,
        "parse_mode": "HTML",
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15):
            pass
    except Exception as e:
        print(f"⚠️ Failed to send Telegram alert: {e}")


def alert_admin_and_user(message, user_chat_id=None):
    """Sends a system alert to the admin and, if distinct, to the account owner."""
    if ADMIN_CHAT_ID:
        send_telegram_alert(message, ADMIN_CHAT_ID)
    if user_chat_id and str(user_chat_id) != str(ADMIN_CHAT_ID):
        send_telegram_alert(message, user_chat_id)


def fetch_sessions():
    """Fetches sessions.json via GitHub Raw CDN to bypass api.github.com 60 req/hr IP limits."""
    raw_url = f"https://gist.githubusercontent.com/raw/{GIST_ID}/sessions.json?t={int(time.time())}"
    raw_req = urllib.request.Request(
        raw_url,
        headers={
            "User-Agent": "INSAT-KeepAlive",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(raw_req, timeout=15) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception as raw_err:
        print(f"⚠️ Raw CDN fetch failed ({raw_err}).")
        if not GITHUB_TOKEN:
            raise raw_err

        # Authenticated API fallback (5,000 req/hr quota)
        api_url = f"https://api.github.com/gists/{GIST_ID}"
        api_req = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github.v3+json",
                "Authorization": f"Bearer {GITHUB_TOKEN}",
                "User-Agent": "INSAT-KeepAlive",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(api_req, timeout=15) as response:
            data = json.loads(response.read().decode("utf-8"))
            return json.loads(data["files"]["sessions.json"]["content"])


def is_session_expired(final_url, html_content):
    """Unified session-expiration check shared with reserve_all.py."""
    url_lower = final_url.lower()
    if "login" in url_lower:
        return True
    if "resto.php" in url_lower and "restaurant.php" not in url_lower:
        return True
    if 'id="pseudo"' in html_content or "id='pseudo'" in html_content:
        return True
    return False


def ping_account(name, phpsessid, user_chat_id):
    req = urllib.request.Request(
        TARGET_URL,
        headers={
            "Cookie": f"PHPSESSID={phpsessid}",
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Connection": "keep-alive",
        },
    )

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as response:
                final_url = response.geturl()
                html_content = response.read().decode("utf-8", errors="ignore")

                if is_session_expired(final_url, html_content):
                    safe_name = html.escape(str(name))
                    print(f"🚨 Session EXPIRED for {name}!")
                    alert_admin_and_user(
                        f"🚨 <b>INSAT Session Alert</b>\n"
                        f"Session EXPIRED for account: <b>{safe_name}</b>!\n"
                        f"Run <code>tokens.py</code> locally to refresh.",
                        user_chat_id,
                    )
                    return False

                print(f"✅ Ping OK for {name} (Attempt {attempt})")
                return True

        except Exception as e:
            print(f"⚠️ Attempt {attempt}/{MAX_RETRIES} failed for {name}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(3 * attempt)  # Wait 3s, then 6s before retrying
            else:
                print(f"❌ All {MAX_RETRIES} ping attempts failed for {name} due to network timeout.")
                return False


def main():
    if not GIST_ID:
        print("❌ GIST_ID environment variable is missing.")
        send_telegram_alert(
            "❌ <b>Keep-Alive Error</b>: <code>GIST_ID</code> environment variable is missing.",
            ADMIN_CHAT_ID,
        )
        sys.exit(1)

    try:
        sessions = fetch_sessions()
    except Exception as e:
        safe_err = html.escape(str(e))
        print(f"❌ Failed to fetch sessions from Gist: {e}")
        send_telegram_alert(
            f"❌ <b>Keep-Alive Gist Error</b>\nFailed to fetch sessions: <code>{safe_err}</code>",
            ADMIN_CHAT_ID,
        )
        sys.exit(1)

    if not sessions:
        print("❌ No sessions found in Gist.")
        send_telegram_alert(
            "❌ <b>Keep-Alive Error</b>: No session tokens found in Gist! Run <code>tokens.py</code>.",
            ADMIN_CHAT_ID,
        )
        sys.exit(1)

    account_items = list(sessions.items())
    for idx, (name, info) in enumerate(account_items):
        if isinstance(info, dict):
            phpsessid = info.get("phpsessid")
            chat_id = info.get("chat_id", "")
        else:
            phpsessid = info
            chat_id = ""

        if not phpsessid:
            print(f"⚠️ Skipping {name}: missing PHPSESSID.")
            continue

        ping_account(name, phpsessid, chat_id)
        if idx < len(account_items) - 1:
            time.sleep(1.5)  # Small pause between accounts so server doesn't rate-limit


if __name__ == "__main__":
    main()
