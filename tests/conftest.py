"""Safety for every test: nothing may reach a real chat."""
import pytest

from hermes_cctv import delivery


@pytest.fixture(autouse=True)
def no_real_messages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(delivery, "find_hermes", lambda: None)
