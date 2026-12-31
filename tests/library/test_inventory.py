import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest
from _inventory_fixtures import InventoryFixture, history_entries, preflight, set_library

from rommfolio.library.inventory import SCHEMA_VERSION, IncompatibleInventory, Inventory
from rommfolio.library.results import InstallationStatus
from rommfolio.library.verification import Member, quarantine_path


class InventoryTests(InventoryFixture, unittest.TestCase):
    def test_history_pages_cross_active_boundary_without_skipping_newer_finished_rows(self):
        platform = {"id": 8}
        older = self.inventory.history.start(self.game, platform, 10)
        self.inventory.history.finish(older, "downloaded", "")
        first = self.inventory.history.start(self.game, platform, 10)
        second = self.inventory.history.start(self.game, platform, 10)
        newest = self.inventory.history.start(self.game, platform, 10)
        self.inventory.history.finish(newest, "downloaded", "")
        page, more = self.inventory.history.batch(2)
        self.assertTrue(more)
        self.assertEqual([event.id for event in page], [second, first])
        page, more = self.inventory.history.batch(2, before=page[-1].history_key)
        self.assertFalse(more)
        self.assertEqual([event.id for event in page], [newest, older])
        events = history_entries(self.inventory, page_size=1)
        self.assertEqual([event.id for event in events], [second, first, newest, older])

    def test_removal_history_rolls_back_if_inventory_deletion_fails(self):
        self.put_rom(self.content)
        self.preflight()
        entry, = self.inventory.entries()
        operation = self.inventory.begin_removal(entry.install_id)
        with self.inventory.transaction() as db:
            db.execute("""CREATE TRIGGER refuse_delete BEFORE DELETE ON installs
                          BEGIN SELECT RAISE(ABORT, 'delete failed'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "delete failed"):
            self.inventory.finish_removal(entry, operation, blocked=False)
        self.assertEqual(history_entries(self.inventory), [])
        self.assertEqual(self.inventory.entries()[0].state, "removing")
        self.assertTrue(self.inventory.has_pending_work())

    def test_new_inventory_has_unselected_root(self):
        new = Inventory(self.root.parent / "new.sqlite3")
        self.assertIsNone(new.selection().root)
        self.assertEqual(new.selection().generation, 0)

    def test_restart_after_interrupted_publication_sees_the_old_or_new_complete_library(self):
        self.put_rom(self.content)
        self.assertEqual(self.preflight().status, InstallationStatus.INSTALLED)
        original = self.inventory.selection()
        entries = self.inventory.entries()
        event = self.inventory.history.start(self.game, {"id": 8}, len(self.content))
        self.inventory.history.finish(event, "downloaded", "")
        candidate = Inventory(self.root.parent / "candidate.sqlite3")
        other_root = self.root.with_name("other-library")
        (other_root / "snes").mkdir(parents=True)
        (other_root / "snes/game.rom").write_bytes(self.content)
        set_library(candidate, other_root)
        self.assertEqual(preflight(candidate, dict(self.game, id=2), other_root, "snes").status,
                         InstallationStatus.INSTALLED)

        worker = """
import os
import sys

from rommfolio.library.inventory import Inventory

live = Inventory(sys.argv[1])
candidate = Inventory(sys.argv[2])
set_selection = live.set_selection

def exit_before_commit(db, root, generation):
    set_selection(db, root, generation)
    os._exit(73)

live.set_selection = exit_before_commit
live.replace_library(candidate, expected=live.selection())
"""
        interrupted = subprocess.run([sys.executable, "-c", worker, str(self.inventory.file), str(candidate.file)],
                                     cwd=Path(__file__).resolve().parents[2] / "src",
                                     capture_output=True, text=True, timeout=10)
        self.assertEqual(interrupted.returncode, 73, interrupted.stderr)
        reopened = Inventory(self.inventory.file)
        self.assertEqual(reopened.selection(), original)
        self.assertEqual(reopened.entries(), entries)
        self.assertEqual([row.id for row in history_entries(reopened)], [event])

        published = reopened.replace_library(candidate, expected=original)
        restarted = Inventory(self.inventory.file)
        self.assertEqual(restarted.selection(), published)
        self.assertEqual((published.root, published.generation), (other_root, original.generation + 1))
        new_entry, = restarted.entries()
        self.assertEqual((new_entry.rom_id, new_entry.root, new_entry.members),
                         (2, str(other_root), entries[0].members))
        self.assertFalse(restarted.has_pending_work())
        self.assertEqual([row.id for row in history_entries(restarted)], [event])

    def test_installation_identity_is_unique_by_rom_id(self):
        with self.inventory.transaction() as db:
            db.execute("INSERT INTO installs(id,rom_id,state,title) VALUES(1,7,'installed','Game')")
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO installs(id,rom_id,state,title) VALUES(3,7,'installed','Other')")

    def test_grid_statuses_query_only_requested_roms_without_reading_members(self):
        with self.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(rom_id,state,title) VALUES (?,?,'Game')",
                           ((rom, "missing") for rom in range(1, 5001)))
            db.execute("UPDATE installs SET state='installed' WHERE rom_id=1")

        statements = []
        connect = self.inventory.connect

        def trace_connection():
            db = connect()
            db.set_trace_callback(statements.append)
            return db

        with patch.object(self.inventory, "connect", side_effect=trace_connection):
            statuses = self.inventory.statuses(range(1, 101))
            self.assertEqual(self.inventory.statuses([]), {})
        self.assertEqual(statuses, {rom: "installed" if rom == 1 else "missing"
                                    for rom in range(1, 101)})
        self.assertEqual(len(statements), 1)
        self.assertNotIn("members", statements[0])

    def test_library_problems_use_recorded_members_and_sort_by_display_title_then_id(self):
        with self.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(id,rom_id,state,title,platform_id) VALUES (?,?,?,?,?)", [
                (1, 10, "installed", "Game", 8), (2, 20, "missing", "Zelda", 8), (3, 30, "pending", "Game", 8),
                (4, 40, "modified", "Zelda", 8), (5, 50, "removing", "Game", 8), (6, 60, "incomplete", "", 8),
            ])
            db.executemany("""
                INSERT INTO members VALUES (?,?,?,10,'sha1','')
            """, [(2, "snes/a.rom", "snes/a.rom"), (4, "snes/b.rom", "snes/b.rom"),
                  (6, "snes/set/disc2.rom", "snes/set/disc2.rom"),
                  (6, "snes/set/disc1.rom", "snes/set/disc1.rom")])

        self.root.rmdir()
        offline = Inventory(self.inventory.file)
        self.assertEqual(history_entries(offline), [])
        problems = offline.library_problems()
        self.assertEqual([(p.install_id, p.rom_id, p.title, p.state) for p in problems], [
            (6, 60, "disc1.rom", "incomplete"), (2, 20, "Zelda", "missing"),
            (4, 40, "Zelda", "modified"),
        ])
        self.assertEqual([m.path for m in problems[0].members],
                         ["snes/set/disc1.rom", "snes/set/disc2.rom"])
        self.assertEqual(problems[0].root, str(self.root))
        set_library(offline, None)
        self.assertEqual(offline.library_problems(), [])

    def test_installed_games_and_counts_exclude_problem_records(self):
        with self.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(id,rom_id,state,title,platform_id) VALUES (?,?,?,?,?)", [
                (1, 7, "installed", "Game", 4),
                (3, 8, "missing", "Missing", 4),
                (5, 10, "installed", "Another platform", 5),
                (6, 11, "installed", "No platform", None),
                (7, 12, "incomplete", "Incomplete", 4),
                (8, 13, "modified", "Modified", 4),
            ])
        scoped = self.inventory.installed_games(4)
        self.assertEqual([game.rom_id for game in scoped], [7])
        self.assertIs(self.inventory.installed_games(4), scoped)
        self.assertEqual(self.inventory.platform_download_counts(), {4: 1, 5: 1, None: 1})
        self.assertCountEqual([game.rom_id for game in self.inventory.installed_games()], [7, 10, 11])
        self.assertEqual(self.inventory.statuses([8, 12, 13]),
                         {8: "missing", 12: "incomplete", 13: "modified"})

        with self.inventory.transaction() as db:
            db.execute("UPDATE installs SET state='missing' WHERE rom_id=7")
        self.assertCountEqual([game.rom_id for game in self.inventory.installed_games()], [10, 11])

    def test_entries_filter_installations_and_group_ordered_members(self):
        with self.inventory.transaction() as db:
            db.executemany("INSERT INTO installs(id,rom_id,state,title) VALUES (?,?,?,'')", [
                (1, 7, "installed"),
                (3, 9, "missing"),
                (4, 8, "installed"),
            ])
            db.executemany("""
                INSERT INTO members(install_id,path,path_key,size,algorithm,digest)
                VALUES (1,?,?,10,'sha1','')
            """, [("z.rom", "z.rom"), ("a.rom", "a.rom")])

        entries = self.inventory.entries()
        self.assertEqual([entry.install_id for entry in entries], [1, 3, 4])
        self.assertEqual(entries[0].title, "a.rom")
        self.assertEqual([member.path for member in entries[0].members], ["a.rom", "z.rom"])
        self.assertEqual(entries[1].members, [])
        self.assertEqual(self.inventory.entries(7), entries[:1])
        self.assertEqual(self.inventory.entries(install_id=3), entries[1:2])

    def test_completion_failure_rolls_back_installation_and_history_and_keeps_journal(self):
        event = self.inventory.history.start(self.game, {"id": 8}, 10)
        operation = preflight(self.inventory, self.game, self.root, "snes", history_id=event).operation
        with closing(self.inventory.connect()) as db, db:
            db.execute("""CREATE TRIGGER fail_completion BEFORE DELETE ON operations
                          BEGIN SELECT RAISE(ABORT, 'journal failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "journal failure"):
            self.inventory.complete_operation(operation)
        entry, = self.inventory.entries()
        self.assertEqual(entry.state, "pending")
        row, = history_entries(self.inventory)
        self.assertEqual((row.id, row.state, row.size), (event, "active", 10))
        with closing(self.inventory.connect()) as db:
            self.assertEqual(self.inventory.pending_operation(db, entry.install_id)[0], operation)

    def test_remap_only_changes_the_source_subtree(self):
        source = "Nintendo/SNES"
        preflight(self.inventory, self.game, self.root, source)
        preflight(self.inventory, dict(self.game, id=2), self.root, source + "-extra")
        preflight(self.inventory, dict(self.game, id=3), self.root, source + "/imports")

        self.inventory.remap_paths(source, "Consoles/SFC")

        for rom_id, folder in ((1, "Consoles/SFC"),
                               (2, "Nintendo/SNES-extra"),
                               (3, "Consoles/SFC/imports")):
            entry, = self.inventory.entries(rom_id)
            self.assertEqual(entry.members[0].path, f"{folder}/game.rom")
            self.assertEqual(self.inventory.created_directories(entry.install_id), [folder])

    def test_path_remapping_rolls_back_members_if_directory_update_fails(self):
        self.preflight()
        with closing(self.inventory.connect()) as db, db:
            db.execute("""CREATE TRIGGER fail_remap BEFORE UPDATE ON created_dirs
                          BEGIN SELECT RAISE(ABORT, 'directory failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "directory failure"):
            self.inventory.remap_paths("snes", "new-snes")
        entry, = self.inventory.entries()
        self.assertEqual(entry.members[0].path, "snes/game.rom")
        self.assertEqual(self.inventory.created_directories(entry.install_id), ["snes"])
        with closing(self.inventory.connect()) as db:
            key, = db.execute("SELECT path_key FROM members").fetchone()
        self.assertEqual(key, "snes/game.rom")

    def test_caller_transaction_owns_stage_and_move_journals(self):
        operation = self.preflight().operation
        move = ("move-id", "snes", "snes", "new-snes")
        with (
            self.assertRaisesRegex(RuntimeError, "interrupted"),
            self.inventory.transaction(immediate=True) as db,
        ):
            self.inventory.record_download_set(db, operation, "snes/Game", "snes/.stage")
            self.inventory.record_move(db, move)
            raise RuntimeError("interrupted")
        self.assertEqual(self.inventory.pending_moves(), [])
        with closing(self.inventory.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM download_sets").fetchone()[0], 0)
        with self.inventory.transaction(immediate=True) as db:
            self.inventory.record_download_set(db, operation, "snes/Game", "snes/.stage")
            self.inventory.record_move(db, move)
        self.assertEqual(self.inventory.pending_moves(), [move])
        with closing(self.inventory.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM download_sets").fetchone()[0], 1)


@pytest.mark.parametrize("version", [0, SCHEMA_VERSION - 1, SCHEMA_VERSION + 1],
                         ids=["populated-unversioned", "previous", "future"])
def test_reopen_rejects_incompatible_schema_without_losing_pending_work(selected_library, single_game, version):
    preflight(selected_library, single_game, selected_library.selection().root, "snes")
    reopened = Inventory(selected_library.file)
    assert reopened.has_pending_work()
    with reopened.transaction() as db:
        db.execute(f"PRAGMA user_version={version}")
    before = reopened.file.read_bytes()
    with pytest.raises(IncompatibleInventory, match="pending recovery journals"):
        Inventory(reopened.file)
    assert reopened.file.read_bytes() == before
    assert reopened.has_pending_work()


def test_removal_reservation_failure_leaves_no_journal(selected_library, installed_game):
    with selected_library.transaction() as db:
        db.execute("""CREATE TRIGGER fail_removal BEFORE UPDATE OF state ON installs
                      WHEN NEW.state='removing'
                      BEGIN SELECT RAISE(ABORT, 'state failure'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="state failure"):
        selected_library.begin_removal(installed_game.install_id)
    assert selected_library.entries() == [installed_game]
    assert selected_library.pending_removals() == {}


def test_file_check_reads_only_installed_entries_in_requested_scope(selected_library):
    inventory = selected_library
    with inventory.transaction() as db:
        for ident, platform, state in [(1, 4, "installed"), (2, 4, "modified"), (3, 5, "installed")]:
            game = {"id": ident, "name": str(ident), "platform_id": platform}
            members = [Member(f"games/{ident}", 10, "md5", "a" * 32)]
            inventory.record_installation(db, game, members, "games", state=state)

    assert inventory.installed_by_rom_ids([2, 3]) == inventory.entries(3)
    assert inventory.installed_on_platforms([4]) == inventory.entries(1)
    assert inventory.installed_on_platforms([]) == []


def test_constraints_protect_pending_replacement_and_cascade_on_release(tmp_path):
    inventory = Inventory(tmp_path / "inventory")
    game = {"id": 1, "name": "Game"}
    trusted = Member("nes/Game", 1, "sha256", "a" * 64)
    pending = Member(trusted.path, 1, "", "")
    with inventory.transaction() as db:
        install = inventory.record_installation(db, game, [trusted], "nes", state="missing")
        operation = inventory.reserve_download(db, install, "single-file", game, [pending], "nes", None)
        db.execute("INSERT INTO media_writes VALUES(1,'covers','cover',-1,'','stage','inode',NULL)")
        for statement in (
            "UPDATE installs SET state='unknown'",
            "UPDATE operations SET kind='other'",
            "UPDATE download_attempts SET replacing=2",
            "UPDATE members SET size=1.5",
            "UPDATE members SET algorithm='unknown'",
            "UPDATE replacement_members SET size=-1",
            "UPDATE replacement_members SET digest='untyped'",
            "UPDATE media_writes SET size=-2",
            "UPDATE media_writes SET digest='premature'",
            "INSERT INTO members VALUES(1,'NES/game','nes/game',1,'','')",
        ):
            with pytest.raises(sqlite3.IntegrityError):
                db.execute(statement)

    inventory = Inventory(inventory.file)
    inventory.release(operation)
    with inventory.transaction() as db:
        assert not db.execute("SELECT * FROM download_attempts").fetchall()
        assert not db.execute("SELECT * FROM replacement_members").fetchall()
        assert db.execute("SELECT digest FROM members").fetchone() == (trusted.digest,)
        assert db.execute("SELECT size FROM media_writes").fetchone() == (-1,)


@pytest.mark.parametrize("size", [0, -1])
def test_history_rejects_unbounded_fetch_sizes(tmp_path, size):
    history = Inventory(tmp_path / "inventory").history
    with pytest.raises(ValueError):
        history.batch(size)


def test_invalid_history_writes_roll_back_retry(tmp_path):
    inventory = Inventory(tmp_path / "inventory")
    history = inventory.history
    game = {"id": 1, "name": "Game"}
    event = history.start(game, {"id": 2}, None)
    with pytest.raises(sqlite3.IntegrityError):
        history.finish(event, "unknown", "")
    history.finish(event, "failed", "Offline")
    with pytest.raises(sqlite3.IntegrityError):
        history.start(game, {"id": 2}, -1)
    assert [(row.id, row.state) for row in history_entries(inventory)] == [(event, "failed")]


def test_preflight_claims_include_nested_paths_and_pending_quarantine(tmp_path):
    inventory = Inventory(tmp_path / "inventory")
    member = Member("NES/Set/Game", 1, "sha256", "a" * 64)
    with inventory.transaction(immediate=True) as db:
        install = inventory.record_installation(db, {"id": 1, "name": "Game"}, [member], "NES", state="removing")
        operation = inventory.record_operation(db, install, "remove")
        quarantine = str(quarantine_path(operation, member.path)).casefold()
        for path in ("nes/set", "nes/set/game", "nes/set/game/sub", quarantine, quarantine + "/sub"):
            assert inventory.conflicts_with_members(db, [path], -1)
            assert not inventory.conflicts_with_members(db, [path], install)
        assert not inventory.conflicts_with_members(db, ["nes/set2", "nes/set/game.rom"], -1)
