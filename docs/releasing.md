# Releasing Rommfolio

Publish a standalone Flatpak on GitHub Releases. Users update Rommfolio by
installing a newer bundle. Flatpak updates the shared GNOME runtime separately.

## Versioning

Use `MAJOR.MINOR.PATCH` for the app and `vMAJOR.MINOR.PATCH` for Git tags.
Stay on `0.x` until we can commit to long-term compatibility. A `0.x` release
is a regular public release unless explicitly marked as a pre-release.

- **Patch** (e.g. `0.1.1`): compatible bug fixes, security fixes and maintenance.
- **Minor** (e.g. `0.2.0`): new features or significant improvements. Before
  1.0, reserve breaking changes for minor releases and explain their impact
  and any required user action in the release notes.
- **Major** (after 1.0): incompatible changes to settings, inventory, library
  layouts, ES-DE integration, supported RomM versions or documented commands.

Never move a published tag or replace its bundle. Ship corrections under a
new version.

## Release checklist

Record the date, architecture, runtime and SDK commits, dependency decisions
and test results as you go. Repeat the build and verification for each architecture.

### Prepare

- [ ] Complete the [dependency review](#dependency-review) before tagging.
- [ ] Match the version in `pyproject.toml`, AppStream release notes and planned
  tag (e.g. `0.1.0` and `v0.1.0`). Check the release date.
- [ ] Review the [publication screenshots](../dev/README.md#publication-screenshots) and artwork credits.
- [ ] Check public links, developer details, content rating and screenshots
  against the [MetaInfo guidelines](https://docs.flathub.org/docs/for-app-authors/metainfo-guidelines).
- [ ] Run `appstreamcli validate data/*.metainfo.xml` and
  `desktop-file-validate data/*.desktop`.
- [ ] From a clean checkout of the release revision, run `make check`,
  `make test-host` and `make verify` with the [test prerequisites](../CONTRIBUTING.md#automated-tests).
- [ ] Run [regression checks](regression-checks.md) for affected areas.

### Build a Flatpak bundle

- [ ] Follow the [Flatpak prerequisites](../CONTRIBUTING.md#prerequisites).
  Use Python 3.11+ for `tomllib` and GNU Coreutils for `sha256sum`.
- [ ] Build from a fresh export of the tested commit. The bundle includes
  source directories, so even ignored files in a checkout could ship.
  From the checkout root, run:

  ```sh
  release_dir=$(mktemp -d "$HOME/rommfolio-release.XXXXXXXX") &&
    git archive HEAD -o "$release_dir/source.tar" &&
    tar -xf "$release_dir/source.tar" -C "$release_dir" &&
    cd "$release_dir" &&
    make bundle
  ```

  This leaves you in the export directory. The build does not install,
  tag or publish the app.
- [ ] Run `(cd dist && sha256sum -c SHA256SUMS)`. Use the exact
  `Rommfolio-VERSION-ARCH.flatpak` named in that file. Each build replaces
  `SHA256SUMS`, so keep each architecture’s output separately.

### Verify the bundle

- [ ] In a clean desktop account, [install the bundle](../README.md#installation).
  Run `make smoke` without rebuilding. Test upgrades after the first release.
- [ ] Run the [desktop smoke test](regression-checks.md#wayland-desktop-smoke-test)
  and [isolated live RomM checks](regression-checks.md#live-romm-55-server).
  Check launcher startup, keyboard, controller, scrolling, portal access,
  local rechecks, removal and save preservation.
- [ ] Inspect the [installed files](#third-party-licenses-and-source-archives):
  check `bin/rommfolio`, the Python package and UI icons, desktop entry, app
  icons and AppStream metadata.
- [ ] Check Python and AppStream license declarations, compare the installed
  GPL text with `LICENSE` and verify all bundled notices.
- [ ] Match the native archives to the installed `manifest.json` source URLs
  and SHA-256 hashes. Check urllib3’s installed `Version` against the wheel pin.
- [ ] Compare `rommfolio.tar.gz` with the release revision. Expect only tracked
  `LICENSE`, `README.md`, `CONTRIBUTING.md`, `Makefile`, `pyproject.toml` and
  files under `src/`, `data/`, `docs/` and `packaging/`. Reject private paths.
  Verify that no local owner names, IDs or timestamps remain:

  ```sh
  files="$(flatpak info --user --show-location io.github.rommfolio.rommfolio)/files"
  python3 - "$files/share/rommfolio/sources/rommfolio.tar.gz" <<'PYTHON'
  import sys
  import tarfile

  with tarfile.open(sys.argv[1]) as archive:
      for entry in archive:
          if entry.uid or entry.gid or entry.uname or entry.gname or entry.mtime:
              sys.exit(f"Unexpected archive metadata: {entry.name}")
  PYTHON
  ```
- [ ] Extract the archive into a separate directory and run `make bundle`
  there to verify the source builds without replacing the test installation.

### Publish

- [ ] Tag the tested commit. Draft a GitHub release with notes, limitations
  and a link to the matching source.
- [ ] Attach only the tested bundles and `SHA256SUMS`. For multiple architectures,
  combine the verified checksum files into one.
- [ ] Confirm the tag, source link and attachments, then publish the release.

### Verify published artifacts

- [ ] Download the published assets together into an empty directory.
  Run `sha256sum -c SHA256SUMS` and compare the hashes with the local originals.
- [ ] Check the README download link, screenshots and tagged source link.

## Dependency review

### Bundled dependencies

The [Flatpak manifest](../packaging/flatpak/io.github.rommfolio.rommfolio.json)
defines the exact versions and checksums. Fixes require a new app bundle.

- Review upstream changes and advisories for every [bundled component](#third-party-licenses-and-source-archives),
  including unchanged pins. Check [OSV](https://osv.dev/) and [CVE records](https://www.cve.org/).
  Resolve applicable security issues before shipping.
- For updates, verify upstream signatures or published hashes and run
  `sha256sum FILE`. Update the URL and digest together. Review build flags,
  license changes, source availability and compatibility with [Python requirements](../pyproject.toml).
- Review [test tools](../CONTRIBUTING.md#automated-tests) and pinned
  [integration images](../dev/compose.yaml). Follow the [upgrade precautions](../dev/README.md#version-change-or-previously-removed-containers).

### GNOME runtime

Check [branch support](https://docs.flatpak.org/en/latest/available-runtimes.html#gnome)
for the Platform and SDK in the manifest. Inspect each ref (e.g. `org.gnome.Platform//51`)
with `flatpak remote-info --user flathub REF`. Update the
Platform and SDK in the release environment and record `flatpak info --user --show-commit REF`.
For an unsupported branch, update the manifest and setup instructions together.

Check runtime and SDK package revisions in `/usr/manifest.json` against
distributor advisories, including backports. Verify SQLite ≥3.37 with JSON,
libadwaita ≥1.8, Gly and GlyGtk4 2, and SDK GTK ≥4.19.4.

## Third-party licenses and source archives

Rommfolio and its app icon are [GPL-3.0-or-later](../LICENSE), without warranty.
AppStream metadata and the [controller and filter icons](credits.md) are CC0-1.0.

| Component | Purpose | License |
|---|---|---|
| [libevdev](https://www.freedesktop.org/software/libevdev/) | Linux input events | MIT |
| [libmanette](https://download.gnome.org/sources/libmanette/) | Controller mappings and events | LGPL-2.1-or-later |
| [urllib3](https://pypi.org/project/urllib3/) | HTTP connections and downloads | MIT |

Find the installed notices and source archives for Rommfolio, libevdev and libmanette:

```sh
files="$(flatpak info --show-location io.github.rommfolio.rommfolio)/files"
ls "$files/share/licenses" "$files/share/rommfolio/sources"
ls "$files"/lib/python*/site-packages/urllib3-*.dist-info/licenses/LICENSE.txt
```
