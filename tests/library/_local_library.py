"""A temporary library with one downloaded ROM."""
import hashlib
from threading import Event
from types import SimpleNamespace

from _inventory_fixtures import LibraryFixture

from rommfolio.library.local_library import preview_removal, remove
from rommfolio.library.operations import change_mapping, download, select_library


class LocalLibraryFixture(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.body = b"original ROM"
        self.game = {
            "id": 1, "name": "Game", "platform_id": 8, "fs_name": "Game.rom",
            "fs_path": "roms/snes", "has_simple_single_file": True,
            "files": [{"file_name": "Game.rom", "file_path": "roms/snes",
                       "file_size_bytes": len(self.body),
                       "sha1_hash": hashlib.sha1(self.body).hexdigest()}],
        }
        self.client = SimpleNamespace(server="server", stream_rom=lambda g, out, c, p: out.write(self.body))
        self.download(self.game)
        self.rom = self.root / "snes/Game.rom"

    def preview(self):
        return self.inventory.entries()[0]

    def selection(self):
        return self.inventory.selection()

    def download(self, game):
        return download(self.inventory, self.client, game, self.root, "snes", Event(), lambda *_: None,
                        settings_file=self.config, selection=self.selection())

    def removal_preview(self, entry, platforms=()):
        return preview_removal(self.inventory, entry, selection=self.selection(),
                               settings_file=self.config, platforms=platforms)

    def remove(self, entry):
        return remove(self.inventory, self.removal_preview(entry), settings_file=self.config, platforms=())

    def select_library(self, platforms, root):
        return select_library(self.inventory, self.config, self.client, platforms, root,
                              selection=self.selection()).scan.verified

    def change(self, target):
        return change_mapping(self.inventory, self.config, "snes", target, ["snes", "nes"],
                              selection=self.selection())
