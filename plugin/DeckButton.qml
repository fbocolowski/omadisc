import QtQuick
import qs.Commons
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
        ? Math.max(Style.space(64), label.implicitWidth + Style.space(20))
        : Style.space(primary ? 48 : 38)
    implicitHeight: Style.space(primary ? 48 : 36)
    radius: primary ? width / 2 : Style.space(8)
    color: danger
        ? (mouse.containsMouse ? Util.alpha(Commons.Color.urgent, 0.28) : Util.alpha(Commons.Color.urgent, 0.18))
        : primary
            ? Commons.Color.accent
            : (mouse.containsMouse ? Util.alpha(Commons.Color.foreground, 0.12) : Util.alpha(Commons.Color.foreground, 0.045))
    border.width: danger ? 1 : 0
    border.color: danger ? Util.alpha(Commons.Color.urgent, 0.55) : "transparent"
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
        font.family: Style.font.family
        font.pixelSize: root.compact ? Style.font.bodySmall : Style.font.title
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
            duration: Style.duration(120)
            easing.type: Easing.OutCubic
        }
    }
}
