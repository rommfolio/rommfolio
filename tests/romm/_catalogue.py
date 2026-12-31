"""Simulated RomM listings backed by a real SQLite catalogue."""
import os
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from rommfolio.romm.catalogue import open_catalogue
from rommfolio.romm.client import RommClient


def game(i, seconds=None):
    return dict(id=i, platform_id=4, name=f"Game {i}", fs_name=f"{i}.rom", fs_size_bytes=15,
                hltb_metadata={"main_story": seconds}, regions=["US", "EU"], languages=["en"],
                alternative_names=["Alias"], metadatum=dict(genres=["Puzzle"], player_count="2",
                developers=["Studio"], publishers=["Publisher"], first_release_date=10, average_rating=90.5),
                rom_user=dict(status="finished", backlogged=True, now_playing=True, updated_at="synthetic"),
                igdb_metadata={"discard": "raw-provider-data"})


class CatalogueFixture(unittest.TestCase):
    def new_client(self, server, token):
        return self.enterContext(closing(RommClient(server, token)))

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, XDG_CACHE_HOME=str(self.root)))
        self.client = self.new_client("https://EXAMPLE.org/", "secret-token")
        self.rows = [game(2, 7200), game(3)]
        self.client.api = Mock(side_effect=self.api)
        self.client.read_artwork = Mock(return_value=(b"<svg/>", None, None))
        self.enterContext(patch("rommfolio.romm.artwork.image_frame"))
        self.pages = []
        self.lookups = []

    def api(self, path):
        if path == "platforms":
            return [dict(id=4, name="SNES", slug="snes", fs_slug="sfc", rom_count=37)]
        params = parse_qs(urlsplit(path).query)
        if "rom_ids" in params:
            ids = list(map(int, params["rom_ids"]))
            self.lookups.append(ids)
            return {"items": [r for r in self.rows if r["id"] in ids]}
        self.pages.append(params)
        offset, limit = int(params["offset"][0]), int(params["limit"][0])
        items = self.rows[offset:offset + limit]
        if params["with_provider_metadata"] == ["false"]:
            items = [dict(r, hltb_metadata=None) for r in items]
        page = {"items": items}
        if params["with_rom_id_index"] == ["true"]:
            page.update(total=len(self.rows), rom_id_index=[r["id"] for r in self.rows])
        return page

    def query(self, sql):
        with closing(open_catalogue(self.client)) as db:
            return db.execute(sql).fetchall()
