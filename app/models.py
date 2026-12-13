"""SQLAlchemy ORM models for the persistence layer."""

import enum
from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase


def utc_now() -> datetime:
    """Current UTC time as a naive datetime.

    Every DateTime column is TIMESTAMP WITHOUT TIME ZONE. asyncpg refuses a
    timezone-aware value for those, so all stored times are naive UTC.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


# ── Enum types ───────────────────────────────────────────────────────────────

class CampaignStatus(str, enum.Enum):
    pending = "pending"
    running = "running"
    completed = "completed"
    cancelled = "cancelled"
    failed = "failed"


class DeliveryStatus(str, enum.Enum):
    sent = "sent"
    failed = "failed"
    skipped = "skipped"
    suppressed = "suppressed"


# ── Tables ───────────────────────────────────────────────────────────────────

class CompanyModel(Base):
    __tablename__ = "companies"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(String(255), nullable=False)
    email = Column(String(255), unique=True, nullable=False, index=True)
    tech_stack = Column(JSON, nullable=True)
    city = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)


class SuppressedEmail(Base):
    __tablename__ = "suppressed_emails"

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    reason = Column(Text, nullable=True)
    created_at = Column(
        DateTime, default=utc_now, nullable=False
    )


class Campaign(Base):
    __tablename__ = "campaigns"

    id = Column(Integer, primary_key=True, autoincrement=True)
    client_ip = Column(String(45), nullable=False)
    mode = Column(String(10), default="sandbox", nullable=False)  # 'sandbox' | 'live'
    status = Column(Enum(CampaignStatus), default=CampaignStatus.pending, nullable=False)
    total = Column(Integer, default=0, nullable=False)
    sent = Column(Integer, default=0, nullable=False)
    failed = Column(Integer, default=0, nullable=False)
    created_at = Column(
        DateTime, default=utc_now, nullable=False
    )


class DeliveryLog(Base):
    __tablename__ = "delivery_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id"), nullable=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    sender_email = Column(String(255), nullable=False)
    recipient_email = Column(String(255), nullable=False, index=True)
    status = Column(Enum(DeliveryStatus), default=DeliveryStatus.sent, nullable=False)
    subject = Column(Text, nullable=True)
    body_preview = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    idempotency_key = Column(String(255), unique=True, nullable=False)
    created_at = Column(
        DateTime, default=utc_now, nullable=False
    )


class SandboxOutbox(Base):
    """Simulated deliveries: never affects live cooldown or delivery history."""

    __tablename__ = "sandbox_outbox"

    id = Column(Integer, primary_key=True, autoincrement=True)
    campaign_id = Column(Integer, ForeignKey("campaigns.id"), nullable=True)
    job_id = Column(String(36), nullable=False, index=True)
    company_id = Column(Integer, ForeignKey("companies.id"), nullable=True)
    company_name = Column(String(255), nullable=False)
    sender_email = Column(String(255), nullable=False)
    recipient_email = Column(String(255), nullable=False)
    subject = Column(Text, nullable=False)
    body = Column(Text, nullable=False)
    cv_filename = Column(String(255), nullable=False)
    cv_size_bytes = Column(Integer, nullable=False)
    mime_valid = Column(Boolean, default=True, nullable=False)
    error_message = Column(Text, nullable=True)
    created_at = Column(
        DateTime, default=utc_now, nullable=False
    )


class OAuthToken(Base):
    """Fernet-encrypted Gmail refresh token, one row per sender."""

    __tablename__ = "oauth_tokens"

    id = Column(Integer, primary_key=True, autoincrement=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    encrypted_refresh_token = Column(Text, nullable=False)
    scopes = Column(Text, nullable=True)
    updated_at = Column(
        DateTime, default=utc_now, nullable=False
    )
