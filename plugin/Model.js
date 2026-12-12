.pragma library

var MAX_PAYLOAD_BYTES = 512 * 1024;
var OUTCOME_MAX_AGE_SEC = 1800;

function defaultDeckState() {
    return {
        present: false,
        path: "",
        model: "",
        transport: "",
        slotLoading: false,
        writable: false,
        opticalGroup: false,
        kind: "none",
        status: "disconnected",
        title: "",
        artist: "",
        discId: "",
        releaseId: "",
        coverPath: "",
        metadataStatus: "idle",
        metadataNote: "",
        tracks: [],
        total: 0,
        mountpoint: "",
        error: "",
        playing: false,
        loading: false,
        loaded: false,
        track: 0,
        position: 0,
        volume: 100,
        audioInfo: null,
        needsOpticalGroup: false,
        musicbrainz: true,
        missing: { play: [], rip: [] },
        rip: {
            state: "idle",
            progress: null,
            track: 0,
            trackTotal: 0,
            trackPhase: "",
            trackProgress: 0,
            outputDir: "",
            lastError: "",
            seen: true,
            endedAt: 0,
            lastRipDir: "",
            ripDir: "",
            log: []
        }
    };
}

function parseSnapshot(raw) {
    var text = String(raw || "");
    if (text.length === 0 || text.length > MAX_PAYLOAD_BYTES)
        return null;
    try {
        var parsed = JSON.parse(text);
        if (!parsed || typeof parsed !== "object")
            return null;
        return parsed;
    } catch (e) {
        return null;
    }
}

function timeLabel(seconds) {
    var n = Math.max(0, Math.floor(Number(seconds) || 0));
    var mins = Math.floor(n / 60);
    var secs = n % 60;
    return mins + ":" + (secs < 10 ? "0" : "") + secs;
}

// Neutralize HTML/rich-text characters before passing untrusted strings into
// shared shell sinks (such as tooltips) whose internal Text format is AutoText.
function neutralizeMarkup(value) {
    return String(value || "")
        .replace(/[\r\n\t]+/g, " ")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .trim();
}

function shortenHome(path, homeDir) {
    var p = String(path || "");
    var h = String(homeDir || "");
    if (h !== "" && p.indexOf(h) === 0)
        return "~" + p.substring(h.length);
    return p;
}

function fileUrl(path) {
    var p = String(path || "");
    if (p === "")
        return "";
    if (p.indexOf("file://") === 0)
        return p;
    return "file://" + p;
}

function missingInstallCommand(missing) {
    if (!missing || typeof missing !== "object")
        return "";
    var seen = {};
    var pkgs = [];
    var lists = [missing.play || [], missing.rip || []];
    for (var i = 0; i < lists.length; i++) {
        for (var j = 0; j < lists[i].length; j++) {
            var name = String(lists[i][j] || "").trim();
            if (name !== "" && !seen[name]) {
                seen[name] = true;
                pkgs.push(name);
            }
        }
    }
    if (pkgs.length === 0)
        return "";
    return "omarchy pkg add " + pkgs.join(" ");
}

function errorFixKind(errorText) {
    var text = String(errorText || "");
    if (text === "")
        return "";
    if (text.indexOf("offset unconfigured") >= 0 || text.indexOf("offset find") >= 0)
        return "offset";
    if (text.indexOf("Permission denied") >= 0 || text.indexOf("optical group") >= 0)
        return "optical";
    return "";
}

function diagnosticLines(state, emptyRipMessage) {
    var lines = [];
    if (!state || !state.present) {
        lines.push("Drive: not connected");
    } else {
        var mode = state.slotLoading ? "slot-loading" : "tray";
        var bus = state.transport ? ", " + String(state.transport).toUpperCase() : "";
        lines.push("Drive: " + (state.model || "Optical drive") + " (" + state.path + ", " + mode + bus + ")");
    }
    if (state && state.discId)
        lines.push("DiscID: " + state.discId);
    if (state && state.metadataStatus && state.metadataStatus !== "idle")
        lines.push("MusicBrainz: " + state.metadataStatus + (state.metadataNote ? " — " + state.metadataNote : ""));
    if (state && state.coverPath)
        lines.push("Cover: " + state.coverPath);
    if (state && state.audioInfo && state.audioInfo.summary)
        lines.push("Audio: " + state.audioInfo.summary);

    var ripLog = state && state.rip && Array.isArray(state.rip.log) ? state.rip.log : [];
    if (ripLog.length > 0) {
        lines.push("─── Rip log ───");
        for (var i = 0; i < ripLog.length; i++)
            lines.push(String(ripLog[i]));
    } else if (emptyRipMessage) {
        lines.push(emptyRipMessage);
    }
    return lines;
}

function previewDeckState(preset) {
    var base = defaultDeckState();
    if (preset === "nodrive")
        return base;

    base.present = true;
    base.path = "/dev/sr0";
    base.model = "Apple SuperDrive";
    base.transport = "usb";
    base.slotLoading = true;
    base.writable = true;
    base.opticalGroup = true;

    if (preset === "empty") {
        base.status = "empty";
        return base;
    }

    if (preset === "data") {
        base.status = "ready";
        base.kind = "data";
        base.title = "ARCHIVE 2004";
        base.mountpoint = "/run/media/user/ARCHIVE_2004";
        return base;
    }

    base.status = "ready";
    base.kind = "audio";
    base.title = "Discovery";
    base.artist = "Daft Punk";
    base.discId = "preview-disc-id";
    base.metadataStatus = "found";
    base.metadataNote = "Loaded from preview";
    base.tracks = [
        { number: 1, title: "One More Time", start: 0, duration: 320, audio: true },
        { number: 2, title: "Aerodynamic", start: 320, duration: 207, audio: true },
        { number: 3, title: "Digital Love", start: 527, duration: 298, audio: true },
        { number: 4, title: "Harder, Better, Faster, Stronger", start: 825, duration: 224, audio: true },
        { number: 5, title: "Crescendolls", start: 1049, duration: 211, audio: true }
    ];
    base.total = 1260;

    if (preset === "ripping") {
        base.rip = {
            state: "running",
            progress: 48,
            track: 3,
            trackTotal: 5,
            trackPhase: "reading",
            trackProgress: 80,
            outputDir: "",
            lastError: "",
            seen: false,
            endedAt: 0,
            lastRipDir: "",
            ripDir: "/home/user/Music/rips",
            log: [
                "$ whipper cd -d /dev/sr0 rip --unknown",
                "Reading track 1 of 5 ... 100%",
                "Verifying track 1 of 5 ... 100%",
                "Reading track 2 of 5 ... 100%",
                "Verifying track 2 of 5 ... 100%",
                "Reading track 3 of 5 ... 80%"
            ]
        };
        return base;
    }

    base.playing = true;
    base.loaded = true;
    base.track = 1;
    base.position = 74;
    base.volume = 72;
    base.audioInfo = {
        codec: "CDDA PCM",
        bits: 16,
        sampleRate: 44100,
        channels: 2,
        bitrateKbps: 1411,
        summary: "CDDA PCM · 16-bit / 44.1 kHz · 1411 kbps"
    };
    return base;
}
