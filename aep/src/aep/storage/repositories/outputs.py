"""`runtime.task_outputs` (03 §7): an output stored once and referenced by `out_<ulid>` everywhere else.

`OutputStore.put(conn, …) -> output_ref` writes in the caller's transaction — the gateway's, so an output and
the `succeeded` row that names it commit together. A payload whose canonical JSON is larger than 1 MiB goes to
the object store (`AEP_OBJECT_STORE_URL`) and the row keeps its URI; a smaller one is kept in the row.
`content_hash` is the SHA-256 of the canonical JSON in both cases, and `get` checks it when it reads an object
back: an object changed behind the platform's back is refused, not served. `get(ref, tenant_id)` reads in a
session of that tenant, so another tenant's output is absent.

Only `file://` object stores exist yet; an object is written to a temporary name and renamed, so a reader
never sees half of one. An object written for a transaction that then rolled back is orphaned, never
referenced — the retention sweep removes what no row names.
"""

import asyncio
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Final
from urllib.parse import unquote, urlsplit

from pydantic import JsonValue
from sqlalchemy import RowMapping, insert, select
from sqlalchemy.ext.asyncio import AsyncConnection

from aep.common.errors import PlatformError
from aep.common.hashing import canonical_json, sha256_hex
from aep.common.ids import IdPrefix, is_id
from aep.common.types import ContractModel
from aep.storage.engine import Engines
from aep.storage.session import is_tenant_id, tenant_session
from aep.storage.tables import task_outputs as t

__all__ = ["INLINE_LIMIT_BYTES", "OutputStore", "StoredOutput"]

INLINE_LIMIT_BYTES: Final = 1024 * 1024


class StoredOutput(ContractModel):
    output_ref: str
    tenant_id: str
    content: dict[str, JsonValue]
    classification: str
    tainted: bool
    contained: bool
    request_id: str | None
    workflow_id: str | None
    task_id: str | None
    expires_at: datetime
    # What the executor stored beside the output (03 §7): for an agent, the run and the calls its answer
    # cites (WP-4.4) — what the answer is rendered from again (`aep.response.stored.result_of`, WP-4.5).
    evidence: dict[str, JsonValue] | None = None


def _root(url: str) -> Path:
    parts = urlsplit(url)
    if parts.scheme != "file":
        raise ValueError("only a file:// object store is supported (AEP_OBJECT_STORE_URL)")
    # `file://./.dev/objects` names a directory relative to the working directory.
    raw = unquote(parts.netloc + parts.path)
    return Path(raw).resolve()


class OutputStore:
    def __init__(
        self, engines: Engines, object_store_url: str, *, inline_limit: int = INLINE_LIMIT_BYTES
    ) -> None:
        self._engines = engines
        self._root = _root(object_store_url)
        self._inline_limit = inline_limit

    def _object_path(self, tenant_id: str, output_ref: str) -> Path:
        # Both parts are checked, so the path is always two plain names under the root.
        if not is_tenant_id(tenant_id) or not is_id(output_ref, IdPrefix.OUTPUT):
            raise ValueError("an output object is named by a tenant id and an output ref")
        return self._root / tenant_id / "task_outputs" / f"{output_ref}.json"

    async def put(
        self,
        conn: AsyncConnection,
        *,
        output_ref: str,
        tenant_id: str,
        content: dict[str, JsonValue],
        classification: str,
        tainted: bool,
        expires_at: datetime,
        request_id: str | None,
        workflow_id: str | None = None,
        task_id: str | None = None,
        contained: bool = False,
        evidence: dict[str, JsonValue] | None = None,
    ) -> str:
        data = canonical_json(content)
        inline = len(data) <= self._inline_limit
        uri = None if inline else await self._write(tenant_id, output_ref, data)
        await conn.execute(
            insert(t).values(
                output_ref=output_ref,
                tenant_id=tenant_id,
                workflow_id=workflow_id,
                task_id=task_id,
                content=content if inline else None,
                content_uri=uri,
                content_hash=sha256_hex(data),
                size_bytes=len(data),
                classification=classification,
                request_id=request_id,
                evidence=evidence,
                tainted=tainted,
                contained=contained,
                expires_at=expires_at,
            )
        )
        return output_ref

    async def get(
        self, output_ref: str, tenant_id: str, *, conn: AsyncConnection | None = None
    ) -> StoredOutput | None:
        if conn is None:
            async with tenant_session(self._engines, tenant_id) as own:
                return await self.get(output_ref, tenant_id, conn=own)
        query = select(t).where(t.c.tenant_id == tenant_id, t.c.output_ref == output_ref)
        return await self._stored(tenant_id, (await conn.execute(query)).mappings().one_or_none())

    async def for_task(
        self,
        tenant_id: str,
        *,
        task_id: str,
        request_id: str | None = None,
        workflow_id: str | None = None,
        conn: AsyncConnection | None = None,
    ) -> StoredOutput | None:
        """The newest output a task of one run stored: of the workflow when `workflow_id` is given, else of
        the request. What an `input_bindings` entry of a later task reads (02 §9.2)."""
        if (request_id is None) == (workflow_id is None):
            raise ValueError("an output is looked for in a workflow or in a request")
        if conn is None:
            async with tenant_session(self._engines, tenant_id) as own:
                return await self.for_task(
                    tenant_id, task_id=task_id, request_id=request_id, workflow_id=workflow_id, conn=own
                )
        scope = t.c.workflow_id == workflow_id if workflow_id is not None else t.c.request_id == request_id
        query = (
            select(t)
            .where(t.c.tenant_id == tenant_id, t.c.task_id == task_id, scope)
            .order_by(t.c.created_at.desc(), t.c.output_ref.desc())
            .limit(1)
        )
        return await self._stored(tenant_id, (await conn.execute(query)).mappings().one_or_none())

    async def _stored(self, tenant_id: str, row: RowMapping | None) -> StoredOutput | None:
        if row is None:
            return None
        output_ref = str(row["output_ref"])
        content = row["content"]
        if content is None:
            content = await self._read(
                tenant_id, output_ref, str(row["content_uri"]), str(row["content_hash"])
            )
        return StoredOutput(
            output_ref=output_ref,
            tenant_id=tenant_id,
            content=content,
            classification=row["classification"],
            tainted=row["tainted"],
            contained=row["contained"],
            request_id=row["request_id"],
            workflow_id=row["workflow_id"],
            task_id=row["task_id"],
            expires_at=row["expires_at"],
            evidence=row["evidence"],
        )

    async def _write(self, tenant_id: str, output_ref: str, data: bytes) -> str:
        path = self._object_path(tenant_id, output_ref)

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_suffix(".partial")
            partial.write_bytes(data)
            os.replace(partial, path)

        await asyncio.to_thread(write)
        return path.as_uri()

    async def _read(
        self, tenant_id: str, output_ref: str, uri: str, content_hash: str
    ) -> dict[str, JsonValue]:
        path = self._object_path(tenant_id, output_ref)
        # The row's URI must name the object this store would have written for this tenant and ref.
        if uri != path.as_uri():
            raise PlatformError("internal.error", details={"reason": "output_object_mismatch"})
        try:
            data = await asyncio.to_thread(path.read_bytes)
        except OSError:
            raise PlatformError("internal.error", details={"reason": "output_object_missing"}) from None
        if sha256_hex(data) != content_hash:
            raise PlatformError("internal.error", details={"reason": "output_object_changed"})
        value = json.loads(data)
        if not isinstance(value, dict):
            raise PlatformError("internal.error", details={"reason": "output_object_changed"})
        return value
