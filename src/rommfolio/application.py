"""Shared launcher. Dispatch ES-DE startup before importing GTK or registering the app."""
import os
import signal
import sqlite3
import sys
from pathlib import Path


def apply_gamelists():
    from .library.inventory import Inventory
    from .library.pending_gamelists import apply_pending

    config = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "rommfolio"
    data = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local/share") / "rommfolio"
    file = data / "inventory.sqlite3"
    if not file.is_file():
        return 0
    try:
        print(apply_pending(Inventory(file), config / "config.json", config / "platform-folders.json"))
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"Rommfolio: {exc}", file=sys.stderr)
        return 1
    return 0


def activate(app):
    from .ui.styles import install_focus_styles
    from .ui.window import Library

    window = app.get_active_window()
    if window is None:
        window = Library(app)
        install_focus_styles(window.get_display())
    window.present()


def main():
    if sys.argv[1:] == ["--apply-pending-gamelists"]:
        # A hard deadline also bounds SQLite waits and large file verification.
        signal.alarm(10)
        try:
            return apply_gamelists()
        finally:
            signal.alarm(0)

    from .performance import enable_from_environment
    from .ui.gtk import Adw

    enable_from_environment()
    app = Adw.Application(application_id="io.github.rommfolio.rommfolio")
    app.connect("activate", activate)
    return app.run(sys.argv)
