"""Manage a disposable private RomM server, separate from the mock baseline."""

import argparse
import fcntl
import os
import subprocess
import sys
from pathlib import Path
from tempfile import mkdtemp

import setup


def manage(action, podman):
    root = setup.DEV
    library = setup.SOURCE / ".private-library"
    seeded = root / "seeded"
    engine = "podman" if podman else "docker"
    compose = ["podman-compose"] if podman else ["docker", "compose"]
    compose.extend(["-p", setup.PRIVATE_PROJECT, "-f", "compose.yaml"])

    def run(*command):
        return subprocess.check_output(command, cwd=root, text=True).strip()

    if podman and run(engine, "info", "--format", "{{.Host.Security.Rootless}}") != "true":
        sys.exit("Rootless Podman required.")
    # Run Compose from a separate directory so .env, relative TLS mounts and
    # the working-directory ownership check all refer to the private project.
    config = (setup.SOURCE / "compose.yaml").read_text().replace(
        "name: rommfolio-dev", f"name: {setup.PRIVATE_PROJECT}")
    files = {"compose.yaml": config, "https.conf": (setup.SOURCE / "https.conf").read_text(),
             "engine": engine}
    for name, content in files.items():
        path = root / name
        if path.is_symlink() or (path.exists() and path.read_text() != content):
            sys.exit(f"Unexpected {path}. Check the engine and private project configuration.")
    for path in (root / ".env", setup.LOCAL, setup.CERT, setup.KEY, setup.PASSWORD, setup.TOKEN, seeded):
        if path.resolve() != path:
            sys.exit(f"Refusing linked private state: {path}")

    if action == "up" and not seeded.exists():
        if library.resolve() != library or not (library / "roms").is_dir():
            sys.exit(f"Mount the private library at {library} first.")
        if not (root / ".env").exists():
            volumes = set(run(engine, "volume", "ls", "-q").splitlines())
            if any(name.startswith(setup.PRIVATE_PROJECT + "_") for name in volumes):
                sys.exit("Existing private volumes without matching credentials. Refusing reuse.")
        for name, content in files.items():
            if not (root / name).exists():
                (root / name).write_text(content)
        setup.init()
        existing = run(engine, "ps", "-aq", "--filter",
                       f"label=com.docker.compose.project={setup.PRIVATE_PROJECT}")
        if not existing:
            run(*compose, "up", "-d")
    stack = setup.inspect_stack(engine, setup.PRIVATE_PROJECT, run)
    if action == "stop":
        run(*compose, "stop")
        return
    if action == "reset":
        if setup.CLIENT.exists():
            archive = Path(mkdtemp(dir=root, prefix="reset-"))
            setup.CLIENT.rename(archive / "flatpak")
            print(f"Previous client and frontend retained in {archive}")
        run(*compose, "down", "-v")
        seeded.unlink(missing_ok=True)
        setup.TOKEN.unlink(missing_ok=True)
        print("Private volumes removed. Run private.py up to seed again.")
        return

    for name in ("db", "romm"):
        ident, running = stack[name]
        if not running:
            run(engine, "start", ident)
        setup.wait_healthy(engine, name, ident, run)
    if not seeded.exists():
        setup.account()
        subprocess.run([sys.executable, setup.SOURCE / "seed-library.py", library, "--private",
                        *(["--podman"] if podman else [])], check=True)
        seeded.touch()
    setup.check()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["up", "stop", "reset"])
    parser.add_argument("--podman", action="store_true")
    args = parser.parse_args()
    # Do not let exported mock credentials override the private .env file.
    for key in ("RF_DB_ROOT_PASSWORD", "RF_DB_PASSWORD", "RF_AUTH_SECRET"):
        os.environ.pop(key, None)
    setup.configure(setup.SOURCE / ".private")
    if setup.DEV.resolve() != setup.DEV:
        sys.exit("Refusing linked private workspace.")
    setup.DEV.mkdir(exist_ok=True)
    with (setup.SOURCE / "compose.yaml").open() as manifest:
        fcntl.flock(manifest, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manage(args.action, args.podman)


if __name__ == "__main__":
    os.umask(0o077)
    main()
