"""Company directory — async DB-backed lookups."""

import logging
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from sqlalchemy import select

from app.database import async_session_factory
from app.models import CompanyModel, SuppressedEmail

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Company:
    """Lightweight read-only DTO used by routes and the mailer."""

    id: int
    name: str
    email: str
    tech_stack: Tuple[str, ...] = field(default_factory=tuple)
    city: str = ""
    is_custom: bool = False


def _to_company(row: CompanyModel) -> Company:
    raw_stack = row.tech_stack or ()
    if isinstance(raw_stack, str):
        raw_stack = [raw_stack]
    if isinstance(raw_stack, dict):
        raw_stack = list(raw_stack.keys())
    stack = tuple(str(item).strip() for item in raw_stack if str(item).strip())
    return Company(
        id=row.id,
        name=row.name,
        email=row.email,
        tech_stack=stack,
        city=row.city or "",
    )


async def get_all_companies() -> List[Company]:
    """Return all active, non-suppressed companies ordered by id."""
    async with async_session_factory() as session:
        stmt = (
            select(CompanyModel)
            .where(CompanyModel.is_active.is_(True))
            .where(~CompanyModel.email.in_(select(SuppressedEmail.email)))
            .order_by(CompanyModel.id)
        )
        result = await session.execute(stmt)
        return [_to_company(c) for c in result.scalars().all()]


async def get_company_by_id(cid: int) -> Optional[Company]:
    async with async_session_factory() as session:
        c = await session.get(CompanyModel, cid)
        if c is None or not c.is_active:
            return None
        return _to_company(c)


async def get_companies_by_ids(cids: List[int]) -> List[Company]:
    """Return active, non-suppressed companies whose ids are in *cids*."""
    if not cids:
        return []
    async with async_session_factory() as session:
        stmt = (
            select(CompanyModel)
            .where(CompanyModel.id.in_(cids))
            .where(CompanyModel.is_active.is_(True))
            .where(~CompanyModel.email.in_(select(SuppressedEmail.email)))
        )
        result = await session.execute(stmt)
        return [_to_company(c) for c in result.scalars().all()]
