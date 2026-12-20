import pytest
from conformance import ObjectStoreConformance

from openphotos.storage import MemoryStore


class TestMemoryStoreConformance(ObjectStoreConformance):
    @pytest.fixture
    def store(self) -> MemoryStore:
        return MemoryStore()
