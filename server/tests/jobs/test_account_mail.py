"""The mails about accounts, from the job to a (small) SMTP server, against Postgres.

The jobs are written here as the auth service writes them (auth/src/forgot.ts)."""

import hashlib
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import pytest
from fakesmtp import FakeSmtp
from jobkit import SM, call, claim, enqueue, row, status_is, wait_until
from pydantic import SecretStr
from sqlalchemy import text
from test_worker import running

from openphotos.auth.mail import STAGE
from openphotos.config import Settings
from openphotos.db.models import User
from openphotos.jobs import queue
from openphotos.jobs.registry import load_handlers
from openphotos.jobs.runner import Worker
from openphotos.keys.keyring import Keyring

pytestmark = pytest.mark.anyio

TOKEN = "the-token-of-the-link"
PASSWORD = "smtp-password-that-nobody-may-see"
Work = Callable[[FakeSmtp], Any]


@pytest.fixture
def work(sessionmaker: SM, migrated_url: str) -> Work:
    @asynccontextmanager
    async def start(smtp: FakeSmtp) -> AsyncIterator[None]:
        settings = Settings(
            database_url=migrated_url,
            log_format="console",
            public_url="https://photos.example.test",
            smtp_host="127.0.0.1",
            smtp_port=smtp.port,
            smtp_starttls=False,
            smtp_from="photos@example.test",
            smtp_user="api_token",
            smtp_password=SecretStr(PASSWORD),
        )
        worker = Worker(
            sessionmaker,
            settings,
            Keyring(),
            registry={STAGE: load_handlers()[STAGE]},
            poll_interval=0.05,
            reclaim_interval=30.0,
        )
        async with running(worker):
            yield

    return start


async def reset_job(sm: SM, library_id: uuid.UUID, *, minutes: int = 60) -> uuid.UUID:
    invite = uuid.uuid4()
    async with sm() as db:
        await db.execute(
            text(
                "INSERT INTO invites (id, token_hash, created_by, role, purpose, user_id, "
                "created_at, expires_at) SELECT :id, :hash, id, role, 'reset', id, now(), "
                "now() + make_interval(mins => :minutes) FROM users"
            ),
            {
                "id": invite,
                "hash": hashlib.sha256(TOKEN.encode()).digest(),
                "minutes": minutes,
            },
        )
        await db.commit()
    payload = {"kind": "reset", "invite_id": str(invite), "reset_token": TOKEN}
    job = await enqueue(sm, library_id, stage=STAGE, payload=payload)
    return job.id


async def run_sql(sm: SM, sql: str, **params: object) -> None:
    async with sm() as db:
        await db.execute(text(sql), params)
        await db.commit()


async def test_the_link_is_sent_and_the_token_forgotten(
    sessionmaker: SM, library_id: uuid.UUID, work: Work
) -> None:
    job = await reset_job(sessionmaker, library_id)
    with FakeSmtp() as smtp:
        async with work(smtp):
            await wait_until(status_is(sessionmaker, job, "succeeded"))
    (mail,) = smtp.messages
    assert mail.to == ["owner@example.test"]
    assert f"https://photos.example.test/reset#{TOKEN}" in mail.text
    assert (await row(sessionmaker, job))["payload"].keys() == {"kind", "invite_id"}


@pytest.mark.parametrize(
    "why",
    [
        "UPDATE users SET banned = true WHERE email = 'owner@example.test'",
        "UPDATE invites SET used_at = now()",
        "UPDATE invites SET expires_at = now()",
        "DELETE FROM invites",
    ],
)
async def test_a_link_that_does_not_work_any_more_is_not_sent(
    sessionmaker: SM, library_id: uuid.UUID, work: Work, why: str
) -> None:
    job = await reset_job(sessionmaker, library_id)
    async with sessionmaker() as db:  # the database wants an owner who is not disabled
        db.add(User(email="other@example.test", display_name="Other", role="owner"))
        await db.commit()
    await run_sql(sessionmaker, why)
    with FakeSmtp() as smtp:
        async with work(smtp):
            await wait_until(status_is(sessionmaker, job, "succeeded"))
    assert smtp.messages == []
    assert TOKEN not in str(await row(sessionmaker, job))


async def test_an_empty_job_sends_nothing(
    sessionmaker: SM, library_id: uuid.UUID, work: Work
) -> None:
    job = await enqueue(sessionmaker, library_id, stage=STAGE)
    with FakeSmtp() as smtp:
        async with work(smtp):
            await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    assert smtp.messages == []


async def test_a_failure_is_tried_again_and_the_token_goes_when_it_fails_for_good(
    sessionmaker: SM, library_id: uuid.UUID, work: Work, caplog: pytest.LogCaptureFixture
) -> None:
    job = await reset_job(sessionmaker, library_id)
    refusal = f"535 5.7.8 {PASSWORD} {TOKEN}"
    with caplog.at_level(logging.DEBUG), FakeSmtp(refuse={"AUTH": refusal}) as smtp:
        async with work(smtp):

            async def failed_once() -> bool:
                now = await row(sessionmaker, job)
                return now["status"] == "queued" and now["attempts"] == 1

            await wait_until(failed_once)
            waiting = await row(sessionmaker, job)
            assert waiting["payload"]["reset_token"] == TOKEN  # it is still to be sent
            assert "login_refused (535)" in waiting["error"]
            # Its last attempt, now.
            await run_sql(
                sessionmaker,
                "UPDATE jobs SET attempts = max_attempts - 1, run_after = now() WHERE id = :id",
                id=job,
            )
            await wait_until(status_is(sessionmaker, job, "succeeded", "dead"))
    assert TOKEN not in str(await row(sessionmaker, job))
    assert "reset mail not sent: login_refused (535)" in caplog.text
    assert TOKEN not in caplog.text and PASSWORD not in caplog.text


async def test_the_changed_mail(sessionmaker: SM, library_id: uuid.UUID, work: Work) -> None:
    async with sessionmaker() as db:
        user = (await db.execute(text("SELECT id FROM users"))).scalar_one()
    payload = {"kind": "changed", "user_id": str(user), "changed_at": "2026-12-26 14:05"}
    job = await enqueue(sessionmaker, library_id, stage=STAGE, payload=payload)
    old = await enqueue(sessionmaker, library_id, stage=STAGE)
    await run_sql(
        sessionmaker,
        "UPDATE jobs SET status = 'succeeded', updated_at = now() - interval '8 days' "
        "WHERE id = :id",
        id=old.id,
    )
    with FakeSmtp() as smtp:
        async with work(smtp):
            await wait_until(status_is(sessionmaker, job.id, "succeeded"))
    (mail,) = smtp.messages
    assert mail.to == ["owner@example.test"] and "2026-12-26 14:05" in mail.text
    async with sessionmaker() as db:  # and the old ones are tidied away
        assert (await db.execute(text("SELECT id FROM jobs"))).scalars().all() == [job.id]


@pytest.mark.parametrize("key", ["invite_token", "reset_token"])
@pytest.mark.parametrize("end", ["complete", "fail", "expire", "cancel"])
async def test_no_token_outlives_its_job(
    sessionmaker: SM, library_id: uuid.UUID, key: str, end: str
) -> None:
    now = queue.utcnow()
    payload = {"kind": "x", key: TOKEN}
    job = await enqueue(
        sessionmaker, library_id, stage=STAGE, payload=payload, max_attempts=2, now=now
    )
    await claim(sessionmaker, lease=timedelta(seconds=10), now=now)
    if end in ("fail", "expire"):  # the first time it is only put back
        if end == "fail":
            await call(sessionmaker, queue.fail, job.id, "w1", "boom", now=now)
        else:
            now += timedelta(seconds=11)
            await call(sessionmaker, queue.reclaim_expired, now=now)
        again = await row(sessionmaker, job.id)
        assert again["status"] == "queued" and again["payload"] == payload
        now += timedelta(minutes=5)
        await claim(sessionmaker, lease=timedelta(seconds=10), now=now)
    if end == "complete":
        await call(sessionmaker, queue.complete, job.id, "w1")
    elif end == "fail":
        await call(sessionmaker, queue.fail, job.id, "w1", "boom", now=now)
    elif end == "expire":
        await call(sessionmaker, queue.reclaim_expired, now=now + timedelta(seconds=11))
    else:
        await call(sessionmaker, queue.cancel, job.id)
    ended = await row(sessionmaker, job.id)
    assert ended["status"] in ("succeeded", "dead", "cancelled")
    assert ended["payload"] == {"kind": "x"}
