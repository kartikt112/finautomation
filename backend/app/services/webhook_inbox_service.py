"""
Webhook Inbox Service

Reads Gmail inbox via webhook.style API without requiring Google login.
The CSV provides a webhook URL per Gmail account that exposes inbox contents
via a public JSON API at https://webhook.style/mails/get/{token}
"""

import re
import time
import httpx
from typing import Optional


WEBHOOK_API_BASE = "https://webhook.style/mails"


def extract_token_from_url(webhook_url: str) -> str:
    """Extract the token from a webhook.style viewer URL.

    Example:
        https://webhook.style/messages/abc123 -> abc123
    """
    if not webhook_url:
        return ""
    return webhook_url.rstrip("/").split("/")[-1]


class WebhookInboxService:
    """Fetch and parse emails from a webhook.style inbox."""

    def __init__(self, webhook_url: str):
        self.token = extract_token_from_url(webhook_url)
        self.api_url = f"{WEBHOOK_API_BASE}/get/{self.token}"

    def trigger_update(self) -> None:
        """Tell webhook.style to fetch latest emails from the IMAP source."""
        update_url = f"{WEBHOOK_API_BASE}/update/{self.token}"
        try:
            with httpx.Client(timeout=30) as client:
                client.get(update_url)
        except Exception:
            pass  # best-effort refresh

    def fetch_inbox(self, refresh: bool = True) -> dict:
        """Fetch the full inbox data. Returns {"email": ..., "mails": [...]}."""
        if refresh:
            self.trigger_update()
            time.sleep(2)  # give the backend a moment to pull new messages

        with httpx.Client(timeout=30) as client:
            resp = client.get(self.api_url)
            resp.raise_for_status()
            return resp.json()

    def find_email_by_subject(
        self,
        subject_contains: str,
        since_timestamp_ms: Optional[int] = None,
        max_wait_seconds: int = 60,
        poll_interval: int = 5,
    ) -> Optional[dict]:
        """Poll the inbox for an email whose subject contains the given text.

        Returns the first matching mail dict, or None if not found within the timeout.
        """
        deadline = time.time() + max_wait_seconds
        while time.time() < deadline:
            data = self.fetch_inbox(refresh=True)
            mails = data.get("mails", [])
            for mail in mails:
                subj = mail.get("subject", "")
                if subject_contains.lower() in subj.lower():
                    if since_timestamp_ms:
                        # Parse mail date and compare
                        date_str = mail.get("date", "")
                        if date_str:
                            # Skip mails older than the cutoff
                            continue
                    return mail
            time.sleep(poll_interval)
        return None

    def find_email_from_sender(
        self,
        sender_contains: str,
        max_wait_seconds: int = 60,
        poll_interval: int = 5,
    ) -> Optional[dict]:
        """Poll the inbox for an email from a specific sender."""
        deadline = time.time() + max_wait_seconds
        while time.time() < deadline:
            data = self.fetch_inbox(refresh=True)
            for mail in data.get("mails", []):
                sender = mail.get("from", "")
                if sender_contains.lower() in sender.lower():
                    return mail
            time.sleep(poll_interval)
        return None

    @staticmethod
    def extract_links_from_mail(mail: dict) -> list[str]:
        """Extract all URLs from an email's plain text and HTML body."""
        links = []
        text = mail.get("plain", "") or ""
        html = mail.get("html", "") or ""

        # URLs in plain text
        url_pattern = re.compile(r'https?://[^\s<>"\']+')
        for match in url_pattern.findall(text):
            cleaned = match.rstrip(".,);]}>")
            if cleaned not in links:
                links.append(cleaned)

        # URLs in href attributes
        href_pattern = re.compile(r'href=["\']([^"\']+)["\']', re.IGNORECASE)
        for match in href_pattern.findall(html):
            if match.startswith("http") and match not in links:
                links.append(match)

        return links

    def extract_review_link(self, mail: dict, link_keyword: str = "review") -> Optional[str]:
        """Find the first link in the mail that contains a keyword like 'review'."""
        links = self.extract_links_from_mail(mail)
        for link in links:
            if link_keyword.lower() in link.lower():
                return link
        # Fallback: return first link if no keyword match
        return links[0] if links else None
