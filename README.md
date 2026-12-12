# OmaDisc

![OmaDisc](preview.png)

A native Omarchy bar plugin that combines an **audio CD player**, **optical drive controls**, **MusicBrainz metadata & album cover art**, and **one-click FLAC ripping** in a single widget.

## Inspiration & Credits

This project was directly inspired by two MIT-licensed Omarchy plugins and combines the best ideas from both into a single unified optical-drive widget:

- **[Disc Deck (`HakataMike/disc_deck_omarchy`)](https://github.com/HakataMike/disc_deck_omarchy)** — inspired the player-first visual design, iridescent spinning disc artwork, direct Linux `ioctl` drive/TOC inspection, `mpv` CDDA IPC playback, data-disc mount/eject controls, and Qt offscreen plain-text security tests.
- **[Rip And Burn (`scottharvey/ripandburn`)](https://github.com/scottharvey/ripandburn)** — inspired the one-click FLAC ripping workflow (`whipper`/`abcde`), MusicBrainz DiscID lookup, hardened process-group job lifecycle that survives shell restarts, `pidfd`-verified cancellation, USB drive debouncing, and non-privileged click-to-copy setup hints.

## Features

- **Audio CD Player** — play/pause, previous/next track, exact seeking, volume percentage indicator (adjusted via `↑`/`↓` or scroll), live audio format/quality readout (`CDDA PCM · 16-bit / 44.1 kHz · 1411 kbps`), and an iridescent spinning disc that follows your Omarchy theme (including transparent and vertical bars).
- **MusicBrainz & Cover Art** — computes the disc's MusicBrainz DiscID directly from the kernel TOC (no `libdiscid` required), fetches album title, artist, and track names from `musicbrainz.org`, and downloads front cover art from `coverartarchive.org` with local caching. Can be toggled off in settings.
- **One-Click Rip to FLAC** — rips audio CDs to tagged FLAC files under `~/Music/rips/Artist/Album/` using `whipper` (or `abcde` as fallback), with per-track progress, diagnostics & rip log drawer, desktop notifications, and 2-click cancel confirmation. Rip jobs run in their own process group and survive closing the popup or restarting `omarchy-shell`.
- **Optical Drives & Data Discs** — supports both tray and slot-loading drives (e.g. Apple SuperDrive), mounts data discs via `udisksctl`, opens them in your file manager (`xdg-open`), and cleanly stops playback and unmounts before ejection.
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

- **Playback & Drive:** `mpv` (with CDDA support), `udisksctl`, `eject`, `xdg-open`, `wl-copy`
- **Ripping:** `whipper` (or `abcde`), `cdparanoia`, `flac`

If your user cannot access `/dev/sr*`, add yourself to the `optical` group and log out and back in:

```bash
sudo usermod -aG optical $USER
```

## Usage & Controls

Click the disc icon on the bar to open the player popup. Insert an audio CD and press Play, click a track, or press `F` to rip to FLAC.

| Action | Control |
| --- | --- |
| Play or pause | `Space`, Play button, or middle-click the bar icon |
| Previous / next track | `←` / `→` or skip buttons |
| Seek | Click or drag the progress slider |
| Volume | `↑` / `↓`, scroll over the bar icon, or scroll over the `%` indicator |
| Rip to FLAC / Cancel rip | `F` or Rip / Cancel button (press twice to confirm cancel) |
| Toggle diagnostics & rip log | `L` or Log button |
| Refresh drive & metadata | `R` or `󰑐` header button |
| Eject / close tray | Eject / Close tray button (tray-only drives) |
| Browse data disc | Open files button |
| Close popup | `Esc` or click outside |

## Settings

Configured on the `io.github.fbocolowski.omadisc` widget entry in `~/.config/omarchy/shell.json` (or via Omarchy bar settings):

| Setting | Default | Description |
| --- | --- | --- |
| `visibility` | `"drive"` | `"always"`, `"drive"` (only when drive connected), or `"media"` (only when disc inserted). |
| `musicbrainzLookup` | `true` | Fetch album, artist, track titles (`musicbrainz.org`) and front cover art (`coverartarchive.org`) from the disc TOC. |
| `ripDir` | `""` | Custom rip destination folder (blank defaults to `~/Music/rips`). |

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

OmaDisc runs **unsandboxed** inside `omarchy-shell` as the desktop user. It never runs `sudo`, never installs packages, and never spawns a second Quickshell process. Every external command (`python3`, `mpv`, `whipper`/`abcde`, `udisksctl`, `eject`, `xdg-open`, `wl-copy`, `omarchy-notification-send`/`notify-send`) is executed with an argument vector rather than through a shell.

- **Network:** limited to optional HTTPS lookups to `musicbrainz.org` (same-host TLS redirects only, 1 MB response cap) and `coverartarchive.org` / `archive.org` (HTTPS-only redirects, 2 MB cap, JPEG/PNG header validation), plus whatever `whipper`/`abcde` fetches during ripping. No telemetry.
- **Runtime & state files:** stored strictly in user-private (`0700`) XDG directories (`$XDG_RUNTIME_DIR/omadisc`, `$XDG_STATE_HOME/omadisc`, `$XDG_CACHE_HOME/omadisc`) with `O_NOFOLLOW` symlink checks and atomic writes.
- **UI text safety:** all disc and network metadata renders via `Text.PlainText` and tooltip values are markup-neutralized before reaching shell-owned sinks.

## Validation & Local Development

```bash
python3 tests/test_backend.py
python3 tests/test_text_rendering.py
omarchy plugin validate .
omarchy agent look plugin . --set previewPreset=playing
omarchy agent look plugin . --set previewPreset=ripping
```

Install a local checkout into Omarchy:

```bash
mkdir -p ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc
cp -r manifest.json README.md LICENSE plugin ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc/
omarchy-shell shell rescanPlugins && omarchy plugin list --json
omarchy bar put io.github.fbocolowski.omadisc --section right
```

When editing `.qml` files locally, restart the shell so Qt clears its QML component cache:

```bash
omarchy restart shell
```

## License

MIT. See [LICENSE](LICENSE).
