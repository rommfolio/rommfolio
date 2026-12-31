"""Prepare the disposable Compose server, never a configured Rommfolio session."""

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPException, HTTPSConnection
from http.cookies import SimpleCookie
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlencode

SOURCE = Path(__file__).resolve().parent
PRIVATE_PROJECT = "rommfolio-private"


def configure(directory):
    global DEV, LOCAL, CLIENT, CERT, KEY, PASSWORD, TOKEN
    DEV = directory
    LOCAL = DEV / ".local"
    CLIENT = LOCAL / "flatpak"
    CERT = LOCAL / "tls/server.crt"
    KEY = CERT.with_suffix(".key")
    PASSWORD = LOCAL / "password"
    TOKEN = LOCAL / "token"


configure(SOURCE)
URL = "https://127.0.0.1:8443"
APP_ID = "io.github.rommfolio.rommfolio"
SCOPES = ["platforms.read", "roms.read"]


def project_config(podman):
    """Inspect only the local development project. Never send credentials or relay engine output."""
    engine = "podman" if podman else "docker"
    compose = ["podman-compose"] if podman else ["docker", "compose"]
    provider = " ".join(compose)
    manifest = (DEV / "compose.yaml").read_text()
    # Do not interpolate Compose config: it contains secrets.
    project_name = re.search(r"^name: ([\w-]+)$", manifest, re.MULTILINE)
    image = re.search(r"image: docker\.io/rommapp/romm:(\d+\.\d+\.\d+)", manifest)
    if not project_name or not image:
        sys.exit("Cannot identify the development project or RomM version. Check dev/compose.yaml.")
    project, expected = project_name[1], image[1]
    print(f"{provider} | {project} | {URL} | configured RomM {expected}", flush=True)

    return engine, compose, project, expected


def ready(podman):
    engine, compose, project, expected = project_config(podman)
    provider = " ".join(compose)
    reuse = "python3 dev/setup.py verify" + (" --podman" if podman else "")

    def probe(*args):
        return subprocess.check_output(args, cwd=DEV, stderr=subprocess.DEVNULL, text=True, timeout=5).strip()

    try:
        probe(*compose, "version")
        if podman and probe("podman", "info", "--format", "{{.Host.Security.Rootless}}") != "true":
            sys.exit("Rootless Podman required. Next: podman info")
        rows = probe(engine, "ps", "--all", "--filter", f"label=com.docker.compose.project={project}",
                     "--format", '{{.Label "com.docker.compose.service"}} {{.State}} {{.Ports}}')
    except (OSError, subprocess.SubprocessError):
        sys.exit(f"Compose or engine unavailable. Next: {provider} version && {engine} info")

    running = [row for row in rows.splitlines() if row.startswith("romm running")]
    try:
        with socket.create_connection(("127.0.0.1", 8443), timeout=2):
            listening = True
    except ConnectionRefusedError:
        listening = False
    except OSError:
        sys.exit(f"Cannot check port. Next: cd dev && {provider} ps")

    if listening and (len(running) != 1 or "127.0.0.1:8443->8443/tcp" not in running[0]):
        sys.exit(f"Port occupied outside the expected RomM service. Next: {engine} ps")
    if not all(path.is_file() for path in (DEV / ".env", CERT, KEY, PASSWORD)):
        if rows or LOCAL.exists() or (DEV / ".env").exists():
            sys.exit("Incomplete setup files. See dev/README.md → Restart and reset.")
        sys.exit("Missing setup files. Next: python3 dev/setup.py init")
    if not listening:
        if running:
            sys.exit(f"RomM running but port unreachable. Next: cd dev && {provider} ps")
        if not rows:
            sys.exit("No existing containers. See dev/README.md → Restart and reset before startup.")
        sys.exit(f"RomM stopped. Next: {reuse}")
    try:
        system = api("heartbeat", timeout=3)["SYSTEM"]
        version = system["VERSION"]
        if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
            raise ValueError
    except (OSError, HTTPException, ValueError, KeyError, TypeError, SystemExit):
        sys.exit(f"TLS or heartbeat unavailable. Next: cd dev && {provider} ps")
    print(f"Running RomM {version}", flush=True)
    if version != expected:
        sys.exit(f"Version mismatch. Next: cd dev && {provider} ps")
    if not any(row.startswith("db running") for row in rows.splitlines()):
        sys.exit(f"Database not running. Next: cd dev && {provider} ps")
    if system.get("SHOW_SETUP_WIZARD") or not TOKEN.is_file():
        sys.exit("Test account not configured. Next: python3 dev/setup.py account")
    print("Next: python3 dev/setup.py check")


def inspect_stack(engine, project, run):
    """Only accept this checkout's existing Compose pair, including the pinned images."""
    ids = run(engine, "ps", "--all", "--filter", f"label=com.docker.compose.project={project}",
              "--format", "{{.ID}}").split()
    if len(ids) != 2:
        sys.exit("Expected two existing containers. Check the project or follow first-time setup.")
    pins = dict(re.findall(r"^  (db|romm):\n    image: \S+@(sha256:[a-f0-9]{64})$",
                           (DEV / "compose.yaml").read_text(), re.MULTILINE))
    if pins.keys() != {"db", "romm"}:
        sys.exit("Expected two pinned images in compose.yaml")
    stack = {}
    for item in json.loads(run(engine, "container", "inspect", *ids)):
        labels = item["Config"]["Labels"] or {}
        name = labels.get("com.docker.compose.service")
        if (labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.project.working_dir") != str(DEV)
                or name not in ("db", "romm") or name in stack):
            sys.exit("Unexpected Compose ownership. Refusing to start.")
        digests = json.loads(run(engine, "image", "inspect", item["Image"]))[0]["RepoDigests"]
        if not any(d.endswith("@" + pins[name]) for d in (digests or ())):
            sys.exit(f"Wrong {name} image. Review version changes separately.")
        mounts = {m["Destination"]: m for m in item["Mounts"]}
        volumes = {"/var/lib/mysql": "database"} if name == "db" else {
            "/romm": "server", "/redis-data": "cache"}
        for dest, suffix in volumes.items():
            volume = f"{project}_{suffix}"
            if mounts.get(dest, {}).get("Name") != volume:
                sys.exit(f"Unexpected {name} volume at {dest}")
            info = json.loads(run(engine, "volume", "inspect", volume))[0]
            if (info.get("Labels") or {}).get("com.docker.compose.project") != project:
                sys.exit(f"Unexpected volume owner for {volume}")
        ports = item["HostConfig"]["PortBindings"] or {}
        if name == "romm":
            for dest, source in (("/etc/romm-tls", CERT.parent),
                                 ("/etc/nginx/conf.d/https.conf", DEV / "https.conf")):
                mount = mounts.get(dest, {})
                if mount.get("Source") != str(source) or mount.get("RW", True):
                    sys.exit(f"Unexpected mount at {dest}")
            if ports != {"8443/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8443"}]}:
                sys.exit("Expected only the private loopback port 8443.")
        elif ports:
            sys.exit("Database must not publish ports.")
        state = item["State"]["Status"]
        if state not in ("running", "exited", "created", "configured"):
            sys.exit(f"Unexpected {name} state: {state}")
        stack[name] = (item["Id"], state == "running")
    if stack["romm"][1] and not stack["db"][1]:
        sys.exit("RomM running without database; inspect manually.")
    if not stack["romm"][1]:
        with socket.socket() as port:
            try:
                port.bind(("127.0.0.1", 8443))
            except OSError:
                sys.exit("Port 8443 occupied. Refusing to start.")
    return stack


def wait_healthy(engine, name, ident, run):
    deadline = time.monotonic() + 180
    while True:
        state = json.loads(run(engine, "container", "inspect", ident))[0]["State"]
        if state["Status"] == "running" and state.get("Health", {}).get("Status") == "healthy":
            break
        if time.monotonic() >= deadline or state["Status"] == "exited":
            sys.exit(f"{name} not healthy. Inspect {engine} logs {ident[:12]}")
        time.sleep(2)
    print(f"{name} healthy", flush=True)


def verify(podman, live):
    engine, compose, project, expected = project_config(podman)

    def run(*args):
        try:
            return subprocess.check_output(args, cwd=DEV, stderr=subprocess.DEVNULL,
                                           text=True, timeout=45).strip()
        except (OSError, subprocess.SubprocessError):
            sys.exit(f"{' '.join(args[:2])} failed. Inspect {engine} ps -a and service logs.")

    run(*compose, "version")
    if podman and run(engine, "info", "--format", "{{.Host.Security.Rootless}}") != "true":
        sys.exit("Rootless Podman required.")
    for path in (DEV / ".env", DEV / "https.conf", CERT, KEY, PASSWORD, TOKEN, LOCAL / "baseline.json"):
        if not path.is_file() or path.resolve() != path:
            sys.exit(f"Missing or linked {path.name}. Inspect first-time setup; not recreating it.")
    with ExitStack() as cleanup:
        # Serialize runs before snapshotting which services belong to this invocation.
        lock = cleanup.enter_context((DEV / "compose.yaml").open())
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            sys.exit("Another verification is in progress.")
        stack = inspect_stack(engine, project, run)
        for name in ("db", "romm"):
            ident, running = stack[name]
            if not running:
                print(f"Starting {name}", flush=True)
                cleanup.callback(run, engine, "stop", ident)
                run(engine, "start", ident)
            wait_healthy(engine, name, ident, run)
        try:
            system = api("heartbeat", timeout=5)["SYSTEM"]
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            sys.exit("TLS or heartbeat failed. Inspect the test certificate and RomM logs.")
        if system.get("VERSION") != expected or system.get("SHOW_SETUP_WIZARD") is not False:
            sys.exit("Unexpected RomM version or uninitialized account. Refusing reuse.")
        access_token(SCOPES)
        print(f"Trusted HTTPS, RomM {expected} and test login passed.", flush=True)
        check(seeded=True)
        if live:
            import pytest

            status = pytest.main(["-q", "-p", "no:cacheprovider", str(DEV / "check_romm.py")])
            check(seeded=True)
            sys.exit(status)


def init():
    env = DEV / ".env"
    if all(path.is_file() for path in (env, CERT, KEY, PASSWORD)):
        print("Using existing server credentials.")
        return
    if env.exists() or LOCAL.exists():
        raise SystemExit("Existing .env or .local; refusing to replace credentials.")
    CERT.parent.mkdir(parents=True)
    subprocess.run([
        "openssl", "req", "-new", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
        "-nodes", "-days", "365", "-subj", "/CN=rommfolio-dev",
        "-addext", "subjectAltName=IP:127.0.0.1", "-addext", "basicConstraints=critical,CA:FALSE",
        "-keyout", KEY, "-out", CERT,
    ], check=True)
    PASSWORD.write_text(secrets.token_urlsafe(32))
    with env.open("x") as output:
        for line in (SOURCE / ".env.example").read_text().splitlines():
            if line.endswith("="):
                output.write(line + secrets.token_hex(32) + "\n")


def api(path, *, data=None, bearer=None, cookies=None, artwork=None, method=None, headers=None, timeout=15):
    # Trust only this project's certificate. Never proxy or follow redirects.
    context = ssl.create_default_context(cafile=CERT)
    headers = dict(headers or {})
    if cookies:
        csrf = cookies["romm_csrftoken"]
        headers.update({"Cookie": csrf.OutputString(attrs=[]), "X-CSRFToken": csrf.value})
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    method = method or ("GET" if data is None else "POST")
    if artwork is not None:
        from urllib3 import encode_multipart_formdata

        method = "PUT"
        data, headers["Content-Type"] = encode_multipart_formdata(
            {"artwork": (artwork.name, artwork.read_bytes())}
        )
    elif isinstance(data, dict):
        headers["Content-Type"] = "application/json"
        data = json.dumps(data)
    elif isinstance(data, str):
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    with closing(HTTPSConnection("127.0.0.1", 8443, context=context, timeout=timeout)) as connection:
        connection.request(method, "/api/" + path, data, headers)
        with connection.getresponse() as response:
            if response.status not in (200, 201, 202):
                raise SystemExit(f"RomM {path}: HTTP {response.status}")
            if cookies is not None:
                for cookie in response.headers.get_all("Set-Cookie", []):
                    cookies.load(cookie)
            body = response.read()
            return json.loads(body) if body else None


def credentials():
    return {"username": "rommfolio-test", "password": PASSWORD.read_text()}


def access_token(scopes):
    grant = urlencode({**credentials(), "grant_type": "password", "scope": " ".join(scopes)})
    return api("token", data=grant)["access_token"]


def account():
    cookies = SimpleCookie()
    fresh = api("heartbeat", cookies=cookies)["SYSTEM"]["SHOW_SETUP_WIZARD"]
    if fresh:
        api("users", data={**credentials(), "email": "", "role": "admin"}, cookies=cookies)
    if fresh or not TOKEN.exists():
        access = access_token(["me.write", *SCOPES])
        token = api("client-tokens", data={"name": "Rommfolio", "scopes": SCOPES}, bearer=access)
        TOKEN.write_text(token["raw_token"])
    print(f"RomM test account ready. Read token: {TOKEN}")


def scan(access, *, gamelist=False):
    task = api("tasks/scan", data={"apis": ["gamelist"] if gamelist else []}, bearer=access)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        status = api(f"tasks/{task['task_id']}", bearer=access)["status"]
        if status == "finished":
            return
        if status not in ("queued", "started", "deferred", "scheduled"):
            raise SystemExit(f"RomM scan {task['task_id']}: {status}")
        time.sleep(1)
    raise SystemExit(f"Timed out waiting for scan {task['task_id']}")


def baseline(client, *, record=False):
    """Pin the seeded server once; subsequent checks must never refresh the pin."""
    from mock_library import MEDIA

    from rommfolio.romm.media import game_media

    platforms = {p["id"]: p["fs_slug"] for p in client.platforms()}
    page = client.games(None, 0, limit=100, with_ids=True)
    rows = page["items"]
    if (set(platforms.values()) != {"nes", "snes", "gb", "psx"}
            or len(rows) != 23 or page["total"] != 23):
        raise SystemExit("Expected the 23-game mock library on four platforms.")
    snapshot = {"games": [], "media": {}}
    for row in rows:
        ident, platform, name = row["id"], row["platform_id"], row["fs_name"]
        snapshot["games"].append([ident, platform, platforms[platform], name, row["name"]])
        if platforms[platform] != "nes" or name not in ("Dot East.nes", "Dot West.nes"):
            continue
        assets = game_media(client.api(f"roms/{ident}"))
        expected = {"box2d"}
        if name == "Dot East.nes":
            expected.update(MEDIA.values())
        if len(assets) != len(expected) or {a.kind for a in assets} != expected:
            raise SystemExit(f"Unexpected media for {name}")
        hashes = snapshot["media"][name] = {}
        for asset in assets:
            data = client.read(asset.path, 8 * 1024 * 1024)
            if not data:
                raise SystemExit(f"Empty {asset.kind} for {name}")
            hashes[asset.kind] = hashlib.sha256(data).hexdigest()
    if len(snapshot["media"]) != 2:
        raise SystemExit("Missing playable fixtures.")
    path = LOCAL / "baseline.json"
    if record and not path.exists():
        with path.open("x") as output:
            json.dump(snapshot, output, indent=2)
        print(f"Recorded {path}")
    elif json.loads(path.read_text()) != snapshot:
        raise SystemExit(f"Mock catalogue or media changed since {path}; inspect before reuse.")
    else:
        print("Matched 23 games and 12 media downloads.")


def isolated_environment(root):
    return {
        "HOME": str(root),
        "SSL_CERT_FILE": str(CERT),
        "GSETTINGS_BACKEND": "memory",
        **{f"XDG_{name.upper()}_HOME": str(root / name) for name in ("config", "data", "cache", "state")},
    }


@contextmanager
def temporary_workspace():
    with TemporaryDirectory(prefix="rommfolio-integration-") as directory:
        root = Path(directory)
        with patch.dict(os.environ, isolated_environment(root)):
            yield root


def check(*, seeded=False, record=False):
    from rommfolio.romm.client import RommClient

    with temporary_workspace(), closing(RommClient(URL, TOKEN.read_text())) as client:
        if seeded:
            return baseline(client, record=record)
        client.platforms()
        client.games(None, 0, limit=1)
    print("Trusted HTTPS and platform/ROM reads passed.")


def frontend():
    root = CLIENT
    home = root / "frontend"
    if home.resolve() != home:
        raise SystemExit(f"Refusing linked frontend home: {home}")
    for link, target in (("ROMs", "roms"), ("ES-DE/gamelists", "gamelists"),
                         ("ES-DE/downloaded_media", "media")):
        source = root / target
        if not source.is_dir() or source.resolve() != source:
            raise SystemExit(f"Launch the isolated Flatpak client first; expected {source}")
        path = home / link
        if path.parent.resolve() != path.parent:
            raise SystemExit(f"Refusing linked frontend directory: {path.parent}")
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.is_symlink():
            path.symlink_to(os.path.relpath(source, path.parent), target_is_directory=True)
        elif path.resolve() != source:
            raise SystemExit(f"Unexpected frontend link: {path}")
    os.environ.update(isolated_environment(home))
    os.execlp("es-de", "es-de", "--home", str(home), "--no-update-check")


def prepare_client():
    root = CLIENT
    # Set these before importing GTK: GLib caches the user directories.
    os.environ.update(isolated_environment(root))
    from rommfolio.config import read_config, write_config
    from rommfolio.library.inventory import Inventory

    config = root / "config/rommfolio/config.json"
    database = root / "data/rommfolio/inventory.sqlite3"
    roms = root / "roms"
    media = root / "media"
    gamelists = root / "gamelists"
    for path in (config, config.with_name("platform-folders.json"), database,
                 root / "cache/rommfolio", root / "state/rommfolio/window.json",
                 roms, media, gamelists):
        if path.resolve() != path:
            raise SystemExit(f"Refusing a symlink in the test client path: {path}")
    settings = read_config(config)
    if settings.get("connection", {}).get("url", URL) != URL:
        raise SystemExit(f"Refusing to switch an existing server in {config}")
    for key, path in (("media_folder", media), ("es_de_folder", root)):
        if settings.setdefault(key, str(path)) not in (None, str(path)):
            raise SystemExit(f"Unexpected {key} in {config}")
    for path in (roms, media, gamelists):
        path.mkdir(parents=True, exist_ok=True)
    inventory = Inventory(database)
    with inventory.transaction() as db:
        selection = inventory.read_selection(db)
        if selection.root is None:
            inventory.set_selection(db, roms, selection.generation + 1)
        elif selection.root != roms:
            raise SystemExit(f"Unexpected ROM folder in {database}")
    settings["connection"] = {"url": URL, "token": TOKEN.read_text()}
    write_config(config, settings)


def launch():
    if not CERT.is_file() or not TOKEN.is_file():
        raise SystemExit("Run setup.py init and account before launching a test client.")
    root = CLIENT
    if root.resolve() != root:
        raise SystemExit(f"Refusing a symlink in the test client path: {root}")
    if not Path("/.flatpak-info").exists():
        # Grant only this client's tree and the three read-only inputs.
        root.mkdir(exist_ok=True)
        script = SOURCE / "setup.py"
        os.execlp("flatpak", "flatpak", "run", "--command=python3",
                  f"--filesystem={script}:ro", f"--filesystem={CERT}:ro",
                  f"--filesystem={TOKEN}:ro", f"--filesystem={root}",
                  APP_ID, str(script), "flatpak", *(["--private"] if DEV != SOURCE else []))

    prepare_client()

    from rommfolio.application import activate
    from rommfolio.performance import enable_from_environment
    from rommfolio.ui.gtk import Adw, Gio

    # Never forward activation to an everyday instance on the session bus.
    enable_from_environment()
    app = Adw.Application(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", activate)
    app.connect("activate", lambda app: app.get_active_window().set_title("Rommfolio — Test"))
    print(f"Test client data: {root}", flush=True)
    raise SystemExit(app.run([]))


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    actions = {"init": init, "account": account, "check": check,
               "baseline": lambda: check(seeded=True, record=True),
               "flatpak": launch, "es-de-flatpak": frontend}
    parser.add_argument("action", choices=[*actions, "ready", "verify"])
    parser.add_argument("--podman", action="store_true", help="Check rootless Podman instead of Docker")
    parser.add_argument("--live", action="store_true", help="Also run the disposable lifecycle tests")
    parser.add_argument("--private", action="store_true", help="Use the private development client")
    args = parser.parse_args()
    if args.private:
        if args.action not in ("flatpak", "es-de-flatpak", "check"):
            parser.error("--private is only for flatpak, es-de-flatpak or check")
        configure(SOURCE / ".private")
    action = args.action
    if args.podman and action not in ("ready", "verify"):
        parser.error("--podman is only for ready or verify")
    if args.live and action != "verify":
        parser.error("--live is only for verify")
    if action == "ready":
        ready(args.podman)
    elif action == "verify":
        def interrupt(signum, frame):
            sys.exit(128 + signum)

        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            signal.signal(sig, interrupt)
        try:
            verify(args.podman, args.live)
        except (OSError, HTTPException, ValueError, KeyError, TypeError) as error:
            sys.exit(f"Verification failed ({type(error).__name__}). Inspect project status and logs.")
    else:
        actions[action]()
