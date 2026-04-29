"""
Gmail sign-in via Multilogin X Script Runner (no external CDP connection).

Flow:
  1. Clone the template (Dutch proxy) → fresh profile
  2. Invoke our custom gmail_signin.py via /run_script
     → the script runs INSIDE the Multilogin agent, with a Selenium driver
       provided by the agent itself. No external CDP = less detection surface.
  3. After run_script returns, start the profile with Patchright and visit
     myaccount.google.com to verify the session was saved.

Usage:
    python3 scripts/test_signin_via_scriptrunner.py           # first CSV account
    python3 scripts/test_signin_via_scriptrunner.py --account EMAIL
    python3 scripts/test_signin_via_scriptrunner.py --keep-profile
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

import httpx  # noqa: E402
from app.config import settings  # noqa: E402
from app.services.multilogin_service import (  # noqa: E402
    MultiloginServiceSync,
    _auth_headers,
    MLX_LAUNCHER_V1,
)
from app.services.gmail_accounts_service import (  # noqa: E402
    GmailAccount,
    load_gmail_accounts,
)

from patchright.sync_api import sync_playwright  # noqa: E402


SCREENSHOTS = PROJECT_ROOT / "screenshots"
SCREENSHOTS.mkdir(exist_ok=True)
GMAIL_CSV = PROJECT_ROOT / "uploads" / "gmail" / "accounts.csv"


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def shot(page, name: str) -> None:
    try:
        p = SCREENSHOTS / f"sr_{name}.png"
        page.screenshot(path=str(p))
        log(f"  📸 {p.name}")
    except Exception as e:
        log(f"  shot err: {e}")


def run_script_on_profile(profile_id: str, script_file: str, params: dict) -> dict:
    body = {
        "script_file": script_file,
        "is_builtin": False,
        "profile_ids": [{"profile_id": profile_id, "is_headless": False}],
        "script_params": [{"name": k, "value": v} for k, v in params.items()],
    }
    log(f"Invoking script runner: {script_file}")
    log(f"  params: { {k: (v if k!='password' else '***') for k,v in params.items()} }")
    with httpx.Client(timeout=600, verify=False) as c:
        r = c.post(
            f"{MLX_LAUNCHER_V1}/run_script",
            json=body,
            headers=_auth_headers(),
        )
        log(f"  status: {r.status_code}")
        log(f"  body: {r.text[:500]}")
        r.raise_for_status()
        return r.json()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default=None)
    parser.add_argument("--keep-profile", action="store_true")
    args = parser.parse_args()

    accounts = load_gmail_accounts(str(GMAIL_CSV))
    account: GmailAccount = accounts[0]
    if args.account:
        for a in accounts:
            if a.email.lower() == args.account.lower():
                account = a
                break

    log(f"Account: {account.email}")
    log(f"  TOTP:  {account.totp_code()}")

    if not settings.MLX_PROXY_TEMPLATE_ID:
        log("ERROR: MLX_PROXY_TEMPLATE_ID not set")
        return 1

    mlx = MultiloginServiceSync()

    log("\nCloning template for Dutch proxy...")
    profile_id = mlx.clone_profile(
        source_profile_id=settings.MLX_PROXY_TEMPLATE_ID,
        new_name=f"sr-{account.email.split('@')[0][:12]}-{int(time.time())}",
    )
    log(f"  profile: {profile_id}")

    try:
        # --- Phase 1: run the sign-in script inside MLX agent ---
        result = run_script_on_profile(
            profile_id=profile_id,
            script_file="gmail_signin.py",
            params={
                "email": account.email,
                "password": account.password,
                "totp_code": account.totp_code(),
                "skip_upleveling": True,
            },
        )
        log(f"Script runner result: {result}")

        # --- Phase 2: verify the session was saved ---
        log("\nStarting profile via Patchright to verify session...")
        port = mlx.start_profile(profile_id, automation_type="playwright", headless=False)
        with sync_playwright() as pw:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            ctx = browser.contexts[0]
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            log("Checking IP...")
            page.goto("https://ipinfo.io/json", wait_until="domcontentloaded", timeout=30000)
            time.sleep(2)
            log(f"  {page.inner_text('body')[:250]}")
            shot(page, "01_ip")

            log("\nVisiting myaccount.google.com...")
            page.goto("https://myaccount.google.com", wait_until="domcontentloaded", timeout=30000)
            time.sleep(5)
            shot(page, "02_myaccount")
            log(f"  URL: {page.url}")
            log(f"  Title: {page.title()}")

            if "signin" in page.url.lower():
                log("  ❌ Session NOT saved (back to signin)")
            elif "myaccount.google.com" in page.url:
                log("  ✅ Session SAVED — signed in successfully")
            else:
                log(f"  ⚠️ Unexpected landing URL, check screenshot")

            log("\nVisiting mail.google.com...")
            page.goto("https://mail.google.com", wait_until="domcontentloaded", timeout=30000)
            time.sleep(5)
            shot(page, "03_gmail")
            log(f"  URL: {page.url}")
            log(f"  Title: {page.title()}")
        mlx.stop_profile(profile_id)

    finally:
        if not args.keep_profile:
            try:
                mlx.delete_profile(profile_id)
                log("profile deleted")
            except Exception:
                pass
        else:
            log(f"Profile kept: {profile_id}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
