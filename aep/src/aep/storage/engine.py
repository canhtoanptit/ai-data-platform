"""The connection pools of the platform's database roles (03 §1.2).

Three standing pools — runtime (`aep_app`), control (`aep_control`), ops (`aep_ops`, the bypass role) — and
the purge role's, which is made on first use: only `aep tenants purge` ever asks for it, and outside
`dev`/`test` only the one-off job that runs a purge has its URL (02 §19). Connections are opened lazily;
making an `Engines` touches no network.
"""

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from aep.common.errors import PlatformError
from aep.common.settings import Settings


class Engines:
    def __init__(self, settings: Settings) -> None:
        # A runaway query on the request path ends instead of starving the pool. The control and ops pools
        # carry no limit: migrations, administration and sweeps run long (04 §9.4).
        self.runtime: AsyncEngine = create_async_engine(
            settings.db_runtime_url,
            connect_args={"server_settings": {"statement_timeout": str(settings.db_statement_timeout_ms)}},
        )
        self.control: AsyncEngine = create_async_engine(settings.db_control_url)
        self.ops: AsyncEngine = create_async_engine(settings.db_ops_url)
        self._purge_url = settings.db_purge_url
        self._purge: AsyncEngine | None = None

    @property
    def purge(self) -> AsyncEngine:
        if self._purge is None:
            if not self._purge_url:
                raise PlatformError(
                    "internal.error",
                    "AEP_DB_PURGE_URL is not set: only the job that runs an authorised purge is given it.",
                )
            self._purge = create_async_engine(self._purge_url)
        return self._purge

    async def dispose(self) -> None:
        for engine in (self.runtime, self.control, self.ops, self._purge):
            if engine is not None:
                await engine.dispose()
