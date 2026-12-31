"""Presentation for game tiles in the library grid."""
from .game_list import catalogue_notice, downloaded_badge, game_status, update_badge
from .gtk import Gtk, Pango


class Tile:
    def __init__(self):
        self.loaded = False
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        # Fill the cell background without stretching the measured artwork slot.
        self.slot = Gtk.Box()
        artwork = Gtk.Overlay(child=self.slot)
        background = Gtk.CenterBox(center_widget=artwork, css_classes=["rommfolio-cover-slot"],
                                   margin_start=2, margin_end=2, margin_top=4, margin_bottom=6)
        self.widget.append(background)
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True,
                                   overflow=Gtk.Overflow.HIDDEN, css_classes=["rommfolio-cover"])
        self.frame = Gtk.AspectFrame(child=self.picture, obey_child=False, margin_start=6,
                                     margin_end=6, margin_top=6, margin_bottom=6)
        artwork.add_overlay(self.frame)
        self.fallback = Gtk.Image(icon_name="image-x-generic-symbolic", pixel_size=32,
                                  css_classes=["rommfolio-missing-cover"])
        artwork.add_overlay(self.fallback)
        self.badge = downloaded_badge()
        self.badge.set_margin_top(4)
        self.badge.set_margin_end(4)
        artwork.add_overlay(self.badge)
        self.notice = None

        # Empty captions can measure taller than populated ones. Reserve two title lines.
        self.title = Gtk.Label(single_line_mode=True, ellipsize=Pango.EllipsizeMode.END,
                               max_width_chars=1, margin_start=5, margin_end=5)
        self.subtitle = Gtk.Label(single_line_mode=True, ellipsize=Pango.EllipsizeMode.END,
                                  max_width_chars=1, margin_start=5, margin_end=5, css_classes=["caption"])
        lines = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.VERTICAL)
        for label in (self.title, self.subtitle):
            lines.add_widget(label)
            self.widget.append(label)

    def bind(self, row, width):
        self.resize(width)
        self.loaded = "id" in row
        self.update_label(row)
        self.set_cover(row.get("cover"))

    def clear(self):
        self.loaded = False
        self.set_cover(None)
        self.title.set_text("")
        self.subtitle.set_text("")
        self.badge.set_visible(False)
        if self.notice is not None:
            self.notice.set_visible(False)

    def resize(self, width):
        self.slot.set_size_request(width, width * 9 // 8)

    def update_label(self, row):
        unavailable = row.get("available") is False
        if unavailable and self.notice is None:
            self.notice = catalogue_notice(compact=True)
            self.notice.set_halign(Gtk.Align.CENTER)
            self.notice.set_valign(Gtk.Align.END)
            self.slot.get_parent().add_overlay(self.notice)
        if self.notice is not None:
            self.notice.set_visible(unavailable)
        update_badge(self.badge, row)
        self.title.set_text(row["title"])
        self.subtitle.set_text(" · ".join(filter(None, (game_status(row), row.get("platform_name")))))

    def set_cover(self, texture):
        self.picture.set_paintable(texture)
        if texture is not None:
            self.frame.set_ratio(texture.get_intrinsic_aspect_ratio())
        self.frame.set_visible(texture is not None)
        self.fallback.set_visible(texture is None and self.loaded)
