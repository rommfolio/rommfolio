"""The synthetic endpoint and local generator must describe the same games."""

from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree

import pytest
from _loopback import loopback_server

from rommfolio.library.verification import file_manifest
from rommfolio.romm.catalogue import sync_catalogue
from rommfolio.romm.client import RommClient, RommHttpError


@pytest.fixture
def catalogue(monkeypatch, loopback_http, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "dev"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    import large_catalogue

    with loopback_server(large_catalogue.Handler) as server:
        server.count = 100_001
        with closing(RommClient(f"https://127.0.0.1:{server.server_port}", "test")) as client:
            yield large_catalogue, server, client


def test_tail_page_details_and_artwork(catalogue):
    source, _, client = catalogue
    page = client.games(None, 99_999, limit=10, with_ids=True)
    assert page["total"] == 100_001
    assert page["rom_id_index"] == list(range(1, 100_002))
    assert page["items"] == list(source.rows([100_000, 100_001]))
    assert client.games(1, 25_000, limit=10)["items"] == page["items"][-1:]
    game = client.api("roms/100001")
    assert game["name"] == page["items"][-1]["name"]
    assert file_manifest(game, "nes")[0].size == game["fs_size_bytes"]
    assert client.read(game["path_cover_large"], 4096).startswith(b"\x89PNG")
    with pytest.raises(RommHttpError) as error:
        client.api("roms/100002")
    assert error.value.status == 404


def test_sync_across_page_boundary(catalogue, monkeypatch):
    # Check the generated icons without loading Glycin in the sync workers.
    def check_icon(data, allowed, edge):
        assert ElementTree.fromstring(data).tag == "{http://www.w3.org/2000/svg}svg"

    monkeypatch.setattr("rommfolio.romm.artwork.image_frame", check_icon)
    source, server, client = catalogue
    server.count = 1001
    assert client.games_by_ids([1, 1001], with_files=True) == list(source.rows([1, 1001], files=True))
    result = sync_catalogue(client, download_all_covers=False)
    assert result.games == 1001 and not result.warnings
