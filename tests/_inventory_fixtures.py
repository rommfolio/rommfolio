"""A temporary inventory and a checksummed ROM for reservation tests."""
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from rommfolio.library.destinations import write_overrides
from rommfolio.library.inventory import Inventory
from rommfolio.library.preflight import run_preflight
from rommfolio.library.verification import file_manifest


def history_entries(inventory, page_size=100):
    entries = []
    before = None
    while True:
        page, more = inventory.history.batch(page_size, before=before)
        entries.extend(page)
        if not more:
            return entries
        before = page[-1].history_key


def preflight(inventory, game, root, folder, *, history_id=None):
    return run_preflight(inventory, game, root, folder, file_manifest(game, folder), history_id=history_id)


def stage_with_save(inventory):
    root = inventory.selection().root
    game = checksummed_game()
    game.update(id=901, fs_name="Interrupted", has_simple_single_file=False)
    game["files"][0].update(id=1, file_path="roms/snes/Interrupted")
    operation = preflight(inventory, game, root, "snes").operation
    stage = f"snes/.rommfolio-{operation}.part"
    with inventory.transaction() as db:
        inventory.record_download_set(db, operation, "snes/Interrupted", stage)
    folder = root / stage
    folder.mkdir(parents=True)
    save = folder / "save.sav"
    save.write_bytes(b"save")
    return save


def empty_library(base):
    root = base / "roms"
    root.mkdir()
    inventory = Inventory(base / "inventory.sqlite3")
    set_library(inventory, root)
    return inventory


class LibraryFixture:
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.inventory = empty_library(base)
        self.root = self.inventory.selection().root
        self.config = base / "platform-folders.json"

    def assert_no_pending(self):
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(list(self.root.rglob("*.part")), [])


ROM_CONTENT = b"known ROM content"


def checksummed_game():
    return {
        "id": 1, "fs_name": "game.rom", "fs_path": "roms/snes",
        "has_simple_single_file": True,
        "files": [{"file_name": "game.rom", "file_path": "roms/snes",
                   "file_size_bytes": len(ROM_CONTENT),
                   "sha1_hash": hashlib.sha1(ROM_CONTENT).hexdigest()}],
    }


class InventoryFixture(LibraryFixture):
    def setUp(self):
        super().setUp()
        self.content = ROM_CONTENT
        self.game = checksummed_game()

    def preflight(self, game=None):
        return preflight(self.inventory, game or self.game, self.root, "snes")

    def put_rom(self, content):
        (self.root / "snes").mkdir(exist_ok=True)
        (self.root / "snes/game.rom").write_bytes(content)


def set_library(inventory, root):
    """Configure a test inventory without invoking discovery."""
    current = inventory.selection()
    with inventory.transaction() as db:
        inventory.set_selection(db, root, current.generation + 1 if current else 0)
    return inventory.selection()


def configure_window_library(window, root, overrides=None):
    set_library(window.inventory, root)
    window.rom_root = root
    write_overrides(window.settings_file, overrides or {})


def active_transfer(window, game, platform):
    """Set up an active attempt without scheduling the worker."""
    from rommfolio.library.transfers import DownloadRequest, Transfer

    configure_window_library(window, window.settings_file.parent)
    request = DownloadRequest.from_game(game, platform, window.inventory.selection())
    transfer = Transfer(window.inventory, window.client, window.settings_file, window.config_file, request)
    window.download_manager.active = transfer
    return transfer
