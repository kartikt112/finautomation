"""
Run Multilogin's CookieRobot via API on a freshly-cloned Dutch profile.

Workflow:
  1. Clone the NL template profile
  2. Trigger /api/v1/run_script with cookie_robot.py (built-in) + Dutch site list
  3. Watch the script runner log to see the bot visit sites one by one
  4. Verify cookies landed by connecting Patchright and inspecting

Usage:
    python3 scripts/test_cookie_robot.py                # default Dutch site list, first CSV account
    python3 scripts/test_cookie_robot.py --fraction 1.0 # visit ALL sites (not 70%)
    python3 scripts/test_cookie_robot.py --headless     # run invisibly
    python3 scripts/test_cookie_robot.py --keep-profile # don't delete after
"""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "backend"))

from dotenv import load_dotenv
load_dotenv(PROJECT_ROOT / ".env")

from app.config import settings  # noqa: E402
from app.services.multilogin_service import MultiloginServiceSync  # noqa: E402
from app.services.gmail_accounts_service import load_gmail_accounts  # noqa: E402


def log(m: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {m}")


def watch_script_log(email_marker: str | None = None, max_wait: int = 300) -> bool:
    """Tail the CookieRobot log and report progress. Returns True on completion."""
    log_path = Path.home() / "mlx" / "logs" / f"script_runner_{datetime.now().strftime('%Y%m%d')}.log"
    seen_sites: set[str] = set()
    started_at = time.time()
    last_marker = "Cookie robot started"

    while time.time() - started_at < max_wait:
        time.sleep(5)
        if not log_path.exists():
            continue
        try:
            content = log_path.read_text(errors="ignore")
        except Exception:
            continue

        # Find only the most recent CookieRobot run (most recent "Cookie robot started")
        idx = content.rfind(last_marker)
        if idx < 0:
            continue
        section = content[idx:]

        # Report new site visits
        for line in section.splitlines():
            if "Accepting cookies for" in line:
                site = line.split("Accepting cookies for", 1)[-1].strip()
                if site and site not in seen_sites:
                    seen_sites.add(site)
                    log(f"  cookies collected from: {site}")
            elif "Finished cookie gathering" in line:
                log(f"  ✓ CookieRobot finished (visited {len(seen_sites)} sites)")
                return True
            elif "ERROR" in line and "cookie" in line.lower():
                log(f"  ⚠️  {line[-200:]}")
    log("  ⏳ timeout waiting for CookieRobot (still running?)")
    return False


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fraction", type=float, default=0.7,
                        help="fractionMode for CookieRobot (0.0-1.0). 0.7 visits 70%% randomly.")
    parser.add_argument("--headless", action="store_true",
                        help="Run invisible (production default on Ubuntu)")
    parser.add_argument("--keep-profile", action="store_true")
    parser.add_argument("--sites", type=str, default=None,
                        help="Comma-separated custom site list (otherwise Dutch defaults)")
    args = parser.parse_args()

    if not settings.MLX_PROXY_TEMPLATE_ID:
        log("ERROR: MLX_PROXY_TEMPLATE_ID not set in .env")
        return 1

    mlx = MultiloginServiceSync()

    # Clone a fresh profile
    log(f"Cloning template {settings.MLX_PROXY_TEMPLATE_ID}...")
    profile_id = mlx.clone_profile(
        source_profile_id=settings.MLX_PROXY_TEMPLATE_ID,
        new_name=f"cookiebot-{int(time.time())}",
    )
    log(f"  profile: {profile_id}")

    # Prepare site list
    if args.sites:
        sites = [s.strip() for s in args.sites.split(",") if s.strip()]
    else:
        sites = mlx.DEFAULT_WARMUP_SITES
    log(f"  sites: {len(sites)} urls, fractionMode={args.fraction}, headless={args.headless}")
    for s in sites[:5]:
        log(f"    - {s}")
    if len(sites) > 5:
        log(f"    ... + {len(sites) - 5} more")

    try:
        log("\nTriggering CookieRobot via /run_script...")
        t0 = time.time()
        result = mlx.run_cookie_robot(
            profile_id=profile_id,
            websites=sites,
            fraction_mode=args.fraction,
            random_order=True,
            process_cookie_consent=True,
            close_browser=True,
            is_headless=args.headless,
        )
        log(f"  API returned in {time.time()-t0:.1f}s: {result.get('data', [{}])[0].get('status')}")

        log("\nWatching CookieRobot progress (can take 2-5 minutes)...")
        watch_script_log()

        log(f"\nDone. Profile kept = {args.keep_profile}")

    finally:
        if not args.keep_profile:
            time.sleep(5)
            try:
                mlx.stop_profile(profile_id)
            except Exception:
                pass
            try:
                mlx.delete_profile(profile_id)
                log("profile deleted")
            except Exception as e:
                log(f"delete err: {e}")
        else:
            log(f"keeping profile: {profile_id}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
