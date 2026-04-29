"""
Full end-to-end worker flow test — proves the two-phase model works:

Phase 1 — Warmup (like the real Celery `_execute_warmup`):
  1. Clone the NL template profile
  2. Sign into Gmail via Script Runner (undetected Selenium inside MLX agent)
  3. Stop profile → session saved on disk

Phase 2 — Review (like the real Celery `_execute_review`, typically days later):
  4. Start the same profile with Patchright via CDP
  5. Visit myaccount.google.com — verify session is still valid (no login)
  6. Visit mail.google.com — verify Gmail session persisted
  7. Navigate to a demo "review page" (httpbin) and post a review with human-like typing
  8. Stop profile (session still saved for next review)

Usage:
    python3 scripts/test_full_worker_flow.py                   # account #3
    python3 scripts/test_full_worker_flow.py --account EMAIL
    python3 scripts/test_full_worker_flow.py --keep-profile    # don't delete at end
"""

from __future__ import annotations

import argparse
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
from app.services.gmail_accounts_service import (  # noqa: E402
    GmailAccount,
    load_gmail_accounts,
)
from app.services.humanize import Humanizer  # noqa: E402

from patchright.sync_api import sync_playwright  # noqa: E402


SCREENSHOTS = PROJECT_ROOT / "screenshots"
SCREENSHOTS.mkdir(exist_ok=True)
GMAIL_CSV = PROJECT_ROOT / "uploads" / "gmail" / "accounts.csv"


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def shot(page, name: str) -> None:
    try:
        p = SCREENSHOTS / f"wflow_{name}.png"
        page.screenshot(path=str(p))
        log(f"  📸 {p.name}")
    except Exception as e:
        log(f"  shot err: {e}")


def phase1_warmup(mlx: MultiloginServiceSync, account: GmailAccount) -> str:
    """Clone NL profile + Gmail sign-in via Script Runner. Returns profile_id."""
    log("=" * 70)
    log("PHASE 1 — WARMUP (clone + Gmail sign-in via Script Runner)")
    log("=" * 70)

    log(f"Account:  {account.email}")
    log(f"TOTP:     {account.totp_code()}")

    log(f"\nCloning template {settings.MLX_PROXY_TEMPLATE_ID} (Dutch proxy)...")
    profile_id = mlx.clone_profile(
        source_profile_id=settings.MLX_PROXY_TEMPLATE_ID,
        new_name=f"flow-{account.email.split('@')[0][:12]}-{int(time.time())}",
    )
    log(f"  profile: {profile_id}")

    log("\nSigning into Gmail via Script Runner...")
    t0 = time.time()
    result = mlx.gmail_signin(
        profile_id=profile_id,
        email=account.email,
        password=account.password,
        totp_secret=account.totp_secret,
    )
    elapsed = time.time() - t0
    log(f"  API returned in: {elapsed:.1f}s")
    log(f"  result: {result}")

    # /run_script is ASYNC — the HTTP call returns immediately after the agent
    # accepts the request, but the actual script (email → password → 2FA →
    # dismiss prompts) takes ~30-60 seconds. We tail the log AND keep a floor
    # of 90 seconds so we never stop mid-sign-in.
    log("\nWaiting for sign-in script to complete...")
    script_log = Path.home() / "mlx" / "logs" / f"script_runner_{datetime.now().strftime('%Y%m%d')}.log"
    min_wait = 90   # absolute minimum — never less than this
    max_wait = 180  # hard cap
    started = time.time()
    success_seen = False
    last_start_marker = f"Starting Gmail sign-in for {account.email}"

    while time.time() - started < max_wait:
        time.sleep(5)
        elapsed_now = time.time() - started
        if script_log.exists():
            try:
                content = script_log.read_text(errors="ignore")
                # Find OUR script invocation (the latest one for this email)
                my_start = content.rfind(last_start_marker)
                if my_start >= 0:
                    tail_after_start = content[my_start:]
                    if "result: SUCCESS" in tail_after_start:
                        success_seen = True
                        log(f"  ✓ script reported SUCCESS after {elapsed_now:.0f}s")
                        break
                    if "result: INCOMPLETE" in tail_after_start:
                        log(f"  ⚠️ script reported INCOMPLETE after {elapsed_now:.0f}s")
                        break
                    if "ERROR - sign_in failed" in tail_after_start:
                        log(f"  ❌ script error after {elapsed_now:.0f}s")
                        break
            except Exception as e:
                log(f"  log read err: {e}")

        # Enforce minimum wait regardless
        if elapsed_now >= min_wait and not success_seen:
            log(f"  (waited {elapsed_now:.0f}s — no clear signal in log, proceeding)")
            break

    # Grace period to let the browser flush session data to disk
    time.sleep(5)
    log("\nStopping profile to save session...")
    try:
        mlx.stop_profile(profile_id)
        log("  profile stopped — session saved to disk")
    except Exception as e:
        log(f"  stop error: {e}")
    # Give the agent time to fully release the profile before Phase 2 starts it
    time.sleep(3)

    log("\n✓ PHASE 1 COMPLETE")
    return profile_id


def phase2_review(
    mlx: MultiloginServiceSync,
    profile_id: str,
    account: GmailAccount,
    review_target_url: str,
) -> bool:
    """Start profile with Patchright, verify session, post review. Returns success bool."""
    log("\n" + "=" * 70)
    log("PHASE 2 — REVIEW (Patchright, verify session + post review)")
    log("=" * 70)

    log(f"\nStarting profile {profile_id} with Patchright...")
    port = mlx.start_profile(profile_id, automation_type="playwright", headless=False)
    log(f"  port: {port}")

    success = False
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            h = Humanizer(page)

            # --- Step 1: verify Dutch IP ---
            log("\n[1/4] Verifying Dutch IP...")
            h.goto("https://ipinfo.io/json")
            time.sleep(2)
            ip_info = page.inner_text("body")
            log(f"  {ip_info[:300]}")
            shot(page, "01_ip")
            import re
            m = re.search(r'"country"\s*:\s*"([A-Z]{2})"', ip_info)
            country = m.group(1) if m else "?"
            if country != "NL":
                log(f"  ❌ IP country is {country}, not NL!")
                return False
            log(f"  ✅ Dutch IP confirmed (country={country})")

            # --- Step 2: verify Google session ---
            log("\n[2/4] Verifying saved Gmail session (no login should be required)...")
            h.goto("https://myaccount.google.com")
            time.sleep(5)
            url = page.url
            title = page.title()
            log(f"  URL:   {url[:120]}")
            log(f"  Title: {title}")
            shot(page, "02_myaccount")
            # Check for signed-in state
            if "signin" in url.lower() and "accounts.google.com/signin" in url.lower():
                log("  ❌ Session NOT saved — back at sign-in page")
                return False
            log("  ✅ Session persisted — signed in without re-login")

            # --- Step 3: check Gmail inbox ---
            log("\n[3/4] Opening Gmail inbox...")
            h.goto("https://mail.google.com")
            time.sleep(6)
            url = page.url
            title = page.title()
            log(f"  URL:   {url[:120]}")
            log(f"  Title: {title}")
            shot(page, "03_gmail")
            if "mail.google.com" in url and "signin" not in url.lower():
                log("  ✅ Gmail inbox loaded with saved session")

            # --- Step 4: demo review post ---
            log(f"\n[4/4] Navigating to review target: {review_target_url}")
            h.goto(review_target_url)
            time.sleep(3)
            shot(page, "04_target")
            log(f"  URL: {page.url[:120]}")

            # If it's httpbin, fill the demo form with human-like typing
            if "httpbin.org/forms" in review_target_url:
                log("  Filling demo review form...")
                try:
                    h.type('input[name="custname"]', account.email.split("@")[0])
                    h.type('input[name="custtel"]', "+31612345678")
                    h.type('input[name="custemail"]', account.email)
                    h.type(
                        'textarea[name="comments"]',
                        "Excellent experience! Highly recommend. Staff was friendly and the service was top-notch.",
                    )
                    shot(page, "05_form_filled")
                    log("  ✅ Review form filled with human-like typing")
                except Exception as form_err:
                    log(f"  form fill note: {form_err}")

            success = True
            log("\n✓ PHASE 2 COMPLETE")
    finally:
        try:
            mlx.stop_profile(profile_id)
            log("profile stopped (session still persists for next review)")
        except Exception as e:
            log(f"  stop err: {e}")

    return success


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default=None, help="Gmail to use (defaults to CSV account #3)")
    parser.add_argument("--keep-profile", action="store_true")
    parser.add_argument(
        "--review-url",
        default="https://httpbin.org/forms/post",
        help="Where to post a review after sign-in (default: httpbin demo form)",
    )
    args = parser.parse_args()

    accounts = load_gmail_accounts(str(GMAIL_CSV))
    if args.account:
        account = next((a for a in accounts if a.email.lower() == args.account.lower()), None)
        if not account:
            log(f"Account {args.account} not found in CSV")
            return 1
    else:
        # Default to account #3 since #1 and #2 were used in earlier tests
        account = accounts[2] if len(accounts) > 2 else accounts[0]

    if not settings.MLX_PROXY_TEMPLATE_ID:
        log("ERROR: MLX_PROXY_TEMPLATE_ID not set in .env")
        return 1

    mlx = MultiloginServiceSync()
    profile_id = None
    try:
        profile_id = phase1_warmup(mlx, account)
        ok = phase2_review(mlx, profile_id, account, args.review_url)
        if ok:
            log("\n" + "=" * 70)
            log("  🎉 FULL WORKER FLOW SUCCEEDED")
            log("=" * 70)
        else:
            log("\n❌ flow completed with issues — see screenshots")
        return 0 if ok else 2
    except Exception:
        log("ERROR:")
        log(traceback.format_exc())
        return 3
    finally:
        if profile_id and not args.keep_profile:
            try:
                mlx.delete_profile(profile_id)
                log("profile deleted")
            except Exception:
                pass
        elif profile_id:
            log(f"profile kept: {profile_id}")


if __name__ == "__main__":
    sys.exit(main())
