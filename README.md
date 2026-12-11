# Omarchy Disc

A native Omarchy bar plugin that combines an **audio CD player**, **optical drive controls**, **MusicBrainz track lookup**, and **one-click FLAC ripping** in a single widget.

## Features

- **Audio CD Player** — play/pause, previous/next track, exact seeking, volume control (slider, arrows, or mouse scroll over the bar icon), and an iridescent spinning disc that follows your Omarchy theme.
- **MusicBrainz Lookup** — computes the disc's MusicBrainz DiscID directly from the kernel TOC (no extra library) and fetches album title, artist, and track names over HTTPS with local caching. Can be toggled off in settings.
- **One-Click Rip to FLAC** — rips audio CDs to tagged FLAC files under `~/Music/rips/Artist/Album/` using `whipper` (or `abcde` as fallback), with per-track progress, live collapsible log, desktop notifications, and 2-click cancel confirmation. Rip jobs run in their own process group and survive closing the popup or restarting `omarchy-shell`.
- **Data & Mixed Discs** — mounts data discs via `udisksctl`, opens them in your file manager (`xdg-open`), unmounts cleanly before ejection, and supports closing open trays.
- **Configurable Bar Visibility** — show `always`, only when an optical `drive` is connected (default), or only when `media` is inserted.
- **Live Translations** — ships English (`en`) and Brazilian Portuguese (`pt-BR`) catalogs via Omarchy's `Translations`.

## Controls

| Action | Control |
| --- | --- |
| Play or pause | `Space`, Play button, or middle-click the bar icon |
| Previous / next track | `←` / `→` or skip buttons |
| Seek | Click or drag the progress slider |
| Volume | Volume slider, `↑` / `↓`, or scroll over the bar icon |
| Rip to FLAC / Cancel rip | `F` or Rip / Cancel button (press twice to confirm cancel) |
| Toggle rip log | `L` or Log button |
| Refresh drive status | `R` |
| Eject / close tray | Eject / Close tray button |
| Browse data disc | Open files button |
| Close popup | `Esc` or click outside |

## Settings

Configured on the `fbocolowski.omarchy-disc` widget entry in `~/.config/omarchy/shell.json` (or via Omarchy bar settings):

| Setting | Default | Description |
| --- | --- | --- |
| `visibility` | `"drive"` | `"always"`, `"drive"` (only when drive connected), or `"media"` (only when disc inserted). |
| `musicbrainzLookup` | `true` | Fetch album, artist, and track titles from `https://musicbrainz.org` using the disc TOC. |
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
cp -r . ~/.config/omarchy/plugins/fbocolowski.omarchy-disc
omarchy bar put fbocolowski.omarchy-disc --section right
```

## Security

Omarchy Disc runs unsandboxed inside `omarchy-shell` as the desktop user. It executes `python3`, `mpv`, `whipper`/`abcde`, `udisksctl`, `eject`, `xdg-open`, `wl-copy`, and `omarchy-notification-send`/`notify-send` using argument vectors (never shell interpolation). Network access is limited to optional MusicBrainz HTTPS lookups (same-host TLS redirects only, 1 MB response cap). All disc and network strings render as `Text.PlainText` and tooltip values are markup-neutralized.

## License

MIT. See [LICENSE](LICENSE).
