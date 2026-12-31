"""A game-detail screenshot strip with viewport-scoped textures."""
from threading import Event
from time import monotonic

from ..library.results import DownloadCancelled
from ..performance import log
from ..romm.artwork import SCREENSHOT_TYPES, shared_image
from ..romm.client import (
    ResponseTooLarge,
    RommClient,
    RommHttpError,
    check_cache,
    image_cache_path,
    is_romm_asset,
)
from ..romm.storage import read_screenshot, store_screenshot
from .gtk import GLib, Gtk
from .images import image_texture
from .styles import icon_button

MAX_SLOTS = 5
MIN_THUMBNAIL_SIZE = 104
MAX_THUMBNAIL_SIZE = 184
THUMBNAIL_SPACING = 6
THUMBNAIL_BORDER = 4  # Allow room for the button frame.
ARROW_SPACE = 96  # Both buttons and their surrounding spacing.
MAX_IMAGE_EDGE = 2160


def screenshot_texture(data):
    return image_texture(data, SCREENSHOT_TYPES, MAX_IMAGE_EDGE)


def load_screenshot(client, path, cancel, offline, epoch):
    revision = client.catalogue_revision
    file = image_cache_path("screenshots", path)

    def decode(data, source):
        started = monotonic()
        try:
            return screenshot_texture(data)
        finally:
            log.debug("image kind=screenshots source=%s decode_ms=%.1f", source, (monotonic() - started) * 1000)

    def fetch(shared):
        if data := read_screenshot(client, file, epoch):
            try:
                texture = decode(data, "disk")
                log.debug("image kind=screenshots cache=hit")
                return texture
            except (ValueError, GLib.Error):
                pass
        log.debug("image kind=screenshots cache=miss")
        invalid = client.invalid_images
        if offline or shared.is_set() or file in invalid:
            return None

        def mark_invalid():
            check_cache(client, epoch)
            if not shared.is_set() and revision == client.catalogue_revision:
                invalid.add(file)

        try:
            data = client.screenshot(path, shared)
        except (ResponseTooLarge, RommHttpError) as exc:
            if isinstance(exc, ResponseTooLarge) or exc.status in (404, 410):
                mark_invalid()
            raise
        if shared.is_set():
            raise DownloadCancelled()
        try:
            texture = decode(data, "network")
        except (ValueError, GLib.Error):
            mark_invalid()
            raise
        store_screenshot(client, file, data, epoch, revision, shared)
        return texture

    return shared_image(client, (epoch, revision, file, offline), cancel, fetch)


class ScreenshotStrip:
    def __init__(self, window):
        self.window = window
        self.client = self.game_id = None
        self.offline = False
        self.paths = ()
        self.title = ""
        self.start = 0
        self.slots = 0
        self.thumbnail_size = 0
        self.layout_pending = False
        self.pending = {}
        self.textures = {}
        self.viewer_index = None
        self.render_page = None
        self.widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, visible=False,
                              accessible_role=Gtk.AccessibleRole.GROUP)
        self.widget.add_css_class("rommfolio-screenshot-strip")
        self.widget.update_property([Gtk.AccessibleProperty.LABEL], ["Screenshots"])
        row = Gtk.Box(spacing=THUMBNAIL_SPACING, halign=Gtk.Align.CENTER)
        # The strip can shrink without its previous thumbnail sizes setting the window minimum.
        viewport = Gtk.ScrolledWindow(child=row, hscrollbar_policy=Gtk.PolicyType.EXTERNAL,
                                      vscrollbar_policy=Gtk.PolicyType.NEVER,
                                      propagate_natural_height=True)
        self.width = viewport.get_hadjustment()
        self.width.connect("notify::page-size", self.queue_layout)
        self.widget.append(viewport)
        self.previous = icon_button("go-previous-symbolic", "Previous Screenshots",
                                    valign=Gtk.Align.CENTER, visible=False)
        self.previous.connect("clicked", lambda *_: self.move(-1))
        row.append(self.previous)

        self.thumbnails = []
        for slot in range(MAX_SLOTS):
            square = Gtk.Box()
            frame = Gtk.Overlay(child=square, overflow=Gtk.Overflow.HIDDEN)
            picture = Gtk.Picture(content_fit=Gtk.ContentFit.COVER, can_shrink=True)
            placeholder = Gtk.Image(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            frame.add_overlay(picture)
            frame.add_overlay(placeholder)
            button = Gtk.Button(child=frame, visible=False)
            button.add_css_class("rommfolio-screenshot-tile")
            button.connect("clicked", lambda _, slot=slot: self.open(slot))
            row.append(button)
            self.thumbnails.append((button, picture, placeholder))

        self.next = icon_button("go-next-symbolic", "Next Screenshots",
                                valign=Gtk.Align.CENTER, visible=False)
        self.next.connect("clicked", lambda *_: self.move(1))
        row.append(self.next)
        self.widget.connect("map", self.queue_layout)
        self.widget.connect("unmap", lambda *_: self.clear_images())

    def set_images(self, client, game_id, paths, title):
        self.title = title
        paths = tuple(dict.fromkeys(filter(is_romm_asset, paths))) if isinstance(paths, list) else ()
        offline = bool(self.window.connection_view.unavailable)
        if client is self.client and game_id == self.game_id and paths == self.paths and offline == self.offline:
            return
        self.clear_images()
        self.game_id = game_id
        self.offline = offline
        self.client, self.paths, self.start = client, paths, 0
        self.widget.set_visible(bool(paths))
        self.queue_layout()

    def clear_images(self):
        if self.viewer_index is not None:
            self.window.dialogs.modal_window.close()
        for cancel in self.pending.values():
            cancel.set()
        self.pending.clear()
        self.slots = 0
        self.textures.clear()
        for _, picture, _ in self.thumbnails:
            picture.set_paintable(None)

    def queue_layout(self, *_):
        if self.widget.get_mapped() and not self.layout_pending:
            self.layout_pending = True
            GLib.idle_add(self.layout)

    def layout(self):
        self.layout_pending = False
        width = int(self.width.get_page_size())
        if not width or not self.paths or not self.widget.get_mapped():
            return False

        total = len(self.paths)
        slot_width = MIN_THUMBNAIL_SIZE + THUMBNAIL_BORDER + THUMBNAIL_SPACING
        count = min(MAX_SLOTS, total)
        if total > count or count * slot_width - THUMBNAIL_SPACING > width:
            width -= ARROW_SPACE
            count = max(1, min(count, (width + THUMBNAIL_SPACING) // slot_width))
        size = min(MAX_THUMBNAIL_SIZE, max(1, (width + THUMBNAIL_SPACING) // count
                                          - THUMBNAIL_SPACING - THUMBNAIL_BORDER))
        if size != self.thumbnail_size:
            self.thumbnail_size = size
            for button, _, _ in self.thumbnails:
                button.get_child().get_child().set_size_request(size, size)
        if count != self.slots:
            self.slots = count
            self.start = min(self.start, total - count)
            self.load_visible()
        return False

    def controls(self):
        buttons = (self.previous, *(button for button, _, _ in self.thumbnails), self.next)
        return [button for button in buttons if button.get_mapped() and button.get_sensitive()]

    def move(self, step):
        if not self.slots:
            return
        start = min(max(0, self.start + step), len(self.paths) - self.slots)
        if start != self.start:
            focus = self.window.get_focus()
            self.start = start
            self.load_visible()
            if focus in (self.previous, self.next) and not focus.get_sensitive():
                (self.next if focus == self.previous else self.previous).grab_focus()

    def view_page(self, index, render):
        # Keep the strip loaded and request at most one extra full-size image.
        old = self.viewer_index
        self.viewer_index = index
        self.render_page = render
        visible = range(self.start, self.start + self.slots)
        if any(i is not None and i not in visible for i in (old, index)):
            self.load_visible()
        elif render:
            render(index, self.textures)

    def load_visible(self):
        indices = list(range(self.start, self.start + self.slots))
        if self.viewer_index is not None and self.viewer_index not in indices:
            indices.insert(0, self.viewer_index)
        self.textures = {index: self.textures[index] for index in indices if index in self.textures}
        client = self.client
        epoch = RommClient.current_epoch
        for index in self.pending.keys() - set(indices):
            self.pending.pop(index).set()
        pending = []
        for index in indices:
            if index not in self.textures and index not in self.pending:
                cancel = self.pending[index] = Event()
                pending.append((index, self.paths[index], cancel))
        self.render()
        if not pending:
            return

        def fetch():
            for index, path, cancel in pending:
                if cancel.is_set():
                    continue
                try:
                    texture = load_screenshot(client, path, cancel, self.window.connection_view.unavailable, epoch)
                except (DownloadCancelled, OSError, ValueError, GLib.Error):
                    texture = None
                self.window.tasks.post(loaded, index, texture, cancel)

        def loaded(index, texture, cancel):
            if not cancel.is_set():
                del self.pending[index]
                self.textures[index] = texture
                self.render()

        self.window.tasks.run(fetch, None)

    def render(self):
        if self.render_page:
            self.render_page(self.viewer_index, self.textures)
        total = len(self.paths)
        self.previous.set_visible(total > self.slots)
        self.next.set_visible(total > self.slots)
        self.previous.set_sensitive(self.start > 0)
        self.next.set_sensitive(self.start + self.slots < total)
        for slot, (button, picture, placeholder) in enumerate(self.thumbnails):
            index = self.start + slot
            texture = self.textures.get(index)
            button.set_visible(slot < self.slots)
            button.set_sensitive(texture is not None)
            button.set_tooltip_text(f"View Screenshot {index + 1} of {total}" if texture is not None
                                    else "Screenshot Unavailable" if index in self.textures
                                    else "Loading Screenshot…")
            button.update_property([Gtk.AccessibleProperty.LABEL], [button.get_tooltip_text()])
            picture.set_paintable(texture)
            placeholder.set_visible(texture is None)
            placeholder.set_from_icon_name("image-missing-symbolic" if index in self.textures
                                           else "image-x-generic-symbolic")

    def open(self, slot):
        index = self.start + slot
        if self.textures.get(index) is not None:
            self.window.dialogs.show_screenshot(self, index)
