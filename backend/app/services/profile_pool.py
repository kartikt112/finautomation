"""
Profile Pool: Redis-backed LRU pool of Multilogin X browser profiles.

Responsibilities:
  - Cap the number of live profiles at MLX_MAX_PROFILES (default 50).
  - Hand out profiles to workers atomically (no two workers on the same profile).
  - Remember which URLs each profile has already reviewed (1 profile = 1 Gmail, review each URL once).
  - Cool down flagged profiles for a configurable time.
  - Self-heal: recover profiles locked by crashed workers (distributed lock with TTL).

Redis key layout (all under prefix "mlx:"):
  mlx:pool:count                      INT — total live profile count
  mlx:pool:available                  SET of profile_ids eligible to acquire
  mlx:pool:in_use                     SET of profile_ids currently locked by a worker
  mlx:profile:{pid}:gmail             STRING — email address bound to this profile
  mlx:profile:{pid}:state             STRING — fresh|warming|ready|in_use|cooldown|flagged
  mlx:profile:{pid}:reviewed          SET of target URLs already reviewed
  mlx:profile:{pid}:last_used         INT (unix ts)
  mlx:profile:{pid}:cooldown_until    INT (unix ts) — when cooldown expires
  mlx:lock:{pid}                      STRING "1" EX 600 — distributed worker lock
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Optional

import redis

from app.config import settings


MAX_PROFILES = int(os.environ.get("MLX_MAX_PROFILES", "50"))
LOCK_TTL_SECONDS = int(os.environ.get("POOL_LOCK_TTL_SECONDS", "600"))
COOLDOWN_HOURS = int(os.environ.get("POOL_COOLDOWN_HOURS", "24"))

KEY_COUNT = "mlx:pool:count"
KEY_AVAILABLE = "mlx:pool:available"
KEY_IN_USE = "mlx:pool:in_use"


def _pkey(pid: str, suffix: str) -> str:
    return f"mlx:profile:{pid}:{suffix}"


def _lock_key(pid: str) -> str:
    return f"mlx:lock:{pid}"


@dataclass
class ProfileInfo:
    profile_id: str
    gmail: Optional[str]
    state: Optional[str]
    last_used: Optional[int]
    reviewed: set[str]


class ProfilePool:
    """Redis-backed LRU pool with distributed locking."""

    def __init__(self, redis_url: Optional[str] = None):
        self.redis = redis.Redis.from_url(
            redis_url or settings.REDIS_URL, decode_responses=True
        )

    # ---- Capacity management ------------------------------------------------

    def current_count(self) -> int:
        return int(self.redis.get(KEY_COUNT) or 0)

    def can_create_new(self) -> bool:
        return self.current_count() < MAX_PROFILES

    def register_new_profile(self, profile_id: str, gmail: str, state: str = "fresh") -> bool:
        """Register a newly-created profile. Returns True on success, False if the cap is hit.

        Uses a pipeline + INCR for atomicity. If we go over the cap, we roll it back
        (best effort — worst case another worker's call will also go over; caller should
        check can_create_new() before creating).
        """
        with self.redis.pipeline() as pipe:
            pipe.incr(KEY_COUNT)
            pipe.sadd(KEY_AVAILABLE, profile_id)
            pipe.set(_pkey(profile_id, "gmail"), gmail)
            pipe.set(_pkey(profile_id, "state"), state)
            pipe.set(_pkey(profile_id, "last_used"), int(time.time()))
            results = pipe.execute()
        new_count = int(results[0])
        if new_count > MAX_PROFILES:
            # Roll back
            self.unregister_profile(profile_id)
            return False
        return True

    def unregister_profile(self, profile_id: str) -> None:
        """Remove all traces of a profile (called after MLX delete_profile)."""
        with self.redis.pipeline() as pipe:
            pipe.decr(KEY_COUNT)
            pipe.srem(KEY_AVAILABLE, profile_id)
            pipe.srem(KEY_IN_USE, profile_id)
            pipe.delete(
                _pkey(profile_id, "gmail"),
                _pkey(profile_id, "state"),
                _pkey(profile_id, "last_used"),
                _pkey(profile_id, "cooldown_until"),
                _pkey(profile_id, "reviewed"),
                _lock_key(profile_id),
            )
            pipe.execute()
        # Don't allow negative counts
        if self.current_count() < 0:
            self.redis.set(KEY_COUNT, 0)

    # ---- Acquisition ------------------------------------------------------

    def acquire(self, target_url: str = "") -> Optional[str]:
        """Pick an LRU-available profile that hasn't reviewed this URL yet, and lock it.

        Concurrency safety: multiple workers may pick the same candidate, but only the
        first will win the `SET NX EX` race. Others transparently retry with the next best
        candidate. Returns the locked profile_id, or None if nothing is available.
        """
        now = int(time.time())
        candidates = list(self.redis.smembers(KEY_AVAILABLE) or set())

        # Filter out cooldown + already-reviewed profiles
        eligible: list[tuple[int, str]] = []
        for pid in candidates:
            cooldown_until = int(self.redis.get(_pkey(pid, "cooldown_until")) or 0)
            if cooldown_until > now:
                continue
            if target_url and self.redis.sismember(_pkey(pid, "reviewed"), target_url):
                continue
            last_used = int(self.redis.get(_pkey(pid, "last_used")) or 0)
            eligible.append((last_used, pid))

        # Sort LRU (oldest first)
        eligible.sort()

        for _, pid in eligible:
            # SET NX EX — atomic lock acquisition
            locked = self.redis.set(_lock_key(pid), "1", nx=True, ex=LOCK_TTL_SECONDS)
            if not locked:
                continue  # someone else got it, try next
            # We won the lock — move from available to in_use and update state
            with self.redis.pipeline() as pipe:
                pipe.smove(KEY_AVAILABLE, KEY_IN_USE, pid)
                pipe.set(_pkey(pid, "state"), "in_use")
                pipe.set(_pkey(pid, "last_used"), now)
                pipe.execute()
            return pid

        return None

    def release(
        self,
        profile_id: str,
        *,
        reviewed_url: Optional[str] = None,
        flagged: bool = False,
    ) -> None:
        """Return a profile to the pool.

        - If reviewed_url is set, it's added to the profile's reviewed set (prevents re-reviewing).
        - If flagged=True, the profile goes into cooldown instead of back to available.
        """
        now = int(time.time())
        with self.redis.pipeline() as pipe:
            pipe.srem(KEY_IN_USE, profile_id)
            pipe.delete(_lock_key(profile_id))
            pipe.set(_pkey(profile_id, "last_used"), now)
            if reviewed_url:
                pipe.sadd(_pkey(profile_id, "reviewed"), reviewed_url)
            if flagged:
                until = now + COOLDOWN_HOURS * 3600
                pipe.set(_pkey(profile_id, "cooldown_until"), until)
                pipe.set(_pkey(profile_id, "state"), "cooldown")
                # Keep it OUT of available until cooldown expires
            else:
                pipe.sadd(KEY_AVAILABLE, profile_id)
                pipe.set(_pkey(profile_id, "state"), "ready")
            pipe.execute()

    def set_state(self, profile_id: str, state: str) -> None:
        self.redis.set(_pkey(profile_id, "state"), state)

    # ---- Query helpers ------------------------------------------------------

    def info(self, profile_id: str) -> ProfileInfo:
        gmail = self.redis.get(_pkey(profile_id, "gmail"))
        state = self.redis.get(_pkey(profile_id, "state"))
        last_used = self.redis.get(_pkey(profile_id, "last_used"))
        reviewed = self.redis.smembers(_pkey(profile_id, "reviewed")) or set()
        return ProfileInfo(
            profile_id=profile_id,
            gmail=gmail,
            state=state,
            last_used=int(last_used) if last_used else None,
            reviewed=set(reviewed),
        )

    def all_profiles(self) -> list[str]:
        a = self.redis.smembers(KEY_AVAILABLE) or set()
        b = self.redis.smembers(KEY_IN_USE) or set()
        return list(a | b)

    def has_reviewed(self, profile_id: str, target_url: str) -> bool:
        return bool(
            self.redis.sismember(_pkey(profile_id, "reviewed"), target_url)
        )

    def is_exhausted(self, profile_id: str, active_urls: list[str]) -> bool:
        """True if this profile has reviewed every active campaign URL."""
        if not active_urls:
            return False
        reviewed = self.redis.smembers(_pkey(profile_id, "reviewed")) or set()
        return all(url in reviewed for url in active_urls)

    # ---- Maintenance --------------------------------------------------------

    def recover_stuck(self) -> list[str]:
        """Find profiles in the in_use set whose lock has expired (worker crashed)
        and move them back to available. Returns the list of recovered IDs.
        """
        recovered: list[str] = []
        in_use = self.redis.smembers(KEY_IN_USE) or set()
        for pid in in_use:
            if not self.redis.exists(_lock_key(pid)):
                self.redis.smove(KEY_IN_USE, KEY_AVAILABLE, pid)
                self.redis.set(_pkey(pid, "state"), "ready")
                recovered.append(pid)
        return recovered

    def recover_cooldown(self) -> list[str]:
        """Find profiles whose cooldown has expired and return them to available."""
        recovered: list[str] = []
        now = int(time.time())
        for pid in self.all_profiles():
            state = self.redis.get(_pkey(pid, "state"))
            if state != "cooldown":
                continue
            until = int(self.redis.get(_pkey(pid, "cooldown_until")) or 0)
            if until and until <= now:
                self.redis.sadd(KEY_AVAILABLE, pid)
                self.redis.set(_pkey(pid, "state"), "ready")
                self.redis.delete(_pkey(pid, "cooldown_until"))
                recovered.append(pid)
        return recovered

    def reset(self) -> None:
        """Wipe all pool state. Useful for tests / fresh starts."""
        keys = self.redis.keys("mlx:*")
        if keys:
            self.redis.delete(*keys)
