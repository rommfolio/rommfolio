"""Select GTK introspection versions before importing UI bindings."""
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gly", "2")
gi.require_version("GlyGtk4", "2")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gly, GlyGtk4, GObject, Gtk, Pango

if Adw.get_minor_version() < 8:
    raise ImportError("Rommfolio requires Libadwaita 1.8 or newer")

__all__ = ["Adw", "Gdk", "GdkPixbuf", "Gio", "GLib", "Gly", "GlyGtk4", "GObject", "Gtk", "Pango"]
