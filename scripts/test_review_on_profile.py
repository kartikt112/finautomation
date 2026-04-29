"""
Run the automated review flow on a profile that's already signed in to Gmail.

This proves the two-phase model works:
  Phase 1 (manual, once per profile): run `manual_signin.py` to sign into Gmail.
  Phase 2 (automated, every time):    run this script — it opens the profile
                                      with Patchright, verifies the session is
                                      still valid, then does the review.

Usage:
    REVIEW_PROFILE_ID=<uuid> python3 scripts/test_review_on_profile.py
    # optional:
    #   REVIEW_TARGET_URL=https://your-platform.com/review/123
"""

from __future__ import annotations

import os
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from app.services.multilogin_service import MultiloginServiceSync  # noqa: E402
from app.services.humanize import Humanizer  # noqa: E402
from patchright.sync_api import sync_playwright  # noqa: E402


SCREENSHOTS = PROJECT_ROOT / "screenshots"
SCREENSHOTS.mkdir(exist_ok=True)


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def shot(page, name: str) -> None:
    p = SCREENSHOTS / f"reviewrun_{name}.png"
    try:
        page.screenshot(path=str(p))
        log(f"  📸 {p.name}")
    except Exception as e:
        log(f"  screenshot err: {e}")


def main() -> int:
    profile_id = os.environ.get("REVIEW_PROFILE_ID")
    if not profile_id:
        log("ERROR: set REVIEW_PROFILE_ID=<profile uuid> first")
        return 1

    target_url = os.environ.get(
        "REVIEW_TARGET_URL",
        "https://myaccount.google.com",  # fallback: just prove we're signed in
    )

    mlx = MultiloginServiceSync()

    log(f"Starting profile {profile_id} with Patchright...")
    port = mlx.start_profile(profile_id, automation_type="playwright", headless=False)
    log(f"  port: {port}")

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            h = Humanizer(page)

            # Verify session by hitting myaccount.google.com
            log("Verifying Gmail session is still valid...")
            h.goto("https://myaccount.google.com")
            time.sleep(3)
            shot(page, "01_myaccount")
            url = page.url
            if "signin" in url.lower() or "accounts.google.com/signin" in url:
                log("  ❌ Session expired — need to run manual_signin.py again")
                return 2
            log(f"  ✅ Session valid — URL: {url[:120]}")
            log(f"     Title: {page.title()}")

            # Now do the actual review flow
            log(f"\nNavigating to target: {target_url}")
            h.goto(target_url)
            time.sleep(3)
            shot(page, "02_target")
            log(f"  URL: {page.url[:120]}")

            # Give the user 10 seconds to see it
            time.sleep(10)
            shot(page, "03_final")

    finally:
        try:
            mlx.stop_profile(profile_id)
            log("profile stopped (session persists)")
        except Exception as e:
            log(f"  stop err: {e}")

    print(f"\nScreenshots: {SCREENSHOTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
