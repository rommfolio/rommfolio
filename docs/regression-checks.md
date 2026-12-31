# Regression checks

Choose a row by what changed. Run the focused tests first, then the relevant
scenarios below. See [automated tests](../CONTRIBUTING.md#automated-tests)
for setup and full verification.

Paths are relative to `tests/`. Use `make test ARGS="tests/gtk/test_grid.py"`
for the GNOME SDK or `make test-host ARGS="tests/library/test_relocation.py"`
for display-free host checks.

| Changed area | Focused tests or command | Additional checks |
| --- | --- | --- |
| Runner or packaging | `make check`, `make build && make smoke` | [Runner](#runner-and-packaged-application), [desktop](#wayland-desktop-smoke-test) |
| Layout, input or dialogs | `gtk/test_navigation.py`, `gtk/test_dialogs.py` | [Focus and quitting](#layout-navigation-and-dialogs), [physical input](#wayland-desktop-smoke-test) |
| Search or filters | `romm/test_game_filters.py`, `gtk/test_filters.py` | [Rapid edits and Back](#search-and-filters) |
| Grid, list or scrolling | `gtk/test_grid.py`, `gtk/test_paging.py` | [Responsiveness](#scrolling-and-responsiveness), [large catalogues](#large-synthetic-catalogues) |
| Connection or sync | `gtk/test_connection.py`, `romm/test_catalogue.py` | [Session changes](#connection-sync-and-cache), [live RomM](#live-romm-55-server) |
| Artwork or storage | `romm/test_artwork.py`, `romm/test_storage.py`, `gtk/test_images.py`, `gtk/test_detail.py` | [Cache recovery](#cache-and-artwork) |
| Downloads | `library/test_transfers.py`, `gtk/test_download_manager.py` | [Queue and cancellation](#transfers-and-cancellation) |
| Import, moves or removal | `library/test_discovery.py`, `library/test_relocation.py`, `library/test_removal.py`, `library/test_recovery.py` | [File safety](#discovery-moves-removal-and-recovery) |
| Media or gamelists | `library/test_media*.py`, `library/test_gamelists.py`, `library/test_startup_hook.py` | [Publication](#media-and-gamelists), [ES-DE](#es-de-layouts-and-publication), [startup](#deferred-es-de-startup) |
| HTTP or urllib3 | `romm/test_http_transport.py`, `romm/test_media_stream.py` | [Contention and cancellation](#http-transport) |
| Development fixtures | `test_readiness.py`, `test_seed_library.py`, `test_large_catalogue.py`, [opt-in live tests](#local-server-lifecycle) | [Client isolation](#local-client-isolation) |

Use disposable client data and libraries. For integration, use isolated RomM,
test credentials and, where applicable, an isolated ES-DE home.

Report host and SDK tests, installed Flatpak, live RomM and ES-DE results
separately. Note relevant omissions. Mock responses don't verify live
compatibility; SDK tests don't verify installed sandbox permissions.

## Runner and packaged application

For runner changes, run `python3 tests/run_wayland.py --check` without a display,
then `python3 tests/run_wayland.py -q tests/gtk/test_filters.py -k filter_pane_navigation`
to exercise input and pytest selection. See [host prerequisites](../CONTRIBUTING.md#verification-readiness).

**Installed Flatpak:** `make build && make smoke` checks an explicit folder
grant across sandbox restarts, the connection window and fullscreen geometry
without PipeWire. Verify portal persistence separately on a real desktop.

**Simulated input:** Run `make test ARGS='tests/gtk -k "controller or history_reflow"'`.

Keep the fullscreen checks. Mutter 48.7 can log a stack-position assertion
when GTK presents a transient window fullscreen, even without Rommfolio
or simulated input.

## Desktop, accessibility and input

### Wayland desktop smoke test

Use a clean desktop account and a physical controller. Close the app and force
Wayland to rule out X11 fallback:

```sh
flatpak run --env=GDK_BACKEND=wayland io.github.rommfolio.rommfolio
```

- **Display:** At 100% and higher scaling, check readability and reachability.
  Open a screenshot fullscreen, check its proportions and press Escape to return.
- **Folder access:** Choose a disposable library through the portal. Import a
  verified match and download another game. Check the written files on the host,
  then restart and rescan without reselecting the folder. Both should stay installed.
- **Accessibility (optional):** With Orca running, press Ctrl+F, move to a game and open
  Preferences. Listen for the search field, game title and focused control.
  Try entering a search with the GNOME on-screen keyboard.
- **Controller:** Move focus, open a game and go back. Each press should trigger
  one action. Scroll the selected game fully offscreen with the right stick.
  Check that D-pad or left-stick Down reveals the top-left visible game and Up
  the bottom-right, even when barely visible. Check for drift, fine control at light tilt and
  horizontal scrolling in List View. Release the stick and check that scrolling
  stops immediately. In both layouts, use LT/RT to select the first/last
  visible game, even if clipped. Check that it scrolls fully into view, then
  pull again to page. Check [header prompts](usage.md#button-prompts)
  when switching controllers and returning to the keyboard or mouse.

### Layout, navigation and dialogs

**Manual — desktop:** Include first-run setup and active recovery dialogs.

- Check light/dark modes at 420×480, 800×740, 1200×800 and fullscreen 1440×900. Hidden pages must not constrain size. Restore normal size after maximized relaunch; quitting a fullscreen screenshot must not persist fullscreen.
- Test [keyboard and controller](usage.md#navigation-and-controls) with the sidebar expanded and collapsed. Check Tab in both directions separately from directional input. Distinguish selection, hover and focus. Moving focus or restoring settings must not activate, save, query or move files.
- Check [accessibility](https://developer.gnome.org/hig/guidelines/accessibility.html) with keyboard-only navigation, visible focus, high contrast, large text and AT-SPI names and announcements.
- Test narrow windows and large text in Setup and Preferences, including unchecked rows. Reset previews the default, Escape restores the saved name, Apply or Enter commits. Applying the default clears the override.
- Back closes the topmost dialog and restores focus. Default download actions to Close and destructive confirmations to Cancel.
- During a scan or download, confirm quitting before closing dialogs or canceling workers. Default to continuing. Canceling quit must preserve the operation and focus. Test repeated close requests and completion while the prompt is open.

## Browsing

### Search and filters

**Manual — grid and list:**

- Toggle Installed, reverse the sort and switch platforms. Search down to a few
  games, then none, and clear. Check counts across pages, focus, badges and
  recovery actions. Rapid edits must not show stale results; invalid playtime
  ranges must retain the last valid results.
- Select a game several pages down, toggle Filters, open details, resize and
  go Back. Check the pane, filters, page, focus, selection and scroll position.
  Repeat from a download action. Switching destinations closes the pane but
  retains shared filters. Individual platforms ignore the Platform filter;
  installed-only views preserve the optional Installed setting.
- Hide list covers. Expect compact rows, badges and warnings without list
  artwork requests.

### Scrolling and responsiveness

**Manual — large catalogue:** Use [synthetic listings](#large-synthetic-catalogues). Compare absolute
positions in grid and list. Open cached details and go Back during sync;
input should remain responsive.

- In both views, drag the thumb in steps, jump repeatedly between the middle
  and end in short bursts, then scroll continuously in both directions by
  wheel and touchpad. Check for [list stalls](benchmarks.md#list-seeks)
  both during fast reads and while waiting for data.
- Check mixed cover shapes, missing artwork and long titles with large
  text and high contrast. Keep captions aligned and distinguish selection
  from hover and keyboard focus, including after Back.
- Test narrow and wide windows, both grid size limits and the alphabet
  rail shown and hidden. Hovering or dragging the scrollbar must not
  shift the track, rail or columns. Ignore activation until a letter-jump
  target loads. Check momentum after letter jumps.
- Direct seeks must skip intervening batches. At fixed layout and count,
  loading titles, statuses or covers must not resize the thumb or move
  stationary content by more than 2 px. Check that memory levels off
  over two full traversals and recycled cells never show stale artwork.
- Preserve selection and focus through eviction, resizing and grid/list
  switches. Check keyboard and controller navigation across unloaded
  rows. Never activate a placeholder or override newer input on delivery.
- For [timings](benchmarks.md#performance-targets), isolate cached startup
  from sync and recovery. Measure through the first populated paint and
  check for unexpected HTTP or ROM directory access. [Artwork logs](benchmarks.md#artwork-timing-diagnostics)
  alone don't measure paint.

## Connection, sync and cache

**Automated — session failures:** Cancel or fail a credential save and verify
the session survives. Interrupt a server switch and restart offline. Never
show new records under the old URL or accept late results from the old session.

**Manual — isolated RomM:**

- Try an equivalent URL, then rotate tokens with broader and narrower access.
  Neither should prompt for a server change. Verify sync without a rescan,
  retained installations, destination and cover reuse. Interrupt a listing
  and restart offline: expect the last complete snapshot.
- Change servers. Expect confirmation, a server data reset and a rescan.
- Restore the last destination by ID before sync, even after reordering platforms or closing from another view. Fall back to **All Games** on platform removal or URL change.
- Toggle server `rom_count` through zero. Platform controls follow the server count, not synced rows. Keep visibility, mappings and installed games.
- Change platform visibility during [catalogue sync](server-cache.md). Late responses must not undo the change. Exclude stale listings until refreshed. Keep folder mappings independent of visibility.
- Rescan hidden platforms without adding scan results to the catalogue. Check installed games offline and after a platform disappears and returns. If removing the last installation removes the selected sidebar row, fall back to **Installed Games**.
- Sync must not interrupt browsing. Keep server file changes available for review until acknowledged.

### Cache and artwork

**Automated — fault injection:**

- Interrupt publication, simulate a crash and delete cache files. Check last complete snapshot, managed files, offline local-only games and current metadata for matching IDs.
- Corrupt an image: offline miss, one unconditional online replacement. Share requests across views; cancel only after the last subscriber leaves. Retry after cancellation or connectivity failure. [Timing logs](benchmarks.md#artwork-timing-diagnostics) must be opt-in and omit URLs and credentials.
- Load a multi-frame ICO with embedded RGB PNGs. Verify the largest frame displays.
- Touch the oldest screenshot, restart and exceed a small budget. Check eviction to ≤90%, then lower the limit. Delete an image and corrupt or remove the index. Verify surviving hits, accounting and eviction.
- Simulate low cache space: warning, screenshot purge, paused artwork and readable catalogue and covers. Restore space and retry. Clear categories and the full cache with late workers. Verify counts, unrelated files and local management.

**Manual — disposable cache:** For [request counts](benchmarks.md#cache-request-counts),
log catalogue, icon, small-cover and screenshot GETs separately, including
conditional requests.

- Verify the [sync contract](server-cache.md#sync-contract-romm-55) in both cover modes. With bulk off, scroll and filter rapidly: fetch only visible misses, never listings. Check recycled cells, offline reuse and gap filling when bulk resumes.
- Page beyond the gallery strip, open the viewer and restart offline. Revisit online with storage off: expect fresh requests, no disk growth or installed media access.

## Downloads and local library

### Transfers and cancellation

**Manual — isolated RomM:**

- Start a download, go Back and queue more. Select Queued or Downloading…
  to reveal the matching row. Open it for progress and results. Expect
  determinate progress for known totals and cancellation across destinations.
- Cancel a queued game; the active one continues. Open its cancellation
  prompt. Expect Keep Downloading by default and dismissal on completion.
- Cancel during media. The installation and completed assets should survive.
  Retry via Preferences → Download Missing Media.
- Clear history during a transfer. Verify installations and active work
  survive. Check recovery and Library Problems offline.

**Automated — races:** Deliver late progress or fail a details refresh after
commit. The result must stay successful. Switch libraries during recovery
and check that stale results are ignored.

### Discovery, moves, removal and recovery

**Automated — fault injection:** Check reserved paths and their ancestors
and descendants, including missing files. Change the library during recovery;
stale work must not write to the new destination. Interrupt a move and make
the published copy unreadable. Originals, claims, fingerprints, journal and
warnings must survive for retry.

**Manual — disposable library:**

1. [Rescan](usage.md#rescan-after-external-changes) a complete verified match,
   an incomplete set and a checksum mismatch. Only the match should become
   installed. Cancel a second scan; previous records and files must survive.
2. Put a save and an unrelated file beside a managed multi-file game. Choose
   **Move Managed ROMs**, reopen offline and compare hashes. Only unchanged
   managed ROMs should move, exactly once. Only empty directories may disappear.
3. Repeat separately with an edited ROM and a destination conflict. The edited
   file must stay put and the conflict must block the move without overwriting.
4. Review **Remove Local Files…**, cancel, then confirm offline. Check that
   only unchanged managed files and matching gamelist entries disappear.
   Saves, edits, unrelated files and XML entries must survive. Only completed
   removals should enter history.

**Scan results:** If a previously recorded platform disappears from RomM,
an unmapped matching folder should appear only in scan results with its
platform name. Ignore unrelated folders. Neither should change files or
records, add a sidebar entry or create a Library Problem.

## Media and ES-DE

### Media and gamelists

**Manual — disposable roots:**

- In **ES-DE** mode, install games with full and absent media in separate empty ROM and media roots. Compare all 11 ES-DE folders with server bytes. Only the first screenshot should install. No assets means no requests or files.
- In **All**, reorder screenshots before retrying a failure. Keep completed numbers, fetch only missing variants and preserve ES-DE files. Separate duplicate titles by ID. Exclude captures, saves and states.
- Check that startup, cache refresh, cache clearing and ROM rescans never regenerate gamelists. Duplicate launch paths should block an update; removal should delete all matching games but no folders or unrelated entries.

**Fault injection and benchmarks:**

- Interrupt a media refresh during publication and restart offline. Check that edited files and unrelated directories survive moves and removal, and that missing media retries leave completed assets alone.
- For media claim timings, seed 10k/50k/100k synthetic owned paths per format. Probe new, same-owner, changed-extension and move destinations, including missing files. Measure SQLite claim checks separately from hashing, filesystem operations and network transfers.

### ES-DE layouts and publication

**Manual — isolated frontend:** Check the [ES-DE guide](https://gitlab.com/es-de/emulationstation-de/-/blob/master/USERGUIDE.md),
[gamelist parser](https://gitlab.com/es-de/emulationstation-de/-/blob/v3.5.0/es-app/src/GamelistFileParser.cpp)
and [metadata defaults](https://gitlab.com/es-de/emulationstation-de/-/blob/v3.5.0/es-app/src/MetaData.cpp)
against the target version.
Use explicit paths for custom layouts, not emulator configuration.

For basic launch and history checks, use the [generated fixtures](#local-server-lifecycle).
The full layout check below needs a playable single file and multi-disc set
with artwork. Supply your own via the [isolated ES-DE import](../dev/README.md#private-development-library);
the mock disc files are not playable.

Use a platform whose canonical and filesystem slugs differ. Switching
frontends should retain the RomM folder default. Configure isolated ES-DE
to launch both the default and override (e.g. `psx` and `playstation`) with
the same emulator. Enable gamelists and media. Quit ES-DE before installs
and moves.

1. Override the folder. Install the single file and multi-disc set.
   Without scraping, check each game's title and artwork, not just its parent folder. For `Set/Launch.m3u`, expect
   `covers/Set/Launch.png` for a PNG cover.
2. Favorite and launch both games, including the playlist. Exit normally.
   Quit ES-DE and record paths, `favorite`, `playcount`, `playtime` and
   `lastplayed`. Restart and verify artwork and state.
3. Reset the override, then reapply it. After **each** move, reopen Rommfolio,
   compare ROM and media hashes and check that entries moved exactly once
   with state intact. Relaunch and restart: counts advance once and history updates.
4. Refresh gamelists, move the platform and remove one game offline. After
   each step check the surviving game's state and unrelated entries. Relaunch
   and check artwork.

Repeat [media checks](#media-and-gamelists) with default and independent
custom roots, three Flatpak grants and after restart. Include nested and
matching-directory CUE/M3U games and a directly launched directory. Check
bulk scraper exclusions, single-game scraping and that ROMs, media and
matching entries move together.

**Fault injection:** Interrupt before each XML rename and before acknowledgement. Reopen the inventory and apply pending work offline. Verify unchanged documents recover without duplicates and replacing either document prevents source deletion.

### Deferred ES-DE startup

ES-DE 3.5.0 waits for [startup scripts](https://docs.es-de.org/install/#custom-event-scripts) before [loading systems](https://gitlab.com/es-de/emulationstation-de/-/blob/v3.5.0/es-app/src/main.cpp). A second instance can overwrite the merge on exit.

[Setup](usage.md#deferred-updates) installs and fingerprints `scripts/startup/50-rommfolio` in the ES-DE data folder. Never replace an existing file, remove a modified script or change ES-DE settings. The Flatpak launcher runs `--apply-pending-gamelists` offline with a 10 s helper deadline and an outer launcher timeout.

- Install and refresh with ES-DE open. XML should change only on next startup. Verify titles, descriptions, players, favorites and history without scraping.
- Repeat with scripts disabled and a busy library. Close ES-DE and retry offline via **Preferences → Frontend → Apply Pending Updates…** (no startup deadline). After root or mapping changes, **Refresh Gamelists** online to replace stale updates.

## Live RomM 5.5 server

**Manual — [isolated server](../dev/README.md#optional-local-romm-55-server):**
Use a separate [test token](usage.md#creating-an-api-token) for revocation, not
the one saved by `dev/setup.py`. The 23-entry mock library covers transfers
but not multi-page sync. For paging without a larger live library, use the
[synthetic catalogue](#large-synthetic-catalogues) and report it separately.

- **Authentication:** Sign in, restart with saved credentials and reject a
  revoked token. Repeat the [session changes](#connection-sync-and-cache).
- **Catalogue:** Compare first sync, warm startup and manual refresh across
  multiple pages. Check visible IDs, hidden games, filters, status resets,
  HLTB values and compressed sizes. Warm browsing must not wait for sync.
- **Artwork:** Test changed icon and cover URLs, conditional requests and
  retries. Open details and screenshots. Cached browsing should request
  only visible artwork misses.
- **Transfers:** Compare single- and multi-file paths, sizes and checksums
  with live manifests. Interrupt and retry; expect no partial install.
  [Rescan](#discovery-moves-removal-and-recovery) against live data.
- **Server changes:** Hide and restore an installation; local management
  must remain available. Only member changes, not metadata edits, should
  trigger a file-change notice. Dismiss it and restart. Expect no repeat
  notice or local edits.
- **Offline:** Disconnect during metadata sync and again during artwork sync.
  Restart with the last committed snapshot. Verify offline search, manual
  refresh on reconnect and local management after clearing the cache.

### Local server lifecycle

**Opt-in automation:** Follow [restart and reset](../dev/README.md#restart-and-reset).
Run `python3 dev/setup.py verify --live` before and after stopping the seeded
project without reseeding. Expect the same IDs, names and media bytes, and
only loopback port 8443 published. The live tests mutate the disposable library.

**Manual — seeded fixtures and isolated ES-DE:**

- Install **Mock Set** and **Mock Single**. Check the M3U and CUE launch paths.
  ES-DE should get the cover, first screenshot and manual for **Mock Set**;
  All should also get the other screenshot and alternate artwork. Compare
  bytes with RomM. **Mock Single** should have no media.
- Install **Dot East** and **Dot West**. Expect all 11 ES-DE media folders
  for the former and only a cover for the latter. Launch each in isolated
  ES-DE with an NES emulator using the retained frontend home. Repeat
  after restart without reinstalling. Check the title, move the square in all four
  directions, exit and verify play count and playtime for each entry.

**First run or reset only:** Use disposable volumes on each
engine separately. Check the wizard, empty catalogue, successful seed
from retained inputs and no duplicates on a second seed.

### Local client isolation

Launch the [isolated Flatpak client](../dev/README.md#isolated-flatpak-client)
with a separate disposable instance already registered on the session bus.
Expect a new **Rommfolio — Test** window. Change a preference, resize and
download a game. Restart the test client. Verify settings, window state,
download history, ROMs, media and gamelists persist under
`dev/.local/flatpak/` without changing the other instance or server library.

## Synthetic catalogues and HTTP transport

### Large synthetic catalogues

From the checkout root, use `from dev.large_catalogue import rows` and
iterate `rows(range(1, count + 1))` for local listings. For the same rows
over loopback, run `python3 dev/large_catalogue.py 100000`. It prints an
HTTP URL (optional `--port`); stop with Ctrl+C. No RomM, ROM files or
prebuilt artwork. Only the browsing subset of the API is simulated.

- Run `make test-host ARGS="tests/test_large_catalogue.py"` to compare pages, ID lookups,
  details, manifests and artwork with local rows and check a multi-page sync.
- For the real HTTPS client, run `python3 dev/setup.py init` once for the
  certificate, then start the generator with `--tls`. In a separate host Python
  test process set `SSL_CERT_FILE` to the absolute path of
  `dev/.local/tls/server.crt` and use `RommClient(printed_url, "synthetic")`.
  Use a disposable HOME and XDG directories, never real credentials.
  Call `sync_catalogue(client, download_all_covers=False)` twice and check
  the count and warnings. Keep bulk artwork and metadata timings separate.

### HTTP transport

**Automated — no RomM:** Run the transport and streaming tests in the table.
On transport or urllib3 changes, compare host Python and the installed
GNOME 51 Flatpak.

- **Pool behavior:** Recheck private urllib3 hooks for timing, stale sockets
  and cancellation. Pool waits, connection attempts and read inactivity
  each have a 12 s limit. Cancellable waits poll every 100 ms; socket I/O
  checks cancellation on return or timeout. Only bounded GETs retry a stale
  connection, once. Verify visible covers can claim pending bulk jobs
  without duplicate requests.

**Integration — loopback and isolated RomM:**

- **Contention:** Overlap catalogue reads and bulk artwork with visible
  covers and a download on loopback TLS. Check connection reuse, queue
  delays and stream throughput against an idle client.
- **Live RomM:** Use the [isolated server and mock library](../dev/README.md#optional-local-romm-55-server)
  and temporary client directories. Require certificate rejection before
  setting `SSL_CERT_FILE` to the test certificate. A platform-only token
  must list platforms but receive HTTP 403 for games; verify the normal
  client still reads games.
  Start two `Mock 1.nes` streams on one client. Hold both at first progress,
  read a catalogue page, then cancel one and release both. Require
  `DownloadCancelled` before EOF, exact bytes on the other stream and a
  successful follow-up request. Repeat beyond pool capacity to catch
  leaked slots.
