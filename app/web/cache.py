"""ElastiCache / Redis helpers for product catalog caching."""

from __future__ import annotations

import json
import logging
from typing import Any

import redis

from config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()

_client: redis.Redis | None = None


def get_redis() -> redis.Redis | None:
    global _client
    if _client is not None:
        return _client
    try:
        _client = redis.from_url(settings.redis_url, decode_responses=True)
        _client.ping()
        return _client
    except Exception as exc:  # noqa: BLE001 — degrade gracefully without cache
        logger.warning("Redis unavailable, continuing without cache: %s", exc)
        _client = None
        return None


def cache_get(key: str) -> Any | None:
    client = get_redis()
    if not client:
        return None
    try:
        raw = client.get(key)
        return json.loads(raw) if raw else None
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache_get failed: %s", exc)
        return None


def cache_set(key: str, value: Any, ttl: int | None = None) -> None:
    client = get_redis()
    if not client:
        return
    try:
        client.setex(key, ttl or settings.cache_ttl_seconds, json.dumps(value))
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache_set failed: %s", exc)


def cache_delete(key: str) -> None:
    client = get_redis()
    if not client:
        return
    try:
        client.delete(key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("cache_delete failed: %s", exc)
