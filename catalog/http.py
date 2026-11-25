"""Shared process-wide pacing and bounded, server-aware retry delays."""
import random
import threading
import time
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

_LOCK = threading.Lock()
_NEXT = {}
MAX_WAIT = 300


def retry_delay(attempt, headers=None):
    value = (headers or {}).get('Retry-After', '')
    try:
        delay = float(value)
    except (ValueError, TypeError):
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError):
            delay = 0
    return max(10 * 2 ** attempt + random.uniform(0, 3), delay)


def cooldown(url, seconds):
    host = urlsplit(url).netloc.lower()
    with _LOCK:
        _NEXT[host] = max(_NEXT.get(host, 0), time.monotonic() + seconds)


def pace(url, interval=1):
    host = urlsplit(url).netloc.lower()
    while True:
        with _LOCK:
            now = time.monotonic()
            wait = max(0, _NEXT.get(host, 0) - now)
            if wait > MAX_WAIT:
                raise ValueError(f'{host}: server cooldown exceeds {MAX_WAIT}s; retry later')
            if not wait:
                _NEXT[host] = now + interval
                return
        # Another request may extend the cooldown while we sleep; recheck it.
        time.sleep(wait)
