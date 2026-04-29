"""
Multilogin X API Service

Provides authenticated access to the Multilogin X API for:
- Token caching (30 min expiry)
- Profile create / start / stop / delete
- CookieRobot script runner
- Cookie export / import
"""

import hashlib
import json
import time
import threading
from typing import Optional

import httpx

from app.config import settings


MLX_BASE = "https://api.multilogin.com"
MLX_LAUNCHER_V2 = "https://launcher.mlx.yt:45001/api/v2"
MLX_LAUNCHER_V1 = "https://launcher.mlx.yt:45001/api/v1"

COOKIE_ROBOT_OBJECT_ID = "1cf0aa65-1df9-4b28-a201-535f701acc24"


class MLXTokenManager:
    """Thread-safe token cache. Refreshes ~2 min before the 30-min expiry."""

    def __init__(self):
        self._token: Optional[str] = None
        self._expires_at: float = 0.0
        self._lock = threading.Lock()

    def get_token(self) -> str:
        with self._lock:
            if self._token and time.time() < self._expires_at:
                return self._token
            self._refresh()
            return self._token

    def _refresh(self) -> None:
        payload = {
            "email": settings.MLX_EMAIL,
            "password": hashlib.md5(settings.MLX_PASSWORD.encode()).hexdigest(),
        }
        headers = {"Accept": "application/json", "Content-Type": "application/json"}
        with httpx.Client(timeout=30) as client:
            resp = client.post(f"{MLX_BASE}/user/signin", json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
            if "data" not in data or "token" not in data["data"]:
                raise RuntimeError(f"Unexpected signin response: {data}")
            self._token = data["data"]["token"]
            # 30 min expiry, refresh ~2 min early
            self._expires_at = time.time() + 1680

    def invalidate(self) -> None:
        with self._lock:
            self._token = None
            self._expires_at = 0.0


# Module-level singleton
_token_manager = MLXTokenManager()


def _auth_headers() -> dict:
    return {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {_token_manager.get_token()}",
    }


class MultiloginServiceSync:
    """Synchronous Multilogin X client for Celery workers."""

    def __init__(self):
        self.folder_id = settings.MLX_BROWSER_FOLDER_ID
        self.headless = settings.MLX_HEADLESS

    # ---- Profile management (cloud API) ----

    def create_profile(
        self,
        name: str,
        os_type: str = "windows",
        browser_type: str = "mimic",
        core_version: int = 146,
        proxy: Optional[dict] = None,
        proxy_template: Optional[str] = None,
    ) -> str:
        """Create a new browser profile. Returns the new profile_id.

        proxy: the exact Multilogin proxy JSON shape, e.g.:
          {
            "host": "gate.multilogin.com",
            "port": 1080,
            "type": "socks5",
            "username": "...",
            "password": "...",
            "save_traffic": false,
          }
          (the country/region/city are encoded inside the `username` string for MLX)

        proxy_template: optional template profile id to copy the proxy from.
          If set, we fetch that profile's proxy and reuse it verbatim.
        """
        payload: dict = {
            "name": name,
            "browser_type": browser_type,
            "os_type": os_type,
            "folder_id": self.folder_id,
            "core_version": core_version,
        }
        if proxy_template and not proxy:
            proxy = self.get_proxy_from_profile(proxy_template)
        if proxy:
            # MLX accepts proxy at top level, NOT inside parameters
            payload["proxy"] = proxy

        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.post(
                f"{MLX_BASE}/profile/create",
                json=payload,
                headers=_auth_headers(),
            )
            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"Failed to create profile: {resp.status_code} {resp.text}"
                )
            data = resp.json()
            return data["data"]["ids"][0]

    def get_proxy_from_profile(self, profile_id: str) -> Optional[dict]:
        """Fetch an existing profile's proxy config so we can reuse it for new profiles.

        Multilogin's built-in proxy uses per-profile signed credentials that we
        cannot construct from scratch. The pattern is: create ONE template profile
        with the desired proxy in the dashboard, then reuse its proxy object for
        every future profile created via the API.
        """
        body = {"search_text": "", "folder_id": self.folder_id}
        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.post(
                f"{MLX_BASE}/profile/search",
                json=body,
                headers=_auth_headers(),
            )
            if resp.status_code != 200:
                return None
            data = (resp.json() or {}).get("data") or {}
            for p in data.get("profiles") or []:
                if p.get("id") == profile_id:
                    return p.get("proxy")
        return None

    def clone_profile(
        self,
        source_profile_id: str,
        new_name: str,
    ) -> str:
        """Clone an existing profile — the most reliable way to reuse a working proxy.

        Workflow:
          1. Create ONE template profile in the Multilogin dashboard with
             the desired Dutch proxy (Multilogin Proxy → Residential → Netherlands).
          2. Set its id as MLX_PROXY_TEMPLATE_ID in .env.
          3. Call this method — it creates a new profile that fully inherits the
             proxy (including the per-profile SOCKS5 credentials), so the new
             profile uses the Dutch IP immediately.

        This is the only approach that works because Multilogin's proxy
        provisioning is tied to internal state that `/profile/create` + proxy
        does not replicate, but `/profile/clone` does.
        """
        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.post(
                f"{MLX_BASE}/profile/clone",
                json={
                    "profile_id": source_profile_id,
                    "name": new_name,
                    "folder_id": self.folder_id,
                },
                headers=_auth_headers(),
            )
            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"Failed to clone profile: {resp.status_code} {resp.text}"
                )
            return resp.json()["data"]["ids"][0]

    def delete_profile(self, profile_id: str) -> bool:
        """Delete a profile. Used for cleanup after a review cycle."""
        payload = {
            "ids": [profile_id],
            "permanently": True,
        }
        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.post(
                f"{MLX_BASE}/profile/remove",
                json=payload,
                headers=_auth_headers(),
            )
            return resp.status_code in (200, 201, 204)

    def list_profiles(self) -> list[dict]:
        """List all profiles in the browser folder."""
        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.get(
                f"{MLX_BASE}/profile/search",
                headers=_auth_headers(),
            )
            resp.raise_for_status()
            return resp.json().get("data", {}).get("profiles", [])

    # ---- Profile runtime (launcher API) ----

    def start_profile(
        self,
        profile_id: str,
        automation_type: str = "playwright",
        retry_download: bool = True,
        headless: Optional[bool] = None,
    ) -> int:
        """Start a profile and return the CDP port.

        automation_type:
            "playwright" / "selenium" / "puppeteer" — enables CDP for the chosen framework
            Pass "" (empty) to open the profile WITHOUT any automation connection
            (acts like a normal user opening the browser — no CDP leaks at all).
        headless:
            Override the default settings.MLX_HEADLESS for this call.
            For interactive / first-time Gmail sign-in set headless=False so you can see the window.
        """
        hl = headless if headless is not None else self.headless
        headless_param = "true" if hl else "false"
        qs = f"headless_mode={headless_param}"
        if automation_type:
            qs = f"automation_type={automation_type}&{qs}"
        url = f"{MLX_LAUNCHER_V2}/profile/f/{self.folder_id}/p/{profile_id}/start?{qs}"
        max_attempts = 20 if retry_download else 1
        for attempt in range(max_attempts):
            with httpx.Client(timeout=120, verify=False) as client:
                resp = client.get(url, headers=_auth_headers())
            if resp.status_code == 200:
                return int(resp.json()["data"]["port"])
            error_code = ""
            try:
                error_code = resp.json().get("status", {}).get("error_code", "")
            except Exception:
                pass
            if retry_download and ("DOWNLOAD" in error_code or "CORE" in error_code):
                time.sleep(15)
                continue
            raise RuntimeError(
                f"Failed to start profile {profile_id}: {resp.status_code} {resp.text}"
            )
        raise RuntimeError(
            f"Timed out waiting for browser core download (profile {profile_id})"
        )

    def stop_profile(self, profile_id: str) -> bool:
        """Stop a running profile. Note: stop uses v1 endpoint."""
        url = f"{MLX_LAUNCHER_V1}/profile/stop/p/{profile_id}"
        with httpx.Client(timeout=30, verify=False) as client:
            resp = client.get(url, headers=_auth_headers())
            return resp.status_code == 200

    # ---- Script runner: custom scripts ----

    def run_script(
        self,
        profile_id: str,
        script_file: str,
        script_params: dict,
        is_headless: Optional[bool] = None,
        is_builtin: bool = False,
        timeout_seconds: int = 600,
    ) -> dict:
        """Run a Script Runner script on a profile.

        The script file must already exist under ~/mlx/deps/scripts/ on the host
        running the Multilogin agent. The agent starts the profile, connects
        Selenium (internally, not via external CDP), injects `driver` and
        `inputparams` globals, executes the script, and returns.

        This is the preferred path for Gmail sign-in because it avoids the
        external CDP detection artifacts that Google can spot even with Patchright.
        """
        hl = is_headless if is_headless is not None else self.headless
        body = {
            "script_file": script_file,
            "is_builtin": is_builtin,
            "profile_ids": [{"profile_id": profile_id, "is_headless": hl}],
            "script_params": [{"name": k, "value": v} for k, v in script_params.items()],
        }
        with httpx.Client(timeout=timeout_seconds, verify=False) as client:
            resp = client.post(
                f"{MLX_LAUNCHER_V1}/run_script",
                json=body,
                headers=_auth_headers(),
            )
            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"run_script failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    def gmail_signin(
        self,
        profile_id: str,
        email: str,
        password: str,
        totp_secret: Optional[str] = None,
        skip_upleveling: bool = True,
    ) -> dict:
        """Sign a profile into Gmail via Script Runner.

        Uses our custom `gmail_signin.py` script (must be at ~/mlx/deps/scripts/).
        Takes an optional TOTP secret; we generate the current 6-digit code.
        After this returns, the profile's Gmail session is saved for future reuse.
        """
        import pyotp
        totp_code = pyotp.TOTP(totp_secret).now() if totp_secret else ""
        return self.run_script(
            profile_id=profile_id,
            script_file="gmail_signin.py",
            script_params={
                "email": email,
                "password": password,
                "totp_code": totp_code,
                "skip_upleveling": skip_upleveling,
            },
        )

    # ---- Script runner: CookieRobot ----

    # Default Dutch-flavored warmup site list (for a profile on a NL proxy)
    DEFAULT_WARMUP_SITES = [
        "https://www.google.com",
        "https://www.google.nl",
        "https://www.youtube.com",
        "https://maps.google.com",
        "https://www.nu.nl",
        "https://nos.nl",
        "https://www.bol.com",
        "https://www.marktplaats.nl",
        "https://www.ns.nl",
        "https://www.buienradar.nl",
        "https://en.wikipedia.org",
        "https://nl.wikipedia.org",
        "https://www.reddit.com",
        "https://www.amazon.nl",
        "https://www.imdb.com",
    ]

    def run_cookie_robot(
        self,
        profile_id: str,
        websites: Optional[list[str]] = None,
        random_order: bool = True,
        fraction_mode: float = 0.7,
        process_cookie_consent: bool = True,
        close_browser: bool = True,
        is_headless: Optional[bool] = None,
    ) -> dict:
        """Run the built-in CookieRobot script on a profile for warm-up.

        Uses the same /api/v1/run_script endpoint we verified for custom scripts.
        The CookieRobot ships with Multilogin at ~/mlx/deps/scripts/cookie_robot.py
        and is flagged is_builtin=True so the agent loads it from its bundle.

        websites: list of URLs to visit. Defaults to DEFAULT_WARMUP_SITES (Dutch-flavored).
        fraction_mode: 0.0-1.0 — what fraction of the URL list to actually visit.
        close_browser: if True, CookieRobot closes the browser when done.
        """
        if websites is None:
            websites = self.DEFAULT_WARMUP_SITES
        hl = is_headless if is_headless is not None else self.headless
        payload = {
            "script_file": "cookie_robot.py",
            "is_builtin": True,
            "profile_ids": [
                {"profile_id": profile_id, "is_headless": hl},
            ],
            "script_params": [
                {"name": "websites", "value": websites},
                {"name": "randomOrder", "value": random_order},
                {"name": "fractionMode", "value": fraction_mode},
                {"name": "processCookieConsent", "value": process_cookie_consent},
                {"name": "closeBrowser", "value": close_browser},
            ],
        }
        url = f"{MLX_LAUNCHER_V1}/run_script"
        with httpx.Client(timeout=600, verify=False) as client:
            resp = client.post(url, json=payload, headers=_auth_headers())
            if resp.status_code not in (200, 201):
                raise RuntimeError(
                    f"CookieRobot failed: {resp.status_code} {resp.text}"
                )
            return resp.json()

    # ---- Cookie export / import ----

    def export_cookies(self, profile_id: str) -> list[dict]:
        """Export cookies from a profile. Returns a list of cookie dicts."""
        payload = {"profile_id": profile_id, "folder_id": self.folder_id}
        with httpx.Client(timeout=60, verify=False) as client:
            resp = client.post(
                f"{MLX_LAUNCHER_V2}/profile/cookies/export",
                json=payload,
                headers=_auth_headers(),
            )
            if resp.status_code != 200:
                return []
            data = resp.json().get("data", {})
            cookies_raw = data.get("cookies", "[]")
            if isinstance(cookies_raw, str):
                try:
                    return json.loads(cookies_raw)
                except json.JSONDecodeError:
                    return []
            return cookies_raw or []
