# RomM integration testing

These checks are optional. Use only an isolated RomM server, test credentials
and disposable client data and libraries. Never connect your everyday app.
Run commands from the checkout root unless noted.

[First setup](#optional-local-romm-55-server) · [Reuse or reset](#restart-and-reset) · [Test client](#isolated-flatpak-client) · [Private library](#private-development-library)

The [mock library](#mock-library) needs no game files or artwork from you.
Use it for automated lifecycle checks and basic ES-DE launches. Only the
[private library](#private-development-library) workflow needs your own
ES-DE collection.

## Fresh checkout

- Recreate the [Python environment](../CONTRIBUTING.md#host-python) and follow
  the [Flatpak setup](../CONTRIBUTING.md#flatpak-development) rather than
  copying `.venv/` or build caches. You can regenerate the [mock library](#mock-library).
- Keep existing projects with their original checkout and credentials.
  Docker and Podman containers and volumes can outlive a checkout, even if
  the new checkout uses the same path. For reuse, see [restart and reset](#restart-and-reset).

### Replacing an old checkout

1. Quit the test clients and frontend. Back up `dev/.local/flatpak/` and
   `dev/.private/.local/flatpak/` if present, including emulator saves and
   frontend settings. Preserve any server-only data, both library inputs,
   `dev/.private/screenshots.toml` and `dev/.private/platform-icons/`.
   Verify the backups outside the checkout before removing anything.
2. Check `docker ps -a` and `docker volume ls` and the Podman equivalents
   for engines you've used. Match the Compose project labels, working
   directories and volume mounts to the old test stacks. To retire them,
   use the original engine and checkout: follow [clean reset](#clean-reset)
   for `rommfolio-dev` and use `python3 dev/private.py reset` for
   `rommfolio-private` (add `--podman` for Podman). Stop before restarting.
   Both resets delete server data but leave the old setup files in place.
3. Start in the new checkout without copying `dev/.env`, `dev/.local/` or
   the whole `dev/.private/` tree. Restore the mock inputs and, after private
   setup, the optional screenshot settings and icons. Use first-time setup
   for each project to generate fresh credentials. Never reconnect an old
   inventory to a new database.

## Optional local RomM 5.5 server

Already seeded? See [restart and reset](#restart-and-reset). To check containers
and the loopback HTTPS heartbeat without starting services or sending credentials,
run `python3 dev/setup.py ready` (add `--podman` for rootless Podman).
For authenticated reads after account setup, run
`PYTHONPATH=src .venv/bin/python3 dev/setup.py check`.

Use the [host Python environment](../CONTRIBUTING.md#host-python), OpenSSL and
a free loopback port 8443. As your desktop user, choose one engine for the
`rommfolio-dev` project and use it throughout:

- **Docker Compose v2:** check daemon access with `docker info` and `docker compose version`.
- **Rootless Podman:** check `podman-compose version` and confirm
  `podman info --format '{{.Host.Security.Rootless}}'` prints `true`. Configure
  subordinate UID/GID ranges and container DNS (Debian Netavark needs
  `aardvark-dns` and `nftables`). Replace `docker compose` with `podman-compose`
  and add `--podman` to seed and verify commands.

```sh
. .venv/bin/activate
export PYTHONPATH="$PWD/src"  # Host tools import the checkout
cd dev
python3 setup.py init
docker compose up -d
docker compose ps         # Repeat until db and romm are both healthy
python3 setup.py account
python3 setup.py check
```

Only `https://127.0.0.1:8443` is published. The tracked `.env.example` lists
variable names only. `setup.py init` generates the values locally.
Keep `.env`, resolved Compose output and `.local/` private.
The latter holds TLS keys, the `rommfolio-test`
admin password and a token with `platforms.read` and `roms.read`. Trust the
test certificate only within test processes, never system-wide.

### Mock library

After account setup, seed **once** from `dev/`. Skip the generator if
you retained the complete mock library:

```sh
python3 mock_library.py             # Fills missing fixtures without rewriting unchanged files
python3 seed-library.py .mock-library  # Add --podman for podman-compose
python3 setup.py baseline             # Record IDs, names and playable media hashes
```

The ignored `.mock-library/` survives resets. Of 23 entries, only **Dot East**
and **Dot West** are playable (NES, D-pad, no battery saves). Seeding enables
additional media types and scans the local gamelist for **Dot East**.

From `dev/`, run [`python3 setup.py verify --live`](#restart-and-reset), then
`docker compose stop` and repeat verification to check restart and cleanup.
For Podman, use `--podman` on both verification runs and `podman-compose stop`.

### Custom library

For a custom **non-private** seed on a fresh disposable server, run
`python3 seed-library.py /path/to/seed` instead of the mock commands.
Use regular files, not links or client downloads:

- `roms/<platform>/<filename>` for single files, or `roms/<platform>/<game>/`
  for sets. Keep CUE/BIN and M3U references relative within each set.
- In a game folder, put alternate artwork at the top level, screenshots in
  `screenshots/` and manuals in `manuals/`. For a cover, use
  `covers/<platform>/<filename or game>.png` (keep the single file’s extension).

Aim for 15–25 entries across at least three platforms. Seeding copies and
checks files without external providers. Reruns skip matches, reject conflicts
and fill missing covers. Removing inputs doesn't remove server copies.

## Private development library

Use the [local server prerequisites](#optional-local-romm-55-server).
Stop the mock server first: both projects use loopback port 8443.
Keep the originals outside the checkout. Bind-mount a dedicated host folder
**read-only** over an empty directory (not a symlink). For example, on Linux:

```sh
mkdir -p dev/.private-library
sudo mount -o bind,ro /path/to/inputs "$PWD/dev/.private-library"
findmnt --mountpoint dev/.private-library --output TARGET,VFS-OPTIONS
```

Confirm the exact mount point shows `ro` before seeding. Repeat after a
reboot if the mount isn't persistent. The input folder must contain:

- `roms/<system>/<file>` or `roms/<system>/<set>/` with relative disc references.
- `gamelists/<system>/gamelist.xml` with one relative launch path per game,
  including the playlist inside a multi-disc set.
- `downloaded_media/<system>/<type>/<launcher stem>.<extension>`, e.g.
  `downloaded_media/psx/covers/Example.png` for `./Example/Example.m3u`.
  The [nested ES-DE layout](../docs/usage.md#es-de-gamelists) also works, e.g.
  `downloaded_media/psx/covers/Example/Example.png`. Supply only one file
  per launcher and media type across both layouts.

Use regular files, not symlinks. Keep private inputs, logs and raw captures out
of Git. Check free space on the container engine's storage filesystem, not
just the checkout. Seeding stages the full input in the server volume before
comparing it with existing files, even on a retry.

From the checkout root:

```sh
. .venv/bin/activate
export PYTHONPATH="$PWD/src"
python3 dev/private.py up
python3 dev/setup.py flatpak --private
# After closing the client, with native ES-DE and an emulator set up as below:
python3 dev/setup.py es-de-flatpak --private
python3 dev/private.py stop
```

Add `--podman` to each `private.py` command for rootless Podman. First `up`
creates `rommfolio-private`, imports games and matching media using only local
gamelist metadata, then verifies manifests, titles, descriptions and media.
Later runs resume without reseeding. Credentials and isolated client homes
live under `dev/.private/.local/`. The project’s Compose secrets are in
`dev/.private/.env`. Keep the entire `dev/.private/` directory private.

For a server-only check, omit both client commands. Run `up`, `stop`,
`up`, then `stop` to verify authenticated reads across a restart.

To rebuild from changed inputs, quit both clients and run
`python3 dev/private.py reset`, then `python3 dev/private.py up`. Reset deletes
the private server volumes (including server edits) and token only after
moving the old client, downloads and frontend home to
`dev/.private/reset-*/flatpak/` to preserve saves. Never reuse the old
inventory against the fresh database.
The mounted inputs and mock project stay untouched.

### Publication screenshots

Keep the [private library](#private-development-library) mounted read-only.
The capture command reads ES-DE gamelists and matching media, including
nested paths. The `roms/` tree supplies file names and sizes, including all
members of multi-disc sets. Captures use the checkout UI with a
temporary catalogue and simulated installations. No running server, seeding,
ROM copies or changes to client data are needed. Use trusted inputs only:
SDK image decoding is unsandboxed.

Save the lineup once in `dev/.private/screenshots.toml`. Replace these examples
with exact `system/gamelist name` pairs. Each name must be unique in its system.
The library can contain any number of other titles.

```toml
grid = [
  "nes/One", "nes/Two", "nes/Three", "nes/Four",
  "psx/Five", "psx/Six", "psx/Seven", "psx/Eight",
  "sms/Nine", "sms/Ten", "sms/Eleven", "gba/Showcase",
]
installed = ["gba/Showcase"]
details = "gba/Showcase"  # Only needed for details captures

[platforms]
nes = "NES"
psx = "PS1"
sms = "Master System"
gba = "GBA"
```

- **Grid:** Choose twelve distinct games. `installed` applies to all views.
  Prefer clean regional covers with consistent branding and no overlays.
- **Details:** Pick a game with a cover, gameplay screenshot and description.
  It needn’t be in the grid. Prefer a freely licensed title for the **Download**
  action. Check rights for each image and the description separately from the
  code license. Include required [credits](../docs/credits.md).
- **List:** All Games shows platform and ROM size. Added is offscreen;
  ES-DE supplies neither RomM addition dates nor HLTB times.
- **Icons:** The runner checks the isolated private Flatpak’s RomM icon cache.
  If the RomM slug differs from the system folder, add a `[slugs]` table
  mapping the system to that slug. For uncached icons, put one matching
  RomM SVG, ICO or PNG per system in `dev/.private/platform-icons/` (e.g. `nes.svg`).
  Missing icons stop the capture instead of substituting covers.

With the [SDK test prerequisites](../CONTRIBUTING.md#automated-tests), run
from the checkout root:

```sh
python3 tests/run_wayland.py --screenshots          # grid and list
python3 tests/run_wayland.py --screenshots list     # list only
python3 tests/run_wayland.py --screenshots details  # details only
```

Each requested view produces a README and an AppStream PNG at 2× in a new
`dev/.private/screenshots-*/` folder. The light grid sorts **All Games** by
platform. Details and list use dark mode. The list keeps both panels open,
search empty and titles ascending.

Review each image and its metadata for private details, clipping, incorrect
icons and licensing. Copy only approved PNGs to [the image folder](../.github/images/).
Keep the README images stacked at full width. Use the `appstream-*`
files for MetaInfo and check captions and printed pixel dimensions.

### GitHub social preview

After updating the reviewed `.github/images/grid.png`, regenerate
[`social.png`](../.github/images/social.png) from the checkout root.
This uses the GNOME SDK without a display or private library:

```sh
flatpak run --command=python3 --filesystem="$PWD:ro" --filesystem="$PWD/.github/images" \
  org.gnome.Sdk//51 "$PWD/dev/social.py"
```

Check the sidebar button and game counter at actual size before uploading
the 1280 × 640 PNG under **Settings → Social preview** on GitHub.

## Isolated Flatpak client

From `dev/`, run `python3 setup.py flatpak` instead of the normal app shortcut.
Use the [installed Flatpak](../CONTRIBUTING.md#build-install-and-run), rebuilding if stale.
Look for **Rommfolio — Test**. Keep settings, inventory, history, cache,
window state and the `roms/`, `media/` and `gamelists/` folders under
`.local/flatpak/`. Never use client downloads as server inputs.
See [regression checks](../docs/regression-checks.md#live-romm-55-server).

To check authenticated reads with the installed package instead of host
Python, use a temporary workspace without opening the window:

```sh
flatpak run --command=python3 --filesystem="$PWD/setup.py:ro" \
  --filesystem="$PWD/.local/tls/server.crt:ro" --filesystem="$PWD/.local/token:ro" \
  io.github.rommfolio.rommfolio "$PWD/setup.py" check
```

For external native ES-DE, put `es-de` on PATH, install Dot East and Dot West
in the test client, quit it and run `python3 setup.py es-de-flatpak`.
This launches ES-DE with `.local/flatpak/frontend/` as its home, linked to
the test ROMs, gamelists and media. Keep ES-DE's default paths. Configure
a native NES emulator there once; it must honor the isolated HOME and XDG
directories. Don't launch an existing emulator session or use regular settings.

## Restart and reset

For the seeded mock project, use the original engine. Add `--podman` for Podman.

```sh
. .venv/bin/activate
export PYTHONPATH="$PWD/src"
python3 dev/setup.py verify
```

Append `--live` to run lifecycle tests between baseline comparisons. These
opt-in tests use temporary clients to upload, change and delete a uniquely
named mock entry and rescan the disposable library. Ordinary pytest skips them.

Verification checks this checkout’s containers,
image digests, volumes and loopback binding before starting stopped services.
It waits up to three minutes per service, checks trusted HTTPS, RomM 5.5.2,
test login and the saved 23-game baseline, then stops only what it started.
On failure inspect `docker compose ps -a` and `docker compose logs --tail 50`
in `dev/` (keep logs private). Don't rerun setup or seeding to fix a mismatch.

For manual sessions or custom inputs, from `dev/` use `docker compose start`,
wait for both services to be healthy and run `python3 setup.py check`. Reopen
the [test client](#isolated-flatpak-client) as needed. Quit it, then use
`docker compose stop`, **not down**. Keep the containers, volumes, credentials,
certificate, baseline, client tree and seed inputs between sessions.

### Reset only an incompatible test inventory

Quit the test client and ES-DE. From `dev/`, run
 `backup=$(mktemp -d .local/reset.XXXXXXXX) && mv .local/flatpak "$backup/"`.
This preserves downloads, records and frontend settings in the backup.
Run `python3 setup.py flatpak` for an empty client. Leave the server intact.

### Version change or previously removed containers

Back up the stopped project first. Check that all three original named volumes (database, server,
cache), credentials and TLS files are present. Review release compatibility;
startup can upgrade the database. Only then use `docker compose up -d` from
`dev/` to apply the pinned images, wait for health and verify before reuse.
Never substitute empty volumes or record a new baseline for an upgrade.

### Clean reset

Only for first-run testing, recovery or incompatible data.
A fresh database can reuse IDs at the same URL. Close the test client and
frontend. From `dev/`, archive the client tree (including downloads, inventory
and frontend settings), the baseline and old token **before** deleting
volumes. Stop on any error. Never reconnect archived inventories to the new
database. The volume deletion loses server accounts, tokens, ROM copies,
resources, assets, config and cache, not `.env`, TLS keys, password,
`.mock-library/` or original inputs.

```sh
(
    set -e
    backup=$(mktemp -d .local/reset.XXXXXXXX)
    for item in .local/flatpak .local/baseline.json .local/token; do
        if test -e "$item"; then mv "$item" "$backup/"; fi
    done
    docker compose down -v
)
```

Repeat startup, `python3 setup.py account` and `python3 setup.py check` as
for first use, then seed from the retained inputs and record a new baseline.
