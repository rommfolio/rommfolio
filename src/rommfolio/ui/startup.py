"""Restore a saved server session independently of local history and recovery."""
import sqlite3

from ..config import download_speed, history_retention_days, read_config
from ..library.operations import refresh
from ..library.results import with_recovery_hint
from ..romm.catalogue import cached_platforms
from ..romm.client import RommClient, RommHttpError
from ..romm.storage import screenshot_limit
from .connection import connection_problem
from .views import View


def recover(window, retention_days):
    warnings = []
    try:
        window.inventory.history.prepare(retention_days)
    except (OSError, ValueError, sqlite3.Error) as exc:
        warnings.append(f"Could not prepare download history: {exc}")
    try:
        if warning := refresh(window.inventory, window.settings_file, config_file=window.config_file):
            warnings.append(warning)
    except (OSError, ValueError, sqlite3.Error) as exc:
        warnings.append(with_recovery_hint(f"Could not recover local operations: {exc}"))
    return " · ".join(warnings)


def restore_session(window):
    window.request(lambda: read_config(window.config_file), lambda config: _restore(window, config),
                   on_error=lambda error: _restore(window, {}, f"Could not read configuration: {error}"))


def _restore(window, config, config_error=""):
    window.navigation.restore_prompts(config)
    view = window.connection_view
    recovery_warning = ""
    connection = config.get("connection")
    retention_days = 0 if config_error else history_retention_days(config)
    server = connection["url"] if connection is not None else ""
    view.server.set_text(server)

    def recovered(warning):
        nonlocal recovery_warning
        if window.view == View.LOADING and (window.client is None or window.tasks.pending("initial-settings")):
            recovery_warning = warning
        else:
            view.warn(warning)
        window.folder_settings.refresh_after_recovery()

    window.tasks.run(lambda: recover(window, retention_days), recovered,
                     key="startup-recovery", library_bound=True)
    if connection is None:
        view.show(config_error)
        return

    def fetch():
        client = RommClient(server, connection["token"])
        client.download_limit, _ = download_speed(config)
        client.screenshot_limit = screenshot_limit(config)
        cached = cached_platforms(client)
        if cached is not None:
            return client, cached, True, None
        try:
            return client, client.platforms(), False, None
        except (OSError, RommHttpError) as exc:
            if "hidden_platforms" not in config or not connection_problem(exc):
                raise
            # A saved, configured library remains manageable even after clearing.
            return client, [], False, exc

    def restored(result):
        client, platforms, cached, error = result
        view.begin(client, platforms, cached=cached, error=error,
                   on_ready=lambda: view.warn(recovery_warning))

    window.request(fetch, restored, on_error=lambda error: view.show(
        " · ".join(filter(None, (error, recovery_warning)))))
