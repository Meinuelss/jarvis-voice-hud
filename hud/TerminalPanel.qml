import QtQuick
import QtQuick.Layouts

Rectangle {
    id: root

    property bool open: false
    property string title: ""
    property string output: ""
    property color accentColor: "#00E5FF"
    signal closeRequested()

    visible: root.open || height > 2
    radius: 10
    color: "#CC030B14"
    border.color: Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.35)
    border.width: 1
    clip: true

    Layout.fillWidth: true
    Layout.minimumHeight: root.open ? 180 : 0
    Layout.preferredHeight: root.open ? 250 : 0
    Behavior on Layout.preferredHeight {
        NumberAnimation { duration: 220; easing.type: Easing.OutCubic }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        // Stark console title bar
        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 32
            color: "#1A00E5FF"

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 14
                anchors.rightMargin: 12
                spacing: 10

                Rectangle {
                    width: 8
                    height: 8
                    radius: 4
                    color: "#00E676"
                }

                Text {
                    Layout.fillWidth: true
                    text: "CONSOLE // " + (root.title || "EXEC")
                    color: "#80DEEA"
                    font.family: "JetBrains Mono, monospace"
                    font.pixelSize: 11
                    font.bold: true
                    font.letterSpacing: 1.8
                    elide: Text.ElideRight
                }

                Text {
                    text: "✕"
                    color: "#607D8B"
                    font.family: "JetBrains Mono, monospace"
                    font.pixelSize: 13
                    MouseArea {
                        anchors.fill: parent
                        anchors.margins: -6
                        cursorShape: Qt.PointingHandCursor
                        onClicked: root.closeRequested()
                    }
                }
            }
        }

        // Scrollable live monospace output
        Flickable {
            id: flick
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.margins: 12
            contentWidth: width
            contentHeight: outText.implicitHeight
            clip: true

            onContentHeightChanged: {
                if (contentHeight > height) {
                    contentY = contentHeight - height
                }
            }

            Text {
                id: outText
                width: flick.width
                text: root.output
                color: "#B2FFEA"
                font.family: "JetBrains Mono, monospace"
                font.pixelSize: 13
                wrapMode: Text.WrapAnywhere
                lineHeight: 1.32
            }
        }
    }
}
