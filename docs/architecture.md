# Rommfolio architecture

Rommfolio uses one RomM connection, one server cache and one selected ROM
library. Browsing can start from a cached snapshot. Managing local files
depends on the inventory, not on the availability of that snapshot.

## Components and data flow

Paths are relative to [src/rommfolio/](../src/rommfolio/).

| Component | Responsibility |
| --- | --- |
| [application.py](../src/rommfolio/application.py) | Launch GTK or apply pending ES-DE updates without starting GTK. |
| [ui/](../src/rommfolio/ui/) | Present views, coordinate background work and handle user input. |
| [romm/](../src/rommfolio/romm/) | Talk to RomM, synchronize the catalogue and cache artwork. |
| [library/](../src/rommfolio/library/) | Verify and manage files, maintain inventory, recover interrupted work and publish frontend updates. |
| [config.py](../src/rommfolio/config.py) | Read and persist application preferences. |

- **Browsing:** RomM → catalogue snapshot → filtered and sorted SQLite results → GTK grid or list.
- **Installation:** Live manifest → staged and verified files → publication → inventory commit → media and ES-DE updates.

## Authority and invariants

- RomM supplies IDs, metadata and file manifests. Join records by ROM ID;
  never infer an ID change from a title or path.
- Only installation or verified import establishes local management. Neither
  a matching filename and size nor a transfer history entry proves ownership.
- The inventory tracks managed ROMs and downloaded media separately. Compare
  files with trusted fingerprints; report changes rather than adopting or
  repairing them.
- Never overwrite unknown files. Preserve saves, unrelated files and unrelated
  XML entries. Remove only tracked empty directories.
- The server cache is disposable. Clearing it must not change local ownership,
  recovery journals or history.

## Persistent storage

Each XDG directory uses a `rommfolio/` subdirectory.

| Store | Contents |
| --- | --- |
| Selected ROM folder | Managed ROMs alongside potentially unrelated files and saves. |
| Selected media folder | Downloaded assets. Their claims, SHA-256 fingerprints and journals live in the inventory. |
| XDG data: `inventory.sqlite3` | Selected absolute root and generation; installations by **ROM ID**, local display fields, member paths, sizes, trusted digests, created directories, reservations, pending ES-DE updates and recovery journals. |
| Transfer history in the inventory database | Activity only, never proof of installation. Retained independently of library selection and cache clearing. |
| XDG config: `config.json`, `platform-folders.json` | Connection, preferences, platform visibility and folder mappings. Independent of root selection. |
| XDG state: `window.json` | Window size and maximized state, sidebar width and visibility, sort order, selected game when available and last destination (All Games, Installed Games, Downloads or RomM platform ID). |
| XDG cache: [server cache](server-cache.md) | Disposable catalogue and artwork. Never authoritative for local files. |

The inventory selects the active ROM root. The `rom_folder` preference is
only a setup suggestion. In `platform-folders.json`, `overrides` maps
filesystem slugs to single folder names shared by ROMs, media and gamelists.
The slug is the default. The inventory pins installed layouts so moves and
removals can work offline.

## Startup, synchronization and browsing

`ui/startup.py` opens the last complete [catalogue snapshot](server-cache.md)
without waiting for sync or local recovery. Show cached details and images
first; fetch visible screenshot misses online. Downloads and verification
use live manifests.

**Installed Games** joins inventory to current metadata by ID. A hidden
platform or missing snapshot means availability is unknown, not that a game
was removed. Local details and removal work offline, including from history.
Opening details never hashes or adopts files.

### Background work

`ui/tasks.py` dispatches progress and results on the GTK main loop, where
stale results are rejected. On quit, signal cancellation and keep the loop
open for active scans and transfers before closing dispatch.
`ui/platform_settings.py` serializes preference writes off GTK, validates
and merges settings and rolls back the UI on failure. Queued writes finish
without updating a closed window.

### Paging and selection

`ui/game_listing.py` coordinates requests with `GameBrowser`. Server,
catalogue, visibility or inventory changes invalidate query results.
Preserve focus, selection, filters and scroll when publishing a refresh.
When changing destinations, hide cells and discard old rows until the new
query finishes.

Grid and list share a lazy [GListModel](https://docs.gtk.org/gio/iface.ListModel.html).
`Positions` exposes the full count so the scrollbar stays stable as pages
arrive. Resize only the tail and rebind surviving cells even at equal counts.
Before paint, request the page containing the selection or estimated viewport
centre. After layout, use measured bounds to load visible pages, then their
neighbours. Retain the selected page and bind arrivals in place.

## Local operations and recovery

### Locking and durability

[library/operations.py](../src/rommfolio/library/operations.py) serializes
mutations under a shared lock. Recheck the selected root and generation
under lock so delayed work, including a confirmed preview, cannot modify a
different library. Without a selection, leave ROMs alone.

Use safe relative paths and no-follow traversal. Check folder-wide collisions
again before writing. Transactional reservations protect paths; journals
record unfinished work across filesystem changes and inventory commits.

### Connection and library changes

| Change | Server cache | Local inventory | Rescan |
| --- | --- | --- | --- |
| Replace token on same URL | Retain and sync | Retain | No |
| Change server URL | Reset | Replace installations and clear history | Yes |
| Clear server cache | Clear | Retain | No |
| Change ROM root: Scan Only | Retain | Replace installations | Yes |
| Change ROM root: Move Managed ROMs | Retain | Relocate installations and retain media claims | No |

`ui/connection.py` validates credentials with the platform list. On the same
URL, save the new token and sync with that list. Keep the last destination;
do not track account identity.

For a different URL, recover pending work and stage a live import with
default mappings. Persist the disconnect before publication so the old URL
can never be paired with new records. Reset cache, destination, visibility
and mappings. Replace installations, clear history and advance the generation
in one transaction.

Block root switches during transfers. Validate the target, recover the current
root and recheck journals. **Scan Only** stages discovery with current mappings
and atomically replaces the root, generation and installation records. Even
switching back requires fresh verification.

### Discovery and verification

[Discovery](../src/rommfolio/library/discovery.py) indexes directories once,
finds candidates using a complete catalogue or live listings and requests
individual manifests. Skip unverifiable candidates. Rehash recorded members
against same-root fingerprints and report missing, incomplete or modified
sets. An accessible empty root is valid. Commit together or leave inventory
intact on cancellation or read failure.

`ui/problems.py` reads inventory off GTK, not ROMs or history. Reject stale
results after root changes. An explicit recheck verifies one entry under
lock against trusted fingerprints. Use normal transfer and removal journals
for subsequent actions.

### Downloads and removal

Keep queued requests in memory and run one attempt at a time, including
media. Serialize history edits with attempt creation and completion. Commit
publication, recovery and removal history with inventory changes. Clearing
history leaves the queue intact.

1. Check free space at confirmation. Recheck the session, platform, library
   selection, live ROM, manifest, conflicts and space before installation.
   Keep replacement claims and fingerprints separate until verification;
   release only new claims on failure.
2. Count and hash each staged member (SHA-1 → MD5 → CRC). Local SHA-256
   alone cannot prove a server match. Optional disk verification rereads
   flushed files.
3. Sync and publish the complete set atomically without replacement.
   Cancellation cleans up only files created by the attempt. For folder
   games, list each staged directory once, check identity and compare completed
   members with their post-write size and timestamps.

For **removal**, reserve and journal paths, quarantine each file beside the
original, then verify size, digest and stable identity before unlinking.
Restore mismatches without overwriting and sync each parent change. Resume
from either name; neither means absent. Keep journals and claims on duplicate
names, ambiguity or I/O failure. Never mark partial removal complete.

### Relocation and folder mappings

**Move Managed ROMs** uses [relocation](../src/rommfolio/library/relocation.py)
to check both grants, copy only fingerprinted members and verify the complete
destination before journaled removal. Commit the root and generation with
pending ES-DE updates. After interruption, retry explicitly offline.

**Folder mapping changes** check reservations and verify every member before
journaling. Move individual files without replacement, sync both parents
and prune only recorded empty directories. Recovery requires one verified
copy per member across both locations. Remap claims and fingerprints together;
clear the journal only after durable publication.

### Media and ES-DE publication

Stream one asset at a time after installation or on request. Retry from
current file checks. Keys are ES-DE folder names or `all:` plus the query-free
RomM path. Journal staged identity and fingerprint before rename. Exchange
unchanged replacements atomically and retire an old extension only after
verified publication. Journal media moves alongside ROMs.

Match [gamelist entries](https://docs.es-de.org/install/#gamelistxml) by
normalized [launch path](../src/rommfolio/library/media.py), not title.
Write `./…` and accept equivalent absolute paths. Duplicate matches block
updates; removal deletes all matching game entries. Preserve fields outside
the [allowlist](../src/rommfolio/library/gamelists.py) and set
`nomultiscrape=true` only on new games.

Queue moves and removals with the local commit. Persist staged identity and
check for concurrent edits before atomic XML replacement. Sync the destination
before deleting source entries. Reject replaced documents on retry and
report XML failures separately.

### Crash recovery

At startup, create a missing inventory but block on incompatible schemas
rather than silently dropping pending work. [Recovery](../src/rommfolio/library/recovery.py)
resumes journaled mapping moves, downloads and removals in that order.
Media publication and removal also recover offline. No routine scans,
watchers or timestamp-based verification are needed.

After a download crash, only journaled member paths are known. Preserve
unknown files and report preserved files on refresh and during automatic
recovery before downloads, library switches and server changes.

## User configuration

**`config.json` contains the plain-text API token.** Keep the owner-only file private. Use Setup or Preferences to change settings. Dots denote nested JSON keys.

Location: `~/.var/app/io.github.rommfolio.rommfolio/config/rommfolio/config.json`.

| Key | Values and defaults |
| --- | --- |
| `connection.url` | HTTPS base URL of the RomM server. No connection until configured. |
| `connection.token` | RomM client API token without the `Bearer ` prefix. Required with the URL. |
| `hidden_platforms` | Array of integer RomM platform IDs excluded from catalogue sync. Default `[]`. Installed games remain visible. |
| `platform_sort.group` | `"flat"` (default, no grouping), `"family"`, `"category"` or `"generation"`. |
| `platform_sort.descending` | `false` (default, ascending) or `true`. |
| `games_layout` | `"grid"` (default) or `"list"`. |
| `grid_size` | Integer step from −4 to 4. Default `0` (automatic). |
| `list_covers` | `true` (default) or `false` for compact rows without artwork. |
| `button_prompts` | Controller prompts: `"automatic"` (default), `"xbox"`, `"playstation"` or `"disabled"`. |
| `screenshot_cache_bytes` | Default 512 MB. `0` disables storage. See [allowed limits](../src/rommfolio/romm/storage.py). |
| `download_all_covers` | `true` (default) caches covers during sync. `false` loads them on demand. Independent of media downloads. |
| `download_bytes_per_second` | Shared ROM and media download limit in bytes per second. Default `0` (unlimited). |
| `download_speed_unit` | Display unit: `"MB/s"` (default) or `"KB/s"`. |
| `verify_downloads` | `false` (default) or `true` to rehash staged ROM files on disk in addition to checking the download stream. |
| `history_retention_days` | Nonnegative integer, default `7`. At startup, prune older completed downloads and removals. `0` keeps them indefinitely. |
| `rom_folder` | Last selected ROM folder. Setup suggestion only; the inventory determines the active root. |
| `frontend` | `"es-de"` (default) or `"manual"`. ES-DE always uses its own media format. |
| `media_download_format` | `"all"` enables downloads with the manual frontend; otherwise off (`"none"`). Ignored with ES-DE. |
| `media_download_types` | Array of type IDs for [ES-DE](../src/rommfolio/library/media.py) or [All](../src/rommfolio/romm/media.py). Omit for all supported types; `[]` selects none. |
| `media_folder` | Absolute path. Omit or set to `null` to disable media downloads. |
| `es_de_folder` | Absolute ES-DE data path (default `~/ES-DE`). Gamelists live under `gamelists/`. In Flatpak, use the folder picker to grant access. |
| `defer_gamelists` | Off by default. When enabled, queue installs and metadata refreshes for the next ES-DE launch. |
| `startup_hook` | ES-DE data folder and script fingerprint recorded by Preferences for safe removal. Absent by default. |

### Incompatible development data

Inventories from builds that supported downloads without a ROM need a reset.
The new inventory no longer tracks standalone media or future launch paths.
Rescanning won’t restore media ownership or remove existing ES-DE entries.

**Only reset a damaged or incompatible inventory.** A reset loses folder
selection, installation and directory records, media ownership, fingerprints,
history, reservations and recovery journals. Interrupted work can no longer
recover automatically. Settings, mappings, ROMs, saves and media files remain intact.

1. If possible, run **Preferences → Retry Local Recovery** in the previous build. Quit Rommfolio.
2. Move `inventory.sqlite3` and its `-wal`, `-shm` and `-journal` sidecars, if present,
   from `~/.var/app/io.github.rommfolio.rommfolio/data/rommfolio/` to a private
   backup outside the ROM folder.
3. Restart, select the existing ROM folder and rescan. Files without verifiable
   server checksums stay unmanaged.

## Regression checks

Choose [regression checks](regression-checks.md) by subsystem and test environment.
