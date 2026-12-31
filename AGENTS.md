# Rommfolio

Unreleased Linux desktop app. No handheld advice unless requested.

## Server and files

- RomM IDs, metadata and manifests override local records. Never infer ID
  changes.
- One server, user and cache. No profiles, per-account caches, credential
  history or identity tracking across servers or installations.
- URL change: reset server-specific data and rescan. Same-server token change:
  validate, replace and sync. Keep cache and inventory; don't rescan or track
  account identity.
- Manage ROMs only after installation or verified import. Manage downloaded
  media and matching ES-DE entries. Keep fingerprints and media ownership, not
  acquisition history. Report changes; leave repairs to users.
- Preserve saves, unrelated files and unrelated XML entries. Remove only empty
  directories.
- Breaking changes are allowed pre-release. Prefer resetting incompatible
  development data over migrations or compatibility unless requested. Preserve
  ROMs. Explain only required manual cleanup: what, why, data loss and exact
  steps.

## Implementation

- Avoid speculative features and unnecessary abstractions.
- Prefer standard-library and GNOME facilities. Recommend maintained
  dependencies that substantially reduce complexity, maintenance or risk. Get
  user approval before adding third-party dependencies.

## Verification

- Follow [Automated tests](CONTRIBUTING.md#automated-tests). Before building
  or running tests, read `.agents/environment.md` if present.
- Run `python3 tests/run_wayland.py --check` before installing tools or working
  around missing prerequisites.
- Prefer Flatpak. Run GTK tests in the project's GNOME Flatpak SDK; verify the
  packaged app separately. Native Python is fine for quick checks and host
  tools.
- Target Wayland with X11 fallback. Use displays only for GTK tests.
- Reuse tools and isolated environments across sessions. Remove temporary
  scripts and configs. Stop services you started, including display servers.
  Preserve existing services and reusable test data.
- Use synthetic or developer-supplied data. Don't create or download games, ROMs
  or artwork unless requested. Integration tests require isolated RomM, test
  credentials and disposable client data and libraries.
- Prefer pytest. Convert unittest only during substantial rewrites or to
  simplify difficult tests or fixtures. Preserve coverage and cleanup. Focus on
  file safety and integrity. Skip redundant and cosmetic tests.
- Docs only: check edits. Otherwise run focused tests during development, then
  the full suite once after substantial changes. Rerun as needed for fixes.
- Distinguish mocked, live RomM and frontend results. Note relevant omissions.

## Documentation

- Keep docs concise and current. Avoid implementation history and unrequested
  files.
- Reusable checks: docs/regression-checks.md.
