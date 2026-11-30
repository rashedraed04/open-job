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
