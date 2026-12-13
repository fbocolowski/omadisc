# OmaDisc — Project Memory & Engineering Notes

## Identity & Status
- **Name:** OmaDisc
- **Plugin ID:** `io.github.fbocolowski.omadisc`
- **Local Repo:** `/home/fbocolowski/Developer/fbocolowski/omadisc`
- **GitHub:** `https://github.com/fbocolowski/omadisc` (`git@github.com:fbocolowski/omadisc.git`, branch `master`)
- **Installed Plugin Path:** `~/.config/omarchy/plugins/io.github.fbocolowski.omadisc`
- **Marketplace Submission:** `https://github.com/omacom/omarchy-plugin-marketplace/issues/17972`
  - Validated commit: `a2e0090` (5/5 Marketplace validation passed; 0 security baseline findings; `review-required` only for click-to-copy text strings `sudo usermod -aG optical $USER` and `omarchy pkg add ...`).
  - **Important:** Avoid pushing new commits while `#17972` is awaiting `approved-and-verified`, or wait until approval and use the Marketplace's *Verify and publish a newer upstream commit* form afterward.
- **Inspired by (MIT):**
  - `HakataMike/disc_deck_omarchy` (player UI, spinning disc, `ioctl` TOC, `mpv` IPC, data discs, Qt text-safety tests)
  - `scottharvey/ripandburn` (FLAC ripping via `whipper`/`abcde`, MusicBrainz DiscID, process-group jobs, `pidfd` cancel, USB debounce, non-privileged copy-to-copy hints)

## Architecture
- **Frontend (QML / Qt 6.12 / Quickshell):**
  - `plugin/Panel.qml` — `Ui.Panel` + `WidgetButton` + `KeyboardPanel` + `PanelKeyCatcher`
  - `plugin/Disc.qml` + `plugin/disc.svg` (uses `<mask id="spindle-hole">` for true transparent center cutout)
  - `plugin/DeckButton.qml`, `plugin/DeckSlider.qml`, `plugin/PlainText.qml` (enforces `Text.PlainText`)
  - `plugin/Model.js` — pure JS helpers, `neutralizeMarkup()` for shell-owned tooltip sinks, diagnostic log builder, `previewDeckState()`
  - `plugin/i18n/en.json` & `plugin/i18n/pt-BR.json` — live translations via `Commons.Translations` (English is default; keep 100% key parity, enforced by unit test)
- **Backend (Python 3 stdlib only):** `plugin/disc_backend.py`
  - Runtime dir (`0700`): `$XDG_RUNTIME_DIR/omadisc` (`owner.lock`, `control.sock`, `mpv.sock`, `mpv.json`, `state.json`, `player.log`)
  - State dir (`0700`): `~/.local/state/omadisc` (`job.json`, `job.log`, `settings.json`, `state.lock`, `musicbrainz.json`)
  - Cache dir (`0700`): `~/.cache/omadisc/covers/<releaseId>.{jpg,png}`
  - Hardware & TOC: kernel `ioctl` (`0x5305`/`0x5306`/`0x5326`/`0x5327`/`0x5331`), multi-drive `/dev/sr*` enumeration & selection (`selectedDrive`), ISO9660/mounted video disc detection (`VIDEO_TS` DVD, `BDMV` Blu-ray, `MPEGAV`/`VCD`/`SVCD`), 5s USB drive-loss debounce, skips `ioctl` during active playback or ripping to prevent USB SuperDrive `D`-state stalls.
  - Metadata & Cover Art: SHA-1 MusicBrainz DiscID computed from TOC LBAs -> `https://musicbrainz.org/ws/2/discid/<id>?fmt=json&inc=recordings+artist-credits` (same-host TLS redirects, 1 MB cap, wall-clock deadline across DNS/CONNECT/TLS/body, extracts album + per-track `artist-credit`) -> `https://coverartarchive.org/release/<releaseId>/front-500` (HTTPS `archive.org` redirects, 2 MB cap, JPEG/PNG header validation), cached locally, transient error backoff + forced retry on `R`.
  - Playback: built-in `mpv cdda://` over Unix IPC socket (with `prctl(PR_SET_PDEATHSIG, SIGTERM)` and `mpv.json` tracking so shell reloads never leave orphan `mpv` processes), or external `VLC` / `Strawberry` for audio CDs; `mpv` (default) or `VLC` for video discs.
  - Ripping: configurable engine (`whipper` default when installed, `abcde`, or fast `cdparanoia + flac` with MusicBrainz tags) always saving to `<ripDir>/<Artist>/<Album>/` (default `~/Music`), `\r` + `\n` live log parsing, `start_new_session=True` so rips survive closing the popup and restarting `omarchy-shell`, `cancel` via `os.pidfd_open` + `os.killpg`.

## Tested Hardware
- **Apple USB SuperDrive (A1379)** — `Apple SuperDrive`, rev `2.00`, USB ID `05ac:1500` (slot-loading).
  - Slot-loading drives report `CDS_TRAY_OPEN` when empty; detected via `is_slot_loading_drive()` so "Close tray" is never shown and empty state displays `"No disc"` (`"Sem disco"` in `pt-BR`).
- **Dell USB Slim DVD+/-RW Drive (DW316)** — `Dell DVD+/-RW DW316`, rev `AD11`, USB ID `413c:901a` (tray-loading).

## User Design Preferences
- 3-tab popup (`Playback`, `Rip`, `Settings`, switchable via click or `1`/`2`/`3`) with Disc Deck visual style (hero artwork on right, tracklist below).
- Compact primary buttons (`Open with mpv`, `Rip to FLAC`, `Save`) match neighbor button height (`36px`, `radius: 8`); circular Play button is `40px`.
- Album cover shown in a rounded square sleeve with the spinning iridescent disc peeking out behind it (falls back to full iridescent disc when no cover).
- Per-track artist shown muted (`· Artist`) beside track title whenever it differs from the album artist (e.g., *Various Artists* compilations).
- Bar icon: **icon-only while playing** (no track number/title beside icon); show compact `Rip XX%` only while ripping.
- Volume: **percentage pill (`72%`) instead of a slider**, adjustable via `↑`/`↓` or mouse wheel (over bar icon or `%` pill).
- Show live audio format/quality during playback centered under the seek bar (`CDDA PCM · 16-bit / 44.1 kHz · 1411 kbps`).
- Empty drive label: `"No disc"` (`"Sem disco"`).
- `R` (and header `󰑐` icon): visible refresh feedback (`● REFRESHING…`) + retries drive & MusicBrainz/cover lookup.
- `L` / `l` (and `Log ▸`/`▾` toggle): toggles Playback log (positioned below tracklist) on Playback tab and Rip log (open by default) on Rip tab.
- In-popup Settings (`settings.json`): optical drive picker (shown even with 1 drive), Audio CD player (`mpv`, `VLC`, `Strawberry`), Video disc player (`mpv` default, `VLC`), Rip tool (`whipper` default, `abcde`, `cdparanoia + flac`), Rip destination (`""` -> `~/Music/<Artist>/<Album>/`), MusicBrainz toggle.
- Bar widget settings (`shell.json`): `visibility` (`always` / `drive` [default] / `media`), `musicbrainzLookup` (`true`), `ripDir` (`""` -> `~/Music`).
- Video discs (`VIDEO_TS`, `BDMV`, `VCD`) open directly with the selected video player (no extra inline player picker on Playback tab).
- Language: README & default strings in English; maintain `pt-BR` locale.
- Git workflow: small, separate atomic commits per feature/fix.

## Omarchy 4.6+ Gotchas (Important!)
1. **Qt 6.12 `Color` shadowing:** Always use `import qs.Commons as Commons` (`Commons.Color`, `Commons.Style`, `Commons.Util`, `Commons.I18n`). Never use unqualified `Color.*`.
2. **Reloading edited `.qml` files:** `omarchy-shell shell reloadPlugins` reloads JSONs and restarts subprocesses, but Qt keeps `.qml` files cached in memory (`Qt.clearComponentCache` doesn't exist on QML `Qt`). Always run **`omarchy restart shell`** after `.qml` changes. Never run `omarchy refresh shell` (that resets `shell.json`).
3. **Never name a QML property `state`:** Collides with `Item.state` — we use `deckState`.
4. **Transparent & vertical bars:** Always use `root.barForeground`, declare `fixedEdge`/`inTraySection`/`underFullscreen`/`vertical`, pause spinning under fullscreen, and keep `disc.svg`'s spindle hole transparent.
5. **Security baseline:** No `bash -c`, no `curl|sh`, no symlinks, all subprocesses via `argv`, `Text.PlainText` everywhere, `Model.neutralizeMarkup()` on tooltips.

## Verification & Local Deploy Commands
```bash
# Tests & validation
python3 tests/test_backend.py
python3 tests/test_text_rendering.py
omarchy plugin validate .
mkdir -p /tmp/qmllint-qs && ln -sfn /usr/share/omarchy/shell /tmp/qmllint-qs/qs
/usr/lib/qt6/bin/qmllint -I /tmp/qmllint-qs plugin/*.qml

# Visual bar check
omarchy agent look plugin . --set previewPreset=playing
omarchy agent look plugin . --set previewPreset=ripping

# Local deploy (outside sandbox)
rm -rf ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc
mkdir -p ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc
cp -r manifest.json README.md LICENSE preview.png plugin ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc/
rm -rf ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc/plugin/__pycache__
omarchy plugin validate ~/.config/omarchy/plugins/io.github.fbocolowski.omadisc
omarchy restart shell
```

## Future Ideas / Backlog
- Add more tested optical drives from community PRs to `README.md`.
- Optional MP3/Opus rip target format alongside lossless FLAC.
