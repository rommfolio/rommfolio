"""Manage Rommfolio's opt-in ES-DE startup script, never ES-DE's settings."""
import hashlib
import os
from pathlib import Path
from uuid import uuid4

from ..config import read_config, write_config
from .filesystem import open_root, parent_directory, publish
from .local_library import _remove_member
from .media_formats import es_de
from .verification import Member, Verification, inspect_member

_NAME = "50-rommfolio"
_SCRIPT = f"scripts/startup/{_NAME}"


def _script():
    # Distinguish this installation from an independently created identical command.
    return (f"#!/bin/sh\n# Rommfolio {uuid4().hex}\n"
            "exec timeout -k 1 12 flatpak run io.github.rommfolio.rommfolio --apply-pending-gamelists\n").encode()


def install_hook(config_file, root):
    config = read_config(config_file)
    if not es_de(config) or config.get("startup_hook"):
        raise ValueError("ES-DE preferences changed. Reopen Preferences.")
    body = _script()
    member = Member(_NAME, len(body), "sha256", hashlib.sha256(body).hexdigest())
    with open_root(root) as base, parent_directory(base, _SCRIPT, create=True) as fd:
        # Publish only a complete executable. Never replace another event script.
        stage = f".rommfolio-{uuid4().hex}"
        output = os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(output, "wb") as script:
                script.write(body)
                script.flush()
                os.fchmod(script.fileno(), 0o700)
                os.fsync(script.fileno())
            try:
                publish(fd, stage, _NAME)
            except FileExistsError:
                raise ValueError(f"{_SCRIPT} already exists. No script was replaced.") from None
        except Exception:
            os.unlink(stage, dir_fd=fd)
            raise
        try:
            os.fsync(fd)
            config.update(defer_gamelists=True, startup_hook={
                "root": str(root), "size": member.size, "sha256": member.digest})
            write_config(config_file, config)
        except Exception:
            if inspect_member(fd, member) == Verification.VERIFIED:
                _remove_member(fd, member, uuid4().hex, None)
            raise


def disable_hook(config_file, *, manual=False):
    config = read_config(config_file)
    updated = config.copy()
    if manual:
        updated["frontend"] = "manual"
    updated.pop("defer_gamelists", None)
    hook = updated.pop("startup_hook", None)
    if not hook:
        write_config(config_file, updated)
        return

    member = Member(_NAME, hook["size"], "sha256", hook["sha256"])
    with open_root(Path(hook["root"])) as base, parent_directory(base, _SCRIPT, missing_ok=True) as fd:
        state = inspect_member(fd, member) if fd is not None else Verification.MISSING
        write_config(config_file, updated)
        if state == Verification.MISSING:
            return
        if state == Verification.VERIFIED:
            try:
                if _remove_member(fd, member, uuid4().hex, None):
                    return
            except (OSError, ValueError):
                write_config(config_file, config)
                raise
        return f"{_SCRIPT} changed and was left in place. Review it in ES-DE’s data folder."
