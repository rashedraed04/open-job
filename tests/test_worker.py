"""Tests for the campaign worker orchestration layer."""

from app.adapters.base import DeliveryResult
from app.companies import Company
from app.database import sync_session_factory
from app.jobs import CampaignJob, JobStatus
from app.mailer import run_campaign_worker
from app.models import SuppressedEmail


class FakeAdapter:
    name = "fake"

    def __init__(self):
        self.calls = []

    def send(self, recipient_email, subject, body, cv_bytes, cv_filename, metadata=None):
        self.calls.append((recipient_email, subject, body, cv_bytes, cv_filename, metadata))
        return DeliveryResult(success=True, status="sent", attempts=1, metadata=metadata)

    def close(self):
        return None


def test_worker_completes_and_updates_campaign():
    with sync_session_factory() as s:
        s.query(SuppressedEmail).delete()
        s.commit()

    adapter = FakeAdapter()
    job = CampaignJob("j", "127.0.0.1", 1, mode="sandbox", campaign_id=None)

    run_campaign_worker(
        job,
        "demo@openjobjo.local",
        adapter,
        {
            "template_id": "internship",
            "name": "Layla",
            "role": "IT",
            "academic_background": "",
            "phone": "",
            "portfolio_url": "",
            "custom_note": "",
        },
        [Company(1, "Northstar Labs", "hello@northstarlabs.example")],
        b"%PDF-1.4 x",
        "cv.pdf",
    )

    assert job.status == JobStatus.completed
    assert adapter.calls
    assert adapter.calls[0][0] == "hello@northstarlabs.example"
    assert adapter.calls[0][5]["mode"] == "sandbox"


def test_worker_uses_approved_ai_draft_override():
    adapter = FakeAdapter()
    job = CampaignJob("j-ai", "127.0.0.1", 1, mode="sandbox", campaign_id=None)

    run_campaign_worker(
        job,
        "demo@openjobjo.local",
        adapter,
        {
            "template_id": "internship",
            "name": "Layla",
            "role": "IT",
            "academic_background": "",
            "phone": "",
            "portfolio_url": "",
            "custom_note": "",
            "ai_drafts": {
                "1": {"subject": "Approved subject", "body": "Approved body text."}
            },
        },
        [Company(1, "Northstar Labs", "hello@northstarlabs.example")],
        b"%PDF-1.4 x",
        "cv.pdf",
    )

    assert adapter.calls[0][1] == "Approved subject"
    assert adapter.calls[0][2] == "Approved body text."
