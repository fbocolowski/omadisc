# OmaDisc

![OmaDisc](preview.png)

A native Omarchy bar plugin that combines an **audio CD player**, **video DVD/Blu-ray/VCD launcher**, **multi-drive optical controls**, **MusicBrainz metadata & album cover art**, and **configurable FLAC ripping** in a tabbed widget.

## Inspiration & Credits

This project was directly inspired by two MIT-licensed Omarchy plugins and combines the best ideas from both into a single unified optical-drive widget:

- **[Disc Deck (`HakataMike/disc_deck_omarchy`)](https://github.com/HakataMike/disc_deck_omarchy)** — inspired the player-first visual design, iridescent spinning disc artwork, direct Linux `ioctl` drive/TOC inspection, `mpv` CDDA IPC playback, data-disc mount/eject controls, and Qt offscreen plain-text security tests.
- **[Rip And Burn (`scottharvey/ripandburn`)](https://github.com/scottharvey/ripandburn)** — inspired the one-click FLAC ripping workflow (`whipper`/`abcde`), MusicBrainz DiscID lookup, hardened process-group job lifecycle that survives shell restarts, `pidfd`-verified cancellation, USB drive debouncing, and non-privileged click-to-copy setup hints.

## Features

- **Three-Tab Interface (`Playback` · `Rip` · `Settings`)** — cleanly separates playback controls, ripping workflow, and in-popup configuration, switchable by click or `1` / `2` / `3`.
- **Audio CD Player & Choice of Players** — defaults to built-in `mpv` IPC playback (play/pause, previous/next track, exact seeking, `%` volume pill via `↑`/`↓` or scroll, and live audio quality readout `CDDA PCM · 16-bit / 44.1 kHz · 1411 kbps`), or switch in Settings to external players (`VLC`, `Celluloid`, `Audacious`, `DeaDBeeF`, `SMPlayer`, `Strawberry`). Optional **Playback Log** toggles via `L` or clicking `Log ▸`.
- **Video Disc Detection (`VIDEO_TS`, `BDMV`, `VCD`/`SVCD`)** — automatically detects movie DVDs, Blu-rays, and Video CDs (even before mounting via ISO9660 root inspection, or when mounted) and lets you launch them directly with **VLC**, **mpv**, **Celluloid**, **Haruna**, **SMPlayer**, or **Videos**, plus browse the disc files.
- **Multi-Drive Optical Selection** — lists all connected `/dev/sr*` drives in **Settings** (shown even when only one drive is connected) so you can choose a single active drive for playback, video, ripping, and ejection. Supports both tray and slot-loading drives (e.g., Apple SuperDrive).
- **MusicBrainz & Cover Art** — computes the disc's MusicBrainz DiscID directly from the kernel TOC (no `libdiscid` required), fetches album title, artist, and track names from `musicbrainz.org`, and downloads front cover art from `coverartarchive.org` with local caching. Can be toggled in Settings.
- **Configurable FLAC Ripping & Always-Visible Rip Log** — choose between **`Auto`**, **`whipper`** (AccurateRip bit-perfect), **`abcde`**, or **`cdparanoia + flac`** (fast direct extraction with MusicBrainz tags). Set your rip destination folder directly in **Settings** (defaults to `~/Music/rips`). The **Rip** tab keeps the live rip log always visible (including real-time `\r` progress updates) alongside 2-click cancel confirmation and desktop notifications. Rip jobs run in their own process group and survive closing the popup or restarting `omarchy-shell`.
- **Configurable Bar Visibility** — show `always`, only when an optical `drive` is connected (default), or only when `media` is inserted.
- **Live Translations** — ships English (`en`) and Brazilian Portuguese (`pt-BR`) catalogs via Omarchy's `Translations`.

## Install

```bash
omarchy plugin add https://github.com/fbocolowski/omadisc --enable
```

The plugin ID is `io.github.fbocolowski.omadisc`. It defaults to the right section of the bar and supports horizontal, vertical, and transparent bars.

## Dependencies

OmaDisc drives existing Linux CLI tools and never installs packages or runs `sudo`:

```bash
omarchy pkg add mpv whipper flac cdparanoia
```

- **Built-in Audio Playback & Drive:** `mpv` (with CDDA support), `udisksctl`, `eject`, `xdg-open`, `wl-copy`
- **Optional External Audio / Video Players:** `vlc`, `celluloid`, `haruna`, `smplayer`, `audacious`, `deadbeef`, `strawberry`, `totem`
- **Ripping:** `whipper`, `abcde`, and/or `cdparanoia` + `flac`
- **Optional Folder Picker:** `zenity` or `kdialog` (paths can always be edited directly in Settings without these)

If your user cannot access `/dev/sr*`, add yourself to the `optical` group and log out and back in:

```bash
sudo usermod -aG optical $USER
```

## Usage & Controls

Click the disc icon on the bar to open the popup. Use `1`, `2`, `3` (or click the tab bar) to move between **Playback**, **Rip**, and **Settings**.

| Action | Control |
| --- | --- |
| Switch tabs (`Playback` / `Rip` / `Settings`) | `1`, `2`, `3` or click tab |
| Play or pause / Open video disc | `Space`, Play / Open with player button, or middle-click the bar icon |
| Previous / next track | `←` / `→` or skip buttons (`mpv` built-in mode) |
| Seek | Click or drag the progress slider (`mpv` built-in mode) |
| Volume | `↑` / `↓`, scroll over the bar icon, or scroll over the `%` indicator |
| Toggle Playback log | `L` or `Log ▸` button (Playback tab) |
| Rip to FLAC / Cancel rip | `F` or Rip / Cancel button (press twice to confirm cancel; Rip log is always visible on the Rip tab) |
| Refresh drive & metadata | `R` or `󰑐` header button |
| Eject / close tray | Eject / Close tray button (tray-only drives) |
| Browse data / video disc files | Open files button |
| Close popup | `Esc` or click outside |

## Settings

### In-Popup Settings Tab (persisted in `~/.local/state/omadisc/settings.json`)

| Setting | Default | Description |
| --- | --- | --- |
| **Optical drive** | Auto / connected drive | Select which connected `/dev/sr*` drive is active for playback, video, ripping, and eject (shown even with a single drive). |
| **Audio CD player** | `mpv` (Built-in) | Choose integrated `mpv` or an external audio player (`VLC`, `Celluloid`, `Audacious`, `DeaDBeeF`, `SMPlayer`, `Strawberry`). |
| **Video disc player** | `Auto` | Default player for DVD (`VIDEO_TS`), Blu-ray (`BDMV`), and VCD/SVCD discs (`VLC`, `mpv`, `Celluloid`, `Haruna`, `SMPlayer`, `Videos`). |
| **Rip tool** | `Auto` | Choose `Auto`, `whipper` (AccurateRip), `abcde`, or `cdparanoia + flac` (fast direct mode). |
| **Rip destination** | `~/Music/rips` | Editable destination folder with quick presets, folder opener, and optional `zenity`/`kdialog` browse dialog. |
| **MusicBrainz lookup** | `On` | Toggle album/track metadata (`musicbrainz.org`) and front cover art (`coverartarchive.org`) lookups. |

### Omarchy Bar Widget Settings (`~/.config/omarchy/shell.json`)

| Setting | Default | Description |
| --- | --- | --- |
| `visibility` | `"drive"` | `"always"`, `"drive"` (only when drive connected), or `"media"` (only when disc inserted). |
| `musicbrainzLookup` | `true` | Initial default for MusicBrainz & cover art lookup. |
| `ripDir` | `""` | Fallback rip destination folder when not set in the in-popup Settings tab (blank defaults to `~/Music/rips`). |

## Tested Drives

| Drive | USB / Bus | Mechanism | Status | Notes |
| --- | --- | --- | --- | --- |
| **Apple USB SuperDrive (A1379)** (`Apple SuperDrive`, rev `2.00`, USB ID `05ac:1500`) | USB | Slot-loading | Tested | Audio CD playback, MusicBrainz + cover art, FLAC ripping (`whipper`), eject, slot-loading detection |

Have another internal or external optical drive? **Please test OmaDisc with your hardware and open a Pull Request to add your model to this table!**

You can grab your drive's model info with:

```bash
lsusb
cat /sys/class/block/sr0/device/{vendor,model,rev}
```

## Remove

```bash
omarchy plugin remove io.github.fbocolowski.omadisc
```

Your ripped music under `~/Music/rips` is left untouched.

## Security

OmaDisc runs **unsandboxed** inside `omarchy-shell` as the desktop user. It never runs `sudo`, never installs packages, and never spawns a second Quickshell process. Every external command (`python3`, `mpv`, `vlc`, `celluloid`, `haruna`, `smplayer`, `audacious`, `deadbeef`, `strawberry`, `totem`, `whipper`, `abcde`, `cdparanoia`, `flac`, `udisksctl`, `eject`, `xdg-open`, `wl-copy`, `omarchy-notification-send`/`notify-send`) is validated against strict static allowlists (including `/dev/sr\d+` device validation) and executed with an argument vector rather than through a shell.

- **Network:** limited to optional HTTPS lookups to `musicbrainz.org` (same-host TLS redirects only, 1 MB response cap, total wall-clock deadlines across DNS/CONNECT/TLS/body) and `coverartarchive.org` / `archive.org` (HTTPS-only redirects, 2 MB cap, JPEG/PNG header validation), plus whatever `whipper`/`abcde` fetches during ripping. No telemetry.
- **Runtime & state files:** stored strictly in user-private (`0700`) XDG directories (`$XDG_RUNTIME_DIR/omadisc`, `$XDG_STATE_HOME/omadisc`, `$XDG_CACHE_HOME/omadisc`) with `O_NOFOLLOW` symlink checks and atomic writes.
- **UI text safety:** all disc and network metadata renders via `Text.PlainText` and tooltip values are markup-neutralized before reaching shell-owned sinks.

## Validation & Local Development

```bash
python3 tests/test_backend.py
python3 tests/test_text_rendering.py
omarchy plugin validate .
omarchy agent look plugin . --set previewPreset=playing
omarchy agent look plugin . --set previewPreset=ripping
omarchy agent look plugin . --set previewPreset=video
omarchy agent look plugin . --set previewPreset=settings
```

Install a local checkout into Omarchy:

```bash
mkdir -p ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc
cp -r manifest.json README.md LICENSE preview.png plugin ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc/
omarchy-shell shell rescanPlugins && omarchy plugin list --json
omarchy bar put io.github.fbocolowski.omadisc --section right
```

When editing `.qml` files locally, restart the shell so Qt clears its QML component cache:

```bash
omarchy restart shell
```

## License

MIT. See [LICENSE](LICENSE).
