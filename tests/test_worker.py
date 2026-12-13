"""Tests for the campaign worker orchestration layer."""

import threading
import uuid

from app.adapters.base import DeliveryResult
from app.companies import Company
from app.database import sync_engine, sync_session_factory
from app.jobs import CampaignJob, JobStatus
from app.mailer import COPY_SUBJECT_PREFIX, _make_idempotency_key, run_campaign_worker
from app.models import Base, DeliveryLog, DeliveryStatus, SuppressedEmail

Base.metadata.create_all(sync_engine)

SUBJECT = "Internship application: Python, Layla Haddad"
BODY = "Dear {company} team,\n\nI built CampusRide.\n\nThanks,\nLayla Haddad"


class FakeAdapter:
    name = "fake"

    def __init__(self, results=None):
        self.calls = []
        self.results = list(results or [])

    def send(self, recipient_email, subject, body, cv_bytes, cv_filename, metadata=None):
        self.calls.append(
            {"to": recipient_email, "subject": subject, "body": body,
             "filename": cv_filename, "metadata": metadata}
        )
        if self.results:
            return self.results.pop(0)
        return DeliveryResult(success=True, status="sent", attempts=1, metadata=metadata)

    def close(self):
        return None


def companies():
    return [
        Company(1, "Northstar Labs", "hello@northstarlabs.example"),
        Company(2, "Cedar Byte", "careers@cedarbyte.example"),
    ]


def _clear_suppression():
    with sync_session_factory() as s:
        s.query(SuppressedEmail).delete()
        s.commit()


def run(job, adapter, **kwargs):
    defaults = dict(
        sender_email="Layla@Example.com",
        sender_name="Layla Haddad",
        subject=SUBJECT,
        body=BODY,
        companies=companies(),
        cv_bytes=b"%PDF-1.4 x",
        cv_filename="Layla_Haddad_CV.pdf",
        delay_range=(0, 0),
        sleep=lambda s: None,
    )
    defaults.update(kwargs)
    run_campaign_worker(job=job, adapter=adapter, **defaults)


def test_worker_renders_company_name_for_each_recipient():
    _clear_suppression()
    adapter = FakeAdapter()
    job = CampaignJob("j1", "127.0.0.1", 2, mode="sandbox")

    run(job, adapter)

    assert job.status == JobStatus.completed
    assert job.sent == 2
    assert [c["to"] for c in adapter.calls] == [
        "hello@northstarlabs.example", "careers@cedarbyte.example",
    ]
    assert adapter.calls[0]["body"].startswith("Dear Northstar Labs team,")
    assert adapter.calls[1]["body"].startswith("Dear Cedar Byte team,")
    assert "{company}" not in adapter.calls[1]["body"]
    assert adapter.calls[0]["metadata"]["sender_name"] == "Layla Haddad"
    assert adapter.calls[0]["filename"] == "Layla_Haddad_CV.pdf"


def test_copy_to_sender_goes_first_and_is_not_counted():
    _clear_suppression()
    adapter = FakeAdapter()
    job = CampaignJob("j2", "127.0.0.1", 2, mode="sandbox")

    run(job, adapter, send_copy=True)

    first = adapter.calls[0]
    assert first["to"] == "layla@example.com"
    assert first["subject"] == COPY_SUBJECT_PREFIX + SUBJECT
    assert first["body"].startswith("Dear Northstar Labs team,")
    assert job.copy_status == "sent"
    assert job.sent == 2 and job.total == 2
    assert len(adapter.calls) == 3


def test_cancel_inside_undo_window_sends_nothing():
    _clear_suppression()
    adapter = FakeAdapter()
    job = CampaignJob("j3", "127.0.0.1", 2, mode="sandbox")
    ticks = []

    def sleep(seconds):
        ticks.append(seconds)
        if len(ticks) == 3:  # user presses Undo 0.6 s in
            job.cancel_event.set()

    run(job, adapter, undo_seconds=10, sleep=sleep)

    assert adapter.calls == []
    assert job.status == JobStatus.cancelled
    assert job.error_message == "Cancelled before any email was sent."
    assert sum(ticks) < 1.0


def test_undo_window_elapses_then_sends():
    _clear_suppression()
    adapter = FakeAdapter()
    job = CampaignJob("j4", "127.0.0.1", 2, mode="sandbox")
    waited = []

    run(job, adapter, undo_seconds=1.0, sleep=waited.append)

    assert round(sum(waited), 6) == 1.0
    assert job.status == JobStatus.completed
    assert len(adapter.calls) == 2


def test_live_sends_are_spaced_and_cancellable_between_sends():
    _clear_suppression()
    adapter = FakeAdapter()
    job = CampaignJob("j5", "127.0.0.1", 2, mode="live")
    waited = []

    def sleep(seconds):
        waited.append(seconds)
        job.cancel_event.set()  # stop during the gap after the first send

    run(job, adapter, sender_email=f"{uuid.uuid4().hex}@example.com",
        delay_range=(8, 15), sleep=sleep)

    assert len(adapter.calls) == 1
    assert job.status == JobStatus.cancelled
    assert waited and waited[0] <= 0.2


def test_suppressed_company_is_skipped_not_failed():
    _clear_suppression()
    with sync_session_factory() as s:
        s.add(SuppressedEmail(email="careers@cedarbyte.example"))
        s.commit()
    adapter = FakeAdapter()
    job = CampaignJob("j6", "127.0.0.1", 2, mode="sandbox")

    run(job, adapter)

    assert [c["to"] for c in adapter.calls] == ["hello@northstarlabs.example"]
    assert (job.sent, job.failed, job.skipped) == (1, 0, 1)
    assert job.logs[-1]["status"] == "suppressed"
    _clear_suppression()


def test_failed_then_successful_send_same_day_keeps_cooldown():
    """Regression: a failed attempt used to own today's idempotency key, so a
    later successful send was dropped from the log and the 30-day cooldown never
    saw it."""
    _clear_suppression()
    sender = f"{uuid.uuid4().hex}@example.com"
    one = [Company(1, "Northstar Labs", "hello@northstarlabs.example")]

    failing = FakeAdapter([DeliveryResult(success=False, status="failed", message="timeout")])
    run(CampaignJob("j7a", "127.0.0.1", 1, mode="live"), failing, sender_email=sender, companies=one)
    run(CampaignJob("j7b", "127.0.0.1", 1, mode="live"), FakeAdapter(), sender_email=sender, companies=one)

    with sync_session_factory() as s:
        row = s.query(DeliveryLog).filter(
            DeliveryLog.idempotency_key == _make_idempotency_key(sender, "hello@northstarlabs.example")
        ).one()
        assert row.status == DeliveryStatus.sent
        assert row.error_message is None

    # A third run inside the cooldown is skipped without sending.
    third = FakeAdapter()
    job = CampaignJob("j7c", "127.0.0.1", 1, mode="live")
    run(job, third, sender_email=sender, companies=one)
    assert third.calls == []
    assert job.skipped == 1


def test_worker_runs_in_a_thread_and_releases_adapter():
    _clear_suppression()
    closed = threading.Event()

    class ClosingAdapter(FakeAdapter):
        def close(self):
            closed.set()

    job = CampaignJob("j8", "127.0.0.1", 2, mode="sandbox")
    t = threading.Thread(target=run, args=(job, ClosingAdapter()))
    t.start()
    t.join(5)
    assert closed.is_set()
    assert job.status == JobStatus.completed
