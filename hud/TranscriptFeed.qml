import QtQuick
import QtQuick.Layouts

Item {
    id: root

    property string lastUser: ""
    property string lastJarvis: ""
    property var bands: []
    property real micLevel: 0.0
    property real ttsLevel: 0.0
    property string activeTool: ""
    property string jarvisState: "STANDBY"
    property color accentColor: "#00E5FF"
    property bool terminalVisible: false
    property string terminalTitle: ""
    property string terminalOutput: ""
    signal closeTerminalRequested()

    readonly property bool hasMessages: root.lastUser.length > 0 || root.lastJarvis.length > 0

    ColumnLayout {
        anchors.fill: parent
        spacing: 16

        // === 1. SLEEK SYMMETRICAL PLASMA EQUALIZER ===
        Canvas {
            id: eqCanvas
            Layout.fillWidth: true
            Layout.preferredHeight: 46
            antialiasing: true

            Timer {
                interval: 25
                running: true
                repeat: true
                onTriggered: eqCanvas.requestPaint()
            }

            onPaint: {
                var ctx = getContext("2d")
                var w = width
                var h = height
                var cy = h / 2
                ctx.clearRect(0, 0, w, h)

                ctx.strokeStyle = Qt.rgba(root.accentColor.r, root.accentColor.g, root.accentColor.b, 0.22)
                ctx.lineWidth = 1
                ctx.beginPath()
                ctx.moveTo(0, cy)
                ctx.lineTo(w, cy)
                ctx.stroke()

                var bArr = root.bands || []
                var numBars = 48
                var gap = w / numBars
                var barW = Math.max(2.5, gap * 0.42)
                var energy = Math.max(root.micLevel, root.ttsLevel)

                for (var i = 0; i < numBars; i++) {
                    var distFromCenter = Math.abs(i - (numBars - 1) / 2) / ((numBars - 1) / 2)
                    var bIdx = Math.min(23, Math.floor(distFromCenter * 23))
                    var val = (bIdx < bArr.length) ? bArr[bIdx] : 0.0
                    var taper = Math.cos(distFromCenter * Math.PI * 0.48)
                    var barH = Math.max(2, (val * 0.85 + energy * 0.15) * (h * 0.92) * taper)
                    var x = i * gap + (gap - barW) / 2

                    ctx.fillStyle = Qt.rgba(
                        root.accentColor.r,
                        root.accentColor.g,
                        root.accentColor.b,
                        0.28 + val * 0.72
                    )
                    ctx.fillRect(x, cy - barH / 2, barW, barH)
                }
            }
        }

        // === 2. FLOATING HOLOGRAPHIC TOOL CHIP ===
        Item {
            Layout.fillWidth: true
            Layout.preferredHeight: root.activeTool.length > 0 ? 34 : 0
            visible: root.activeTool.length > 0

            Rectangle {
                anchors.centerIn: parent
                height: 32
                width: Math.min(parent.width, toolRow.implicitWidth + 32)
                radius: 16
                color: "#1AFFB300"
                border.color: "#88FFB300"
                border.width: 1

                RowLayout {
                    id: toolRow
                    anchors.centerIn: parent
                    spacing: 10

                    Rectangle {
                        width: 8
                        height: 8
                        radius: 4
                        color: "#FFB300"
                        SequentialAnimation on opacity {
                            loops: Animation.Infinite
                            running: root.activeTool.length > 0
                            NumberAnimation { to: 0.2; duration: 400 }
                            NumberAnimation { to: 1.0; duration: 400 }
                        }
                    }

                    Text {
                        text: root.activeTool.toUpperCase()
                        color: "#FFE082"
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 12
                        font.letterSpacing: 1.8
                        elide: Text.ElideRight
                        Layout.maximumWidth: root.width - 80
                    }
                }
            }
        }

        // === 3. ONLY LAST USER PROMPT + LAST JARVIS REPLY ===
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true

            Column {
                anchors.centerIn: parent
                spacing: 8
                visible: !root.hasMessages

                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    text: root.jarvisState === "STANDBY"
                          ? "IN PAUSA — DI' \"HEY JARVIS\" O SCRIVI SOTTO"
                          : "IN ASCOLTO — PARLA O SCRIVI QUI SOTTO"
                    color: "#B2EBF2"
                    opacity: 0.82
                    font.family: "JetBrains Mono, monospace"
                    font.pixelSize: 15
                    font.letterSpacing: 3
                }
            }

            ColumnLayout {
                anchors.fill: parent
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                anchors.topMargin: 6
                anchors.bottomMargin: 6
                spacing: 16
                visible: root.hasMessages

                // Last Manuel prompt (compact)
                RowLayout {
                    Layout.fillWidth: true
                    spacing: 14
                    visible: root.lastUser.length > 0
                    opacity: root.lastJarvis.length > 0 ? 0.62 : 1.0
                    Behavior on opacity { NumberAnimation { duration: 200 } }

                    Rectangle {
                        Layout.preferredWidth: 3
                        Layout.fillHeight: true
                        Layout.minimumHeight: 22
                        radius: 2
                        color: "#448AFF"
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Text {
                            text: "MANUEL"
                            color: "#82B1FF"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 11
                            font.bold: true
                            font.letterSpacing: 3.5
                        }
                        Text {
                            Layout.fillWidth: true
                            text: root.lastUser
                            color: root.lastJarvis.length > 0 ? "#B0BEC5" : "#E3F2FD"
                            font.family: "Inter, Noto Sans, sans-serif"
                            font.pixelSize: root.lastJarvis.length > 0 ? 15 : 19
                            wrapMode: Text.Wrap
                            maximumLineCount: 3
                            elide: Text.ElideRight
                        }
                    }
                }

                // Last J.A.R.V.I.S. response (scrollable for detailed/exhaustive explanations!)
                RowLayout {
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    spacing: 14
                    visible: root.lastJarvis.length > 0

                    Rectangle {
                        Layout.preferredWidth: 3
                        Layout.fillHeight: true
                        Layout.minimumHeight: 28
                        radius: 2
                        color: root.accentColor
                    }

                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        spacing: 5

                        Text {
                            text: "J.A.R.V.I.S."
                            color: root.accentColor
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 11
                            font.bold: true
                            font.letterSpacing: 3.5
                        }

                        Flickable {
                            id: replyFlick
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            contentWidth: width
                            contentHeight: replyTxt.implicitHeight
                            clip: true
                            boundsBehavior: Flickable.StopAtBounds

                            onContentHeightChanged: {
                                if (contentHeight <= height) contentY = 0
                            }

                            Text {
                                id: replyTxt
                                width: replyFlick.width
                                text: root.lastJarvis
                                color: "#F0FDFF"
                                font.family: "Inter, Noto Sans, sans-serif"
                                font.pixelSize: root.lastJarvis.length > 350 ? 16 : (root.terminalVisible ? 18 : 20)
                                font.weight: Font.Normal
                                wrapMode: Text.Wrap
                                lineHeight: 1.4
                            }
                        }
                    }
                }
            }
        }

        // === 4. COLLAPSIBLE LIVE COMMAND TERMINAL ===
        TerminalPanel {
            open: root.terminalVisible
            title: root.terminalTitle
            output: root.terminalOutput
            accentColor: root.accentColor
            onCloseRequested: root.closeTerminalRequested()
        }
    }
}
