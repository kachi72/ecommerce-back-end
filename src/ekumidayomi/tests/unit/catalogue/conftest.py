from unittest.mock import AsyncMock

import pytest

from ekumidayomi.catalogue import service


@pytest.fixture(autouse=True)
def stub_service_generation_sql(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub only the service module's database bump in isolated unit tests."""
    monkeypatch.setattr(service, "bump", AsyncMock())
