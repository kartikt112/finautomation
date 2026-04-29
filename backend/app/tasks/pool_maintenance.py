"""
Celery task that periodically maintains the Multilogin profile pool:
- Recovers profiles stuck in `in_use` whose lock expired (crashed workers)
- Promotes profiles out of cooldown after 24h
"""

from __future__ import annotations

from app.tasks.celery_app import celery_app
from app.services.profile_pool import ProfilePool


@celery_app.task(name="app.tasks.pool_maintenance.maintain_pool")
def maintain_pool() -> dict:
    """Run every 15 minutes via Celery Beat. See celery_app.py beat_schedule."""
    pool = ProfilePool()
    stuck = pool.recover_stuck()
    cooled = pool.recover_cooldown()
    return {
        "stuck_recovered": stuck,
        "cooldown_recovered": cooled,
        "total_profiles": pool.current_count(),
    }
