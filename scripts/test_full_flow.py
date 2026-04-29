"""
Full Flow Test: Multilogin X + Patchright + Webhook Inbox

End-to-end test of the review automation without the database:
  1. Load a Gmail account from the CSV
  2. Create a fresh Multilogin browser profile
  3. Start the profile and connect Patchright
  4. (Optional) Read the Gmail inbox via webhook.style API
  5. Navigate to a review page (the target URL)
  6. Take screenshots at every step
  7. Stop and delete the profile

Usage:
    python3 scripts/test_full_flow.py [--target-url URL] [--account EMAIL] [--keep-profile]
"""

import argparse
import os
import random
import sys
import time
import traceback
from pathlib import Path

# Make the backend app importable
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from app.config import settings  # noqa: E402
from app.services.multilogin_service import MultiloginServiceSync  # noqa: E402
from app.services.webhook_inbox_service import WebhookInboxService  # noqa: E402
from app.services.gmail_accounts_service import (  # noqa: E402
    GmailAccount,
    load_gmail_accounts,
)

from patchright.sync_api import sync_playwright  # noqa: E402


SCREENSHOTS_DIR = PROJECT_ROOT / "screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)
GMAIL_CSV = PROJECT_ROOT / "uploads" / "gmail" / "accounts.csv"


def log(msg: str) -> None:
    from datetime import datetime
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def screenshot(page, name: str) -> None:
    path = SCREENSHOTS_DIR / f"flow_{name}.png"
    try:
        page.screenshot(path=str(path))
        log(f"  📸 {path.name}")
    except Exception as e:
        log(f"  screenshot error: {e}")


def human_type(page, selector: str, text: str) -> None:
    page.click(selector)
    time.sleep(random.uniform(0.2, 0.5))
    for ch in text:
        page.keyboard.type(ch)
        if ch == " ":
            time.sleep(random.uniform(0.10, 0.25))
        else:
            time.sleep(random.uniform(0.05, 0.18))


def pick_account(email_filter: str | None) -> GmailAccount:
    accounts = load_gmail_accounts(str(GMAIL_CSV))
    if not accounts:
        raise RuntimeError("No accounts in CSV")
    if email_filter:
        for a in accounts:
            if a.email.lower() == email_filter.lower():
                return a
        raise RuntimeError(f"Account not found: {email_filter}")
    return accounts[0]


def read_inbox(account: GmailAccount) -> dict | None:
    log(f"Reading inbox for {account.email} via webhook API")
    inbox = WebhookInboxService(account.webhook_url)
    data = inbox.fetch_inbox(refresh=True)
    mails = data.get("mails", [])
    log(f"  Found {len(mails)} emails")
    for m in mails[:5]:
        log(f"    - [{m.get('date', '')[:10]}] {m.get('subject', '')[:60]}")
    return mails[0] if mails else None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--target-url",
        default="https://httpbin.org/forms/post",
        help="URL to navigate to after profile start (default: httpbin forms demo)",
    )
    parser.add_argument("--account", default=None, help="Gmail email to use (default: first in CSV)")
    parser.add_argument("--keep-profile", action="store_true", help="Don't delete the profile at the end")
    parser.add_argument("--read-inbox", action="store_true", help="Also read the inbox via webhook API")
    args = parser.parse_args()

    print("=" * 70)
    print("  Full Flow Test: Multilogin X + Patchright + Webhook Inbox")
    print("=" * 70)

    # --- Validate config ---
    if not settings.MLX_EMAIL or not settings.MLX_PASSWORD or not settings.MLX_BROWSER_FOLDER_ID:
        log("❌ Missing MLX_EMAIL / MLX_PASSWORD / MLX_BROWSER_FOLDER_ID in .env")
        return 1

    # --- Pick account ---
    account = pick_account(args.account)
    log(f"Account: {account.email}")
    log(f"  TOTP (current): {account.totp_code()}")

    # --- Optional: read inbox ---
    if args.read_inbox:
        read_inbox(account)

    # --- Start Multilogin profile ---
    mlx = MultiloginServiceSync()
    profile_id: str | None = None

    try:
        log("Creating Multilogin profile...")
        profile_name = f"test-flow-{int(time.time())}"
        profile_id = mlx.create_profile(name=profile_name)
        log(f"  Profile: {profile_id}")

        log("Starting profile...")
        port = mlx.start_profile(profile_id, automation_type="playwright")
        log(f"  Port: {port}")

        log("Connecting Patchright via CDP...")
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            context = browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            log(f"  Connected. Current page: {page.url}")

            # --- Warm up: visit a couple of benign sites ---
            log("Warm-up browsing...")
            for url in ["https://www.google.com", "https://www.youtube.com"]:
                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=15000)
                    time.sleep(random.uniform(2, 3))
                    page.mouse.wheel(0, random.randint(150, 400))
                    time.sleep(random.uniform(1, 2))
                except Exception as e:
                    log(f"  warm-up skip {url}: {e}")
            screenshot(page, "01_warmup")

            # --- Navigate to the target URL ---
            log(f"Navigating to target: {args.target_url}")
            page.goto(args.target_url, wait_until="domcontentloaded", timeout=30000)
            time.sleep(3)
            log(f"  URL: {page.url}")
            log(f"  Title: {page.title()}")
            screenshot(page, "02_target")

            # --- Demonstrate a simple interaction (httpbin form) ---
            if "httpbin.org/forms" in args.target_url:
                log("Filling the httpbin demo form with human-like typing")
                try:
                    human_type(page, 'input[name="custname"]', "Test Customer")
                    time.sleep(0.5)
                    human_type(page, 'input[name="custtel"]', "+31612345678")
                    time.sleep(0.5)
                    human_type(page, 'input[name="custemail"]', account.email)
                    time.sleep(0.5)
                    human_type(page, 'textarea[name="comments"]', "This is a nice automated review!")
                    screenshot(page, "03_form_filled")
                    log("  Form filled")
                except Exception as form_err:
                    log(f"  Form interaction note: {form_err}")

            time.sleep(2)
            screenshot(page, "04_final")
            log("✅ Flow completed")

    except Exception as e:
        log(f"❌ ERROR: {e}")
        log(traceback.format_exc())
        return 2

    finally:
        if profile_id:
            try:
                mlx.stop_profile(profile_id)
                log("Profile stopped")
            except Exception as e:
                log(f"  stop error (ignored): {e}")
            if not args.keep_profile:
                try:
                    mlx.delete_profile(profile_id)
                    log("Profile deleted")
                except Exception as e:
                    log(f"  delete error (ignored): {e}")

    print()
    print("=" * 70)
    print(f"  Screenshots: {SCREENSHOTS_DIR}")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
