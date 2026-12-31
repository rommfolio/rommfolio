# Rommfolio user guide

[Getting started](#getting-started) · [Browsing](#browsing-games) · [Downloads](#downloads) · [Local library](#managing-your-library) · [Media and ES-DE](#media-and-es-de) · [Connection and cache](#connection-and-cache) · [Troubleshooting](#troubleshooting)

## Getting started

Follow [Get started](../README.md#get-started) to connect to RomM and run your first sync.
If you use ES-DE, [set up media and gamelists](#media-and-es-de) before your first download.

Rommfolio manages games you download through the app and existing games it
can verify against RomM. It doesn’t manage every file in your ROM folder.
**Installed Games** shows your local installations. Syncing with RomM never
replaces or removes your ROMs. Clearing the cache or history doesn’t uninstall games.

### Creating an API token

1. Sign in to RomM in your browser. Open your user menu and select **Client API Tokens**.
2. Create a token named `Rommfolio` and choose when it should expire.
3. Clear any preselected permissions and select only these two [read permissions](https://docs.romm.app/5.5.0/administration/users-and-roles/#oauth-scopes):
   - `platforms.read` lets Rommfolio list your platforms.
   - `roms.read` lets it browse game details and download ROMs.
4. Choose **Copy token** rather than device pairing. Copy the token and paste it into Rommfolio’s **Client API token** field. Include the `rmm_` prefix.

The Flatpak stores your client API token in plain text in `~/.var/app/io.github.rommfolio.rommfolio/config/rommfolio/config.json`. Only your user can read the file.

### ROM folders

In **Setup**, choose the folder containing your platform folders. For
`~/ROMs/snes/Example.sfc`, choose `~/ROMs`, not `~/ROMs/snes`. The picker
starts at `~/ROMs` when possible.

Keep ROM, media and gamelist folders separate, not nested. In Flatpak, use
the folder pickers to grant access to your ROMs, media and ES-DE data folder.

If Rommfolio no longer has your installation records, Setup suggests the last
saved folder. Choose **Scan ROM Folder** to rebuild the records or **Change Folder…**
to choose another folder or renew access.

### Configuring platforms

In **Setup → Platforms**, select the platforms to sync. New platforms sync by
default. If your folder names differ from RomM’s, set each [local folder name](#platform-folders)
and [rescan](#rescan-after-external-changes) to import verified matches.

## Browsing games

### Navigation and controls

| Action | Keyboard | Controller |
| --- | --- | --- |
| Move focus | Arrow keys | D-pad or left stick |
| Scroll the focused area without changing selection | — | Right stick |
| Open a platform or game, or activate a control | Enter | A |
| Go back, or ask to quit from a top-level view | Esc or Alt+← | B |
| Toggle the left sidebar | — | Y / Triangle (top face button) |
| Focus the current search field | Ctrl+F | — |
| Toggle filters | F9 | — |
| Open Preferences | Ctrl+, | Start/Menu/Options → Preferences → A |
| Show keyboard shortcuts | Ctrl+? | — |
| Open the main menu | F10 | Start/Menu/Options (press again to close and restore focus) |
| Close the dialog or window | Ctrl+W | — |
| Quit | Ctrl+Q | — |
| Switch between games and Downloads | Ctrl+Page Up / Down | LB / RB |
| Select the first or last visible game, even if clipped; press again to page | Page Up / Down | LT / RT |
| Jump to the first or last game | Ctrl+Home / End | — |

**Tab / Shift+Tab** moves between controls. Hold **Alt** to reveal access keys.

Click a game to select it; click the selected game again or press **Enter / A** to open details. In game details, move **Left** or **Right** past the controls to browse adjacent games. **Back** returns to the last game you viewed.

Toggle the sidebar at the top left. Drag its divider to resize it or double-click
to reset it. From the first game column, **Left** returns focus to the sidebar
row you came from without opening it, even if the sidebar is hidden.

#### Controller navigation

- **Sidebar:** Press **Right** from **All Games** for search or from **Installed Games** for the Grid button without switching layouts. Other rows lead to the games.
- **Header:** The D-pad and left stick skip **Sidebar** and **Menu**. Use the button shortcuts above, even with prompts disabled.
- **Scrolling:** Tilt the right stick slightly for fine control or farther to move faster. Release to stop. In List View, tilt sideways to see more columns.
- **Selection offscreen?** Press **Down** to select the top-left visible game or **Up** for the bottom-right, including partially visible games. If any part of the selection is still visible, navigation continues from it.
- **Letter shortcuts:** Press **Down** from Filters or the rightmost sort control to reach the letters. **Up** returns to Filters and **Left** to the selected game.

#### Button prompts

In **Setup** or **Preferences**, **Controller → Button Prompts** defaults to **Automatic**. The last controller used sets the header icons: Triangle for **Sidebar** and Options for **Menu** on recognized PlayStation controllers, Y and Menu/Start otherwise. Choose **Xbox** or **PlayStation** to override detection, or **Disabled** to keep the desktop icons. These choices don’t change button bindings.

Press a key, click or scroll to restore the desktop icons until you use a controller again. Pointer motion alone leaves the prompts visible.

### Search and filters

Search **All Games** across platforms, **Installed Games** for local installations, or a single platform. Search works offline and matches names, filenames and aliases regardless of case. All words must match; use `|` for alternatives (e.g. `super mario | zelda`). Filters and sort order stay active.

With a controller, move up from sorting and press **A** for the keyboard. **Done**, **B** or clicking outside keeps the search. **Cancel** restores the previous text; **Clear** empties the field.

#### View and sort

Use **Sort by** in Grid View or click a column heading in List View to sort. In **All Games** and **Installed Games**, sort or filter by **Platform**. Sorting by platform orders games by title within each platform. **HLTB** is estimated main-story playtime.

- **Grid Size:** Drag the slider, use **− / +** or press **Left / Right**. In narrow windows, open the magnifying glass. The center notch restores automatic sizing. All grids share the setting.
- **List View:** Toggle **Show Cover Art** off with the picture button for compact rows. Rommfolio remembers your choice. Downloaded checkmarks stay visible. This preference doesn’t affect the grid or bulk downloads.

**Title** highlights visible initials on the A–Z rail. Select a letter to jump to it. **Title (Group by Letter)** shows one group at a time; paging past its end changes groups. Use **#** for digits and `*` for other characters. From the grid’s right edge, press **Right**, then **Up / Down** and **A**.

#### Filters

Open **Filters** beside search or press **F9**. **Esc / B** closes an open dropdown first, then the pane. Filters carry across destinations for the current session. Individual platforms ignore the **Platform** filter without clearing it. Filter choices come from the synced catalogue. Changes apply immediately; **Reset Filters** clears all shared filters but keeps search and sort order.

- **Installed** limits results to the active ROM library. It stays on in **Installed Games** and on platforms with no visible catalogue games without changing your choice elsewhere.
- **Players** matches a count within a range: **2** includes 1–3 and 2–4. Leave blank to include unknown counts.
- **HLTB** accepts a minimum, maximum or both in whole hours. Leave both blank to include unknown lengths.

If a view is empty, try **Clear Search** and **Reset Filters**. If a platform still shows no games, check the token’s access in RomM.

### Platform visibility

Sidebar counts ignore search and filters. **All Games** counts visible catalogue games. **Installed Games** includes installations on hidden platforms. Platform rows show installed / catalogue totals.

In **Setup** or **Preferences → Platforms**, press **A / Enter** to toggle
sync. Changes in Preferences save immediately. Expand **Disabled Platforms**
to show a platform again or edit its folder name.

Hiding a platform skips its games and artwork during sync without affecting files, folder mappings or history. Until you show it and the refresh succeeds, only its installed games appear. The sidebar omits platforms with neither visible games nor installations.

**Sort Platforms** remembers grouping and order.

## Downloads

Using ES-DE? Close it before installing unless you’ve [deferred updates](#deferred-updates).

1. Open game details and choose **Download…**.
2. Review available space and confirm **Download**. Rommfolio checks the files listed by RomM, the destination, conflicts and space for temporary files.
3. Choose **Back** to keep browsing. To see progress, select **Queued** or **Downloading…** on the game, then open its entry in **Downloads**.

Games download one at a time in confirmation order. Removals and folder changes
wait until the queue is empty. **Preferences → Downloads → Maximum download speed**
limits ROM and media downloads together. Set it to **0** for unlimited speed.

### Canceling a download

Open the entry in **Downloads** and choose **Cancel Download**. A queued game
leaves the queue immediately. For an active transfer, confirm **Cancel Download**.
A stalled read can take 12 seconds to stop. If only media is still downloading,
the installed game and completed media stay in place.

Quitting during a transfer or scan prompts you to continue or cancel and exit.
Exiting clears the queue.

### Verification and file layout

Rommfolio checks file sizes and uses the strongest checksum RomM provides.
Without a server checksum, Rommfolio can detect later changes to the downloaded
file but can’t independently confirm that it matches the server.

Enable **Preferences → Downloads → Verify Downloaded Files on Disk** to read
back and check files before installation. This extra check is off by default.

- Folder games install as a complete set, preserving nested paths. CUE and M3U/M3U8 references must stay inside the set. Rommfolio never overwrites existing files or merges directories.
- Archives stay intact. Only files listed by RomM are installed, not playlists generated only for ZIP downloads. Separate RomM entries aren’t combined into disc sets.

### Transfer history

In **Downloads**, select an entry to see progress, verification and media results, or open **Game Details**. **Retry** adds a failed game to the end of the queue and starts it from scratch. Choose **Dismiss** to forget a failure, or select **×** beside a finished entry and confirm **Remove**. Neither deletes files.

Results describe the transfer, not what’s still installed. **ROM Downloaded**
includes installs that reused existing media. **ROM + Media Downloaded** means
the transfer downloaded both. For **ROM Downloaded · Media Incomplete**, use
**Preferences → Download Missing Media**.

Startup removes completed downloads and removals from history after seven days. Set **Preferences → Downloads → History retention (days)** to **0** to keep them indefinitely. Failures remain until retried, dismissed or cleared. **Clear History…** neither deletes games nor stops transfers.

## Managing your library

### What changes and what stays

| Action | Effect |
| --- | --- |
| [Hide a platform](#platform-visibility) | Skips its catalogue during sync. Keeps installed games and files. |
| [Rescan ROM Folder](#rescan-after-external-changes) | Checks recorded files and imports verified matches without changing ROMs. |
| [Clear History](#transfer-history) | Removes activity records, not games or active transfers. |
| [Clear All in Manage Cache](#refreshing-and-clearing-the-cache) | Removes the cached catalogue and images, not installed games or downloaded media. |
| [Scan Only](#changing-rom-folders) | Switches libraries and replaces installation records without moving files. Forgets media ownership. |
| [Move Managed ROMs](#changing-rom-folders) | Moves verified ROMs and keeps media ownership. Leaves saves and unrelated files behind. |
| [Remove Local Files](#removing-games) | Removes unchanged managed files and, with ES-DE enabled, matching entries and their play history. |
| [Change Server](#changing-credentials-or-servers) | Resets server-specific records and rescans. Leaves ROMs and saves in place. |

### Installed games

**Installed Games** includes local installations even after server access is lost. **All Games** combines the visible catalogue with installations on reported platforms, once per RomM ID. Hidden games use local details. **Not in current server catalogue** means the last complete sync omitted the game.

Sync compares the server’s file information with what Rommfolio recorded at
installation, not with files on disk. **Review** opens the changes. **Close**
keeps the notice and **Acknowledge** dismisses it. To check local files,
[rescan](#rescan-after-external-changes).

### Rescan after external changes

In **Setup** or **Preferences**, choose **ROM Folder → Rescan ROM Folder… → Rescan**. If **Installed Games** is empty, you can also start a rescan there after clearing search and filters.

A rescan checks recorded files on mapped platforms, including hidden ones.
New games require a complete match against RomM’s file list and checksums.
If a platform is absent from RomM, its records are left alone. Scanning never
changes ROMs. If the scan fails or you cancel with **Esc / B**, Rommfolio keeps
your previous installation records.

### Removing games

> [!WARNING]
> With ES-DE enabled, removal also deletes matching gamelist entries and
> their play history.

Open game details and choose **Open Folder** to inspect files or **Remove Local Files…**
to review paths before confirming. Removal works offline. It deletes only
recorded, unchanged ROMs and media, plus empty directories. Saves, edited or
unrelated files and server ROMs stay intact. Only completed removals enter history.

### Changing ROM folders

Under **Preferences → ROM Folder → Change Folder…**, pick a different folder and choose:

- **Move Managed ROMs** keeps installation records and media ownership. Choose separate writable folders with enough space to verify all copies before removing originals. Conflicting game files or folders block the move. Only unchanged managed ROMs leave the old folder. Saves and unrelated files stay behind. [Rescan](#rescan-after-external-changes) afterward to import other games already in the new folder.
- **Scan Only** scans the selected folder using your platform mappings without moving files. It replaces the current installation records. Switching back requires another scan.

> [!WARNING]
> **Scan Only** also forgets which media files Rommfolio manages. The files
> stay on disk, but rescanning ROMs won’t restore media ownership.

If **Move Managed ROMs** stops, leave both folders intact, even if a file appears in both. Restore write access to both folders and use [local recovery](#local-recovery) to finish offline.

### Platform folders

In **Setup** or **Preferences → Platforms**, **Local folder** defaults to **RomM folder**. Enter a unique name, not a path. For ES-DE use its system name (e.g. `gc` instead of `ngc`). Hiding a platform or switching frontend keeps the mapping.

**Apply / Enter** saves the mapping; **Reset → Apply** restores the RomM name. Neither renames the platform in RomM or the browser.

- **No installations on this platform:** You can point to an existing folder. **Apply** saves the name without importing files. [Rescan the ROM folder](#rescan-after-external-changes) to import verified matches.
- **Existing installations:** Review the move preview. The destination must not exist or overlap another platform. Missing ROMs or modified managed files block the move. Managed ROMs, media and matching ES-DE entries (when enabled) move together. Saves and untracked files stay put. Only empty directories on recorded ROM paths are removed.

If a platform rename stops, follow the [recovery steps for a platform folder rename](#local-recovery).

On a folder field, press **A** for the keyboard. **X** deletes a character; **B** cancels. **Done** returns to the folder field. Select **Apply** to save the name.

## Media and ES-DE

| What you see | Where it lives | Cleared by **Clear All** in Manage Cache? |
| --- | --- | --- |
| Covers and screenshots in Rommfolio | Application cache | Yes |
| Downloaded artwork, manuals and videos | Selected media folder | No |
| ES-DE metadata and game entries | ES-DE data folder under `gamelists/` | No |

### Which refresh should I use?

| In Preferences | Use it to… |
| --- | --- |
| [Cache → Refresh Metadata](#refreshing-and-clearing-the-cache) | Update the catalogue and platform icons. |
| [Cache → Refresh Covers](#refreshing-and-clearing-the-cache) | Check for updated covers in Rommfolio. |
| [Media → Download Missing Media](#downloading-media) | Fetch missing files for imports or retry failed downloads without replacing files. |
| [Media → Refresh Media](#downloading-media) | Fetch missing files and replace unchanged media managed by Rommfolio. |
| [Frontend → Refresh Gamelists](#es-de-gamelists) | Add verified imports to ES-DE, update metadata and retry failed updates. |

### Downloading media

Downloads always install the ROM first. To include media, choose the frontend under **Preferences → Frontend**. Then open **Media** to configure downloads:

- **ES-DE** (default) locks the format to ES-DE and downloads one item per type, including only the first screenshot. Use **Choose Folder…** to set the ES-DE media directory.
- **None** shows a **Download Media** switch (off by default). Turning it off keeps the folder and managed files. Turning it on saves each distinct asset by platform and game ID, e.g. `snes/Example [42]/screenshot-002.png`. Numbering follows server order; completed files keep their numbers if the order changes. Personal captures, saves and states are excluded.

All **Media Types** are enabled by default. Changes apply to installs and manual downloads. Disabling a type or changing formats keeps existing files. Failed or canceled media transfers leave the ROM and completed media intact.

**Download Missing Media** and **Refresh Media** leave edited or unrecognized
files alone. If you change the media folder, use **Scan Only** to switch
libraries or change servers, Rommfolio forgets which media files it manages.
It doesn’t delete them.

In Game Details, **Remove Media…** deletes only unchanged managed media
across both layouts. It keeps installed games, their gamelist entries, saves
and edited files. Rommfolio reports edited files and stops managing them.

### ES-DE gamelists

**Close ES-DE before installs, replacements, moves, removals and gamelist refreshes.** A running instance can overwrite changes on exit. Rommfolio doesn’t stop it.

Under **Preferences → Frontend**, choose **None** to skip gamelist management.
For **ES-DE** (default):

1. Choose the **ES-DE data folder** (normally `~/ES-DE`), not its `gamelists` subfolder.
2. For artwork, choose the ES-DE media folder (normally `~/ES-DE/downloaded_media`) under **Media**.
3. Install games or choose **Refresh Gamelists** for verified imports. Rommfolio updates `gamelists/<system>/gamelist.xml` by launch path, even without artwork.

Existing history, favorites, emulator settings and scraper choices survive
updates. New entries skip bulk scraping but allow single-game scraping.

### Deferred updates

To install or refresh metadata while ES-DE runs:

1. After selecting the data folder, enable **Apply Updates When ES-DE Starts**.
2. Review existing scripts before enabling **Other settings → Enable custom event scripts** in ES-DE. This runs all enabled scripts.
3. Restart ES-DE normally to apply queued updates, even with Rommfolio closed. Use one instance. Still close it for moves, replacements and removals.

Disabling the preference restores immediate writes and removes only Rommfolio’s
unchanged script. To finish queued work offline, close ES-DE and choose
**Preferences → Frontend → Apply Pending Updates…**, then **Apply**. The
action appears with a count only when updates are waiting.

### Folder layout examples

For example, ES-DE reads launch paths for `ROMs/snes/` from
`gamelists/snes/gamelist.xml` and looks for artwork under
`downloaded_media/snes/`. These examples use PNG covers.

| ROM within platform | ES-DE launch path | Cover within system media |
| --- | --- | --- |
| `Example.sfc` | `./Example.sfc` | `covers/Example.png` |
| `Set/Launch.m3u` | `./Set/Launch.m3u` | `covers/Set/Launch.png` |
| `Example.m3u/Example.m3u` | `./Example.m3u` | `covers/Example.m3u.png` |

Matching CUE directories and directly launched directories such as `.ps3`
follow the last rule. Rommfolio doesn’t rearrange ambiguous sets.

## Connection and cache

Rommfolio verifies TLS certificates and ignores redirects and external artwork URLs.

### Startup and offline use

Rommfolio opens your last sidebar destination, including **Downloads**, while it syncs and recovers interrupted operations. If the platform is unavailable or you change servers, it opens **All Games**.

Rommfolio remembers the window size and maximized state. A snapped window reopens at its saved size, not snapped to the screen edge. It also restores the sidebar width and visibility, grid or list layout, sort order and selected game when available. Search and filters start empty with the Filters panel closed.

Offline, search the last synced catalogue and view cached descriptions and images. Installed games remain manageable even without a catalogue. Downloads and server verification require a connection.

### Changing credentials or servers

1. Open **Preferences → RomM Server**. You can also copy platform and game counts or the last sync time here.
2. Choose **Edit…** beside the server URL or **Change…** beside the client API token.
3. Enter the new details and select **Save**. Rommfolio validates them before saving. Rejected tokens leave the connection unchanged.

- **Same URL:** A new token starts a sync without clearing the cache or rescanning. You can browse the previous catalogue until sync succeeds.
- **Different URL:** Supply a token for that server and confirm **Change Server**. Rommfolio finishes pending operations and rescans using default platform folders. Recovery or scan failure stops the switch. The switch resets installation records, media ownership, history, platform visibility, folder mappings and cache. ROMs and saves stay in place; only verified matches are imported.

### Refreshing and clearing the cache

Open **Preferences → Cache**. After reconnecting, choose **Refresh Metadata**
to sync. Reconnecting alone doesn’t start a sync.

- **Download All Game Covers** (on by default) fills gaps during sync. Turn it off to fetch covers only as needed. Cached covers still work offline. This setting doesn’t affect installed media.
- **Refresh Metadata** updates listings, descriptions, game lengths and icons, not existing covers. Cancel before the catalogue is saved to keep the old one. Cancel during artwork downloads to keep the new catalogue and completed images.
- **Refresh Covers** checks covers against the current catalogue without updating metadata. With **Download All Game Covers** off, it checks only cached covers.
- **Screenshot cache** keeps recently viewed gallery images (default 512 MB). Lowering the limit evicts the oldest views first. **Off** clears stored screenshots and uses memory only. Neither refresh fetches screenshots.

Open **Manage Cache** for disk usage and separate cover and screenshot clears. **Clear All…** also removes the cached catalogue and platform icons from this computer. Finish or cancel any refresh first. Clearing never affects the local library, history or preferences. Use **Refresh Metadata** to restore browsing.

Low space on the cache drive clears cached screenshots and pauses screenshot storage and bulk artwork downloads. Free space there, then refresh.

## Known limitations

- Rommfolio targets RomM 5.5 over HTTPS with a trusted certificate. HTTP, redirects to a login page and external artwork URLs aren’t supported.
- There’s one server, user and cache, not separate profiles. [Changing servers](#changing-credentials-or-servers) resets local records.
- Rommfolio doesn’t launch games, sync saves or repair modified files. [Imports](#rescan-after-external-changes) need matching server checksums. Archives stay intact.
- Automatic gamelist updates are for ES-DE only. Keep ROMs, media and gamelists in separate folders.

## Privacy and permissions

Rommfolio uses **network access** to make read-only HTTPS requests to the
RomM server you configure. It sends your token, request parameters such as
platform and game IDs, and paths for requested files and artwork. Your server
can see what you request. Searches, filters and local file checks run on your
computer. Rommfolio doesn’t upload your files or inventory, contact artwork
providers directly, collect analytics or send crash reports.

The Flatpak uses Wayland (or X11 with shared memory) to display the window,
graphics access for rendering and input device access for controllers.
The input permission covers more than gamepads. Rommfolio doesn’t request
access to your entire home folder. The system folder picker grants access
to the selected folders **and their contents**, including write access where
allowed. Choose only the [ROM](#rom-folders), [media and ES-DE](#media-and-es-de)
folders you need. Grants can persist after you switch folders.

The Flatpak keeps these files under `~/.var/app/io.github.rommfolio.rommfolio/`:

| Location | Contents |
| --- | --- |
| `config/rommfolio/config.json` | Server URL, plain-text token (owner-only file) and preferences |
| `config/rommfolio/platform-folders.json` | Platform folder mappings |
| `cache/rommfolio/` | Synced catalogue, platform icons, covers and cached screenshots |
| `data/rommfolio/inventory.sqlite3` | Installation records, file fingerprints, media ownership, transfer history and pending work |

[Clearing the cache](#refreshing-and-clearing-the-cache) doesn’t delete the token
or the artwork downloaded to your media folder.

## Uninstallation and data removal

Before removing access or data, finish transfers and [local recovery](#local-recovery).
If you use [deferred ES-DE updates](#deferred-updates), close ES-DE, apply pending
updates and turn off **Apply Updates When ES-DE Starts** to remove the startup
script. Quit Rommfolio.

- **Disconnect:** In RomM, open your user menu → **Client API Tokens** and revoke the token you created for Rommfolio. This stops authenticated access, not offline browsing. Uninstalling doesn’t revoke tokens. To reconnect without losing your records, [replace the token](#changing-credentials-or-servers) for the same URL.
- **Remove folder grants:** Run `flatpak permission-reset io.github.rommfolio.rommfolio`. This resets all of the app’s portal permissions, not the files. Choose the folders again to restore access.
- **Uninstall but keep data:** Run `flatpak uninstall io.github.rommfolio.rommfolio`. The saved token and local records remain for a reinstall.
- **Uninstall and erase app data:** Instead, run `flatpak uninstall --delete-data io.github.rommfolio.rommfolio`. This removes the app’s permissions and **everything in its data directory** above. Check that you haven’t put library files there first.

Deleting app data loses the saved connection, settings, cache, installation
records, fingerprints, history, media ownership and pending operations.
ROMs, saves, downloaded artwork and ES-DE entries outside that directory stay
in place. After reinstalling, a rescan can import verified games but can’t
restore media ownership or history.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| No games appear | [Clear search and reset filters](#filters), then check [platform visibility](#platform-visibility) and the token’s access in RomM. |
| Download access denied | Check the [token’s `roms.read` permission](#creating-an-api-token) and your account’s access to the game. |
| Existing ROMs weren’t imported | Check [platform folder names](#platform-folders) and whether RomM provides matching checksums, then [rescan](#rescan-after-external-changes). |
| An installed game disappeared | Check the expected paths in [Library Problems](#library-problems). |
| The catalogue is stale after reconnecting | Choose [Refresh Metadata](#refreshing-and-clearing-the-cache). |
| Artwork appears in Rommfolio but not ES-DE | Check the [media folder and types](#downloading-media), then choose **Download Missing Media**. |
| ES-DE metadata hasn’t updated | Close ES-DE and check for [pending updates](#deferred-updates). For imports, use [Refresh Gamelists](#es-de-gamelists). |
| An interrupted operation blocks a scan | Finish [local recovery](#local-recovery) before rescanning. |

### Library Problems

Missing, incomplete and modified games don’t count as installed. Open **Library Problems** in the toolbar or press **Up** from **All Games**, then **Enter / A**.

Wait for downloads to finish. Select the game and check the expected paths. After restoring files, choose **Recheck Locally** to verify that game offline against its recorded fingerprints. It won’t adopt changed files or discover games.

- **Missing:** When online, use **Redownload** if the platform is available. Existing files and game folders won’t be overwritten or merged.
- **Incomplete:** Restore the missing files and recheck, or choose **Remove Remaining Files…** to review what will be [removed](#removing-games). Saves and other files keep their folders in place.
- **Modified:** Restore the original files yourself, then recheck.

### Local recovery

If an interrupted operation blocks a scan, finish it before rescanning. Recovery works offline.

1. Reconnect the affected drives and restore access to the original folders. Check the instructions below for the interrupted operation before moving any files.
2. Select **Preferences** on the recovery banner, or open **Setup** or **Preferences**. Under **ROM Folder**, choose **Retry Local Recovery**. It appears only while work is pending.
3. Once recovery succeeds, retry the scan. If it stops again, check the reported paths before moving anything.

- **Move between libraries:** Both folders must be writable. Leave both copies in place if a file appears in both.
- **Platform folder rename:** Unlike a library move, each unchanged file must be at exactly one of its old and new paths. If both exist, identify the extra file and move it outside both folders before retrying. For XML conflicts, check the reported document and path; Rommfolio won’t guess which entry to delete.
- **Removal:** Rommfolio temporarily renames files to verify them and retries interrupted removals at startup. If both the original and staged names exist, recovery stops without deleting either. If a new file took the original name, move that new file outside the library. Leave the staged file in place: retrying verifies it and finishes the removal.
