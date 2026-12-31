"""Installation decisions are independent of their human-readable messages."""
from dataclasses import dataclass
from enum import Enum

RECOVERY_ACTION = "Retry Local Recovery"
RECOVERY_HINT = f"Use Preferences → {RECOVERY_ACTION}."


def with_recovery_hint(message):
    return message if RECOVERY_HINT in message else f"{message} · {RECOVERY_HINT}"


class DownloadCancelled(Exception):
    def __str__(self):
        return f"Download canceled. {self.args[0]}" if self.args else "Download canceled."


class LibrarySwitchCancelled(Exception):
    def __str__(self):
        return "ROM library change canceled."


def check_switch_cancelled(cancel):
    if cancel is not None and cancel.is_set():
        raise LibrarySwitchCancelled()


class InstallationStatus(Enum):
    READY = "ready"
    INSTALLED = "installed"
    CONFLICT = "conflict"
    INCOMPLETE = "incomplete"
    INSUFFICIENT_SPACE = "insufficient-space"
    PENDING = "pending"
    MISSING = "missing"
    MODIFIED = "modified"
    REMOVING = "removing"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


@dataclass(frozen=True)
class InstallationResult:
    """Only a reserved READY result has an operation; messages are display-only."""

    status: InstallationStatus
    message: str
    operation: str | None = None
