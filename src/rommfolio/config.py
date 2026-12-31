"""Private per-user connection and platform preferences."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .romm.platform_order import GROUP_MODES

DEFAULT_HISTORY_RETENTION_DAYS = 7
MAX_HISTORY_RETENTION_DAYS = 2**31 - 1
DOWNLOAD_UNITS = {"MB/s": 1_000_000, "KB/s": 1_000}
MAX_DOWNLOAD_RATE = 10_000_000_000


def download_speed(config):
    rate = config.get("download_bytes_per_second")
    unit = config.get("download_speed_unit")
    return (rate if type(rate) is int and 0 <= rate <= MAX_DOWNLOAD_RATE else 0,
            unit if isinstance(unit, str) and unit in DOWNLOAD_UNITS else "MB/s")


def read_config(file):
    try:
        settings = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        settings = {}
    if not isinstance(settings, dict):
        raise ValueError("Invalid Rommfolio configuration.")
    hidden = settings.get("hidden_platforms", [])
    if not isinstance(hidden, list) or any(type(ident) is not int for ident in hidden):
        raise ValueError("Invalid hidden platform preferences.")
    connection = settings.get("connection")
    if connection is not None and (
        not isinstance(connection, dict)
        or not all(isinstance(connection.get(key), str) and connection[key] for key in ("url", "token"))
    ):
        raise ValueError("Invalid saved RomM connection.")
    return settings


def write_config(file, settings, *, durable=False):
    file.parent.mkdir(parents=True, exist_ok=True)
    # NamedTemporaryFile creates the replacement with owner-only permissions.
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=file.parent, delete=False) as temp:
        path = Path(temp.name)
        try:
            json.dump(settings, temp, indent=2)
            temp.write("\n")
            if durable:
                temp.flush()
                os.fsync(temp.fileno())
            temp.close()
            os.replace(path, file)
            if durable:
                directory_fd = os.open(file.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
        finally:
            path.unlink(missing_ok=True)


def update_config(file, **changes):
    settings = read_config(file)
    settings.update(changes)
    write_config(file, settings)


def save_connection(file, url, token):
    update_config(file, connection={"url": url, "token": token})


def save_platform_preferences(file, platform_ids, hidden_ids, *, download_all_covers=None):
    settings = read_config(file)
    if download_all_covers is not None:
        settings["download_all_covers"] = download_all_covers
    # Keep choices for platforms this server did not return (e.g. filtered by access).
    previous = set(settings.get("hidden_platforms", ()))
    settings["hidden_platforms"] = sorted((previous - platform_ids) | hidden_ids)
    write_config(file, settings)


def history_retention_days(config):
    days = config.get("history_retention_days", DEFAULT_HISTORY_RETENTION_DAYS)
    if type(days) is int and days >= 0:
        return min(days, MAX_HISTORY_RETENTION_DAYS)
    return DEFAULT_HISTORY_RETENTION_DAYS


def save_history_retention(file, days):
    update_config(file, history_retention_days=days)


def platform_sort_preferences(config):
    preferences = config.get("platform_sort")
    if not isinstance(preferences, dict):
        return "flat", False
    group = preferences.get("group")
    return (group if isinstance(group, str) and group in GROUP_MODES else "flat",
            preferences.get("descending") is True)


def save_platform_sort(file, group, descending):
    update_config(file, platform_sort={"group": group, "descending": descending})


def save_games_layout(file, list_view):
    update_config(file, games_layout="list" if list_view else "grid")


def save_list_covers(file, visible):
    update_config(file, list_covers=visible)


def save_grid_size(file, step):
    update_config(file, grid_size=step)
