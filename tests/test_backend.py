#!/usr/bin/env python3
"""Backend tests for OmaDisc: TOC, DiscID, MusicBrainz, mpv IPC, and rip lifecycle."""
import base64
import hashlib
import http.server
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request
import wave

BACKEND_PATH = Path(__file__).resolve().parent.parent / "plugin" / "disc_backend.py"
spec = importlib.util.spec_from_file_location("disc_backend", BACKEND_PATH)
backend = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backend)


class DiscBackendTests(unittest.TestCase):
    def test_toc_offsets_durations_data_track_and_disc_id(self):
        def fake_ioctl(fd, code, buf):
            if code == 0x5305:
                buf[:] = bytes([1, 3])
            else:
                lba = {1: 0, 2: 1500, 3: 3750, 0xAA: 6750}[buf[0]]
                if buf[0] == 3:
                    buf[1] = 0x40  # data track
                struct.pack_into("=i", buf, 4, lba)

        with patch.object(backend.fcntl, "ioctl", side_effect=fake_ioctl):
            tracks, disc_id = backend.read_toc(10)

        self.assertEqual([t["start"] for t in tracks], [0.0, 20.0, 50.0])
        self.assertEqual([t["duration"] for t in tracks], [20.0, 30.0, 40.0])
        self.assertEqual([t["audio"] for t in tracks], [True, True, False])
        # Track 3 is trailing data at LBA 3750; with 150 lead-in - 11400 gap it's negative -> empty disc_id
        self.assertEqual(disc_id, "")

    def test_musicbrainz_disc_id_standard_audio_cd(self):
        # Standard 2-track audio CD: track 1 at LBA 0, track 2 at LBA 15000, lead-out at 30000.
        tracks = [
            {"number": 1, "lba": 0, "audio": True},
            {"number": 2, "lba": 15000, "audio": True},
        ]
        leadout = 30000
        actual = backend.compute_musicbrainz_disc_id(tracks, leadout)

        offsets = [30150, 150, 15150]
        raw = "0102" + "".join(f"{o:08X}" for o in offsets) + "00000000" * 97
        expected = (
            base64.b64encode(hashlib.sha1(raw.encode("ascii")).digest())
            .decode("ascii")
            .replace("+", ".")
            .replace("/", "_")
            .replace("=", "-")
        )
        self.assertEqual(actual, expected)

    def test_musicbrainz_payload_parsing_and_metadata_apply(self):
        payload = {
            "releases": [
                {
                    "id": "11111111-1111-1111-1111-111111111111",
                    "title": "No Cover Edition",
                    "cover-art-archive": {"front": False},
                    "media": [{"tracks": [{"title": "Wrong"}]}],
                },
                {
                    "id": "751218ff-0af7-4407-938e-746203a04a2d",
                    "title": "Discovery\nExtra",
                    "cover-art-archive": {"front": True},
                    "artist-credit": [
                        {"name": "Daft Punk", "joinphrase": " & "},
                        {"artist": {"name": "Guests"}},
                    ],
                    "media": [
                        {"discs": [{"id": "other-disc"}], "tracks": [{"title": "Wrong disc"}]},
                        {
                            "discs": [{"id": "target-disc"}],
                            "tracks": [
                                {"title": "One More Time", "artist-credit": [{"name": "Daft Punk"}]},
                                {"title": "Aerodynamic", "recording": {"artist-credit": [{"name": "Daft Punk"}, {"name": "Romanthony", "joinphrase": ""}]}},
                            ],
                        },
                    ],
                },
            ]
        }
        parsed = backend.parse_musicbrainz_payload(payload, expected_tracks=2, disc_id="target-disc")
        self.assertEqual(parsed["releaseId"], "751218ff-0af7-4407-938e-746203a04a2d")
        self.assertTrue(parsed["hasCover"])
        self.assertEqual(parsed["album"], "Discovery Extra")
        self.assertEqual(parsed["artist"], "Daft Punk & Guests")
        self.assertEqual(parsed["titles"], ["One More Time", "Aerodynamic"])
        self.assertEqual(parsed["trackArtists"], ["Daft Punk", "Daft PunkRomanthony"])

        parsed["coverPath"] = "/tmp/fake-cover.jpg"
        state = {
            "title": "Audio CD",
            "artist": "",
            "coverPath": "",
            "tracks": [
                {"number": 1, "title": "Track 01", "audio": True},
                {"number": 2, "title": "Track 02", "audio": True},
                {"number": 3, "title": "Track 03", "audio": False},
            ],
        }
        enriched = backend.apply_musicbrainz_metadata(state, parsed)
        self.assertEqual(enriched["title"], "Discovery Extra")
        self.assertEqual(enriched["artist"], "Daft Punk & Guests")
        self.assertEqual(enriched["coverPath"], "/tmp/fake-cover.jpg")
        self.assertEqual([t["title"] for t in enriched["tracks"]], ["One More Time", "Aerodynamic", "Track 03"])
        self.assertEqual([t.get("artist", "") for t in enriched["tracks"]], ["Daft Punk", "Daft PunkRomanthony", ""])

    def test_slot_loading_detection_and_close_tray_rejected(self):
        self.assertTrue(backend.is_slot_loading_drive("Apple SuperDrive", 0x21FBEF))
        self.assertTrue(backend.is_slot_loading_drive("MATSHITA DVD-R", 0x21FBEE))  # bit 0 cleared
        self.assertFalse(backend.is_slot_loading_drive("PIONEER BDR-UD03", 0x21FBEF))

        player = backend.Player()
        with patch.object(backend, "rip_is_running", return_value=False), patch.object(backend.Path, "exists", return_value=True):
            with self.assertRaises(ValueError):
                player.action(
                    {"action": "close-tray"},
                    {"present": True, "path": "/dev/sr0", "slotLoading": True},
                )

    def test_mount_path_with_spaces_and_backslashes(self):
        self.assertEqual(
            backend.decode_mount(r"/media/My\040CD\134Folder"),
            "/media/My CD\\Folder",
        )

    def test_no_device_does_not_execute_eject(self):
        player = backend.Player()
        with patch.object(backend, "run_checked") as run, patch.object(backend, "rip_is_running", return_value=False):
            with self.assertRaises(ValueError):
                player.action({"action": "eject"}, {"present": False})
            run.assert_not_called()

    def test_cannot_play_or_eject_while_ripping(self):
        player = backend.Player()
        state = {"present": True, "path": "/dev/sr0", "kind": "audio", "tracks": [{"number": 1, "audio": True}]}
        with patch.object(backend, "rip_is_running", return_value=True):
            with self.assertRaises(ValueError):
                player.action({"action": "play"}, state)
            with self.assertRaises(ValueError):
                player.action({"action": "eject"}, state)

    def test_real_mpv_transport(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-mpv-") as directory:
            base = Path(directory)
            wav = base / "source.wav"
            with wave.open(str(wav), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(8000)
                out.writeframes(b"\0\0" * 8000 * 12)
            metadata = base / "chapters.txt"
            metadata.write_text(
                ";FFMETADATA1\n"
                "[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=6000\ntitle=Track 01\n"
                "[CHAPTER]\nTIMEBASE=1/1000\nSTART=6000\nEND=12000\ntitle=Track 02\n",
                encoding="utf-8",
            )
            media = base / "test.mka"
            subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(wav), "-i", str(metadata),
                 "-map_metadata", "1", "-c:a", "pcm_s16le", str(media)],
                check=True,
            )
            with patch.object(backend, "RUNTIME", base), patch.object(backend, "rip_is_running", return_value=False):
                player = backend.Player()
                player.process = subprocess.Popen(
                    ["mpv", "--no-config", "--ao=null", "--no-video", "--no-terminal",
                     "--idle=yes", "--pause=yes", f"--input-ipc-server={player.ipc}", str(media)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                state = {
                    "kind": "audio",
                    "tracks": [
                        {"number": 1, "audio": True, "start": 0.0, "duration": 6.0},
                        {"number": 2, "audio": True, "start": 6.0, "duration": 6.0},
                    ],
                }
                try:
                    deadline = time.monotonic() + 5
                    while not player.snapshot(state)["loaded"] and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertTrue(player.loaded)
                    self.assertFalse(player.snapshot(state)["playing"])

                    player.action({"action": "play"}, state)
                    time.sleep(0.25)
                    snap = player.snapshot(state)
                    self.assertTrue(snap["playing"])
                    self.assertIsNotNone(snap["audioInfo"])
                    self.assertEqual(snap["audioInfo"]["bits"], 16)
                    self.assertEqual(snap["audioInfo"]["sampleRate"], 8000)
                    self.assertIn("16-bit / 8 kHz", snap["audioInfo"]["summary"])

                    player.action({"action": "play"}, state)
                    self.assertFalse(player.snapshot(state)["playing"])

                    player.action({"action": "seek", "value": 0.5}, state)
                    time.sleep(0.1)
                    self.assertAlmostEqual(player.snapshot(state)["position"], 3.0, delta=0.25)

                    player.action({"action": "next"}, state)
                    time.sleep(0.1)
                    self.assertEqual(player.snapshot(state)["track"], 1)

                    player.action({"action": "previous"}, state)
                    time.sleep(0.1)
                    self.assertEqual(player.snapshot(state)["track"], 0)

                    player.action({"action": "volume", "value": 120}, state)
                    self.assertEqual(player.snapshot(state)["volume"], 100)
                finally:
                    player.stop()
                self.assertIsNone(player.process)

    def test_cleanup_stale_mpv_terminates_recorded_orphan(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-orphan-") as directory:
            base = Path(directory)
            with patch.object(backend, "RUNTIME", base):
                proc = subprocess.Popen(
                    ["mpv", "--no-config", "--ao=null", "--no-video", "--no-terminal", "--idle=yes"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                try:
                    backend.record_mpv(proc.pid)
                    self.assertTrue((base / "mpv.json").is_file())
                    backend.cleanup_stale_mpv(base / "mpv.sock")
                    proc.wait(timeout=4)
                    self.assertIsNotNone(proc.poll())
                    self.assertFalse((base / "mpv.json").exists())
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=3)

    def test_fake_rip_lifecycle_and_cancel(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-rip-") as directory:
            base = Path(directory)
            state_dir = base / "state"
            out_dir = base / "rips"
            env = dict(
                os.environ,
                XDG_STATE_HOME=str(state_dir),
                OMADISC_FAKE_RIP="1",
                OMADISC_FAKE_TRACKS="2",
            )
            # 1) Full rip completion + ack
            res = subprocess.run(
                [sys.executable, str(BACKEND_PATH), "rip", "--out", str(out_dir)],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            job_file = state_dir / "omadisc" / "job.json"
            self.assertTrue(job_file.is_file())
            job = backend.json.loads(job_file.read_text(encoding="utf-8"))
            self.assertEqual(job["state"], "done")
            self.assertEqual(job["progress"], 100)
            self.assertFalse(job["seen"])

            ack = subprocess.run(
                [sys.executable, str(BACKEND_PATH), "ack"],
                env=env,
                timeout=5,
            )
            self.assertEqual(ack.returncode, 0)
            job_after = backend.json.loads(job_file.read_text(encoding="utf-8"))
            self.assertTrue(job_after["seen"])

            # 2) Start longer fake rip and cancel it via pidfd cancel command
            env_long = dict(env, OMADISC_FAKE_TRACKS="30")
            proc = subprocess.Popen(
                [sys.executable, str(BACKEND_PATH), "rip", "--out", str(out_dir)],
                env=env_long,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if job_file.exists():
                        cur = backend.json.loads(job_file.read_text(encoding="utf-8"))
                        if cur.get("state") == "running" and cur.get("backendPid"):
                            break
                    time.sleep(0.05)

                cancel = subprocess.run(
                    [sys.executable, str(BACKEND_PATH), "cancel"],
                    env=env_long,
                    timeout=10,
                )
                self.assertIn(cancel.returncode, (0, backend.EXIT_CANCELLED))
                proc.wait(timeout=5)
                final_job = backend.json.loads(job_file.read_text(encoding="utf-8"))
                self.assertEqual(final_job["state"], "cancelled")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)

    def test_metadata_download_enforces_total_deadline_on_trickle(self):
        stop_server = threading.Event()

        class TrickleHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "10000")
                self.end_headers()
                try:
                    for _ in range(200):
                        if stop_server.is_set():
                            break
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.04)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), TrickleHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            # 1) Direct bounded read over a real trickling HTTP response.
            start = time.monotonic()
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/slow", timeout=5) as resp:
                with self.assertRaises(TimeoutError):
                    backend._read_response_bounded(resp, 1 << 20, time.monotonic() + 0.25)
            elapsed = time.monotonic() - start
            self.assertLess(elapsed, 1.5)

            # 2) fetch_musicbrainz respects total deadline on trickling JSON body.
            class FakeMBOpener:
                def open(self, req, timeout=None):
                    resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/mb", timeout=timeout)
                    resp.url = f"https://{backend.MB_HOST}/ws/2/discid/test-disc"
                    return resp

            with tempfile.TemporaryDirectory(prefix="omadisc-mb-timeout-") as directory:
                base = Path(directory)
                with (
                    patch.object(backend, "MB_CACHE_PATH", base / "musicbrainz.json"),
                    patch.object(backend, "MB_OPENER", FakeMBOpener()),
                ):
                    t0 = time.monotonic()
                    meta, status, note = backend.fetch_musicbrainz(
                        "test-disc", expected_tracks=2, deadline=time.monotonic() + 0.25
                    )
                    dt = time.monotonic() - t0
            self.assertEqual(meta, {})
            self.assertEqual(status, "error")
            self.assertIn("timed out", note.lower())
            self.assertLess(dt, 1.5)

            # 3) fetch_cover_art respects total deadline and does not start front-250 after expiry.
            attempts = []

            class FakeCAAOpener:
                def open(self, req, timeout=None):
                    attempts.append(req.full_url)
                    resp = urllib.request.urlopen(f"http://127.0.0.1:{port}/cover", timeout=timeout)
                    resp.url = f"https://{backend.CAA_HOST}/release/test/front-500"
                    return resp

            with tempfile.TemporaryDirectory(prefix="omadisc-caa-timeout-") as directory:
                base = Path(directory)
                with (
                    patch.object(backend, "COVERS_DIR", base / "covers"),
                    patch.object(backend, "CAA_OPENER", FakeCAAOpener()),
                ):
                    t0 = time.monotonic()
                    cover = backend.fetch_cover_art(
                        "751218ff-0af7-4407-938e-746203a04a2d",
                        deadline=time.monotonic() + 0.25,
                    )
                    dt = time.monotonic() - t0
            self.assertEqual(cover, "")
            self.assertEqual(len(attempts), 1)
            self.assertLess(dt, 1.5)
        finally:
            stop_server.set()
            server.shutdown()
            server.server_close()

    def test_redirect_handler_propagates_and_enforces_deadline(self):
        handler = backend._SameHostRedirects()
        req = urllib.request.Request(f"https://{backend.MB_HOST}/a")
        req.timeout = 10.0
        req._deadline = time.monotonic() - 0.1
        with self.assertRaises(TimeoutError):
            handler.redirect_request(req, None, 302, "Found", {}, f"https://{backend.MB_HOST}/b")

        req2 = urllib.request.Request(f"https://{backend.MB_HOST}/a")
        req2.timeout = 10.0
        deadline = time.monotonic() + 0.5
        req2._deadline = deadline
        redirected = handler.redirect_request(
            req2, None, 302, "Found", {}, f"https://{backend.MB_HOST}/b"
        )
        self.assertIsNotNone(redirected)
        self.assertEqual(getattr(redirected, "_deadline", None), deadline)
        self.assertLessEqual(req2.timeout, 0.5)

    def test_metadata_resolver_bounds_concurrency_and_coalesces_disc_changes(self):
        resolver = backend.MetadataResolver(enabled=True, max_workers=2)
        lock = threading.Lock()
        active = 0
        max_active = 0
        started = []
        both_started = threading.Event()
        release = threading.Event()

        def fake_fetch(disc_id, expected_tracks):
            nonlocal active, max_active
            with lock:
                active += 1
                max_active = max(max_active, active)
                started.append(disc_id)
                if len(started) == 2:
                    both_started.set()
            if disc_id in ("disc-1", "disc-2"):
                release.wait(timeout=5)
            with lock:
                active -= 1
            return ({"album": f"Album {disc_id}", "titles": ["T1"]}, "found", "ok")

        with patch.object(backend, "fetch_musicbrainz", side_effect=fake_fetch):
            for idx in range(1, 6):
                meta, status, _ = resolver.get_or_start(f"disc-{idx}", 1)
                self.assertIsNone(meta)
                self.assertEqual(status, "loading")
                if idx == 2:
                    self.assertTrue(both_started.wait(timeout=2))

            self.assertEqual(max_active, 2)
            self.assertEqual(resolver._active_workers, 2)
            release.set()

            deadline = time.monotonic() + 3.0
            final_meta = None
            while time.monotonic() < deadline:
                final_meta, status, _ = resolver.get_or_start("disc-5", 1)
                if status == "found" and resolver._active_workers == 0:
                    break
                time.sleep(0.02)

        self.assertIsNotNone(final_meta)
        self.assertEqual(final_meta["album"], "Album disc-5")
        self.assertLessEqual(max_active, 2)
        self.assertEqual(started, ["disc-1", "disc-2", "disc-5"])
        self.assertEqual(resolver._active_workers, 0)
        self.assertEqual(resolver._inflight, set())

    def test_metadata_resolver_recovers_from_worker_exception(self):
        resolver = backend.MetadataResolver(enabled=True, max_workers=1)
        with patch.object(backend, "fetch_musicbrainz", side_effect=RuntimeError("boom")):
            meta, status, _ = resolver.get_or_start("disc-err", 1)
            self.assertIsNone(meta)
            self.assertEqual(status, "loading")

            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                _, status, note = resolver.get_or_start("disc-err", 1)
                if status == "error" and resolver._active_workers == 0:
                    break
                time.sleep(0.02)

        self.assertEqual(status, "error")
        self.assertIn("boom", note)
        self.assertEqual(resolver._active_workers, 0)
        self.assertEqual(resolver._inflight, set())

    def test_https_deadline_enforced_before_body_and_releases_workers(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-tls-") as directory:
            base = Path(directory)
            cert = base / "cert.pem"
            key = base / "key.pem"
            subprocess.run(
                [
                    "openssl", "req", "-x509", "-newkey", "rsa:2048",
                    "-keyout", str(key), "-out", str(cert),
                    "-days", "1", "-nodes",
                    "-subj", "/CN=127.0.0.1",
                    "-addext", "subjectAltName=IP:127.0.0.1",
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            server_ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
            client_ctx = ssl.create_default_context(cafile=str(cert))

            stop_event = threading.Event()
            fast_payload = backend.json.dumps(
                {
                    "releases": [
                        {
                            "id": "751218ff-0af7-4407-938e-746203a04a2d",
                            "title": "Fast Album",
                            "cover-art-archive": {"front": False},
                            "artist-credit": [{"name": "Fast Artist"}],
                            "media": [{"tracks": [{"title": "Track One"}]}],
                        }
                    ]
                }
            ).encode("utf-8")

            def handle_tls_client(raw_conn):
                try:
                    with server_ctx.wrap_socket(raw_conn, server_side=True) as tls_conn:
                        tls_conn.settimeout(2.0)
                        req_bytes = b""
                        while b"\r\n\r\n" not in req_bytes and len(req_bytes) < 8192:
                            chunk = tls_conn.recv(1024)
                            if not chunk:
                                return
                            req_bytes += chunk
                        first_line = req_bytes.split(b"\r\n", 1)[0].decode("ascii", "replace")
                        if "disc-fast" in first_line:
                            resp = (
                                b"HTTP/1.1 200 OK\r\n"
                                b"Content-Type: application/json\r\n"
                                + f"Content-Length: {len(fast_payload)}\r\n".encode("ascii")
                                + b"Connection: close\r\n\r\n"
                                + fast_payload
                            )
                            tls_conn.sendall(resp)
                            return
                        # Trickle status + headers slowly (1 byte every 40ms) so a per-read
                        # socket inactivity timeout (10s) would never fire.
                        header_stream = (
                            b"HTTP/1.1 200 OK\r\n"
                            + b"".join(f"X-Slow-{i}: value\r\n".encode("ascii") for i in range(40))
                            + b"\r\n{}"
                        )
                        for idx in range(len(header_stream)):
                            if stop_event.is_set():
                                return
                            tls_conn.sendall(header_stream[idx : idx + 1])
                            time.sleep(0.04)
                except OSError:
                    pass
                finally:
                    try:
                        raw_conn.close()
                    except OSError:
                        pass

            tls_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            tls_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            tls_listener.bind(("127.0.0.1", 0))
            tls_listener.listen(16)
            tls_port = tls_listener.getsockname()[1]

            def accept_tls():
                tls_listener.settimeout(0.2)
                while not stop_event.is_set():
                    try:
                        conn, _ = tls_listener.accept()
                    except TimeoutError:
                        continue
                    except OSError:
                        break
                    threading.Thread(target=handle_tls_client, args=(conn,), daemon=True).start()

            tls_thread = threading.Thread(target=accept_tls, daemon=True)
            tls_thread.start()

            # Separate listener that accepts TCP but never responds to TLS handshake.
            stall_listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            stall_listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            stall_listener.bind(("127.0.0.1", 0))
            stall_listener.listen(4)
            stall_port = stall_listener.getsockname()[1]
            stalled_conns = []

            def accept_stall():
                stall_listener.settimeout(0.2)
                while not stop_event.is_set():
                    try:
                        conn, _ = stall_listener.accept()
                        stalled_conns.append(conn)
                    except TimeoutError:
                        continue
                    except OSError:
                        break

            stall_thread = threading.Thread(target=accept_stall, daemon=True)
            stall_thread.start()

            try:
                tls_opener = urllib.request.build_opener(
                    backend._DeadlineHTTPSHandler(context=client_ctx),
                    backend._SameHostRedirects(),
                )

                # 1) Stalled TLS handshake aborts at the wall-clock deadline.
                hs_req = urllib.request.Request(f"https://127.0.0.1:{stall_port}/handshake")
                hs_req._deadline = time.monotonic() + 0.25
                t0 = time.monotonic()
                with self.assertRaises((TimeoutError, urllib.error.URLError)) as ctx:
                    tls_opener.open(hs_req, timeout=10)
                if isinstance(ctx.exception, urllib.error.URLError):
                    self.assertIsInstance(ctx.exception.reason, TimeoutError)
                self.assertLess(time.monotonic() - t0, 1.5)

                # 2) Trickling status/headers abort inside opener.open() for both MB and cover art.
                cover_attempts = []

                class LocalHostRewritingOpener:
                    def __init__(self, target_host, record=None):
                        self.target_host = target_host
                        self.record = record

                    def open(self, req, timeout=None):
                        if self.record is not None:
                            self.record.append(req.full_url)
                        parts = urllib.parse.urlsplit(req.full_url)
                        local_url = urllib.parse.urlunsplit(
                            ("https", f"127.0.0.1:{tls_port}", parts.path, parts.query, "")
                        )
                        local_req = urllib.request.Request(local_url, headers=dict(req.header_items()))
                        local_req._deadline = getattr(req, "_deadline", None)
                        resp = tls_opener.open(local_req, timeout=timeout)
                        resp.url = f"https://{self.target_host}{parts.path}"
                        return resp

                mb_opener = LocalHostRewritingOpener(backend.MB_HOST)
                caa_opener = LocalHostRewritingOpener(backend.CAA_HOST, record=cover_attempts)

                with (
                    patch.object(backend, "MB_CACHE_PATH", base / "musicbrainz.json"),
                    patch.object(backend, "COVERS_DIR", base / "covers"),
                    patch.object(backend, "MB_OPENER", mb_opener),
                    patch.object(backend, "CAA_OPENER", caa_opener),
                    patch.object(backend, "MB_TOTAL_TIMEOUT", 0.3),
                    patch.object(backend, "COVER_TOTAL_TIMEOUT", 0.3),
                    patch.object(backend, "MB_LOOKUP_TOTAL_TIMEOUT", 0.35),
                ):
                    t0 = time.monotonic()
                    meta, status, note = backend.fetch_musicbrainz("disc-slow-hdr", expected_tracks=1)
                    self.assertEqual(meta, {})
                    self.assertEqual(status, "error")
                    self.assertIn("timed out", note.lower())
                    self.assertLess(time.monotonic() - t0, 1.5)

                    t0 = time.monotonic()
                    cover = backend.fetch_cover_art("751218ff-0af7-4407-938e-746203a04a2d")
                    self.assertEqual(cover, "")
                    self.assertEqual(len(cover_attempts), 1)
                    self.assertLess(time.monotonic() - t0, 1.5)

                    # 3) Occupy both worker slots with slow-header requests, then swap to disc-fast.
                    # Expiry must release worker slots and resolve disc-fast promptly.
                    resolver = backend.MetadataResolver(enabled=True, max_workers=2)
                    t0 = time.monotonic()
                    self.assertEqual(resolver.get_or_start("disc-slow-1", 1)[1], "loading")
                    self.assertEqual(resolver.get_or_start("disc-slow-2", 1)[1], "loading")
                    self.assertEqual(resolver.get_or_start("disc-fast", 1)[1], "loading")

                    fast_meta = None
                    deadline = time.monotonic() + 3.0
                    while time.monotonic() < deadline:
                        fast_meta, st, _ = resolver.get_or_start("disc-fast", 1)
                        if st == "found" and resolver._active_workers == 0:
                            break
                        time.sleep(0.02)

                    self.assertIsNotNone(fast_meta)
                    self.assertEqual(fast_meta["album"], "Fast Album")
                    self.assertEqual(resolver._active_workers, 0)
                    self.assertEqual(resolver._inflight, set())
                    self.assertLess(time.monotonic() - t0, 2.5)
            finally:
                stop_event.set()
                tls_listener.close()
                stall_listener.close()
                for conn in stalled_conns:
                    try:
                        conn.close()
                    except OSError:
                        pass

    def test_connection_path_dns_and_proxy_connect_enforce_deadline(self):
        # 1) Verify _DeadlineHTTPSConnection replaces HTTPConnection's _create_connection attribute.
        conn = backend._DeadlineHTTPSConnection("127.0.0.1", 443, deadline=time.monotonic() + 5.0)
        self.assertEqual(conn._create_connection, conn._deadline_create_connection)
        self.assertIsNot(conn._create_connection, socket.create_connection)

        # 2) Verify real subprocess hostname resolution works for localhost.
        resolved = backend._resolve_host_bounded("localhost", 443, time.monotonic() + 5.0)
        self.assertTrue(len(resolved) >= 1)

        # 3) Verify stalled DNS resolution aborts at deadline, kills child, and releases workers.
        spawned_procs = []
        real_popen = subprocess.Popen

        def slow_resolve_popen(cmd, *args, **kwargs):
            if "resolve" in cmd and "slow-dns.invalid" in cmd:
                proc = real_popen(
                    [sys.executable, "-c", "import time; time.sleep(10)"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                )
                spawned_procs.append(proc)
                return proc
            return real_popen(cmd, *args, **kwargs)

        with patch.object(backend.subprocess, "Popen", side_effect=slow_resolve_popen):
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError):
                backend._resolve_host_bounded("slow-dns.invalid", 443, time.monotonic() + 0.25)
            self.assertLess(time.monotonic() - t0, 1.5)
        self.assertEqual(len(spawned_procs), 1)
        self.assertIsNotNone(spawned_procs[0].poll())

        # 4) Verify slow proxy CONNECT response aborts at deadline and releases worker slots.
        stop_proxy = threading.Event()
        proxy_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        proxy_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        proxy_sock.bind(("127.0.0.1", 0))
        proxy_sock.listen(16)
        proxy_port = proxy_sock.getsockname()[1]
        connect_seen = threading.Event()

        def handle_proxy_client(client):
            try:
                client.settimeout(2.0)
                buf = b""
                while b"\r\n\r\n" not in buf and len(buf) < 4096:
                    part = client.recv(1024)
                    if not part:
                        return
                    buf += part
                if buf.startswith(b"CONNECT "):
                    connect_seen.set()
                # Trickle CONNECT response headers 1 byte every 40ms (below socket inactivity timeout).
                reply = (
                    b"HTTP/1.1 200 Connection Established\r\n"
                    + b"".join(f"X-Proxy-{i}: slow\r\n".encode("ascii") for i in range(40))
                    + b"\r\n"
                )
                for idx in range(len(reply)):
                    if stop_proxy.is_set():
                        return
                    client.sendall(reply[idx : idx + 1])
                    time.sleep(0.04)
            except OSError:
                pass
            finally:
                try:
                    client.close()
                except OSError:
                    pass

        def accept_proxy():
            proxy_sock.settimeout(0.2)
            while not stop_proxy.is_set():
                try:
                    c, _ = proxy_sock.accept()
                except TimeoutError:
                    continue
                except OSError:
                    break
                threading.Thread(target=handle_proxy_client, args=(c,), daemon=True).start()

        proxy_thread = threading.Thread(target=accept_proxy, daemon=True)
        proxy_thread.start()

        try:
            proxy_opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"https": f"http://127.0.0.1:{proxy_port}"}),
                backend._DeadlineHTTPSHandler(),
                backend._SameHostRedirects(),
            )
            resolve_calls = []
            real_resolve = backend._resolve_host_bounded

            def tracking_resolve(host, port, deadline):
                resolve_calls.append((host, port))
                return real_resolve(host, port, deadline)

            with tempfile.TemporaryDirectory(prefix="omadisc-proxy-") as directory:
                base = Path(directory)
                with (
                    patch.object(backend, "MB_CACHE_PATH", base / "musicbrainz.json"),
                    patch.object(backend, "MB_OPENER", proxy_opener),
                    patch.object(backend, "_resolve_host_bounded", side_effect=tracking_resolve),
                    patch.object(backend, "MB_TOTAL_TIMEOUT", 0.3),
                    patch.object(backend, "MB_LOOKUP_TOTAL_TIMEOUT", 0.35),
                ):
                    t0 = time.monotonic()
                    meta, status, note = backend.fetch_musicbrainz("disc-proxy", expected_tracks=1)
                    self.assertEqual(meta, {})
                    self.assertEqual(status, "error")
                    self.assertIn("timed out", note.lower())
                    self.assertLess(time.monotonic() - t0, 1.5)
                    self.assertTrue(connect_seen.is_set())
                    self.assertIn(("127.0.0.1", proxy_port), resolve_calls)

                    # Occupy both worker slots with stalled proxy CONNECT requests and verify release.
                    resolver = backend.MetadataResolver(enabled=True, max_workers=2)
                    t0 = time.monotonic()
                    self.assertEqual(resolver.get_or_start("disc-p1", 1)[1], "loading")
                    self.assertEqual(resolver.get_or_start("disc-p2", 1)[1], "loading")
                    deadline = time.monotonic() + 2.5
                    while time.monotonic() < deadline:
                        _, s1, _ = resolver.get_or_start("disc-p1", 1)
                        _, s2, _ = resolver.get_or_start("disc-p2", 1)
                        if s1 == "error" and s2 == "error" and resolver._active_workers == 0:
                            break
                        time.sleep(0.02)
                    self.assertEqual(s1, "error")
                    self.assertEqual(s2, "error")
                    self.assertEqual(resolver._active_workers, 0)
                    self.assertEqual(resolver._inflight, set())
                    self.assertLess(time.monotonic() - t0, 2.0)
        finally:
            stop_proxy.set()
            proxy_sock.close()

    def test_multi_drive_selection_and_validation(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-drives-") as directory:
            base = Path(directory)
            sr0 = base / "sr0"
            sr1 = base / "sr1"
            sr0.mkdir()
            sr1.mkdir()
            items = [sr0, sr1]

            def fake_udev(item):
                if item.name == "sr0":
                    return {"ID_CDROM_MEDIA": "1", "ID_BUS": "usb"}
                return {"ID_CDROM_MEDIA": "0", "ID_BUS": "sata"}

            with patch.object(backend, "read_udev_props", side_effect=fake_udev):
                # Default heuristic prefers media + USB (sr0).
                self.assertEqual(backend.select_drive(items), sr0)
                # Explicit preferred device overrides heuristic.
                self.assertEqual(backend.select_drive(items, preferred_device="/dev/sr1"), sr1)
                # Unplugged preferred device gracefully falls back.
                self.assertEqual(backend.select_drive(items, preferred_device="/dev/sr9"), sr0)
                # Invalid path is ignored safely.
                self.assertEqual(backend.select_drive(items, preferred_device="/dev/sda"), sr0)

    def test_video_disc_detection_mounted_and_iso9660(self):
        # 1) Mounted directory detection for DVD (VIDEO_TS), Blu-ray (BDMV), VCD (MPEGAV), and plain data.
        with tempfile.TemporaryDirectory(prefix="omadisc-video-") as directory:
            base = Path(directory)
            dvd = base / "dvd"
            (dvd / "VIDEO_TS").mkdir(parents=True)
            self.assertEqual(backend.detect_video_dir(str(dvd)), "dvd")

            bd = base / "bd"
            (bd / "BDMV").mkdir(parents=True)
            self.assertEqual(backend.detect_video_dir(str(bd)), "bluray")

            vcd = base / "vcd"
            (vcd / "MPEGAV").mkdir(parents=True)
            self.assertEqual(backend.detect_video_dir(str(vcd)), "vcd")

            data = base / "data"
            (data / "DOCS").mkdir(parents=True)
            self.assertEqual(backend.detect_video_dir(str(data)), "")

        # 2) Unmounted ISO9660 PVD + root directory parsing.
        def iso_record(name_bytes: bytes) -> bytes:
            rec_len = 33 + len(name_bytes)
            if rec_len % 2:
                rec_len += 1
            rec = bytearray(rec_len)
            rec[0] = rec_len
            rec[32] = len(name_bytes)
            rec[33 : 33 + len(name_bytes)] = name_bytes
            return bytes(rec)

        root_dir = iso_record(b"\x00") + iso_record(b"\x01") + iso_record(b"AUDIO_TS") + iso_record(b"VIDEO_TS")
        pvd = bytearray(2048)
        pvd[0] = 1
        pvd[1:7] = b"CD001\x01"
        struct.pack_into("<I", pvd, 158, 20)
        struct.pack_into("<I", pvd, 166, len(root_dir))
        names = backend.parse_iso9660_root_names(bytes(pvd), root_dir)
        self.assertIn("VIDEO_TS", names)
        self.assertEqual(backend._classify_video_entries(names), "dvd")

    def test_config_persistence_and_allowlist_validation(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-cfg-") as directory:
            base = Path(directory)
            with (
                patch.object(backend, "STATE_DIR", base),
                patch.object(backend, "SETTINGS_PATH", base / "settings.json"),
                patch.object(backend, "LOCK_PATH", base / "state.lock"),
            ):
                saved = backend.save_config({
                    "selectedDrive": "/dev/sr1",
                    "audioPlayer": "vlc",
                    "videoPlayer": "mpv",
                    "ripTool": "cdparanoia",
                    "ripDir": "~/Music/cd-rips",
                    "musicbrainz": False,
                })
                self.assertEqual(saved["selectedDrive"], "/dev/sr1")
                self.assertEqual(saved["audioPlayer"], "vlc")
                self.assertEqual(saved["videoPlayer"], "mpv")
                self.assertEqual(saved["ripTool"], "cdparanoia")
                self.assertEqual(saved["ripDir"], "~/Music/cd-rips")
                self.assertFalse(saved["musicbrainz"])

                reloaded = backend.load_config()
                self.assertEqual(reloaded, saved)

                with self.assertRaises(ValueError):
                    backend.save_config({"selectedDrive": "/dev/sda"})
                with self.assertRaises(ValueError):
                    backend.save_config({"audioPlayer": "bash"})
                with self.assertRaises(ValueError):
                    backend.save_config({"videoPlayer": "rm -rf /"})
                with self.assertRaises(ValueError):
                    backend.save_config({"ripTool": "evil"})
                with self.assertRaises(ValueError):
                    backend.save_config({"ripDir": "/tmp/bad\x00dir"})

    def test_external_audio_and_video_player_commands_and_actions(self):
        with patch.object(backend.shutil, "which", return_value="/usr/bin/fake"):
            self.assertEqual(
                backend.build_audio_player_command("vlc", "/dev/sr0", 3),
                ["vlc", "cdda:///dev/sr0", ":cdda-track=3"],
            )
            self.assertEqual(
                backend.build_video_player_command("vlc", "/dev/sr0", "dvd"),
                ["vlc", "dvd:///dev/sr0"],
            )
            self.assertEqual(
                backend.build_video_player_command("mpv", "/dev/sr1", "bluray"),
                ["mpv", "--bluray-device=/dev/sr1", "bd://"],
            )
            with self.assertRaises(ValueError):
                backend.build_video_player_command("vlc", "/dev/sda", "dvd")

        with (
            tempfile.TemporaryDirectory(prefix="omadisc-ext-") as directory,
            patch.object(backend, "RUNTIME", Path(directory)),
            patch.object(backend, "rip_is_running", return_value=False),
            patch.object(backend.Path, "exists", return_value=True),
            patch.object(backend.shutil, "which", return_value="/usr/bin/vlc"),
            patch.object(backend.subprocess, "Popen") as popen,
        ):
            player = backend.Player(config={"audioPlayer": "vlc", "videoPlayer": "vlc"})
            player.action(
                {"action": "open-video", "value": "vlc"},
                {"present": True, "path": "/dev/sr0", "kind": "video", "videoFormat": "dvd"},
            )
            popen.assert_called_once()
            self.assertEqual(popen.call_args.args[0], ["vlc", "dvd:///dev/sr0"])

    def test_iter_bounded_lines_handles_carriage_return_and_sanitize_filename(self):
        import io
        stream = io.BytesIO(b"Reading table 25 %\rReading table 50 %\rReading track 1 of 2 ... 100%\r\nDone\n")
        lines = list(backend.iter_bounded_lines(stream, 200))
        self.assertEqual(
            lines,
            [
                b"Reading table 25 %\n",
                b"Reading table 50 %\n",
                b"Reading track 1 of 2 ... 100%\n",
                b"Done\n",
            ],
        )
        self.assertEqual(backend.sanitize_filename("../../evil/track:01?"), "evil_track_01")
        self.assertEqual(backend.sanitize_filename("   ...  ", "Fallback"), "Fallback")

    def test_player_allowlists_default_dir_and_artist_album_layout(self):
        self.assertEqual(backend.DEFAULT_RIP_ROOT, Path.home() / "Music")
        self.assertEqual([p["id"] for p in backend.AUDIO_PLAYERS], ["mpv", "vlc", "strawberry"])
        self.assertEqual([p["id"] for p in backend.VIDEO_PLAYERS], ["mpv", "vlc"])
        self.assertEqual([t["id"] for t in backend.RIP_TOOLS], ["whipper", "abcde", "cdparanoia"])
        with tempfile.TemporaryDirectory(prefix="omadisc-layout-") as directory:
            base = Path(directory)
            with (
                patch.object(backend, "STATE_DIR", base / "state"),
                patch.object(backend, "SETTINGS_PATH", base / "state" / "settings.json"),
                patch.object(backend, "LOCK_PATH", base / "state" / "state.lock"),
            ):
                cfg = backend.load_config()
                self.assertEqual(cfg["videoPlayer"], "mpv")
                self.assertIn(cfg["ripTool"], ("whipper", "abcde", "cdparanoia"))
                conf = backend.write_abcde_config(base / "Music")
                text = conf.read_text(encoding="utf-8")
                self.assertIn("OUTPUTFORMAT='${ARTISTFILE}/${ALBUMFILE}/${TRACKNUM} - ${TRACKFILE}'", text)

            class FakeRunner:
                cancelled = False
                timed_out = False

                def __init__(self):
                    self.calls = []

                def run(self, cmd, cwd):
                    self.calls.append((cmd, cwd))
                    return 0, ""

            runner = FakeRunner()
            state = {
                "title": "Discovery",
                "artist": "Daft Punk",
                "tracks": [{"number": 1, "title": "One More Time", "audio": True}],
            }
            with (
                patch.object(backend, "has_cdparanoia", return_value="cdparanoia"),
                patch.object(backend.shutil, "which", return_value="/usr/bin/flac"),
                patch.object(backend, "update_job"),
            ):
                code, out_dir = backend.run_fast_rip(runner, "/dev/sr0", base / "Music", state)
            self.assertEqual(code, 0)
            self.assertEqual(Path(out_dir), base / "Music" / "Daft Punk" / "Discovery")
            self.assertTrue(Path(out_dir).is_dir())

    def test_detect_video_dir_bounds_enumeration_during_scan(self):
        class FakeEntry:
            def __init__(self, name):
                self.name = name

        class CountingScandir:
            def __init__(self, total_entries):
                self.total_entries = total_entries
                self.yielded = 0
                self.closed = False

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                self.closed = True
                return False

            def __iter__(self):
                return self

            def __next__(self):
                if self.yielded >= self.total_entries:
                    raise StopIteration
                idx = self.yielded
                self.yielded += 1
                if self.yielded > 128:
                    raise AssertionError("detect_video_dir enumerated beyond 128 entries")
                return FakeEntry("VIDEO_TS" if idx == 200 else f"file-{idx:05d}")

        scanner = CountingScandir(5000)
        with patch.object(backend.os, "scandir", return_value=scanner):
            fmt = backend.detect_video_dir("/mnt/huge-disc")
        self.assertEqual(fmt, "")
        self.assertEqual(scanner.yielded, 128)
        self.assertTrue(scanner.closed)

    def test_fast_rip_does_not_overwrite_existing_flacs_or_pass_force(self):
        with tempfile.TemporaryDirectory(prefix="omadisc-no-clobber-") as directory:
            out_root = Path(directory) / "Music"
            existing_dir = out_root / "Daft Punk" / "Discovery"
            existing_dir.mkdir(parents=True)
            sentinel = existing_dir / "01 - One More Time.flac"
            sentinel.write_bytes(b"existing-flac-bytes")

            class FakeRunner:
                cancelled = False
                timed_out = False

                def __init__(self):
                    self.flac_cmds = []

                def run(self, cmd, cwd):
                    if cmd[0] == "flac":
                        self.flac_cmds.append(cmd)
                        out_idx = cmd.index("-o") + 1
                        Path(cmd[out_idx]).write_bytes(b"new-flac-bytes")
                    return 0, ""

            runner = FakeRunner()
            state = {
                "title": "Discovery",
                "artist": "Daft Punk",
                "tracks": [{"number": 1, "title": "One More Time", "audio": True}],
            }
            colliding_state = {
                "title": "Discovery?",
                "artist": "Daft Punk",
                "tracks": [
                    {"number": 1, "title": "Intro:A", "audio": True},
                    {"number": 1, "title": "Intro/A", "audio": True},
                ],
            }
            with (
                patch.object(backend, "has_cdparanoia", return_value="cdparanoia"),
                patch.object(backend.shutil, "which", return_value="/usr/bin/flac"),
                patch.object(backend, "update_job"),
            ):
                code1, dir1 = backend.run_fast_rip(runner, "/dev/sr0", out_root, state)
                code2, dir2 = backend.run_fast_rip(runner, "/dev/sr0", out_root, colliding_state)

            self.assertEqual(code1, 0)
            self.assertEqual(Path(dir1), out_root / "Daft Punk" / "Discovery (2)")
            self.assertEqual(sentinel.read_bytes(), b"existing-flac-bytes")
            self.assertTrue((Path(dir1) / "01 - One More Time.flac").is_file())

            self.assertEqual(code2, 0)
            self.assertEqual(Path(dir2), out_root / "Daft Punk" / "Discovery (3)")
            self.assertTrue((Path(dir2) / "01 - Intro_A.flac").is_file())
            self.assertTrue((Path(dir2) / "01 - Intro_A (2).flac").is_file())

            self.assertTrue(runner.flac_cmds)
            for cmd in runner.flac_cmds:
                self.assertNotIn("-f", cmd)
                self.assertNotIn("--force", cmd)

    def test_i18n_catalog_parity(self):
        i18n_dir = BACKEND_PATH.parent / "i18n"
        en = backend.json.loads((i18n_dir / "en.json").read_text(encoding="utf-8"))
        pt_br = backend.json.loads((i18n_dir / "pt-BR.json").read_text(encoding="utf-8"))
        self.assertEqual(set(en.keys()), set(pt_br.keys()))
        for key, value in en.items():
            if isinstance(value, dict):
                self.assertIsInstance(pt_br[key], dict)
                self.assertEqual(set(value.keys()), set(pt_br[key].keys()))
            else:
                self.assertTrue(str(pt_br[key]).strip(), f"Empty pt-BR translation for {key}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
