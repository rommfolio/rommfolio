# Contributing to Rommfolio

Rommfolio manages local ROM libraries. It leaves launching games and configuring
emulators to other tools. Please discuss substantial features before implementing them.

## Reporting bugs

Reproduce the issue in the supported Flatpak. Include steps to reproduce,
expected and actual results, the build, desktop and display backend (Wayland
or X11). Redact tokens, server addresses, personal paths and library details
from logs and screenshots. Never attach `config.json`.

## Reporting security vulnerabilities

Follow the [security policy](SECURITY.md) to report vulnerabilities privately.
Don’t post security details in public issues or pull requests.

## Flatpak development

Run `make` or `make help` from the checkout root to list commands.
Building the app doesn't require a Python environment, test compositor or
local RomM server.

### Prerequisites

Install GNU Make, Flatpak 1.16+, flatpak-builder and elfutils (for `eu-strip`).
On Fedora:

```sh
sudo dnf install make flatpak flatpak-builder elfutils
```

Flatpak export needs SVG support in the host GdkPixbuf loaders (`librsvg2-common` on Debian).

Add Flathub for the GNOME 51 runtime and SDK:

```sh
flatpak remote-add --user --if-not-exists flathub https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user flathub org.gnome.Sdk//51
```

The Python wheel alone doesn’t provide the desktop libraries. The GNOME
runtime supplies GTK 4, GdkPixbuf, Pango, libadwaita ≥1.8 and Glycin
(Gly and GlyGtk4 2). The [Flatpak manifest](packaging/flatpak/io.github.rommfolio.rommfolio.json)
bundles libmanette (Manette 0.2), libevdev and urllib3.

### Build, install and run

Close Rommfolio before building. Rebuild after source changes.

```sh
make build  # Build and install for the current user
make run
```

## Automated tests

Checkout tests need neither a RomM server nor a physical controller.
Use the [regression checks](docs/regression-checks.md) to choose
tests for your change.

### Host Python

Use system Python 3.12+ with PyGObject (GLib and Gio), SQLite 3.37+ with
JSON support, and uv. On Fedora install `python3 python3-gobject uv`.
No host GTK or app installation is required for checkout tests.

```sh
uv venv --allow-existing --python /usr/bin/python3 --system-site-packages .venv
. .venv/bin/activate
uv pip install --group dev 'urllib3>=2.3,<3'
```

### Verification readiness

For GTK tests, install headless Mutter, dbus-daemon and PipeWire on the host
and the [GNOME SDK](#prerequisites). The installed Flatpak smoke test needs
Mutter and dbus-daemon but not PipeWire. Tested host versions: Mutter 48.7,
dbus-daemon 1.16.6 and PipeWire 1.4.2.

Run `make check` to check prerequisites without
starting a display. The installed app is required only for packaged checks.

### Checks and package builds

The Makefile uses `.venv` directly for host checks. After setup, you don't
need to activate it.

```sh
make lint        # Ruff
make test-host   # Display-free tests on the host
make test        # Full suite in the GNOME SDK
make verify      # Lint and the SDK suite, without building or installing the app
```

[CI](.github/workflows/ci.yml) runs three independent jobs on pull requests
targeting `main`, pushes to `main` and manual runs:

- **Ruff:** `make lint`.
- **Automated tests:** `make check` and `make test` with the manifest's GNOME
  SDK, including unittest cases and headless Wayland GTK tests.
- **Packaged Flatpak:** `make build && make smoke` builds and installs the app,
  then checks file access, first launch and fullscreen on headless Wayland.

Before approving a fork run, review changes to the workflow and the code it
runs, including the Makefile, Flatpak manifest and tests.

Pass pytest arguments with `ARGS` for focused tests during development:

```sh
make test ARGS="tests/gtk/test_games.py"
make test ARGS="-k navigation"
make test-host ARGS="tests/library/"
```

Run `make verify` after substantial changes. SDK tests use a private Wayland
session. Use trusted fixtures only: Glycin skips its nested sandbox in
development builds.

### Testing the installed Flatpak

Close Rommfolio and run `make build && make smoke`. To check an already installed
build with temporary app data, run `make smoke` alone. For portal permissions
and physical input, follow the [desktop smoke test](docs/regression-checks.md#wayland-desktop-smoke-test).

## Development guidelines

Prefer Python’s standard library and GNOME facilities. Discuss the maintenance
cost of new dependencies before adding them. File operations must preserve
user data. Test failure and recovery paths as well as successful changes.

### Writing tests

- Prefer pytest and the shared isolation fixtures. Convert unittest only
  during substantial rewrites or when it simplifies fixtures or cleanup.
- Mock scheduling and races. Use GTK for focus, layout and widget behaviour.
  Preserve teardown and keep application warnings visible.
- Wait for observable state, not fixed delays. Let recovery and problem queries
  finish before switching fixture libraries. After prepending rows, wait for
  scroll anchoring, not just tile binding.
- Use `wait_for_layout` before sending input across dialog or breakpoint
  transitions. A mapped widget can still be moving or deferring focus.

## Further documentation

| Guide | Topics |
|---|---|
| [Architecture](docs/architecture.md) | Components, storage and [inventory recovery](docs/architecture.md#incompatible-development-data) |
| [Regression checks](docs/regression-checks.md) | Verification by subsystem and environment |
| [Integration testing](dev/README.md) | Isolated RomM, test libraries and ES-DE |
| [Benchmarks](docs/benchmarks.md) | Optional performance comparisons and artwork diagnostics |
| [Releases](docs/releasing.md) | Creating a standalone Flatpak with `make bundle`, verification and publication |
