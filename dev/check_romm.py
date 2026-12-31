"""Opt in with pytest dev/check_romm.py against the disposable local RomM only."""

import hashlib
import socket
from contextlib import closing, contextmanager
from io import BytesIO
from threading import Event
from uuid import uuid4

import pytest
import setup
from mock_library import MANUAL, PAYLOAD
from urllib3 import encode_multipart_formdata

from rommfolio.config import write_config
from rommfolio.library.inventory import Inventory
from rommfolio.library.results import DownloadCancelled, InstallationStatus
from rommfolio.library.transfers import DownloadRequest, Transfer
from rommfolio.library.verification import file_manifest
from rommfolio.romm.browsing import GameBrowser, GameQuery
from rommfolio.romm.catalogue import sync_catalogue
from rommfolio.romm.client import RommClient, RommHttpError
from rommfolio.romm.media import game_media


@pytest.fixture
def workspace():
    with setup.temporary_workspace() as root:
        yield root


@pytest.fixture
def client(workspace):
    with closing(RommClient(setup.URL, setup.TOKEN.read_text())) as reader:
        yield reader


def test_platform_only_token(client):
    with closing(RommClient(setup.URL, setup.access_token(["platforms.read"]))) as limited:
        assert limited.platforms() == client.platforms()
        with pytest.raises(RommHttpError) as denied:
            limited.games(None, 0, limit=1)
        assert denied.value.status == 403
        client.games(None, 0, limit=1)


def upload(access, platform_id, filename, content, *, rom_id=None):
    session = setup.api("roms/upload/start", data={"rom_id": rom_id}, bearer=access, headers={
        "x-upload-platform": str(platform_id), "x-upload-filename": filename,
        "x-upload-total-size": str(len(content)), "x-upload-total-chunks": "1",
    })
    path = "roms/upload/" + session["upload_id"]
    setup.api(path, method="PUT", data=content, bearer=access, headers={"x-chunk-index": "0"})
    setup.api(path + "/complete", method="POST", bearer=access)


@contextmanager
def temporary_game(access, platform, stem):
    original = stem + ".bin"
    upload(access, platform["id"], original, PAYLOAD)
    setup.scan(access)
    page = setup.api(f"roms?platform_ids={platform['id']}&search_term={stem}", bearer=access)
    row, = [item for item in page["items"] if item["fs_name"] == original]
    ident = row["id"]
    try:
        yield ident
    finally:
        current = setup.api(f"roms/{ident}", bearer=access)
        if (current["platform_id"] != platform["id"] or current["fs_path"] != "roms/nes"
                or current["fs_name"] not in (original, stem)):
            pytest.fail(f"Refusing to remove unexpected RomM entry {ident}")
        result = setup.api("roms/delete", data={"roms": [ident], "delete_from_fs": [ident]},
                           bearer=access)
        assert result["successful_items"] == 1
        setup.scan(access)


def check_download(client, game):
    member, = file_manifest(game, "nes")
    assert member.path == "nes/" + game["fs_name"]
    assert member.size == len(PAYLOAD)
    assert (member.algorithm, member.digest) == ("sha1", hashlib.sha1(PAYLOAD).hexdigest())
    path = f"/api/roms/{game['id']}/content/{game['fs_name']}"
    with client._response(path, None, "identity") as response:
        assert response.status == 200
        assert int(response.headers["Content-Length"]) == len(PAYLOAD)
        assert response.headers.get("Content-Encoding", "identity") == "identity"
        assert "attachment" in response.headers["Content-Disposition"]

    cancel = Event()
    partial = BytesIO()
    with pytest.raises(DownloadCancelled):
        client.stream_rom(game, partial, cancel, lambda *_: cancel.set())
    assert 0 < partial.tell() < len(PAYLOAD)
    retry = BytesIO()
    client.stream_rom(game, retry, Event(), lambda *_: None)
    assert retry.getvalue() == PAYLOAD


def check_layout(root, client, platform, game, layout):
    roms, media, gamelists = root / "roms", root / "media", root / "gamelists"
    for folder in (roms, media, gamelists):
        folder.mkdir(parents=True)
    config = root / "config.json"
    write_config(config, {"media_folder": str(media), "es_de_folder": str(root),
                          "frontend": "es-de" if layout == "es-de" else "manual",
                          "media_download_format": layout, "verify_downloads": True})
    inventory = Inventory(root / "inventory.sqlite3")
    with inventory.transaction() as db:
        inventory.set_selection(db, roms, 0)
    request = DownloadRequest.from_game(game, platform, inventory.selection())
    transfer = Transfer(inventory, client, root / "platform-folders.json", config, request)
    outcome = transfer.run(lambda *_: None)
    assert outcome.result.status is InstallationStatus.INSTALLED and not outcome.has_warnings, outcome
    folder = roms / "nes" / game["fs_name"]
    filename = game["fs_name"] + ".bin"
    assert (folder / filename).read_bytes() == PAYLOAD
    assert (folder / "launch.m3u").read_text() == filename
    manual = (f"manuals/{game['fs_name']}/launch.pdf" if layout == "es-de"
              else f"{game['name']} [{game['id']}]/manual-001.pdf")
    assert (media / "nes" / manual).read_bytes() == MANUAL


def test_library_lifecycle(client, workspace, monkeypatch):
    access = setup.access_token(["platforms.write", "roms.write", "roms.read", "tasks.run"])
    if not any(p["fs_slug"] == "nes" for p in client.platforms()):
        setup.api("platforms", data={"fs_slug": "nes"}, bearer=access)
    platform = next(p for p in client.platforms() if p["fs_slug"] == "nes")
    stem = "rf" + uuid4().hex
    original = stem + ".bin"
    query = GameQuery(platform["id"], search=stem)

    def cached(reader):
        return [item["fs_name"] for item in GameBrowser(reader).load(query).items]

    sync_catalogue(client, download_all_covers=False)
    assert not cached(client)
    with temporary_game(access, platform, stem) as ident:
        listing, = client.games_by_ids([ident])
        assert listing["fs_name"] == original and listing["fs_size_bytes"] == len(PAYLOAD)
        game = client.api(f"roms/{ident}")
        assert game["id"] == ident and game["platform_id"] == platform["id"]
        assert game["fs_name"] == original and game["has_simple_single_file"]
        check_download(client, game)
        sync_catalogue(client, manual=True, download_all_covers=False)
        assert cached(client) == [original]

        # RomM promotes the flat file to a folder, retaining the same ID.
        upload(access, platform["id"], "launch.m3u", original.encode(), rom_id=ident)
        body, content_type = encode_multipart_formdata({"test.pdf": ("test.pdf", MANUAL)})
        setup.api(f"roms/{ident}/manuals", data=body, bearer=access,
                  headers={"Content-Type": content_type, "x-upload-filename": "test.pdf"})
        setup.scan(access)
        game = client.api(f"roms/{ident}")
        assert game["fs_name"] == stem and not game["has_simple_single_file"]
        assert {m.path: m.size for m in file_manifest(game, "nes")} == {
            f"nes/{stem}/{original}": len(PAYLOAD), f"nes/{stem}/launch.m3u": len(original),
        }
        asset, = game_media(game)
        assert asset.kind == "manual"
        assert asset.path == f"/assets/romm/resources/roms/{platform['id']}/{ident}/manual/{ident}.pdf"
        for layout in ("es-de", "all"):
            check_layout(workspace / layout, client, platform, game, layout)
        sync_catalogue(client, manual=True, download_all_covers=False)
        assert cached(client) == [stem]

    # A fresh client must still see the last disk snapshot after a failed sync.
    def offline(*args):
        raise ConnectionRefusedError

    with monkeypatch.context() as patch, closing(RommClient(setup.URL, client.token)) as restarted:
        patch.setattr(socket.socket, "connect", offline)
        with pytest.raises(ConnectionError):
            sync_catalogue(restarted)
        assert cached(restarted) == [stem]
    sync_catalogue(client, manual=True, download_all_covers=False)
    assert not cached(client)
    with pytest.raises(RommHttpError) as missing:
        client.api(f"roms/{ident}")
    assert missing.value.status == 404
