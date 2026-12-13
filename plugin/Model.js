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
        drives: [],
        kind: "none",
        videoFormat: "",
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
        config: {
            selectedDrive: "",
            audioPlayer: "mpv",
            videoPlayer: "mpv",
            ripTool: "auto",
            ripDir: "",
            musicbrainz: true
        },
        audioPlayers: [
            { id: "mpv", label: "mpv", binary: "mpv", integrated: true, installed: true },
            { id: "vlc", label: "VLC", binary: "vlc", integrated: false, installed: true },
            { id: "strawberry", label: "Strawberry", binary: "strawberry", integrated: false, installed: false }
        ],
        videoPlayers: [
            { id: "mpv", label: "mpv", binary: "mpv", installed: true },
            { id: "vlc", label: "VLC", binary: "vlc", installed: true }
        ],
        ripTools: [
            { id: "auto", label: "Auto", installed: true },
            { id: "whipper", label: "whipper", installed: true },
            { id: "abcde", label: "abcde", installed: false },
            { id: "cdparanoia", label: "cdparanoia + flac", installed: true }
        ],
        folderPicker: "",
        playerLog: [],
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
            tool: "",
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

function playerLabel(list, id, fallback) {
    var items = Array.isArray(list) ? list : [];
    var target = String(id || "").toLowerCase();
    for (var i = 0; i < items.length; i++) {
        if (String(items[i].id || "").toLowerCase() === target)
            return String(items[i].label || items[i].id || fallback || "");
    }
    return String(fallback || id || "");
}

function preferredVideoPlayer(state) {
    var players = (state && Array.isArray(state.videoPlayers)) ? state.videoPlayers : [];
    var cfg = (state && state.config) ? state.config : {};
    var wanted = String(cfg.videoPlayer || "mpv").toLowerCase();
    for (var i = 0; i < players.length; i++) {
        if (players[i].id === wanted)
            return players[i];
    }
    for (var j = 0; j < players.length; j++) {
        if (players[j].installed)
            return players[j];
    }
    return players.length > 0 ? players[0] : { id: "mpv", label: "mpv", installed: false };
}

function playbackLogLines(state, emptyPlayerMessage) {
    var lines = [];
    if (!state || !state.present) {
        lines.push("Drive: not connected");
    } else {
        var mode = state.slotLoading ? "slot-loading" : "tray";
        var bus = state.transport ? ", " + String(state.transport).toUpperCase() : "";
        lines.push("Drive: " + (state.model || "Optical drive") + " (" + state.path + ", " + mode + bus + ")");
    }
    var cfg = (state && state.config) ? state.config : {};
    var audioId = cfg.audioPlayer || "mpv";
    lines.push("Player: " + playerLabel(state && state.audioPlayers, audioId, audioId) + (audioId === "mpv" ? " (built-in)" : " (external)"));
    if (state && state.kind === "video")
        lines.push("Video disc: " + String(state.videoFormat || "dvd").toUpperCase());
    if (state && state.discId)
        lines.push("DiscID: " + state.discId);
    if (state && state.metadataStatus && state.metadataStatus !== "idle")
        lines.push("MusicBrainz: " + state.metadataStatus + (state.metadataNote ? " — " + state.metadataNote : ""));
    if (state && state.coverPath)
        lines.push("Cover: " + state.coverPath);
    if (state && state.audioInfo && state.audioInfo.summary)
        lines.push("Audio: " + state.audioInfo.summary);

    var pLog = (state && Array.isArray(state.playerLog)) ? state.playerLog : [];
    if (pLog.length > 0) {
        lines.push("─── Player output ───");
        for (var i = 0; i < pLog.length; i++)
            lines.push(String(pLog[i]));
    } else if (emptyPlayerMessage) {
        lines.push(emptyPlayerMessage);
    }
    return lines;
}

function ripLogLines(state, emptyRipMessage) {
    var ripLog = state && state.rip && Array.isArray(state.rip.log) ? state.rip.log : [];
    if (ripLog.length > 0) {
        var out = [];
        for (var i = 0; i < ripLog.length; i++)
            out.push(String(ripLog[i]));
        return out;
    }
    return emptyRipMessage ? [String(emptyRipMessage)] : [];
}

function diagnosticLines(state, emptyRipMessage) {
    var lines = playbackLogLines(state, "");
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
    base.audioPlayers = [
        { id: "mpv", label: "mpv", binary: "mpv", integrated: true, installed: true },
        { id: "vlc", label: "VLC", binary: "vlc", integrated: false, installed: true },
        { id: "strawberry", label: "Strawberry", binary: "strawberry", integrated: false, installed: false }
    ];
    base.videoPlayers = [
        { id: "mpv", label: "mpv", binary: "mpv", installed: true },
        { id: "vlc", label: "VLC", binary: "vlc", installed: true }
    ];
    base.ripTools = [
        { id: "auto", label: "Auto", installed: true },
        { id: "whipper", label: "whipper", installed: true },
        { id: "abcde", label: "abcde", installed: false },
        { id: "cdparanoia", label: "cdparanoia + flac", installed: true }
    ];
    if (preset === "nodrive")
        return base;

    base.present = true;
    base.path = "/dev/sr0";
    base.model = "Apple SuperDrive";
    base.transport = "usb";
    base.slotLoading = true;
    base.writable = true;
    base.opticalGroup = true;
    base.drives = [
        { path: "/dev/sr0", model: "Apple SuperDrive", transport: "usb", slotLoading: true, hasMedia: preset !== "empty", writable: true }
    ];
    if (preset === "multidrive" || preset === "settings") {
        base.drives.push(
            { path: "/dev/sr1", model: "Pioneer BDR-XD08", transport: "usb", slotLoading: false, hasMedia: false, writable: true }
        );
    }

    if (preset === "empty") {
        base.status = "empty";
        return base;
    }

    if (preset === "video") {
        base.status = "ready";
        base.kind = "video";
        base.videoFormat = "dvd";
        base.title = "THE MATRIX";
        base.mountpoint = "/run/media/user/THE_MATRIX";
        return base;
    }

    if (preset === "compilation") {
        base.status = "ready";
        base.kind = "audio";
        base.title = "Drive (Original Motion Picture Soundtrack)";
        base.artist = "Various Artists";
        base.discId = "preview-va-disc-id";
        base.metadataStatus = "found";
        base.tracks = [
            { number: 1, title: "Nightcall", artist: "Kavinsky", start: 0, duration: 258, audio: true },
            { number: 2, title: "Under Your Spell", artist: "Desire", start: 258, duration: 232, audio: true },
            { number: 3, title: "A Real Hero", artist: "College & Electric Youth", start: 490, duration: 267, audio: true },
            { number: 4, title: "Oh My Love", artist: "Riz Ortolani feat. Katyna Ranieri", start: 757, duration: 170, audio: true },
            { number: 5, title: "Tick of the Clock", artist: "Chromatics", start: 927, duration: 288, audio: true }
        ];
        base.total = 1215;
        base.playing = true;
        base.loaded = true;
        base.track = 0;
        base.position = 42;
        base.volume = 80;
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
            ripDir: "/home/user/Music",
            tool: "whipper",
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
