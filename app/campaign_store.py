"""Durable campaign row creation and status updates."""

from typing import Optional

from app.database import async_session_factory, sync_session_factory
from app.models import Campaign, CampaignStatus


async def create_campaign(client_ip: str, mode: str, total: int) -> int:
    """Create a pending campaign row and return its id."""
    async with async_session_factory() as session:
        campaign = Campaign(
            client_ip=client_ip,
            mode=mode,
            status=CampaignStatus.pending,
            total=total,
            sent=0,
            failed=0,
        )
        session.add(campaign)
        await session.commit()
        await session.refresh(campaign)
        return campaign.id


def update_campaign(
    campaign_id: int,
    status: CampaignStatus,
    sent: Optional[int] = None,
    failed: Optional[int] = None,
) -> None:
    """Update a campaign row from the synchronous worker thread."""
    if campaign_id is None:
        return
    with sync_session_factory() as session:
        campaign = session.get(Campaign, campaign_id)
        if campaign is None:
            return
        campaign.status = status
        if sent is not None:
            campaign.sent = sent
        if failed is not None:
            campaign.failed = failed
        session.commit()
