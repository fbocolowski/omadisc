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

    // Preview hook for `omarchy agent look plugin --set previewPreset=playing|ripping|data|empty|nodrive`.
    property string previewPreset: ""
    property bool previewMode: previewPreset !== ""

    property var deckState: previewMode ? Model.previewDeckState(previewPreset) : Model.defaultDeckState()
    property string commandError: ""
    property var queue: []
    property bool cancelArmed: false
    property bool logExpanded: false
    property bool refreshing: false
    property string copiedTag: ""

    onPreviewPresetChanged: {
        if (previewPreset !== "")
            deckState = Model.previewDeckState(previewPreset);
    }

    // --- Settings from ~/.config/omarchy/shell.json ---
    readonly property string visibilityMode: {
        var v = settings && settings.visibility ? String(settings.visibility) : "drive";
        return (v === "always" || v === "drive" || v === "media") ? v : "drive";
    }
    readonly property bool musicbrainzEnabled: !(settings && settings.musicbrainzLookup === false)
    readonly property string configuredRipDir: settings && settings.ripDir ? String(settings.ripDir) : ""

    onMusicbrainzEnabledChanged: {
        if (!previewMode)
            command("config", { "musicbrainz": musicbrainzEnabled });
    }

    // --- Derived state ---
    readonly property bool hasDrive: !!deckState.present
    readonly property bool slotLoading: !!deckState.slotLoading
    readonly property bool hasDisc: deckState.status === "ready"
    readonly property bool audio: deckState.kind === "audio" || deckState.kind === "mixed"
    readonly property var tracks: deckState.tracks || []
    readonly property int trackIndex: Math.max(0, Math.min(tracks.length - 1, deckState.track || 0))
    readonly property var currentTrack: tracks.length ? tracks[trackIndex] : null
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
    readonly property var diagnosticLog: Model.diagnosticLines(deckState, strings.t("rip.logEmpty"))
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
    readonly property string missingCommand: Model.missingInstallCommand(missingMap)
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
        if (deckState.title && deckState.title !== "" && deckState.title !== "Audio CD" && deckState.title !== "Data disc" && deckState.title !== "No disc")
            return deckState.title;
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
        if (playing && currentTrack)
            return currentTrack.title + (deckState.artist ? " — " + deckState.artist : "");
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

    function triggerRefresh() {
        refreshing = true;
        refreshFeedbackTimer.restart();
        command("refresh");
    }

    function adjustVolume(delta) {
        if (!audio || ripping)
            return;
        var next = Math.min(100, Math.max(0, volumePercent + delta));
        command("volume", next);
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
        if (canRip)
            command("rip", configuredRipDir);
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

        command: root.musicbrainzEnabled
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
        contentWidth: fittedContentWidth(Commons.Style.space(480))
        contentHeight: fittedContentHeight(body.implicitHeight)

        PanelKeyCatcher {
            id: keys

            anchors.fill: parent
            onCloseRequested: root.close()
            onTabRequested: function(direction) {
                root.switchPanel(direction);
            }
            onActivateRequested: {
                if (root.canPlay)
                    root.command("play");
            }
            onMoveRequested: function(dx, dy) {
                if (!root.audio || root.ripping)
                    return;
                if (dx)
                    root.command(dx > 0 ? "next" : "previous");
                else
                    root.adjustVolume(-dy * 5);
            }
            onTextKey: function(text) {
                var lower = String(text || "").toLowerCase();
                if (lower === "r")
                    root.triggerRefresh();
                else if (lower === "f" && (root.canRip || root.ripping))
                    root.triggerRipOrCancel();
                else if (lower === "l")
                    root.logExpanded = !root.logExpanded;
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
                    spacing: Commons.Style.space(14)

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
                            y: Commons.Style.space(25)
                            width: parent.width
                            text: {
                                if (!root.hasDrive)
                                    return strings.t("drive.none");
                                var modelText = root.deckState.model || strings.t("drive.default");
                                var bus = root.deckState.transport ? " · " + String(root.deckState.transport).toUpperCase() : "";
                                return modelText + bus;
                            }
                            elide: Text.ElideRight
                            color: root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.bodySmall
                        }
                    }

                    PanelSeparator {
                        foreground: root.fg
                    }

                    // --- Hero (Cover art sleeve + spinning disc, or full disc when no cover) ---
                    Item {
                        width: parent.width
                        height: Math.max(Commons.Style.space(176), heroText.implicitHeight)

                        // Visual artwork on the right
                        Item {
                            id: artStage

                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            width: Math.min(Commons.Style.space(178), parent.width * 0.42)
                            height: Commons.Style.space(160)

                            // Full disc when no cover art is available
                            Disc {
                                visible: root.coverUrl === "" || coverImage.status !== Image.Ready
                                anchors.centerIn: parent
                                width: Math.min(parent.width, Commons.Style.space(156))
                                height: width
                                hasDisc: root.hasDisc || root.ripping
                                spinning: root.discSpinning && root.opened
                            }

                            // Album cover sleeve + peeking spinning disc when cover art is loaded
                            Item {
                                visible: root.coverUrl !== "" && coverImage.status === Image.Ready
                                anchors.fill: parent

                                Disc {
                                    anchors.right: parent.right
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: Commons.Style.space(124)
                                    height: width
                                    hasDisc: true
                                    spinning: root.discSpinning && root.opened
                                }

                                Rectangle {
                                    anchors.left: parent.left
                                    anchors.verticalCenter: parent.verticalCenter
                                    width: Commons.Style.space(130)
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
                                    text: root.deckState.kind === "mixed"
                                        ? strings.t("badge.mixed")
                                        : root.audio
                                            ? strings.t("badge.audio")
                                            : root.hasDisc
                                                ? strings.t("badge.data")
                                                : strings.t("badge.drive")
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
                        }
                    }

                    // --- Rip progress meter (replaces seek bar while ripping) ---
                    Column {
                        visible: root.ripping
                        width: parent.width
                        spacing: Commons.Style.space(6)

                        Rectangle {
                            width: parent.width
                            height: Commons.Style.space(5)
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

                    // --- Audio seek slider (when audio CD & not ripping) ---
                    Column {
                        visible: root.audio && !root.ripping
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
                        height: Commons.Style.space(root.audio ? 50 : 38)

                        // Volume percentage readout (no slider; scroll or ↑/↓ adjusts)
                        Rectangle {
                            visible: root.audio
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

                        // Playback transport (center, audio mode)
                        Row {
                            visible: root.audio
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

                        // Left action when non-audio (Open files / Open rips)
                        Row {
                            visible: !root.audio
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

                            DeckButton {
                                visible: !root.hasDisc && root.ripOutputShort !== ""
                                compact: true
                                text: "󰉋 " + strings.t("rip.openRips")
                                onClicked: {
                                    root.command("open-rips", root.configuredRipDir);
                                    root.close();
                                }
                            }
                        }

                        // Right actions: compact Rip/Cancel + Eject (no Close tray on slot-loading drives)
                        Row {
                            anchors.right: parent.right
                            anchors.verticalCenter: parent.verticalCenter
                            spacing: Commons.Style.space(6)

                            DeckButton {
                                visible: root.audio || root.ripping
                                compact: true
                                danger: root.ripping && root.cancelArmed
                                enabled: root.ripping || root.canRip
                                text: root.ripping
                                    ? (root.cancelArmed ? strings.t("rip.confirmCancel") : "󰓛 " + strings.t("rip.cancel"))
                                    : "󰇚 " + strings.t("rip.button")
                                tooltip: root.ripping ? strings.t("rip.cancel") : strings.t("rip.button")
                                onClicked: root.triggerRipOrCancel()
                            }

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

                    // --- Rip outcome banner (done / cancelled) ---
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

                    // --- Actionable copy-to-clipboard command card (never runs sudo/pacman) ---
                    Column {
                        visible: root.fixCommand !== "" || root.missingCommand !== ""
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
                            visible: root.missingCommand !== ""
                            width: parent.width
                            label: strings.t("alerts.missingTools")
                            cmd: root.missingCommand
                            tag: "missing"
                        }
                    }

                    // --- General error text ---
                    PlainText {
                        width: parent.width
                        visible: text !== "" && root.fixCommand === ""
                        text: root.effectiveError
                        wrapMode: Text.Wrap
                        color: Commons.Color.urgent
                        font.family: Commons.Style.font.family
                        font.pixelSize: Commons.Style.font.bodySmall
                    }

                    // --- Collapsible Diagnostics & Rip Log (always toggleable with L or click) ---
                    Column {
                        visible: root.logExpanded
                        width: parent.width
                        spacing: Commons.Style.space(6)

                        PanelSeparator {
                            foreground: root.fg
                        }

                        PlainText {
                            text: strings.t("rip.logTitle")
                            color: root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.caption
                            font.letterSpacing: 1.4
                        }

                        Rectangle {
                            width: parent.width
                            height: Math.min(Commons.Style.space(150), Math.max(Commons.Style.space(52), logContent.implicitHeight + Commons.Style.space(16)))
                            radius: Commons.Style.space(7)
                            color: Commons.Util.alpha(Commons.Color.foreground, 0.05)

                            Flickable {
                                anchors.fill: parent
                                anchors.margins: Commons.Style.space(8)
                                contentWidth: width
                                contentHeight: logContent.implicitHeight
                                clip: true

                                PlainText {
                                    id: logContent
                                    width: parent.width
                                    text: root.diagnosticLog.join("\n")
                                    color: root.muted
                                    font.family: Commons.Style.font.family
                                    font.pixelSize: Commons.Style.font.caption
                                    wrapMode: Text.WrapAnywhere
                                }
                            }
                        }
                    }

                    // --- Track list ---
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
                            text: strings.t("rip.log") + (root.logExpanded ? " ▾" : " ▸")
                            color: root.logExpanded ? Commons.Color.accent : root.muted
                            font.family: Commons.Style.font.family
                            font.pixelSize: Commons.Style.font.caption

                            MouseArea {
                                anchors.fill: parent
                                anchors.margins: -Commons.Style.space(4)
                                cursorShape: Qt.PointingHandCursor
                                onClicked: root.logExpanded = !root.logExpanded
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
                            readonly property bool playingRow: !root.ripping && index === root.trackIndex && !!root.deckState.loaded
                            readonly property bool rippingActiveRow: root.ripping && root.ripInfo.track === row.modelData.number
                            readonly property bool rippingDoneRow: root.ripping && root.ripInfo.track > row.modelData.number && row.modelData.audio
                            readonly property bool highlighted: playingRow || rippingActiveRow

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

                            PlainText {
                                x: Commons.Style.space(48)
                                width: parent.width - Commons.Style.space(116)
                                anchors.verticalCenter: parent.verticalCenter
                                text: row.modelData.title + (row.modelData.audio ? "" : strings.t("tracks.dataSuffix"))
                                elide: Text.ElideRight
                                color: row.highlighted ? Commons.Color.accent : root.fg
                                font.family: Commons.Style.font.family
                                font.pixelSize: Commons.Style.font.body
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
                                onClicked: root.command("track", row.index)
                            }
                        }
                    }

                    // --- Keyboard hint footer ---
                    Item {
                        width: parent.width
                        height: Commons.Style.space(18)

                        PlainText {
                            text: root.audio ? strings.t("footer.audio") : strings.t("footer.idle")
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
