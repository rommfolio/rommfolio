"""Recovery ordering. All entry points require the caller to hold the operation lock."""
from .downloads import recover_single
from .local_library import recover_media_removals, recover_removals
from .mappings import recover_moves
from .media_downloads import recover_media
from .multi_downloads import recover_sets


def recover_downloads(inventory, root):
    """Recover single-file and folder-game journals, in that order."""
    recover_single(inventory, root)
    return recover_sets(inventory, root)


def prepare_download(inventory, root, settings_file, config_file=None, *, on_warning=None):
    recover_moves(inventory, root, settings_file, config_file)
    warning = recover_downloads(inventory, root)
    if warning and on_warning:
        on_warning(warning)
    return warning


def recover_pending(inventory, root, settings_file, config_file=None, *, on_warning=None):
    """Finish journaled work without re-verifying unrelated installations."""
    warning = prepare_download(inventory, root, settings_file, config_file, on_warning=on_warning)
    recover_removals(inventory, config_file)
    return warning


def recover_pending_media(inventory):
    recover_media(inventory)
    return recover_media_removals(inventory)
