#!/usr/bin/env python3
"""Verify PlainText usage and markup neutralization in Qt 6 using a loopback HTTP trap."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import zlib

PLUGIN_DIR = Path(__file__).resolve().parent.parent / "plugin"


def check_no_raw_text_items():
    """Ensure every QML file uses PlainText (or explicit Text.PlainText) instead of bare Text."""
    for qml_file in sorted(PLUGIN_DIR.glob("*.qml")):
        if qml_file.name == "PlainText.qml":
            continue
        source = qml_file.read_text(encoding="utf-8")
        raw_texts = re.findall(r"(?<![A-Za-z0-9_])Text\s*\{", source)
        if raw_texts:
            raise AssertionError(
                f"{qml_file.name} contains raw Text items ({len(raw_texts)}); use PlainText instead."
            )


def main():
    check_no_raw_text_items()
    requests = []

    class Trap(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)

            def chunk(kind, data):
                return (
                    struct.pack(">I", len(data))
                    + kind
                    + data
                    + struct.pack(">I", zlib.crc32(kind + data))
                )

            image = (
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(b"\0\0\0\0"))
                + chunk(b"IEND", b"")
            )
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(image)))
            self.end_headers()
            self.wfile.write(image)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Trap) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        address = f"http://127.0.0.1:{server.server_port}"
        plain_payload = f'<img src="{address}/plain.png">'
        tooltip_payload = f'<img src="{address}/tooltip.png">'
        control_payload = f'<img src="{address}/control.png">'

        qml = f"""import QtQuick
import QtTest
import "{PLUGIN_DIR.as_uri()}" as Plugin
import "{(PLUGIN_DIR / 'Model.js').as_uri()}" as Model

Item {{
    width: 640; height: 480

    Plugin.PlainText {{
        id: plainSink
        text: ""
    }}

    // Simulates an Omarchy-owned AutoText sink (such as WidgetButton.tooltipText)
    // receiving text passed through Model.neutralizeMarkup().
    Text {{
        id: tooltipSink
        text: ""
    }}

    // Positive control proving Qt fetches inline images when AutoText receives raw HTML.
    Text {{
        id: positiveControl
        text: ""
    }}

    TestCase {{
        name: "OmarchyDiscTextSafety"
        when: windowShown

        function test_untrusted_markup_safety() {{
            var samples = ["Discovery", "日本語 & <b>literal</b>", {json.dumps(plain_payload)}];
            for (var i = 0; i < samples.length; ++i) {{
                plainSink.text = samples[i];
                wait(300);
                compare(plainSink.text, samples[i]);
                compare(plainSink.textFormat, Text.PlainText);
            }}

            var safeTooltip = Model.neutralizeMarkup({json.dumps(tooltip_payload)});
            verify(safeTooltip.indexOf("<img") < 0);
            tooltipSink.text = safeTooltip;
            wait(500);

            positiveControl.text = {json.dumps(control_payload)};
            wait(800);
        }}
    }}
}}
"""
        runner = "/usr/lib/qt6/bin/qmltestrunner"
        if not Path(runner).is_file():
            runner = shutil.which("qmltestrunner")
        if not runner:
            raise RuntimeError("Qt 6 qmltestrunner is required")

        env = dict(
            os.environ,
            QT_QPA_PLATFORM="offscreen",
            QT_QPA_PLATFORMTHEME="generic",
            QT_QUICK_BACKEND="software",
            QT_STYLE_OVERRIDE="Fusion",
        )
        try:
            with tempfile.TemporaryDirectory(prefix="omarchy-disc-text-") as folder:
                test_file = Path(folder) / "tst_text_safety.qml"
                test_file.write_text(qml, encoding="utf-8")
                result = subprocess.run([runner, "-input", str(test_file)], env=env, timeout=25)
                if result.returncode != 0:
                    raise AssertionError("Qt text-safety test failed")
            assert "/control.png" in requests, "Positive control image request did not fire"
            assert "/plain.png" not in requests, "PlainText unexpectedly fetched an inline image"
            assert "/tooltip.png" not in requests, "Neutralized tooltip unexpectedly fetched an inline image"
            print("All QML files use PlainText; PlainText and neutralized tooltip triggered zero requests.")
            print("AutoText positive control fetched /control.png as expected.")
        finally:
            server.shutdown()
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
