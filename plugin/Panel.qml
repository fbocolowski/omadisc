pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons as Commons
import qs.Ui
import "Model.js" as Model

Panel {
    id: root

    // Standard Omarchy 4.6 bar-slot properties injected by the host bar.
    property string fixedEdge: "center"
    property bool inTraySection: false
    property bool underFullscreen: false
    readonly property bool vertical: bar ? bar.vertical : false
    readonly property string barFontFamily: (bar && bar.fontFamily) ? bar.fontFamily : Commons.Style.font.family

    readonly property string helper: String(Qt.resolvedUrl("disc_backend.py")).replace(/^file:\/\//, "")
    readonly property string homeDir: Quickshell.env("HOME") || ""

    // Preview hook for `omarchy agent look plugin --set previewPreset=playing|ripping|video|data|empty|nodrive|settings|multidrive`.
    property string previewPreset: ""
    property int previewTab: -1
    property bool previewMode: previewPreset !== ""

    property var deckState: previewMode ? Model.previewDeckState(previewPreset) : Model.defaultDeckState()
    property int activeTab: {
        if (previewTab >= 0 && previewTab <= 2)
            return previewTab;
        if (previewPreset === "ripping")
            return 1;
        if (previewPreset === "settings" || previewPreset === "multidrive")
            return 2;
        return 0;
    }
    property string commandError: ""
    property var queue: []
    property bool cancelArmed: false
    property bool playbackLogExpanded: false
    property bool ripLogExpanded: true
    property double lastLogToggleMs: 0
    property bool refreshing: false
    property string copiedTag: ""
    property string installHintPkg: ""
    property string ripDirDraft: ""
    property bool ripDirJustSaved: false
    readonly property bool ripDirDirty: ripDirDraft !== "" && ripDirDraft !== effectiveRipDirDisplay

    onPreviewPresetChanged: {
        if (previewPreset !== "") {
            deckState = Model.previewDeckState(previewPreset);
            if (previewTab < 0) {
                if (previewPreset === "ripping")
                    activeTab = 1;
                else if (previewPreset === "settings" || previewPreset === "multidrive")
                    activeTab = 2;
                else
                    activeTab = 0;
            }
        }
    }

    onPreviewTabChanged: {
        if (previewTab >= 0 && previewTab <= 2)
            activeTab = previewTab;
    }

    // --- Settings from ~/.config/omarchy/shell.json (initial defaults) ---
    readonly property string visibilityMode: {
        var v = settings && settings.visibility ? String(settings.visibility) : "drive";
        return (v === "always" || v === "drive" || v === "media") ? v : "drive";
    }
    readonly property bool shellMusicbrainzDefault: !(settings && settings.musicbrainzLookup === false)
    readonly property string shellRipDirDefault: settings && settings.ripDir ? String(settings.ripDir) : ""

    // --- Live persisted configuration from backend settings.json ---
    readonly property var deckConfig: (deckState && deckState.config) ? deckState.config : Model.defaultDeckState().config
    readonly property string selectedDriveSetting: String(deckConfig.selectedDrive || "")
    readonly property string audioPlayerId: String(deckConfig.audioPlayer || "mpv")
    readonly property string videoPlayerId: String(deckConfig.videoPlayer || "mpv")
    readonly property string ripToolId: String(deckConfig.ripTool || "whipper")
    readonly property bool musicbrainzActive: deckConfig.musicbrainz !== undefined ? !!deckConfig.musicbrainz : shellMusicbrainzDefault
    readonly property string configuredRipDir: {
        var fromBackend = String(deckConfig.ripDir || "").trim();
        if (fromBackend !== "")
            return fromBackend;
        return shellRipDirDefault;
    }
    readonly property string effectiveRipDirDisplay: {
        if (configuredRipDir !== "")
            return Model.shortenHome(configuredRipDir, homeDir);
        var fallback = ripInfo.ripDir || "";
        return fallback !== "" ? Model.shortenHome(fallback, homeDir) : "~/Music";
    }

    onEffectiveRipDirDisplayChanged: {
        if (!ripDirInput.activeFocus)
            ripDirDraft = effectiveRipDirDisplay;
    }

    Component.onCompleted: {
        ripDirDraft = effectiveRipDirDisplay;
    }

    // --- Derived hardware & playback state ---
    readonly property var drives: (deckState && Array.isArray(deckState.drives)) ? deckState.drives : []
    readonly property var audioPlayers: (deckState && Array.isArray(deckState.audioPlayers)) ? deckState.audioPlayers : Model.defaultDeckState().audioPlayers
    readonly property var videoPlayers: (deckState && Array.isArray(deckState.videoPlayers)) ? deckState.videoPlayers : Model.defaultDeckState().videoPlayers
    readonly property var ripTools: (deckState && Array.isArray(deckState.ripTools)) ? deckState.ripTools : Model.defaultDeckState().ripTools
    readonly property bool hasFolderPicker: String((deckState && deckState.folderPicker) || "") !== ""

    readonly property bool hasDrive: !!deckState.present
    readonly property bool slotLoading: !!deckState.slotLoading
    readonly property bool hasDisc: deckState.status === "ready"
    readonly property bool audio: deckState.kind === "audio" || deckState.kind === "mixed"
    readonly property bool video: deckState.kind === "video"
    readonly property string videoFormat: String(deckState.videoFormat || "")
    readonly property var tracks: deckState.tracks || []
    readonly property int trackIndex: Math.max(0, Math.min(tracks.length - 1, deckState.track || 0))
    readonly property var currentTrack: tracks.length ? tracks[trackIndex] : null
    readonly property bool integratedAudioPlayer: audioPlayerId === "mpv"
    readonly property string audioPlayerLabel: Model.playerLabel(audioPlayers, audioPlayerId, audioPlayerId)
    readonly property var preferredVideoPlayerObj: Model.preferredVideoPlayer(deckState)
    readonly property string preferredVideoPlayerLabel: String(preferredVideoPlayerObj.label || "mpv")
    readonly property bool hasAnyVideoPlayer: {
        for (let i = 0; i < videoPlayers.length; i++) {
            if (videoPlayers[i].installed)
                return true;
        }
        return false;
    }
    readonly property string ripToolLabel: Model.playerLabel(ripTools, ripToolId, ripToolId)

    readonly property bool playing: !!deckState.playing
    readonly property int volumePercent: Math.round(Math.min(100, Math.max(0, Number(deckState.volume || 0))))
    readonly property string audioQualityText: (deckState.loaded && deckState.audioInfo && deckState.audioInfo.summary) ? String(deckState.audioInfo.summary) : ""
    readonly property string coverUrl: Model.fileUrl(deckState.coverPath)
    readonly property bool metadataLoading: deckState.metadataStatus === "loading"
    readonly property var ripInfo: deckState.rip || Model.defaultDeckState().rip
    readonly property bool ripping: ripInfo.state === "running"
    readonly property bool discSpinning: playing || ripping
    readonly property var missingMap: deckState.missing || ({ "play": [], "rip": [] })
    readonly property bool hasRipTools: !(missingMap.rip && missingMap.rip.length > 0)
    readonly property bool hasPlayTools: !(missingMap.play && missingMap.play.length > 0)
    readonly property bool canRip: hasDrive && audio && !ripping && !deckState.needsOpticalGroup && hasRipTools
    readonly property bool canPlay: hasDrive && audio && !ripping && !deckState.loading && hasPlayTools
    readonly property bool canCloseTray: hasDrive && !slotLoading && deckState.status === "tray"
    readonly property var playbackLog: Model.playbackLogLines(deckState, strings.t("playback.logEmpty"))
    readonly property var ripLog: Model.ripLogLines(deckState, strings.t("rip.logEmpty"))
    readonly property string ripOutputShort: Model.shortenHome(ripInfo.outputDir || ripInfo.lastRipDir || "", homeDir)

    readonly property bool showRipOutcome: {
        if (ripping || ripInfo.seen)
            return false;
        if (ripInfo.state !== "done" && ripInfo.state !== "cancelled" && ripInfo.state !== "failed")
            return false;
        if (ripInfo.endedAt > 0 && (Date.now() / 1000 - ripInfo.endedAt) > Model.OUTCOME_MAX_AGE_SEC)
            return false;
        return true;
    }

    readonly property string effectiveError: commandError || deckState.error || (showRipOutcome && ripInfo.state === "failed" ? ripInfo.lastError : "")
    readonly property string errorFixKind: Model.errorFixKind(effectiveError)
    readonly property string missingPlayCommand: Model.missingInstallCommand({ "play": missingMap.play || [], "rip": [] })
    readonly property string missingRipCommand: Model.missingInstallCommand({ "play": [], "rip": missingMap.rip || [] })
    readonly property string fixCommand: {
        if (errorFixKind === "offset")
            return "whipper offset find";
        if (errorFixKind === "optical" || deckState.needsOpticalGroup)
            return "sudo usermod -aG optical $USER";
        return "";
    }
    readonly property string fixLabel: {
        if (errorFixKind === "offset")
            return strings.t("alerts.offsetLabel");
        if (errorFixKind === "optical" || deckState.needsOpticalGroup)
            return strings.t("alerts.opticalLabel");
        return "";
    }

    readonly property color fg: Commons.Color.popups.text
    readonly property color muted: Commons.Util.alpha(fg, 0.6)

    readonly property string heroTitle: {
        if (!hasDrive)
            return strings.t("hero.noDrive");
        if (deckState.status === "tray" && !slotLoading)
            return strings.t("hero.trayOpen");
        if (deckState.status === "reading")
            return strings.t("hero.reading");
        if (!hasDisc)
            return strings.t("hero.insert");
        var raw = String(deckState.title || "");
        if (raw !== "" && raw !== "Audio CD" && raw !== "Data disc" && raw !== "No disc" && raw !== "Video DVD" && raw !== "Blu-ray Disc" && raw !== "Video CD")
            return raw;
        if (video) {
            if (videoFormat === "bluray")
                return strings.t("hero.videoBluray");
            if (videoFormat === "vcd")
                return strings.t("hero.videoVcd");
            return strings.t("hero.videoDvd");
        }
        return audio ? strings.t("hero.audioCd") : strings.t("hero.dataDisc");
    }

    // Keep bar icon clean while playing (no track number/title beside icon).
    // Only show compact percentage during an active rip.
    readonly property string barSummary: {
        if (ripping)
            return ripInfo.progress !== null && ripInfo.progress !== undefined
                ? strings.t("bar.ripping").arg(ripInfo.progress)
                : strings.t("bar.rippingPreparing");
        return "";
    }

    readonly property string barVerticalSummary: {
        if (!ripping)
            return "";
        return ripInfo.progress !== null && ripInfo.progress !== undefined
            ? ripInfo.progress + "%"
            : "…";
    }

    readonly property string tooltipSummary: {
        if (ripping)
            return barSummary;
        if (playing && currentTrack) {
            const trackArt = String(currentTrack.artist || deckState.artist || "").trim();
            return currentTrack.title + (trackArt !== "" ? " — " + trackArt : "");
        }
        return heroTitle;
    }

    readonly property string ripDetailText: {
        if (!ripping)
            return "";
        if (ripInfo.trackTotal > 0 && ripInfo.track > 0) {
            const key = ripInfo.trackPhase === "verifying" ? "rip.verifyingTrack" : "rip.readingTrack";
            return strings.t(key)
                .arg(Commons.I18n.formatNumber(ripInfo.track))
                .arg(Commons.I18n.formatNumber(ripInfo.trackTotal))
                .arg(Commons.I18n.formatNumber(ripInfo.trackProgress));
        }
        return strings.t("rip.preparingDetail");
    }

    Commons.Translations {
        id: strings
        directory: Qt.resolvedUrl("i18n")
    }

    function copyText(tag, text) {
        if (!text)
            return;
        Quickshell.execDetached(["wl-copy", "--", text]);
        copiedTag = tag;
        copiedTimer.restart();
    }

    function toggleActiveLog() {
        const now = Date.now();
        if (now - lastLogToggleMs < 80)
            return;
        lastLogToggleMs = now;
        if (activeTab === 0)
            playbackLogExpanded = !playbackLogExpanded;
        else if (activeTab === 1)
            ripLogExpanded = !ripLogExpanded;
    }

    function triggerRefresh() {
        refreshing = true;
        refreshFeedbackTimer.restart();
        command("refresh");
    }

    function adjustVolume(delta) {
        if (!audio || ripping || !integratedAudioPlayer)
            return;
        var next = Math.min(100, Math.max(0, volumePercent + delta));
        command("volume", next);
    }

    function updateConfig(patch) {
        installHintPkg = "";
        if (previewMode) {
            const nextState = Object.assign({}, deckState);
            const nextCfg = Object.assign({}, deckConfig, patch);
            nextState.config = nextCfg;
            if (patch.selectedDrive) {
                for (let i = 0; i < drives.length; i++) {
                    if (drives[i].path === patch.selectedDrive) {
                        nextState.path = drives[i].path;
                        nextState.model = drives[i].model;
                        nextState.transport = drives[i].transport;
                        break;
                    }
                }
            }
            deckState = nextState;
            return;
        }
        command("config", patch);
    }

    function saveRipDir() {
        var cleaned = String(ripDirDraft || "").trim();
        if (cleaned === "~/Music" || cleaned === (homeDir + "/Music"))
            cleaned = "";
        updateConfig({ "ripDir": cleaned });
        ripDirJustSaved = true;
        ripDirSavedTimer.restart();
        keys.forceActiveFocus();
    }

    function command(action, value) {
        if (previewMode)
            return;

        commandError = "";
        var next = queue.slice();
        if (action === "volume" || action === "seek" || action === "track")
            next = next.filter(function(q) { return q.action !== action; });

        next.push({
            "action": action,
            "value": value === undefined ? null : value
        });
        queue = next;
        sendNext();
    }

    function sendNext() {
        if (control.running || !queue.length)
            return;

        var next = queue.slice();
        var request = next.shift();
        queue = next;
        control.command = ["python3", helper, "request", JSON.stringify(request)];
        control.running = true;
    }

    function triggerRipOrCancel() {
        if (ripping) {
            if (!cancelArmed) {
                cancelArmed = true;
                cancelArmTimer.restart();
                return;
            }
            cancelArmed = false;
            command("cancel-rip");
            return;
        }
        if (canRip) {
            activeTab = 1;
            command("rip", configuredRipDir);
        }
    }

    moduleName: "io.github.fbocolowski.omadisc"
    ipcTarget: "io.github.fbocolowski.omadisc"

    visible: {
        if (previewMode)
            return true;
        if (visibilityMode === "always")
            return true;
        if (visibilityMode === "media")
            return hasDisc || ripping;
        return hasDrive || ripping;
    }
    implicitWidth: visible ? button.implicitWidth : 0
    implicitHeight: visible ? button.implicitHeight : 0

    onVisibleChanged: {
        if (!visible)
            close();
    }
    onOpenedChanged: {
        if (opened) {
            cancelArmed = false;
            installHintPkg = "";
            ripDirDraft = effectiveRipDirDisplay;
            command("refresh");
        } else {
            cancelArmed = false;
            if (showRipOutcome)
                command("ack-rip");
        }
    }
    onRippingChanged: {
        if (!ripping)
            cancelArmed = false;
    }

    Process {
        id: backend

        command: root.shellMusicbrainzDefault
            ? ["python3", root.helper, "watch"]
            : ["python3", root.helper, "watch", "--no-musicbrainz"]
        running: !root.previewMode
        onExited: {
            if (!root.previewMode)
                restartTimer.start();
        }

        stdout: SplitParser {
            onRead: function(line) {
                var parsed = Model.parseSnapshot(line);
                if (parsed)
                    root.deckState = parsed;
            }
        }
    }

    Timer {
        id: restartTimer
        interval: 2000
        onTriggered: {
            if (!root.previewMode)
                backend.running = true;
        }
    }

    Timer {
        id: refreshFeedbackTimer
        interval: 750
        onTriggered: root.refreshing = false
    }

    Timer {
        id: cancelArmTimer
        interval: 4000
        onTriggered: root.cancelArmed = false
    }

    Timer {
        id: copiedTimer
        interval: 1800
        onTriggered: root.copiedTag = ""
    }

    Timer {
        id: ripDirSavedTimer
        interval: 1600
        onTriggered: root.ripDirJustSaved = false
    }

    Process {
        id: control

        onExited: Qt.callLater(root.sendNext)

        stdout: StdioCollector {
            onStreamFinished: {
                var result = Model.parseSnapshot(text);
                if (!result)
                    root.commandError = strings.t("errors.contactPlayer");
                else if (!result.ok)
                    root.commandError = result.error || strings.t("errors.driveFailed");
            }
        }
    }

    WidgetButton {
        id: button

        bar: root.bar
        labelVisible: false
        hasVisualContent: true
        fixedWidth: root.vertical ? -1 : (root.barSummary !== "" ? Math.max(Commons.Style.space(86), barRow.implicitWidth + Commons.Style.space(18)) : Commons.Style.bar.iconSlot)
        fixedHeight: root.vertical ? (root.barVerticalSummary !== "" ? Math.max(Commons.Style.space(42), barCol.implicitHeight + Commons.Style.space(10)) : Commons.Style.bar.iconSlot) : -1
        tooltipText: strings.t("bar.tooltip").arg(Model.neutralizeMarkup(root.tooltipSummary))
        onPressed: function(b) {
            if (b === Qt.MiddleButton && root.canPlay)
                root.command("play");
            else
                root.toggle();
        }
        onWheelMoved: function(delta) {
            root.adjustVolume(delta > 0 ? 5 : -5);
        }

        Row {
            id: barRow
            visible: !root.vertical
            anchors.centerIn: parent
            spacing: Commons.Style.space(7)

            Disc {
                width: Commons.Style.space(17)
                height: width
                anchors.verticalCenter: parent.verticalCenter
                hasDisc: root.hasDisc || root.ripping
                spinning: root.discSpinning && !root.underFullscreen
            }

            PlainText {
                visible: root.barSummary !== ""
                text: root.barSummary
                color: root.barForeground
                font.family: root.barFontFamily
                font.pixelSize: Commons.Style.font.bodySmall
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        Column {
            id: barCol
            visible: root.vertical
            anchors.centerIn: parent
            spacing: Commons.Style.space(3)

            Disc {
                width: Commons.Style.space(17)
                height: width
                anchors.horizontalCenter: parent.horizontalCenter
                hasDisc: root.hasDisc || root.ripping
                spinning: root.discSpinning && !root.underFullscreen
            }

            PlainText {
                visible: root.barVerticalSummary !== ""
                text: root.barVerticalSummary
                color: root.barForeground
                font.family: root.barFontFamily
                font.pixelSize: Commons.Style.font.caption
                anchors.horizontalCenter: parent.horizontalCenter
            }
        }
    }

    KeyboardPanel {
        id: popup

        anchorItem: button
        owner: root
        bar: root.bar
        open: root.opened && root.visible
        focusTarget: keys
        contentWidth: fittedContentWidth(Commons.Style.space(496))
        contentHeight: fittedContentHeight(body.implicitHeight)

        PanelKeyCatcher {
            id: keys

            anchors.fill: parent
            onCloseRequested: {
                if (ripDirInput.activeFocus) {
                    root.ripDirDraft = root.effectiveRipDirDisplay;
                    keys.forceActiveFocus();
                    return;
                }
                root.close();
            }
            onTabRequested: function(direction) {
                if (ripDirInput.activeFocus)
                    return;
                root.switchPanel(direction);
            }
            onActivateRequested: {
                if (ripDirInput.activeFocus)
                    return;
                if (root.activeTab === 0 && root.canPlay)
                    root.command("play");
                else if (root.activeTab === 0 && root.video && root.hasAnyVideoPlayer) {
                    root.command("open-video", root.preferredVideoPlayerObj.id);
                    root.close();
                }
            }
            onMoveRequested: function(dx, dy) {
                if (ripDirInput.activeFocus)
                    return;
                if (root.activeTab !== 0 || !root.audio || root.ripping || !root.integratedAudioPlayer)
                    return;
                if (dx)
                    root.command(dx > 0 ? "next" : "previous");
                else
                    root.adjustVolume(-dy * 5);
            }
            onTextKey: function(text) {
                if (ripDirInput.activeFocus)
                    return;
                var lower = String(text || "").toLowerCase();
                if (lower === "1")
                    root.activeTab = 0;
                else if (lower === "2")
                    root.activeTab = 1;
                else if (lower === "3")
                    root.activeTab = 2;
                else if (lower === "r")
                    root.triggerRefresh();
                else if (lower === "f" && (root.canRip || root.ripping))
                    root.triggerRipOrCancel();
                else if (lower === "l" && (root.activeTab === 0 || root.activeTab === 1))
                    root.toggleActiveLog();
            }
            Keys.onPressed: function(event) {
                if (ripDirInput.activeFocus)
                    return;
                if (event.key === Qt.Key_L && (root.activeTab === 0 || root.activeTab === 1)) {
                    root.toggleActiveLog();
                    event.accepted = true;
                }
            }

            Flickable {
                anchors.fill: parent
                contentWidth: width
                contentHeight: body.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds

                Column {
                    id: body

                    width: parent.width
                    spacing: Commons.Style.space(12)

                    // --- Header ---
                    Item {
                        width: parent.width
                        height: Commons.Style.space(42)

                        PlainText {
                            text: strings.t("title")
                            color: Commons.Color.accent
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall
                            font.letterSpacing: 2.2
                        }

                        Row {
                            anchors.right: parent.right
                            spacing: Commons.Style.space(8)

                            PlainText {
                                id: refreshGlyph
                                text: "󰑐"
                                color: (root.refreshing || root.metadataLoading || refreshMouse.containsMouse)
                                    ? Commons.Color.accent
                                    : root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.bodySmall
                                anchors.verticalCenter: parent.verticalCenter

                                NumberAnimation on rotation {
                                    from: 0
                                    to: 360
                                    duration: 900
                                    loops: Animation.Infinite
                                    running: (root.refreshing || root.metadataLoading) && Commons.Style.duration(100) > 0
                                    onRunningChanged: {
                                        if (!running)
                                            refreshGlyph.rotation = 0;
                                    }
                                }

                                MouseArea {
                                    id: refreshMouse
                                    anchors.fill: parent
                                    anchors.margins: -Commons.Style.space(4)
                                    hoverEnabled: true
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.triggerRefresh()
                                }
                            }

                            PlainText {
                                anchors.verticalCenter: parent.verticalCenter
                                text: {
                                    if (root.refreshing)
                                        return strings.t("status.refreshing");
                                    if (root.ripping)
                                        return root.ripInfo.progress !== null && root.ripInfo.progress !== undefined
                                            ? strings.t("status.ripping").arg(root.ripInfo.progress)
                                            : strings.t("status.rippingPreparing");
                                    if (root.deckState.loading)
                                        return strings.t("status.reading");
                                    if (root.playing)
                                        return strings.t("status.playing");
                                    if (root.hasDrive)
                                        return strings.t("status.connected");
                                    return strings.t("status.disconnected");
                                }
                                color: (root.refreshing || root.playing || root.ripping)
                                    ? Commons.Color.accent
                                    : root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                            }
                        }

                        PlainText {
                            y: Commons.Style.space(24)
                            width: parent.width
                            text: {
                                if (!root.hasDrive)
                                    return strings.t("drive.none");
                                var modelText = root.deckState.model || strings.t("drive.default");
                                var dev = root.deckState.path ? " · " + root.deckState.path : "";
                                var bus = root.deckState.transport ? " · " + String(root.deckState.transport).toUpperCase() : "";
                                var countSuffix = root.drives.length > 1 ? " (" + root.drives.length + ")" : "";
                                return modelText + dev + bus + countSuffix;
                            }
                            elide: Text.ElideRight
                            color: driveHeaderMouse.containsMouse ? Commons.Color.accent : root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall

                            MouseArea {
                                id: driveHeaderMouse
                                anchors.fill: parent
                                hoverEnabled: true
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.activeTab = 2
                            }
                        }
                    }

                    // --- 3-Tab Segmented Bar: Playback | Rip | Settings ---
                    Rectangle {
                        width: parent.width
                        height: Commons.Style.space(34)
                        radius: Commons.Style.space(9)
                        color: Commons.Util.alpha(Commons.Color.foreground, 0.05)

                        Row {
                            anchors.fill: parent
                            anchors.margins: Commons.Style.space(3)
                            spacing: Commons.Style.space(3)

                            TabButton {
                                width: (parent.width - Commons.Style.space(6)) / 3
                                height: parent.height
                                icon: "󰎈"
                                label: strings.t("tabs.playback")
                                selected: root.activeTab === 0
                                onClicked: root.activeTab = 0
                            }

                            TabButton {
                                width: (parent.width - Commons.Style.space(6)) / 3
                                height: parent.height
                                icon: "󰇚"
                                label: root.ripping && root.ripInfo.progress !== null && root.ripInfo.progress !== undefined
                                    ? strings.t("tabs.rip") + " " + root.ripInfo.progress + "%"
                                    : strings.t("tabs.rip")
                                selected: root.activeTab === 1
                                pulsing: root.ripping
                                onClicked: root.activeTab = 1
                            }

                            TabButton {
                                width: (parent.width - Commons.Style.space(6)) / 3
                                height: parent.height
                                icon: "󰒓"
                                label: strings.t("tabs.settings")
                                selected: root.activeTab === 2
                                onClicked: root.activeTab = 2
                            }
                        }
                    }

                    PanelSeparator {
                        foreground: root.fg
                    }

                    // ============================================================
                    // TAB 0: PLAYBACK / REPRODUÇÃO
                    // ============================================================
                    Column {
                        visible: root.activeTab === 0
                        width: parent.width
                        spacing: Commons.Style.space(12)

                        // --- Hero (Cover art sleeve + spinning disc, or full disc) ---
                        Item {
                            width: parent.width
                            height: Math.max(Commons.Style.space(170), heroText.implicitHeight)

                            Item {
                                id: artStage

                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                width: Math.min(Commons.Style.space(172), parent.width * 0.40)
                                height: Commons.Style.space(156)

                                Disc {
                                    visible: root.coverUrl === "" || coverImage.status !== Image.Ready
                                    anchors.centerIn: parent
                                    width: Math.min(parent.width, Commons.Style.space(150))
                                    height: width
                                    hasDisc: root.hasDisc || root.ripping
                                    spinning: root.discSpinning && root.opened
                                }

                                Item {
                                    visible: root.coverUrl !== "" && coverImage.status === Image.Ready
                                    anchors.fill: parent

                                    Disc {
                                        anchors.right: parent.right
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: Commons.Style.space(120)
                                        height: width
                                        hasDisc: true
                                        spinning: root.discSpinning && root.opened
                                    }

                                    Rectangle {
                                        anchors.left: parent.left
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: Commons.Style.space(126)
                                        height: width
                                        radius: Commons.Style.space(8)
                                        clip: true
                                        color: Commons.Util.alpha(Commons.Color.foreground, 0.08)
                                        border.width: 1
                                        border.color: Commons.Util.alpha(Commons.Color.foreground, 0.16)

                                        Image {
                                            id: coverImage
                                            anchors.fill: parent
                                            source: root.coverUrl
                                            fillMode: Image.PreserveAspectCrop
                                            asynchronous: true
                                            smooth: true
                                        }
                                    }
                                }
                            }

                            Column {
                                id: heroText

                                width: parent.width - artStage.width - Commons.Style.space(12)
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(6)

                                Rectangle {
                                    width: badge.implicitWidth + Commons.Style.space(20)
                                    height: Commons.Style.space(23)
                                    radius: height / 2
                                    color: Commons.Util.alpha(Commons.Color.accent, 0.12)

                                    PlainText {
                                        id: badge

                                        anchors.centerIn: parent
                                        text: {
                                            if (root.deckState.kind === "mixed")
                                                return strings.t("badge.mixed");
                                            if (root.audio)
                                                return strings.t("badge.audio");
                                            if (root.video) {
                                                if (root.videoFormat === "bluray")
                                                    return strings.t("badge.videoBluray");
                                                if (root.videoFormat === "vcd")
                                                    return strings.t("badge.videoVcd");
                                                return strings.t("badge.videoDvd");
                                            }
                                            if (root.hasDisc)
                                                return strings.t("badge.data");
                                            return strings.t("badge.drive");
                                        }
                                        color: Commons.Color.accent
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.caption
                                        font.letterSpacing: 0.8
                                    }
                                }

                                PlainText {
                                    width: parent.width
                                    text: root.heroTitle
                                    wrapMode: Text.Wrap
                                    maximumLineCount: 2
                                    elide: Text.ElideRight
                                    color: root.fg
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.display
                                    font.bold: true
                                }

                                PlainText {
                                    width: parent.width
                                    visible: text !== ""
                                    text: root.deckState.artist || ""
                                    elide: Text.ElideRight
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.body
                                }

                                PlainText {
                                    width: parent.width
                                    visible: root.hasDisc
                                    text: root.audio
                                        ? strings.tn("hero.tracksSummary", root.tracks.length)
                                            .arg(Commons.I18n.formatNumber(root.tracks.length))
                                            .arg(Model.timeLabel(root.deckState.total))
                                        : root.video
                                            ? strings.t("hero.videoHint")
                                            : strings.t("hero.dataHint")
                                    wrapMode: Text.Wrap
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }

                                PlainText {
                                    width: parent.width
                                    visible: root.metadataLoading
                                    text: strings.t("hero.lookup")
                                    color: Commons.Color.accent
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                }

                                Item {
                                    width: 1
                                    height: Commons.Style.space(2)
                                }

                                PlainText {
                                    visible: root.audio || root.ripping
                                    text: {
                                        if (root.ripping)
                                            return root.ripInfo.trackTotal > 0 && root.ripInfo.track > 0
                                                ? strings.t("state.rippingTrack")
                                                    .arg(Commons.I18n.formatNumber(root.ripInfo.track))
                                                    .arg(Commons.I18n.formatNumber(root.ripInfo.trackTotal))
                                                : strings.t("state.rippingPreparing");
                                        if (!root.integratedAudioPlayer)
                                            return strings.t("state.externalReady").arg(root.audioPlayerLabel.toUpperCase());
                                        if (root.deckState.loading)
                                            return strings.t("state.readingAudio");
                                        if (root.playing)
                                            return strings.t("state.nowPlaying");
                                        if (root.deckState.loaded)
                                            return strings.t("state.paused");
                                        return strings.t("state.ready");
                                    }
                                    color: Commons.Color.accent
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                    font.letterSpacing: 1.1
                                }

                                PlainText {
                                    visible: root.audio && !root.ripping && root.currentTrack !== null
                                    width: parent.width
                                    text: root.currentTrack ? root.currentTrack.title : ""
                                    elide: Text.ElideRight
                                    color: root.fg
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.heading
                                }

                                PlainText {
                                    readonly property string curTrackArtist: root.currentTrack ? String(root.currentTrack.artist || "").trim() : ""
                                    visible: root.audio && !root.ripping && curTrackArtist !== "" && curTrackArtist.toLowerCase() !== String(root.deckState.artist || "").trim().toLowerCase()
                                    width: parent.width
                                    text: curTrackArtist
                                    elide: Text.ElideRight
                                    color: Commons.Util.alpha(root.fg, 0.50)
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }
                            }
                        }

                        // --- Notice when ripping is active ---
                        Rectangle {
                            visible: root.ripping
                            width: parent.width
                            height: ripNoticeRow.implicitHeight + Commons.Style.space(16)
                            radius: Commons.Style.space(8)
                            color: Commons.Util.alpha(Commons.Color.accent, 0.10)

                            Item {
                                id: ripNoticeRow
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: Commons.Style.space(10)
                                implicitHeight: Math.max(ripNoticeText.implicitHeight, viewRipBtn.implicitHeight)

                                PlainText {
                                    id: ripNoticeText
                                    anchors.left: parent.left
                                    anchors.right: viewRipBtn.left
                                    anchors.rightMargin: Commons.Style.space(8)
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: strings.t("rip.activeNotice")
                                    wrapMode: Text.Wrap
                                    color: root.fg
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }

                                DeckButton {
                                    id: viewRipBtn
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    compact: true
                                    implicitHeight: Commons.Style.space(28)
                                    text: strings.t("rip.viewTab")
                                    onClicked: root.activeTab = 1
                                }
                            }
                        }

                        // --- Audio seek slider (integrated mpv & not ripping) ---
                        Column {
                            visible: root.audio && root.integratedAudioPlayer && !root.ripping
                            width: parent.width
                            spacing: Commons.Style.space(2)

                            DeckSlider {
                                width: parent.width
                                enabled: !!root.deckState.loaded
                                value: root.currentTrack && root.currentTrack.duration
                                    ? Number(root.deckState.position || 0) / root.currentTrack.duration
                                    : 0
                                onMoved: function(fraction) {
                                    root.command("seek", fraction);
                                }
                            }

                            Item {
                                width: parent.width
                                height: Commons.Style.space(18)

                                PlainText {
                                    id: elapsedLabel
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: Model.timeLabel(root.deckState.position)
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                }

                                PlainText {
                                    visible: root.audioQualityText !== ""
                                    anchors.centerIn: parent
                                    width: Math.min(implicitWidth, parent.width - elapsedLabel.implicitWidth - durationLabel.implicitWidth - Commons.Style.space(16))
                                    horizontalAlignment: Text.AlignHCenter
                                    elide: Text.ElideRight
                                    text: root.audioQualityText
                                    color: Commons.Color.accent
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                }

                                PlainText {
                                    id: durationLabel
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: Model.timeLabel(root.currentTrack ? root.currentTrack.duration : 0)
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                }
                            }
                        }

                        // --- Transport & Action row ---
                        Item {
                            width: parent.width
                            height: Commons.Style.space((root.audio && root.integratedAudioPlayer) ? 50 : 38)

                            // Volume percentage pill (integrated mpv only; scroll or ↑/↓ adjusts)
                            Rectangle {
                                visible: root.audio && root.integratedAudioPlayer
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                width: volRow.implicitWidth + Commons.Style.space(16)
                                height: Commons.Style.space(30)
                                radius: Commons.Style.space(8)
                                color: Commons.Util.alpha(Commons.Color.foreground, 0.05)
                                opacity: root.ripping ? 0.35 : 1

                                Row {
                                    id: volRow
                                    anchors.centerIn: parent
                                    spacing: Commons.Style.space(5)

                                    PlainText {
                                        text: root.volumePercent === 0 ? "󰝟" : root.volumePercent < 50 ? "󰖀" : "󰕾"
                                        color: root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                        anchors.verticalCenter: parent.verticalCenter
                                    }

                                    PlainText {
                                        text: strings.t("controls.volume").arg(root.volumePercent)
                                        color: root.fg
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                        anchors.verticalCenter: parent.verticalCenter
                                    }
                                }

                                MouseArea {
                                    anchors.fill: parent
                                    enabled: !root.ripping
                                    onWheel: function(wheel) {
                                        root.adjustVolume(wheel.angleDelta.y > 0 ? 5 : -5);
                                    }
                                }
                            }

                            // Integrated mpv transport (center)
                            Row {
                                visible: root.audio && root.integratedAudioPlayer
                                anchors.centerIn: parent
                                spacing: Commons.Style.space(8)

                                DeckButton {
                                    text: "󰒮"
                                    tooltip: strings.t("controls.previous")
                                    enabled: !!root.deckState.loaded && !root.ripping
                                    anchors.verticalCenter: parent.verticalCenter
                                    onClicked: root.command("previous")
                                }

                                DeckButton {
                                    text: root.deckState.loading ? "…" : root.playing ? "Ⅱ" : "▶"
                                    tooltip: strings.t("controls.playPause")
                                    primary: true
                                    enabled: root.canPlay
                                    onClicked: root.command("play")
                                }

                                DeckButton {
                                    text: "󰒭"
                                    tooltip: strings.t("controls.next")
                                    enabled: !!root.deckState.loaded && !root.ripping
                                    anchors.verticalCenter: parent.verticalCenter
                                    onClicked: root.command("next")
                                }
                            }

                            // External audio player launch button
                            Row {
                                visible: root.audio && !root.integratedAudioPlayer
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(8)

                                DeckButton {
                                    compact: true
                                    primary: true
                                    enabled: root.canPlay
                                    text: "▶ " + strings.t("playback.playIn").arg(root.audioPlayerLabel)
                                    onClicked: {
                                        root.command("play");
                                        root.close();
                                    }
                                }
                            }

                            // Video disc primary actions (Open with VLC / player + Open files)
                            Row {
                                visible: root.video
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(8)

                                DeckButton {
                                    compact: true
                                    primary: true
                                    enabled: root.hasAnyVideoPlayer && !root.ripping
                                    text: "▶ " + strings.t("video.openWith").arg(root.preferredVideoPlayerLabel)
                                    onClicked: {
                                        root.command("open-video", root.preferredVideoPlayerObj.id);
                                        root.close();
                                    }
                                }

                                DeckButton {
                                    compact: true
                                    enabled: !root.ripping
                                    text: strings.t("controls.openFiles")
                                    onClicked: {
                                        root.command("open-files");
                                        root.close();
                                    }
                                }
                            }

                            // Data disc / empty drive left actions
                            Row {
                                visible: !root.audio && !root.video
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(8)

                                DeckButton {
                                    visible: root.hasDisc
                                    compact: true
                                    text: strings.t("controls.openFiles")
                                    onClicked: {
                                        root.command("open-files");
                                        root.close();
                                    }
                                }
                            }

                            // Right action: Eject / Close tray
                            Row {
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(6)

                                DeckButton {
                                    visible: root.hasDrive && (!root.slotLoading || root.hasDisc)
                                    compact: true
                                    enabled: !root.ripping && (root.canCloseTray || root.hasDisc || !root.slotLoading)
                                    text: root.canCloseTray
                                        ? strings.t("controls.closeTray")
                                        : "󰇪 " + strings.t("controls.eject")
                                    tooltip: root.canCloseTray
                                        ? strings.t("controls.closeTray")
                                        : strings.t("controls.eject")
                                    onClicked: root.command(root.canCloseTray ? "close-tray" : "eject")
                                }
                            }
                        }

                        // --- Notice if no compatible video player is installed ---
                        PlainText {
                            visible: root.video && !root.hasAnyVideoPlayer
                            width: parent.width
                            text: strings.t("video.noPlayers")
                            wrapMode: Text.Wrap
                            color: Commons.Color.urgent
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall
                        }

                        // --- Alerts & CopyCards (Playback tab) ---
                        Column {
                            visible: root.fixCommand !== "" || root.missingPlayCommand !== "" || root.installHintPkg !== ""
                            width: parent.width
                            spacing: Commons.Style.space(8)

                            CopyCard {
                                visible: root.fixCommand !== ""
                                width: parent.width
                                label: root.fixLabel
                                cmd: root.fixCommand
                                tag: "fix"
                            }

                            CopyCard {
                                visible: root.missingPlayCommand !== ""
                                width: parent.width
                                label: strings.t("alerts.missingTools")
                                cmd: root.missingPlayCommand
                                tag: "missing-play"
                            }

                            CopyCard {
                                visible: root.installHintPkg !== ""
                                width: parent.width
                                label: strings.t("settings.installHint").arg(root.installHintPkg)
                                cmd: "omarchy pkg add " + root.installHintPkg
                                tag: "install-hint"
                            }
                        }

                        PlainText {
                            width: parent.width
                            visible: text !== "" && root.fixCommand === ""
                            text: root.effectiveError
                            wrapMode: Text.Wrap
                            color: Commons.Color.urgent
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall
                        }

                        // --- Optional Playback Log toggle bar (for non-audio states) ---
                        Item {
                            visible: !root.audio
                            width: parent.width
                            height: Commons.Style.space(18)

                            PlainText {
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                text: strings.t("rip.log") + (root.playbackLogExpanded ? " ▾" : " ▸")
                                color: root.playbackLogExpanded ? Commons.Color.accent : root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption

                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -Commons.Style.space(4)
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.playbackLogExpanded = !root.playbackLogExpanded
                                }
                            }
                        }

                        // --- Track list (audio CD) ---
                        PanelSeparator {
                            visible: root.audio
                            foreground: root.fg
                        }

                        Item {
                            visible: root.audio
                            width: parent.width
                            height: Commons.Style.space(16)

                            PlainText {
                                text: strings.t("tracks.heading")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            PlainText {
                                anchors.right: parent.right
                                text: strings.t("rip.log") + (root.playbackLogExpanded ? " ▾" : " ▸")
                                color: root.playbackLogExpanded ? Commons.Color.accent : root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption

                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -Commons.Style.space(4)
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.playbackLogExpanded = !root.playbackLogExpanded
                                }
                            }
                        }

                        ListView {
                            id: trackList

                            visible: root.audio
                            width: parent.width
                            height: Math.min(Commons.Style.space(180), count * Commons.Style.space(36))
                            model: root.tracks
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds
                            currentIndex: root.trackIndex
                            onCurrentIndexChanged: positionViewAtIndex(currentIndex, ListView.Contain)

                            delegate: Rectangle {
                                id: row

                                required property var modelData
                                required property int index
                                readonly property bool playingRow: !root.ripping && root.integratedAudioPlayer && index === root.trackIndex && !!root.deckState.loaded
                                readonly property bool rippingActiveRow: root.ripping && root.ripInfo.track === row.modelData.number
                                readonly property bool rippingDoneRow: root.ripping && root.ripInfo.track > row.modelData.number && row.modelData.audio
                                readonly property bool highlighted: playingRow || rippingActiveRow
                                readonly property string trackArtist: String(row.modelData.artist || "").trim()
                                readonly property bool showTrackArtist: trackArtist !== "" && trackArtist.toLowerCase() !== String(root.deckState.artist || "").trim().toLowerCase()

                                width: trackList.width
                                height: Commons.Style.space(36)
                                radius: Commons.Style.space(7)
                                color: highlighted
                                    ? Commons.Util.alpha(Commons.Color.accent, 0.17)
                                    : trackMouse.containsMouse && !root.ripping
                                        ? Commons.Util.alpha(root.fg, 0.07)
                                        : "transparent"

                                PlainText {
                                    x: Commons.Style.space(12)
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: row.rippingActiveRow
                                        ? "⟳"
                                        : row.rippingDoneRow
                                            ? "✓"
                                            : row.playingRow && root.playing
                                                ? "♫"
                                                : String(row.modelData.number).padStart(2, "0")
                                    color: row.highlighted || row.rippingDoneRow ? Commons.Color.accent : root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.body
                                }

                                Row {
                                    x: Commons.Style.space(48)
                                    width: parent.width - Commons.Style.space(116)
                                    anchors.verticalCenter: parent.verticalCenter
                                    spacing: Commons.Style.space(6)
                                    clip: true

                                    PlainText {
                                        id: trackTitleLabel
                                        width: row.showTrackArtist
                                            ? Math.min(implicitWidth, parent.width * 0.62)
                                            : parent.width
                                        text: row.modelData.title + (row.modelData.audio ? "" : strings.t("tracks.dataSuffix"))
                                        elide: Text.ElideRight
                                        color: row.highlighted ? Commons.Color.accent : root.fg
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.body
                                        anchors.verticalCenter: parent.verticalCenter
                                    }

                                    PlainText {
                                        visible: row.showTrackArtist
                                        width: Math.max(0, parent.width - trackTitleLabel.width - parent.spacing)
                                        text: "· " + row.trackArtist
                                        elide: Text.ElideRight
                                        color: Commons.Util.alpha(root.fg, 0.45)
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                        anchors.verticalCenter: parent.verticalCenter
                                    }
                                }

                                PlainText {
                                    anchors.right: parent.right
                                    anchors.rightMargin: Commons.Style.space(12)
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: row.rippingActiveRow
                                        ? root.ripInfo.trackProgress + "%"
                                        : Model.timeLabel(row.modelData.duration)
                                    color: row.highlighted ? Commons.Color.accent : root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }

                                MouseArea {
                                    id: trackMouse

                                    anchors.fill: parent
                                    hoverEnabled: true
                                    enabled: row.modelData.audio && root.canPlay
                                    cursorShape: enabled ? Qt.PointingHandCursor : Qt.ArrowCursor
                                    onClicked: {
                                        root.command("track", row.index);
                                        if (!root.integratedAudioPlayer)
                                            root.close();
                                    }
                                }
                            }
                        }

                        // --- Collapsible Playback Log (below tracklist, toggleable with L/l or click) ---
                        Column {
                            visible: root.playbackLogExpanded
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PanelSeparator {
                                foreground: root.fg
                            }

                            PlainText {
                                text: strings.t("playback.logTitle")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Rectangle {
                                width: parent.width
                                height: Math.min(Commons.Style.space(145), Math.max(Commons.Style.space(52), playbackLogContent.implicitHeight + Commons.Style.space(16)))
                                radius: Commons.Style.space(7)
                                color: Commons.Util.alpha(Commons.Color.foreground, 0.05)

                                Flickable {
                                    anchors.fill: parent
                                    anchors.margins: Commons.Style.space(8)
                                    contentWidth: width
                                    contentHeight: playbackLogContent.implicitHeight
                                    clip: true

                                    PlainText {
                                        id: playbackLogContent
                                        width: parent.width
                                        text: root.playbackLog.join("\n")
                                        color: root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.caption
                                        wrapMode: Text.WrapAnywhere
                                    }
                                }
                            }
                        }
                    }

                    // ============================================================
                    // TAB 1: RIP / RIPAR (Always-visible Rip Log!)
                    // ============================================================
                    Column {
                        visible: root.activeTab === 1
                        width: parent.width
                        spacing: Commons.Style.space(12)

                        // --- Compact Rip Summary Card ---
                        Rectangle {
                            width: parent.width
                            height: ripSummaryCol.implicitHeight + Commons.Style.space(20)
                            radius: Commons.Style.space(9)
                            color: Commons.Util.alpha(Commons.Color.foreground, 0.045)

                            Column {
                                id: ripSummaryCol
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: Commons.Style.space(12)
                                spacing: Commons.Style.space(4)

                                PlainText {
                                    width: parent.width
                                    text: root.audio ? root.heroTitle : strings.t("rip.insertAudio")
                                    elide: Text.ElideRight
                                    color: root.fg
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.heading
                                    font.bold: true
                                }

                                PlainText {
                                    width: parent.width
                                    visible: root.audio && (root.deckState.artist || root.tracks.length > 0)
                                    text: (root.deckState.artist ? root.deckState.artist + " · " : "")
                                        + strings.tn("hero.tracksSummary", root.tracks.length)
                                            .arg(Commons.I18n.formatNumber(root.tracks.length))
                                            .arg(Model.timeLabel(root.deckState.total))
                                    elide: Text.ElideRight
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }

                                Row {
                                    width: parent.width
                                    spacing: Commons.Style.space(12)

                                    PlainText {
                                        text: strings.t("rip.toolLabel").arg(root.ripToolLabel)
                                        color: Commons.Color.accent
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.caption

                                        MouseArea {
                                            anchors.fill: parent
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: root.activeTab = 2
                                        }
                                    }

                                    PlainText {
                                        width: Math.max(Commons.Style.space(80), parent.width - Commons.Style.space(140))
                                        elide: Text.ElideMiddle
                                        text: strings.t("rip.destLabel").arg(root.effectiveRipDirDisplay)
                                        color: root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.caption

                                        MouseArea {
                                            anchors.fill: parent
                                            cursorShape: Qt.PointingHandCursor
                                            onClicked: root.activeTab = 2
                                        }
                                    }
                                }
                            }
                        }

                        // --- Live Rip Progress Bar ---
                        Column {
                            visible: root.ripping
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            Rectangle {
                                width: parent.width
                                height: Commons.Style.space(6)
                                radius: height / 2
                                color: Commons.Util.alpha(Commons.Color.foreground, 0.14)

                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.top: parent.top
                                    anchors.bottom: parent.bottom
                                    width: root.ripInfo.progress !== null && root.ripInfo.progress !== undefined
                                        ? parent.width * Math.min(1, Math.max(0.02, Number(root.ripInfo.progress) / 100))
                                        : parent.width * 0.25
                                    radius: height / 2

                                    gradient: Gradient {
                                        orientation: Gradient.Horizontal

                                        GradientStop { position: 0; color: Commons.Color.accent }
                                        GradientStop { position: 1; color: "#b8a4de" }
                                    }

                                    Behavior on width {
                                        NumberAnimation {
                                            duration: Commons.Style.duration(220)
                                            easing.type: Easing.OutCubic
                                        }
                                    }
                                }
                            }

                            Item {
                                width: parent.width
                                height: Commons.Style.space(16)

                                PlainText {
                                    width: parent.width - Commons.Style.space(48)
                                    elide: Text.ElideRight
                                    text: root.ripDetailText
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                }

                                PlainText {
                                    anchors.right: parent.right
                                    text: root.ripInfo.progress !== null && root.ripInfo.progress !== undefined
                                        ? root.ripInfo.progress + "%"
                                        : "…"
                                    color: Commons.Color.accent
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                    font.bold: true
                                }
                            }
                        }

                        // --- Rip Action Buttons ---
                        Item {
                            width: parent.width
                            height: Commons.Style.space(38)

                            Row {
                                anchors.left: parent.left
                                anchors.verticalCenter: parent.verticalCenter
                                spacing: Commons.Style.space(8)

                                DeckButton {
                                    compact: true
                                    primary: !root.ripping
                                    danger: root.ripping && root.cancelArmed
                                    enabled: root.ripping || root.canRip
                                    text: root.ripping
                                        ? (root.cancelArmed ? strings.t("rip.confirmCancel") : "󰓛 " + strings.t("rip.cancel"))
                                        : "󰇚 " + strings.t("rip.button")
                                    tooltip: root.ripping ? strings.t("rip.cancel") : strings.t("rip.button")
                                    onClicked: root.triggerRipOrCancel()
                                }

                                DeckButton {
                                    compact: true
                                    text: "󰉋 " + strings.t("rip.openRips")
                                    onClicked: {
                                        root.command("open-rips", root.configuredRipDir);
                                        root.close();
                                    }
                                }
                            }

                            DeckButton {
                                visible: root.hasDrive && (!root.slotLoading || root.hasDisc)
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                compact: true
                                enabled: !root.ripping && (root.canCloseTray || root.hasDisc || !root.slotLoading)
                                text: root.canCloseTray
                                    ? strings.t("controls.closeTray")
                                    : "󰇪 " + strings.t("controls.eject")
                                onClicked: root.command(root.canCloseTray ? "close-tray" : "eject")
                            }
                        }

                        // --- Rip Outcome Banner ---
                        Rectangle {
                            visible: root.showRipOutcome && (root.ripInfo.state === "done" || root.ripInfo.state === "cancelled")
                            width: parent.width
                            height: outcomeRow.implicitHeight + Commons.Style.space(16)
                            radius: Commons.Style.space(8)
                            color: Commons.Util.alpha(Commons.Color.accent, 0.10)

                            Item {
                                id: outcomeRow
                                anchors.left: parent.left
                                anchors.right: parent.right
                                anchors.verticalCenter: parent.verticalCenter
                                anchors.margins: Commons.Style.space(10)
                                implicitHeight: Math.max(outcomeText.implicitHeight, openRipBtn.implicitHeight)

                                PlainText {
                                    id: outcomeText
                                    anchors.left: parent.left
                                    anchors.right: openRipBtn.visible ? openRipBtn.left : parent.right
                                    anchors.rightMargin: Commons.Style.space(8)
                                    anchors.verticalCenter: parent.verticalCenter
                                    text: root.ripInfo.state === "done"
                                        ? strings.t("rip.saved").arg(root.ripOutputShort)
                                        : strings.t("rip.cancelled")
                                    elide: Text.ElideMiddle
                                    color: root.fg
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }

                                DeckButton {
                                    id: openRipBtn
                                    visible: root.ripInfo.state === "done"
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    compact: true
                                    implicitHeight: Commons.Style.space(28)
                                    text: strings.t("rip.openFolder")
                                    onClicked: {
                                        root.command("open-rips", root.ripInfo.outputDir);
                                        root.close();
                                    }
                                }
                            }
                        }

                        // --- Rip Alerts & CopyCards ---
                        Column {
                            visible: root.fixCommand !== "" || root.missingRipCommand !== ""
                            width: parent.width
                            spacing: Commons.Style.space(8)

                            CopyCard {
                                visible: root.fixCommand !== ""
                                width: parent.width
                                label: root.fixLabel
                                cmd: root.fixCommand
                                tag: "rip-fix"
                            }

                            CopyCard {
                                visible: root.missingRipCommand !== ""
                                width: parent.width
                                label: strings.t("alerts.missingTools")
                                cmd: root.missingRipCommand
                                tag: "missing-rip"
                            }
                        }

                        PlainText {
                            width: parent.width
                            visible: text !== "" && root.fixCommand === ""
                            text: root.effectiveError
                            wrapMode: Text.Wrap
                            color: Commons.Color.urgent
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall
                        }

                        PanelSeparator {
                            foreground: root.fg
                        }

                        // --- RIP LOG (open by default on Rip tab, toggleable via L/l or click) ---
                        Item {
                            width: parent.width
                            height: Commons.Style.space(16)

                            PlainText {
                                text: strings.t("rip.logTitle")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            PlainText {
                                anchors.right: parent.right
                                text: strings.t("rip.log") + (root.ripLogExpanded ? " ▾" : " ▸")
                                color: root.ripLogExpanded ? Commons.Color.accent : root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption

                                MouseArea {
                                    anchors.fill: parent
                                    anchors.margins: -Commons.Style.space(4)
                                    cursorShape: Qt.PointingHandCursor
                                    onClicked: root.ripLogExpanded = !root.ripLogExpanded
                                }
                            }
                        }

                        Rectangle {
                            visible: root.ripLogExpanded
                            width: parent.width
                            height: Commons.Style.space(184)
                            radius: Commons.Style.space(8)
                            color: Commons.Util.alpha(Commons.Color.foreground, 0.05)

                            Flickable {
                                id: ripLogFlick
                                anchors.fill: parent
                                anchors.margins: Commons.Style.space(9)
                                contentWidth: width
                                contentHeight: ripLogContent.implicitHeight
                                clip: true
                                boundsBehavior: Flickable.StopAtBounds

                                PlainText {
                                    id: ripLogContent
                                    width: parent.width
                                    text: root.ripLog.join("\n")
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                    wrapMode: Text.WrapAnywhere
                                    onImplicitHeightChanged: {
                                        if (implicitHeight > ripLogFlick.height)
                                            ripLogFlick.contentY = implicitHeight - ripLogFlick.height;
                                    }
                                }
                            }
                        }
                    }

                    // ============================================================
                    // TAB 2: SETTINGS / CONFIGURAÇÕES
                    // ============================================================
                    Column {
                        visible: root.activeTab === 2
                        width: parent.width
                        spacing: Commons.Style.space(12)

                        // --- 1. Optical Drive Selection (shown even with 1 drive!) ---
                        Column {
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PlainText {
                                text: strings.t("settings.driveSection")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Rectangle {
                                visible: root.drives.length === 0
                                width: parent.width
                                height: Commons.Style.space(36)
                                radius: Commons.Style.space(8)
                                color: Commons.Util.alpha(Commons.Color.foreground, 0.04)

                                PlainText {
                                    anchors.verticalCenter: parent.verticalCenter
                                    anchors.left: parent.left
                                    anchors.leftMargin: Commons.Style.space(10)
                                    text: strings.t("drive.none")
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.bodySmall
                                }
                            }

                            Repeater {
                                model: root.drives

                                delegate: Rectangle {
                                    id: driveRow
                                    required property var modelData
                                    readonly property bool activeDrive: modelData.path === root.deckState.path

                                    width: parent ? parent.width : Commons.Style.space(440)
                                    height: Commons.Style.space(40)
                                    radius: Commons.Style.space(8)
                                    color: activeDrive
                                        ? Commons.Util.alpha(Commons.Color.accent, 0.14)
                                        : driveRowMouse.containsMouse
                                            ? Commons.Util.alpha(Commons.Color.foreground, 0.09)
                                            : Commons.Util.alpha(Commons.Color.foreground, 0.045)
                                    border.width: activeDrive ? 1 : 0
                                    border.color: activeDrive ? Commons.Util.alpha(Commons.Color.accent, 0.55) : "transparent"

                                    PlainText {
                                        id: driveDot
                                        anchors.left: parent.left
                                        anchors.leftMargin: Commons.Style.space(10)
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: driveRow.activeDrive ? "●" : "○"
                                        color: driveRow.activeDrive ? Commons.Color.accent : root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                    }

                                    PlainText {
                                        anchors.left: driveDot.right
                                        anchors.leftMargin: Commons.Style.space(8)
                                        anchors.right: mediaPill.left
                                        anchors.rightMargin: Commons.Style.space(8)
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: (driveRow.modelData.model || strings.t("drive.default"))
                                            + " · " + driveRow.modelData.path
                                            + (driveRow.modelData.transport ? " · " + String(driveRow.modelData.transport).toUpperCase() : "")
                                        elide: Text.ElideRight
                                        color: driveRow.activeDrive ? root.fg : root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                        font.bold: driveRow.activeDrive
                                    }

                                    Rectangle {
                                        id: mediaPill
                                        anchors.right: parent.right
                                        anchors.rightMargin: Commons.Style.space(8)
                                        anchors.verticalCenter: parent.verticalCenter
                                        width: mediaLabel.implicitWidth + Commons.Style.space(12)
                                        height: Commons.Style.space(20)
                                        radius: height / 2
                                        color: driveRow.modelData.hasMedia
                                            ? Commons.Util.alpha(Commons.Color.accent, 0.16)
                                            : Commons.Util.alpha(Commons.Color.foreground, 0.07)

                                        PlainText {
                                            id: mediaLabel
                                            anchors.centerIn: parent
                                            text: driveRow.modelData.hasMedia ? strings.t("drive.discPresent") : strings.t("drive.empty")
                                            color: driveRow.modelData.hasMedia ? Commons.Color.accent : root.muted
                                            font.family: Commons.Style.font.family
                                            font.pixelSize: Commons.Style.font.caption
                                        }
                                    }

                                    MouseArea {
                                        id: driveRowMouse
                                        anchors.fill: parent
                                        hoverEnabled: true
                                        cursorShape: Qt.PointingHandCursor
                                        onClicked: root.updateConfig({ "selectedDrive": driveRow.modelData.path })
                                    }
                                }
                            }
                        }

                        // --- 2. Audio CD Player ---
                        Column {
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PlainText {
                                text: strings.t("settings.audioPlayerSection")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Flow {
                                width: parent.width
                                spacing: Commons.Style.space(6)

                                Repeater {
                                    model: root.audioPlayers

                                    delegate: SettingChip {
                                        required property var modelData
                                        label: modelData.label
                                        selected: root.audioPlayerId === modelData.id
                                        available: !!modelData.installed
                                        onClicked: {
                                            if (modelData.installed)
                                                root.updateConfig({ "audioPlayer": modelData.id });
                                            else
                                                root.installHintPkg = modelData.binary || modelData.id;
                                        }
                                    }
                                }
                            }
                        }

                        // --- 3. Video Disc Player ---
                        Column {
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PlainText {
                                text: strings.t("settings.videoPlayerSection")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Flow {
                                width: parent.width
                                spacing: Commons.Style.space(6)

                                Repeater {
                                    model: root.videoPlayers

                                    delegate: SettingChip {
                                        required property var modelData
                                        label: modelData.label
                                        selected: root.videoPlayerId === modelData.id
                                        available: !!modelData.installed
                                        onClicked: {
                                            if (modelData.installed)
                                                root.updateConfig({ "videoPlayer": modelData.id });
                                            else
                                                root.installHintPkg = modelData.binary || modelData.id;
                                        }
                                    }
                                }
                            }
                        }

                        // --- 4. Rip Tool ---
                        Column {
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PlainText {
                                text: strings.t("settings.ripToolSection")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Flow {
                                width: parent.width
                                spacing: Commons.Style.space(6)

                                Repeater {
                                    model: root.ripTools

                                    delegate: SettingChip {
                                        required property var modelData
                                        label: modelData.label
                                        selected: root.ripToolId === modelData.id
                                        available: !!modelData.installed
                                        onClicked: {
                                            if (modelData.installed)
                                                root.updateConfig({ "ripTool": modelData.id });
                                            else
                                                root.installHintPkg = modelData.id === "cdparanoia" ? "cdparanoia flac" : modelData.id;
                                        }
                                    }
                                }
                            }

                            PlainText {
                                width: parent.width
                                text: {
                                    if (root.ripToolId === "abcde")
                                        return strings.t("settings.ripHintAbcde");
                                    if (root.ripToolId === "cdparanoia")
                                        return strings.t("settings.ripHintFast");
                                    return strings.t("settings.ripHintWhipper");
                                }
                                wrapMode: Text.Wrap
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                            }
                        }

                        // --- Optional install command card when clicking an uninstalled tool ---
                        CopyCard {
                            visible: root.installHintPkg !== ""
                            width: parent.width
                            label: strings.t("settings.installHint").arg(root.installHintPkg)
                            cmd: "omarchy pkg add " + root.installHintPkg
                            tag: "settings-install"
                        }

                        // --- 5. Rip Destination Folder ---
                        Column {
                            width: parent.width
                            spacing: Commons.Style.space(6)

                            PlainText {
                                text: strings.t("settings.ripDirSection")
                                color: root.muted
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.caption
                                font.letterSpacing: 1.4
                            }

                            Row {
                                width: parent.width
                                spacing: Commons.Style.space(6)

                                Rectangle {
                                    width: parent.width - saveDirBtn.implicitWidth - Commons.Style.space(6)
                                    height: Commons.Style.space(34)
                                    radius: Commons.Style.space(8)
                                    color: Commons.Util.alpha(Commons.Color.foreground, 0.06)
                                    border.width: 1
                                    border.color: ripDirInput.activeFocus
                                        ? Commons.Color.accent
                                        : Commons.Util.alpha(Commons.Color.foreground, 0.14)

                                    TextInput {
                                        id: ripDirInput
                                        anchors.fill: parent
                                        anchors.leftMargin: Commons.Style.space(10)
                                        anchors.rightMargin: Commons.Style.space(10)
                                        verticalAlignment: TextInput.AlignVCenter
                                        clip: true
                                        text: root.ripDirDraft
                                        color: root.fg
                                        selectionColor: Commons.Util.alpha(Commons.Color.accent, 0.35)
                                        selectedTextColor: root.fg
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                        onTextEdited: root.ripDirDraft = text
                                        onAccepted: root.saveRipDir()
                                        Keys.onEscapePressed: function(event) {
                                            root.ripDirDraft = root.effectiveRipDirDisplay;
                                            keys.forceActiveFocus();
                                            event.accepted = true;
                                        }
                                    }

                                    PlainText {
                                        visible: ripDirInput.text === ""
                                        anchors.left: parent.left
                                        anchors.leftMargin: Commons.Style.space(10)
                                        anchors.verticalCenter: parent.verticalCenter
                                        text: strings.t("settings.ripDirPlaceholder")
                                        color: root.muted
                                        font.family: Commons.Style.font.family
                                        font.pixelSize: Commons.Style.font.bodySmall
                                    }
                                }

                                DeckButton {
                                    id: saveDirBtn
                                    compact: true
                                    primary: root.ripDirDirty
                                    implicitHeight: Commons.Style.space(34)
                                    text: root.ripDirJustSaved ? "✓ " + strings.t("settings.saved") : strings.t("settings.save")
                                    onClicked: root.saveRipDir()
                                }
                            }

                            Flow {
                                width: parent.width
                                spacing: Commons.Style.space(6)

                                SettingChip {
                                    label: strings.t("settings.defaultDir") + " (~/Music)"
                                    selected: root.configuredRipDir === ""
                                    available: true
                                    onClicked: {
                                        root.ripDirDraft = "~/Music";
                                        root.updateConfig({ "ripDir": "" });
                                    }
                                }

                                SettingChip {
                                    visible: root.hasFolderPicker
                                    label: "󰉋 " + strings.t("settings.browse")
                                    selected: false
                                    available: true
                                    onClicked: root.command("pick-rip-dir")
                                }

                                SettingChip {
                                    label: "󰏌 " + strings.t("rip.openFolder")
                                    selected: false
                                    available: true
                                    onClicked: {
                                        root.command("open-rips", root.configuredRipDir);
                                        root.close();
                                    }
                                }
                            }
                        }

                        // --- 6. Metadata (MusicBrainz) ---
                        Rectangle {
                            width: parent.width
                            height: Commons.Style.space(38)
                            radius: Commons.Style.space(8)
                            color: Commons.Util.alpha(Commons.Color.foreground, 0.045)

                            PlainText {
                                anchors.left: parent.left
                                anchors.leftMargin: Commons.Style.space(10)
                                anchors.right: mbTogglePill.left
                                anchors.rightMargin: Commons.Style.space(8)
                                anchors.verticalCenter: parent.verticalCenter
                                text: strings.t("settings.musicbrainzLabel")
                                elide: Text.ElideRight
                                color: root.fg
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.bodySmall
                            }

                            Rectangle {
                                id: mbTogglePill
                                anchors.right: parent.right
                                anchors.rightMargin: Commons.Style.space(8)
                                anchors.verticalCenter: parent.verticalCenter
                                width: mbToggleLabel.implicitWidth + Commons.Style.space(16)
                                height: Commons.Style.space(24)
                                radius: height / 2
                                color: root.musicbrainzActive
                                    ? Commons.Color.accent
                                    : Commons.Util.alpha(Commons.Color.foreground, 0.12)

                                PlainText {
                                    id: mbToggleLabel
                                    anchors.centerIn: parent
                                    text: root.musicbrainzActive ? strings.t("settings.on") : strings.t("settings.off")
                                    color: root.musicbrainzActive ? Commons.Color.background : root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                    font.bold: root.musicbrainzActive
                                }
                            }

                            MouseArea {
                                anchors.fill: parent
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.updateConfig({ "musicbrainz": !root.musicbrainzActive })
                            }
                        }
                    }

                    // --- Keyboard hint footer ---
                    Item {
                        width: parent.width
                        height: Commons.Style.space(18)

                        PlainText {
                            text: {
                                if (root.activeTab === 1)
                                    return strings.t("footer.rip");
                                if (root.activeTab === 2)
                                    return strings.t("footer.settings");
                                if (root.audio && root.integratedAudioPlayer)
                                    return strings.t("footer.audio");
                                if (root.video)
                                    return strings.t("footer.video");
                                return strings.t("footer.idle");
                            }
                            color: root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.caption
                        }

                        PlainText {
                            anchors.right: parent.right
                            text: strings.t("footer.esc")
                            color: root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.caption
                        }
                    }
                }
            }
        }
    }

    component TabButton: Rectangle {
        id: tabBtn

        property string icon: ""
        property string label: ""
        property bool selected: false
        property bool pulsing: false

        signal clicked()

        radius: Commons.Style.space(6)
        color: selected
            ? Commons.Util.alpha(Commons.Color.accent, 0.20)
            : tabMouse.containsMouse
                ? Commons.Util.alpha(Commons.Color.foreground, 0.08)
                : "transparent"

        Row {
            anchors.centerIn: parent
            spacing: Commons.Style.space(5)

            PlainText {
                text: tabBtn.icon
                color: (tabBtn.selected || tabBtn.pulsing) ? Commons.Color.accent : root.muted
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.bodySmall
                anchors.verticalCenter: parent.verticalCenter
            }

            PlainText {
                text: tabBtn.label
                color: tabBtn.selected ? root.fg : root.muted
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.bodySmall
                font.bold: tabBtn.selected
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        MouseArea {
            id: tabMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: tabBtn.clicked()
        }
    }

    component SettingChip: Rectangle {
        id: chip

        property string label: ""
        property bool selected: false
        property bool available: true

        signal clicked()

        implicitWidth: chipRow.implicitWidth + Commons.Style.space(18)
        implicitHeight: Commons.Style.space(28)
        radius: Commons.Style.space(7)
        opacity: available ? 1.0 : 0.48
        color: selected
            ? Commons.Util.alpha(Commons.Color.accent, 0.22)
            : chipMouse.containsMouse
                ? Commons.Util.alpha(Commons.Color.foreground, 0.11)
                : Commons.Util.alpha(Commons.Color.foreground, 0.055)
        border.width: selected ? 1 : 0
        border.color: selected ? Commons.Util.alpha(Commons.Color.accent, 0.65) : "transparent"

        Row {
            id: chipRow
            anchors.centerIn: parent
            spacing: Commons.Style.space(5)

            PlainText {
                visible: chip.selected
                text: "✓"
                color: Commons.Color.accent
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.caption
                font.bold: true
                anchors.verticalCenter: parent.verticalCenter
            }

            PlainText {
                text: chip.label
                color: chip.selected ? root.fg : root.muted
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.caption
                font.bold: chip.selected
                anchors.verticalCenter: parent.verticalCenter
            }
        }

        MouseArea {
            id: chipMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: chip.clicked()
        }
    }

    component CopyCard: Column {
        id: card

        property string label: ""
        property string cmd: ""
        property string tag: ""
        readonly property bool copied: root.copiedTag === tag

        spacing: Commons.Style.space(4)

        PlainText {
            width: card.width
            text: card.label
            color: root.muted
            font.family: Commons.Style.font.family
            font.pixelSize: Commons.Style.font.caption
            wrapMode: Text.Wrap
        }

        Rectangle {
            width: card.width
            height: Commons.Style.space(32)
            radius: Commons.Style.space(7)
            color: cardMouse.containsMouse ? Commons.Util.alpha(Commons.Color.foreground, 0.11) : Commons.Util.alpha(Commons.Color.foreground, 0.06)

            PlainText {
                anchors.left: parent.left
                anchors.right: copyHint.left
                anchors.verticalCenter: parent.verticalCenter
                anchors.leftMargin: Commons.Style.space(10)
                anchors.rightMargin: Commons.Style.space(8)
                text: card.cmd
                elide: Text.ElideRight
                color: root.fg
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.caption
            }

            PlainText {
                id: copyHint
                anchors.right: parent.right
                anchors.rightMargin: Commons.Style.space(10)
                anchors.verticalCenter: parent.verticalCenter
                text: card.copied ? "✓ " + strings.t("alerts.copied") : strings.t("alerts.copy")
                color: card.copied ? Commons.Color.accent : root.muted
                font.family: Commons.Style.font.family
                font.pixelSize: Commons.Style.font.caption
            }

            MouseArea {
                id: cardMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: root.copyText(card.tag, card.cmd)
            }
        }
    }
}
