<h1 align="center">
  <img src="data/icons/io.github.rommfolio.rommfolio.png" width="128" height="128" alt=""><br>
  Rommfolio
</h1>

<p align="center">
  <strong>The missing link between RomM and your Linux desktop.</strong>
</p>

<p align="center">
  <a href="https://github.com/rommfolio/rommfolio/actions/workflows/ci.yml"><img src="https://github.com/rommfolio/rommfolio/actions/workflows/ci.yml/badge.svg?branch=main" alt="CI status on main"></a>
</p>

<p align="center">
  <a href="https://rommfolio.github.io/">Website</a> ·
  <a href="https://github.com/rommfolio/rommfolio/releases/latest">Download</a> ·
  <a href="docs/usage.md">Documentation</a> ·
  <a href="https://github.com/rommfolio/rommfolio/issues">Report a bug</a>
</p>

Rommfolio is a native Linux desktop client for browsing your [RomM](https://romm.app/) collection and managing local games. Choose what to keep on disk with a controller or your keyboard and mouse.

Rommfolio does not provide games. Games come exclusively from your own RomM server.

> [!NOTE]
> Rommfolio is in early development. While it’s designed to protect your existing files, we recommend backing up important data before managing your library with Rommfolio.

- **Flexible folder layouts.** Map RomM platforms to your own folder names. Optional ES-DE integration brings over artwork and metadata without a second round of scraping.
- **Built for large libraries.** Designed for collections of 10,000 games and beyond, Rommfolio searches and filters your synced catalogue locally, even offline.
- **Find something to play.** Looking for a two-player game or something you can finish in a weekend? Filter by player count, genre, region and estimated HowLongToBeat completion times.
- **Full controller support.** Browse covers, search with an on-screen keyboard and manage downloads without putting down your controller.
- **Verified downloads and imports.** Point Rommfolio at your ROM folder to import verified matches without reorganizing or downloading them again. For new downloads, Rommfolio checks file sizes and available server checksums and preserves multi-disc folder structures.
- **Local library management.** Sync reports server changes without replacing or deleting local games. You can check for missing or modified files, recover interrupted operations and free up space without disturbing saves or unrelated files.

<table>
  <tr>
    <th width="50%">Grid View</th>
    <th width="50%">List View</th>
  </tr>
  <tr>
    <td><a href=".github/images/grid.png"><img src=".github/images/grid.png" alt="Games arranged in a grid of covers" width="100%"></a></td>
    <td><a href=".github/images/list.png"><img src=".github/images/list.png" alt="Games displayed in a list with metadata" width="100%"></a></td>
  </tr>
</table>

## Why Rommfolio?

RomM already does an excellent job of managing a ROM collection, and there are plenty of good emulators and frontends for playing those games. Rommfolio handles the part in between: getting games onto your Linux desktop and managing what's installed.

Rommfolio was built around a simple idea: do one thing and do it well. It doesn't launch games or configure emulators. Instead, Rommfolio fits right into your existing setup; you can keep using your preferred frontend and emulators, with the folder structure that works for you.

Rommfolio only needs read access to RomM. Installing, moving or removing local games never changes your server library.

## Installation

Rommfolio targets **RomM 5.5** and is distributed as a Flatpak.

1. [Set up Flatpak](https://flatpak.org/setup/) if it isn’t already installed.
2. Download `Rommfolio-VERSION-ARCH.flatpak` for your architecture (check with `flatpak --default-arch`) from the [latest release](https://github.com/rommfolio/rommfolio/releases/latest).
3. Open the file in your software manager and select **Install**. Allow Flatpak to install the GNOME runtime from Flathub if prompted.

Prefer the terminal? Run this in the download folder, replacing the filename with the one you downloaded:

```sh
flatpak install --user ./Rommfolio-0.1.0-x86_64.flatpak
```

Standalone Flatpaks don’t update automatically. To update, close Rommfolio and install the latest bundle.

[Build from source](CONTRIBUTING.md#flatpak-development)

## Get started

You’ll need a RomM server accessible over HTTPS and a [client API token](docs/usage.md#creating-an-api-token) with `platforms.read` and `roms.read` permissions.

1. **Connect to RomM.** Enter your server’s HTTPS URL and paste the token into Rommfolio. Select **Connect**.
2. **Choose your ROM folder.** In **Setup**, select **Choose Folder…** and pick a writable folder for your games. If your games are in `~/ROMs/snes/` and `~/ROMs/psx/`, choose `~/ROMs/`. Rommfolio imports verified matches without changing your files.
3. **Choose your platforms.** Select which platforms to sync. If your folder names differ from RomM’s, [set the local names](docs/usage.md#platform-folders) and rescan.
4. **Start browsing.** Select **Continue** to sync. When the catalogue is ready, select **Continue Browsing** to explore while artwork downloads.

**Using ES-DE?** [Set up artwork and gamelist updates](docs/usage.md#media-and-es-de).

> **Note:** Rommfolio stores your token in plain text in a [configuration file](docs/usage.md#creating-an-api-token) readable only by your user.

## Documentation

- [Controls and navigation](docs/usage.md#navigation-and-controls)
- [Search and filters](docs/usage.md#search-and-filters)
- [ROM folders](docs/usage.md#rom-folders)
- [ES-DE integration](docs/usage.md#es-de-gamelists)
- [Downloads](docs/usage.md#downloads)
- [Managing local games](docs/usage.md#managing-your-library)
- [Known limitations](docs/usage.md#known-limitations)
- [Privacy and permissions](docs/usage.md#privacy-and-permissions)
- [Uninstallation and data removal](docs/usage.md#uninstallation-and-data-removal)
- [Troubleshooting](docs/usage.md#troubleshooting)

## Contributing

Bug reports, suggestions and contributions are welcome. See the [contributor guide](CONTRIBUTING.md) for reporting issues, building from source and running tests.

## Credits

Thanks to **Kenney** for the controller button icons and **Jakub Steiner** for the filter icon. See the [artwork credits](docs/credits.md).

## License

Rommfolio is free and open-source software licensed under the [GNU General Public License v3.0 or later](LICENSE).

See [third-party licenses and source archives](docs/releasing.md#third-party-licenses-and-source-archives) for the components bundled in the Flatpak.

---

Rommfolio is an independent project and is not affiliated with [RomM](https://romm.app/).
