"""Read-only ROM verification and transactional destination claims."""
import errno
import os
from dataclasses import dataclass, replace
from pathlib import PurePosixPath

from .filesystem import DirectoryIndex, available_bytes, open_root, path_key
from .results import RECOVERY_HINT, InstallationResult, InstallationStatus
from .verification import Member, Verification, inspect_member


def format_size(size):
    from gi.repository import GLib

    return GLib.format_size(size) if type(size) is int and 0 <= size < 2**64 else "—"


def classify_members(root_fd, members, *, scan=None, managed=False):
    # Discard the snapshot before staging, cleanup or publication can mutate the tree.
    index = DirectoryIndex() if scan is None and len(members) > 1 else None
    try:
        states = {inspect_member(root_fd, member, scan=scan, directory_index=index) for member in members}
    except OSError:
        if scan is not None:
            raise  # Abort the scan rather than publishing partial observations.
        return InstallationStatus.UNAVAILABLE
    if Verification.UNSAFE in states or Verification.MISMATCH in states or Verification.NO_DIGEST in states:
        return InstallationStatus.MODIFIED if managed else InstallationStatus.CONFLICT
    if {Verification.VERIFIED, Verification.MISSING} <= states:
        return InstallationStatus.INCOMPLETE
    if states == {Verification.VERIFIED}:
        return InstallationStatus.INSTALLED
    return InstallationStatus.MISSING


@dataclass(frozen=True)
class InspectedCandidate:
    members: list[Member]
    target_directory: str | None
    status: InstallationStatus

    @property
    def claim_paths(self):
        if self.target_directory is not None:
            return (path_key(self.target_directory),)
        return tuple(path_key(member.path) for member in self.members)


def inspect_candidate(root_fd, game, platform_folder, members, *, fingerprints=None, scan=None):
    """Verify a manifest without reserving a destination or writing inventory."""
    if fingerprints:
        members = [replace(member, algorithm="sha256", digest=fingerprints[member.path])
                   if not member.digest and member.path in fingerprints else member for member in members]
    target = None if game.get("has_simple_single_file") else f"{platform_folder}/{game['fs_name']}"
    return InspectedCandidate(members, target, classify_members(root_fd, members, scan=scan))


def _game_directory_conflict(root_fd, target):
    """Reject an existing folder we cannot adopt, without following symlinks."""
    fd = os.dup(root_fd)
    try:
        for part in PurePosixPath(target).parts:
            next_fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = next_fd
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno not in (errno.ENOTDIR, errno.ELOOP):
            return InstallationResult(InstallationStatus.UNAVAILABLE, "Could not access the game directory.")
        return InstallationResult(
            InstallationStatus.CONFLICT, "Conflict: the game directory cannot be used safely.")
    finally:
        os.close(fd)
    return InstallationResult(
        InstallationStatus.CONFLICT, "Conflict: the game directory already exists; it will not be merged.")


def run_preflight(inventory, game, root, platform_folder, members, *, history_id=None, gamelist_update=None, layout=None) -> InstallationResult:
    """Adopt or reserve validated members under the caller’s lock for the selected root."""
    # Only locally fingerprinted downloads can substitute for absent server hashes.
    stored = inventory.stored_fingerprints(game["id"])
    with open_root(root) as root_fd:
        candidate = inspect_candidate(root_fd, game, platform_folder, members, fingerprints=stored)
        if candidate.status is InstallationStatus.UNAVAILABLE:
            return InstallationResult(candidate.status, "Could not read the destination to verify ROM files.")
        if candidate.status is InstallationStatus.MISSING and candidate.target_directory is not None:
            conflict = _game_directory_conflict(root_fd, candidate.target_directory)
            if conflict is not None:
                return conflict
        free = available_bytes(root_fd)

    if candidate.status is InstallationStatus.CONFLICT:
        return InstallationResult(InstallationStatus.CONFLICT,
                                  "Conflict: a destination exists but cannot be verified.")
    if candidate.status is InstallationStatus.INCOMPLETE:
        return InstallationResult(InstallationStatus.INCOMPLETE,
                                  "Incomplete installation: some expected files are missing.")
    installed = candidate.status is InstallationStatus.INSTALLED
    required = sum(member.size for member in candidate.members)
    if not installed and free < required:
        return InstallationResult(
            InstallationStatus.INSUFFICIENT_SPACE,
            f"Insufficient space: need at least {format_size(required)}.")

    # Keep the destination claim and all its rows in one writer transaction.
    with inventory.transaction(immediate=True) as db:
        install_id = inventory.installation_id(db, game["id"])
        if install_id and inventory.pending_operation(db, install_id):
            return InstallationResult(
                InstallationStatus.PENDING, f"A pending operation already reserves this game. {RECOVERY_HINT}")
        wanted = {path_key(member.path) for member in candidate.members}
        if install_id and inventory.member_path_keys(db, install_id) != wanted:
            return InstallationResult(
                InstallationStatus.CONFLICT, "Conflict: an existing installation is recorded at a different path.")
        if inventory.conflicts_with_members(db, candidate.claim_paths, install_id or -1):
            return InstallationResult(
                InstallationStatus.CONFLICT, "Conflict: another installation reserves this destination.")
        if installed:
            install_id = inventory.record_installation(
                db, game, candidate.members, platform_folder, state="installed")
            inventory.record_layout(db, install_id, game.get("platform_id"), layout)
            inventory.set_gamelist_update(db, install_id, gamelist_update)
            if history_id is not None:
                inventory.history.record_download(db, history_id, install_id)
            return InstallationResult(
                InstallationStatus.INSTALLED, f"Installed: verified {len(candidate.members)} ROM file(s).")
        kind = "single-file" if candidate.target_directory is None else "multi-file"
        # Only the server manifest can validate a new stream, not a prior local fingerprint.
        operation = inventory.reserve_download(
            db, install_id, kind, game, members, platform_folder, history_id, gamelist_update)
        if layout:
            inventory.record_layout(db, inventory.installation_id(db, game["id"]), game["platform_id"], layout)
    return InstallationResult(
        InstallationStatus.READY, f"Ready: {len(candidate.members)} file(s), {format_size(required)} required for staging.",
        operation)
