# Omarchy Disc

A native Omarchy bar plugin that combines an **audio CD player**, **optical drive controls**, **MusicBrainz metadata & album cover art**, and **one-click FLAC ripping** in a single widget.

## Inspiration & Credits

This project was directly inspired by two MIT-licensed Omarchy plugins and brings together the best ideas from both into a single unified optical-drive widget:

- **[Disc Deck (`HakataMike/disc_deck_omarchy`)](https://github.com/HakataMike/disc_deck_omarchy)** — inspired the player-first visual design, iridescent spinning disc artwork, direct Linux `ioctl` drive/TOC inspection, `mpv` CDDA IPC playback, data-disc mount/eject controls, and Qt offscreen plain-text security tests.
- **[Rip And Burn (`scottharvey/ripandburn`)](https://github.com/scottharvey/ripandburn)** — inspired the one-click FLAC ripping workflow (`whipper`/`abcde`), MusicBrainz DiscID lookup, hardened process-group job lifecycle that survives shell restarts, `pidfd`-verified cancellation, USB drive debouncing, and non-privileged click-to-copy setup hints.

## Features

- **Audio CD Player** — play/pause, previous/next track, exact seeking, volume percentage indicator (adjusted via `↑`/`↓` or scroll), live audio format/quality readout (`CDDA PCM · 16-bit / 44.1 kHz · 1411 kbps`), and an iridescent spinning disc that follows your Omarchy theme.
- **MusicBrainz & Cover Art** — computes the disc's MusicBrainz DiscID directly from the kernel TOC (no `libdiscid` required), fetches album title, artist, and track names from `musicbrainz.org`, and downloads front cover art from `coverartarchive.org` with local caching. Can be toggled off in settings.
- **One-Click Rip to FLAC** — rips audio CDs to tagged FLAC files under `~/Music/rips/Artist/Album/` using `whipper` (or `abcde` as fallback), with per-track progress, diagnostics & rip log drawer, desktop notifications, and 2-click cancel confirmation. Rip jobs run in their own process group and survive closing the popup or restarting `omarchy-shell`.
- **Optical Drives & Data Discs** — supports both tray and slot-loading drives (e.g. Apple SuperDrive), mounts data discs via `udisksctl`, opens them in your file manager (`xdg-open`), and cleanly stops playback and unmounts before ejection.
- **Configurable Bar Visibility** — show `always`, only when an optical `drive` is connected (default), or only when `media` is inserted.
- **Live Translations** — ships English (`en`) and Brazilian Portuguese (`pt-BR`) catalogs via Omarchy's `Translations`.

## Controls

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

Configured on the `fbocolowski.omarchy-disc` widget entry in `~/.config/omarchy/shell.json` (or via Omarchy bar settings):

| Setting | Default | Description |
| --- | --- | --- |
| `visibility` | `"drive"` | `"always"`, `"drive"` (only when drive connected), or `"media"` (only when disc inserted). |
| `musicbrainzLookup` | `true` | Fetch album, artist, track titles (`musicbrainz.org`) and front cover art (`coverartarchive.org`) from the disc TOC. |
| `ripDir` | `""` | Custom rip destination folder (blank defaults to `~/Music/rips`). |

## Dependencies

Playback and ripping use standard Linux CLI tools (the plugin never installs packages or runs `sudo`):

```bash
omarchy pkg add mpv whipper flac cdparanoia
```

- **Playback & Drive:** `mpv` (with CDDA support), `udisksctl`, `eject`, `xdg-open`, `wl-copy`
- **Ripping:** `whipper` (or `abcde`), `cdparanoia`, `flac`

If your user cannot access `/dev/sr*`, add yourself to the `optical` group and log back in:

```bash
sudo usermod -aG optical $USER
```

## Local Development & Install

Validate and visually inspect the plugin:

```bash
python3 tests/test_backend.py
python3 tests/test_text_rendering.py
omarchy plugin validate .
omarchy agent look plugin . --set previewPreset=playing
omarchy agent look plugin . --set previewPreset=ripping
```

Install locally into Omarchy:

```bash
mkdir -p ~/.config/omarchy/plugins/fbocolowski.omarchy-disc
cp -r manifest.json README.md LICENSE plugin ~/.config/omarchy/plugins/fbocolowski.omarchy-disc/
omarchy bar put fbocolowski.omarchy-disc --section right
```

When updating `.qml` files locally, restart the shell so Qt reloads the QML component cache:

```bash
omarchy restart shell
```

## Security

Omarchy Disc runs unsandboxed inside `omarchy-shell` as the desktop user. It executes `python3`, `mpv`, `whipper`/`abcde`, `udisksctl`, `eject`, `xdg-open`, `wl-copy`, and `omarchy-notification-send`/`notify-send` using argument vectors (never shell interpolation). Network access is limited to optional HTTPS lookups to `musicbrainz.org` (same-host TLS redirects only, 1 MB cap) and `coverartarchive.org` / `archive.org` (HTTPS-only redirects, 2 MB cap, JPEG/PNG header validation). All disc and network strings render as `Text.PlainText` and tooltip values are markup-neutralized.

## License

MIT. See [LICENSE](LICENSE).
