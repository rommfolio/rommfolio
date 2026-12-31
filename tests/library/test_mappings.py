import hashlib
import unittest
from unittest.mock import patch

from _inventory_fixtures import history_entries, preflight

from rommfolio.library import mappings
from rommfolio.library.destinations import read_overrides, write_overrides
from rommfolio.library.filesystem import publish
from rommfolio.library.inventory import Inventory
from rommfolio.library.local_library import quarantine_name, remove
from rommfolio.library.operations import change_mapping, refresh
from rommfolio.library.results import InstallationStatus

from ._local_library import LocalLibraryFixture


class MappingTests(LocalLibraryFixture, unittest.TestCase):
    def test_mapping_rejects_tab_before_saving_or_journaling(self):
        for slug in ("nes", "snes"):
            with self.subTest(slug=slug):
                with self.assertRaises(ValueError):
                    change_mapping(self.inventory, self.config, slug, "Super\tNintendo",
                                   ["snes", "nes"], selection=self.selection())
                self.assertFalse(self.config.exists())
                self.assertEqual(self.inventory.pending_moves(), [])
                self.assertEqual(list(self.root.iterdir()), [self.rom.parent])
                self.assertEqual(self.rom.read_bytes(), self.body)

        refresh(self.inventory, self.config)
        self.change("Super Nintendo")
        self.assertEqual(read_overrides(self.config)["snes"], "Super Nintendo")
        self.assertEqual((self.root / "Super Nintendo/Game.rom").read_bytes(), self.body)

    def test_mapping_moves_only_managed_files_and_updates_records(self):
        save = self.rom.with_suffix(".sav")
        save.write_bytes(b"save")
        self.change("Nintendo-sfc")
        target = self.root / "Nintendo-sfc"
        self.assertFalse(self.rom.exists())
        self.assertEqual((target / "Game.rom").read_bytes(), self.body)
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual(read_overrides(self.config)["snes"], "Nintendo-sfc")
        self.assertEqual(self.preview().members[0].path, "Nintendo-sfc/Game.rom")
        self.remove(self.preview())
        self.assertEqual(save.read_bytes(), b"save")

    def import_set(self):
        game = dict(self.game, id=2, fs_name="Set", has_simple_single_file=False, files=[])
        paths = []
        for disc in ("Disc 1", "Disc 2"):
            folder = self.root / "snes/Set" / disc
            folder.mkdir(parents=True)
            track = folder / "track.bin"
            track.write_bytes(self.body)
            paths.append(track)
            game["files"].append(dict(self.game["files"][0], file_name=track.name,
                                      file_path=f"roms/snes/Set/{disc}"))
        preflight(self.inventory, game, self.root, "snes")
        return paths

    def test_missing_or_changed_member_blocks_entire_move_before_journaling(self):
        first, last = self.import_set()
        entries = self.inventory.entries()
        last.unlink()
        for body in (None, b"x" * len(self.body)):
            with self.subTest(body=body):
                if body:
                    last.write_bytes(body)
                with self.assertRaisesRegex(ValueError, "Missing|Modified"):
                    self.change("sfc")
                self.assertEqual(self.inventory.entries(), entries)
                self.assertFalse(self.inventory.has_pending_work())
                self.assertFalse(self.config.exists())
                self.assertFalse((self.root / "sfc").exists())
                self.assertEqual(self.rom.read_bytes(), self.body)
                self.assertEqual(first.read_bytes(), self.body)
                self.assertEqual(last.read_bytes() if last.exists() else None, body)

    def test_partial_set_move_rechecks_both_sides_offline_before_resuming(self):
        first, last = self.import_set()
        save = first.with_suffix(".sav")
        save.write_bytes(b"keep")
        unknown = last.parent.parent / "untracked.rom"
        unknown.write_bytes(self.body)
        entries = self.inventory.entries()
        moved = self.root / "sfc/Set/Disc 1/track.bin"

        def interrupt(src, name, target, dst):
            publish(src, name, target, dst)
            if moved.exists():
                raise OSError("interrupted")

        with (
            patch.object(mappings, "publish", side_effect=interrupt),
            self.assertRaisesRegex(OSError, "interrupted"),
        ):
            self.change("sfc")
        self.assertFalse(first.exists())
        self.assertEqual(moved.read_bytes(), self.body)
        self.inventory = Inventory(self.inventory.file)
        journal, = self.inventory.pending_moves()
        for path in (moved, last):
            with self.subTest(path=path):
                path.write_bytes(b"modified")
                with self.assertRaisesRegex(ValueError, "Modified"):
                    refresh(self.inventory, self.config)
                self.assertEqual(path.read_bytes(), b"modified")
                self.assertEqual(self.inventory.pending_moves(), [journal])
                self.assertEqual(self.inventory.entries(), entries)
                self.assertFalse(self.config.exists())
                self.assertTrue(last.exists())
                path.write_bytes(self.body)

        refresh(self.inventory, self.config)
        self.assertFalse(self.inventory.has_pending_work())
        self.assertEqual(read_overrides(self.config), {"snes": "sfc"})
        self.assertEqual(save.read_bytes(), b"keep")
        self.assertEqual(unknown.read_bytes(), self.body)
        self.assertFalse(last.parent.exists())
        entry, = self.inventory.entries(2)
        self.assertEqual([member.path for member in entry.members],
                         ["sfc/Set/Disc 1/track.bin", "sfc/Set/Disc 2/track.bin"])
        for member in entry.members:
            self.assertEqual((self.root / member.path).read_bytes(), self.body)

    def test_directory_substituted_after_verification_is_never_published(self):
        finish = mappings.finish_move

        def substitute(*args):
            self.rom.unlink()
            self.rom.mkdir()
            (self.rom / "save").write_bytes(b"keep")
            finish(*args)

        with (
            patch.object(mappings, "finish_move", side_effect=substitute),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.change("sfc")
        with self.assertRaisesRegex(ValueError, "unsafe"):
            refresh(self.inventory, self.config)
        self.assertEqual((self.rom / "save").read_bytes(), b"keep")
        self.assertFalse((self.root / "sfc/Game.rom").exists())
        self.assertEqual(len(self.inventory.pending_moves()), 1)

    def test_pending_folder_journal_without_members_never_renames_unmanaged_files(self):
        source = self.root / "nes"
        source.mkdir()
        save = source / "game.sav"
        save.write_bytes(b"keep")
        with self.inventory.transaction() as db:
            self.inventory.record_move(db, ("old", "nes", "nes", "Nintendo"))
        refresh(self.inventory, self.config)
        self.assertEqual(save.read_bytes(), b"keep")
        self.assertFalse((self.root / "Nintendo").exists())
        self.assertEqual(read_overrides(self.config), {"nes": "Nintendo"})
        self.assertFalse(self.inventory.has_pending_work())

    def test_old_confirmation_cannot_delete_after_mapping_change(self):
        preview = self.removal_preview(self.preview())
        self.change("sfc")
        with self.assertRaisesRegex(ValueError, "changed"):
            remove(self.inventory, preview, settings_file=self.config, platforms=())
        self.assertTrue((self.root / "sfc/Game.rom").exists())

    def test_mapping_refuses_existing_or_overlapping_folders(self):
        (self.root / "sfc").mkdir()
        for target in ("sfc", "nes", "../outside", "snes/child", "SNES"):
            with self.subTest(target=target), self.assertRaises((ValueError, OSError)):
                self.change(target)
        self.assertTrue(self.rom.exists())
        self.assertEqual(read_overrides(self.config), {})

    def test_mapping_cannot_move_below_missing_foreign_rom(self):
        self.rom.unlink()
        save = self.rom.with_suffix(".sav")
        save.write_bytes(b"keep")
        source = self.root / "other"
        source.mkdir()
        (source / "Game.rom").write_bytes(self.body)
        preflight(self.inventory, dict(self.game, id=2), self.root, "other")
        write_overrides(self.config, {"snes": "other"})
        settings = self.config.read_bytes()
        entries = self.inventory.entries()

        def move(target):
            change_mapping(self.inventory, self.config, "snes", target, ["snes"],
                           selection=self.selection())

        for target in ("snes/game.rom/new", "snes/Game.rom/new", "SNES/GAME.ROM/new"):
            with self.subTest(target=target):
                with self.assertRaisesRegex(ValueError, "one local folder name"):
                    move(target)
                self.assertEqual(self.config.read_bytes(), settings)
                self.assertEqual(self.inventory.entries(), entries)
                self.assertFalse(self.inventory.has_pending_work())
                with self.inventory.transaction() as db:
                    self.assertCountEqual(self.inventory.claimed_path_keys(db, -1),
                                          ["snes/game.rom", "other/game.rom"])
                self.assertCountEqual(self.root.iterdir(), [source, self.rom.parent])
                self.assertEqual(list(self.rom.parent.iterdir()), [save])
                self.assertEqual(save.read_bytes(), b"keep")
                self.assertEqual((source / "Game.rom").read_bytes(), self.body)

        move("snes-extra")
        self.assertFalse(source.exists())
        moved, = self.inventory.entries(2)
        self.assertEqual(moved.members[0].path, "snes-extra/Game.rom")
        self.assertEqual((self.root / moved.members[0].path).read_bytes(), self.body)
        self.assertEqual(self.preview().members[0].path, "snes/Game.rom")

    def test_mapping_rejects_reserved_source_or_ancestor(self):
        self.change("Café")
        rom = self.root / "Café/Game.rom"
        rom.unlink()
        entries = self.inventory.entries()
        for source in ("Café/Game.rom", "Café/Game.rom/old", "Cafe\u0301/GAME.ROM/old"):
            with self.subTest(source=source):
                overrides = {"snes": source}
                write_overrides(self.config, overrides)
                with self.assertRaisesRegex(ValueError, "Another installation"):
                    self.change("new")
                self.assertEqual(read_overrides(self.config), overrides)
                self.assertEqual(self.inventory.entries(), entries)
                self.assertFalse(self.inventory.has_pending_work())
                self.assertEqual(list(self.root.rglob("*")), [rom.parent])

    def test_mapping_cannot_move_pending_member_or_use_its_quarantine_path(self):
        entry = self.preview()
        operation = self.inventory.begin_removal(entry.install_id)
        quarantine = quarantine_name(operation, entry.members[0])
        with self.assertRaisesRegex(ValueError, "pending operations"):
            self.change("new")
        with self.assertRaises(ValueError):
            change_mapping(self.inventory, self.config, "other", f"snes/{quarantine}/new",
                           ["other"], selection=self.selection())
        self.assertEqual(self.inventory.pending_removals(), {entry.install_id: operation})
        self.assertEqual(self.inventory.pending_moves(), [])
        self.assertFalse(self.config.exists())
        self.assertEqual(self.rom.read_bytes(), self.body)

    def test_mapping_blocks_normalized_claims_anywhere_under_either_folder(self):
        for folder in ("snes/Nested", "SFC/Nested"):
            with self.subTest(folder=folder):
                claim = preflight(self.inventory, dict(self.game, id=2), self.root, folder)
                self.assertIs(claim.status, InstallationStatus.READY)
                with self.assertRaisesRegex(ValueError, "Another installation|pending operations"):
                    self.change("sfc")
                self.assertEqual(self.inventory.pending_moves(), [])
                self.assertEqual(self.rom.read_bytes(), self.body)
                self.inventory.release(claim.operation)

    def test_mapping_rejects_normalized_source_and_target_collisions_before_journaling(self):
        for existing, target in (("NewCase", "newcase"), ("Games-Café", "Games-Cafe\u0301"), ("SNES", "sfc")):
            with self.subTest(existing=existing):
                neighbor = self.root / existing
                neighbor.mkdir(parents=True)
                save = neighbor / "keep.sav"
                save.write_bytes(b"save")
                with self.assertRaisesRegex(ValueError, "conflicting name"):
                    self.change(target)
                self.assertEqual(self.inventory.pending_moves(), [])
                self.assertFalse(self.config.exists())
                self.assertFalse((self.root / target).exists())
                self.assertEqual(self.rom.read_bytes(), self.body)
                self.assertEqual(save.read_bytes(), b"save")

    def test_mapping_collision_after_journaling_blocks_move_and_recovery(self):
        neighbor = self.root / "NewCase"
        finish_move = mappings.finish_move

        def introduce_collision(*args):
            neighbor.mkdir()
            (neighbor / "keep.sav").write_bytes(b"save")
            finish_move(*args)

        with (
            patch.object(mappings, "finish_move", side_effect=introduce_collision),
            self.assertRaisesRegex(ValueError, "conflicting name"),
        ):
            self.change("newcase")

        journal = self.inventory.pending_moves()
        self.assertEqual(len(journal), 1)
        with self.assertRaisesRegex(ValueError, "conflicting name"):
            refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.pending_moves(), journal)
        self.assertFalse(self.config.exists())
        self.assertEqual(self.preview().members[0].path, "snes/Game.rom")
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertFalse((self.root / "newcase").exists())

        backup = neighbor.rename(self.root / "backup")
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.pending_moves(), [])
        self.assertEqual(read_overrides(self.config)["snes"], "newcase")
        self.assertEqual(self.preview().members[0].path, "newcase/Game.rom")
        self.assertEqual((self.root / "newcase/Game.rom").read_bytes(), self.body)
        self.assertEqual((backup / "keep.sav").read_bytes(), b"save")

    def test_removal_during_interrupted_move_preserves_claims_until_recovery(self):
        filename = "WithoutHash.rom"
        manifest = dict(self.game["files"][0], file_name=filename, sha1_hash=None)
        self.download(dict(self.game, id=2, fs_name=filename, files=[manifest]))
        preview = self.removal_preview(self.inventory.entries(rom_id=2)[0])
        digest = hashlib.sha256(self.body).hexdigest()
        moved = self.root / "sfc" / filename
        save = self.root / "snes/WithoutHash.sav"
        save.write_bytes(b"save")

        with (
            patch.object(self.inventory, "remap_paths", side_effect=OSError("interrupted")),
            self.assertRaisesRegex(OSError, "interrupted"),
        ):
            self.change("sfc")
        self.assertFalse((self.root / "snes" / filename).exists())
        self.assertEqual(moved.read_bytes(), self.body)
        with self.assertRaisesRegex(ValueError, "pending"):
            remove(self.inventory, preview, settings_file=self.config, platforms=())

        def check_inventory(folder):
            self.assertEqual(self.inventory.stored_fingerprints(2), {f"{folder}/{filename}": digest})
            with self.inventory.transaction() as db:
                self.assertIn(f"{folder}/withouthash.rom", self.inventory.claimed_path_keys(db, -1))
            self.assertEqual(self.inventory.pending_removals(), {})
            self.assertNotIn("removed", [event.state for event in history_entries(self.inventory)])
            self.assertEqual(moved.read_bytes(), self.body)

        check_inventory("snes")
        self.inventory = Inventory(self.inventory.file)
        refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.pending_moves(), [])
        check_inventory("sfc")
        with self.assertRaisesRegex(ValueError, "changed"):
            remove(self.inventory, preview, settings_file=self.config, platforms=())
        fresh = self.inventory.entries(rom_id=2)[0]
        self.remove(fresh)
        self.assertFalse(moved.exists())
        self.assertEqual(save.read_bytes(), b"save")
        self.assertEqual((moved.parent / self.rom.name).read_bytes(), self.body)
        self.assertEqual([event.rom_id for event in history_entries(self.inventory)
                          if event.state == "removed"], [2])

    def test_mapping_crash_after_member_move_recovers(self):
        self.change("Nintendo-SNES")
        sibling = "Nintendo-SNES-extra"
        (self.root / sibling).mkdir()
        (self.root / sibling / "Game.rom").write_bytes(self.body)
        preflight(self.inventory, dict(self.game, id=2), self.root, sibling)
        unrelated, = self.inventory.entries(rom_id=2)

        with (
            patch.object(self.inventory, "remap_paths", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.change("Consoles-SFC")
        moved = self.root / "Consoles-SFC"
        self.assertEqual((moved / "Game.rom").read_bytes(), self.body)
        backup = moved.rename(self.root / "backup")
        moved.symlink_to(backup)
        with self.assertRaisesRegex(ValueError, "Not a safe platform folder"):
            refresh(self.inventory, self.config)
        self.assertEqual(len(self.inventory.pending_moves()), 1)
        self.assertEqual(read_overrides(self.config)["snes"], "Nintendo-SNES")
        self.assertEqual(self.preview().members[0].path, "Nintendo-SNES/Game.rom")

        moved.unlink()
        backup.rename(moved)
        refresh(self.inventory, self.config)
        self.assertEqual(read_overrides(self.config)["snes"], "Consoles-SFC")
        self.assertEqual(self.preview().state, "installed")
        self.assertEqual(self.preview().members[0].path, "Consoles-SFC/Game.rom")
        self.assertEqual(self.inventory.created_directories(self.preview().install_id), ["Consoles-SFC"])
        self.assertEqual(self.inventory.entries(rom_id=2), [unrelated])
        self.assertEqual(self.inventory.created_directories(unrelated.install_id), [sibling])

    def test_switch_recovers_the_pending_platform_move_before_scanning(self):
        with (
            patch("rommfolio.library.mappings.write_overrides", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.change("sfc")
        candidate = self.root.with_name("new-library")
        (candidate / "sfc").mkdir(parents=True)
        (candidate / "sfc" / self.rom.name).write_bytes(self.body)
        self.client.games = lambda *_args, **_kwargs: {"items": [self.game], "total": 1}
        self.client.api = lambda _: self.game

        self.assertEqual(self.select_library([{"id": 8, "fs_slug": "snes"}], candidate), 1)
        self.assertEqual(read_overrides(self.config), {"snes": "sfc"})
        self.assertEqual(self.preview().members[0].path, "sfc/Game.rom")
        self.assertEqual((self.root / "sfc" / self.rom.name).read_bytes(), self.body)
        self.assertFalse(self.inventory.has_pending_work())

    def test_switch_does_not_scan_a_candidate_removed_by_recovery(self):
        selected = self.selection()
        candidate = self.rom.parent
        with (
            patch("rommfolio.library.mappings.publish", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.change("sfc")

        with (
            patch.object(self.client, "games", create=True) as games,
            self.assertRaisesRegex(ValueError, "ROM library folder could not be reopened"),
        ):
            self.select_library([{"id": 8, "fs_slug": "snes"}], candidate)
        games.assert_not_called()
        self.assertEqual(self.selection(), selected)
        self.assertFalse(candidate.exists())
        self.assertEqual((self.root / "sfc" / self.rom.name).read_bytes(), self.body)
        self.assertEqual(read_overrides(self.config), {"snes": "sfc"})
        self.assertEqual(self.preview().members[0].path, "sfc/Game.rom")
        self.assertFalse(self.inventory.has_pending_work())

    def test_mapping_recovery_preserves_both_folders_until_a_conflict_is_resolved(self):
        target = self.root / "sfc"

        def conflict(old_fd, source, destination, new_fd):
            (target / self.rom.name).write_bytes(b"conflict")
            (target / "keep.txt").write_text("do not merge")
            publish(old_fd, source, destination, new_fd)

        with (
            patch("rommfolio.library.mappings.publish", side_effect=conflict),
            self.assertRaises(FileExistsError),
        ):
            self.change("sfc")

        journal = self.inventory.pending_moves()
        self.assertEqual(len(journal), 1)
        with self.assertRaisesRegex(ValueError, "Both ROM paths exist"):
            refresh(self.inventory, self.config)
        self.assertEqual((target / self.rom.name).read_bytes(), b"conflict")
        (target / self.rom.name).unlink()
        with self.assertRaisesRegex(ValueError, "Unexpected files in destination"):
            refresh(self.inventory, self.config)
        self.assertEqual(self.inventory.pending_moves(), journal)
        self.assertEqual(self.rom.read_bytes(), self.body)
        self.assertEqual(self.preview().members[0].path, "snes/Game.rom")
        self.assertEqual((self.selection().root, read_overrides(self.config)), (self.root, {}))

        candidate = self.root.with_name("other-library")
        candidate.mkdir()
        with self.assertRaisesRegex(ValueError, "Could not recover pending operations.*Unexpected files in destination"):
            self.select_library([], candidate)
        self.assertEqual(self.inventory.pending_moves(), journal)
        self.assertEqual(self.selection().root, self.root)
        self.assertEqual(list(candidate.iterdir()), [])
        self.assertEqual((target / "keep.txt").read_text(), "do not merge")

        competing_folder = self.root / "other"
        target.rename(competing_folder)
        refresh(self.inventory, self.config)
        entry, = self.inventory.entries()
        self.assertEqual((entry.state, entry.members[0].path), ("installed", "sfc/Game.rom"))
        self.assertEqual((target / self.rom.name).read_bytes(), self.body)
        self.assertEqual((competing_folder / "keep.txt").read_text(), "do not merge")
        self.assertFalse(self.rom.exists())
        self.assertEqual(self.inventory.pending_moves(), [])
        self.assertEqual((self.selection().root, read_overrides(self.config)), (self.root, {"snes": "sfc"}))
