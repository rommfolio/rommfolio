"""View identifiers shared by the window and input routing."""
from enum import Enum


class View(Enum):
    CONNECT = "connect"
    SETUP = "setup"
    SETTINGS = "settings"
    GAMES = "games"
    DOWNLOADS = "downloads"
    DETAIL = "detail"
    CONFIRM_REMOVE = "confirm-remove"
    LOADING = "loading"
