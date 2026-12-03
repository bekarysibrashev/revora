"""Authentication for the ИАЗ agent.

The agent is a machine, not a user: it presents a shared secret in a header.
The secret identifies which clinic it belongs to, so the tenant is resolved
from the secret itself rather than from a login session.
"""
from datetime import UTC, datetime
from hashlib import sha256
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db_session
from app.core.errors import AppError
from app.modules.ai.iaz.models import IazAgentToken

AGENT_SECRET_HEADER = "X-Agent-Secret"


async def authenticate_agent(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_db_session)],
) -> IazAgentToken:
    """Resolve the clinic from the presented secret and open its tenant context.

    The token table intentionally carries no row-level-security policy: at this
    point no tenant is known yet, so the lookup cannot be tenant-scoped. Every
    table that holds conversation data is protected, and this function sets the
    tenant context before any of it is touched.
    """
    presented = (request.headers.get(AGENT_SECRET_HEADER) or "").strip()
    if not presented:
        raise AppError("IAZ_SECRET_MISSING", "Agent secret is missing", 401)

    token = await session.scalar(
        select(IazAgentToken).where(
            IazAgentToken.token_hash == sha256(presented.encode("utf-8")).hexdigest(),
            IazAgentToken.is_active.is_(True),
        )
    )
    if token is None:
        raise AppError("IAZ_SECRET_INVALID", "Agent secret is not recognised", 401)

    await session.execute(
        text("SELECT set_config('app.tenant_id', :tenant_id, true)"),
        {"tenant_id": str(token.tenant_id)},
    )
    token.last_used_at = datetime.now(UTC)
    return token


AuthenticatedAgent = Annotated[IazAgentToken, Depends(authenticate_agent)]
