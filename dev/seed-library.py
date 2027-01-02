"""Copy a small developer-supplied library into the local Compose server and scan it."""

import argparse
import inspect
import subprocess
import tarfile
import xml.etree.ElementTree as ET
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

import mock_library
import setup

from rommfolio.library.media import plan_media
from rommfolio.library.verification import file_manifest
from rommfolio.romm.media import game_media


def inputs(root):
    root = root.resolve(strict=True)
    if root.is_relative_to(setup.LOCAL):
        raise SystemExit("Keep seed inputs outside dev/.local.")
    roms = root / "roms"
    if roms.is_symlink() or (root / "covers").is_symlink():
        raise SystemExit("Refusing symlinked input directories")
    entries = {}

    def raise_error(error):
        raise error

    for folder, directories, files in roms.walk(on_error=raise_error):
        if any((folder / name).is_symlink() for name in directories):
            raise SystemExit("Refusing linked ROM subtree")
        for name in files:
            source = folder / name
            if source.is_symlink() or not source.is_file():
                raise SystemExit(f"Not a regular file: {source}")
            relative = source.relative_to(roms)
            if len(relative.parts) < 2:
                raise SystemExit(f"Expected roms/<platform>/<game>: {source}")
            key = Path(*relative.parts[:2])
            entries.setdefault(key, {})[str(relative)] = source.stat().st_size
    if not entries:
        raise SystemExit("No files under roms/<platform>/<game>.")
    covers = {}
    for key in entries:
        cover = root / "covers" / (str(key) + ".png")
        if cover.is_symlink() or cover.parent.is_symlink():
            raise SystemExit(f"Refusing linked cover: {cover}")
        if cover.is_file():
            covers[key] = cover
    return entries, covers


def receive():
    """Runs in the RomM container. Publish whole entries only after a complete transfer."""
    import filecmp
    import sys
    import tarfile
    from pathlib import Path
    from tempfile import TemporaryDirectory

    def identical(source, target):
        if target.is_symlink():
            return False
        if source.is_file():
            return target.is_file() and filecmp.cmp(source, target, shallow=False)
        return (target.is_dir()
                and {p.name for p in source.iterdir()} == {p.name for p in target.iterdir()}
                and all(identical(child, target / child.name) for child in source.iterdir()))

    base = Path(sys.argv[1])
    library = base / "library/roms"
    with TemporaryDirectory(dir=base) as tmp:
        with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
            archive.extractall(tmp, filter="data")
        if not (Path(tmp) / ".complete").exists():
            raise SystemExit("Incomplete seed transfer")
        pending = []
        for entry in Path(tmp).glob("*/*"):
            target = library / entry.relative_to(tmp)
            if target.resolve() != target:
                raise SystemExit(f"Refusing symlink at {target}")
            if not target.exists():
                pending.append((entry, target))
            elif not identical(entry, target):
                raise SystemExit(f"Conflicting entry: {target}")
        for entry, target in pending:
            target.parent.mkdir(parents=True, exist_ok=True)
            entry.rename(target)


def private_sidecars(root, entries, scratch):
    """Map ES-DE launch paths to RomM entries without editing the original XML."""
    media = root / "downloaded_media"
    lists = root / "gamelists"
    for directory in (media, lists):
        if not directory.is_dir() or directory.resolve() != directory:
            raise SystemExit(f"Missing or linked directory: {directory}")
    sidecars = {}
    expected = {}
    for system in sorted({key.parts[0] for key in entries}):
        source = lists / system / "gamelist.xml"
        if source.resolve() != source or not source.is_file():
            raise SystemExit(f"Missing or linked gamelist for {system}")
        output = ET.Element("gameList")
        stems = {}
        for game in ET.parse(source).findall("game"):
            launch = Path(game.findtext("path") or "")
            if not launch.parts or launch.is_absolute() or ".." in launch.parts:
                raise SystemExit(f"Invalid launch path in {system}")
            key = Path(system, launch.parts[0])
            if key not in entries:
                continue
            member = Path(system, launch)
            directory = any(member in Path(name).parents for name in entries[key])
            if key in expected or (str(member) not in entries[key] and not directory):
                raise SystemExit(f"Ambiguous or missing launch path in {system}")
            # RomM looks up a multi-file game by its directory, not its launcher.
            row = ET.SubElement(output, "game")
            ET.SubElement(row, "path").text = "./" + key.name
            for field in ("name", "desc", "releasedate", "developer", "publisher", "genre",
                          "rating", "players"):
                if value := game.findtext(field):
                    ET.SubElement(row, field).text = value
            expected[key] = (row, set())
            stem = launch.name if directory else launch.stem
            if Path(stem) in stems:
                raise SystemExit(f"Ambiguous media stem in {system}")
            # Accept flat exports and ES-DE's launcher-relative media layout.
            stems[Path(stem)] = stems[launch.parent / stem] = key
        xml = scratch / f"{system}.xml"
        ET.ElementTree(output).write(xml, encoding="utf-8")
        sidecars[Path(system, "gamelist.xml")] = xml
        parents = {path.parent for path in stems}
        for kind, parent in product(("covers", *mock_library.MEDIA), parents):
            folder = media / system / kind / parent
            if folder.resolve() != folder:
                raise SystemExit(f"Linked media directory in {system}")
            if not folder.is_dir():
                continue
            for asset in folder.iterdir():
                key = stems.get(parent / asset.stem)
                if key is None or (not asset.is_symlink() and asset.is_dir()):
                    continue
                if asset.is_symlink() or not asset.is_file() or kind in expected[key][1]:
                    raise SystemExit(f"Linked or ambiguous {kind} in {system}")
                expected[key][1].add(kind)
                # The scanner matches the RomM entry name, even when the
                # launcher inside a set has a different stem.
                basename = key.name if key.as_posix() not in entries[key] else key.stem
                sidecars[Path(system, kind, basename + asset.suffix)] = asset
    if expected.keys() != entries.keys():
        raise SystemExit("Missing gamelist entries for private ROMs.")
    if any(Path(*name.parts[:2]) in entries for name in sidecars):
        raise SystemExit("ROM name collides with a gamelist or media directory.")
    return sidecars, expected


def verify_private(games, expected):
    counts = Counter()
    for key, (row, kinds) in expected.items():
        game = games[key]
        for tag, field in (("name", "name"), ("desc", "summary")):
            if row.findtext(tag) and row.findtext(tag).strip() != (game.get(field) or "").strip():
                counts[tag] += 1
        system = key.parts[0]
        targets = plan_media(game, system, file_manifest(game, system))
        counts.update(kinds - {t.key for t in targets if t.asset.path})
    if counts:
        raise SystemExit(f"Private metadata/media mismatch counts: {dict(counts)}")
    print(f"Verified {len(games)} private entries and {sum(len(k) for _, k in expected.values())} assets.")


def stage(root, entries, compose, sidecars=None):
    def readable_copy(member):
        # RomM's nginx worker must be able to serve even private seed inputs.
        member.mode = 0o644
        return member

    # Stream copies into the named volume, without mounting the developer's files.
    command = [*compose, "exec", "-T", "romm", "python3", "-c",
               inspect.getsource(receive) + "\nreceive()", "/romm"]
    with subprocess.Popen(command, cwd=setup.DEV, stdin=subprocess.PIPE) as process:
        with process.stdin, tarfile.open(fileobj=process.stdin, mode="w|", dereference=True) as archive:
            for files in entries.values():
                for name in files:
                    archive.add(root / "roms" / name, arcname=name, recursive=False, filter=readable_copy)
            for name, path in (sidecars or {}).items():
                archive.add(path, arcname=str(name), recursive=False, filter=readable_copy)
            archive.addfile(tarfile.TarInfo(".complete"))
        if process.wait():
            raise SystemExit("Could not stage seed library")


def catalogue(entries, token):
    games = {}
    offset = 0
    while True:
        page = setup.api("roms?group_by_meta_id=false&order_by=id&order_dir=asc"
                         f"&limit=50&offset={offset}", bearer=token)
        if not page["items"]:
            break
        for row in page["items"]:
            key = Path(row["platform_fs_slug"], row["fs_name"])
            if key not in entries or row["missing_from_fs"]:
                continue
            if key in games:
                raise SystemExit(f"Duplicate catalogue entry: {key}")
            game = setup.api(f"roms/{row['id']}", bearer=token)
            members = file_manifest(game, key.parts[0])
            if {m.path: m.size for m in members} != entries[key]:
                raise SystemExit(f"File manifest differs for {key}")
            games[key] = game
        offset += len(page["items"])
        if offset >= page["total"]:
            break
    if missing := entries.keys() - games.keys():
        raise SystemExit("Not found after scan: " + ", ".join(map(str, sorted(missing))))
    return games


def report(games):
    missing = {"single file", "100+ MiB download", "CUE/BIN", "multi-disc M3U",
               "duplicate titles", "incomplete metadata", "no media", "cover",
               "alternate artwork", "multiple screenshots", "manual", "3+ platforms",
               "15–25 entries"}
    titles = Counter()
    platforms = {key.parts[0] for key in games}
    for game in games.values():
        if game["name"]:
            titles[game["name"].casefold()] += 1
        if not game.get("summary"):
            missing.discard("incomplete metadata")
        if game["has_simple_single_file"]:
            missing.discard("single file")
        if game["fs_size_bytes"] >= 100 * 1024**2:
            missing.discard("100+ MiB download")
        extensions = Counter(Path(f["file_name"]).suffix.lower() for f in game["files"])
        if extensions[".cue"] and extensions[".bin"]:
            missing.discard("CUE/BIN")
        if extensions[".m3u"] and max(extensions[e] for e in (".cue", ".chd", ".iso")) >= 2:
            missing.discard("multi-disc M3U")
        media = Counter(asset.kind for asset in game_media(game) if asset.path)
        if not media:
            missing.discard("no media")
        if media["box2d"]:
            missing.discard("cover")
        if media["manual"]:
            missing.discard("manual")
        if media["screenshot"] >= 2:
            missing.discard("multiple screenshots")
        if media.keys() - {"box2d", "manual", "video", "screenshot"}:
            missing.discard("alternate artwork")
    if any(count > 1 for count in titles.values()):
        missing.discard("duplicate titles")
    if len(platforms) >= 3:
        missing.discard("3+ platforms")
    if 15 <= len(games) <= 25:
        missing.discard("15–25 entries")
    print(f"Verified {len(games)} entries across {len(platforms)} platforms.")
    print("Missing cases:", ", ".join(sorted(missing)) or "none")


def enable_gamelist_media():
    # RomM defaults to covers, screenshots and manuals. The scan endpoint
    # replaces the entire section, so retain priorities and export settings.
    config = setup.api("config")
    missing = set(mock_library.MEDIA.values()) - set(config["SCAN_MEDIA"])
    if not missing:
        return
    overrides = config["SCAN_ARTWORK_PRIORITY_OVERRIDES"]
    setup.api("config/scan", method="PUT", bearer=setup.access_token(["platforms.write"]), data={
        "media": config["SCAN_MEDIA"] + sorted(missing),
        "metadata_priority": config["SCAN_METADATA_PRIORITY"],
        "artwork_priority": config["SCAN_ARTWORK_PRIORITY"],
        "cover_priority": overrides.get("url_cover"),
        "screenshot_priority": overrides.get("url_screenshots"),
        "manual_priority": overrides.get("url_manual"),
        "region_priority": config["SCAN_REGION_PRIORITY"],
        "language_priority": config["SCAN_LANGUAGE_PRIORITY"],
        "gamelist_export": config["GAMELIST_AUTO_EXPORT_ON_SCAN"],
        "gamelist_thumbnail": config["GAMELIST_MEDIA_THUMBNAIL"],
        "gamelist_image": config["GAMELIST_MEDIA_IMAGE"],
        "pegasus_export": config["PEGASUS_AUTO_EXPORT_ON_SCAN"],
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Directory containing roms/ and optional covers/")
    parser.add_argument("--podman", action="store_true", help="Use podman-compose")
    parser.add_argument("--private", action="store_true")
    args = parser.parse_args()
    compose = ["podman-compose"] if args.podman else ["docker", "compose"]
    if args.private:
        compose.extend(["-p", setup.PRIVATE_PROJECT, "-f", "compose.yaml"])
        setup.configure(setup.SOURCE / ".private")
    elif args.root.resolve() == setup.SOURCE / ".private-library":
        raise SystemExit("Use dev/private.py up for the private library.")
    entries, covers = inputs(args.root)
    mock = args.root.resolve() == mock_library.ROOT
    # Stage platform media and gamelist.xml, but don't count them as games.
    staged = entries.copy()
    if mock:
        for name in (*mock_library.MEDIA, "gamelist.xml"):
            if not entries.pop(Path("nes", name), None):
                raise SystemExit(f"Missing mock input nes/{name}. Run python3 mock_library.py.")
    token = setup.TOKEN.read_text()
    access = setup.access_token(["tasks.run", "roms.write", "roms.read"])
    with TemporaryDirectory() as directory:
        sidecars = {}
        if args.private:
            sidecars, expected = private_sidecars(args.root, entries, Path(directory))
        stage(args.root, staged, compose, sidecars)
    if mock or args.private:
        enable_gamelist_media()
    setup.scan(access, gamelist=mock or args.private)
    games = catalogue(entries, token)
    if args.private:
        return verify_private(games, expected)
    for key, cover in covers.items():
        game = games[key]
        if not (game.get("path_cover_large") or game.get("path_cover_small")):
            setup.api(f"roms/{game['id']}", bearer=access, artwork=cover)
            games[key] = setup.api(f"roms/{game['id']}", bearer=token)
    if mock:
        game = games[Path("nes/Dot East.nes")]
        targets = plan_media(game, "nes", file_manifest(game, "nes"))
        missing = {*mock_library.MEDIA, "covers"} - {t.key for t in targets if t.asset.path}
        if missing:
            raise SystemExit("Missing Dot East media: " + ", ".join(sorted(missing)))
    report(games)


if __name__ == "__main__":
    main()
