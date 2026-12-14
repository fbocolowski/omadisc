#!/usr/bin/env python3
"""OmaDisc backend: optical-drive inspection, mpv playback, MusicBrainz + cover art, and FLAC ripping.

Standard library only. Designed for the Omarchy Quickshell plugin `io.github.fbocolowski.omadisc`.
"""
import argparse
import base64
import contextlib
import ctypes
import fcntl
import grp
import hashlib
import http.client
import io
import itertools
import json
import os
from pathlib import Path
import pwd
import re
import select
import shutil
import signal
import socket
import ssl
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "omadisc"
STATE_DIR = Path(
    os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local" / "state")
) / "omadisc"
CACHE_DIR = Path(
    os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
) / "omadisc"
COVERS_DIR = CACHE_DIR / "covers"

SETTINGS_PATH = STATE_DIR / "settings.json"
JOB_PATH = STATE_DIR / "job.json"
LOG_PATH = STATE_DIR / "job.log"
LOCK_PATH = STATE_DIR / "state.lock"
MB_CACHE_PATH = STATE_DIR / "musicbrainz.json"

DEFAULT_RIP_ROOT = Path.home() / "Music"

# MusicBrainz & Cover Art Archive limits (TLS-only, bounded responses).
MB_HOST = "musicbrainz.org"
CAA_HOST = "coverartarchive.org"
MB_MAX_BYTES = 1 << 20
COVER_MAX_BYTES = 2 << 20
MB_MAX_TITLE = 200
MB_MAX_CACHE_ENTRIES = 500
MB_TIMEOUT = 10
MB_TOTAL_TIMEOUT = 15.0
COVER_TOTAL_TIMEOUT = 15.0
MB_LOOKUP_TOTAL_TIMEOUT = 25.0
MB_MAX_WORKERS = 2
MB_RETRY_BACKOFF_SEC = 25.0
MB_USER_AGENT = "OmaDisc/2.0 ( https://github.com/fbocolowski/omadisc )"

# Rip logging & runtime bounds.
MAX_STATE_BYTES = 1 << 20
MAX_LOG_LINE = 500
MAX_LOG_BYTES = 2 << 20
LOG_TAIL_LINES = 40
PLAYER_LOG_TAIL_LINES = 25
LOG_CHUNK = 4096
MAX_JOB_SECONDS = 6 * 60 * 60
DRIVE_LOSS_GRACE_SEC = 5.0
LEAD_IN_SECTORS = 150
MULTI_SESSION_GAP_SECTORS = 11400
SECTORS_PER_SECOND = 75

# Exit codes for CLI subcommands.
EXIT_OK = 0
EXIT_OTHER = 1
EXIT_MISSING_DEPS = 2
EXIT_NO_DISC = 3
EXIT_PERMISSIONS = 4
EXIT_BUSY = 5
EXIT_CANCELLED = 6

RIP_BACKENDS = ("whipper", "abcde")
DEVICE_RE = re.compile(r"^/dev/sr\d+$")

AUDIO_PLAYERS = (
    {"id": "mpv", "label": "mpv", "binary": "mpv", "integrated": True, "pkg": "mpv"},
    {"id": "vlc", "label": "VLC", "binary": "vlc", "integrated": False, "pkg": "vlc"},
    {"id": "strawberry", "label": "Strawberry", "binary": "strawberry", "integrated": False, "pkg": "strawberry"},
)
AUDIO_PLAYER_MAP = {p["id"]: p for p in AUDIO_PLAYERS}

VIDEO_PLAYERS = (
    {"id": "mpv", "label": "mpv", "binary": "mpv", "pkg": "mpv"},
    {"id": "vlc", "label": "VLC", "binary": "vlc", "pkg": "vlc"},
)
VIDEO_PLAYER_MAP = {p["id"]: p for p in VIDEO_PLAYERS}

RIP_TOOLS = (
    {"id": "whipper", "label": "whipper"},
    {"id": "abcde", "label": "abcde"},
    {"id": "cdparanoia", "label": "cdparanoia + flac"},
)
RIP_TOOL_IDS = {t["id"] for t in RIP_TOOLS}

TRACK_PATTERN = re.compile(
    r"(Reading|Verifying) track (\d+) of (\d+).*?(\d{1,3})(?:\.\d+)?\s?%"
)
PERCENT_PATTERN = re.compile(r"(\d{1,3})(?:\.\d+)?\s?%")
PREAMBLE_PATTERN = re.compile(r"Reading (TOC|table)|Doing various tasks", re.I)
PHASE_SHARE = {"reading": 0.0, "verifying": 0.5}
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


# --- Private state & atomic JSON helpers ------------------------------------

def private_dir(path: Path) -> Path:
    """Ensure directory is owned by current user with mode 0700 and not a symlink."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"{path} is not a directory")
        if info.st_uid != os.getuid():
            raise ValueError(f"{path} is not owned by this user")
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            raise ValueError(f"{path} is writable by others")
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o700)
    finally:
        os.close(fd)
    return path


def read_json(path: Path, fallback):
    """Read a bounded JSON dict, refusing symlinks or foreign files."""
    try:
        private_dir(path.parent)
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except (OSError, ValueError):
        return fallback
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            return fallback
        if info.st_size > MAX_STATE_BYTES:
            os.close(fd)
            return fallback
        with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_SH)
            try:
                value = json.loads(handle.read(MAX_STATE_BYTES))
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except (OSError, ValueError, json.JSONDecodeError):
        return fallback
    return value if isinstance(value, dict) else fallback


def write_json(path: Path, value: dict) -> None:
    """Atomically and durably replace a JSON file inside a verified private dir."""
    directory = private_dir(path.parent)
    tmp = directory / f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp), str(path))
        dir_fd = os.open(str(directory), os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def write_bytes_atomic(path: Path, data: bytes) -> None:
    directory = private_dir(path.parent)
    tmp = directory / f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


@contextlib.contextmanager
def state_lock():
    """Exclusive lock across read-modify-write transitions of job/settings state."""
    private_dir(STATE_DIR)
    fd = os.open(str(LOCK_PATH), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


def read_settings() -> dict:
    return read_json(SETTINGS_PATH, {})


def update_settings(**values) -> None:
    try:
        with state_lock():
            settings = read_settings()
            settings.update(values)
            write_json(SETTINGS_PATH, settings)
    except (OSError, ValueError):
        pass


def normalize_rip_dir(raw: str) -> str:
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        return ""
    return text


def load_config(default_musicbrainz: bool = True) -> dict:
    """Load persisted user configuration from settings.json with strict allowlist validation."""
    raw = read_settings()
    selected_drive = str(raw.get("selectedDrive") or "").strip()
    if selected_drive and not DEVICE_RE.fullmatch(selected_drive):
        selected_drive = ""

    audio_player = str(raw.get("audioPlayer") or "mpv").strip().lower()
    if audio_player not in AUDIO_PLAYER_MAP:
        audio_player = "mpv"

    video_player = str(raw.get("videoPlayer") or "mpv").strip().lower()
    if video_player not in VIDEO_PLAYER_MAP:
        video_player = "mpv"

    rip_tool = str(raw.get("ripTool") or "").strip().lower()
    if rip_tool not in RIP_TOOL_IDS:
        rip_tool = default_rip_tool()

    rip_dir = normalize_rip_dir(raw.get("ripDir", ""))
    musicbrainz = bool(raw.get("musicbrainz", default_musicbrainz))
    return {
        "selectedDrive": selected_drive,
        "audioPlayer": audio_player,
        "videoPlayer": video_player,
        "ripTool": rip_tool,
        "ripDir": rip_dir,
        "musicbrainz": musicbrainz,
    }


def save_config(updates: dict, default_musicbrainz: bool = True) -> dict:
    """Validate and persist user configuration updates to settings.json."""
    clean = {}
    if "selectedDrive" in updates:
        val = str(updates.get("selectedDrive") or "").strip()
        if val and not DEVICE_RE.fullmatch(val):
            raise ValueError("Invalid optical drive device path.")
        clean["selectedDrive"] = val
    if "audioPlayer" in updates:
        val = str(updates.get("audioPlayer") or "mpv").strip().lower()
        if val not in AUDIO_PLAYER_MAP:
            raise ValueError("Unsupported audio player.")
        clean["audioPlayer"] = val
    if "videoPlayer" in updates:
        val = str(updates.get("videoPlayer") or "mpv").strip().lower()
        if val not in VIDEO_PLAYER_MAP:
            raise ValueError("Unsupported video player.")
        clean["videoPlayer"] = val
    if "ripTool" in updates:
        val = str(updates.get("ripTool") or "").strip().lower()
        if val not in RIP_TOOL_IDS:
            raise ValueError("Unsupported rip tool.")
        clean["ripTool"] = val
    if "ripDir" in updates:
        raw_dir = str(updates.get("ripDir") or "").strip()
        if "\x00" in raw_dir:
            raise ValueError("Invalid rip destination path.")
        clean["ripDir"] = raw_dir
    if "musicbrainz" in updates:
        clean["musicbrainz"] = bool(updates.get("musicbrainz"))
    if clean:
        update_settings(**clean)
    return load_config(default_musicbrainz=default_musicbrainz)


def effective_rip_root(override: str = "", config: dict = None) -> Path:
    raw = normalize_rip_dir(override)
    if not raw:
        cfg = config if isinstance(config, dict) else load_config()
        raw = normalize_rip_dir(cfg.get("ripDir", ""))
    return Path(os.path.expanduser(raw)) if raw else DEFAULT_RIP_ROOT


def has_cdparanoia() -> str:
    for name in ("cdparanoia", "cd-paranoia"):
        if shutil.which(name):
            return name
    return ""


def detect_audio_players() -> list:
    return [
        {
            "id": p["id"],
            "label": p["label"],
            "binary": p["binary"],
            "integrated": p["integrated"],
            "installed": bool(shutil.which(p["binary"])),
        }
        for p in AUDIO_PLAYERS
    ]


def detect_video_players() -> list:
    return [
        {
            "id": p["id"],
            "label": p["label"],
            "binary": p["binary"],
            "installed": bool(shutil.which(p["binary"])),
        }
        for p in VIDEO_PLAYERS
    ]


def detect_rip_tools() -> list:
    cdpara = bool(has_cdparanoia())
    has_flac = bool(shutil.which("flac"))
    has_whipper = bool(shutil.which("whipper")) and cdpara and has_flac
    has_abcde = bool(shutil.which("abcde")) and cdpara and has_flac
    has_fast = cdpara and has_flac
    availability = {
        "whipper": has_whipper,
        "abcde": has_abcde,
        "cdparanoia": has_fast,
    }
    return [
        {"id": t["id"], "label": t["label"], "installed": availability[t["id"]]}
        for t in RIP_TOOLS
    ]


def default_rip_tool() -> str:
    """Default to whipper if installed, else abcde, else cdparanoia + flac, else whipper."""
    if shutil.which("whipper"):
        return "whipper"
    if shutil.which("abcde"):
        return "abcde"
    if has_cdparanoia() and shutil.which("flac"):
        return "cdparanoia"
    return "whipper"


def detect_folder_picker() -> str:
    for tool in ("zenity", "kdialog"):
        if shutil.which(tool):
            return tool
    return ""


def resolve_video_player(requested: str = "mpv") -> str:
    req = str(requested or "mpv").strip().lower()
    if req in VIDEO_PLAYER_MAP and shutil.which(VIDEO_PLAYER_MAP[req]["binary"]):
        return req
    if req in VIDEO_PLAYER_MAP:
        return req
    for p in VIDEO_PLAYERS:
        if shutil.which(p["binary"]):
            return p["id"]
    return "mpv"


def resolve_rip_tool(requested: str = "") -> str:
    req = str(requested or "").strip().lower()
    if req in RIP_TOOL_IDS:
        return req
    return default_rip_tool()


def open_log_append():
    private_dir(STATE_DIR)
    fd = os.open(str(LOG_PATH), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        os.close(fd)
        raise ValueError(f"Refusing to write to {LOG_PATH}")
    return os.fdopen(fd, "ab", buffering=0)


def rotate_log(force: bool = False) -> None:
    try:
        if LOG_PATH.exists() and (force or LOG_PATH.stat().st_size > MAX_LOG_BYTES):
            os.replace(str(LOG_PATH), str(LOG_PATH) + ".1")
    except OSError:
        pass


def _tail_log_file(path: Path, parent: Path, max_lines: int) -> list:
    suffix = max_lines * (MAX_LOG_LINE + 8)
    try:
        private_dir(parent)
        fd = os.open(str(path), os.O_RDONLY | os.O_NOFOLLOW)
    except (OSError, ValueError):
        return []
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            return []
        if info.st_size > suffix:
            os.lseek(fd, -suffix, os.SEEK_END)
        data = os.read(fd, suffix)
    except OSError:
        return []
    finally:
        os.close(fd)
    return [line for line in data.decode("utf-8", "replace").splitlines() if line.strip()][-max_lines:]


def log_lines() -> list:
    return _tail_log_file(LOG_PATH, STATE_DIR, LOG_TAIL_LINES)


def player_log_lines() -> list:
    return _tail_log_file(RUNTIME / "player.log", RUNTIME, PLAYER_LOG_TAIL_LINES)


def append_player_log(message: str) -> None:
    try:
        private_dir(RUNTIME)
        path = RUNTIME / "player.log"
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            os.close(fd)
            return
        with os.fdopen(fd, "ab", buffering=0) as handle:
            stamp = time.strftime("%H:%M:%S")
            handle.write(f"[{stamp}] {message}\n".encode("utf-8", "replace"))
    except (OSError, ValueError):
        pass


def iter_bounded_lines(stream, limit: int):
    """Yield lines capped at `limit` bytes, handling both \\n and \\r live progress updates."""
    buffer = bytearray()
    overlong = False
    while True:
        chunk = stream.read(LOG_CHUNK)
        if not chunk:
            break
        for byte in chunk:
            if byte in (0x0A, 0x0D):
                if buffer:
                    yield bytes(buffer) + b"\n"
                    buffer.clear()
                overlong = False
            elif not overlong:
                buffer.append(byte)
                if len(buffer) >= limit:
                    yield bytes(buffer) + b"...\n"
                    buffer.clear()
                    overlong = True
    if buffer:
        yield bytes(buffer) + b"\n"


# --- Hardware inspection & TOC / MusicBrainz DiscID -------------------------

def decode_mount(value: str) -> str:
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), value)


def read_udev_props(sys_item: Path) -> dict:
    props = {}
    try:
        dev_num = (sys_item / "dev").read_text().strip()
        udev = Path("/run/udev/data/b" + dev_num)
        if udev.exists():
            for line in udev.read_text(errors="replace").splitlines():
                if line.startswith("E:") and "=" in line:
                    key, value = line[2:].split("=", 1)
                    props[key] = value
    except OSError:
        pass
    return props


def is_slot_loading_drive(model: str, capabilities: int = -1) -> bool:
    """Detect slot-loading optical drives (e.g. Apple SuperDrive) that have no motorized tray."""
    lower = (model or "").lower()
    if "superdrive" in lower or "slot" in lower:
        return True
    if capabilities >= 0 and not (capabilities & 0x1):  # CDC_CLOSE_TRAY
        return True
    return False


def list_drives() -> list:
    items = []
    block_root = Path("/sys/class/block")
    if not block_root.exists():
        return items
    for item in sorted(block_root.glob("sr*")):
        if re.fullmatch(r"sr\d+", item.name):
            items.append(item)
    return items


def drive_info(item: Path) -> dict:
    """Return summary metadata for a single /sys/class/block/sr* optical drive."""
    path = "/dev/" + item.name
    try:
        vendor = (item / "device/vendor").read_text().strip()
    except OSError:
        vendor = ""
    try:
        model_name = (item / "device/model").read_text().strip()
    except OSError:
        model_name = "Optical drive"
    full_model = f"{vendor} {model_name}".strip() or "Optical drive"
    props = read_udev_props(item)
    transport = props.get("ID_BUS", "").lower()
    return {
        "path": path,
        "model": full_model,
        "transport": transport,
        "slotLoading": is_slot_loading_drive(full_model),
        "hasMedia": props.get("ID_CDROM_MEDIA") == "1",
        "writable": os.access(path, os.R_OK | os.W_OK),
    }


def enumerate_drives(items: list = None) -> list:
    drive_items = list_drives() if items is None else items
    return [drive_info(item) for item in drive_items]


def select_drive(items: list, preferred_device: str = ""):
    """Select the user's preferred drive if connected, else prefer media -> USB -> first."""
    if not items:
        return None
    pref = str(preferred_device or "").strip()
    if pref and DEVICE_RE.fullmatch(pref):
        target_name = pref.rsplit("/", 1)[-1]
        for item in items:
            if item.name == target_name:
                return item
    if len(items) == 1:
        return items[0]
    scored = []
    for item in items:
        props = read_udev_props(item)
        has_media = props.get("ID_CDROM_MEDIA") == "1"
        is_usb = props.get("ID_BUS", "").lower() == "usb"
        scored.append((0 if has_media else 1, 0 if is_usb else 1, item.name, item))
    scored.sort()
    return scored[0][3]


def read_toc(fd: int):
    """Read CD Table of Contents via kernel ioctl. Returns (tracks, disc_id)."""
    header = bytearray(2)
    fcntl.ioctl(fd, 0x5305, header)  # CDROMREADTOCHDR
    first, last = header
    if not 1 <= first <= last <= 99:
        raise ValueError("Invalid disc table of contents")
    entries = []
    for number in [*range(first, last + 1), 0xAA]:
        entry = bytearray(12)
        entry[0], entry[2] = number, 1  # CDROM_LBA
        fcntl.ioctl(fd, 0x5306, entry)  # CDROMREADTOCENTRY
        lba = struct.unpack_from("=i", entry, 4)[0]
        is_data = bool(entry[1] & 0x40)
        entries.append((number, lba, is_data))

    origin = entries[0][1]
    tracks = []
    for i, (number, lba, is_data) in enumerate(entries[:-1]):
        next_lba = entries[i + 1][1]
        tracks.append({
            "number": number,
            "title": f"Track {number:02d}",
            "lba": lba,
            "start": max(0.0, (lba - origin) / SECTORS_PER_SECOND),
            "duration": max(0.0, (next_lba - lba) / SECTORS_PER_SECOND),
            "audio": not is_data,
        })

    disc_id = compute_musicbrainz_disc_id(tracks, entries[-1][1])
    return tracks, disc_id


def compute_musicbrainz_disc_id(tracks: list, leadout_lba: int) -> str:
    """Compute the MusicBrainz DiscID directly from TOC LBAs (matches libdiscid)."""
    audio_tracks = [t for t in tracks if t.get("audio")]
    if not audio_tracks or leadout_lba <= 0:
        return ""
    first_num = audio_tracks[0]["number"]
    last_num = audio_tracks[-1]["number"]
    trailing_data = [t for t in tracks if not t.get("audio") and t["number"] > last_num]
    if trailing_data:
        leadout_offset = trailing_data[0]["lba"] + LEAD_IN_SECTORS - MULTI_SESSION_GAP_SECTORS
    else:
        leadout_offset = leadout_lba + LEAD_IN_SECTORS
    if leadout_offset <= 0:
        return ""

    track_offsets = [t["lba"] + LEAD_IN_SECTORS for t in audio_tracks]
    offsets = [leadout_offset] + track_offsets
    parts = [f"{first_num:02X}", f"{last_num:02X}"] + [f"{o:08X}" for o in offsets]
    parts += ["00000000"] * (100 - len(offsets))
    digest = hashlib.sha1("".join(parts).encode("ascii")).digest()
    return (
        base64.b64encode(digest)
        .decode("ascii")
        .replace("+", ".")
        .replace("/", "_")
        .replace("=", "-")
    )


def current_username() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return os.environ.get("USER", "")


def in_optical_group() -> bool:
    try:
        group = grp.getgrnam("optical")
    except KeyError:
        return False
    if group.gr_gid in os.getgroups():
        return True
    return current_username() in group.gr_mem


def missing_tools(audio_player: str = "mpv", rip_tool: str = "") -> dict:
    """Report missing playback and rip tools separately so one never blocks the other."""
    play_missing = []
    player_spec = AUDIO_PLAYER_MAP.get(str(audio_player or "mpv").lower(), AUDIO_PLAYER_MAP["mpv"])
    if not shutil.which(player_spec["binary"]):
        play_missing.append(player_spec["pkg"])

    rip_missing = []
    tool = resolve_rip_tool(rip_tool)
    cdpara = bool(has_cdparanoia())
    has_flac = bool(shutil.which("flac"))
    if tool == "whipper":
        if not shutil.which("whipper"):
            rip_missing.append("whipper")
        if not cdpara:
            rip_missing.append("cdparanoia")
        if not has_flac:
            rip_missing.append("flac")
    elif tool == "abcde":
        if not shutil.which("abcde"):
            rip_missing.append("abcde")
        if not cdpara:
            rip_missing.append("cdparanoia")
        if not has_flac:
            rip_missing.append("flac")
    else:
        if not cdpara:
            rip_missing.append("cdparanoia")
        if not has_flac:
            rip_missing.append("flac")

    return {"play": play_missing, "rip": rip_missing}


def find_mountpoint(device_path: str) -> str:
    try:
        for line in Path("/proc/self/mountinfo").read_text().splitlines():
            left, _, right = line.partition(" - ")
            fields = right.split()
            if len(fields) > 1 and fields[1] == device_path:
                return decode_mount(left.split()[4])
    except OSError:
        pass
    return ""


def _classify_video_entries(names) -> str:
    upper = {str(n).upper() for n in names}
    if "VIDEO_TS" in upper:
        return "dvd"
    if "BDMV" in upper:
        return "bluray"
    if "MPEGAV" in upper or "VCD" in upper or "SVCD" in upper:
        return "vcd"
    return ""


def detect_video_dir(mountpoint: str) -> str:
    """Detect DVD-Video (VIDEO_TS), Blu-ray (BDMV), or VCD/SVCD in a mounted disc root."""
    if not mountpoint:
        return ""
    try:
        with os.scandir(mountpoint) as entries:
            names = [entry.name for entry in itertools.islice(entries, 128)]
        return _classify_video_entries(names)
    except OSError:
        return ""


def parse_iso9660_root_names(pvd: bytes, root_dir: bytes) -> list:
    """Extract top-level directory/file names from ISO9660 root directory bytes."""
    if len(pvd) < 190 or pvd[0] != 1 or pvd[1:7] != b"CD001\x01":
        return []
    names = []
    pos = 0
    total = len(root_dir)
    while pos < total:
        rec_len = root_dir[pos]
        if rec_len == 0:
            next_sector = ((pos // 2048) + 1) * 2048
            if next_sector <= pos or next_sector >= total:
                break
            pos = next_sector
            continue
        if pos + 33 > total or pos + rec_len > total:
            break
        name_len = root_dir[pos + 32]
        if pos + 33 + name_len <= pos + rec_len and name_len > 0:
            raw_name = root_dir[pos + 33 : pos + 33 + name_len]
            if raw_name not in (b"\x00", b"\x01"):
                text = raw_name.decode("ascii", "ignore").split(";")[0].rstrip(".")
                if text:
                    names.append(text)
        pos += rec_len
    return names


def detect_video_iso9660(fd: int) -> str:
    """Inspect ISO9660 root directory directly on an unmounted optical disc fd."""
    if fd < 0:
        return ""
    try:
        pvd = os.pread(fd, 2048, 16 * 2048)
        if len(pvd) < 190 or pvd[0] != 1 or pvd[1:7] != b"CD001\x01":
            return ""
        extent_lba = struct.unpack_from("<I", pvd, 158)[0]
        data_len = struct.unpack_from("<I", pvd, 166)[0]
        if extent_lba <= 0 or extent_lba > 0x1000000 or data_len <= 0:
            return ""
        read_len = min(data_len, 65536)
        root_dir = os.pread(fd, read_len, extent_lba * 2048)
        return _classify_video_entries(parse_iso9660_root_names(pvd, root_dir))
    except OSError:
        return ""


def detect_video_format(fd: int, mountpoint: str) -> str:
    fmt = detect_video_dir(mountpoint)
    if fmt:
        return fmt
    return detect_video_iso9660(fd)


def probe(skip_ioctl: bool = False, previous: dict = None, preferred_device: str = "") -> dict:
    """Inspect the selected optical drive and inserted disc, plus list all connected drives."""
    items = list_drives()
    drives = enumerate_drives(items)
    item = select_drive(items, preferred_device=preferred_device)
    state = {
        "present": bool(item),
        "path": "",
        "model": "",
        "transport": "",
        "slotLoading": False,
        "writable": False,
        "opticalGroup": in_optical_group(),
        "drives": drives,
        "kind": "none",
        "videoFormat": "",
        "status": "disconnected",
        "title": "No drive connected",
        "artist": "",
        "discId": "",
        "releaseId": "",
        "coverPath": "",
        "tracks": [],
        "total": 0.0,
        "mountpoint": "",
        "error": "",
    }
    if item is None:
        return state

    path = "/dev/" + item.name
    try:
        vendor = (item / "device/vendor").read_text().strip()
    except OSError:
        vendor = ""
    try:
        model_name = (item / "device/model").read_text().strip()
    except OSError:
        model_name = "Optical drive"
    full_model = f"{vendor} {model_name}".strip() or "Optical drive"
    props = read_udev_props(item)
    transport = props.get("ID_BUS", "").lower()
    writable = os.access(path, os.R_OK | os.W_OK)

    state.update(
        path=path,
        model=full_model,
        transport=transport,
        slotLoading=is_slot_loading_drive(full_model),
        writable=writable,
        title="No disc",
        status="empty",
    )

    if skip_ioctl and previous and previous.get("path") == path:
        # If udev explicitly reports media was removed while idle/playing, reflect empty state.
        if props and props.get("ID_CDROM_MEDIA") == "0" and previous.get("status") == "ready":
            return state
        for key in (
            "slotLoading", "kind", "videoFormat", "status", "title", "artist",
            "discId", "releaseId", "coverPath", "tracks", "total", "mountpoint",
        ):
            state[key] = previous.get(key, state[key])
        return state

    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        try:
            try:
                caps = fcntl.ioctl(fd, 0x5331, 0)  # CDROM_GET_CAPABILITY
                state["slotLoading"] = is_slot_loading_drive(full_model, caps)
            except OSError:
                pass

            drive_status = fcntl.ioctl(fd, 0x5326, 0)  # CDSL_CURRENT
            if drive_status != 4:
                mapped = {1: "empty", 2: "tray", 3: "reading"}.get(drive_status, "empty")
                # Slot-loading drives (e.g. Apple SuperDrive) report CDS_TRAY_OPEN when empty.
                if mapped == "tray" and state["slotLoading"]:
                    mapped = "empty"
                state["status"] = mapped
                state["title"] = {
                    "tray": "Tray is open",
                    "reading": "Reading disc…",
                }.get(mapped, "No disc")
                return state

            disc_type = fcntl.ioctl(fd, 0x5327, 0)
            state["status"] = "ready"
            state["kind"] = "audio" if disc_type == 100 else "data"

            if disc_type in (100, 105):
                tracks, disc_id = read_toc(fd)
                state["tracks"] = tracks
                state["discId"] = disc_id
                if any(t["audio"] for t in tracks):
                    state["kind"] = "audio" if disc_type == 100 else "mixed"
                state["total"] = round(sum(t["duration"] for t in tracks), 2)

            mountpoint = find_mountpoint(path)
            state["mountpoint"] = mountpoint

            if state["kind"] == "data":
                video_fmt = detect_video_format(fd, mountpoint)
                if video_fmt:
                    state["kind"] = "video"
                    state["videoFormat"] = video_fmt

            if state["kind"] == "video":
                fallback_title = {
                    "dvd": "Video DVD",
                    "bluray": "Blu-ray Disc",
                    "vcd": "Video CD",
                }.get(state["videoFormat"], "Video disc")
            elif state["kind"] in ("audio", "mixed"):
                fallback_title = "Audio CD"
            else:
                fallback_title = "Data disc"

            label = props.get("ID_FS_LABEL", "").replace("_", " ").strip()
            state["title"] = label or fallback_title
        finally:
            os.close(fd)
    except PermissionError:
        state.update(
            status="error",
            writable=False,
            error="Permission denied. Add your user to the optical group.",
        )
    except (OSError, ValueError) as exc:
        state.update(status="reading", title="Disc not ready", error=str(exc))

    return state


# --- MusicBrainz & Cover Art Archive lookup (HTTPS-only, cached) ------------

class _BoundedRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTPS-only redirect handler that propagates a total monotonic deadline."""

    max_redirections = 5
    max_repeats = 2

    def _allowed_target(self, parts) -> bool:
        return False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parts = urllib.parse.urlsplit(newurl)
        if parts.scheme != "https" or not self._allowed_target(parts):
            return None
        deadline = getattr(req, "_deadline", None)
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Download deadline exceeded")
            cur = getattr(req, "timeout", None)
            req.timeout = min(cur, remaining) if isinstance(cur, (int, float)) else remaining
        # Close the 3xx response so urllib does not drain an unbounded redirect body.
        if fp is not None:
            try:
                fp.close()
            except Exception:
                pass
        new = urllib.request.HTTPRedirectHandler.redirect_request(
            self, req, fp, code, msg, headers, newurl
        )
        if new is not None and deadline is not None:
            new._deadline = deadline
        return new


class _SameHostRedirects(_BoundedRedirectHandler):
    def _allowed_target(self, parts) -> bool:
        return parts.hostname == MB_HOST


class _CoverArtRedirects(_BoundedRedirectHandler):
    """Cover Art Archive redirects over HTTPS to archive.org / *.archive.org."""

    def _allowed_target(self, parts) -> bool:
        host = (parts.hostname or "").lower()
        return host == CAA_HOST or host == "archive.org" or host.endswith(".archive.org")


class _DeadlineReader(io.RawIOBase):
    """RawIOBase wrapper around SocketIO enforcing a monotonic wall-clock deadline."""

    def __init__(self, raw, sock, deadline: float):
        self._raw = raw
        self._sock = sock
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b):
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Download deadline exceeded")
        try:
            self._sock.settimeout(max(0.001, min(MB_TIMEOUT, remaining)))
        except OSError:
            pass
        n = self._raw.readinto(b)
        if time.monotonic() > self._deadline:
            raise TimeoutError("Download deadline exceeded")
        return n

    def close(self) -> None:
        try:
            self._raw.close()
        finally:
            super().close()


class _DeadlineHTTPResponse(http.client.HTTPResponse):
    """HTTPResponse whose status, headers, and body reads all obey a wall-clock deadline."""

    def __init__(self, sock, debuglevel=0, method=None, url=None, deadline: float = None):
        super().__init__(sock, debuglevel=debuglevel, method=method, url=url)
        self._deadline = deadline
        if deadline is not None and self.fp is not None:
            raw = self.fp.detach()
            self.fp = io.BufferedReader(_DeadlineReader(raw, sock, deadline))


def _resolve_host_bounded(host: str, port: int, deadline: float) -> list:
    """Resolve host:port to getaddrinfo tuples without outliving the monotonic deadline."""
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Download deadline exceeded")
    for family in (socket.AF_INET, socket.AF_INET6):
        try:
            socket.inet_pton(family, host)
            return socket.getaddrinfo(
                host, port, family, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST
            )
        except OSError:
            continue

    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "resolve",
        "--",
        str(host),
        str(int(port)),
    ]
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    try:
        stdout, _ = proc.communicate(timeout=remaining)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        raise TimeoutError("Download deadline exceeded") from exc
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass

    if time.monotonic() > deadline:
        raise TimeoutError("Download deadline exceeded")
    if proc.returncode != 0:
        raise socket.gaierror(f"Could not resolve {host}")
    try:
        items = json.loads(stdout[:65536].decode("utf-8", "replace"))
    except (ValueError, json.JSONDecodeError) as exc:
        raise socket.gaierror(f"Invalid resolver output for {host}") from exc
    if not isinstance(items, list) or not items:
        raise socket.gaierror(f"Could not resolve {host}")

    result = []
    for item in items[:32]:
        if isinstance(item, list) and len(item) == 5 and isinstance(item[4], list):
            result.append(
                (int(item[0]), int(item[1]), int(item[2]), str(item[3]), tuple(item[4]))
            )
    if not result:
        raise socket.gaierror(f"Could not resolve {host}")
    return result


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection enforcing a single monotonic deadline across DNS, connect, proxy, TLS, headers, and body."""

    def __init__(self, host, port=None, *args, deadline: float = None, **kwargs):
        self._deadline = deadline
        super().__init__(host, port, *args, **kwargs)
        if deadline is not None:
            self.response_class = self._make_response
            self._create_connection = self._deadline_create_connection

    def _remaining(self) -> float:
        remaining = self._deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Download deadline exceeded")
        return remaining

    def _make_response(self, sock, debuglevel=0, method=None, url=None):
        return _DeadlineHTTPResponse(
            sock, debuglevel=debuglevel, method=method, url=url, deadline=self._deadline
        )

    def _deadline_create_connection(
        self, address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None
    ):
        if self._deadline is None:
            return socket.create_connection(address, timeout, source_address)
        host, port = address
        infos = _resolve_host_bounded(host, port, self._deadline)
        last_exc = None
        for af, socktype, proto, _, sa in infos:
            remaining = self._remaining()
            sock = None
            try:
                sock = socket.socket(af, socktype, proto)
                sock.settimeout(min(MB_TIMEOUT, remaining))
                if source_address:
                    sock.bind(source_address)
                sock.connect(sa)
                return sock
            except OSError as exc:
                last_exc = exc
                if sock is not None:
                    sock.close()
                if time.monotonic() >= self._deadline:
                    raise TimeoutError("Download deadline exceeded") from exc
        if last_exc is not None:
            raise last_exc
        raise OSError("getaddrinfo returns an empty list")

    def connect(self):
        if self._deadline is None:
            return super().connect()
        self.timeout = min(MB_TIMEOUT, self._remaining())
        try:
            http.client.HTTPConnection.connect(self)
            server_hostname = self._tunnel_host if self._tunnel_host else self.host
            wrapped = self._context.wrap_socket(
                self.sock,
                server_hostname=server_hostname,
                do_handshake_on_connect=False,
            )
            self.sock = wrapped
            wrapped.setblocking(False)
            while True:
                remaining = self._remaining()
                try:
                    wrapped.do_handshake()
                    break
                except ssl.SSLWantReadError:
                    readable, _, _ = select.select([wrapped], [], [], remaining)
                    if not readable:
                        raise TimeoutError("Download deadline exceeded")
                except ssl.SSLWantWriteError:
                    _, writable, _ = select.select([], [wrapped], [], remaining)
                    if not writable:
                        raise TimeoutError("Download deadline exceeded")
            wrapped.settimeout(min(MB_TIMEOUT, self._remaining()))
        except BaseException:
            self.close()
            raise

    def send(self, data):
        if self._deadline is not None:
            remaining = self._remaining()
            if self.sock is not None:
                self.sock.settimeout(min(MB_TIMEOUT, remaining))
        super().send(data)
        if self._deadline is not None and time.monotonic() > self._deadline:
            raise TimeoutError("Download deadline exceeded")

    def getresponse(self):
        if self._deadline is not None:
            remaining = self._remaining()
            if self.sock is not None:
                self.sock.settimeout(min(MB_TIMEOUT, remaining))
        return super().getresponse()


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler that passes req._deadline down to _DeadlineHTTPSConnection."""

    def https_open(self, req):
        return self.do_open(
            _DeadlineHTTPSConnection,
            req,
            context=self._context,
            deadline=getattr(req, "_deadline", None),
        )


MB_OPENER = urllib.request.build_opener(_DeadlineHTTPSHandler(), _SameHostRedirects())
CAA_OPENER = urllib.request.build_opener(_DeadlineHTTPSHandler(), _CoverArtRedirects())


def _set_response_timeout(resp, timeout: float) -> None:
    """Tighten the underlying socket timeout on an HTTPResponse if available."""
    fp = getattr(resp, "fp", None)
    raw = getattr(fp, "raw", None)
    sock = getattr(raw, "_sock", None)
    if sock is not None and hasattr(sock, "settimeout"):
        try:
            sock.settimeout(max(0.001, min(MB_TIMEOUT, timeout)))
        except OSError:
            pass


def _read_response_bounded(resp, max_bytes: int, deadline: float, chunk_size: int = 16384) -> bytes:
    """Read up to max_bytes + 1 bytes from resp without exceeding the monotonic deadline."""
    chunks = []
    total = 0
    limit = max_bytes + 1
    reader = getattr(resp, "read1", None) or resp.read
    while total < limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Download deadline exceeded")
        _set_response_timeout(resp, remaining)
        want = min(chunk_size, limit - total)
        part = reader(want)
        if not part:
            break
        chunks.append(part)
        total += len(part)
    if time.monotonic() > deadline:
        raise TimeoutError("Download deadline exceeded")
    return b"".join(chunks)


def clean_mb_text(value, limit: int = MB_MAX_TITLE) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


def _extract_artist_credit(credits) -> str:
    if not isinstance(credits, list):
        return ""
    pieces = []
    for item in credits[:16]:
        if isinstance(item, dict):
            name = item.get("name") or (
                item.get("artist", {}).get("name")
                if isinstance(item.get("artist"), dict)
                else ""
            )
            if name:
                pieces.append(str(name))
                if item.get("joinphrase"):
                    pieces.append(str(item["joinphrase"]))
    return clean_mb_text("".join(pieces))


def parse_musicbrainz_payload(payload: dict, expected_tracks: int, disc_id: str = "") -> dict:
    """Extract releaseId, album title, artist credit, cover availability, track titles, and per-track artists."""
    if not isinstance(payload, dict):
        return {}
    releases = payload.get("releases")
    if not isinstance(releases, list) or not releases:
        return {}

    # Prefer a release that has front cover art if multiple releases match the same DiscID.
    chosen = None
    for rel in releases[:25]:
        if not isinstance(rel, dict):
            continue
        if chosen is None:
            chosen = rel
        caa = rel.get("cover-art-archive")
        if isinstance(caa, dict) and caa.get("front"):
            chosen = rel
            break
    if chosen is None:
        return {}

    release_id = str(chosen.get("id") or "").strip()
    if not UUID_RE.match(release_id):
        release_id = ""

    caa = chosen.get("cover-art-archive")
    has_front = bool(isinstance(caa, dict) and caa.get("front"))

    album = clean_mb_text(chosen.get("title", ""))
    artist = _extract_artist_credit(chosen.get("artist-credit"))

    titles = []
    track_artists = []
    media = chosen.get("media")
    if isinstance(media, list):
        fallback_tracks = []
        fallback_artists = []
        count_matched = []
        count_matched_artists = []
        for medium in media[:16]:
            if not isinstance(medium, dict):
                continue
            tracks = medium.get("tracks")
            if not isinstance(tracks, list) or not tracks:
                continue
            extracted = []
            extracted_artists = []
            for t in tracks[:99]:
                if not isinstance(t, dict):
                    continue
                extracted.append(clean_mb_text(t.get("title", "")))
                t_artist = _extract_artist_credit(t.get("artist-credit"))
                if not t_artist and isinstance(t.get("recording"), dict):
                    t_artist = _extract_artist_credit(t["recording"].get("artist-credit"))
                extracted_artists.append(t_artist)
            if not fallback_tracks:
                fallback_tracks = extracted
                fallback_artists = extracted_artists
            discs = medium.get("discs")
            if disc_id and isinstance(discs, list) and any(
                isinstance(d, dict) and d.get("id") == disc_id for d in discs
            ):
                titles = extracted
                track_artists = extracted_artists
                break
            if expected_tracks and len(extracted) == expected_tracks and not count_matched:
                count_matched = extracted
                count_matched_artists = extracted_artists
        if not titles:
            titles = count_matched or fallback_tracks
            track_artists = count_matched_artists or fallback_artists

    return {
        "releaseId": release_id,
        "hasCover": has_front,
        "album": album,
        "artist": artist,
        "titles": titles,
        "trackArtists": track_artists,
    }


def _valid_image_bytes(data: bytes) -> str:
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    return ""


def fetch_cover_art(release_id: str, deadline: float = None) -> str:
    """Download and cache front cover art for a MusicBrainz release ID. Returns local path or ''."""
    if not release_id or not UUID_RE.match(release_id):
        return ""
    try:
        private_dir(COVERS_DIR)
    except (OSError, ValueError):
        return ""

    for ext in (".jpg", ".png"):
        existing = COVERS_DIR / f"{release_id}{ext}"
        if existing.is_file() and existing.stat().st_size > 100:
            return str(existing)

    if deadline is None:
        deadline = time.monotonic() + COVER_TOTAL_TIMEOUT

    for size in ("front-500", "front-250"):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        url = f"https://{CAA_HOST}/release/{release_id}/{size}"
        req = urllib.request.Request(url, headers={"User-Agent": MB_USER_AGENT})
        req._deadline = deadline
        try:
            with CAA_OPENER.open(req, timeout=min(MB_TIMEOUT, remaining)) as resp:
                final = urllib.parse.urlsplit(resp.geturl())
                host = (final.hostname or "").lower()
                if final.scheme != "https" or not (
                    host == CAA_HOST or host == "archive.org" or host.endswith(".archive.org")
                ):
                    continue
                data = _read_response_bounded(resp, COVER_MAX_BYTES, deadline)
            if not data or len(data) > COVER_MAX_BYTES:
                continue
            ext = _valid_image_bytes(data)
            if not ext:
                continue
            dest = COVERS_DIR / f"{release_id}{ext}"
            write_bytes_atomic(dest, data)
            return str(dest)
        except urllib.error.HTTPError as exc:
            try:
                exc.close()
            except Exception:
                pass
            continue
        except Exception:
            continue
    return ""


def fetch_musicbrainz(disc_id: str, expected_tracks: int = 0, deadline: float = None) -> tuple:
    """Look up album/artist/track titles + cover art. Returns (meta_dict, status, note)."""
    if not disc_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", disc_id):
        return {}, "idle", ""

    overall_deadline = (
        deadline if deadline is not None else time.monotonic() + MB_LOOKUP_TOTAL_TIMEOUT
    )

    cache = read_json(MB_CACHE_PATH, {})
    cached = cache.get(disc_id)
    if (
        isinstance(cached, dict)
        and "titles" in cached
        and "trackArtists" in cached
        and cached.get("releaseId")
    ):
        cover_path = str(cached.get("coverPath") or "")
        if cover_path and not Path(cover_path).is_file():
            cover_path = ""
        if not cover_path and cached.get("hasCover", True):
            cover_deadline = min(overall_deadline, time.monotonic() + COVER_TOTAL_TIMEOUT)
            cover_path = fetch_cover_art(cached["releaseId"], deadline=cover_deadline)
            if cover_path:
                cached["coverPath"] = cover_path
                try:
                    with state_lock():
                        full_cache = read_json(MB_CACHE_PATH, {})
                        full_cache[disc_id] = cached
                        write_json(MB_CACHE_PATH, full_cache)
                except (OSError, ValueError):
                    pass
        return (
            {
                "releaseId": str(cached.get("releaseId", "")),
                "hasCover": bool(cached.get("hasCover")),
                "coverPath": cover_path,
                "album": clean_mb_text(cached.get("album", "")),
                "artist": clean_mb_text(cached.get("artist", "")),
                "titles": [clean_mb_text(t) for t in list(cached.get("titles") or [])[:99]],
                "trackArtists": [clean_mb_text(a) for a in list(cached.get("trackArtists") or [])[:99]],
            },
            "found",
            "Loaded from cache",
        )

    mb_deadline = min(overall_deadline, time.monotonic() + MB_TOTAL_TIMEOUT)
    remaining = mb_deadline - time.monotonic()
    if remaining <= 0:
        return {}, "error", "MusicBrainz lookup timed out"

    url = f"https://{MB_HOST}/ws/2/discid/{disc_id}?fmt=json&inc=recordings+artist-credits"
    req = urllib.request.Request(url, headers={"User-Agent": MB_USER_AGENT})
    req._deadline = mb_deadline
    try:
        with MB_OPENER.open(req, timeout=min(MB_TIMEOUT, remaining)) as resp:
            final = urllib.parse.urlsplit(resp.geturl())
            if final.scheme != "https" or final.hostname != MB_HOST:
                return {}, "error", "MusicBrainz redirect rejected"
            raw = _read_response_bounded(resp, MB_MAX_BYTES, mb_deadline)
        if len(raw) > MB_MAX_BYTES:
            return {}, "error", "MusicBrainz response too large"
        payload = json.loads(raw.decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        code = exc.code
        try:
            exc.close()
        except Exception:
            pass
        if code == 404:
            return {}, "not-found", "Disc not listed in MusicBrainz"
        return {}, "error", f"MusicBrainz HTTP {code}"
    except TimeoutError:
        return {}, "error", "MusicBrainz lookup timed out"
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            return {}, "error", "MusicBrainz lookup timed out"
        return {}, "error", f"MusicBrainz lookup failed: {exc}"
    except Exception as exc:
        return {}, "error", f"MusicBrainz lookup failed: {exc}"

    parsed = parse_musicbrainz_payload(payload, expected_tracks, disc_id=disc_id)
    if not parsed:
        return {}, "not-found", "No release metadata found"

    cover_path = ""
    if parsed.get("releaseId") and parsed.get("hasCover", True):
        cover_deadline = min(overall_deadline, time.monotonic() + COVER_TOTAL_TIMEOUT)
        cover_path = fetch_cover_art(parsed["releaseId"], deadline=cover_deadline)
    parsed["coverPath"] = cover_path

    try:
        with state_lock():
            cache = read_json(MB_CACHE_PATH, {})
            if len(cache) >= MB_MAX_CACHE_ENTRIES:
                cache.pop(next(iter(cache)), None)
            cache[disc_id] = parsed
            write_json(MB_CACHE_PATH, cache)
    except (OSError, ValueError):
        pass
    note = f"Found: {parsed.get('album') or 'Unknown'}" + (" (cover cached)" if cover_path else " (no cover)")
    return parsed, "found", note


def apply_musicbrainz_metadata(state: dict, meta: dict) -> dict:
    """Return a copy of state enriched with album/artist/cover/track titles from MusicBrainz."""
    if not meta:
        return state
    updated = dict(state)
    if meta.get("album"):
        updated["title"] = meta["album"]
    if meta.get("artist"):
        updated["artist"] = meta["artist"]
    if meta.get("releaseId"):
        updated["releaseId"] = meta["releaseId"]
    if meta.get("coverPath"):
        updated["coverPath"] = meta["coverPath"]
    titles = meta.get("titles") or []
    track_artists = meta.get("trackArtists") or []
    if (titles or track_artists) and updated.get("tracks"):
        new_tracks = []
        audio_idx = 0
        for track in updated["tracks"]:
            item = dict(track)
            if item.get("audio"):
                if audio_idx < len(titles) and titles[audio_idx]:
                    item["title"] = titles[audio_idx]
                if audio_idx < len(track_artists) and track_artists[audio_idx]:
                    item["artist"] = track_artists[audio_idx]
                audio_idx += 1
            new_tracks.append(item)
        updated["tracks"] = new_tracks
    return updated


class MetadataResolver:
    """Background MusicBrainz + Cover Art resolver with bounded concurrency and retry."""

    def __init__(self, enabled: bool = True, max_workers: int = MB_MAX_WORKERS):
        self.enabled = bool(enabled)
        self.max_workers = max(1, int(max_workers))
        self._lock = threading.Lock()
        self._results = {}   # disc_id -> {"meta": dict, "status": str, "note": str, "retryAfter": float}
        self._inflight = set()
        self._pending = None  # optional (disc_id, expected_tracks) waiting for a worker slot
        self._active_workers = 0

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled)
            if not self.enabled:
                self._pending = None

    def invalidate(self, disc_id: str = "") -> None:
        """Clear failed/incomplete lookup state so refresh retries immediately."""
        with self._lock:
            if disc_id:
                entry = self._results.get(disc_id)
                if entry and (entry["status"] != "found" or not entry["meta"].get("coverPath")):
                    self._results.pop(disc_id, None)
            else:
                for key in list(self._results.keys()):
                    entry = self._results[key]
                    if entry["status"] != "found" or not entry["meta"].get("coverPath"):
                        self._results.pop(key, None)

    def _store_result_locked(
        self, disc_id: str, meta: dict, status: str, note: str, retry_after: float
    ) -> None:
        if disc_id not in self._results and len(self._results) >= MB_MAX_CACHE_ENTRIES:
            self._results.pop(next(iter(self._results)), None)
        self._results[disc_id] = {
            "meta": meta,
            "status": status,
            "note": note,
            "retryAfter": retry_after,
        }

    def _claim_pending_locked(self):
        if self._pending is None or not self.enabled:
            self._pending = None
            return None
        next_disc, next_tracks = self._pending
        self._pending = None
        entry = self._results.get(next_disc)
        now = time.monotonic()
        fresh = entry is not None and (entry["status"] == "found" or now < entry["retryAfter"])
        if next_disc in self._inflight or fresh:
            return None
        self._inflight.add(next_disc)
        return (next_disc, next_tracks)

    def _run_worker(self, initial_disc: str, initial_tracks: int) -> None:
        current = (initial_disc, initial_tracks)
        counted = True
        try:
            while current is not None:
                disc_id, expected_tracks = current
                try:
                    meta, status, note = fetch_musicbrainz(disc_id, expected_tracks)
                except Exception as exc:
                    meta, status, note = {}, "error", f"MusicBrainz lookup failed: {exc}"
                retry_after = 0.0
                if status == "error":
                    retry_after = time.monotonic() + MB_RETRY_BACKOFF_SEC
                elif status == "not-found":
                    retry_after = time.monotonic() + 300.0
                with self._lock:
                    self._store_result_locked(disc_id, meta, status, note, retry_after)
                    self._inflight.discard(disc_id)
                    current = self._claim_pending_locked()
                    if current is None:
                        self._active_workers = max(0, self._active_workers - 1)
                        counted = False
        finally:
            if counted:
                with self._lock:
                    if current is not None:
                        self._inflight.discard(current[0])
                    self._active_workers = max(0, self._active_workers - 1)

    def get_or_start(self, disc_id: str, expected_tracks: int) -> tuple:
        """Returns (meta_dict_or_None, status_str, note_str)."""
        if not disc_id:
            return None, "idle", ""
        now = time.monotonic()
        start_worker = False
        with self._lock:
            if not self.enabled:
                return None, "disabled", "MusicBrainz lookup disabled in settings"
            entry = self._results.get(disc_id)
            if entry is not None:
                if entry["status"] == "found":
                    return entry["meta"], entry["status"], entry["note"]
                if now < entry["retryAfter"]:
                    return None, entry["status"], entry["note"]
            if disc_id in self._inflight:
                return None, "loading", "Looking up MusicBrainz & cover art…"
            if self._active_workers < self.max_workers:
                self._active_workers += 1
                self._inflight.add(disc_id)
                if self._pending is not None and self._pending[0] == disc_id:
                    self._pending = None
                start_worker = True
            else:
                self._pending = (disc_id, expected_tracks)

        if start_worker:
            try:
                threading.Thread(
                    target=self._run_worker,
                    args=(disc_id, expected_tracks),
                    daemon=True,
                ).start()
            except Exception:
                with self._lock:
                    self._inflight.discard(disc_id)
                    self._active_workers = max(0, self._active_workers - 1)
                raise
        return None, "loading", "Looking up MusicBrainz & cover art…"


# --- Process verification & Rip job bookkeeping -----------------------------

def process_identity(pid: int):
    """Return (comm, starttime, pgrp) from /proc/<pid>/stat, or None if gone."""
    try:
        data = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None
    end = data.rfind(")")
    start = data.find("(")
    if end < 0 or start < 0 or end < start:
        return None
    comm = data[start + 1 : end]
    fields = data[end + 2 :].split()
    if len(fields) < 20:
        return None
    return comm, fields[19], fields[2]


def job_process_verified(job: dict) -> bool:
    pid = job.get("pid")
    pgid = job.get("pgid")
    if not pid or not pgid:
        return False
    identity = process_identity(pid)
    if identity is None:
        return False
    comm, starttime, pgrp = identity
    if str(starttime) != str(job.get("startTime", "")):
        return False
    if str(pgrp) != str(pgid) or str(pid) != str(pgid):
        return False
    if job.get("comm") and comm != job.get("comm"):
        return False
    return True


def open_backend_handle(job: dict):
    """Pin the rip backend PID with a pidfd after verifying starttime/pgrp/comm."""
    try:
        pid = int(job.get("backendPid") or 0)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        handle = os.pidfd_open(pid, 0)
    except (OSError, ValueError):
        return None
    identity = process_identity(pid)
    if (
        identity is None
        or str(identity[1]) != str(job.get("backendStartTime", ""))
        or str(identity[2]) != str(pid)
        or (job.get("backendComm") and identity[0] != job.get("backendComm"))
    ):
        os.close(handle)
        return None
    return handle


def backend_alive(handle: int) -> bool:
    try:
        signal.pidfd_send_signal(handle, 0)
        return True
    except (ProcessLookupError, OSError):
        return False


def job_identity(job: dict) -> tuple:
    return (str(job.get("pid", "")), str(job.get("startTime", "")))


def set_job(state: str, **extra) -> dict:
    identity = process_identity(os.getpid())
    job = {
        "state": state,
        "pgid": os.getpgrp(),
        "pid": os.getpid(),
        "comm": identity[0] if identity else "",
        "startTime": identity[1] if identity else "",
        "updatedAt": int(time.time()),
        "seen": False,
    }
    job.update(extra)
    try:
        with state_lock():
            write_json(JOB_PATH, job)
    except (OSError, ValueError):
        pass
    return job


def update_job(**values) -> None:
    try:
        with state_lock():
            job = read_json(JOB_PATH, {})
            job.update(values)
            job["updatedAt"] = int(time.time())
            write_json(JOB_PATH, job)
    except (OSError, ValueError):
        pass


def finish_job(expected: dict, **values) -> bool:
    try:
        with state_lock():
            current = read_json(JOB_PATH, {})
            if job_identity(current) != job_identity(expected):
                return False
            current.update(values)
            current["updatedAt"] = int(time.time())
            write_json(JOB_PATH, current)
            return True
    except (OSError, ValueError):
        return False


def current_rip_state() -> dict:
    """Read current rip job state, reconciling any crashed process under state_lock."""
    try:
        with state_lock():
            job = read_json(JOB_PATH, {})
            jstate = str(job.get("state", "idle"))
            if jstate == "running" and not job_process_verified(job):
                if job.get("cancelRequested"):
                    jstate = "cancelled"
                    job["lastError"] = ""
                else:
                    jstate = "failed"
                    job.setdefault("lastError", "Rip process ended unexpectedly")
                job["state"] = jstate
                job["updatedAt"] = int(time.time())
                write_json(JOB_PATH, job)
    except (OSError, ValueError):
        job = read_json(JOB_PATH, {})
        jstate = str(job.get("state", "idle"))

    settings = read_settings()
    config = load_config()
    last_rip_dir = str(settings.get("lastRipDir", ""))
    if last_rip_dir and not Path(last_rip_dir).is_dir():
        last_rip_dir = ""

    return {
        "state": jstate,
        "progress": job.get("progress"),
        "track": int(job.get("track") or 0),
        "trackTotal": int(job.get("trackTotal") or 0),
        "trackPhase": str(job.get("trackPhase", "")),
        "trackProgress": int(job.get("trackProgress") or 0),
        "outputDir": str(job.get("outputDir", "")),
        "lastError": str(job.get("lastError", "")),
        "seen": bool(job.get("seen")),
        "endedAt": int(job.get("updatedAt", 0) or 0),
        "lastRipDir": last_rip_dir,
        "ripDir": str(effective_rip_root(config=config)),
        "tool": str(job.get("tool", "")),
        "log": log_lines(),
    }


def rip_is_running() -> bool:
    job = read_json(JOB_PATH, {})
    return job.get("state") == "running" and job_process_verified(job)


def notify(title: str, body: str, urgent: bool = False) -> None:
    if shutil.which("omarchy-notification-send") and not urgent:
        cmd = ["omarchy-notification-send", title, body]
    elif shutil.which("notify-send"):
        cmd = ["notify-send", "-a", "OmaDisc"]
        if urgent:
            cmd += ["-u", "critical"]
        cmd += [title, body]
    else:
        return
    try:
        subprocess.run(cmd, check=False, timeout=4, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        pass


def fake_rip_enabled() -> bool:
    return os.environ.get("OMADISC_FAKE_RIP", "") not in ("", "0")


def fake_rip_command() -> list:
    try:
        tracks = max(1, int(os.environ.get("OMADISC_FAKE_TRACKS", "2")))
    except ValueError:
        tracks = 2
    code = (
        "import time\n"
        f"for t in range(1, {tracks + 1}):\n"
        f"    print(f'Reading track {{t}} of {tracks} ... 50%', flush=True); time.sleep(0.2)\n"
        f"    print(f'Reading track {{t}} of {tracks} ... 100%', flush=True); time.sleep(0.2)\n"
        f"    print(f'Verifying track {{t}} of {tracks} ... 100%', flush=True); time.sleep(0.2)\n"
    )
    return [sys.executable, "-u", "-c", code]


class RipRunner:
    """Runs the rip backend in its own session so cancel cleanly kills the entire tree."""

    def __init__(self):
        self.child = None
        self.cancelled = False
        self.timed_out = False

    def __enter__(self):
        try:
            os.setpgrp()
        except OSError:
            pass
        signal.signal(signal.SIGTERM, self._on_signal)
        signal.signal(signal.SIGINT, self._on_signal)
        signal.signal(signal.SIGALRM, self._on_deadline)
        signal.alarm(MAX_JOB_SECONDS)
        return self

    def __exit__(self, *_exc):
        signal.alarm(0)
        self.stop_backend()
        return False

    def _on_signal(self, _signum, _frame):
        self.cancelled = True
        self.stop_backend()

    def _on_deadline(self, _signum, _frame):
        self.timed_out = True
        self.stop_backend()

    def stop_backend(self) -> None:
        child = self.child
        if child is None or child.poll() is not None:
            return
        leader = child.pid
        for sig, grace in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            try:
                os.killpg(leader, sig)
            except (OSError, ProcessLookupError):
                return
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline:
                if child.poll() is not None:
                    try:
                        os.killpg(leader, signal.SIGKILL)
                    except (OSError, ProcessLookupError):
                        pass
                    return
                time.sleep(0.05)

    def run(self, command: list, cwd: str) -> tuple:
        private_dir(STATE_DIR)
        rotate_log()
        log = open_log_append()
        log_bytes = os.fstat(log.fileno()).st_size
        try:
            log.write(f"\n$ {' '.join(command)}\n".encode("utf-8", "replace"))
            try:
                self.child = subprocess.Popen(
                    command,
                    cwd=cwd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    text=False,
                    bufsize=0,
                )
                identity = process_identity(self.child.pid)
                update_job(
                    backendPid=self.child.pid,
                    backendStartTime=identity[1] if identity else "",
                    backendComm=identity[0] if identity else "",
                )
            except OSError as exc:
                log.write(f"failed to start: {exc}\n".encode("utf-8", "replace"))
                return 127, str(exc)

            last_progress = None
            last_logged = ""
            tail = ""
            seen_track = False
            for raw in iter_bounded_lines(self.child.stdout, MAX_LOG_LINE):
                line = raw.decode("utf-8", "replace")
                stripped = line.strip()
                if stripped and stripped != last_logged:
                    last_logged = stripped
                    if log_bytes + len(raw) > MAX_LOG_BYTES:
                        log.close()
                        rotate_log(force=True)
                        log = open_log_append()
                        log_bytes = 0
                    log.write(raw)
                    log_bytes += len(raw)
                tail = stripped or tail

                track_match = TRACK_PATTERN.search(line)
                if track_match:
                    seen_track = True
                    phase = track_match.group(1).lower()
                    number = int(track_match.group(2))
                    total = max(1, int(track_match.group(3)))
                    percent = max(0, min(100, int(track_match.group(4))))
                    share = PHASE_SHARE.get(phase, 0.0) + (percent / 100.0) * 0.5
                    overall = int(min(100, ((number - 1) + share) / total * 100))
                    current = (number, phase, percent)
                    if current != last_progress:
                        last_progress = current
                        update_job(
                            progress=overall,
                            track=number,
                            trackTotal=total,
                            trackPhase=phase,
                            trackProgress=percent,
                        )
                    continue

                if PREAMBLE_PATTERN.search(line):
                    if last_progress != "preparing":
                        last_progress = "preparing"
                        update_job(progress=None, trackPhase="preparing")
                    continue

                fallback = PERCENT_PATTERN.search(line)
                if fallback and not seen_track:
                    percent = max(0, min(100, int(fallback.group(1))))
                    if percent != last_progress:
                        last_progress = percent
                        update_job(progress=percent)

            self.child.wait()
            return self.child.returncode, tail
        finally:
            try:
                log.close()
            except OSError:
                pass


def newest_rip_subdir(root: Path, since: float) -> str:
    newest = ""
    newest_at = since
    for current, _dirs, files in os.walk(str(root)):
        if not any(name.lower().endswith((".flac", ".wav")) for name in files):
            continue
        try:
            stamp = os.stat(current).st_mtime
        except OSError:
            continue
        if stamp >= newest_at:
            newest_at = stamp
            newest = current
    return newest


def sanitize_filename(name: str, fallback: str = "Unknown") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(name or "")).strip(" .")
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    cleaned = re.sub(r"_+", "_", cleaned)[:120].strip(" ._")
    return cleaned or fallback


def allocate_unique_album_dir(out_root: Path, artist: str, album: str, max_attempts: int = 1000) -> Path:
    """Atomically create a new <out_root>/<Artist>/<Album>[ (N)] folder without overwriting existing rips."""
    artist_dir = out_root / sanitize_filename(artist, "Unknown Artist")
    if artist_dir.is_symlink():
        raise OSError(f"Refusing to rip through symlinked directory: {artist_dir}")
    artist_dir.mkdir(parents=True, exist_ok=True)
    album_base = sanitize_filename(album, "Unknown Album")
    for attempt in range(1, max_attempts + 1):
        name = album_base if attempt == 1 else f"{album_base} ({attempt})"
        candidate = artist_dir / name
        try:
            candidate.mkdir(exist_ok=False)
            return candidate
        except FileExistsError:
            continue
    raise FileExistsError(f"Too many existing rip folders for {album_base}")


def run_fast_rip(runner: RipRunner, device: str, out_root: Path, state: dict) -> tuple:
    """Fast rip using cdparanoia + flac with cached MusicBrainz tags when available."""
    cdpara_bin = has_cdparanoia()
    if not cdpara_bin or not shutil.which("flac"):
        return 127, "cdparanoia and flac are required for fast rip mode"

    enriched = dict(state)
    disc_id = state.get("discId", "")
    if disc_id:
        cache = read_json(MB_CACHE_PATH, {})
        cached = cache.get(disc_id)
        if isinstance(cached, dict) and cached.get("titles"):
            enriched = apply_musicbrainz_metadata(state, cached)

    audio_tracks = [t for t in enriched.get("tracks", []) if t.get("audio")]
    if not audio_tracks:
        return 1, "No audio tracks found on disc"

    album = str(enriched.get("title") or "Unknown Album")
    artist = str(enriched.get("artist") or "Unknown Artist")
    try:
        album_dir = allocate_unique_album_dir(out_root, artist, album)
    except OSError as exc:
        return 1, str(exc)

    total = len(audio_tracks)
    seen_names = set()
    completed = False
    try:
        with tempfile.TemporaryDirectory(prefix=".omadisc-tmp-", dir=str(album_dir)) as tmp_dir:
            tmp_root = Path(tmp_dir)
            for idx, track in enumerate(audio_tracks, start=1):
                if runner.cancelled or runner.timed_out:
                    return 1, "Rip interrupted"

                t_num = int(track.get("number") or idx)
                t_title = str(track.get("title") or f"Track {t_num:02d}")
                wav_path = tmp_root / f"track-{idx:02d}.wav"
                base_stem = f"{t_num:02d} - {sanitize_filename(t_title, f'Track {t_num:02d}')}"
                flac_path = album_dir / f"{base_stem}.flac"
                suffix = 2
                while flac_path.name.lower() in seen_names or flac_path.exists():
                    flac_path = album_dir / f"{base_stem} ({suffix}).flac"
                    suffix += 1
                seen_names.add(flac_path.name.lower())

                overall_start = int(((idx - 1) / total) * 100)
                update_job(
                    progress=overall_start,
                    track=idx,
                    trackTotal=total,
                    trackPhase="reading",
                    trackProgress=0,
                )
                code, tail = runner.run(
                    [cdpara_bin, "-d", device, str(t_num), str(wav_path)],
                    cwd=str(album_dir),
                )
                if code != 0 or runner.cancelled or runner.timed_out:
                    wav_path.unlink(missing_ok=True)
                    return code or 1, tail or f"cdparanoia failed on track {t_num}"

                overall_mid = int((((idx - 1) + 0.5) / total) * 100)
                update_job(
                    progress=overall_mid,
                    track=idx,
                    trackTotal=total,
                    trackPhase="verifying",
                    trackProgress=50,
                )
                t_artist = str(track.get("artist") or artist or "")
                flac_cmd = [
                    "flac", "--best", "--silent",
                    f"-T=TITLE={t_title}",
                    f"-T=ALBUM={album}",
                    f"-T=TRACKNUMBER={t_num:02d}",
                    f"-T=TRACKTOTAL={total:02d}",
                ]
                if t_artist:
                    flac_cmd.append(f"-T=ARTIST={t_artist}")
                if artist:
                    flac_cmd.append(f"-T=ALBUMARTIST={artist}")
                flac_cmd += ["-o", str(flac_path), str(wav_path)]
                code, tail = runner.run(flac_cmd, cwd=str(album_dir))
                wav_path.unlink(missing_ok=True)
                if code != 0 or runner.cancelled or runner.timed_out:
                    return code or 1, tail or f"flac failed on track {t_num}"

                overall_done = int((idx / total) * 100)
                update_job(
                    progress=overall_done,
                    track=idx,
                    trackTotal=total,
                    trackPhase="verifying",
                    trackProgress=100,
                )
        completed = True
        return 0, str(album_dir)
    finally:
        # Clean up album_dir only on incomplete rips where nothing was written.
        if not completed:
            with contextlib.suppress(OSError):
                album_dir.rmdir()


def write_abcde_config(out_root: Path) -> Path:
    """Write a private abcde config enforcing <out_root>/<Artist>/<Album>/<Track> - <Title>.flac."""
    directory = private_dir(STATE_DIR)
    conf = directory / "abcde.conf"
    quoted_root = "'" + str(out_root).replace("'", "'\\''") + "'"
    content = (
        f"OUTPUTDIR={quoted_root}\n"
        "OUTPUTFORMAT='${ARTISTFILE}/${ALBUMFILE}/${TRACKNUM} - ${TRACKFILE}'\n"
        "VAOUTPUTFORMAT='Various Artists/${ALBUMFILE}/${TRACKNUM} - ${ARTISTFILE} - ${TRACKFILE}'\n"
    )
    write_bytes_atomic(conf, content.encode("utf-8"))
    return conf


def cmd_rip(args) -> int:
    if rip_is_running():
        print("A rip job is already running.", file=sys.stderr)
        return EXIT_BUSY

    config = load_config()
    requested_tool = (getattr(args, "tool", None) or config.get("ripTool") or "").strip().lower()
    if requested_tool not in RIP_TOOL_IDS:
        requested_tool = default_rip_tool()

    state = {}
    if not fake_rip_enabled():
        missing = missing_tools(rip_tool=requested_tool)["rip"]
        if missing:
            print("Missing tools: " + ", ".join(missing), file=sys.stderr)
            return EXIT_MISSING_DEPS
        preferred = args.device or config.get("selectedDrive", "")
        state = probe(preferred_device=preferred)
        if not state["present"]:
            print("No optical drive connected.", file=sys.stderr)
            return EXIT_NO_DISC
        if not state["writable"]:
            print("No access to drive — add your user to the optical group.", file=sys.stderr)
            return EXIT_PERMISSIONS
        if state["kind"] not in ("audio", "mixed"):
            print("Insert an audio CD to rip.", file=sys.stderr)
            return EXIT_NO_DISC
        device = args.device or state["path"]
    else:
        device = args.device or "/dev/null"

    out_root = effective_rip_root(override=args.out or "", config=config)
    out_root.mkdir(parents=True, exist_ok=True)
    started = time.time()
    active_tool = "fake" if fake_rip_enabled() else resolve_rip_tool(requested_tool)

    if fake_rip_enabled():
        command = fake_rip_command()
    elif active_tool == "whipper":
        command = [
            "whipper", "cd", "-d", device, "rip", "--unknown",
            "--output-directory", str(out_root),
            "--track-template", "%A/%d/%t - %n",
            "--disc-template", "%A/%d/%A - %d",
        ]
    elif active_tool == "abcde":
        conf_path = write_abcde_config(out_root)
        command = ["abcde", "-c", str(conf_path), "-d", device, "-o", "flac", "-N", "-x"]
    else:
        command = None

    with RipRunner() as runner:
        identity = set_job(
            "running",
            progress=None,
            device=device,
            tool=active_tool,
            outputDir="",
            track=0,
            trackTotal=0,
            trackPhase="preparing",
            trackProgress=0,
            lastError="",
        )
        notify("Ripping audio CD…", "Saving FLAC files to " + str(out_root).replace(str(Path.home()), "~"))
        if command is None:
            code, tail = run_fast_rip(runner, device, out_root, state)
        else:
            code, tail = runner.run(command, cwd=str(out_root))

        if runner.timed_out:
            finish_job(
                identity,
                state="failed",
                lastError=f"Rip exceeded {MAX_JOB_SECONDS // 3600} hours and was stopped",
            )
            notify("Rip stopped", "The rip exceeded the maximum duration.", urgent=True)
            return EXIT_OTHER
        if runner.cancelled:
            finish_job(identity, state="cancelled", lastError="")
            notify("Rip cancelled", "Partial files were left in place.")
            return EXIT_CANCELLED
        if code != 0:
            finish_job(identity, state="failed", lastError=tail or "Rip failed")
            notify("Couldn't rip CD", "Open OmaDisc to view the log.", urgent=True)
            return EXIT_OTHER

        if command is None and tail and Path(tail).is_dir():
            out_dir = tail
        else:
            out_dir = newest_rip_subdir(out_root, started) or str(out_root)
        finish_job(identity, state="done", progress=100, outputDir=out_dir, lastError="")
        if not fake_rip_enabled():
            update_settings(lastRipDir=out_dir)
        notify("Rip complete", "Saved to " + out_dir.replace(str(Path.home()), "~"))
        return EXIT_OK


def cmd_pick_rip_dir() -> int:
    """Open an optional desktop folder picker (zenity/kdialog) and persist the chosen rip folder."""
    picker = detect_folder_picker()
    if not picker:
        return EXIT_MISSING_DEPS
    current = str(effective_rip_root())
    if picker == "zenity":
        cmd = [
            "zenity", "--file-selection", "--directory",
            "--title=Select FLAC rip destination",
            f"--filename={current.rstrip('/')}/",
        ]
    else:
        cmd = ["kdialog", "--getexistingdirectory", current, "--title", "Select FLAC rip destination"]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        return EXIT_OTHER
    chosen = res.stdout.strip()
    if res.returncode == 0 and chosen and "\x00" not in chosen:
        save_config({"ripDir": chosen})
        return EXIT_OK
    return EXIT_CANCELLED


def cmd_cancel() -> int:
    job = read_json(JOB_PATH, {})
    if job.get("state") != "running":
        return EXIT_OK
    if not job_process_verified(job):
        finish_job(job, state="failed", lastError="Rip process no longer identifiable")
        return EXIT_OK

    handle = open_backend_handle(job)
    if handle is None:
        if not finish_job(job, cancelRequested=True):
            return EXIT_OK
        try:
            os.killpg(int(job["pgid"]), signal.SIGTERM)
        except (OSError, ValueError):
            pass
        finish_job(job, state="cancelled", lastError="")
        return EXIT_CANCELLED

    leader = int(job["backendPid"])
    try:
        if not finish_job(job, cancelRequested=True):
            return EXIT_OK
        for sig, grace in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
            if not backend_alive(handle):
                break
            try:
                os.killpg(leader, sig)
            except (OSError, ProcessLookupError):
                break
            deadline = time.monotonic() + grace
            while time.monotonic() < deadline and backend_alive(handle):
                time.sleep(0.05)
        still_running = backend_alive(handle)
    finally:
        os.close(handle)

    if still_running:
        finish_job(job, lastError="Could not stop the rip backend")
        return EXIT_OTHER
    finish_job(job, state="cancelled", lastError="")
    return EXIT_CANCELLED


def cmd_ack() -> int:
    job = read_json(JOB_PATH, {})
    if job.get("state") in ("done", "failed", "cancelled") and not job.get("seen"):
        update_job(seen=True)
    return EXIT_OK


# --- mpv Player controller --------------------------------------------------

def run_checked(command: list) -> None:
    result = subprocess.run(command, capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or "Drive operation failed")


def format_audio_info(codec_name, audio_params, bitrate=None, is_cdda: bool = False):
    """Build a structured codec/bit-depth/sample-rate/bitrate summary from mpv properties."""
    params = audio_params if isinstance(audio_params, dict) else {}
    sample_rate = int(params.get("samplerate") or 0)
    channels = int(params.get("channel-count") or 0)
    fmt = str(params.get("format") or "").lower()

    bit_map = {
        "u8": 8, "u8p": 8,
        "s16": 16, "s16p": 16,
        "s24": 24, "s24p": 24,
        "s32": 32, "s32p": 32,
        "float": 32, "floatp": 32,
        "double": 64, "doublep": 64,
    }
    bits = bit_map.get(fmt, 0)
    if not bits and codec_name:
        m = re.search(r"(\d+)", str(codec_name))
        if m and int(m.group(1)) in (8, 16, 24, 32, 64):
            bits = int(m.group(1))

    raw_codec = str(codec_name or "").lower()
    if raw_codec.startswith("pcm") or (is_cdda and not raw_codec):
        codec = "CDDA PCM" if is_cdda else "PCM"
    elif raw_codec:
        codec = raw_codec.upper()
    else:
        codec = ""

    bitrate_kbps = 0
    try:
        if bitrate and float(bitrate) > 0:
            bitrate_kbps = int(round(float(bitrate) / 1000.0))
    except (TypeError, ValueError):
        pass
    if not bitrate_kbps and (raw_codec.startswith("pcm") or is_cdda) and sample_rate and bits and channels:
        bitrate_kbps = int(round(sample_rate * bits * channels / 1000.0))

    parts = []
    if codec:
        parts.append(codec)
    qual = []
    if bits:
        qual.append(f"{bits}-bit")
    if sample_rate:
        khz = sample_rate / 1000.0
        khz_str = f"{khz:.1f}".rstrip("0").rstrip(".")
        qual.append(f"{khz_str} kHz")
    if qual:
        parts.append(" / ".join(qual))
    if bitrate_kbps:
        parts.append(f"{bitrate_kbps} kbps")

    if not parts:
        return None
    return {
        "codec": codec,
        "bits": bits,
        "sampleRate": sample_rate,
        "channels": channels,
        "bitrateKbps": bitrate_kbps,
        "summary": " · ".join(parts),
    }


def _child_pdeathsig() -> None:
    """Ensure child mpv receives SIGTERM immediately if the watch parent dies or is killed."""
    try:
        ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
    except OSError:
        pass


def record_mpv(pid: int) -> None:
    identity = process_identity(pid)
    data = {
        "pid": pid,
        "comm": identity[0] if identity else "mpv",
        "startTime": identity[1] if identity else "",
    }
    try:
        write_json(RUNTIME / "mpv.json", data)
    except (OSError, ValueError):
        pass


def cleanup_stale_mpv(ipc_path: Path) -> None:
    """Stop any lingering mpv instance recorded in RUNTIME/mpv.json or listening on mpv.sock."""
    # Best-effort graceful quit via existing IPC socket first.
    if ipc_path.exists():
        try:
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(0.3)
                client.connect(str(ipc_path))
                client.sendall(b'{"command":["quit"]}\n')
        except OSError:
            pass

    meta_path = RUNTIME / "mpv.json"
    meta = read_json(meta_path, {})
    try:
        pid = int(meta.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0

    if pid > 0:
        handle = None
        try:
            handle = os.pidfd_open(pid, 0)
            identity = process_identity(pid)
            same_proc = (
                identity is not None
                and str(identity[1]) == str(meta.get("startTime", ""))
                and (not meta.get("comm") or identity[0] == meta.get("comm"))
            )
            if same_proc:
                for sig, grace in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 1.0)):
                    if not backend_alive(handle):
                        break
                    try:
                        signal.pidfd_send_signal(handle, sig)
                    except (ProcessLookupError, OSError):
                        break
                    deadline = time.monotonic() + grace
                    while time.monotonic() < deadline and backend_alive(handle):
                        time.sleep(0.05)
        except (OSError, ValueError):
            pass
        finally:
            if handle is not None:
                try:
                    os.close(handle)
                except OSError:
                    pass

    try:
        meta_path.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        ipc_path.unlink(missing_ok=True)
    except OSError:
        pass


def build_audio_player_command(player_id: str, device: str, track_number: int = 1) -> list:
    """Build a strictly allowlisted argv list to launch an external audio CD player."""
    pid = str(player_id or "mpv").strip().lower()
    if pid not in AUDIO_PLAYER_MAP:
        raise ValueError("Unsupported audio player.")
    if not DEVICE_RE.fullmatch(str(device or "")):
        raise ValueError("Invalid optical drive device.")
    track = max(1, int(track_number or 1))
    binary = AUDIO_PLAYER_MAP[pid]["binary"]
    if not shutil.which(binary):
        raise ValueError(f"{AUDIO_PLAYER_MAP[pid]['label']} is not installed.")

    if pid == "vlc":
        cmd = ["vlc", f"cdda://{device}"]
        if track > 1:
            cmd.append(f":cdda-track={track}")
        return cmd
    if pid == "strawberry":
        return ["strawberry", f"cdda://{device}"]
    return ["mpv", f"--cdda-device={device}", f"--start=#{track}", "cdda://"]


def build_video_player_command(player_id: str, device: str, video_format: str = "dvd") -> list:
    """Build a strictly allowlisted argv list to open a video disc (DVD/Blu-ray/VCD)."""
    pid = resolve_video_player(player_id)
    if pid not in VIDEO_PLAYER_MAP:
        raise ValueError("Unsupported video player.")
    if not DEVICE_RE.fullmatch(str(device or "")):
        raise ValueError("Invalid optical drive device.")
    spec = VIDEO_PLAYER_MAP[pid]
    if not shutil.which(spec["binary"]):
        raise ValueError(f"{spec['label']} is not installed.")
    fmt = str(video_format or "dvd").strip().lower()

    if pid == "vlc":
        scheme = {"bluray": "bluray", "vcd": "vcd"}.get(fmt, "dvd")
        return ["vlc", f"{scheme}://{device}"]
    if pid == "mpv":
        if fmt == "bluray":
            return ["mpv", f"--bluray-device={device}", "bd://"]
        if fmt == "vcd":
            return ["mpv", f"--cdrom-device={device}", "vcd://"]
        return ["mpv", f"--dvd-device={device}", "dvd://"]
    raise ValueError("Unsupported video player.")


class Player:
    def __init__(self, resolver: MetadataResolver = None, config: dict = None):
        self.process = None
        self.loaded = False
        self.volume = 100
        self.pending = None
        self.deadline = 0
        self.error = ""
        self.ipc = RUNTIME / "mpv.sock"
        self.log = None
        self.resolver = resolver
        self.config = dict(config) if isinstance(config, dict) else load_config()

    def commands(self, commands: list, timeout: float = 1.5) -> list:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(str(self.ipc))
            for i, command in enumerate(commands):
                client.sendall((json.dumps({"command": command, "request_id": i}) + "\n").encode())
            results, buffer = {}, b""
            while len(results) < len(commands):
                data = client.recv(65536)
                if not data:
                    raise OSError("Player closed its connection")
                buffer += data
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    reply = json.loads(line)
                    if "request_id" in reply:
                        results[reply["request_id"]] = reply
            return [results[i] for i in range(len(commands))]

    def stop(self) -> None:
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.process = None
        self.loaded = False
        self.pending = None
        if self.log is not None:
            self.log.close()
            self.log = None
        cleanup_stale_mpv(self.ipc)

    def start(self, state: dict, index: int = 0) -> None:
        if rip_is_running():
            raise ValueError("Cannot play audio while ripping.")
        if not shutil.which("mpv"):
            raise ValueError("mpv is not installed.")
        tracks = state["tracks"]
        if state["kind"] not in ("audio", "mixed") or not tracks:
            raise ValueError("Insert an audio CD to play music.")
        if not 0 <= index < len(tracks) or not tracks[index]["audio"]:
            raise ValueError("This is not an audio track.")
        self.stop()
        self.error = ""
        self.log = (RUNTIME / "player.log").open("w")
        self.process = subprocess.Popen(
            [
                "mpv", "--no-config", "--no-video", "--no-terminal",
                "--idle=yes", "--pause=yes", f"--volume={self.volume}",
                f"--input-ipc-server={self.ipc}", f"--cdda-device={state['path']}",
                f"--start=#{index + 1}", "cdda://",
            ],
            stdout=self.log,
            stderr=self.log,
            preexec_fn=_child_pdeathsig,
        )
        record_mpv(self.process.pid)
        self.pending = index
        self.deadline = time.monotonic() + 30

    def snapshot(self, state: dict) -> dict:
        out = {
            "playing": False,
            "loading": False,
            "loaded": False,
            "track": 0,
            "position": 0.0,
            "volume": self.volume,
            "audioInfo": None,
        }
        if self.process is None:
            return out
        if self.process.poll() is not None:
            self.error = "The player stopped. Check the disc and try again."
            self.stop()
            return out
        out["loading"] = self.pending is not None
        try:
            props = [
                "idle-active", "pause", "chapter", "time-pos", "volume",
                "audio-codec-name", "audio-params", "audio-bitrate",
            ]
            replies = self.commands([["get_property", prop] for prop in props], timeout=0.8)
            data = {p: r.get("data") for p, r in zip(props, replies)}
            if not data["idle-active"] and data["time-pos"] is not None:
                self.loaded = True
                if self.pending is not None:
                    self.commands([["set_property", "pause", False]])
                    self.pending = None
                index = max(0, int(data["chapter"] or 0))
                tracks = state["tracks"]
                index = min(index, max(0, len(tracks) - 1))
                position = max(0.0, float(data["time-pos"]) - (tracks[index]["start"] if tracks else 0.0))
                self.volume = float(data["volume"] or 0)
                is_cdda = bool(state.get("path", "").startswith("/dev/sr"))
                audio_info = format_audio_info(
                    data.get("audio-codec-name"),
                    data.get("audio-params"),
                    data.get("audio-bitrate"),
                    is_cdda=is_cdda,
                )
                out.update(
                    loaded=True,
                    loading=False,
                    playing=not data["pause"],
                    track=index,
                    position=position,
                    volume=self.volume,
                    audioInfo=audio_info,
                )
            elif self.loaded:
                self.loaded = False
        except (OSError, ValueError):
            pass
        if self.pending is not None and time.monotonic() > self.deadline:
            self.error = "Could not read audio from this disc. Try reinserting it."
            self.stop()
            out["loading"] = False
        return out

    def action(self, request: dict, state: dict) -> None:
        action = request.get("action")
        value = request.get("value")

        if action == "config" and isinstance(value, dict):
            prev_drive = self.config.get("selectedDrive", "")
            prev_player = self.config.get("audioPlayer", "mpv")
            default_mb = self.resolver.enabled if self.resolver is not None else True
            self.config = save_config(value, default_musicbrainz=default_mb)
            if self.resolver is not None and "musicbrainz" in value:
                self.resolver.set_enabled(bool(self.config["musicbrainz"]))
            if (
                self.config.get("selectedDrive", "") != prev_drive
                or self.config.get("audioPlayer", "mpv") != prev_player
            ):
                self.stop()
        elif action == "refresh":
            if self.resolver is not None:
                self.resolver.invalidate(state.get("discId", ""))
        elif action == "volume":
            self.volume = min(100, max(0, float(value)))
            if self.process and self.ipc.exists():
                self.commands([["set_property", "volume", self.volume]])
        elif action in ("play", "track"):
            if rip_is_running():
                raise ValueError("Cannot play audio while ripping.")
            index = int(value or 0)
            audio_player = self.config.get("audioPlayer", "mpv")
            if audio_player != "mpv":
                tracks = state.get("tracks") or []
                if state.get("kind") not in ("audio", "mixed") or not tracks:
                    raise ValueError("Insert an audio CD to play music.")
                if not 0 <= index < len(tracks) or not tracks[index]["audio"]:
                    raise ValueError("This is not an audio track.")
                self.stop()
                track_num = int(tracks[index].get("number") or (index + 1))
                cmd = build_audio_player_command(audio_player, state["path"], track_num)
                append_player_log(f"Launching external player: {' '.join(cmd)}")
                subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            elif action == "play" and self.loaded:
                self.commands([["cycle", "pause"]], timeout=2.0)
            elif self.loaded and action == "track":
                if not 0 <= index < len(state["tracks"]) or not state["tracks"][index]["audio"]:
                    raise ValueError("This is not an audio track.")
                try:
                    self.commands(
                        [["set_property", "chapter", index], ["set_property", "pause", False]],
                        timeout=2.5,
                    )
                except OSError:
                    # Unresponsive mpv — cleanly replace it with a single fresh instance.
                    self.start(state, index)
            elif action == "track" or self.pending is None:
                self.start(state, index)
        elif action in ("previous", "next"):
            if self.loaded:
                direction = -1 if action == "previous" else 1
                current = self.snapshot(state)["track"]
                target = min(len(state["tracks"]) - 1, max(0, current + direction))
                self.action({"action": "track", "value": target}, state)
        elif action == "seek":
            if self.loaded:
                current = self.snapshot(state)["track"]
                track = state["tracks"][current]
                seconds = track["start"] + min(0.999, max(0.0, float(value))) * track["duration"]
                self.commands([["seek", seconds, "absolute+exact"]])
        elif action == "stop":
            self.stop()
        elif action == "open-video":
            if rip_is_running():
                raise ValueError("Cancel the active rip before opening video.")
            if not state.get("present") or not Path(state.get("path", "")).exists():
                raise ValueError("No optical drive connected.")
            if state.get("kind") != "video":
                raise ValueError("Insert a video disc (DVD, Blu-ray, or VCD) to open video.")
            requested_player = str(value or "").strip().lower() or self.config.get("videoPlayer", "mpv")
            cmd = build_video_player_command(
                requested_player,
                state["path"],
                state.get("videoFormat", "dvd"),
            )
            self.stop()
            append_player_log(f"Opening video disc: {' '.join(cmd)}")
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        elif action == "pick-rip-dir":
            if not detect_folder_picker():
                raise ValueError("No folder picker installed (zenity or kdialog). Edit the path directly.")
            subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "pick-rip-dir"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        elif action == "rip":
            if rip_is_running():
                raise ValueError("A rip job is already running.")
            rip_tool = self.config.get("ripTool") or default_rip_tool()
            if not fake_rip_enabled():
                missing = missing_tools(rip_tool=rip_tool)["rip"]
                if missing:
                    raise ValueError("Missing rip tools: " + ", ".join(missing))
                if not state["present"] or not Path(state["path"]).exists():
                    raise ValueError("No optical drive connected.")
                if not state["writable"]:
                    raise ValueError("Permission denied. Add your user to the optical group.")
                if state["kind"] not in ("audio", "mixed"):
                    raise ValueError("Insert an audio CD to rip.")
            self.stop()
            cmd = [sys.executable, str(Path(__file__).resolve()), "rip"]
            if state.get("path"):
                cmd += ["--device", state["path"]]
            out_override = ""
            if isinstance(value, str) and value.strip():
                out_override = value.strip()
            elif self.config.get("ripDir"):
                out_override = self.config["ripDir"]
            if out_override:
                cmd += ["--out", out_override]
            if rip_tool in RIP_TOOL_IDS:
                cmd += ["--tool", rip_tool]
            subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        elif action == "cancel-rip":
            cmd_cancel()
        elif action == "ack-rip":
            cmd_ack()
        elif action == "open-rips":
            target = ""
            if isinstance(value, str) and value.strip():
                candidate = Path(os.path.expanduser(value.strip()))
                if candidate.is_dir():
                    target = str(candidate)
            if not target:
                rip_info = current_rip_state()
                target = rip_info["lastRipDir"] or rip_info["ripDir"]
                Path(target).mkdir(parents=True, exist_ok=True)
            subprocess.Popen(
                ["xdg-open", target],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        elif action in ("eject", "close-tray", "open-files"):
            if rip_is_running():
                raise ValueError("Cancel the active rip before operating the drive.")
            if not state["present"] or not Path(state["path"]).exists():
                raise ValueError("The optical drive is no longer connected.")
            if action == "close-tray" and state.get("slotLoading"):
                raise ValueError("Slot-loading drives do not have a motorized tray.")
            if action == "open-files":
                if state["kind"] not in ("data", "mixed", "video"):
                    raise ValueError("This disc has no data filesystem.")
                mount = state["mountpoint"]
                if not mount:
                    run_checked(["udisksctl", "mount", "--no-user-interaction", "-b", state["path"]])
                    mount = probe(preferred_device=state["path"])["mountpoint"]
                if not mount:
                    raise ValueError("Could not find the mounted disc.")
                subprocess.Popen(
                    ["xdg-open", mount],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
            else:
                self.stop()
                if state["mountpoint"]:
                    run_checked(["udisksctl", "unmount", "--no-user-interaction", "-b", state["path"]])
                run_checked(["eject", *(["-t"] if action == "close-tray" else []), state["path"]])
        else:
            raise ValueError("Unknown player action")
        self.error = ""


# --- Daemon watch loop & client ---------------------------------------------

def save_runtime_state(snapshot: dict) -> None:
    private_dir(RUNTIME)
    temp = RUNTIME / f"state.{os.getpid()}.tmp"
    temp.write_text(json.dumps(snapshot), encoding="utf-8")
    temp.replace(RUNTIME / "state.json")


def watch(musicbrainz_enabled: bool = True) -> None:
    private_dir(RUNTIME)
    lock = (RUNTIME / "owner.lock").open("w")
    running = True

    def shutdown(*_):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)

    parent = os.getppid()
    ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
    if os.getppid() != parent:
        return

    last = ""
    while running:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            try:
                raw = (RUNTIME / "state.json").read_text(encoding="utf-8")
                if raw != last:
                    print(raw, flush=True)
                    last = raw
            except OSError:
                pass
            time.sleep(0.5)

    if not running:
        return

    control = RUNTIME / "control.sock"
    control.unlink(missing_ok=True)
    # Clean up any mpv orphaned by a previous shell reload before claiming the drive.
    cleanup_stale_mpv(RUNTIME / "mpv.sock")
    config = load_config(default_musicbrainz=musicbrainz_enabled)
    resolver = MetadataResolver(enabled=config["musicbrainz"])
    player = Player(resolver=resolver, config=config)
    ripping = rip_is_running()
    state = probe(skip_ioctl=ripping, preferred_device=player.config.get("selectedDrive", ""))
    scanned = time.monotonic()
    drive_lost_since = None

    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(control))
        os.chmod(control, 0o600)
        server.listen(8)
        try:
            while running:
                now = time.monotonic()
                # Pick up external settings updates (e.g. from async folder picker).
                disk_config = load_config(default_musicbrainz=musicbrainz_enabled)
                if disk_config != player.config:
                    prev_drive = player.config.get("selectedDrive", "")
                    player.config = disk_config
                    resolver.set_enabled(bool(disk_config["musicbrainz"]))
                    if disk_config.get("selectedDrive", "") != prev_drive:
                        player.stop()
                        scanned = 0.0

                preferred_device = player.config.get("selectedDrive", "")
                rip_info = current_rip_state()
                ripping = rip_info["state"] == "running"
                drive_busy = ripping or (player.process is not None)

                poll_interval = 2.0 if drive_busy else 3.5
                if now - scanned > poll_interval:
                    try:
                        new = probe(
                            skip_ioctl=drive_busy,
                            previous=state,
                            preferred_device=preferred_device,
                        )
                        if state["present"] and not new["present"]:
                            if drive_lost_since is None:
                                drive_lost_since = now
                            if now - drive_lost_since < DRIVE_LOSS_GRACE_SEC:
                                new = state
                            else:
                                drive_lost_since = None
                        else:
                            drive_lost_since = None

                        old_sig = (state["path"], state["kind"], state.get("discId"), len(state["tracks"]))
                        new_sig = (new["path"], new["kind"], new.get("discId"), len(new["tracks"]))
                        if new_sig != old_sig:
                            player.stop()
                            player.error = ""
                        state = new
                    except OSError:
                        state = dict(state, present=False, tracks=[], kind="none", videoFormat="", status="disconnected")
                        player.stop()
                    scanned = now

                enriched = state
                meta_status, meta_note = "idle", ""
                if state["kind"] in ("audio", "mixed") and state.get("discId"):
                    audio_count = sum(1 for t in state["tracks"] if t.get("audio"))
                    meta, meta_status, meta_note = resolver.get_or_start(state["discId"], audio_count)
                    if meta:
                        enriched = apply_musicbrainz_metadata(state, meta)

                snapshot = dict(enriched, **player.snapshot(enriched))
                snapshot["error"] = player.error or enriched["error"]
                snapshot["rip"] = rip_info
                snapshot["config"] = dict(player.config)
                snapshot["audioPlayers"] = detect_audio_players()
                snapshot["videoPlayers"] = detect_video_players()
                snapshot["ripTools"] = detect_rip_tools()
                snapshot["folderPicker"] = detect_folder_picker()
                snapshot["playerLog"] = player_log_lines()
                snapshot["missing"] = missing_tools(
                    audio_player=player.config.get("audioPlayer", "mpv"),
                    rip_tool=player.config.get("ripTool") or default_rip_tool(),
                )
                snapshot["needsOpticalGroup"] = bool(enriched["present"] and not enriched["writable"])
                snapshot["musicbrainz"] = resolver.enabled
                snapshot["metadataStatus"] = meta_status
                snapshot["metadataNote"] = meta_note

                raw = json.dumps(snapshot)
                if raw != last:
                    save_runtime_state(snapshot)
                    print(raw, flush=True)
                    last = raw

                readable, _, _ = select.select([server], [], [], 0.4)
                if not readable:
                    continue
                client, _ = server.accept()
                with client:
                    client.settimeout(1)
                    try:
                        buffer = b""
                        while b"\n" not in buffer:
                            part = client.recv(4096)
                            if not part or len(buffer) > 8192:
                                raise ValueError("Invalid control request")
                            buffer += part
                        req = json.loads(buffer.split(b"\n", 1)[0])
                        act = req.get("action")
                        # Stop playback first before ejecting, ripping, or opening video so /dev/sr* is released immediately.
                        if act in ("eject", "close-tray", "rip", "open-video"):
                            player.stop()
                        # Avoid blocking /dev/sr* with TOC ioctls while mpv is streaming audio.
                        need_probe = act in ("eject", "close-tray", "rip", "open-files", "open-video", "refresh") or (
                            act in ("play", "track") and (state.get("status") != "ready" or not state.get("tracks"))
                        )
                        if need_probe:
                            ripping_now = rip_is_running()
                            skip = ripping_now or (act == "refresh" and player.process is not None)
                            state = probe(
                                skip_ioctl=skip,
                                previous=state,
                                preferred_device=player.config.get("selectedDrive", ""),
                            )
                            scanned = time.monotonic()
                        prev_drive = player.config.get("selectedDrive", "")
                        player.action(req, state)
                        if act == "config" and player.config.get("selectedDrive", "") != prev_drive:
                            state = probe(
                                skip_ioctl=rip_is_running(),
                                previous=None,
                                preferred_device=player.config.get("selectedDrive", ""),
                            )
                            scanned = time.monotonic()
                        client.sendall(b'{"ok":true}\n')
                    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
                        player.error = str(exc)
                        client.sendall((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode())
        finally:
            player.stop()
            control.unlink(missing_ok=True)


def send_request(payload: str) -> None:
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(20)
        client.connect(str(RUNTIME / "control.sock"))
        client.sendall((payload + "\n").encode())
        print(client.recv(8192).decode().strip())


def main() -> int:
    parser = argparse.ArgumentParser(prog="disc_backend", description="OmaDisc backend")
    sub = parser.add_subparsers(dest="command")

    p_watch = sub.add_parser("watch", help="run backend daemon and stream JSON snapshots")
    p_watch.add_argument("--no-musicbrainz", action="store_true")

    sub.add_parser("probe", help="inspect drive and print JSON")

    p_req = sub.add_parser("request", help="send JSON action to the running daemon")
    p_req.add_argument("payload")

    p_rip = sub.add_parser("rip", help="rip inserted audio CD to FLAC")
    p_rip.add_argument("--device")
    p_rip.add_argument("--out")
    p_rip.add_argument("--tool")

    sub.add_parser("cancel", help="cancel active rip job")
    sub.add_parser("ack", help="mark finished rip job as seen")
    sub.add_parser("pick-rip-dir", help="open desktop folder picker for rip destination")

    p_resolve = sub.add_parser("resolve", help=argparse.SUPPRESS)
    p_resolve.add_argument("host")
    p_resolve.add_argument("port", type=int)

    args = parser.parse_args()
    cmd = args.command or "probe"
    try:
        if cmd == "watch":
            watch(musicbrainz_enabled=not args.no_musicbrainz)
            return EXIT_OK
        if cmd == "probe":
            print(json.dumps(probe(), indent=2))
            return EXIT_OK
        if cmd == "request":
            send_request(args.payload)
            return EXIT_OK
        if cmd == "rip":
            return cmd_rip(args)
        if cmd == "cancel":
            return cmd_cancel()
        if cmd == "ack":
            return cmd_ack()
        if cmd == "pick-rip-dir":
            return cmd_pick_rip_dir()
        if cmd == "resolve":
            infos = socket.getaddrinfo(args.host, args.port, 0, socket.SOCK_STREAM)
            payload = [
                [int(af), int(st), int(pr), str(cn), list(sa)]
                for af, st, pr, cn, sa in infos
            ]
            print(json.dumps(payload))
            return EXIT_OK
        raise ValueError(f"Unknown command: {cmd}")
    except (OSError, ValueError, IndexError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return EXIT_OTHER


if __name__ == "__main__":
    sys.exit(main())
