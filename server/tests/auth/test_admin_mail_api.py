"""``/api/admin/mail``: owner only; the test mail and what the owner is told about it.

These need Postgres (see conftest); they skip locally without one and run in CI. The mail itself is
tested in tests/jobs/test_account_mail.py.
"""

import asyncio
import uuid
from typing import Any

import httpx
import pytest
from fakesmtp import FakeSmtp
from fastapi import FastAPI
from pydantic import SecretStr
from sessionkit import SECRET, Seeder
from sqlalchemy import text
from test_jobs_admin_api import As, error_code

from openphotos.auth.mail import STAGE
from openphotos.config import Settings
from openphotos.jobs import queue
from openphotos.jobs.registry import load_handlers
from openphotos.jobs.runner import Worker
from openphotos.jobs.wake import WAKE_HEADER
from openphotos.keys.keyring import Keyring

pytestmark = pytest.mark.anyio

PASSWORD = "smtp-password-that-nobody-may-see"


@pytest.fixture
def settings(migrated_url: str) -> Settings:
    return Settings(
        database_url=migrated_url,
        log_format="console",
        environment="test",
        auth_secret=SecretStr(SECRET),
        worker_sleep="on",
        smtp_host="127.0.0.1",
        smtp_port=2525,
        smtp_starttls=False,
        smtp_user="api_token",
        smtp_password=SecretStr(PASSWORD),
        smtp_from="photos@example.test",
    )


@pytest.fixture
def owner_id(seed: Seeder) -> uuid.UUID:
    return seed.user("owner", library=True)


@pytest.fixture
def owner(api: httpx.AsyncClient, seed: Seeder, owner_id: uuid.UUID) -> As:
    return As(api, seed.session(owner_id))


async def work_once(app: FastAPI, smtp: FakeSmtp) -> None:
    """What the worker does with the waiting mail."""
    config = app.state.settings.model_copy(update={"smtp_port": smtp.port})
    registry = {STAGE: load_handlers()[STAGE]}
    worker = Worker(
        app.state.sessionmaker, config, Keyring(), registry=registry, poll_interval=0.05
    )
    stop = asyncio.Event()
    running = asyncio.create_task(worker.run(stop))
    try:
        async with asyncio.timeout(20), app.state.reader() as db:
            waiting = text("SELECT count(*) FROM jobs WHERE status IN ('queued', 'running')")
            while await db.scalar(waiting):  # noqa: ASYNC110
                await asyncio.sleep(0.05)
    finally:
        stop.set()
        await running


async def test_it_is_the_owners(api: httpx.AsyncClient, owner: As, seed: Seeder) -> None:
    for role, status in ((None, 401), ("member", 403), ("admin", 403)):
        who = As(api, seed.session(seed.user(role)) if role else None)
        assert (await who.get("/api/admin/mail")).status_code == status
        assert (await who.post("/api/admin/mail/test")).status_code == status
        assert (await who.get(f"/api/admin/mail/test/{uuid.uuid4()}")).status_code == status
    refused = await api.post("/api/admin/mail/test", headers=owner.headers)
    assert refused.status_code == 403  # no CSRF header


async def test_the_state_says_nothing_secret(owner: As, owner_id: uuid.UUID) -> None:
    answer = await owner.get("/api/admin/mail")
    assert answer.json() == {
        "configured": True,
        "host": "127.0.0.1",
        "port": 2525,
        "sender": "photos@example.test",
        "testTo": f"{owner_id.hex}@example.test",
    }
    assert answer.headers["cache-control"] == "no-store"


async def test_a_test_mail_that_arrives(app: FastAPI, owner: As, owner_id: uuid.UUID) -> None:
    started = await owner.post("/api/admin/mail/test")
    assert started.status_code == 202 and started.headers[WAKE_HEADER] == "1"
    where = f"/api/admin/mail/test/{started.json()['id']}"
    assert (await owner.get(where)).json()["status"] == "waiting"
    with FakeSmtp() as smtp:
        await work_once(app, smtp)
    (mail,) = smtp.messages
    assert mail.to == [f"{owner_id.hex}@example.test"]
    done = (await owner.get(where)).json()
    assert (done["status"], done["reason"], done["code"]) == ("sent", None, None)


async def test_a_test_mail_that_fails_says_why_and_no_more(app: FastAPI, owner: As) -> None:
    started = await owner.post("/api/admin/mail/test")
    with FakeSmtp(refuse={"AUTH": f"535 5.7.8 not {PASSWORD}"}) as smtp:
        await work_once(app, smtp)
    done = await owner.get(f"/api/admin/mail/test/{started.json()['id']}")
    body: dict[str, Any] = done.json()
    assert (body["status"], body["reason"], body["code"]) == ("failed", "login_refused", 535)
    assert PASSWORD not in done.text


async def test_only_test_mails_can_be_looked_up(app: FastAPI, owner: As) -> None:
    async with app.state.sessionmaker() as db:
        library = (await db.execute(text("SELECT id FROM libraries"))).scalar_one()
        job = await queue.enqueue(
            db, library_id=library, stage=STAGE, payload={"kind": "reset", "reset_token": "t"}
        )
        await db.commit()
    for unknown in (job.id, uuid.uuid4()):
        answer = await owner.get(f"/api/admin/mail/test/{unknown}")
        assert answer.status_code == 404 and error_code(answer) == "not_found"


async def test_a_few_a_minute(owner: As) -> None:
    codes = [(await owner.post("/api/admin/mail/test")).status_code for _ in range(4)]
    assert codes == [202, 202, 202, 429]


async def test_without_mail_settings(app: FastAPI, owner: As) -> None:
    app.state.settings = app.state.settings.model_copy(update={"smtp_from": None})
    state = (await owner.get("/api/admin/mail")).json()
    assert state["configured"] is False and state["host"] is None
    refused = await owner.post("/api/admin/mail/test")
    assert refused.status_code == 409 and error_code(refused) == "mail_off"
