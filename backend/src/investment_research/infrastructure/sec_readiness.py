"""Short-lived local delivery signal. Never used as durable import state."""

from hashlib import sha256

from redis import Redis
from redis.exceptions import RedisError

from investment_research.modules.delivery.contracts import OUTBOX_REPAIR_INTERVAL_SECONDS
from investment_research.modules.sec.html_transfer import MAX_HTML
from investment_research.settings_models import SecClientSettings

TTL = 2 * OUTBOX_REPAIR_INTERVAL_SECONDS
KEY = "investment-research:sec:local-pdf-worker:v1"


class SecDeliverySignal:
    """One local worker service per broker. Only a matching recent repair tick counts."""

    def __init__(
        self, redis: Redis, client: SecClientSettings, upload_limit: int, *, html: bool = False
    ) -> None:
        self._redis = redis
        self.html_max_bytes = min(upload_limit, MAX_HTML) if html else None
        formats = "pdf+html" if html else "pdf"
        self._expected = sha256(
            f"m1:{formats}:{upload_limit}:{client.contact_email}".encode()
        ).digest()

    def renew(self) -> None:
        try:
            self._redis.set(KEY, self._expected, ex=TTL)
        except RedisError:
            # Missing renewals expire. Do not retry an already completed outbox sweep.
            return

    def ready(self) -> bool:
        try:
            return self._redis.get(KEY) == self._expected
        except RedisError:
            return False
