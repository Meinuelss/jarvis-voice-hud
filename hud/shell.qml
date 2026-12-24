import QtQuick
import QtQuick.Layouts
import QtWebSockets
import Quickshell

ShellRoot {
    id: shellRoot

    FloatingWindow {
        id: win
        title: "JARVIS_HUD"
        visible: true
        implicitWidth: 1080
        implicitHeight: 1920
        color: "#03070D"

        readonly property bool isLandscape: width > height

        // Live state driven by jarvis_daemon.py over WebSocket
        property string jarvisState: "STANDBY"
        property real micLevel: 0.0
        property real ttsLevel: 0.0
        property var bands: []
        property real silenceRemaining: 15.0
        property real silenceTimeout: 15.0
        property string activeTool: ""
        property var messages: []
        property string lastUser: ""
        property string lastJarvis: ""
        property bool terminalVisible: false
        property string terminalTitle: ""
        property string terminalOutput: ""
        property bool textMuted: true
        property int cpuPct: 0
        property int ramPct: 0
        property bool dockConnected: false
        property bool homelabOnline: false
        property bool aecActive: false
        property string sttBackend: "GOOGLE-IT"
        property string ttsBackend: "DIEGO"
        property int timerRemaining: 0
        property string conversationId: ""
        property bool wsConnected: false
        property string clockTime: ""
        property string clockDate: ""

        readonly property color accentColor: {
            if (!wsConnected) return "#546E7A"
            if (jarvisState === "APPROVAL") return "#FF9100"
            if (jarvisState === "THINKING" || jarvisState === "CONNECTING") return "#FFB300"
            if (jarvisState === "SPEAKING") return "#40C4FF"
            return "#00E5FF"
        }

        function sendPrompt(rawText) {
            var t = rawText.trim()
            if (t.length === 0 || ws.status !== WebSocket.Open) return
            ws.sendTextMessage(JSON.stringify({
                cmd: "text_prompt",
                text: t,
                muted: win.textMuted
            }))
        }

        function setTyping(active) {
            if (ws.status === WebSocket.Open) {
                ws.sendTextMessage(JSON.stringify({ cmd: "typing", active: active }))
            }
        }

        function closeTerminal() {
            if (ws.status === WebSocket.Open) {
                ws.sendTextMessage(JSON.stringify({ cmd: "close_terminal" }))
            }
        }

        // WebSocket connection to local jarvis_daemon.py
        WebSocket {
            id: ws
            url: "ws://127.0.0.1:8765"
            active: true

            onStatusChanged: {
                if (ws.status === WebSocket.Open) {
                    win.wsConnected = true
                } else if (ws.status === WebSocket.Closed || ws.status === WebSocket.Error) {
                    win.wsConnected = false
                    reconnectTimer.start()
                }
            }

            onTextMessageReceived: function(message) {
                try {
                    var d = JSON.parse(message)
                    if (d.state !== undefined) win.jarvisState = d.state
                    if (d.micLevel !== undefined) win.micLevel = d.micLevel
                    if (d.ttsLevel !== undefined) win.ttsLevel = d.ttsLevel
                    if (d.bands !== undefined) win.bands = d.bands
                    if (d.silenceRemaining !== undefined) win.silenceRemaining = d.silenceRemaining
                    if (d.silenceTimeout !== undefined) win.silenceTimeout = d.silenceTimeout
                    if (d.activeTool !== undefined) win.activeTool = d.activeTool
                    if (d.messages !== undefined) win.messages = d.messages
                    if (d.lastUser !== undefined) win.lastUser = d.lastUser
                    if (d.lastJarvis !== undefined) win.lastJarvis = d.lastJarvis
                    if (d.terminalVisible !== undefined) win.terminalVisible = d.terminalVisible
                    if (d.terminalTitle !== undefined) win.terminalTitle = d.terminalTitle
                    if (d.terminalOutput !== undefined) win.terminalOutput = d.terminalOutput
                    if (d.cpu !== undefined) win.cpuPct = d.cpu
                    if (d.ram !== undefined) win.ramPct = d.ram
                    if (d.dockConnected !== undefined) win.dockConnected = d.dockConnected
                    if (d.homelabOnline !== undefined) win.homelabOnline = d.homelabOnline
                    if (d.aecActive !== undefined) win.aecActive = d.aecActive
                    if (d.sttBackend !== undefined) win.sttBackend = d.sttBackend
                    if (d.ttsBackend !== undefined) win.ttsBackend = d.ttsBackend
                    if (d.timerRemaining !== undefined) win.timerRemaining = d.timerRemaining
                    if (d.conversationId !== undefined) win.conversationId = d.conversationId
                } catch (e) {}
            }
        }

        Timer {
            id: reconnectTimer
            interval: 2000
            repeat: false
            onTriggered: {
                ws.active = false
                ws.active = true
            }
        }

        Timer {
            interval: 1000
            running: true
            repeat: true
            triggeredOnStart: true
            onTriggered: {
                var now = new Date()
                win.clockTime = Qt.formatDateTime(now, "HH:mm:ss")
                win.clockDate = Qt.formatDateTime(now, "ddd dd MMM yyyy").toUpperCase()
            }
        }

        // Futuristic Stark HUD tactical grid background
        Canvas {
            anchors.fill: parent
            onPaint: {
                var ctx = getContext("2d")
                ctx.clearRect(0, 0, width, height)
                ctx.strokeStyle = "rgba(0, 229, 255, 0.045)"
                ctx.lineWidth = 1
                var step = 54
                for (var x = 0; x < width; x += step) {
                    ctx.beginPath(); ctx.moveTo(x, 0); ctx.lineTo(x, height); ctx.stroke()
                }
                for (var y = 0; y < height; y += step) {
                    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(width, y); ctx.stroke()
                }
                ctx.strokeStyle = "rgba(0, 229, 255, 0.45)"
                ctx.lineWidth = 2.5
                var m = 20
                var l = 34
                ctx.beginPath(); ctx.moveTo(m, m + l); ctx.lineTo(m, m); ctx.lineTo(m + l, m); ctx.stroke()
                ctx.beginPath(); ctx.moveTo(width - m - l, m); ctx.lineTo(width - m, m); ctx.lineTo(width - m, m + l); ctx.stroke()
                ctx.beginPath(); ctx.moveTo(m, height - m - l); ctx.lineTo(m, height - m); ctx.lineTo(m + l, height - m); ctx.stroke()
                ctx.beginPath(); ctx.moveTo(width - m - l, height - m); ctx.lineTo(width - m, height - m); ctx.lineTo(width - m, height - m - l); ctx.stroke()
            }
        }

        ColumnLayout {
            anchors.fill: parent
            anchors.margins: win.isLandscape ? 32 : 44
            spacing: win.isLandscape ? 16 : 22

            // === HEADER TELEMETRY BAR ===
            RowLayout {
                Layout.fillWidth: true
                Layout.preferredHeight: win.isLandscape ? 82 : 108

                ColumnLayout {
                    spacing: 4
                    RowLayout {
                        spacing: 12
                        Rectangle {
                            width: 12
                            height: 12
                            radius: 6
                            color: win.wsConnected ? (win.jarvisState === "STANDBY" ? "#00ACC1" : "#00E676") : "#FF5252"
                        }
                        Text {
                            text: "J.A.R.V.I.S."
                            color: "#E0F7FA"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: win.isLandscape ? 28 : 34
                            font.bold: true
                            font.letterSpacing: 8
                        }
                    }
                    Text {
                        text: "STARK // NEURAL VOICE & COMMAND INTERFACE"
                        color: "#4DD0E1"
                        opacity: 0.8
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 11
                        font.letterSpacing: 2.5
                    }
                    RowLayout {
                        spacing: 8
                        Layout.topMargin: 4
                        Repeater {
                            model: [
                                { label: "AEC", val: win.aecActive ? "ON" : "OFF", ok: win.aecActive },
                                { label: "HOMELAB", val: win.homelabOnline ? "UP" : "DOWN", ok: win.homelabOnline },
                                { label: "STT", val: win.sttBackend.indexOf("GROQ") === 0 ? "GROQ" : "IT", ok: true },
                                { label: "CPU", val: win.cpuPct + "%", ok: win.cpuPct < 80 },
                                { label: "RAM", val: win.ramPct + "%", ok: win.ramPct < 85 }
                            ]
                            Rectangle {
                                height: 24
                                width: pillTxt.implicitWidth + 16
                                radius: 4
                                color: modelData.ok ? "#1800E5FF" : "#22FF5252"
                                border.color: modelData.ok ? "#5500E5FF" : "#88FF5252"
                                border.width: 1
                                Text {
                                    id: pillTxt
                                    anchors.centerIn: parent
                                    text: modelData.label + " " + modelData.val
                                    color: modelData.ok ? "#80DEEA" : "#FF8A80"
                                    font.family: "JetBrains Mono, monospace"
                                    font.pixelSize: 11
                                    font.bold: true
                                }
                            }
                        }
                    }
                }

                Item { Layout.fillWidth: true }

                ColumnLayout {
                    Layout.alignment: Qt.AlignRight | Qt.AlignTop
                    spacing: 4
                    Text {
                        Layout.alignment: Qt.AlignRight
                        text: win.clockTime
                        color: "#00E5FF"
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: win.isLandscape ? 32 : 38
                        font.bold: true
                        font.letterSpacing: 3
                    }
                    Text {
                        Layout.alignment: Qt.AlignRight
                        text: win.clockDate
                        color: "#80DEEA"
                        opacity: 0.75
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 12
                        font.letterSpacing: 2
                    }
                    Rectangle {
                        Layout.alignment: Qt.AlignRight
                        Layout.topMargin: 2
                        visible: win.timerRemaining > 0
                        height: 26
                        width: timerTxt.implicitWidth + 20
                        radius: 6
                        color: "#24FFB300"
                        border.color: "#AAFFB300"
                        border.width: 1
                        Text {
                            id: timerTxt
                            anchors.centerIn: parent
                            text: "⏱ TIMER " + String(Math.floor(win.timerRemaining / 60)).padStart(2, "0") + ":" + String(win.timerRemaining % 60).padStart(2, "0")
                            color: "#FFE082"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 12
                            font.bold: true
                            font.letterSpacing: 1.5
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true
                height: 1
                color: "#3300E5FF"
            }

            // === ADAPTIVE BODY (PORTRAIT ON DP-8 VERTICAL · 2-COLUMN LANDSCAPE ON eDP-1 LAPTOP) ===
            Item {
                id: bodyArea
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 200

                // LANDSCAPE (eDP-1 laptop): Arc Reactor left (38%) | Transcript + Terminal right (62%)
                RowLayout {
                    anchors.fill: parent
                    spacing: 28
                    visible: win.isLandscape

                    ArcReactor {
                        Layout.preferredWidth: Math.round(bodyArea.width * 0.38)
                        Layout.fillHeight: true
                        jarvisState: win.jarvisState
                        micLevel: win.micLevel
                        ttsLevel: win.ttsLevel
                        bands: win.bands
                        connected: win.wsConnected
                    }

                    TranscriptFeed {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        lastUser: win.lastUser
                        lastJarvis: win.lastJarvis
                        bands: win.bands
                        micLevel: win.micLevel
                        ttsLevel: win.ttsLevel
                        activeTool: win.activeTool
                        jarvisState: win.jarvisState
                        accentColor: win.accentColor
                        terminalVisible: win.terminalVisible
                        terminalTitle: win.terminalTitle
                        terminalOutput: win.terminalOutput
                        onCloseTerminalRequested: win.closeTerminal()
                    }
                }

                // PORTRAIT (DP-8 vertical monitor): Arc Reactor top | Transcript + Terminal bottom
                ColumnLayout {
                    anchors.fill: parent
                    spacing: 18
                    visible: !win.isLandscape

                    ArcReactor {
                        Layout.fillWidth: true
                        Layout.preferredHeight: win.terminalVisible ? Math.round(bodyArea.height * 0.40) : Math.round(bodyArea.height * 0.52)
                        Behavior on Layout.preferredHeight { NumberAnimation { duration: 220; easing.type: Easing.OutCubic } }
                        jarvisState: win.jarvisState
                        micLevel: win.micLevel
                        ttsLevel: win.ttsLevel
                        bands: win.bands
                        connected: win.wsConnected
                    }

                    TranscriptFeed {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        lastUser: win.lastUser
                        lastJarvis: win.lastJarvis
                        bands: win.bands
                        micLevel: win.micLevel
                        ttsLevel: win.ttsLevel
                        activeTool: win.activeTool
                        jarvisState: win.jarvisState
                        accentColor: win.accentColor
                        terminalVisible: win.terminalVisible
                        terminalTitle: win.terminalTitle
                        terminalOutput: win.terminalOutput
                        onCloseTerminalRequested: win.closeTerminal()
                    }
                }
            }

            // === MANUAL TEXT PROMPT INPUT BAR (ALWAYS VISIBLE AT BOTTOM · MUTED BY DEFAULT) ===
            Rectangle {
                Layout.fillWidth: true
                Layout.preferredHeight: 52
                radius: 10
                color: promptInput.activeFocus ? "#220A263D" : "#D9071524"
                border.color: promptInput.activeFocus ? "#CC00E5FF" : "#6600E5FF"
                border.width: promptInput.activeFocus ? 2 : 1

                RowLayout {
                    anchors.fill: parent
                    anchors.leftMargin: 16
                    anchors.rightMargin: 10
                    spacing: 12

                    Text {
                        text: ">"
                        color: "#00E5FF"
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 18
                        font.bold: true
                    }

                    Item {
                        Layout.fillWidth: true
                        Layout.fillHeight: true

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.IBeamCursor
                            onClicked: promptInput.forceActiveFocus()
                        }

                        Text {
                            anchors.verticalCenter: parent.verticalCenter
                            text: "Scrivi un prompt a J.A.R.V.I.S. (Invio per inviare)..."
                            color: "#78909C"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 14
                            visible: promptInput.text.length === 0 && !promptInput.activeFocus
                        }

                        TextInput {
                            id: promptInput
                            anchors.fill: parent
                            verticalAlignment: TextInput.AlignVCenter
                            color: "#E0F7FA"
                            selectionColor: "#5500E5FF"
                            selectedTextColor: "#FFFFFF"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 15
                            clip: true

                            onActiveFocusChanged: { if (!activeFocus) win.setTyping(false) }
                            onTextChanged: win.setTyping(text.length > 0)

                            Keys.onReturnPressed: doSend()
                            Keys.onEnterPressed: doSend()
                            Keys.onEscapePressed: { text = ""; focus = false }

                            function doSend() {
                                if (text.trim().length === 0) return
                                win.sendPrompt(text)
                                text = ""
                                promptInput.forceActiveFocus()
                            }
                        }
                    }

                    // Mute / Voice toggle pill (default: MUTED for typed prompts)
                    Rectangle {
                        height: 34
                        width: muteTxt.implicitWidth + 20
                        radius: 6
                        color: win.textMuted ? "#2A3A151B" : "#2A0D3322"
                        border.color: win.textMuted ? "#AAFF5252" : "#AA00E676"
                        border.width: 1

                        Text {
                            id: muteTxt
                            anchors.centerIn: parent
                            text: win.textMuted ? "🔇 MUTO" : "🔊 VOCE"
                            color: win.textMuted ? "#FF8A80" : "#69F0AE"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 12
                            font.bold: true
                            font.letterSpacing: 1
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: win.textMuted = !win.textMuted
                        }
                    }

                    // Send button
                    Rectangle {
                        height: 34
                        width: 40
                        radius: 6
                        color: "#3300E5FF"
                        border.color: "#9900E5FF"
                        border.width: 1

                        Text {
                            anchors.centerIn: parent
                            text: "↵"
                            color: "#00E5FF"
                            font.family: "JetBrains Mono, monospace"
                            font.pixelSize: 17
                            font.bold: true
                        }

                        MouseArea {
                            anchors.fill: parent
                            cursorShape: Qt.PointingHandCursor
                            onClicked: promptInput.doSend()
                        }
                    }
                }
            }

            // === MINIMAL FOOTER & PAUSE COUNTDOWN HAIRLINE ===
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 6

                Rectangle {
                    Layout.fillWidth: true
                    height: 2
                    radius: 1
                    color: "#1800E5FF"
                    visible: win.jarvisState !== "STANDBY"

                    Rectangle {
                        height: parent.height
                        width: parent.width * Math.max(0.0, Math.min(1.0, win.silenceRemaining / Math.max(1.0, win.silenceTimeout)))
                        radius: 1
                        color: win.silenceRemaining < 5 ? "#FFB300" : "#00E5FF"
                        Behavior on width { NumberAnimation { duration: 120 } }
                    }
                }

                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        text: win.jarvisState === "STANDBY"
                              ? "\"HEY JARVIS\" / \"BUONGIORNO JARVIS\"  ·  SUPER+ALT+J CHIUDI"
                              : "SUPER+ALT+J CHIUDI  ·  \"VAI IN STANDBY\" / \"BUONANOTTE\""
                        color: "#455A64"
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 11
                        font.letterSpacing: 1.5
                    }
                    Item { Layout.fillWidth: true }
                    Text {
                        text: win.jarvisState === "STANDBY"
                              ? "IN PAUSA"
                              : ("PAUSA TRA " + Math.ceil(win.silenceRemaining) + "S")
                        color: win.jarvisState === "STANDBY"
                               ? "#546E7A"
                               : (win.silenceRemaining < 5 ? "#FFB300" : "#4DD0E1")
                        opacity: 0.8
                        font.family: "JetBrains Mono, monospace"
                        font.pixelSize: 11
                        font.letterSpacing: 2
                    }
                }
            }
        }
    }
}
