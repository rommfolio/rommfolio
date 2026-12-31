import pytest
from _inventory_fixtures import ROM_CONTENT, checksummed_game, preflight

from rommfolio.library.results import InstallationStatus
from rommfolio.library.verification import file_manifest


@pytest.fixture
def single_game():
    return checksummed_game()


@pytest.fixture
def nested_game(single_game):
    return dict(single_game, fs_name="Game", has_simple_single_file=False, files=[
        dict(single_game["files"][0], file_path=f"roms/snes/Game/Disc {disc}")
        for disc in (1, 2)
    ])


@pytest.fixture
def installed_game(selected_library, single_game):
    root = selected_library.selection().root
    (root / "snes").mkdir()
    (root / "snes/game.rom").write_bytes(ROM_CONTENT)
    result = preflight(selected_library, single_game, root, "snes")
    assert result.status is InstallationStatus.INSTALLED
    entry, = selected_library.entries()
    assert entry.members == file_manifest(single_game, "snes")
    return entry
