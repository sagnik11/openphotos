"""Every library key has a copy in the bucket, in the order the setup wizard really works: the
master key is a secret, the owner confirms the kit first and connects the bucket afterwards.

Real sessions, routes and Postgres; the bucket is in memory and can fail. What counts at the end
is ``originals``: it reads the uploaded files with the bucket and the recovery kit alone.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterator

import pytest
from sitekit import Bucket, Site, originals, photo

from openphotos.api.keygate import run_key_checks
from openphotos.keys import lifecycle
from openphotos.keys.sql import SqlKeyRepository
from openphotos.storage import StorageUnavailable

pytestmark = pytest.mark.anyio


async def test_the_wizard_leaves_every_key_in_the_bucket(site: Site) -> None:
    await site.confirm_kit()
    assert (await site.copies())["state"] == "unchecked"
    assert site.bucket.names() == []

    assert (await site.save_bucket()).status_code == 200
    library = await site.library(site.owner)
    mkid = site.master.key_id_hex
    assert site.bucket.names() == [
        f"keys/lib/{library}/v1.{mkid}.json",
        f"keys/sys/v1.{mkid}.json",
        "meta/instance.json",
    ]
    copies = await site.copies()
    assert copies["state"] == "ok" and copies["missing"] == 0 and copies["checkedAt"]


async def test_photos_can_be_read_with_only_the_bucket_and_the_kit(site: Site) -> None:
    await site.wizard()
    data = photo(1)
    await site.upload(site.owner, data)
    # No database from here on.
    assert await originals(site.bucket, site.kit) == {data}


async def test_saving_the_bucket_fails_when_the_keys_cannot_be_stored(site: Site) -> None:
    await site.confirm_kit()
    site.bucket.keys_down = True
    refused = await site.save_bucket()
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "storage_keys_not_saved"
    assert (await site.call("GET", "/api/admin/storage")).json()["configured"] is False

    site.bucket.keys_down = False
    assert (await site.save_bucket()).status_code == 200
    assert (await site.copies())["state"] == "ok"


async def test_a_bucket_of_another_server_is_refused(site: Site) -> None:
    await site.confirm_kit()
    other = b'{"format": 1, "instance_id": "%s", "master_key_id": "00000000000000ff"}'
    await site.bucket.put("meta/instance.json", other % str(uuid.uuid4()).encode())
    refused = await site.save_bucket()
    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"]["code"] == "bucket_instance_mismatch"
    assert site.bucket.names() == ["meta/instance.json"]
    assert (await site.call("GET", "/api/admin/storage")).json()["configured"] is False


async def test_an_invited_members_first_upload_publishes_their_key(site: Site) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    data = photo(2)
    await site.upload(member, data)  # their very first request
    assert await originals(site.bucket, site.kit) == {data}
    assert (await site.copies())["state"] == "ok"


async def test_a_member_without_a_key_copy_shows_in_the_status(site: Site) -> None:
    await site.wizard()
    await site.library(site.seed.session(site.seed.user("member")))  # signed in, nothing uploaded
    copies = await site.copies()
    assert copies["state"] == "missing" and copies["missing"] == 1
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"


async def test_uploads_after_a_library_key_rotation(site: Site) -> None:
    await site.wizard()
    before, after = photo(3), photo(4)
    await site.upload(site.owner, before)
    library = await site.library(site.owner)
    app = site.apps[0]
    async with app.state.sessionmaker() as db:  # as the CLI does while the bucket is away
        repo = SqlKeyRepository(db)
        version = await lifecycle.rotate_library_key(
            app.state.keyring, repo, library, actor_id=None
        )
    assert version == 2
    assert (await site.copies())["missing"] == 1

    site.bucket.keys_down = True
    refused = await site.begin(site.owner, after)
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "key_copy_unavailable"

    site.bucket.keys_down = False
    app.state.keyring.copies = type(app.state.keyring.copies)()  # skip the 5 s pause
    await site.upload(site.owner, after)
    assert len(site.bucket.names(f"keys/lib/{library}/")) == 2
    assert await originals(site.bucket, site.kit) == {before, after}


async def test_an_outage_refuses_uploads_and_stores_nothing(site: Site) -> None:
    await site.wizard()
    member = site.seed.session(site.seed.user("member"))
    site.bucket.keys_down = True
    for _ in range(2):  # the second one is answered from memory
        refused = await site.begin(member, photo(5))
        assert refused.status_code == 503, refused.text
        assert refused.json()["detail"]["code"] == "key_copy_unavailable"
        assert int(refused.headers["Retry-After"]) > 0
    assert (await site.call("GET", "/api/uploads", member)).json() == []
    assert site.bucket.names("o/") == []
    assert (await site.copies())["missing"] == 1


async def test_a_session_from_before_does_not_complete_without_the_copy(site: Site) -> None:
    await site.wizard()
    data = photo(6)
    begun = await site.begin(site.owner, data)
    upload_id = begun.json()["upload"]["id"]
    await site.send(site.owner, upload_id, data)
    # The copy vanishes, and the server restarts (it remembers nothing).
    await site.bucket.delete(site.bucket.names("keys/"))
    site.bucket.keys_down = True
    site.apps[0].state.keyring.copies = type(site.apps[0].state.keyring.copies)()
    path = f"/api/uploads/{upload_id}/complete"
    refused = await site.call("POST", path)
    assert refused.status_code == 503, refused.text
    assert refused.json()["detail"]["code"] == "key_copy_unavailable"

    site.bucket.keys_down = False
    site.apps[0].state.keyring.copies = type(site.apps[0].state.keyring.copies)()
    assert (await site.call("POST", path)).status_code in (200, 202)
    assert await originals(site.bucket, site.kit) == {data}


async def test_two_processes_at_once(site: Site) -> None:
    await site.wizard()
    site.process()
    await run_key_checks(site.apps[1])  # as at its start
    members = [site.seed.session(site.seed.user("member")) for _ in range(4)]
    files = [photo(10 + n) for n in range(8)]
    await asyncio.gather(
        *(
            site.upload(members[n % 4], data, api=site.clients[n // 4])
            for n, data in enumerate(files)
        ),
        site.worker_check(),
    )
    assert await originals(site.bucket, site.kit) == set(files)
    assert len(site.bucket.names("keys/lib/")) == 5  # four members and the owner
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"


async def test_the_worker_repairs_missing_and_damaged_copies(site: Site) -> None:
    await site.wizard()
    data = photo(7)
    await site.upload(site.owner, data)
    library = await site.library(site.owner)
    (name,) = site.bucket.names(f"keys/lib/{library}/")
    (system,) = site.bucket.names("keys/sys/")
    await site.bucket.put(name, b"damaged")
    await site.bucket.delete([system])

    site.bucket.keys_down = True
    with pytest.raises(StorageUnavailable):  # the job fails and is retried
        await site.worker_check()
    copies = await site.copies()
    assert (copies["state"], copies["problem"]) == ("error", "storage_unavailable")

    site.bucket.keys_down = False
    await site.worker_check()
    assert (await site.copies())["state"] == "ok"
    assert site.bucket.names("keys/sys/") == [system]
    assert await originals(site.bucket, site.kit) == {data}


async def test_a_changed_bucket_gets_the_keys(site: Site) -> None:
    """The connection now leads to another, empty bucket (possible while nothing is stored)."""
    await site.wizard()
    site.bucket = Bucket()
    assert (await site.save_bucket()).status_code == 200
    data = photo(8)
    await site.upload(site.owner, data)
    assert await originals(site.bucket, site.kit) == {data}


async def test_recheck_restores_the_copies(site: Site) -> None:
    await site.wizard()
    names = site.bucket.names("keys/")
    await site.bucket.delete(names)
    assert (await site.call("POST", "/api/admin/storage/recheck")).status_code == 200
    assert site.bucket.names("keys/") == names


async def test_without_a_bucket_the_worker_check_does_nothing(site: Site) -> None:
    await site.confirm_kit()
    await site.worker_check()
    assert (await site.copies())["state"] == "unchecked"


@pytest.fixture(autouse=True)
def _quiet(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """No key material in any log line of these flows."""
    caplog.set_level(logging.DEBUG, logger="openphotos")
    yield
    assert "wrapped_key" not in caplog.text and "example-secret" not in caplog.text
