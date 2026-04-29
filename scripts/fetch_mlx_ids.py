"""
Quick script to fetch Multilogin X folder IDs and profile IDs.
Usage: python scripts/fetch_mlx_ids.py
"""

import hashlib
import requests
import json
import sys

MLX_BASE = "https://api.multilogin.com"
LAUNCHER_BASE = "https://launcher.mlx.yt:45001"

# --- CONFIGURE THESE ---
MLX_EMAIL = "finnoomen2004@gmail.com"
MLX_PASSWORD = "wwMult!L0g!N834(@3@!"
# ------------------------


def sign_in():
    """Sign in to Multilogin X and get bearer token."""
    payload = {
        "email": MLX_EMAIL,
        "password": hashlib.md5(MLX_PASSWORD.encode()).hexdigest(),
    }
    headers = {"Accept": "application/json", "Content-Type": "application/json"}

    print(f"Signing in as {MLX_EMAIL}...")
    r = requests.post(f"{MLX_BASE}/user/signin", json=payload, headers=headers)

    if r.status_code != 200:
        print(f"Login failed: {r.status_code} - {r.text}")
        sys.exit(1)

    data = r.json().get("data", {})
    token = data.get("token")
    print(f"Login successful! Token: {token[:20]}...")
    return token


def get_folders(token):
    """List all folders."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }

    print("\nFetching folders...")
    r = requests.get(f"{MLX_BASE}/workspace/folders", headers=headers)

    if r.status_code != 200:
        print(f"Failed to fetch folders: {r.status_code} - {r.text}")
        # Try alternative endpoint
        print("Trying alternative endpoint...")
        r = requests.get(f"{MLX_BASE}/folder", headers=headers)
        if r.status_code != 200:
            print(f"Alternative also failed: {r.status_code} - {r.text}")
            return

    print(f"\nFolders response:")
    print(json.dumps(r.json(), indent=2))


def get_profiles(token):
    """List all profiles (browser + cloud phone)."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }

    print("\nFetching profiles...")
    r = requests.get(f"{MLX_BASE}/profile", headers=headers)

    if r.status_code != 200:
        print(f"Failed to fetch profiles: {r.status_code} - {r.text}")
        return

    print(f"\nProfiles response:")
    print(json.dumps(r.json(), indent=2))


def get_workspace(token):
    """Get workspace info."""
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
    }

    print("\nFetching workspace info...")
    r = requests.get(f"{MLX_BASE}/workspace", headers=headers)

    if r.status_code != 200:
        print(f"Failed: {r.status_code} - {r.text}")
    else:
        print(json.dumps(r.json(), indent=2))


if __name__ == "__main__":
    token = sign_in()
    get_workspace(token)
    get_folders(token)
    get_profiles(token)

    print("\n" + "=" * 50)
    print("Look for your Folder ID in the folders response above.")
    print(f"Your Profile ID: 613416243663208867")
    print("=" * 50)
