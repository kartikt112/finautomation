"""
Scheduler service.

Beat-driven orchestration:
  - generate_daily_jobs: runs at 00:05 daily, creates review jobs for active campaigns
  - schedule_lifecycle_for_job: when a review job is created, also schedule its
    follow-on keep_alive + cleanup jobs on subsequent days.
  - get_pending_jobs_for_now: runs every 5 min, queues any pending jobs that are due.
"""

from datetime import datetime, timedelta, date
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.config import settings
from app.models import Campaign, Job, JobStatus, JobType, CampaignStatus
from app.utils.randomizer import generate_random_times, pick_random_entry


DUTCH_TZ = ZoneInfo("Europe/Amsterdam")


def get_sync_session() -> Session:
    engine = create_engine(settings.sync_database_url)
    return Session(engine)


def _random_time_on_day(target_day: date) -> datetime:
    """Return a single random time within the scheduling window on the given day."""
    times = generate_random_times(target_day, count=1)
    return times[0] if times else datetime.combine(target_day, datetime.min.time(), tzinfo=DUTCH_TZ)


def _schedule_lifecycle_jobs(
    session: Session,
    campaign: Campaign,
    review_job: Job,
) -> int:
    """Given a freshly-created review job, schedule its post-review lifecycle:

      Day +1, +3, +5: keep_alive
      Day +7:        cleanup

    Returns the number of follow-on jobs created.
    """
    created = 0
    review_day = review_job.scheduled_time.date()
    entry = review_job.entry_data or {}

    # Keep-alive jobs
    for offset in (1, 3, 5):
        t = _random_time_on_day(review_day + timedelta(days=offset))
        j = Job(
            campaign_id=campaign.id,
            scheduled_time=t,
            status=JobStatus.pending,
            entry_data=entry,
            job_type=JobType.keep_alive,
            # profile_id will be set when the review job actually runs & acquires one.
            # At keep_alive runtime, we'll look up the review job for this entry to find the profile.
        )
        session.add(j)
        created += 1

    # Cleanup on day +7
    t = _random_time_on_day(review_day + timedelta(days=7))
    j = Job(
        campaign_id=campaign.id,
        scheduled_time=t,
        status=JobStatus.pending,
        entry_data=entry,
        job_type=JobType.cleanup,
    )
    session.add(j)
    created += 1
    return created


def generate_daily_jobs() -> int:
    """Celery Beat entry point. Creates the day's review jobs for every active campaign."""
    session = get_sync_session()
    today = datetime.now(DUTCH_TZ).date()

    try:
        campaigns = session.execute(
            select(Campaign).where(
                Campaign.status == CampaignStatus.active,
                Campaign.start_date <= today,
                Campaign.end_date >= today,
            )
        ).scalars().all()

        total_created = 0
        for campaign in campaigns:
            if not campaign.excel_data:
                continue

            # Idempotency: skip if review jobs already exist for today
            day_start = datetime.combine(today, datetime.min.time())
            day_end = datetime.combine(today, datetime.max.time())
            existing = session.execute(
                select(Job).where(
                    Job.campaign_id == campaign.id,
                    Job.job_type == JobType.review,
                    Job.scheduled_time >= day_start,
                    Job.scheduled_time <= day_end,
                )
            ).scalars().all()
            if existing:
                continue

            times = generate_random_times(today)
            for scheduled_time in times:
                entry = pick_random_entry(campaign.excel_data)
                review_job = Job(
                    campaign_id=campaign.id,
                    scheduled_time=scheduled_time,
                    status=JobStatus.pending,
                    entry_data=entry,
                    job_type=JobType.review,
                )
                session.add(review_job)
                session.flush()  # get the review job id
                total_created += 1
                total_created += _schedule_lifecycle_jobs(session, campaign, review_job)

        # Expire campaigns whose end date has passed
        expired = session.execute(
            select(Campaign).where(
                Campaign.status == CampaignStatus.active,
                Campaign.end_date < today,
            )
        ).scalars().all()
        for campaign in expired:
            campaign.status = CampaignStatus.completed

        session.commit()
        return total_created
    finally:
        session.close()


def get_pending_jobs_for_now() -> list[str]:
    """Job IDs that are pending and due now (or earlier). Also marks them as queued."""
    session = get_sync_session()
    try:
        now = datetime.now(DUTCH_TZ)
        jobs = session.execute(
            select(Job).where(
                Job.status == JobStatus.pending,
                Job.scheduled_time <= now,
            )
        ).scalars().all()

        job_ids: list[str] = []
        for job in jobs:
            job.status = JobStatus.queued
            job_ids.append(str(job.id))

        session.commit()
        return job_ids
    finally:
        session.close()
