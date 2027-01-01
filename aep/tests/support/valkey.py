"""The Valkey a test talks to: database 15 of the Compose instance, never the one the running platform uses.

The platform's own rate-limit buckets and caches are in database 0 under keys that a test's would also
build (`aep:acme:ratelimit:user:<sub>`), and a test's clock is fixed in the past: sharing a database would
let one corrupt the other. A test that needs Valkey gets a clean database 15; one that finds none gets a
rate limiter that fails open, which is what the platform does too.
"""

from urllib.parse import urlsplit, urlunsplit

from redis.asyncio import Redis
from redis.exceptions import RedisError

TEST_DATABASE = 15


def valkey_test_url(url: str) -> str:
    """`url` pointed at the test database."""
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{TEST_DATABASE}"))


async def flush_test_valkey(url: str) -> bool:
    """Empty the test database. False when Valkey cannot be reached (the stack is down)."""
    client = Redis.from_url(valkey_test_url(url), socket_connect_timeout=1, socket_timeout=1)
    try:
        await client.flushdb()
        return True
    except (RedisError, OSError, TimeoutError):
        return False
    finally:
        await client.aclose()
