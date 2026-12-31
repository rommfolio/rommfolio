"""Public workflow boundaries: acquire the shared lock, recover, then run workers."""
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from ..config import read_config, save_connection, write_config
from ..romm.cache import clear_cache
from ..romm.client import request_cancellation
from . import mappings, recovery
from .destinations import (
    LibrarySelection,
    check_gamelist_root,
    check_selection,
    media_root,
    normalized_library_root,
    read_overrides,
    require_selection,
    save_media_root,
    write_overrides,
)
from .discovery import discover
from .downloads import download_single
from .filesystem import (
    PathClaims,
    check_directory_writable,
    check_open_root,
    open_root,
    operation_lock,
    path_key,
)
from .inventory import Inventory
from .media_inventory import recorded_root, select_root
from .multi_downloads import download_set
from .preflight import run_preflight
from .results import (
    RECOVERY_HINT,
    DownloadCancelled,
    InstallationStatus,
    check_switch_cancelled,
    with_recovery_hint,
)
from .verification import download_manifest


def download(inventory, client, game, root, platform_folder, cancel, progress, *,
             settings_file, selection, resolve_destination=None, verify_on_disk=False, history_id=None,
             verification=None, config_file=None, prepare_gamelist=None, get_layout=None, on_warning=None):
    single = game.get("has_simple_single_file")
    members = download_manifest(game, platform_folder)
    with operation_lock(inventory.lock_file):
        selected_root = require_selection(inventory, selection)
        if selected_root != root:
            raise ValueError("Download destination is outside the selected ROM library.")
        recovery.prepare_download(inventory, selected_root, settings_file, config_file, on_warning=on_warning)
        if resolve_destination is not None:
            # A recovered move can change the configured path before reservation.
            resolved_root, recovered_folder = resolve_destination()
            if resolved_root != selected_root:
                raise ValueError("Download destination is outside the selected ROM library.")
            if recovered_folder != platform_folder:
                platform_folder = recovered_folder
                members = download_manifest(game, platform_folder)
        result = run_preflight(inventory, game, selected_root, platform_folder, members,
                               history_id=history_id, layout=get_layout() if get_layout else None,
                               gamelist_update=prepare_gamelist(platform_folder, members) if prepare_gamelist else None)
        if result.status is not InstallationStatus.READY or not result.operation:
            return result
        if single:
            member, = members
            return download_single(inventory, client, game, root, result.operation, cancel, progress,
                                   member, verify_on_disk, verification)
        return download_set(inventory, client, game, root, platform_folder, result.operation,
                            cancel, progress, members, verify_on_disk, verification)


def change_es_de_folder(inventory, config_file, root, *, selection):
    with operation_lock(inventory.lock_file):
        check_selection(inventory, selection)
        inventory.check_no_library_move()
        config = read_config(config_file)
        if config.get("startup_hook"):
            raise ValueError("Turn off startup updates before changing the ES-DE data folder.")
        config["es_de_folder"] = str(normalized_library_root(root))
        check_gamelist_root(config, selection.root)
        with open_root(root) as fd:
            check_directory_writable(fd)
            check_open_root(root, fd)
        write_config(config_file, config, durable=True)


def change_media_folder(inventory, config_file, root, *, selection):
    with operation_lock(inventory.lock_file):
        check_selection(inventory, selection)
        inventory.check_no_library_move()
        with inventory.transaction(immediate=True) as db:
            select_root(db, normalized_library_root(root) if root else None)
            save_media_root(config_file, root, selection.root)


def refresh(inventory, settings_file, *, selection=None, config_file=None):
    """Report preserved files and any work deferred during recovery."""
    with operation_lock(inventory.lock_file):
        current = inventory.selection()
        if selection is not None and selection != current:
            raise ValueError("The selected ROM library changed. Refresh and try again.")
        if current.root is not None:
            inventory.check_no_library_move()
            if config_file is not None:
                # A crash after replacing config.json but before committing SQLite
                # must never resume writes in the abandoned folder.
                configured = media_root(read_config(config_file))
                with inventory.transaction() as db:
                    if recorded_root(db) is not None:
                        select_root(db, configured)
            warning = recovery.recover_pending(inventory, current.root, settings_file, config_file)
            media_warning = recovery.recover_pending_media(inventory)
            unfinished = _unfinished_work(inventory, current.root)
            return " · ".join(filter(None, (warning, media_warning, unfinished))) or None


def change_mapping(inventory, settings_file, slug, override, platform_slugs, *, selection, progress=None, config_file=None):
    with operation_lock(inventory.lock_file):
        root = require_selection(inventory, selection)
        recovery.recover_moves(inventory, root, settings_file, config_file)
        return mappings.change_mapping(inventory, root, settings_file, slug, override, platform_slugs, progress, config_file)


@dataclass(frozen=True)
class ScanSummary:
    verified: int = 0
    incomplete: int = 0
    conflicting: int = 0
    skipped: int = 0
    missing: int = 0
    unmapped: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class FolderSelectionResult:
    selection: LibrarySelection
    scan: ScanSummary | None = None


def select_library(inventory, settings_file, client, platforms, root, *, selection, cancel=None, progress=None,
                   config_file=None, on_warning=None):
    """Scan a candidate directory and publish it only if discovery succeeds."""
    chosen = Path(root)
    root = normalized_library_root(chosen)
    with operation_lock(inventory.lock_file):
        check_switch_cancelled(cancel)
        current = inventory.selection()
        if current != selection:
            raise ValueError("The selected ROM library changed. Choose the folder again.")
        # Validate the spelling the user picked before using the normalized path.
        # In particular, normalization must not hide a symlink followed by "..".
        with open_root(chosen) as root_fd:
            if current.root is not None and normalized_library_root(current.root) == root:
                _check_can_scan(inventory)
                overrides = read_overrides(settings_file)
                summary = _scan_library(inventory, client, platforms, current, root_fd, overrides,
                                        cancel=cancel, progress=progress)
                return FolderSelectionResult(current, summary)

            try:
                check_directory_writable(root_fd)
            except OSError as exc:
                raise OSError(f"Could not write to the new ROM library folder ({root}): {exc}") from exc
            check_switch_cancelled(cancel)
            if current.root is not None:
                _recover_before_switch(inventory, current.root, settings_file, config_file, on_warning)
            check_switch_cancelled(cancel)
            # Recovering a platform move may have updated the mappings.
            overrides = read_overrides(settings_file)
            # Move recovery can remove the chosen folder if it becomes empty.
            # Don't scan an open descriptor that no longer matches the chosen path.
            check_open_root(root, root_fd)
            with _fresh_inventory(root) as candidate:
                summary = _scan_library(candidate, client, platforms, candidate.selection(),
                                        root_fd, overrides, cancel=cancel, progress=progress)
                published = inventory.replace_library(candidate, expected=current, cancel=cancel)
        return FolderSelectionResult(published, summary)


@contextmanager
def _fresh_inventory(root):
    # Scratch cleanup can't undo a committed selection.
    with TemporaryDirectory(prefix="rommfolio-library-scan-", ignore_cleanup_errors=True) as temporary:
        candidate = Inventory(Path(temporary) / "inventory.sqlite3")
        with candidate.transaction() as db:
            candidate.set_selection(db, root, 0)
        yield candidate


def change_server(inventory, settings_file, config_file, url, client, platforms, *, cancel=None, on_warning=None):
    """Publish a validated connection with a fresh import, never the old ROM IDs."""
    with operation_lock(inventory.lock_file):
        current = inventory.selection()
        if current.root is not None:
            _recover_before_switch(inventory, current.root, settings_file, config_file, on_warning)
        _check_can_scan(inventory)
        with _fresh_inventory(current.root) as candidate:
            if current.root is not None:
                with open_root(current.root) as fd:
                    _scan_library(candidate, client, platforms, candidate.selection(), fd, {},
                                  cancel=cancel, progress=None, live=True)
            check_switch_cancelled(cancel)

            config = read_config(config_file)
            mappings_before = read_overrides(settings_file)
            clear_cache(client)
            # There is no shared transaction across JSON and SQLite. Disconnect first
            # so an interruption can never restore one URL with the other's records.
            preferences = config.copy()
            preferences.pop("connection", None)
            for key in ("hidden_platforms", "platform_layout", "platform_sort"):
                preferences.pop(key, None)
            write_config(config_file, preferences, durable=True)
            try:
                write_overrides(settings_file, {})
                selection = inventory.replace_library(candidate, expected=current, reset_server=True)
            except Exception:
                try:
                    write_overrides(settings_file, mappings_before)
                finally:
                    write_config(config_file, config)
                raise
            save_connection(config_file, url, client.token)
            return selection


def _recover_before_switch(inventory, root, settings_file, config_file, on_warning):
    inventory.check_no_library_move()
    if not inventory.has_pending_work(include_media=False):
        return
    try:
        with open_root(root):
            pass  # Report an inaccessible current folder before recovery can swallow the error.
        recovery.recover_pending(inventory, root, settings_file, config_file, on_warning=on_warning)
    except (OSError, ValueError) as exc:
        message = f"Could not recover pending operations in the current ROM library ({root}): {exc}"
        raise ValueError(with_recovery_hint(message)) from exc

    if warning := _unfinished_work(inventory, root):
        raise ValueError(warning)


def _unfinished_work(inventory, root):
    remaining = inventory.pending_work_kinds()
    if remaining:
        labels = {"single-file": "download", "multi-file": "download", "download": "download",
                  "remove": "removal", "move": "platform folder move"}
        work = ", ".join(sorted({labels.get(kind, kind) for kind in remaining}))
        return (f"The current ROM library ({root}) still has unfinished work after recovery: {work}. "
                f"Check file access. {RECOVERY_HINT}")


def rescan_library(inventory, settings_file, client, platforms, *, selection, cancel=None, progress=None):
    """Rescan the selected folder with its trusted fingerprints; never write ROM files."""
    with operation_lock(inventory.lock_file):
        root = require_selection(inventory, selection)
        _check_can_scan(inventory)
        overrides = read_overrides(settings_file)
        with open_root(root) as root_fd:
            return _scan_library(inventory, client, platforms, selection, root_fd, overrides,
                                 cancel=cancel, progress=progress)


def _check_can_scan(inventory):
    if inventory.has_pending_work(include_media=False):
        raise ValueError(f"Resolve pending operations before scanning. {RECOVERY_HINT}")


def _scan_library(inventory, client, platforms, selection, root_fd, overrides, *, cancel, progress, live=False):
    """Collect observations without SQLite writes, then publish the full scan at once."""
    try:
        with request_cancellation(cancel):
            observed, candidates, counts, unmapped = discover(
                client, platforms, root_fd, overrides, inventory.entries(), inventory.platform_layouts(),
                cancel=cancel, progress=progress, live=live)
    except DownloadCancelled:
        check_switch_cancelled(cancel)
        raise
    check_switch_cancelled(cancel)
    check_open_root(selection.root, root_fd)
    with inventory.transaction(immediate=True) as db:
        if inventory.read_selection(db) != selection:
            raise ValueError("The selected ROM library changed. Refresh and try again.")
        claims = PathClaims(inventory.claimed_path_keys(db, -1))
        db.executemany("UPDATE installs SET state=? WHERE id=?", observed)
        for detail, candidate, layout in candidates:
            check_switch_cancelled(cancel)
            if claims.overlaps(candidate.claim_paths):
                counts["conflict"] += 1
                continue
            ident = inventory.record_installation(db, detail, candidate.members, layout.folder, state="installed")
            inventory.record_layout(db, ident, detail["platform_id"], layout, checked=True)
            claims.add(path_key(member.path) for member in candidate.members)
            counts["installed"] += 1
        check_switch_cancelled(cancel)

    return ScanSummary(counts["installed"], counts["incomplete"], counts["conflict"],
                       counts["skipped"], counts["missing"], unmapped)
