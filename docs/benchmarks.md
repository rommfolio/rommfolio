# Rommfolio benchmarks

Benchmarks are optional. Use the [responsiveness checks](regression-checks.md#scrolling-and-responsiveness)
for routine verification. Benchmark to investigate a slowdown, compare
alternatives or substantiate a performance improvement. The results below
explain past decisions, not the performance of the current build.

## Performance targets

Prioritise responsive browsing at 10,000 games over faster startup. Use
100,000 games to investigate scaling. The timings are median goals, not
release requirements.

| Operation | 10k games | 100k games |
| --- | ---: | ---: |
| Cached launch to usable library | ≤ 1 s | ≤ 3 s |
| Search or filter (excluding debounce) | < 75 ms | < 150 ms |
| Change sort or switch platforms | < 75 ms | < 150 ms |
| Open cached game details | < 75 ms | < 150 ms |
| Keyboard navigation | Immediate | Immediate |
| Normal scrolling | Smooth | Smooth |

### Comparing builds

Use [synthetic catalogues](regression-checks.md#large-synthetic-catalogues) or
an [isolated client](../dev/README.md#isolated-flatpak-client). Compare the
baseline and changed revisions with the same data, build settings, storage
and renderer. Report both revisions, sample counts, medians and 95th percentiles (p95).
Distinguish cold and warm caches, synthetic and live servers, and headless
Mutter/Cairo and accelerated desktops.

- **Launch:** Time process start to the first usable, populated library paint.
  Isolate cached startup from sync and recovery. Label timings that start
  at window construction separately.
- **Browsing:** Time input (or debounce completion) to the first paint with
  correct results, including titles and badges. Separate SQL, binding and
  paint costs when diagnosing delays.
- **Scrolling:** Report frame intervals and visible stalls separately from
  page-load latency. For memory, compare peak and retained RSS after repeated
  traversals.

## Browsing

### Filtering and paging

In a historical headless comparison without artwork, reusing GTK positions
rather than replacing them cut median 10k list filter latency from 210 to
40 ms (18 samples per variant). Eager metadata helped jumps but used more
memory without improving steady scrolling. Native GTK filtering duplicated
SQL rules on the main thread.

Measure expansion from empty or small results separately from edits in a
populated view. GTK can bind more rows than the first 48 loaded games,
pushing expansion past 75 ms. Check for duplicate loads.

Both views use [absolute page reads](../src/rommfolio/romm/browsing.py)
to keep positions stable. Measure adjacent reads and distant jumps separately
from anchor lookups for restoration. Check query plans before adding indexes:
correlated `EXISTS` avoided temporary global sorts, but `IN` was faster for
title initial counts. Include tied titles, hidden platforms and local-only
installations when checking order.

### List seeks

In a historical Weston/Cairo benchmark with 4,801 synthetic games and no artwork, list jumps
often stalled even without page delivery. Rebinding hundreds of rows was
costly. Skipping redundant placeholder resets saved CPU but didn't reliably
improve frame intervals. Keep two lines of grid caption space to prevent
movement as titles arrive at larger text sizes.

A composite row cut burst CPU by 42% without a clear wheel or touchpad
benefit. Keep `Gtk.ColumnView` unless [desktop checks](regression-checks.md#scrolling-and-responsiveness)
confirm visible stalls. A replacement must preserve accessible sortable
headers, column alignment, horizontal scrolling, keyboard navigation,
activation and focus restoration across unloaded rows.

## Background tasks

For foreground navigation and metadata requests, the default
[thread per job](../src/rommfolio/ui/tasks.py) kept dispatch and cached
detail paint responsive even as slow metadata requests increased thread
count. This comparison did not test HTTP contention, live throughput or
the dedicated executors for preferences, connection saves and history writes.

GNOME SDK 51, headless Mutter/Cairo, one fresh process per row. Each run
opened 40 synthetic cached details at least 50 ms apart, went back after
each first paint and immediately cancelled a second foreground request
(100 ms delay then a `Gio.File.query_info` with `Gio.Cancellable`). The
control returned metadata immediately. Loaded runs delayed metadata by
1 s, held sync at the platforms request and posted mock media download
progress every 100 ms. Both bulk jobs were cancelled after the last metadata result.

Threads were sampled each frame. Times are median / p95 in ms: submission
to worker start (80 foreground jobs and 40 metadata jobs unless noted),
open to first detail paint and GTK tick intervals (121–207 per run).

| Scheduler | Peak threads | Foreground queue | Metadata queue | Detail paint | Frame interval |
| --- | ---: | ---: | ---: | ---: | ---: |
| Thread per job, control | 23 | 0.13 / 0.18 | 0.10 / 0.72 | 19 / 30 | 16 / 21 |
| Thread per job, loaded | 44 | 0.13 / 0.19 | 0.10 / 0.14 | 20 / 29 | 16 / 20 |
| Separate Python pools | 29 | 0.13 / 1.19 | 3185 / 7137 | 20 / 26 | 16 / 20 |
| Separate pools, cancel queued stale metadata (10 started) | 29 | 0.13 / 1.70 | 1.83 / 19 | 20 / 30 | 16 / 21 |
| Shared `Gio.Task.run_in_thread` | 30 | 32 / 126 | 0.17 / 0.32 | 65 / 150 | 17 / 20 |

Only foreground and metadata dispatch varied under load. Sharing GIO
workers delayed navigation despite regular frames. Separate four-worker
`ThreadPoolExecutor` pools protected navigation but needed stale queue
cancellation to avoid a long metadata backlog. If thread growth becomes
a problem, retest that variant with real HTTP limits. Keep bulk work
independent and never wait on another job in the same pool.

## Catalogue and artwork

### Startup and validation

Keep validation before offline display. At 100k games, cold storage
dominated synthetic startup: SQLite `quick_check` took 1,371 ms on cold
VM ext4 versus 115 ms warm. Measure inventory loading separately. Publish
changed rows while tracking complete membership for departures. SQLite
reused free pages after regrowth; routine compaction isn't justified.

### Startup listing alternatives

Keep complete lightweight listings. Overlapping timestamp queries and
separate status indexes reduced simulated traffic but missed a concurrent
[status change](server-cache.md#romm-552-api-references) on isolated RomM
even when membership was stable.

Sample RomM 5.5.2 pages of 1,000 games with the ID index decoded to
4.02 MiB without provider metadata and 11.75 MiB with it. These are
decoded sizes, not compressed transfer sizes.

### Bulk sync traffic

Simulated bulk sync: four platforms × 600 games, one 16 KiB cover per ten games, one icon per platform, unchanged artwork returns 304. Totals include API and artwork, decoded bytes only.

| Mode | All visible: requests / bytes | Two hidden: requests / bytes |
| --- | ---: | ---: |
| First sync | 249 / 5,180,659 | 126 / 2,589,710 |
| Warm startup | 5 / 1,046,875 | 4 / 522,818 |
| Refresh Metadata | 9 / 1,248,475 | 6 / 623,618 |
| Refresh Covers | 240 / 0 | 120 / 0 |

### Cache request counts

Loopback HTTPS, 1,200 games, four platforms and 12 covers. Each row
counts GETs for that step only, **on demand / bulk** where different.
The API column includes platform validation. The server accepts synthetic
tokens and returns image bodies without validators. The client harness
called the cover and screenshot loaders directly to simulate a moving
five-image strip; separate GTK tests checked actual viewport behavior.

| Step | API | Icons | Covers | Screenshots |
| --- | ---: | ---: | ---: | ---: |
| First sync | 3 | 4 | 0 / 12 | 0 |
| One visible cover and five gallery images | 0 | 0 | 1 / 0 | 5 |
| Advance one slot | 0 | 0 | 0 | 1 |
| Restart offline, read a hit and a miss | 0 | 0 | 0 | 0 |
| Replace token, reuse platform response and sync | 3 | 0 | 0 | 0 |
| Revisit all six online | 0 | 0 | 0 | 0 |
| Cancel after first listing page | 2 | 0 | 0 | 0 |
| Refresh Metadata | 3 | 4 | 0 | 0 |
| Refresh Covers | 0 | 0 | 1 / 12 | 0 |
| Exclude one platform and sync | 2 | 0 | 0 | 0 |
| Restore it and sync | 4 | 0 | 0 | 0 |
| Clear Covers, then Refresh Covers | 0 | 0 | 0 / 12 | 0 |
| Clear Screenshots, then revisit one | 0 | 0 | 0 | 1 |
| Off, two independent online loads | 0 | 0 | 0 | 2 |
| Manage Cache → Clear All… | 0 | 0 | 0 | 0 |

Interruption preserved the checkpoint. Hiding and restoring a platform
retained images across 1,200 → 900 → 1,200 games. Server responses and
low space were simulated.

### Artwork timing diagnostics

```sh
flatpak run --env=ROMMFOLIO_DEBUG_ARTWORK=1 io.github.rommfolio.rommfolio
```

Compare viewport counts, queue waits, cache hits and misses, network
transfers and worker decode times on stderr. HTTP timings identify API
or asset requests, not URLs. Cover decode timings include cache reads,
not screen paint.

`headers_ms` includes the pool wait (`pool_ms`), connection setup, sending the
request and waiting for headers. See the
[server cache](server-cache.md) for artwork policy.

### Cover cache maintenance

Key covers by RomM ID and reuse unchanged directory statistics. With 100k
synthetic references and no cached images, avoiding URL hashing cut the
on-demand pass from 1,284 ms to under 1 ms. Stream pruning keys, including
hidden and absent platforms, and evict screenshots in indexed batches to
bound memory. Measure decoding separately from scrolling and strip loading:
opening the viewer reuses the strip texture.

## HTTP transport

Keep pooling to bound concurrency and reuse connections across workers.
It improved repeat detail reads and standalone transfers, but concurrent
catalogue traffic can reduce download throughput. Limit background work
to five of ten connections to leave room for four visible images and a
download. In [loopback contention tests](regression-checks.md#http-transport),
twelve connections gave no further throughput gain. Verify cancellation
and slot reuse separately on isolated RomM.

## Local inventory

### Path claims

File-backed inventory on tmpfs, five nested members per installation.
Medians (ms) over 20 successive writer transactions, adding a member and
media claim each time. Excludes file and network I/O.

| Paths / history rows | ROM rebuild → indexed preflight | Media probe | Failed retry scan → partial index |
| --- | ---: | ---: | ---: |
| 10k | 4.67 → 0.13 | 0.11 | 0.19 → 0.008 |
| 25k | 11.65 → 0.13 | 0.12 | 0.46 → 0.009 |
| 50k | 27.42 → 0.16 | 0.14 | 1.01 → 0.009 |
| 100k | 53.16 → 0.18 | 0.16 | 2.08 → 0.010 |

With 20 queued single-file synthetic downloads, median indexed ROM probes
inside the reservation transaction took 0.030 / 0.031 / 0.032 / 0.031 ms
at 10k / 25k / 50k / 100k paths. Media probes took 0.119–0.123 ms and
failed-retry lookups 0.009–0.010 ms. These timings exclude transaction
setup, staging and publication; the destination has one member.

The unique member key enforces exact conflicts only. Preflight still
checks ancestors, descendants and pending quarantine names. In a reused
transaction, [four media probes](regression-checks.md#media-and-gamelists)
in both formats took 0.023–0.027 ms at 10k/50k/100k. Keep the media indexes.

At 100k history events (1% failed), the retry index added 16 KiB. A
retention index added 944 KiB to save 2.3 ms on a no-op startup prune.
Skip it; retain cursor paging.

## ES-DE startup

With one small pending fixture, native startup took 0.11 / 0.34 / 0.70 s
for 10,000 / 50,000 / 100,000 synthetic XML entries (~0.04 s empty).
Full member verification can exceed the [10-second deadline](regression-checks.md#deferred-es-de-startup);
use manual apply for large jobs.
