import pytest


@pytest.fixture(autouse=True)
def _isolated_db_keystore(monkeypatch):
    """Ensure pytest never touches the developer's real OS keystore (DPAPI / Keychain / Secret Service)."""
    test_key = b"\x5a\xa5DevExAI-Pytest-Isolated-Key!!\x01"
    assert len(test_key) == 32
    monkeypatch.setattr("devexai.store.keystore._test_key_provider", lambda _path: test_key)
