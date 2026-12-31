"""Table presentation for the games browser."""
from datetime import UTC, date, datetime

from ..library.preflight import format_size
from .gtk import Adw, Gtk, Pango
from .inspection import STATUS
from .library_table import CoverTitle, LibraryTable


def downloaded_badge():
    badge = Gtk.Image(icon_name="object-select-symbolic", halign=Gtk.Align.END, valign=Gtk.Align.START,
                      pixel_size=14, visible=False, can_target=False, css_classes=["rommfolio-downloaded-badge"])
    badge.update_property([Gtk.AccessibleProperty.LABEL], [STATUS["installed"]])
    return badge


def update_badge(badge, row):
    badge.set_visible(row.get("installation_state") == "installed")


def game_status(row):
    state = row.get("installation_state")
    return STATUS.get(state, state) if state else ""


def catalogue_notice(*, compact=False):
    message = "Not in current server catalogue"
    tooltip = "The game may be hidden or inaccessible to this account."
    return Gtk.Label(label="Not listed" if compact else message, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     max_width_chars=10 if compact else 1, visible=False, justify=Gtk.Justification.CENTER,
                     tooltip_text=f"{message}. {tooltip}" if compact else tooltip,
                     css_classes=["rommfolio-catalogue-notice"])


def game_row(game):
    metadata = {key: game[key] for key in FORMATS if game.get(key) is not None}
    if "available" in game:
        metadata["available"] = game["available"]
    return {"title": game.get("name") or game["fs_name"], "id": game["id"],
            "path": game.get("path_cover_small"),
            **metadata}


def _release_year(value):
    if type(value) is int and value:
        try:
            return str(datetime.fromtimestamp(value / 1000, UTC).year)
        except (OverflowError, OSError, ValueError):
            pass
    return "—"


def _added_date(value):
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10]).isoformat()
        except ValueError:
            pass
    return "—"


def _tags(value):
    if isinstance(value, list):
        return ", ".join(tag for tag in value if isinstance(tag, str) and tag) or "—"
    return "—"


def _rating(value):
    return str(int(value + 0.5)) if type(value) in (float, int) and 0 < value <= 100 else "—"


def _length(value):
    if type(value) is not int or value <= 0:
        return "—"
    hours, minutes = divmod(value // 60, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m" if minutes else "<1m"


FORMATS = {
    "first_release_date": _release_year,
    "regions": _tags,
    "average_rating": _rating,
    "hltb_main_story": _length,
    "fs_size_bytes": format_size,
    "created_at": _added_date,
}


class GameName(CoverTitle):
    def __init__(self, covers):
        super().__init__(48, 64, covers=covers)
        self.badge = downloaded_badge()
        if covers:
            self.picture.get_parent().add_overlay(self.badge)
        else:
            marker = Gtk.Box(width_request=16, valign=Gtk.Align.CENTER)
            marker.append(self.badge)
            self.widget.prepend(marker)
            self.title.set_wrap(False)
            self.title.set_lines(1)
        self.notice = None

    def refresh(self, row):
        super().refresh(row)
        update_badge(self.badge, row)
        unavailable = row.get("available") is False
        if unavailable and self.notice is None:
            compact = self.picture is None
            self.notice = catalogue_notice(compact=compact)
            self.notice.set_wrap(False)
            self.notice.set_ellipsize(Pango.EllipsizeMode.END)
            anchor = self.subtitle if compact else self.title
            anchor.get_parent().append(self.notice)
        if self.notice is not None:
            self.title.set_lines(1 if unavailable or self.picture is None else 2)
            self.notice.set_visible(unavailable)

    def subtitle_text(self, row):
        return game_status(row)


class GameList(LibraryTable):
    METADATA = (
        ("Platform", "platform_name", 136),
        ("Region", "regions", 104),
        ("Released", "first_release_date", 108),
        ("Rating", "average_rating", 84),
        ("HLTB", "hltb_main_story", 72),
        ("Size", "fs_size_bytes", 96),
        ("Added", "created_at", 96),
    )

    def __init__(self, activate, row_at, queue_artwork, sort_changed, *, covers):
        super().__init__(activate, row_at, queue_artwork, sort_changed,
                         name_cell=lambda: GameName(covers), name_key="name")
        self.widget.add_css_class("rommfolio-game-list")
        for title, key, minimum in self.METADATA:
            self.add_text_column(title, key, minimum)

    def set_covers(self, visible):
        self.columns["name"].set_factory(self.name_factory(lambda: GameName(visible)))

    def resize_columns(self, width):
        # Title expands into the remaining space, retaining its GTK minimum on narrow screens.
        scale = Adw.LengthUnit.to_px(Adw.LengthUnit.SP, 1, self.widget.get_settings())
        name = round(min(width * 0.4, 500 * scale))
        # Keep room for the heading and its sort arrow at larger text sizes.
        widths = {key: round(minimum * max(1, scale)) for _, key, minimum in self.METADATA
                  if self.columns[key].get_visible()}
        extra = max(0, int(width) - name - sum(widths.values()))
        share, remainder = divmod(extra, len(widths))
        for index, (key, minimum) in enumerate(widths.items()):
            self.columns[key].set_fixed_width(minimum + share + (index < remainder))

    @staticmethod
    def cell_text(row, key):
        if key == "platform_name":
            return row.get(key) or "—"
        return FORMATS[key](row.get(key)) if "id" in row else ""
