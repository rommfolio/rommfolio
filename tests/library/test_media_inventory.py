import pytest
from _inventory_fixtures import history_entries

from rommfolio.library.inventory import Inventory
from rommfolio.library.media_inventory import check_claim, owned, recorded_root, select_root


def test_missing_media_still_reserves_slot_without_install_or_history(tmp_path):
    inventory = Inventory(tmp_path / "inventory")
    with inventory.transaction(immediate=True) as db:
        select_root(db, tmp_path)
        db.execute("INSERT INTO media_files VALUES(1,'covers','SNES/covers/Game.png',3,'abc')")
    inventory = Inventory(inventory.file)
    assert not inventory.entries() and not history_entries(inventory)
    with inventory.transaction() as db:
        assert recorded_root(db) == tmp_path
        assert owned(db, 1, "covers").digest == "abc"
        check_claim(db, 1, "covers", "SNES/covers/Game.jpg")
        for path in ("snes/covers/game.jpg", "SNES/covers/Game.png/child.png", "SNES/covers"):
            with pytest.raises(ValueError, match="Conflicting"):
                check_claim(db, 2, "covers", path)
        select_root(db, None)
        assert not owned(db, 1, "covers")


@pytest.mark.parametrize("kind", ["covers", "all:box2d:one"])
def test_pending_claim_normalization_and_prefix_boundaries(tmp_path, kind):
    inventory = Inventory(tmp_path / "inventory")
    with inventory.transaction() as db:
        db.execute("INSERT INTO media_writes VALUES(1,?,?,-1,'','stage','inode',NULL)",
                   (kind, "gc/covers/Café.part"))
    with Inventory(inventory.file).transaction() as db:
        check_claim(db, 1, kind, "gc/covers/Café.jpg")
        check_claim(db, 2, kind, "gc/covers/Café Two.jpg")
        for conflict in ("GC/covers/Cafe\u0301.png", "gc/covers/Café/child.jpg",
                         "gc/covers/Café.part/child.jpg", "gc/covers.jpg"):
            with pytest.raises(ValueError, match="Conflicting"):
                check_claim(db, 2, kind, conflict)
