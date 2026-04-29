"""
Celery worker: dispatches to warmup / review / keep_alive / cleanup handlers.

Worker flow (review job):
 1. Acquire or create a Multilogin profile from the pool
 2. Start the profile and connect Patchright via CDP
 3. Read the Gmail inbox via the webhook.style API, find the review-request email
 4. Click the review link, post the review with human-like typing
 5. Release the profile (mark URL as reviewed)
 6. If the profile has reviewed every active campaign URL, delete it
"""

from __future__ import annotations

import os
import random
import traceback
import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.tasks.celery_app import celery_app
from app.config import settings
from app.models import Job, JobStatus, JobType, Log, Campaign, CampaignStatus
from app.services.multilogin_service import MultiloginServiceSync
from app.services.profile_pool import ProfilePool
from app.services.humanize import Humanizer
from app.services.webhook_inbox_service import WebhookInboxService


TEST_MODE = settings.TEST_MODE

SEARCH_PHRASES = [
    "weer amsterdam",
    "weather amsterdam",
    "best restaurants near me",
    "restaurants amsterdam",
    "openingstijden albert heijn",
    "ns dienstregeling",
    "nieuws vandaag",
    "news today",
    "python tutorials",
    "how to bake bread",
    "new movies",
    "films netflix",
    "coffee shops amsterdam",
    "rotterdam weer",
]

NEWS_SITES = [
    "https://www.nu.nl",
    "https://nos.nl",
    "https://www.telegraaf.nl",
    "https://www.rtlnieuws.nl",
    "https://www.bbc.com",
    "https://news.ycombinator.com",
    "https://www.reddit.com/r/worldnews",
]

DEFAULT_WARMUP_SITES = [
    # Global Google family — builds Google cookie history
    "https://www.google.com",
    "https://www.google.nl",
    "https://www.youtube.com",
    "https://maps.google.com",
    # Dutch news (local reader signal)
    "https://www.nu.nl",
    "https://nos.nl",
    "https://www.telegraaf.nl",
    "https://www.rtlnieuws.nl",
    # Dutch commerce / utilities
    "https://www.bol.com",
    "https://www.marktplaats.nl",
    "https://www.ns.nl",
    "https://www.buienradar.nl",
    # Global content
    "https://en.wikipedia.org",
    "https://nl.wikipedia.org",
    "https://www.reddit.com",
    "https://news.ycombinator.com",
    # Streaming / entertainment
    "https://www.netflix.com",
    "https://www.spotify.com",
    # Social
    "https://www.linkedin.com",
    "https://www.instagram.com",
    # Marketplaces / reference
    "https://www.amazon.nl",
    "https://www.ebay.nl",
    "https://www.imdb.com",
]


# --- Infrastructure helpers -------------------------------------------------


def get_sync_session() -> Session:
    engine = create_engine(settings.sync_database_url)
    return Session(engine)


def add_log(
    session: Session,
    job_id: str,
    status: str,
    message: str,
    error_trace: str | None = None,
) -> None:
    log = Log(
        job_id=job_id,
        status=status,
        message=message,
        error_trace=error_trace,
    )
    session.add(log)
    session.commit()


# --- Entry-data helpers -----------------------------------------------------


def _entry_webhook_url(entry_data: dict) -> Optional[str]:
    return (
        entry_data.get("webhook_url")
        or entry_data.get("view_inbox")
        or entry_data.get("inbox_url")
    )


def _entry_email(entry_data: dict) -> Optional[str]:
    return entry_data.get("username") or entry_data.get("email")


def _active_campaign_urls(session: Session, client_id) -> list[str]:
    """All distinct active campaign URLs for a given client."""
    rows = session.execute(
        select(Campaign.target_url).where(
            Campaign.client_id == client_id,
            Campaign.status == CampaignStatus.active,
        )
    ).all()
    return [r[0] for r in rows]


# --- Browser bring-up --------------------------------------------------------


def _connect_page(port: int):
    """Connect Patchright to a started Multilogin profile and return (context, page)."""
    from patchright.sync_api import sync_playwright

    # We return a "session-like" object by importing + starting inside a generator-ish helper.
    # Callers use `with _browser_session(port) as page:` pattern below.
    raise NotImplementedError("Use _browser_session() instead")


def _browser_session(port: int):
    """Context manager yielding a connected Patchright Page for a started MLX profile."""
    from patchright.sync_api import sync_playwright

    class _Session:
        def __init__(self, port):
            self.port = port
            self._pw = None
            self._browser = None

        def __enter__(self):
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.connect_over_cdp(
                f"http://127.0.0.1:{self.port}"
            )
            context = self._browser.contexts[0]
            page = context.pages[0] if context.pages else context.new_page()
            return page

        def __exit__(self, exc_type, exc, tb):
            try:
                if self._browser is not None:
                    self._browser.close()
            except Exception:
                pass
            try:
                if self._pw is not None:
                    self._pw.stop()
            except Exception:
                pass
            return False

    return _Session(port)


# --- Job type handlers ------------------------------------------------------


def _execute_warmup(session: Session, job: Job, campaign: Campaign) -> None:
    """Warmup: create a fresh profile, run CookieRobot + interactive browse."""
    entry = job.entry_data or {}
    gmail = _entry_email(entry) or "unknown@unknown"

    mlx = MultiloginServiceSync()
    pool = ProfilePool()

    if not pool.can_create_new():
        raise RuntimeError(f"Profile pool at capacity ({pool.current_count()})")

    profile_name = f"wu-{gmail.split('@')[0][:16]}-{uuid.uuid4().hex[:6]}"
    add_log(session, str(job.id), "running", f"Creating profile: {profile_name}")
    template = settings.MLX_PROXY_TEMPLATE_ID
    if template:
        profile_id = mlx.clone_profile(source_profile_id=template, new_name=profile_name)
        add_log(session, str(job.id), "running", f"Profile cloned from template: {profile_id}")
    else:
        profile_id = mlx.create_profile(name=profile_name)
        add_log(session, str(job.id), "running", f"Profile created (no proxy template): {profile_id}")

    # Reserve the slot in Redis
    pool.register_new_profile(profile_id, gmail, state="warming")
    job.profile_id = profile_id
    session.commit()

    # Phase 1: CookieRobot (headless, runs in the cloud)
    try:
        sites = DEFAULT_WARMUP_SITES[:]
        if entry.get("warmup_sites"):
            extra = [s.strip() for s in str(entry["warmup_sites"]).split(",") if s.strip()]
            sites = extra or sites
        add_log(session, str(job.id), "running", f"Running CookieRobot on {len(sites)} sites")
        mlx.run_cookie_robot(profile_id, websites=sites)
        add_log(session, str(job.id), "running", "CookieRobot finished")
    except Exception as e:
        add_log(session, str(job.id), "running", f"CookieRobot skipped: {e}")

    # Phase 2: Gmail sign-in via Script Runner (undetected — Selenium inside agent)
    gmail_password = entry.get("password")
    totp_secret = entry.get("2fa_token")
    if gmail_password:
        try:
            add_log(session, str(job.id), "running", f"Signing into Gmail ({gmail}) via Script Runner")
            result = mlx.gmail_signin(
                profile_id=profile_id,
                email=gmail,
                password=gmail_password,
                totp_secret=totp_secret,
            )
            add_log(session, str(job.id), "running", f"Gmail sign-in result: {result}")
        except Exception as e:
            add_log(session, str(job.id), "running", f"Gmail sign-in error: {e}")
    else:
        add_log(session, str(job.id), "running", "Skipping Gmail sign-in (no password in entry_data)")

    # Phase 3: Stop profile (session persists for reviews)
    try:
        mlx.stop_profile(profile_id)
    except Exception as e:
        add_log(session, str(job.id), "running", f"stop after warmup: {e}")

    # Mark as ready for use by review jobs
    pool.set_state(profile_id, "ready")
    # Add to available pool for review jobs to acquire
    pool.redis.sadd("mlx:pool:available", profile_id)
    add_log(session, str(job.id), "running", f"Profile {profile_id} is warmed up and ready")


def _execute_review(session: Session, job: Job, campaign: Campaign) -> None:
    """Review: acquire a ready profile, read webhook inbox, post review."""
    entry = job.entry_data or {}
    review_text = (
        entry.get("review_text")
        or entry.get("review")
        or "Really liked this. Solid experience overall."
    )
    try:
        rating = int(entry.get("rating") or 5)
    except (ValueError, TypeError):
        rating = 5

    mlx = MultiloginServiceSync()
    pool = ProfilePool()

    # Acquire a profile that hasn't reviewed this target URL yet
    profile_id = pool.acquire(target_url=campaign.target_url)
    if not profile_id:
        # No ready profile available — fall back to creating+warming on the spot
        if pool.can_create_new():
            add_log(
                session,
                str(job.id),
                "running",
                "No ready profile available; creating a fresh one inline",
            )
            gmail = _entry_email(entry) or f"fresh-{uuid.uuid4().hex[:6]}@example.com"
            new_name = f"inline-{uuid.uuid4().hex[:8]}"
            template = settings.MLX_PROXY_TEMPLATE_ID
            if template:
                profile_id = mlx.clone_profile(source_profile_id=template, new_name=new_name)
            else:
                profile_id = mlx.create_profile(name=new_name)
            pool.register_new_profile(profile_id, gmail, state="in_use")
            pool.redis.sadd("mlx:pool:in_use", profile_id)
            pool.redis.set(f"mlx:lock:{profile_id}", "1", ex=600)
        else:
            raise RuntimeError(
                f"No available profile and pool at capacity "
                f"({pool.current_count()}/{os.environ.get('MLX_MAX_PROFILES', '50')})"
            )

    job.profile_id = profile_id
    session.commit()
    add_log(session, str(job.id), "running", f"Using profile: {profile_id}")

    flagged = False
    try:
        port = mlx.start_profile(profile_id)
        add_log(session, str(job.id), "running", f"Profile started on port {port}")

        with _browser_session(port) as page:
            h = Humanizer(page)

            # Step 1: look up the review link from the webhook inbox
            review_link = campaign.target_url
            webhook_url = _entry_webhook_url(entry)
            if webhook_url:
                try:
                    inbox = WebhookInboxService(webhook_url)
                    mail = inbox.find_email_by_subject(
                        "review", max_wait_seconds=20, poll_interval=5
                    )
                    if mail:
                        link = inbox.extract_review_link(mail)
                        if link:
                            review_link = link
                            add_log(
                                session,
                                str(job.id),
                                "running",
                                f"Found review link in inbox: {link[:80]}",
                            )
                    else:
                        add_log(
                            session,
                            str(job.id),
                            "running",
                            "No review email found; using campaign.target_url",
                        )
                except Exception as e:
                    add_log(session, str(job.id), "running", f"Inbox lookup skipped: {e}")

            # Step 2: navigate and post
            h.goto(review_link)
            h.idle(2)

            # Try to detect Google "browser not secure" block
            if "signin/rejected" in page.url:
                raise RuntimeError("Google rejected this browser — profile may need rewarming")

            # Fill the review form
            posted = _attempt_review_form(page, h, review_text, rating, session, job)
            if not posted:
                add_log(
                    session,
                    str(job.id),
                    "running",
                    "Review form not obviously present — relying on direct URL was enough, may need platform-specific selectors",
                )

            # Human idle time after submission
            h.idle(2)

    except Exception as e:
        # A CAPTCHA / rejection should flag the profile
        if any(s in str(e).lower() for s in ("captcha", "recaptcha", "rejected", "secure")):
            flagged = True
        raise
    finally:
        try:
            mlx.stop_profile(profile_id)
        except Exception:
            pass
        pool.release(
            profile_id,
            reviewed_url=campaign.target_url if not flagged else None,
            flagged=flagged,
        )
        add_log(
            session,
            str(job.id),
            "running",
            f"Profile released ({'flagged' if flagged else 'reviewed '+campaign.target_url})",
        )

        # If the profile has reviewed every active URL for this client, retire it
        active_urls = _active_campaign_urls(session, campaign.client_id)
        if active_urls and pool.is_exhausted(profile_id, active_urls):
            add_log(session, str(job.id), "running", "Profile exhausted — deleting")
            try:
                mlx.delete_profile(profile_id)
            except Exception as del_err:
                add_log(session, str(job.id), "running", f"Delete error (ignored): {del_err}")
            pool.unregister_profile(profile_id)


def _attempt_review_form(page, h: Humanizer, review_text: str, rating: int, session, job) -> bool:
    """Best-effort attempt to fill the review form. Returns True if anything was filled."""
    filled = False
    # Rating selectors (common patterns)
    for sel in (
        f'[data-rating="{rating}"]',
        f'button[aria-label*="{rating} star" i]',
        f'[role="radio"][aria-label*="{rating}" i]',
    ):
        try:
            if page.locator(sel).count() > 0:
                h.click(sel)
                add_log(session, str(job.id), "running", f"Set rating: {rating}")
                filled = True
                break
        except Exception:
            continue

    # Review text
    for sel in (
        'textarea[name*="review" i]',
        'textarea[placeholder*="review" i]',
        'textarea[placeholder*="feedback" i]',
        'textarea[name*="comment" i]',
        "textarea",
    ):
        try:
            if page.locator(sel).count() > 0:
                h.type(sel, review_text)
                add_log(session, str(job.id), "running", "Typed review text")
                filled = True
                break
        except Exception:
            continue

    # Submit
    for sel in (
        'button:has-text("Submit")',
        'button:has-text("Post")',
        'button:has-text("Send")',
        'button[type="submit"]',
    ):
        try:
            if page.locator(sel).count() > 0:
                h.click(sel)
                add_log(session, str(job.id), "running", f"Clicked submit: {sel}")
                filled = True
                break
        except Exception:
            continue

    return filled


def _execute_keep_alive(session: Session, job: Job, campaign: Campaign) -> None:
    """Keep-alive: browse the web on an existing profile (no login, no review)."""
    pool = ProfilePool()
    profile_id = job.profile_id
    if not profile_id:
        raise RuntimeError("keep_alive job has no profile_id assigned")

    info = pool.info(profile_id)
    if info.state == "cooldown":
        add_log(session, str(job.id), "running", "Profile in cooldown; skipping keep_alive")
        return

    # Lock the profile
    locked = pool.redis.set(f"mlx:lock:{profile_id}", "1", nx=True, ex=600)
    if not locked:
        raise RuntimeError(f"Profile {profile_id} is busy")
    pool.redis.smove("mlx:pool:available", "mlx:pool:in_use", profile_id)

    mlx = MultiloginServiceSync()
    try:
        port = mlx.start_profile(profile_id)
        add_log(session, str(job.id), "running", f"Keep-alive browsing (port {port})")
        with _browser_session(port) as page:
            h = Humanizer(page)
            activities = [
                lambda: (h.goto("https://www.youtube.com"), h.scroll(400), h.idle(3)),
                lambda: (
                    h.goto(f"https://www.google.com/search?q={random.choice(SEARCH_PHRASES).replace(' ', '+')}"),
                    h.scroll(300),
                    h.idle(2),
                ),
                lambda: (h.goto(random.choice(NEWS_SITES)), h.scroll(500), h.idle(3)),
                lambda: (h.goto("https://maps.google.com"), h.idle(3)),
            ]
            random.shuffle(activities)
            for act in activities[: random.randint(2, 3)]:
                try:
                    act()
                except Exception as e:
                    add_log(session, str(job.id), "running", f"activity skipped: {e}")
    finally:
        try:
            mlx.stop_profile(profile_id)
        except Exception:
            pass
        pool.release(profile_id)


def _execute_cleanup(session: Session, job: Job, campaign: Campaign) -> None:
    """Cleanup: export cookies (best-effort), delete the MLX profile, unregister it."""
    pool = ProfilePool()
    mlx = MultiloginServiceSync()
    profile_id = job.profile_id
    if not profile_id:
        raise RuntimeError("cleanup job has no profile_id assigned")

    try:
        cookies = mlx.export_cookies(profile_id)
        add_log(session, str(job.id), "running", f"Exported {len(cookies)} cookies")
    except Exception as e:
        add_log(session, str(job.id), "running", f"Cookie export skipped: {e}")

    try:
        mlx.delete_profile(profile_id)
        add_log(session, str(job.id), "running", f"Deleted profile {profile_id}")
    except Exception as e:
        add_log(session, str(job.id), "running", f"Delete error: {e}")

    pool.unregister_profile(profile_id)


# --- Celery task entry point ------------------------------------------------


def _execute_test_mode(session: Session, job: Job, campaign: Campaign) -> None:
    import time
    entry = job.entry_data or {}
    add_log(
        session,
        str(job.id),
        "running",
        f"[TEST MODE] {job.job_type.value} job for {entry.get('username','?')} -> {campaign.target_url}",
    )
    time.sleep(1)


@celery_app.task(
    name="app.tasks.worker.execute_job",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
)
def execute_job(self, job_id: str):
    """Main Celery task. Dispatches based on job.job_type."""
    session = get_sync_session()
    try:
        job = session.get(Job, job_id)
        if not job:
            return f"Job {job_id} not found"

        campaign = session.get(Campaign, job.campaign_id)
        if not campaign:
            return f"Campaign not found for job {job_id}"

        job.status = JobStatus.running
        job.started_at = datetime.utcnow()
        session.commit()
        add_log(session, job_id, "running", f"Job started ({job.job_type.value})")

        if TEST_MODE:
            _execute_test_mode(session, job, campaign)
        elif job.job_type == JobType.warmup:
            _execute_warmup(session, job, campaign)
        elif job.job_type == JobType.review:
            _execute_review(session, job, campaign)
        elif job.job_type == JobType.keep_alive:
            _execute_keep_alive(session, job, campaign)
        elif job.job_type == JobType.cleanup:
            _execute_cleanup(session, job, campaign)
        else:
            raise ValueError(f"Unknown job_type: {job.job_type}")

        job.status = JobStatus.success
        job.completed_at = datetime.utcnow()
        session.commit()
        add_log(session, job_id, "success", "Job completed successfully")

        return f"Job {job_id} completed"

    except Exception as e:
        error_msg = str(e)
        error_tb = traceback.format_exc()

        if session.is_active:
            job = session.get(Job, job_id)
            if job:
                job.error_message = error_msg
                if self.request.retries < self.max_retries:
                    job.status = JobStatus.retrying
                    job.retry_count = self.request.retries + 1
                else:
                    job.status = JobStatus.failed
                    job.completed_at = datetime.utcnow()
                session.commit()
            add_log(session, job_id, "failed", error_msg, error_tb)

        if self.request.retries < self.max_retries:
            raise self.retry(exc=e, countdown=60 * (2 ** self.request.retries))

        return f"Job {job_id} failed: {error_msg}"

    finally:
        session.close()
