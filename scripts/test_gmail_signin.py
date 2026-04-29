"""
Gmail Sign-in Test — uses one account from the CSV and performs the full Google login
(email → password → 2FA) inside a fresh Multilogin profile via Patchright.

Usage:
    python3 scripts/test_gmail_signin.py                   # first CSV account, no proxy
    python3 scripts/test_gmail_signin.py --account EMAIL   # specific account
    python3 scripts/test_gmail_signin.py --proxy-country NL   # MLX built-in proxy
    python3 scripts/test_gmail_signin.py --keep-profile    # don't delete at the end

Requires the Multilogin desktop agent running on port 45001.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from app.config import settings  # noqa: E402
from app.services.multilogin_service import MultiloginServiceSync  # noqa: E402
from app.services.gmail_accounts_service import GmailAccount, load_gmail_accounts  # noqa: E402
from app.services.humanize import Humanizer  # noqa: E402
from patchright.sync_api import sync_playwright  # noqa: E402


SCREENSHOTS = PROJECT_ROOT / "screenshots"
SCREENSHOTS.mkdir(exist_ok=True)
GMAIL_CSV = PROJECT_ROOT / "uploads" / "gmail" / "accounts.csv"


def log(msg: str) -> None:
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}")


def shot(page, name: str) -> None:
    p = SCREENSHOTS / f"signin_{name}.png"
    try:
        page.screenshot(path=str(p))
        log(f"  📸 {p.name}")
    except Exception as e:
        log(f"  screenshot error: {e}")


def check_ip(page) -> None:
    try:
        page.goto("https://ipinfo.io/json", wait_until="domcontentloaded", timeout=20000)
        time.sleep(2)
        content = page.inner_text("body")
        # keep it short
        log(f"  current IP info: {content.strip()[:240]}")
    except Exception as e:
        log(f"  ipinfo failed: {e}")


def warmup(page, h: Humanizer) -> None:
    log("Warm-up browsing...")
    for url in ["https://www.google.com", "https://www.youtube.com", "https://maps.google.com"]:
        try:
            h.goto(url)
            h.scroll(random.randint(200, 400))
            h.idle(random.uniform(1.5, 2.5))
        except Exception as e:
            log(f"  warm-up {url} error: {e}")


def gmail_signin(page, h: Humanizer, account: GmailAccount) -> bool:
    log(f"Starting Gmail sign-in for {account.email}")

    # Step 1 — navigate to sign-in
    h.goto("https://accounts.google.com/signin")
    time.sleep(3)
    shot(page, "01_signin_page")

    url = page.url
    log(f"  landing URL: {url[:120]}")

    if "rejected" in url:
        log("  ❌ 'Browser or app may not be secure' — Patchright may need tweaks, or IP is flagged")
        shot(page, "01b_rejected")
        return False

    # Step 2 — email
    log("Entering email...")
    try:
        page.wait_for_selector('input[type="email"]', timeout=15000)
    except Exception:
        log("  email field not found")
        shot(page, "02_no_email_field")
        return False

    h.type('input[type="email"]', account.email)
    shot(page, "02_email_typed")
    time.sleep(0.8)

    log("Pressing Enter after email...")
    h.press_key("Enter")
    time.sleep(5)
    shot(page, "03_after_email")
    log(f"  URL: {page.url[:120]}")

    if "rejected" in page.url or "v3/signin/rejected" in page.url:
        log("  ❌ Google rejected the sign-in attempt")
        shot(page, "03b_rejected")
        return False

    if "captcha" in page.url.lower() or "recaptcha" in page.url.lower():
        log("  ❌ reCAPTCHA detected (IP/fingerprint too suspicious)")
        shot(page, "03b_captcha")
        return False

    # Step 3 — password
    log("Entering password...")
    try:
        page.wait_for_selector('input[type="password"]', timeout=15000)
    except Exception:
        log("  password field didn't appear — Google likely asked for phone/recovery verification")
        shot(page, "04_no_password_field")
        return False

    h.type('input[type="password"]', account.password)
    shot(page, "04_password_typed")
    time.sleep(0.8)

    log("Pressing Enter after password...")
    h.press_key("Enter")
    time.sleep(6)
    shot(page, "05_after_password")
    log(f"  URL: {page.url[:120]}")

    # Step 4 — maybe 2FA
    if "challenge/totp" in page.url or "2-step" in page.content().lower() or "authenticator" in page.content().lower():
        log("2FA challenge detected — generating TOTP code")
        code = account.totp_code()
        log(f"  code: {code}")
        try:
            page.wait_for_selector('input[type="tel"], input[name="totpPin"], input[type="number"]', timeout=15000)
            h.type('input[type="tel"], input[name="totpPin"], input[type="number"]', code)
            shot(page, "06_totp_typed")
            h.press_key("Enter")
            time.sleep(6)
            shot(page, "07_after_totp")
            log(f"  URL after TOTP: {page.url[:120]}")
        except Exception as e:
            log(f"  2FA input error: {e}")
            shot(page, "06b_totp_error")
            return False

    # Step 5 — verify signed in
    time.sleep(2)
    final_url = page.url
    log(f"Final URL: {final_url[:140]}")
    log(f"Title: {page.title()}")
    shot(page, "08_final_state")

    signed_in_signals = ["myaccount.google.com", "mail.google.com", "/Default", "accounts.google.com/ManageAccount"]
    if any(s in final_url for s in signed_in_signals):
        log("  ✅ SIGNED IN (URL match)")
        return True
    if "signin" not in final_url.lower():
        log("  ✅ Likely signed in (redirected off sign-in)")
        return True
    log("  ❌ Still on sign-in — login did not complete")
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default=None, help="Email to use (first in CSV if omitted)")
    parser.add_argument("--keep-profile", action="store_true")
    parser.add_argument(
        "--proxy-country",
        default=None,
        help="ISO country code for Multilogin built-in proxy (e.g. NL). "
             "If omitted, no proxy is set.",
    )
    parser.add_argument(
        "--proxy-type",
        default="multilogin_residential",
        help="Proxy type (default: multilogin_residential)",
    )
    args = parser.parse_args()

    # Pick account
    accounts = load_gmail_accounts(str(GMAIL_CSV))
    account = accounts[0]
    if args.account:
        for a in accounts:
            if a.email.lower() == args.account.lower():
                account = a
                break

    log(f"Using account: {account.email}")
    log(f"  2FA current code: {account.totp_code()}")

    mlx = MultiloginServiceSync()

    profile_id = None
    try:
        template = settings.MLX_PROXY_TEMPLATE_ID
        if template:
            log(f"Cloning template profile {template} (Dutch proxy)...")
            profile_id = mlx.clone_profile(
                source_profile_id=template,
                new_name=f"signin-{account.email.split('@')[0][:12]}-{int(time.time())}",
            )
            log(f"  profile_id: {profile_id}")
        else:
            log("WARNING: MLX_PROXY_TEMPLATE_ID not set; creating bare profile (no proxy)")
            profile_id = mlx.create_profile(
                name=f"signin-{account.email.split('@')[0][:12]}-{int(time.time())}",
            )
            log(f"  profile_id: {profile_id}")

        log("Starting profile...")
        port = mlx.start_profile(profile_id)
        log(f"  port: {port}")

        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            h = Humanizer(page)

            check_ip(page)
            warmup(page, h)
            ok = gmail_signin(page, h, account)

            if ok:
                log("🎉 Gmail sign-in succeeded")
                log("Visiting mail.google.com to confirm session...")
                try:
                    h.goto("https://mail.google.com")
                    time.sleep(5)
                    shot(page, "09_gmail_inbox")
                    log(f"  inbox URL: {page.url[:120]}")
                except Exception as e:
                    log(f"  inbox visit error: {e}")
            else:
                log("❌ Gmail sign-in did NOT complete — see screenshots")

    except Exception:
        log("ERROR:")
        log(traceback.format_exc())
        return 2
    finally:
        if profile_id:
            try:
                mlx.stop_profile(profile_id)
                log("profile stopped")
            except Exception as e:
                log(f"  stop error: {e}")
            if not args.keep_profile:
                try:
                    mlx.delete_profile(profile_id)
                    log("profile deleted")
                except Exception as e:
                    log(f"  delete error: {e}")

    print("\n" + "=" * 70)
    print(f"  Screenshots: {SCREENSHOTS}")
    if profile_id and args.keep_profile:
        print(f"  Profile kept: {profile_id}")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
