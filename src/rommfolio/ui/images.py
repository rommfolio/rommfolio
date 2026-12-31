"""Decode untrusted RomM images on workers, never on the GTK thread."""
from pathlib import Path
from time import monotonic

from ..performance import log
from ..romm.artwork import COVER_TYPES, ICON_TYPES, ArtworkLoader, image_frame
from ..romm.client import MAX_ARTWORK_BYTES
from .gtk import Gdk, GdkPixbuf, GLib, Gly, GlyGtk4


def image_texture(data, allowed, edge):
    frame = image_frame(data, allowed, edge)
    width, height = frame.get_width(), frame.get_height()
    longest = max(width, height)
    if longest <= edge:
        return GlyGtk4.frame_get_texture(frame)

    # Raster loaders can ignore set_scale. Wrap the decoded bytes without
    # copying them and scale before allocating any GDK texture.
    pixels = GdkPixbuf.Pixbuf.new_from_bytes(
        frame.get_buf_bytes(), GdkPixbuf.Colorspace.RGB,
        frame.get_memory_format() == Gly.MemoryFormat.R8G8B8A8, 8,
        width, height, frame.get_stride())
    scaled = pixels.scale_simple(max(1, width * edge // longest), max(1, height * edge // longest),
                                 GdkPixbuf.InterpType.BILINEAR)
    pixel_format = Gdk.MemoryFormat.R8G8B8A8 if scaled.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
    return Gdk.MemoryTexture.new(scaled.get_width(), scaled.get_height(), pixel_format,
                                 scaled.read_pixel_bytes(), scaled.get_rowstride())


def artwork_texture(filename, *, icon=False, edge=640):
    try:
        with Path(filename).open("rb") as source:
            data = source.read(MAX_ARTWORK_BYTES + 1)
        if not data or len(data) > MAX_ARTWORK_BYTES:
            return None
        return image_texture(data, ICON_TYPES if icon else COVER_TYPES, edge)
    except (OSError, ValueError, GLib.Error):
        return None


def artwork_loader(post, apply, *, edge=640, **options):
    def decode(rows, index, filename, cancel):
        started = monotonic()
        texture = artwork_texture(filename, icon="icon_slugs" in rows[index], edge=edge)
        log.debug("artwork index=%d decode_ms=%.1f", index, (monotonic() - started) * 1000)
        if not cancel.is_set():
            post(apply, rows, index, texture, cancel)
        return texture is not None

    return ArtworkLoader(decode, **options)
