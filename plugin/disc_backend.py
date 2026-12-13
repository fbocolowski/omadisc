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

DEFAULT_RIP_ROOT = Path.home() / "Music" / "rips"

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
MB_USER_AGENT = "OmaDisc/1.1 ( https://github.com/fbocolowski/omadisc )"

# Rip logging & runtime bounds.
MAX_STATE_BYTES = 1 << 20
MAX_LOG_LINE = 500
MAX_LOG_BYTES = 2 << 20
LOG_TAIL_LINES = 20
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


def log_lines() -> list:
    suffix = LOG_TAIL_LINES * (MAX_LOG_LINE + 8)
    try:
        private_dir(STATE_DIR)
        fd = os.open(str(LOG_PATH), os.O_RDONLY | os.O_NOFOLLOW)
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
    return data.decode("utf-8", "replace").splitlines()[-LOG_TAIL_LINES:]


def iter_bounded_lines(stream, limit: int):
    """Yield lines capped at `limit` bytes without letting an unbounded line grow in RAM."""
    buffer = bytearray()
    overlong = False
    while True:
        chunk = stream.read(LOG_CHUNK)
        if not chunk:
            break
        for byte in chunk:
            if byte == 0x0A:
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


def select_drive(items: list):
    """Prefer a drive with media, else USB optical drive, else first detected."""
    if not items:
        return None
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


def missing_tools() -> dict:
    """Report missing playback and rip tools separately so one never blocks the other."""
    play_missing = []
    if not shutil.which("mpv"):
        play_missing.append("mpv")

    rip_missing = []
    if not any(shutil.which(t) for t in RIP_BACKENDS):
        rip_missing.append("whipper")
    if not shutil.which("cdparanoia") and not shutil.which("cd-paranoia"):
        rip_missing.append("cdparanoia")
    if not shutil.which("flac"):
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


def probe(skip_ioctl: bool = False, previous: dict = None) -> dict:
    """Inspect the optical drive and inserted disc."""
    item = select_drive(list_drives())
    state = {
        "present": bool(item),
        "path": "",
        "model": "",
        "transport": "",
        "slotLoading": False,
        "writable": False,
        "opticalGroup": in_optical_group(),
        "kind": "none",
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
            "slotLoading", "kind", "status", "title", "artist",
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

            fallback_title = "Audio CD" if state["kind"] in ("audio", "mixed") else "Data disc"
            label = props.get("ID_FS_LABEL", "").replace("_", " ").strip()
            state["title"] = label or fallback_title
            state["mountpoint"] = find_mountpoint(path)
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


def parse_musicbrainz_payload(payload: dict, expected_tracks: int, disc_id: str = "") -> dict:
    """Extract releaseId, album title, artist credit, cover availability, and track titles."""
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
    artist = ""
    credits = chosen.get("artist-credit")
    if isinstance(credits, list):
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
        artist = clean_mb_text("".join(pieces))

    titles = []
    media = chosen.get("media")
    if isinstance(media, list):
        fallback_tracks = []
        count_matched = []
        for medium in media[:16]:
            if not isinstance(medium, dict):
                continue
            tracks = medium.get("tracks")
            if not isinstance(tracks, list) or not tracks:
                continue
            extracted = [
                clean_mb_text(t.get("title", ""))
                for t in tracks[:99]
                if isinstance(t, dict)
            ]
            if not fallback_tracks:
                fallback_tracks = extracted
            discs = medium.get("discs")
            if disc_id and isinstance(discs, list) and any(
                isinstance(d, dict) and d.get("id") == disc_id for d in discs
            ):
                titles = extracted
                break
            if expected_tracks and len(extracted) == expected_tracks and not count_matched:
                count_matched = extracted
        if not titles:
            titles = count_matched or fallback_tracks

    return {
        "releaseId": release_id,
        "hasCover": has_front,
        "album": album,
        "artist": artist,
        "titles": titles,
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
    if isinstance(cached, dict) and "titles" in cached and cached.get("releaseId"):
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
    if titles and updated.get("tracks"):
        new_tracks = []
        audio_idx = 0
        for track in updated["tracks"]:
            item = dict(track)
            if item.get("audio"):
                if audio_idx < len(titles) and titles[audio_idx]:
                    item["title"] = titles[audio_idx]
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
        "ripDir": str(DEFAULT_RIP_ROOT),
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
            tail = ""
            seen_track = False
            for raw in iter_bounded_lines(self.child.stdout, MAX_LOG_LINE):
                if log_bytes + len(raw) > MAX_LOG_BYTES:
                    log.close()
                    rotate_log(force=True)
                    log = open_log_append()
                    log_bytes = 0
                log.write(raw)
                log_bytes += len(raw)
                line = raw.decode("utf-8", "replace")
                tail = line.strip() or tail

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


def cmd_rip(args) -> int:
    if rip_is_running():
        print("A rip job is already running.", file=sys.stderr)
        return EXIT_BUSY

    if not fake_rip_enabled():
        missing = missing_tools()["rip"]
        if missing:
            print("Missing tools: " + ", ".join(missing), file=sys.stderr)
            return EXIT_MISSING_DEPS
        state = probe()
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

    out_root = Path(os.path.expanduser(args.out)) if args.out else DEFAULT_RIP_ROOT
    out_root.mkdir(parents=True, exist_ok=True)
    started = time.time()

    if fake_rip_enabled():
        command = fake_rip_command()
    elif shutil.which("whipper"):
        command = [
            "whipper", "cd", "-d", device, "rip", "--unknown",
            "--output-directory", str(out_root),
        ]
    else:
        command = ["abcde", "-d", device, "-o", "flac", "-N", "-x"]

    with RipRunner() as runner:
        identity = set_job(
            "running",
            progress=None,
            device=device,
            outputDir="",
            track=0,
            trackTotal=0,
            trackPhase="preparing",
            trackProgress=0,
            lastError="",
        )
        notify("Ripping audio CD…", "Saving FLAC files to " + str(out_root).replace(str(Path.home()), "~"))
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

        out_dir = newest_rip_subdir(out_root, started) or str(out_root)
        finish_job(identity, state="done", progress=100, outputDir=out_dir, lastError="")
        if not fake_rip_enabled():
            update_settings(lastRipDir=out_dir)
        notify("Rip complete", "Saved to " + out_dir.replace(str(Path.home()), "~"))
        return EXIT_OK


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


class Player:
    def __init__(self, resolver: MetadataResolver = None):
        self.process = None
        self.loaded = False
        self.volume = 100
        self.pending = None
        self.deadline = 0
        self.error = ""
        self.ipc = RUNTIME / "mpv.sock"
        self.log = None
        self.resolver = resolver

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
            if self.resolver is not None and "musicbrainz" in value:
                self.resolver.set_enabled(bool(value["musicbrainz"]))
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
            if action == "play" and self.loaded:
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
        elif action == "rip":
            if rip_is_running():
                raise ValueError("A rip job is already running.")
            if not fake_rip_enabled():
                missing = missing_tools()["rip"]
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
            if isinstance(value, str) and value.strip():
                cmd += ["--out", value.strip()]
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
                if state["kind"] not in ("data", "mixed"):
                    raise ValueError("This disc has no data filesystem.")
                mount = state["mountpoint"]
                if not mount:
                    run_checked(["udisksctl", "mount", "--no-user-interaction", "-b", state["path"]])
                    mount = probe()["mountpoint"]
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
    resolver = MetadataResolver(enabled=musicbrainz_enabled)
    player = Player(resolver=resolver)
    ripping = rip_is_running()
    state = probe(skip_ioctl=ripping)
    scanned = time.monotonic()
    drive_lost_since = None

    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(control))
        os.chmod(control, 0o600)
        server.listen(8)
        try:
            while running:
                now = time.monotonic()
                rip_info = current_rip_state()
                ripping = rip_info["state"] == "running"
                drive_busy = ripping or (player.process is not None)

                poll_interval = 2.0 if drive_busy else 3.5
                if now - scanned > poll_interval:
                    try:
                        new = probe(skip_ioctl=drive_busy, previous=state)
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
                        state = dict(state, present=False, tracks=[], kind="none", status="disconnected")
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
                snapshot["missing"] = missing_tools()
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
                        # Stop playback first before ejecting or ripping so /dev/sr* is released immediately.
                        if act in ("eject", "close-tray", "rip"):
                            player.stop()
                        # Avoid blocking /dev/sr* with TOC ioctls while mpv is streaming audio.
                        need_probe = act in ("eject", "close-tray", "rip", "open-files", "refresh") or (
                            act in ("play", "track") and (state.get("status") != "ready" or not state.get("tracks"))
                        )
                        if need_probe:
                            ripping_now = rip_is_running()
                            skip = ripping_now or (act == "refresh" and player.process is not None)
                            state = probe(skip_ioctl=skip, previous=state)
                            scanned = time.monotonic()
                        player.action(req, state)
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

    sub.add_parser("cancel", help="cancel active rip job")
    sub.add_parser("ack", help="mark finished rip job as seen")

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
