"""Merge local ES-DE metadata without regenerating shared gamelists."""
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

from .destinations import check_gamelist_root, folder_name
from .filesystem import (
    check_open_root,
    library_display_path,
    name_conflicts,
    open_root,
    parent_directory,
    path_key,
    publish,
)
from .media import launch_path
from .verification import file_unchanged, matches_rom

_FILENAME = "gamelist.xml"
_DESCRIPTIVE_FIELDS = {"name", "desc", "developer", "publisher", "genre", "players", "rating", "releasedate"}


def _names(values):
    if isinstance(values, str):
        return values
    names = (v.get("name") if isinstance(v, dict) else v for v in values or ())
    return ", ".join(dict.fromkeys(name for name in names if isinstance(name, str) and name))


def game_update(folder, entry, game):
    """Keep only the installed path and descriptive fields for a batch, not full API responses."""
    if (entry.state != "installed" or not matches_rom(game, entry.rom_id)
            or game.get("platform_id") != entry.platform_id):
        raise ValueError("Installation changed")
    return entry, *update_fields(folder, entry.members, game)


def update_fields(folder, members, game):
    path = launch_path(folder, members, single=game.get("has_simple_single_file"))
    data = game.get("metadatum") or {}
    fields = {
        "name": game.get("name"),
        "desc": game.get("summary"),
        "developer": _names(data.get("developers") or game.get("developers")),
        "publisher": _names(data.get("publishers") or game.get("publishers")),
        "genre": _names(data.get("genres")),
        "players": data.get("player_count"),
    }
    rating = data.get("average_rating")
    if type(rating) in (int, float) and 0 <= rating <= 100:
        fields["rating"] = f"{rating / 100:g}"
    date = data.get("first_release_date")
    if type(date) is int and date:
        fields["releasedate"] = datetime.fromtimestamp(date / 1000, UTC).strftime("%Y%m%dT000000")
    result = {key: str(value) for key, value in fields.items() if value}
    validate_fields(path, result)
    return path, result


def validate_fields(path, fields):
    if not isinstance(fields, dict) or not fields.keys() <= _DESCRIPTIVE_FIELDS:
        raise ValueError("Unexpected gamelist fields")
    if any(not isinstance(value, str) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", value)
           for value in (str(path), *fields.values())):
        raise ValueError("Invalid XML character in RomM metadata")


def _read(fd):
    if name_conflicts(fd, _FILENAME):
        raise ValueError("Conflicting gamelist filename")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(_FILENAME, flags, dir_fd=fd), "rb") as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("Not a regular gamelist file")
        # ES-DE can put a system-wide alternativeEmulator beside gameList.
        # Parse the fragment under a temporary root, retaining the original order.
        data = source.read().removeprefix(b"\xef\xbb\xbf")
        declaration = re.match(rb"<\?xml\s+.*?\?>", data, re.DOTALL)
        start = declaration.end() if declaration else 0
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True, insert_pis=True))
        try:
            parser.feed(data[:start] + b"<document>")
            parser.feed(data[start:])
            parser.feed(b"</document>")
            document = parser.close()
        except ET.ParseError as exc:
            raise ValueError(f"Invalid gamelist XML: {exc}") from exc
        allowed = {"gameList", "alternativeEmulator", ET.Comment, ET.ProcessingInstruction}
        if (len(document.findall("gameList")) != 1 or (document.text or "").strip()
                or any(e.tag not in allowed or (e.tail or "").strip() for e in document)):
            raise ValueError("Expected one <gameList> root")
        return document, before


def _indent_children(parent, prefix):
    # Format only structural whitespace, never the contents of custom fields.
    if not len(parent) or (parent.text or "").strip() or any((child.tail or "").strip() for child in parent):
        return
    parent.text = prefix + "\t"
    for child in parent:
        child.tail = parent.text
    parent[-1].tail = prefix


def game_content(game):
    """Compare moved entries independently of their position and old indentation."""
    _indent_children(game, "\n\t")
    if not (game.tail or "").strip():
        game.tail = None
    return ET.tostring(game)


class Gamelist:
    """One system snapshot. Commit once per system under the library operation lock."""

    def __init__(self, config, roms, folder):
        self.root = check_gamelist_root(config, roms)
        self.directory = self.root / folder_name(folder)
        self.base = self.root.parent if config.get("es_de_folder") else Path.home()
        self.publication = None
        try:
            with open_root(self.directory) as fd:
                self._check_directory(fd)
                self.document, self.before = _read(fd)
        except FileNotFoundError:
            self.document, self.before = ET.Element("document"), None
            ET.SubElement(self.document, "gameList")
        self.xml = self.document.find("gameList")
        self.games = {}
        bases = (roms / folder, Path(library_display_path(roms)) / folder)
        for game in self.xml.findall("game"):
            paths = game.findall("path")
            if len(paths) != 1 or not paths[0].text or len(paths[0]):
                raise ValueError("Expected one path per game")
            path = Path(os.path.normpath(paths[0].text))
            if path.is_absolute():
                path = next((path.relative_to(base) for base in bases if path.is_relative_to(base)), path)
            self.games.setdefault(path, []).append(game)
        self.keys = {}
        for path in self.games:
            key = path_key(str(path))
            self.keys[key] = None if key in self.keys else path
        self.changed = False

    def check_path(self, path):
        key = path_key(str(path))
        if self.keys.setdefault(key, path) != path:
            raise ValueError(f"Conflicting gamelist path for {path}")
        matches = self.games.get(path, [])
        if len(matches) > 1:
            raise ValueError(f"Duplicate gamelist entries for {path}")
        return matches

    def update(self, path, fields):
        matches = self.check_path(path)
        if matches:
            game = matches[0]
            node = game.find("path")
            if not node.text.startswith(("./", "/")):
                node.text = f"./{path}"
                self.changed = True
        else:
            game = ET.SubElement(self.xml, "game")
            ET.SubElement(game, "path").text = f"./{path}"
            ET.SubElement(game, "nomultiscrape").text = "true"
            self.games[path] = [game]
            self.changed = True
        for key, value in fields.items():
            child = game.find(key)
            if child is None:
                child = ET.SubElement(game, key)
            if child.text != value:
                child.text = value
                self.changed = True

    def remove(self, path):
        for game in self.games.pop(path, []):
            self.xml.remove(game)
            self.changed = True

    def _check_directory(self, fd):
        # Bind the publication to both gamelists/ and its system directory.
        root = os.stat("..", dir_fd=fd)
        system = os.fstat(fd)
        stamp = root.st_dev, root.st_ino, system.st_dev, system.st_ino
        if self.publication is not None and self.publication != stamp:
            raise ValueError("ES-DE data folder changed during update; retry")
        self.publication = stamp

    def _check_original(self, fd):
        self._check_directory(fd)
        current = os.stat(_FILENAME, dir_fd=fd, follow_symlinks=False)
        if not file_unchanged(self.before, current):
            raise ValueError("Gamelist changed during update; retry")

    def save(self, *, durable_retry=False, staged=None):
        if not self.changed and durable_retry and self.before:
            # A previous run may have stopped after rename but before directory fsync.
            with open_root(self.directory) as fd:
                self._check_original(fd)
                os.fsync(fd)
        if not self.changed:
            return
        _indent_children(self.xml, "\n")
        for entry in self.xml:
            if entry.tag in ("game", "folder"):
                _indent_children(entry, "\n\t")
        self.document[-1].tail = "\n"
        relative = self.directory.relative_to(self.base) / _FILENAME
        with open_root(self.base) as root_fd, parent_directory(root_fd, str(relative), create=True) as fd:
            stage = f".rommfolio-{uuid4().hex}.xml"
            output = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(output, "wb") as stream:
                    if self.before:
                        os.fchmod(output, stat.S_IMODE(self.before.st_mode) & 0o777)
                    stream.write(b'<?xml version="1.0" encoding="UTF-8"?>\n')
                    for element in self.document:
                        ET.ElementTree(element).write(stream, encoding="utf-8")
                    stream.flush()
                    os.fsync(output)
                if staged:
                    staged(os.stat(stage, dir_fd=fd, follow_symlinks=False))
                check_open_root(self.directory, fd)
                if self.before:
                    self._check_original(fd)
                    os.replace(stage, _FILENAME, src_dir_fd=fd, dst_dir_fd=fd)
                else:
                    self._check_directory(fd)
                    publish(fd, stage, _FILENAME)
                stage = None
                os.fsync(fd)
            finally:
                if stage:
                    os.unlink(stage, dir_fd=fd)
