"""
One-time manual Gmail sign-in — runs the Multilogin browser WITHOUT any CDP
connection (no Playwright, no Patchright) so Google sees a 100% normal browser.

Workflow:
  1. Script clones the proxy template → gets a fresh profile with Dutch IP
  2. Starts that profile in "pure browser" mode (automation_type="")
  3. Pre-fills clipboard + prints the email / password / 2FA code
  4. You manually sign into Gmail in the opened window (30 seconds)
     → Google sees a real human session, no bot checks
  5. You press Enter in this terminal when done
  6. Script stops the profile — session is automatically saved on the profile
  7. Future automation starts this profile with Patchright, skips login,
     session is still valid → no detection, no challenge

Usage:
    python3 scripts/manual_signin.py                    # first CSV account
    python3 scripts/manual_signin.py --account EMAIL    # specific account
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from app.config import settings  # noqa: E402
from app.services.multilogin_service import MultiloginServiceSync  # noqa: E402
from app.services.gmail_accounts_service import GmailAccount, load_gmail_accounts  # noqa: E402


GMAIL_CSV = PROJECT_ROOT / "uploads" / "gmail" / "accounts.csv"


def log(msg: str) -> None:
    from datetime import datetime
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")


def copy_to_clipboard(text: str) -> None:
    """Try to copy text to the macOS/Linux clipboard (best-effort)."""
    try:
        subprocess.run(["pbcopy"], input=text.encode(), check=True)
        log("  (copied to clipboard)")
    except Exception:
        try:
            subprocess.run(["xclip", "-selection", "clipboard"], input=text.encode(), check=True)
            log("  (copied to clipboard)")
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account", default=None, help="Email to sign in with (first in CSV if omitted)")
    parser.add_argument(
        "--reuse-profile",
        default=None,
        help="Skip cloning and use this existing profile id (e.g. a previously created one)",
    )
    args = parser.parse_args()

    # Load the target account
    accounts = load_gmail_accounts(str(GMAIL_CSV))
    account: GmailAccount = accounts[0]
    if args.account:
        for a in accounts:
            if a.email.lower() == args.account.lower():
                account = a
                break
        else:
            log(f"Account {args.account} not found in CSV")
            return 1

    mlx = MultiloginServiceSync()

    # Clone or reuse the profile
    if args.reuse_profile:
        profile_id = args.reuse_profile
        log(f"Reusing profile: {profile_id}")
    else:
        template = settings.MLX_PROXY_TEMPLATE_ID
        if not template:
            log("ERROR: MLX_PROXY_TEMPLATE_ID not set in .env — create a template profile first.")
            return 1
        log(f"Cloning template {template} for a fresh NL profile...")
        profile_id = mlx.clone_profile(
            source_profile_id=template,
            new_name=f"manual-{account.email.split('@')[0][:12]}-{int(time.time())}",
        )
        log(f"  profile created: {profile_id}")

    log("")
    log("Starting profile in PURE BROWSER mode (no CDP, no automation flags)...")
    # automation_type="" means the Multilogin agent opens the browser without any
    # automation connection — Google sees a normal user browser, no CDP artifacts.
    port = mlx.start_profile(profile_id, automation_type="", headless=False)
    log(f"  profile started (port {port}, but no CDP endpoint will be used)")
    log("")
    log("=" * 70)
    log("The Multilogin browser should now be open on your Mac.")
    log("If not, check the Multilogin dashboard — the profile should be 'running'.")
    log("=" * 70)
    log("")
    log("SIGN IN MANUALLY WITH THESE CREDENTIALS:")
    log("")
    log(f"  Email:      {account.email}")
    copy_to_clipboard(account.email)
    log(f"  Password:   {account.password}")
    log(f"  TOTP (2FA): {account.totp_code()}  (regenerates every 30s)")
    log("")
    log("Steps in the browser:")
    log("  1. Go to https://accounts.google.com/signin")
    log("  2. Paste the email → Next")
    log("  3. Type the password → Next")
    log("  4. Enter the TOTP code → Next")
    log("  5. If Google shows 'Verify your info', complete the verification")
    log("     (this only happens once per account on first new-device login)")
    log("  6. Wait until you land on the Google Account page or Gmail inbox")
    log("")
    log("When you're signed in, come back here and press Enter...")
    input()

    log("")
    log("Stopping profile — session and cookies will persist...")
    try:
        mlx.stop_profile(profile_id)
    except Exception as e:
        log(f"  stop error: {e}")

    log("")
    log("=" * 70)
    log("✓ DONE. The Gmail session is now saved on this profile.")
    log("")
    log(f"Profile ID: {profile_id}")
    log(f"Gmail:       {account.email}")
    log("")
    log("Next time you start this profile (with or without automation), Google")
    log("will see the saved session — no login needed, no verification challenges.")
    log("=" * 70)

    # Suggest adding the ID to env
    log("")
    log("To reuse this profile for a single-run automated review, set:")
    log(f"    REVIEW_PROFILE_ID={profile_id}")
    log("  then run: python3 scripts/test_review_on_profile.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
