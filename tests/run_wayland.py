"""Run SDK tests, screenshot captures or installed Flatpak smoke checks on private Mutter."""
import json
import os
import shutil
import signal
import subprocess
import sys
from contextlib import ExitStack, suppress
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import monotonic, sleep


def stop(process):
    if process.poll() is None:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def interrupted(signum, frame):
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    raise SystemExit(128 + signum)


ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "packaging/flatpak/io.github.rommfolio.rommfolio.json").read_text())
SDK = f"{CONFIG['sdk']}//{CONFIG['runtime-version']}"
APP = CONFIG["app-id"]


# Query the SDK typelibs directly: importing the Gtk overrides can initialize a display.
SDK_PROBE = """
import gi, sys
from gi.module import get_introspection_module
gi.require_version("Gtk", "4.0")
gtk = get_introspection_module("Gtk")
print(sys.version.split()[0], gtk.get_major_version(), gtk.get_minor_version(), gtk.get_micro_version())
"""


def check_ready():
    """Check SDK and host tools independently of native GTK and the installed app."""
    sdk, app = SDK, APP
    problems = []
    try:
        output = subprocess.check_output(
            ["flatpak", "run", "--sandbox", "--command=python3", sdk, "-IB", "-c", SDK_PROBE],
            text=True, stderr=subprocess.DEVNULL, timeout=15)
        python, major, minor, micro = output.split()
        gtk = (int(major), int(minor), int(micro))
        print(f"SDK {sdk}: Python {python}, GTK {major}.{minor}.{micro}")
        if tuple(map(int, python.split(".")[:2])) < (3, 12) or gtk < (4, 19, 4):
            problems.append("Require SDK Python >= 3.12 and GTK >= 4.19.4")
    except (OSError, subprocess.SubprocessError, ValueError):
        problems.append(f"Cannot probe Python/GTK in {sdk}. Check: flatpak info {sdk}")
    try:
        subprocess.run(["flatpak", "info", "--show-ref", app], check=True, capture_output=True, timeout=5)
        print(f"Packaged app: {app} installed")
    except (OSError, subprocess.SubprocessError):
        print(f"Packaged app: {app} unavailable (not required for SDK tests)")

    for tool in ("dbus-daemon", "mutter", "pipewire"):
        try:
            version = subprocess.check_output(
                [tool, "--version"], text=True, stderr=subprocess.DEVNULL, timeout=5)
            lines = version.strip().splitlines()
            print(f"Host {tool}: {lines[-1] if tool == 'pipewire' else lines[0]}")
        except (OSError, subprocess.SubprocessError, IndexError):
            problems.append(f"Cannot run {tool} --version. Check installation and PATH.")
    if problems:
        print(*problems, sep="\n")
        print("Next: follow CONTRIBUTING.md → Verification readiness, then python3 tests/run_wayland.py --check")
        return 1
    print("Next: python3 tests/run_wayland.py -q")
    return 0


PYTEST = """
import sys
import pytest
sys.exit(pytest.main(sys.argv[1:]))
"""

FILE_PROBE = """
from pathlib import Path
import sys
probe = Path(sys.argv[1])
assert probe.read_text() == "host"
probe.write_text("sandbox")
"""

SMOKE = """
import sys
from pathlib import Path
from time import monotonic, sleep

import gi
gi.require_version("GdkWayland", "4.0")
from gi.repository import GdkWayland
from rommfolio.application import activate
from rommfolio.ui.gtk import Adw, Gio, GLib
from rommfolio.ui.views import View

assert Path(sys.argv[1]).read_text() == "sandbox"

def wait_for(ready, description):
    deadline = monotonic() + 15
    while not ready():
        if monotonic() > deadline:
            sys.exit(f"Timed out waiting for {description}: {window.view}, width {window.get_width()}")
        if not GLib.MainContext.default().iteration(False):
            sleep(.01)

app = Adw.Application(application_id="io.github.rommfolio.rommfolio",
                      flags=Gio.ApplicationFlags.NON_UNIQUE)
app.register(None)
activate(app)
window = app.get_active_window()
wait_for(lambda: window.get_mapped() and window.get_width()
         and window.view == View.CONNECT and not window.tasks.pending("startup-recovery"), "first launch")
display = window.get_display()
assert isinstance(display, GdkWayland.WaylandDisplay)
screen = display.get_monitor_at_surface(window.get_surface()).get_geometry()
window.fullscreen()
wait_for(lambda: window.is_fullscreen() and window.get_width() == screen.width
         and window.get_height() == screen.height, "fullscreen allocation")

window.close()
print("Packaged file round trip, Wayland first launch and fullscreen passed")
"""


def command(directory, args, env, child):
    smoke = args == ["--smoke"]
    # Flatpak rewrites display and app data paths. Isolate before importing GI or the app.
    bootstrap = f"import os; os.environ.pop('WAYLAND_SOCKET', None); os.environ.update({env!r})\n"
    access = f"--filesystem={directory}"
    if smoke:
        package = ["flatpak", "run", "--command=python3", access,
                   "--nosocket=wayland", "--nosocket=x11", "--nodevice=all", APP, "-IB", "-c"]
        # Exercise the explicit grant across two sandboxes, without a desktop portal.
        probe = Path(directory) / "check.txt"
        probe.write_text("host")
        subprocess.run([*package, bootstrap + FILE_PROBE, probe], env=child, check=True, timeout=30)
        if probe.read_text() != "sandbox":
            sys.exit("Packaged write not visible on host")
        return [*package, bootstrap + SMOKE, probe]

    sites = list((ROOT / ".venv/lib").glob("python*/site-packages"))
    if len(sites) != 1:
        sys.exit("Set up .venv as described in CONTRIBUTING.md → Host Python")
    # Glycin recognizes a Devel build; a bare runtime cannot spawn its image loaders.
    build = Path(directory) / "sdk"
    subprocess.run(["flatpak", "build-init", build, APP + ".Devel", CONFIG["sdk"],
                    CONFIG["sdk"], CONFIG["runtime-version"]], check=True, timeout=30)
    return ["flatpak", "build", access, f"--filesystem={ROOT}:ro", "--share=network",
            f"--build-dir={ROOT}", f"--env=PYTHONPATH={ROOT}/src:{sites[0]}",
            build, "python3", "-B", "-c", bootstrap + PYTEST,
            "-o", "cache_dir=/tmp/pytest-cache", *args]


def launch(stack, argv, env):
    process = subprocess.Popen(argv, env=env, start_new_session=True)
    stack.callback(stop, process)
    return process


def wait_socket(process, address, *, timeout=10):
    deadline = monotonic() + timeout
    while process.poll() is None and monotonic() < deadline:
        if address.is_socket():
            return
        sleep(0.02)
    sys.exit(f"Failed to start {address.name}")


def run(directory, args):
    root = Path(directory)
    home = root / "home"
    home.mkdir()
    private = {f"XDG_{name.upper()}_HOME": str(home / name)
               for name in ("config", "data", "cache", "state")}
    private.update(HOME=str(home), XDG_RUNTIME_DIR=directory,
                   DBUS_SESSION_BUS_ADDRESS=f"unix:path={root}/bus",
                   WAYLAND_DISPLAY=f"{root}/wayland-test", GDK_BACKEND="wayland",
                   GSETTINGS_BACKEND="memory", GSK_RENDERER="cairo", LIBGL_ALWAYS_SOFTWARE="1")
    if args != ["--smoke"]:
        private["ROMMFOLIO_TEST_INPUT"] = directory
    child = os.environ.copy()
    for key in ("DISPLAY", "WAYLAND_SOCKET", "PYTHONPATH", "WAYLAND_DISPLAY",
                "DBUS_SESSION_BUS_ADDRESS", "PIPEWIRE_REMOTE", "PIPEWIRE_RUNTIME_DIR",
                "PIPEWIRE_CORE", "PIPEWIRE_DAEMON", "DBUS_STARTER_ADDRESS", "SESSION_MANAGER"):
        child.pop(key, None)
    if args == ["--smoke"]:
        # Flatpak writes ~/.var/app before Python starts. Keep the selected user installation.
        child.setdefault("XDG_DATA_HOME", str(Path.home() / ".local/share"))
        child["HOME"] = str(home)
    capture = args[:1] == ["--screenshots"]
    if capture:
        private.update(LC_ALL="C.UTF-8", TZ="UTC")
        views = args[1:] or ["grid", "list"]
        if not set(views) <= {"grid", "list", "details"}:
            sys.exit("Usage: --screenshots [grid] [list] [details]")
        args = ["-s", "-q", "--tb=short", *(f"tests/gtk/screenshots.py::Screenshots::test_{v}" for v in views)]
    argv = command(directory, args, private, child)
    env = child | private
    with ExitStack() as stack:
        # Supervise the session bus directly so Flatpak can use the same socket
        # and no desktop services (including portals) are activated on demand.
        config = root / "bus.conf"
        config.write_text(f"""<busconfig><type>session</type><listen>unix:path={root}/bus</listen>
          <auth>EXTERNAL</auth><policy context="default"><allow own="*"/>
          <allow send_destination="*"/><allow receive_sender="*"/></policy></busconfig>""")
        bus = launch(stack, ["dbus-daemon", "--nofork", f"--config-file={config}"], env)
        wait_socket(bus, root / "bus")
        if args != ["--smoke"]:
            pipewire = launch(stack, ["pipewire"], env)
            wait_socket(pipewire, root / "pipewire-0")
        display = launch(stack, [
            "mutter", "--wayland", "--no-x11", "--headless",
            "--virtual-monitor", "1920x1080" if capture else "1600x1000",
            "--wayland-display", "wayland-test",
        ], env)
        # Cold software rendering on hosted runners can take over ten seconds.
        wait_socket(display, root / "wayland-test", timeout=30)
        tests = launch(stack, argv, child)
        while tests.poll() is None:
            if bus.poll() is not None or display.poll() is not None:
                sys.exit("Private display session ended unexpectedly")
            try:
                tests.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                continue
        if capture and tests.returncode == 0:
            private_dir = ROOT / "dev/.private"
            if private_dir.resolve() != private_dir:
                sys.exit("Refusing linked private directory")
            output = mkdtemp(prefix="screenshots-", dir=private_dir)
            shutil.copytree(root / "screenshots", output, dirs_exist_ok=True)
            print(f"Review captures in {output}")
        return tests.returncode


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(check_ready())
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    with TemporaryDirectory(prefix="rommfolio-wayland-") as directory:
        sys.exit(run(directory, sys.argv[1:]))
