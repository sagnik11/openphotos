import pytest


@pytest.fixture
def anyio_backend() -> str:
    # Only asyncio is installed (trio is not a dependency).
    return "asyncio"
