"""Tests for campaign job state machine and sandbox rate limiting."""

import pytest

from app.jobs import CampaignJob, InvalidTransition, JobManager, JobStatus


def test_allowed_transitions():
    job = CampaignJob("job-1", "127.0.0.1", 1)
    job.transition_to(JobStatus.running)
    job.transition_to(JobStatus.completed)
    assert job.status == JobStatus.completed


def test_invalid_transition_raises():
    job = CampaignJob("job-1", "127.0.0.1", 1)
    with pytest.raises(InvalidTransition):
        job.transition_to(JobStatus.completed)


def test_mark_finished_is_idempotent():
    job = CampaignJob("job-1", "127.0.0.1", 1)
    job.transition_to(JobStatus.running)
    assert job.mark_finished(JobStatus.cancelled, "stop") is True
    assert job.mark_finished(JobStatus.completed) is False
    assert job.status == JobStatus.cancelled


def test_cancelled_job_cannot_transition():
    job = CampaignJob("job-1", "127.0.0.1", 1)
    job.transition_to(JobStatus.running)
    job.mark_finished(JobStatus.cancelled, "stop")
    with pytest.raises(InvalidTransition):
        job.transition_to(JobStatus.completed)


def test_job_manager_creates_sandbox_job():
    manager = JobManager()
    job = manager.create_job("127.0.0.1", 2, mode="sandbox", campaign_id=7)
    assert job.status == JobStatus.queued
    assert job.mode == "sandbox"
    assert job.campaign_id == 7


def test_job_manager_creates_live_job():
    manager = JobManager()
    job = manager.create_job("127.0.0.1", 1, mode="live", campaign_id=8)
    assert job.status == JobStatus.queued
    assert job.mode == "live"


# ── Stuck jobs must never hold a client's slot forever ──────────────────────

def test_stale_job_is_reaped_and_frees_the_ip_slot():
    from app.security import rate_limiter

    ip = "203.0.113.50"
    manager = JobManager()
    job = manager.create_job(ip, 3, mode="sandbox")
    assert rate_limiter.can_start_sandbox(ip)[0] is False

    # The worker never ran (or hung): push the job past its deadline.
    job.deadline = job.created_at - 1
    manager.cleanup_expired()

    assert job.status == JobStatus.failed
    assert job.cancel_event.is_set()  # a late-waking worker must not send
    assert manager.get_active_count() == 0
    assert rate_limiter.can_start_sandbox(ip)[0] is True


def test_healthy_job_is_not_reaped():
    manager = JobManager()
    job = manager.create_job("203.0.113.51", 3, mode="sandbox")
    manager.cleanup_expired()
    assert job.status == JobStatus.queued
    job.mark_finished(JobStatus.cancelled)


def test_deadline_scales_with_company_count():
    manager = JobManager()
    small = manager.create_job("203.0.113.52", 1, mode="sandbox")
    big = manager.create_job("203.0.113.53", 100, mode="live")
    assert big.deadline - big.created_at > small.deadline - small.created_at
    small.mark_finished(JobStatus.cancelled)
    big.mark_finished(JobStatus.cancelled)
