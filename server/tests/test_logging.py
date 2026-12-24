import io
import json
import logging
from collections.abc import Iterator

import pytest
from pydantic import SecretStr

from openphotos.logging import QUIET_LIBRARIES, ContextLogger, configure_logging
from openphotos.storage import StorageError
from openphotos.storage.retry import RetryPolicy
from openphotos.storage.s3 import S3Config, S3Store

KEY_ID = "AKIALOGTESTKEYID0001"
SECRET = "log-test-secret-do-not-leak"


@pytest.fixture
def output() -> Iterator[io.StringIO]:
    """What the server writes at ``OPENPHOTOS_LOG_LEVEL=DEBUG``; restores the loggers after."""
    names = (*QUIET_LIBRARIES, None)
    levels = {name: logging.getLogger(name).level for name in names}
    handlers = logging.getLogger().handlers[:]
    configure_logging("DEBUG")
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    yield stream
    logging.getLogger().handlers[:] = handlers
    for name, level in levels.items():
        logging.getLogger(name).setLevel(level)


def test_a_line_keeps_its_own_fields_beside_those_of_the_context(output: io.StringIO) -> None:
    log = ContextLogger(logging.getLogger("openphotos.test"), {"job_id": "7", "stage": "thumb"})
    log.info("job %s", "succeeded", extra={"outcome": "succeeded", "duration_ms": 12})
    log.info("job started")
    first, second = map(json.loads, output.getvalue().splitlines())
    assert (first["msg"], first["outcome"], first["duration_ms"]) == (
        "job succeeded",
        "succeeded",
        12,
    )
    assert first["job_id"] == second["job_id"] == "7"
    assert "outcome" not in second


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_debug_logs_hold_no_bucket_credentials(output: io.StringIO) -> None:
    store = S3Store(
        S3Config(
            bucket="photos",
            region="us-east-1",
            endpoint_url="http://127.0.0.1:9",  # nothing listens: the request is signed, then fails
            access_key_id=SecretStr(KEY_ID),
            secret_access_key=SecretStr(SECRET),
        ),
        retry_policy=RetryPolicy(attempts=1),
    )
    try:
        with pytest.raises(StorageError):
            await store.head("o/ab/hello")
    finally:
        await store.aclose()
    logging.getLogger("openphotos.test").debug("our own debug lines stay")
    text = output.getvalue()
    assert "our own debug lines stay" in text
    assert KEY_ID not in text and SECRET not in text and "Signature=" not in text


def test_a_stricter_level_applies_to_the_libraries_too(output: io.StringIO) -> None:
    configure_logging("ERROR")
    for name in QUIET_LIBRARIES:
        assert logging.getLogger(name).level == logging.ERROR
