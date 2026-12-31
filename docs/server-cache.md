# Server cache

## Invariants

- One server, one disposable cache. Never reuse it without a saved server URL
  or store credentials or token hashes in the cache or logs.
- Join the catalogue to [local inventory](architecture.md) only by RomM ID.
  Never infer an ID change or use cached metadata to establish file ownership.
- Keep the last complete catalogue readable until its replacement is published.
- Clearing the cache never changes installations, fingerprints, media ownership,
  recovery journals or history. A [server switch](usage.md#changing-credentials-or-servers)
  resets server-specific records separately. ROMs and saves stay in place.

## Storage and ownership

Under `$XDG_CACHE_HOME/rommfolio/` (default `~/.cache/rommfolio/`):

- [`catalogues/library.sqlite3`](../src/rommfolio/romm/catalogue.py) stores
  current and retained listings, search and filter fields, summaries, screenshot
  paths, user status, durations, file comparisons and sync state.
- `artwork/` stores platform icons, small covers, HTTP validators and compressed
  gallery screenshots. These are separate from installed media.

The cache excludes ROMs, raw provider and detail responses, result pages and
separate sort tables.

## Invalidation and retention

| Event | Catalogue | Artwork | Local inventory |
| --- | --- | --- | --- |
| Warm startup | Sync against previous snapshot | Reuse and fill gaps | Preserve |
| Replace token on same server | Sync with new permissions | Reuse and fill gaps | Preserve; no rescan |
| Change server URL | Reset | Reset | Reset and rescan |
| Platform hidden or absent | Retain rows outside current results | Retain references and files | Preserve |
| Refresh Metadata | Sync with providers | Recheck icons; fill bulk cover gaps | Preserve |
| Refresh Covers | Preserve | Revalidate eligible covers only | Preserve |
| Clear Covers or Clear Screenshots | Preserve | Remove selected category only | Preserve |
| Clear All | Remove | Remove all cached artwork | Preserve |
| Interrupt sync before publication | Keep previous snapshot | No sync-driven pruning | Preserve |

## Sync contract (RomM 5.5)

Sync at startup, on sign-in after setup, when revealing a platform and on
**Refresh Metadata**. There is no expiry, polling or automatic retry on
reconnect. Validate a replacement token against the platform list before
saving it. Reuse that response for sync; rejection leaves the session intact.

### Request modes

| Mode | Listings and HowLongToBeat (HLTB) | Icons and small covers |
| --- | --- | --- |
| First sync or unusable snapshot | Include providers; extract or clear durations | Fill gaps |
| Warm sync, including token replacement | Lightweight listings; request providers for new, returning or pending IDs | Check changed icon references and fill gaps |
| Refresh Metadata | Include providers as on first sync | Recheck icons and fill cover gaps |
| Refresh Covers | No catalogue requests | Check current covers; only cached ones in on-demand mode |

Cover gap filling requires **Download All Game Covers** (on by default).
Neither refresh prefetches gallery screenshots. See [request counts](benchmarks.md#cache-request-counts)
and [bulk traffic](benchmarks.md#bulk-sync-traffic).

### Membership and pagination

1. Fetch all platforms, including empty and hidden ones. With none visible,
   skip listings: an empty platform filter would request the entire library.
   If any are hidden, scope requests to visible platforms, at most 100 per batch.
2. Read ascending RomM IDs without grouping, files or character indexes.
   Start at 1,000 rows. Above 16 MiB decoded, halve the page size at the same
   offset. A single oversized listing fails the sync.
3. Check totals and matching, strictly increasing ID indexes on the first and
   last pages. Each page must match its slice of the index. On drift, hidden
   games or unexpected platforms, discard the attempt and retry with explicit
   platform scopes at most twice.
4. For supplemental lookups, batch up to 500 visible IDs. Split batches on
   URL or response limits. Warn and skip an oversized individual lookup.
   Direct IDs bypass filters, so discard hidden results.

These checks detect membership drift, not every concurrent metadata edit.
See [RomM API constraints](#romm-552-api-references).

### Metadata and provider fields

- Read summaries and screenshot paths on every sync. Use `metadatum` for
  facets, release date and rating. Supplement missing choices through
  `/roms/filter-values` only during sync.
- Apply `rom_user` status, backlog and now-playing changes, including resets.
  Ignore synthetic user timestamps.
- Read `hltb_metadata.main_story` in seconds. Preserve durations by RomM ID
  on lightweight reads. Retry failed provider lookups next sync, not known
  missing values. Bounded playtime filters exclude unknown lengths.

### Publication and failure recovery

1. **Open.** Treat missing, corrupt or incompatible snapshots as cache misses.
2. **Stage.** Track every visible ID. On warm sync, compare listing and summary
   hashes separately and stage only changes. Include unchanged games in pending
   provider retries and file comparisons.
3. **Publish.** Commit catalogue changes and success time together. Remove
   missing games only on refreshed platforms. Retain listings, comparisons and
   artwork for hidden or absent platforms; show only local installations there.
   Invalidate queries, filter choices and letter indexes.
4. **Prune and sync artwork** against the published catalogue, including retained
   references when deciding which files are orphaned.

Cancellation or failure before commit leaves the previous snapshot intact.
If a new snapshot cannot be saved and no usable disk snapshot exists, warn
and use memory for the session. Artwork failure or cancellation after commit
never rolls back metadata.

## Browsing and installed-game comparisons

[Browsing](../src/rommfolio/romm/browsing.py) uses indexed SQL for pages
and letter ranges, with stable ID tie-breaks. Case-fold names, filenames and
aliases; AND words and OR alternatives separated by `|`. Never fall back to
network queries or ROM scans.

[File comparisons](../src/rommfolio/romm/changes.py) batch unresolved installed
manifests during sync. Compare platform-relative member paths, sizes and
like-for-like digests, not local ROM bytes. Timestamps, whole-game hashes and
absent digests cannot prove member changes. Retry failures next sync and
suppress acknowledged repeats.

## Artwork

### Identity and validation

| Asset under `artwork/` | Disk key | Network policy |
| --- | --- | --- |
| `platform-icons/` | SHA-256 of serialized candidate paths | Sync current platforms independently of cover mode |
| `covers/` | RomM game ID | Bulk or visible misses; explicit cover refresh |
| `screenshots/` | SHA-256 of asset path | Visible gallery and viewer misses only |

[Icon and cover validators](../src/rommfolio/romm/artwork.py) belong to an
HTTP resource, not just a disk key. A cover survives a reference change.
Reuse ETag or Last-Modified only for the same resource, ignoring `ts` for
covers. Icons require an exact candidate path match. Keep existing bytes on
304 or failure. Decode a 200 response before atomic replacement.

### Covers and shared requests

After publication, fetch visible misses in the grid, list with covers enabled,
details and history. Offline and local-only rows use cached files. Disabling
bulk downloads keeps references for [pruning](benchmarks.md#cover-cache-maintenance).
Re-enabling bulk downloads fills gaps next sync.

Share requests until the last subscriber leaves. Drop offscreen work, ignore
late results and decode off the GTK thread. Treat corrupt hits as offline
misses; online, retry without validators. Suppress confirmed missing or invalid
artwork until refresh, reference change or session end. Cancellation and
network failures must remain retryable.

### Gallery and storage limits

Deduplicate screenshot paths in server order. Leaving details cancels requests
and releases textures. **Off** clears screenshot files and index, then bypasses disk.

- [Screenshot storage](../src/rommfolio/romm/storage.py) tracks key, bytes
  and last access in `screenshots/index.sqlite3`. Hits update access times.
  Reconcile against regular files and use modification times to rebuild a
  missing, corrupt or incompatible index.
- Above the budget (default 512 MB), evict least recently used screenshots
  until image bytes occupy at most 90% of the budget. Report logical sizes including index and
  sidecars.
- If an artwork write would leave less than 64 MiB free, warn, clear cached
  screenshots and pause optional artwork growth. Recheck on subsequent
  operations. Never reclaim installed media.

## Clearing and concurrent operations

[Cache clearing](../src/rommfolio/romm/cache.py) removes only managed files
in scope. Advance the cache epoch under the publication lock so earlier
workers cannot repopulate cleared data. A full clear also invalidates the
in-memory catalogue. See [recovery checks](regression-checks.md#cache-and-artwork).

## RomM 5.5.2 API references

Paths below are relative to `/api`. These constraints explain the sync policy.

### Membership and change detection

- [`GET /roms/identifiers`](https://github.com/rommapp/romm/blob/5.5.2/backend/endpoints/roms/__init__.py#L954-L964) returns account-visible IDs without platform filters.
  For scoped membership, [listings](https://github.com/rommapp/romm/blob/5.5.2/backend/endpoints/roms/__init__.py#L633-L751) with repeated `platform_ids`,
  `group_by_meta_id=false`, `with_rom_id_index=true` and `with_char_index=false`
  return the full matching index even at `limit=1`. Omit date filters.
  Unfiltered listings and indexes can include hidden games.
- [`updated_after`](https://github.com/rommapp/romm/blob/5.5.2/backend/handler/database/roms_handler.py#L1803-L1804) tests strictly greater than a timezone-aware timestamp
  on the ROM row. It misses deletions and [user edits](https://github.com/rommapp/romm/blob/5.5.2/backend/handler/database/roms_handler.py#L2966-L3001) stored separately.
  Separate [status-filtered](https://github.com/rommapp/romm/blob/5.5.2/backend/handler/database/roms_handler.py#L1594-L1626) reads can miss a finished → incomplete transition
  between requests even with stable membership. Keep [complete lightweight
  listings](benchmarks.md#startup-listing-alternatives).
- [Cover timestamps](https://github.com/rommapp/romm/blob/5.5.2/backend/models/rom.py#L1345-L1350) track ROM updates, not image revisions.

### Field availability

- Listings have no arbitrary field selector. With `with_provider_metadata=false`,
  [summary, aliases, merged metadata and user state](https://github.com/rommapp/romm/blob/5.5.2/backend/endpoints/responses/rom.py#L360-L570) remain available.
  An unset summary is `null`; an explicitly cleared one is `""`.
- [Provider fields](https://github.com/rommapp/romm/blob/5.5.2/backend/models/rom.py#L77-L92) such as HLTB are `null` on lightweight listings even when
  populated. Only provider-inclusive responses establish a changed or cleared duration.
- With files disabled, `files: []` is not an empty manifest. Rescans request
  candidate manifests individually because batches with files can exceed 16 MiB.

### Request limits

[Pages](https://github.com/rommapp/romm/blob/5.5.2/backend/endpoints/responses/base.py#L31-L37) allow 1–1,000 rows and [explicit ID batches](https://github.com/rommapp/romm/blob/5.5.2/backend/utils/validation.py#L23-L39) up to 500 IDs.
[Bundled nginx](https://github.com/rommapp/romm/blob/5.5.2/docker/nginx/default.conf#L74-L81) enables gzip for JSON. The client's 16 MiB limit applies
after decoding, not to bytes transferred.
