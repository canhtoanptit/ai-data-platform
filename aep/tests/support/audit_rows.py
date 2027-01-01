"""Reading the audit trail from a test, past row security (through the superuser connection)."""

import json
from typing import Any

from tests.support.db import admin_conn


async def audit_rows(tenant_id: str, event_type: str = "auth.denied") -> list[dict[str, Any]]:
    async with admin_conn() as conn:
        cursor = await conn.execute(
            "select row_to_json(e)::text from audit.audit_events e"
            " where tenant_id = %s and event_type = %s order by seq",
            [tenant_id, event_type],
        )
        return [json.loads(str(row[0])) for row in await cursor.fetchall()]


async def denial_reasons(tenant_id: str = "_platform") -> list[str]:
    return [str(row["details"]["reason"]) for row in await audit_rows(tenant_id)]
