"""Read-only discovery of recorded ROM states and verified installation candidates."""
from collections import Counter

from ..romm.catalogue import discovery_listing
from ..romm.client import MAX_GAMES_PER_REQUEST
from .destinations import resolve_layout, validate_layout
from .filesystem import PathClaims, parent_directory, path_key, safe_path
from .local_library import recorded_state
from .preflight import inspect_candidate
from .results import InstallationStatus, check_switch_cancelled
from .verification import ScanVerification, file_manifest, matches_rom


def discover(client, platforms, root_fd, overrides, recorded, pinned, *, cancel, progress, live=False):
    """Return state changes, verified candidates and counts before ownership checks."""
    scan = ScanVerification(cancel, progress)
    known_ids = {entry.rom_id for entry in recorded}
    counts = Counter()
    observed = []
    catalogue = None if live else discovery_listing(client)
    if catalogue is not None:
        platforms = catalogue.platforms
    reported = {platform["id"] for platform in platforms}
    managed = {}
    for entry in recorded:
        if (reported or catalogue is not None) and entry.platform_id not in reported:
            continue
        if catalogue is not None and catalogue.games[entry.platform_id] is None:
            managed.setdefault(entry.platform_id, []).extend(member.path for member in entry.members)
        try:
            state = recorded_state(root_fd, entry, scan=scan)
        except OSError as exc:
            raise OSError(f"Could not read recorded ROM {entry.title}: {exc}") from exc
        if state != entry.state:
            observed.append((state, entry.install_id))
        counts["conflict" if state == "modified" else state] += 1

    candidates = []
    matched = set()
    mapped = []
    layouts = pinned.copy()
    for platform in platforms:
        try:
            layouts[platform["id"]] = resolve_layout(platform, overrides,
                                                     recorded=pinned.get(platform["id"]))
        except ValueError:
            layouts.pop(platform["id"], None)
            counts["skipped"] += 1
    for platform in platforms:
        check_switch_cancelled(cancel)
        slug = platform.get("fs_slug")
        if not slug:
            continue
        layout = layouts.get(platform["id"])
        if not layout:
            continue
        try:
            validate_layout(layout, (v for k, v in layouts.items() if k != platform["id"]))
        except ValueError:
            counts["conflict"] += 1
            continue
        folder = layout.folder
        mapped.append(path_key(folder))
        scan.report(f"Discovering games in {folder}")
        names = _platform_names(root_fd, folder, scan.index)
        if not names:
            continue
        listing = catalogue.games[platform["id"]] if catalogue is not None else None
        if catalogue is not None and listing is None:
            # A hidden platform has no current listing. Managed files and sets
            # were checked above and don't require a server connection.
            known = {path_key(path[len(folder) + 1:].partition("/")[0])
                     for path in managed.get(platform["id"], ()) if path.startswith(folder + "/")}
            if not names.keys() - known:
                continue
        if listing is None:
            listing = _platform_listing(client, platform["id"], folder, scan)
        for game in listing:
            check_switch_cancelled(cancel)
            rom_id = game["id"]
            if rom_id in known_ids or path_key(game["fs_name"]) not in names:
                continue
            if rom_id in matched:
                raise ValueError(f"RomM listed ROM {rom_id} as a match in more than one platform.")
            matched.add(rom_id)
            scan.report(f"Fetching manifest for {game['fs_name']}")
            detail, candidate = _inspect_listed_game(client, game, root_fd, folder, platform["id"], scan)
            if candidate.status is InstallationStatus.INSTALLED:
                candidates.append((detail, candidate, layout))
            else:
                counts["skipped"] += 1

    unmapped = []
    if catalogue is not None:
        claims = PathClaims(mapped)
        for title, slug in catalogue.absent:
            check_switch_cancelled(cancel)
            folder = overrides.get(slug, slug)
            if claims.overlaps([path_key(folder)]):
                continue
            try:
                safe_path(folder)
                with parent_directory(root_fd, folder + "/scan", missing_ok=True, index=scan.index) as fd:
                    if fd is not None:
                        unmapped.append((folder, title))
            except (ValueError, OSError):
                continue  # An old mapping is not authority to follow links or inspect files.
    return observed, candidates, counts, tuple(unmapped)


def _platform_names(root_fd, folder, index):
    try:
        safe_path(folder)
        with parent_directory(root_fd, folder + "/scan", missing_ok=True, index=index) as platform_fd:
            if platform_fd is None:
                return set()  # An optional platform directory need not exist.
            return index.names(platform_fd)
    except (OSError, ValueError) as exc:
        raise OSError(f"Could not read the mapped platform folder {folder}: {exc}") from exc


def _platform_listing(client, platform_id, folder, scan):
    expected_total = None
    seen = set()
    offset = 0
    while expected_total is None or offset < expected_total:
        scan.report(f"Listing {folder}: {offset} games checked")
        try:
            page = client.games(platform_id, offset, limit=MAX_GAMES_PER_REQUEST)
            items, total = page["items"], page["total"]
            if type(total) is not int or total < 0 or (expected_total is not None and total != expected_total):
                raise ValueError("the listing total is missing or changed mid-scan")
            end = offset + len(items)
            if end > total or (not items and offset < total):
                raise ValueError("the listing ended before all results could be read, or exceeded its total")
            expected_total = total
            for game in items:
                ident = game["id"]
                if type(ident) is not int or ident in seen or "/" in safe_path(game["fs_name"]):
                    raise ValueError("a game entry is invalid or repeated")
                seen.add(ident)
        except OSError as exc:
            raise OSError(f"Could not read the RomM listing for platform {platform_id}: {exc}") from exc
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Could not read the complete RomM listing for platform {platform_id}: {exc}") from exc
        yield from items
        offset = end


def _inspect_listed_game(client, game, root_fd, folder, platform_id, scan):
    rom_id = game["id"]
    try:
        detail = client.api(f"roms/{rom_id}")
    except (OSError, ValueError) as exc:
        raise ValueError(f"Could not fetch the RomM manifest for ROM {rom_id} ({game['fs_name']}): {exc}") from exc
    try:
        if (not matches_rom(detail, rom_id) or detail["fs_name"] != game["fs_name"]
                or detail.get("platform_id") not in (None, platform_id)):
            raise ValueError("the ROM no longer matches its listing")
        members = file_manifest(detail, folder)
        candidate = inspect_candidate(root_fd, detail, folder, members, scan=scan)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Could not verify the manifest for ROM {rom_id} ({game['fs_name']}): {exc}") from exc
    except OSError as exc:
        raise OSError(f"Could not read ROM {rom_id} ({game['fs_name']}) for verification: {exc}") from exc
    return {**detail, "platform_id": platform_id}, candidate
