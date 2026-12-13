import QtQuick
import qs.Commons as Commons

Rectangle {
    id: root

    property string text: ""
    property string tooltip: ""
    property bool primary: false
    property bool danger: false
    property bool compact: false

    signal clicked()

    implicitWidth: compact
        ? Math.max(Commons.Style.space(64), label.implicitWidth + Commons.Style.space(20))
        : Commons.Style.space(primary ? 40 : 38)
    implicitHeight: Commons.Style.space((primary && !compact) ? 40 : 36)
    radius: (primary && !compact) ? width / 2 : Commons.Style.space(8)
    color: danger
        ? (mouse.containsMouse ? Commons.Util.alpha(Commons.Color.urgent, 0.28) : Commons.Util.alpha(Commons.Color.urgent, 0.18))
        : primary
            ? Commons.Color.accent
            : (mouse.containsMouse ? Commons.Util.alpha(Commons.Color.foreground, 0.12) : Commons.Util.alpha(Commons.Color.foreground, 0.045))
    border.width: danger ? 1 : 0
    border.color: danger ? Commons.Util.alpha(Commons.Color.urgent, 0.55) : "transparent"
    opacity: enabled ? 1 : 0.35
    Accessible.role: Accessible.Button
    Accessible.name: tooltip || text

    PlainText {
        id: label

        anchors.centerIn: parent
        text: root.text
        color: root.danger
            ? Commons.Color.urgent
            : root.primary
                ? Commons.Color.background
                : Commons.Color.popups.text
        font.family: Commons.Style.font.family
        font.pixelSize: root.compact ? Commons.Style.font.bodySmall : Commons.Style.font.title
        font.bold: root.danger
    }

    MouseArea {
        id: mouse

        anchors.fill: parent
        enabled: root.enabled
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.clicked()
    }

    Behavior on color {
        ColorAnimation {
            duration: Commons.Style.duration(120)
            easing.type: Easing.OutCubic
        }
    }
}
