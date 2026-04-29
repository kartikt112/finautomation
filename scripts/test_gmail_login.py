"""
Test Script: Gmail Login via Multilogin X Browser Profile + Playwright
Usage: python3 scripts/test_gmail_login.py

Prerequisites:
- Multilogin desktop app must be running
- .env file configured with MLX and Gmail credentials
- pip install python-dotenv requests playwright
"""

import os
import sys
import time
import hashlib
import requests
import traceback
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

# Load .env from project root
PROJECT_ROOT = Path(__file__).parent.parent
load_dotenv(PROJECT_ROOT / ".env")

# --- Config ---
MLX_BASE = "https://api.multilogin.com"
MLX_LAUNCHER = "https://launcher.mlx.yt:45001/api/v2"
MLX_LAUNCHER_V1 = "https://launcher.mlx.yt:45001/api/v1"

MLX_EMAIL = os.getenv("MLX_EMAIL")
MLX_PASSWORD = os.getenv("MLX_PASSWORD")
MLX_FOLDER_ID = os.getenv("MLX_BROWSER_FOLDER_ID")
MLX_PROFILE_ID = os.getenv("MLX_TEST_PROFILE_ID")
DELETE_PROFILE_AFTER_TEST = os.getenv("DELETE_PROFILE_AFTER_TEST", "false").lower() == "true"

GMAIL_EMAIL = os.getenv("GMAIL_TEST_EMAIL")
GMAIL_PASSWORD = os.getenv("GMAIL_TEST_PASSWORD")

SCREENSHOTS_DIR = PROJECT_ROOT / "screenshots"
SCREENSHOTS_DIR.mkdir(exist_ok=True)

requests.packages.urllib3.disable_warnings()


def log(msg: str):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}")


def screenshot(page, step_name: str):
    filepath = SCREENSHOTS_DIR / f"{step_name}.png"
    page.screenshot(path=str(filepath))
    log(f"  Screenshot: {filepath}")


def sign_in() -> str:
    log("Signing into Multilogin X API...")
    payload = {
        "email": MLX_EMAIL,
        "password": hashlib.md5(MLX_PASSWORD.encode()).hexdigest(),
    }
    r = requests.post(
        f"{MLX_BASE}/user/signin",
        json=payload,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    )
    if r.status_code != 200:
        raise Exception(f"Multilogin login failed: {r.status_code} - {r.text}")

    token = r.json()["data"]["token"]
    log(f"  Login successful")
    return token


def create_profile(token: str) -> str:
    """Create a new Multilogin X browser profile and return its ID."""
    log("Creating new Multilogin profile...")
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    payload = {
        "name": f"test-gmail-{timestamp}",
        "folder_id": MLX_FOLDER_ID,
        "browser_type": "mimic",
        "os_type": "windows",
        "core_version": 146,
    }
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    r = requests.post(f"{MLX_BASE}/profile/create", json=payload, headers=headers)
    if r.status_code not in (200, 201):
        raise Exception(f"Failed to create profile: {r.status_code} - {r.text}")

    data = r.json()
    profile_id = data["data"]["ids"][0]
    log(f"  Profile created: {profile_id}")
    return profile_id


def delete_profile(token: str, profile_id: str):
    """Delete a Multilogin X browser profile."""
    log(f"Deleting profile {profile_id}...")
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
    }
    try:
        r = requests.delete(
            f"{MLX_BASE}/profile",
            json={"ids": [profile_id]},
            headers=headers,
            timeout=30,
        )
        if r.status_code == 200:
            log("  Profile deleted")
        else:
            log(f"  Delete returned: {r.status_code} - {r.text}")
    except Exception as e:
        log(f"  Error deleting profile: {e}")


def start_profile(token: str, profile_id: str = None) -> int:
    profile_id = profile_id or MLX_PROFILE_ID
    log(f"Starting browser profile...")
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}

    for attempt in range(20):
        r = requests.get(
            f"{MLX_LAUNCHER}/profile/f/{MLX_FOLDER_ID}/p/{profile_id}/start"
            f"?automation_type=playwright&headless_mode=false",
            headers=headers,
            timeout=120,
        )
        if r.status_code == 200:
            port = r.json()["data"]["port"]
            log(f"  Profile started on port {port}")
            return int(port)

        error_code = r.json().get("status", {}).get("error_code", "")
        if "DOWNLOAD" in error_code or "CORE" in error_code:
            log(f"  Browser core downloading... ({attempt + 1}/20)")
            time.sleep(15)
            continue

        raise Exception(f"Failed to start profile: {r.status_code} - {r.text}")

    raise Exception("Timed out waiting for browser core download")


def stop_profile(token: str, profile_id: str = None):
    profile_id = profile_id or MLX_PROFILE_ID
    log(f"Stopping profile...")
    headers = {"Accept": "application/json", "Authorization": f"Bearer {token}"}
    try:
        r = requests.get(
            f"{MLX_LAUNCHER_V1}/profile/stop/p/{profile_id}",
            headers=headers,
            timeout=30,
        )
        if r.status_code == 200:
            log("  Profile stopped")
        else:
            log(f"  Stop returned: {r.status_code}")
    except Exception as e:
        log(f"  Error stopping profile: {e}")


def warm_up(page):
    """Browse some sites to build cookies and history before login."""
    log("Warming up profile...")

    sites = [
        "https://www.wikipedia.org",
        "https://www.youtube.com",
        "https://news.ycombinator.com",
    ]
    for site in sites:
        try:
            log(f"  Visiting {site}")
            page.goto(site, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(3000)
            # Scroll down a bit
            page.mouse.wheel(0, 300)
            page.wait_for_timeout(2000)
        except Exception as e:
            log(f"  Skipping {site}: {e}")

    log("  Warm-up done")
    screenshot(page, "00_warmup_done")


def gmail_login(page, email: str, password: str):
    """Perform Google login using Playwright."""

    # Step 1: Navigate to Google sign-in
    log("Step 1: Navigate to Google sign-in")
    page.goto("https://accounts.google.com/signin", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(3000)
    screenshot(page, "01_signin_page")

    # Step 2: Enter email
    log("Step 2: Enter email")
    page.wait_for_selector('input[type="email"]', timeout=15000)
    page.wait_for_timeout(1000)
    page.fill('input[type="email"]', email)
    page.wait_for_timeout(500)
    screenshot(page, "02_email_entered")

    # Step 3: Click Next
    log("Step 3: Click Next")
    page.wait_for_selector('#identifierNext button', timeout=5000)
    page.click('#identifierNext button')
    page.wait_for_timeout(3000)
    screenshot(page, "03_after_email_next")

    # Step 4: Check for challenge
    current_url = page.url
    log(f"  URL: {current_url}")
    if "challenge" in current_url or "interstitial" in current_url:
        log("  WARNING: Challenge/verification page detected")
        screenshot(page, "04_challenge")
        page.wait_for_timeout(5000)

    # Step 5: Enter password
    log("Step 5: Enter password")
    try:
        password_input = page.wait_for_selector('input[type="password"]', timeout=15000)
    except Exception:
        log("  FAILED: Password field not found")
        screenshot(page, "05_no_password_field")
        raise Exception("Password field not found - Google may require verification")

    page.wait_for_timeout(1000)
    page.fill('input[type="password"]', password)
    page.wait_for_timeout(500)
    screenshot(page, "06_password_entered")

    # Step 6: Click Next
    log("Step 6: Click Next after password")
    page.wait_for_selector('#passwordNext button', timeout=5000)
    page.click('#passwordNext button')
    page.wait_for_timeout(5000)
    screenshot(page, "07_after_password_next")

    # Step 7: Check result
    current_url = page.url
    log(f"  URL after login: {current_url}")

    if "challenge" in current_url or "signin/v2" in current_url:
        log("  WARNING: 2FA or verification required")
        screenshot(page, "08_2fa_required")
        page_text = page.inner_text("body").lower()
        if "2-step" in page_text:
            log("  -> 2FA (Authenticator) required")
        elif "phone" in page_text:
            log("  -> Phone verification required")
        elif "recovery" in page_text:
            log("  -> Recovery email verification required")
        return False

    # Step 8: Verify success
    log("Step 8: Verify login")
    page.wait_for_timeout(3000)
    final_url = page.url
    log(f"  Final URL: {final_url}")
    log(f"  Title: {page.title()}")
    screenshot(page, "09_final_state")

    if any(x in final_url for x in ["myaccount", "mail.google", "accounts.google.com/Default"]):
        log("  SUCCESS: Gmail login worked!")
        return True
    elif "signin" not in final_url.lower():
        log("  SUCCESS: Redirected away from sign-in")
        return True
    else:
        log("  FAILED: Still on sign-in page")
        return False


def main():
    print("=" * 60)
    print("  Gmail Login Test via Multilogin X + Playwright")
    print("=" * 60)
    print()

    # Validate config
    required = {
        "MLX_EMAIL": MLX_EMAIL,
        "MLX_PASSWORD": MLX_PASSWORD,
        "MLX_BROWSER_FOLDER_ID": MLX_FOLDER_ID,
        "GMAIL_TEST_EMAIL": GMAIL_EMAIL,
        "GMAIL_TEST_PASSWORD": GMAIL_PASSWORD,
    }
    missing = [k for k, v in required.items() if not v]
    if missing:
        print(f"Missing env vars: {', '.join(missing)}")
        sys.exit(1)

    token = None
    profile_started = False
    created_profile_id = None

    try:
        token = sign_in()
        created_profile_id = create_profile(token)
        port = start_profile(token, created_profile_id)
        profile_started = True

        log("Connecting Playwright...")
        with sync_playwright() as pw:
            # Apply stealth before connecting
            try:
                from playwright_stealth import Stealth
                stealth = Stealth()
                stealth.hook_playwright_context(pw)
                log("  Stealth hooked into Playwright")
            except Exception as e:
                log(f"  Stealth not available: {e}")

            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            log(f"  Connected (contexts: {len(browser.contexts)})")

            context = browser.contexts[0]
            # Use existing page from Multilogin browser, don't create new one
            if context.pages:
                page = context.pages[0]
                log(f"  Using existing Multilogin page: {page.url}")
            else:
                page = context.new_page()
                log(f"  Created new page in Multilogin browser")

            # Apply stealth to page
            try:
                stealth.apply_stealth_sync(page)
                log("  Stealth applied to page")
            except Exception:
                pass

            # Warm up the profile first
            warm_up(page)

            success = gmail_login(page, GMAIL_EMAIL, GMAIL_PASSWORD)

            if success:
                log("")
                log("TEST PASSED: Gmail login successful!")

                # Try opening Gmail inbox
                try:
                    page.goto("https://mail.google.com", wait_until="domcontentloaded", timeout=15000)
                    page.wait_for_timeout(5000)
                    screenshot(page, "10_gmail_inbox")
                    log("  Gmail inbox loaded")
                except Exception:
                    log("  Could not navigate to inbox")
            else:
                log("")
                log("TEST FAILED: Gmail login did not succeed")

            page.close()

    except Exception as e:
        log(f"ERROR: {e}")
        log(traceback.format_exc())

    finally:
        if profile_started and token:
            log("")
            stop_profile(token, created_profile_id)
        if DELETE_PROFILE_AFTER_TEST and token and created_profile_id:
            delete_profile(token, created_profile_id)

    print()
    print("=" * 60)
    if created_profile_id:
        print(f"  New profile ID: {created_profile_id}")
        print(f"  To reuse it: MLX_TEST_PROFILE_ID={created_profile_id}")
    print(f"  Screenshots: {SCREENSHOTS_DIR}")
    print("=" * 60)


if __name__ == "__main__":
    main()
