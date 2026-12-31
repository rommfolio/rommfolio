import pytest


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    """Never update a developer's ES-DE gamelists during test installs."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / ".cache"))


@pytest.fixture
def loopback_http(monkeypatch):
    """Exercise the real pool over plaintext only on a test listener."""
    from urllib3.connection import HTTPConnection, HTTPSConnection

    def connect(connection):
        assert connection.host == "127.0.0.1"
        HTTPConnection.connect(connection)
        connection.is_verified = True

    monkeypatch.setattr(HTTPSConnection, "connect", connect)


@pytest.fixture
def selected_library(tmp_path):
    from _inventory_fixtures import empty_library

    return empty_library(tmp_path)
