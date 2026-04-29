"""
Gmail Accounts Service

Parses the CSV of Gmail accounts (email, password, 2FA token, webhook URL)
and provides lookup + account-picking helpers.
"""

import csv
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


@dataclass
class GmailAccount:
    email: str
    password: str
    totp_secret: str  # base32 TOTP secret for 2FA
    webhook_url: str  # https://webhook.style/messages/<token>

    def totp_code(self) -> str:
        """Generate the current 6-digit TOTP code for this account."""
        import pyotp
        return pyotp.TOTP(self.totp_secret).now()


def _normalize_header(h: str) -> str:
    return h.strip().lower().replace(" ", "_")


def load_gmail_accounts(csv_path: str) -> list[GmailAccount]:
    """Load Gmail accounts from a CSV file.

    Expected columns (case-insensitive):
        Email, Password, 2FA Token, View Inbox Online
    """
    path = Path(csv_path)
    if not path.exists():
        raise FileNotFoundError(f"Gmail accounts CSV not found: {csv_path}")

    accounts: list[GmailAccount] = []
    with open(path, "r", encoding="utf-8") as f:
        reader = csv.reader(f)
        rows = list(reader)

    if not rows:
        return accounts

    headers = [_normalize_header(h) for h in rows[0]]

    # Find column indices
    def find_col(*candidates: str) -> int:
        for c in candidates:
            c = _normalize_header(c)
            if c in headers:
                return headers.index(c)
        return -1

    email_idx = find_col("email", "username")
    password_idx = find_col("password")
    totp_idx = find_col("2fa_token", "totp", "2fa")
    inbox_idx = find_col("view_inbox_online", "webhook", "inbox_url")

    if email_idx < 0 or password_idx < 0:
        raise ValueError("CSV must have Email and Password columns")

    for row in rows[1:]:
        if not row or len(row) <= email_idx:
            continue
        email = row[email_idx].strip().strip('"')
        if not email:
            continue
        accounts.append(
            GmailAccount(
                email=email,
                password=row[password_idx].strip().strip('"') if password_idx >= 0 else "",
                totp_secret=row[totp_idx].strip().strip('"') if totp_idx >= 0 and len(row) > totp_idx else "",
                webhook_url=row[inbox_idx].strip().strip('"') if inbox_idx >= 0 and len(row) > inbox_idx else "",
            )
        )
    return accounts


class GmailAccountPool:
    """Maintains a pool of Gmail accounts and tracks which ones are used.

    Usage tracking is in-memory for now; can be moved to Redis later.
    """

    def __init__(self, csv_path: str):
        self.csv_path = csv_path
        self._accounts = load_gmail_accounts(csv_path)
        self._used: set[str] = set()

    def all(self) -> list[GmailAccount]:
        return list(self._accounts)

    def available(self) -> list[GmailAccount]:
        return [a for a in self._accounts if a.email not in self._used]

    def find_by_email(self, email: str) -> Optional[GmailAccount]:
        email = email.lower().strip()
        for a in self._accounts:
            if a.email.lower() == email:
                return a
        return None

    def claim_next(self) -> Optional[GmailAccount]:
        """Grab the next available account and mark it used."""
        for a in self._accounts:
            if a.email not in self._used:
                self._used.add(a.email)
                return a
        return None

    def release(self, email: str) -> None:
        self._used.discard(email.lower())
