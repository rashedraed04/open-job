"""Idempotent CSV → DB seeder for the companies table."""

import csv
import logging
import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import COMPANIES_CSV_PATH
from app.database import async_session_factory
from app.models import CompanyModel

logger = logging.getLogger(__name__)


async def seed_companies_from_csv() -> int:
    """
    Seed the ``companies`` table from the CSV file.

    * Rows with a missing/invalid email are silently skipped.
    * Duplicate emails (including ones already in the DB) are ignored.
    * Works on both SQLite and PostgreSQL — no dialect-specific upserts.
    * Returns the number of *attempted* rows (not necessarily inserted).
    """
    if not COMPANIES_CSV_PATH.exists():
        logger.warning("CSV not found at %s — skipping seed", COMPANIES_CSV_PATH)
        return 0

    rows: list[dict] = []
    seen: set[str] = set()
    with open(COMPANIES_CSV_PATH, encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            name = (row.get("name") or "").strip()
            email = (row.get("email") or "").strip().lower()
            if not name or not email or "@" not in email or email in seen:
                continue
            seen.add(email)
            entry = {"name": name, "email": email, "is_active": True}

            raw_stack = (row.get("tech_stack") or "").strip()
            if raw_stack:
                stack = [
                    item.strip()
                    for item in re.split(r"[;|]", raw_stack)
                    if item.strip()
                ]
                if stack:
                    entry["tech_stack"] = stack

            city = (row.get("city") or "").strip()
            if city:
                entry["city"] = city[:100]

            rows.append(entry)

    if not rows:
        logger.info("No valid rows found in %s", COMPANIES_CSV_PATH)
        return 0

    async with async_session_factory() as session:
        existing = set(
            (await session.execute(select(CompanyModel.email))).scalars().all()
        )
        inserted = 0
        for r in rows:
            if r["email"] in existing:
                continue
            # Savepoint per row so a concurrent unique-constraint race cannot
            # roll back the rest of the batch.
            try:
                async with session.begin_nested():
                    session.add(CompanyModel(**r))
                    await session.flush()
                inserted += 1
            except IntegrityError:
                logger.debug("Company %s already exists — skipped", r["email"])
        await session.commit()

    logger.info(
        "Seeded %d new companies from %d CSV rows (duplicates skipped)",
        inserted,
        len(rows),
    )
    return len(rows)
