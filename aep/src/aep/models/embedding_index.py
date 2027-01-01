"""`EmbeddingIndex`: nearest neighbours over `(key, text)` pairs (05 §3.6) — nothing in it knows about
intents, so the semantic adapter can reuse it for verified queries (05 §9.1).

- **Vectors** come from `ModelGateway.embed` in batches of 96 and are cached in process by
  `sha256(profile + "\\n" + text)`, so a new registry revision embeds only the texts it adds. The cache
  holds at
  most 50 000 vectors.
- **The build** runs under a system call context (tenant `_platform`, purpose `embed`, no request id) and its
  own system budget scope: whoever's request happened to trigger it is not charged for pack content, and a
  request's own tracker is back, untouched, when it ends.
- **Search** is exhaustive: L2-normalised `float32` rows in one matrix, similarity a matrix-vector product.
  10 000 examples at 1 024 dimensions is about 40 MB and well under a millisecond a query.
- **Failure** is not an error. A build or a query that fails returns `None`, logs one warning a minute,
and the
  index is not tried again for 60 seconds; the caller carries on without similarity. The one thing that is
  raised is the *request's* budget running out, because that is the request's own failure.

The texts of one index are one classification (`internal` for pack examples); the query is charged to the
request, whose classification the caller states.
"""

import asyncio
import hashlib
from collections import OrderedDict
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Final

import numpy as np
import structlog
from numpy.typing import NDArray

from aep.common.budget import BudgetTracker, budget_scope
from aep.common.clock import Clock
from aep.common.errors import PlatformError
from aep.common.types import Classification
from aep.models.ports import ModelCallContext, ModelGateway

_log = structlog.get_logger(__name__)

BATCH_SIZE: Final = 96
CACHE_LIMIT: Final = 50_000
RETRY_AFTER: Final = timedelta(seconds=60)
LOG_EVERY: Final = timedelta(seconds=60)
PLATFORM_TENANT: Final = "_platform"
Vector = NDArray[np.float32]
Neighbours = list[tuple[str, str, float]]  # (key, text, score), best first


def system_context() -> ModelCallContext:
    """The context of a call the platform makes on its own account. Its row is stored under `_platform`."""
    digest = hashlib.sha256(f"{PLATFORM_TENANT}:system".encode()).hexdigest()[:16]
    return ModelCallContext(tenant_id=PLATFORM_TENANT, subject_ref=digest, purpose="embed")


class VectorCache:
    """Process-wide in production, a fresh one in a test. Least recently used goes first."""

    def __init__(self, limit: int = CACHE_LIMIT) -> None:
        self._limit = limit
        self._rows: OrderedDict[str, Vector] = OrderedDict()

    @staticmethod
    def key(profile: str, text: str) -> str:
        return hashlib.sha256(f"{profile}\n{text}".encode()).hexdigest()

    def get(self, key: str) -> Vector | None:
        row = self._rows.get(key)
        if row is not None:
            self._rows.move_to_end(key)
        return row

    def put(self, key: str, row: Vector) -> None:
        self._rows[key] = row
        self._rows.move_to_end(key)
        while len(self._rows) > self._limit:
            self._rows.popitem(last=False)

    def __len__(self) -> int:
        return len(self._rows)

    def clear(self) -> None:
        self._rows.clear()


DEFAULT_CACHE: Final = VectorCache()


def _normalised(vectors: Sequence[Sequence[float]]) -> Vector:
    matrix: Vector = np.asarray(vectors, dtype=np.float32)
    if matrix.ndim != 2:
        raise ValueError("the embeddings are not a matrix")
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return np.asarray(matrix / np.where(norms == 0, 1.0, norms), dtype=np.float32)


class EmbeddingIndex:
    def __init__(
        self,
        profile: str,
        items: Sequence[tuple[str, str]],
        *,
        clock: Clock,
        cache: VectorCache | None = None,
        document_classification: Classification = "internal",
        query_classification: Classification = "internal",
    ) -> None:
        self._profile = profile
        self._items = list(items)
        self._clock = clock
        self._cache = DEFAULT_CACHE if cache is None else cache
        self._doc_class = document_classification
        self._query_class = query_classification
        self._matrix: Vector | None = None
        self._lock = asyncio.Lock()
        self._retry_at: datetime | None = None
        self._last_logged: datetime | None = None

    @property
    def items(self) -> list[tuple[str, str]]:
        return list(self._items)

    @property
    def built(self) -> bool:
        return self._matrix is not None

    def _failed(self, where: str, exc: Exception) -> None:
        now = self._clock.now()
        self._retry_at = now + RETRY_AFTER
        if self._last_logged is None or now - self._last_logged >= LOG_EVERY:
            self._last_logged = now
            code = exc.code if isinstance(exc, PlatformError) else type(exc).__name__
            _log.warning("embedding_index.unavailable", profile=self._profile, where=where, error=code)

    async def build(self, gateway: ModelGateway) -> None:
        """Embed every text not already cached and assemble the matrix. Raises on failure; `nearest` is the
        method that turns a failure into `None`. Concurrent callers wait for one build."""
        async with self._lock:
            if self._matrix is not None:
                return
            keys = [VectorCache.key(self._profile, text) for _, text in self._items]
            missing = list(dict.fromkeys(k for k in keys if self._cache.get(k) is None))
            texts = {VectorCache.key(self._profile, t): t for _, t in self._items}
            async with budget_scope(BudgetTracker.system()):
                for start in range(0, len(missing), BATCH_SIZE):
                    batch = missing[start : start + BATCH_SIZE]
                    rows = await gateway.embed(
                        [texts[k] for k in batch],
                        self._profile,
                        system_context(),
                        data_classification=self._doc_class,
                    )
                    if len(rows) != len(batch):
                        raise ValueError("the gateway returned a different number of embeddings")
                    for key, row in zip(batch, _normalised(rows), strict=True):
                        self._cache.put(key, row)
            if not self._items:
                self._matrix = np.zeros((0, 0), dtype=np.float32)
                return
            self._matrix = np.vstack([self._row(k) for k in keys])

    def _row(self, key: str) -> Vector:
        row = self._cache.get(key)
        if row is None:  # evicted between the embedding and now: a cache smaller than the index
            raise ValueError("a vector was evicted before the matrix was built")
        return row

    async def nearest(
        self, text: str, k: int, gateway: ModelGateway, ctx: ModelCallContext
    ) -> Neighbours | None:
        """The `k` most similar texts, best first; `[]` for an empty index; `None` when similarity is
        unavailable. The query is embedded once, under the caller's context."""
        now = self._clock.now()
        if self._retry_at is not None and now < self._retry_at:
            return None
        try:
            if self._matrix is None:
                await self.build(gateway)
            matrix = self._matrix
            assert matrix is not None
            if not self._items:
                return []
            raw = await gateway.embed(
                [text], self._profile, ctx, input_type="query", data_classification=self._query_class
            )
            query = _normalised(raw)[0]
            if query.shape[0] != matrix.shape[1]:
                raise ValueError("the query and the index differ in dimension")
        except PlatformError as exc:
            if exc.code == "budget.exhausted":
                raise
            self._failed("nearest", exc)
            return None
        except Exception as exc:
            self._failed("nearest", exc)
            return None
        self._retry_at = None
        scores = matrix @ query
        order = np.argsort(-scores, kind="stable")[: max(0, k)]
        return [(self._items[i][0], self._items[i][1], float(scores[i])) for i in order]
