"""Opt-in publication captures. Run tests/run_wayland.py --screenshots, not normal pytest."""
import os
import shutil
import tomllib
import unittest
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic

from _catalogue_fixtures import seed_catalogue
from _inventory_fixtures import configure_window_library

from rommfolio.library.results import InstallationResult, InstallationStatus
from rommfolio.library.verification import Member
from rommfolio.romm.artwork import artwork_root, cover_path
from rommfolio.romm.client import icon_cache_path, icon_paths

from ._fixtures import GtkWindowFixture

PRIVATE = Path("dev/.private").absolute()
LIBRARY = Path("dev/.private-library").absolute()


def regular(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"Missing or linked file: {path}")
    return path


def asset(folder, stem):
    if folder.resolve() != folder or not folder.is_dir():
        raise ValueError(f"Missing or linked image directory: {folder}")
    matches = [p for p in folder.iterdir() if p.stem == stem]
    if len(matches) != 1:
        raise ValueError(f"Expected one {folder.name} image for {stem}")
    return regular(matches[0])


def read_game(system, ident, entry, game_id):
    field = entry.findtext
    launch = Path(field("path", ""))
    if not launch.parts or launch.is_absolute() or ".." in launch.parts:
        raise ValueError(f"Invalid launch path: {launch}")
    rom = LIBRARY / "roms" / system / launch.parts[0]
    launcher = rom.parent / launch
    if launcher.resolve() != launcher or not launcher.exists():
        raise ValueError(f"Missing or linked launcher: {launch}")
    media_key = launch if launcher.is_dir() else launch.with_suffix("")
    files = rom.rglob("*") if rom.is_dir() else [rom]
    members = [Member(str(p.relative_to(LIBRARY / "roms")), regular(p).stat().st_size, "", "")
               for p in files if p.is_symlink() or not p.is_dir()]
    size = sum(m.size for m in members)
    if not size:
        raise ValueError(f"Empty game: {launch}")
    meta = dict(player_count=field("players"), genres=field("genre", "").split(", "),
                developers=[field("developer", "")], publishers=[field("publisher", "")])
    if date := field("releasedate"):
        dt = datetime.strptime(date[:8], "%Y%m%d").replace(tzinfo=UTC)
        meta["first_release_date"] = int(dt.timestamp() * 1000)
    if rating := field("rating"):
        meta["average_rating"] = float(rating) * 100
    media = LIBRARY / "downloaded_media" / system

    game = dict(id=game_id, platform_id=ident, name=field("name"), fs_name=rom.name,
                fs_size_bytes=size, metadatum=meta, summary=field("desc"),
                regions=[r for r in ("USA", "Europe", "Japan", "World") if r in rom.name],
                path_cover_small="/assets/cover.png")
    return game, media, media_key, members


def selection(config, view):
    """Resolve only the requested ES-DE names. Never use positions from a previous run."""
    names = config["grid"]
    if len(names) != 12 or len(set(names)) != 12:
        raise ValueError("Choose twelve distinct grid games")
    if view == "details" and config["details"] not in names:
        names = [*names, config["details"]]
    games = {}
    members = {}
    platforms = []
    for system in sorted({n.split("/", 1)[0] for n in names}):
        if not system.isalnum():
            raise ValueError(f"Invalid system: {system}")
        ident = len(platforms) + 1
        title = config["platforms"][system]
        slugs = (config.get("slugs", {}).get(system, system), system)
        platforms.append(dict(id=ident, title=title, fs_slug=system, icon_slugs=slugs))
        source = regular(LIBRARY / "gamelists" / system / "gamelist.xml")
        for entry in ET.parse(source).findall("game"):
            name = entry.findtext("name")
            key = f"{system}/{name}"
            if key not in names:
                continue
            if key in games:
                raise ValueError(f"Ambiguous title: {key}")
            game, media, media_key, members[key] = read_game(system, ident, entry, names.index(key) + 1)
            games[key] = game
            cover = asset(media / "covers" / media_key.parent, media_key.name)
            shutil.copyfile(cover, cover_path(artwork_root(), game["id"]))
            if view == "details" and key == config["details"]:
                game["merged_screenshots"] = ["/assets/game.png"]
                game["shot"] = asset(media / "screenshots" / media_key.parent, media_key.name)
        platforms[-1]["count"] = sum(g["platform_id"] == ident for g in games.values())
        target = icon_cache_path(icon_paths(*slugs))
        cached = PRIVATE / ".local/flatpak/cache/rommfolio/artwork/platform-icons" / target.name
        icon = regular(cached) if cached.exists() else asset(PRIVATE / "platform-icons", system)
        shutil.copyfile(icon, target)
    if missing := set(names) - games.keys():
        raise ValueError(f"Missing screenshot titles: {sorted(missing)}")
    return platforms, games, members


class Screenshots(GtkWindowFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        from rommfolio.ui.gtk import Gdk
        from rommfolio.ui.styles import install_focus_styles

        install_focus_styles(Gdk.Display.get_default())
        cls.config = tomllib.loads(regular(PRIVATE / "screenshots.toml").read_text())
        cls.output = Path(os.environ["ROMMFOLIO_TEST_INPUT"]) / "screenshots"
        cls.output.mkdir(mode=0o700)

    def prepare(self, view, width, height):
        from rommfolio.ui.gtk import Adw, Gtk

        w = self.window
        scheme = Adw.ColorScheme.FORCE_LIGHT if view == "grid" else Adw.ColorScheme.FORCE_DARK
        Adw.StyleManager.get_default().set_color_scheme(scheme)
        Gtk.Settings.get_default().set_property("gtk-enable-animations", False)
        self.resize_window(width, height)
        self.move_pointer(150, height - 60)
        configure_window_library(w, w.settings_file.parent)
        w.folder_settings.selection = w.inventory.selection()
        w.client = self.new_client()
        for category in ("platform-icons", "covers"):
            (artwork_root() / category).mkdir(parents=True, exist_ok=True)
        w.platforms, games, members = selection(self.config, view)
        seed_catalogue(w.client, games.values(),
                       platform_names={p["id"]: p["title"] for p in w.platforms})
        installed = set(self.config["installed"])
        if not installed.issubset(self.config["grid"]):
            raise ValueError("Installed badges must refer to grid games")
        with w.inventory.transaction() as db:
            for key in sorted(installed):
                w.inventory.record_installation(db, games[key], members[key], key.split("/", 1)[0],
                                                state="installed")
        w.platforms_view.counts = w.inventory.platform_download_counts()
        w.navigation.resume_games()
        if view == "grid":
            # Fix the grid viewport independently of platform label lengths.
            w.navigation.sidebar_resized = True
            w.navigation.split.set_sidebar_width_fraction(0.25)
            w.navigation.apply_sidebar_limit()
        self.grid = w.library_grid
        self.wait_for(lambda: len(self.grid.rows) == len(games), "All Games")
        for p in w.platforms:
            icon = w.navigation.rows[p["id"]].get_child().get_first_child()
            self.wait_for(icon.get_paintable, "platform icon: " + p["title"])
        return games

    def capture(self, name):
        from gi.repository import Gsk

        from rommfolio.ui.gtk import Gtk

        w = self.window
        w.set_focus_visible(False)
        end = monotonic() + 0.3
        self.wait_for(lambda: monotonic() >= end, "final frame")
        assert w.navigation.split.get_sidebar().get_mapped()
        if name.endswith("list"):
            assert w.games_view.filters.widget.get_mapped()
            horizontal = self.grid.scroll.get_hadjustment()
            # Include the one-pixel separator after Size, but no part of Added.
            columns = self.grid.table.columns
            assert columns["platform_name"].get_visible()
            trailing = columns["created_at"].get_fixed_width()
            overflow = horizontal.get_upper() - horizontal.get_page_size()
            assert horizontal.get_value() == 0 and trailing - overflow == 1
        paint = Gtk.WidgetPaintable.new(w)
        snapshot = Gtk.Snapshot()
        snapshot.scale(2, 2)
        paint.snapshot(snapshot, w.get_width(), w.get_height())
        node = snapshot.to_node()
        # WidgetPaintable clips the native window shadow to the content rectangle.
        # Render the underlying GTK scene at 2x, including transparent margins.
        assert isinstance(node, Gsk.ClipNode)
        texture = w.get_renderer().render_texture(node.get_child(), None)
        print(f"\n{name}.png: {texture.get_width()} × {texture.get_height()}")
        assert texture.save_to_png(str(self.output / f"{name}.png"))

    def test_grid(self):
        self.prepare("grid", 1280, 820)
        controls = self.window.games_view.sort_controls
        controls.mode_menu.options["platform_name"].emit("clicked")
        grid = self.grid
        for name, width, height, step in [("grid", 1280, 820, 0), ("appstream-grid", 1000, 700, -2)]:
            self.resize_window(width, height)
            controls.size.scale.set_value(step)
            self.wait_for(lambda: grid.columns == 4 and all(r.get("cover") for r in grid.rows)
                          and sum(0 <= y < b <= grid.scroll.get_height()
                                  for _, y, b in grid.tile_bounds(mapped_only=True)) == 12,
                          "three complete rows of four covers")
            self.capture(name)
            titles = [row["platform_name"] for row in grid.rows]
            assert titles == sorted(titles, key=str.casefold)

    def test_details(self):
        from rommfolio.ui.detail import GameDetail

        games = self.prepare("details", 1280, 820)
        game = games[self.config["details"]]
        shot = game.pop("shot")
        w = self.window
        w.client.screenshot = lambda *args, **kwargs: shot.read_bytes()
        view = w.detail_view
        local = next(iter(w.inventory.entries(game["id"])), None)
        result = (InstallationResult(InstallationStatus.INSTALLED, "Installed") if local
                  else InstallationResult(InstallationStatus.READY, "Ready"))
        view.show(GameDetail(game, "", result, local=local, selection=w.inventory.selection()))
        action = view.remove_button if local else view.download_button
        self.wait_for(lambda: view.cover.get_paintable() and view.screenshots.textures.get(0)
                      and action.get_mapped(), "details with artwork and the installation action")
        self.capture("details")
        self.resize_window(1000, 700)
        self.capture("appstream-details")

    def test_list(self):
        games = self.prepare("list", 1424, 832)
        w = self.window
        screen = w.games_view
        w.navigation.split.set_sidebar_width_fraction(0.18)
        screen.sort_controls.layout.widget.set_active(1)
        screen.filters.button.set_active(True)
        grid = self.grid

        def covers_ready():
            visible, _ = grid.visible_positions()
            return visible and all(grid.rows[i].get("cover") for i in visible)

        self.wait_for(covers_ready, "visible list covers")
        assert not screen.search_text
        assert {r["id"] for r in grid.rows if r.get("installation_state") == "installed"} == {
            games[key]["id"] for key in self.config["installed"]}
        self.capture("list")
        self.resize_window(1424, 760)
        self.capture("appstream-list")
