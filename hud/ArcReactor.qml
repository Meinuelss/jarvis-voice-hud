import QtQuick

Item {
    id: root

    property string jarvisState: "STANDBY"
    property real micLevel: 0.0
    property real ttsLevel: 0.0
    property var bands: []
    property bool connected: false

    // Smooth visual energy for fluid 60fps reactivity
    property real smoothEnergy: 0.0
    property real phase: 0.0
    property real ringAngle1: 0.0
    property real ringAngle2: 0.0
    property real ringAngle3: 0.0

    readonly property bool isActive: jarvisState !== "STANDBY"
    readonly property color primaryColor: {
        if (!connected) return "#455A64"
        if (jarvisState === "APPROVAL") return "#FF9100"
        if (jarvisState === "THINKING" || jarvisState === "CONNECTING") return "#FFB300"
        if (jarvisState === "SPEAKING") return "#40C4FF"
        if (jarvisState === "LISTENING") return "#00E5FF"
        return "#00ACC1"
    }

    readonly property color secondaryColor: {
        if (jarvisState === "APPROVAL") return "#FF5252"
        if (jarvisState === "THINKING" || jarvisState === "CONNECTING") return "#FF6D00"
        if (jarvisState === "SPEAKING") return "#00E5FF"
        return "#2979FF"
    }

    readonly property string stateLabel: {
        if (!connected) return "OFFLINE"
        if (jarvisState === "STANDBY") return "STANDBY"
        if (jarvisState === "CONNECTING") return "LINKING"
        if (jarvisState === "LISTENING") return "LISTENING"
        if (jarvisState === "THINKING") return "PROCESSING"
        if (jarvisState === "SPEAKING") return "SPEAKING"
        if (jarvisState === "APPROVAL") return "APPROVAL"
        return jarvisState
    }

    readonly property string subLabel: {
        if (!connected) return "DAEMON DISCONNECTED"
        if (jarvisState === "STANDBY") return "AWAITING \"HEY JARVIS\""
        if (jarvisState === "CONNECTING") return "INITIALIZING VOICE LINK"
        if (jarvisState === "LISTENING") return "VOICE CHANNEL OPEN"
        if (jarvisState === "THINKING") return "EXECUTING NEURAL PIPELINE"
        if (jarvisState === "SPEAKING") return "AUDIO STREAM ACTIVE"
        if (jarvisState === "APPROVAL") return "CONFIRM BY VOICE (YES / NO)"
        return ""
    }

    Timer {
        interval: 16 // ~60 FPS
        running: true
        repeat: true
        onTriggered: {
            var target = Math.max(root.micLevel, root.ttsLevel)
            root.smoothEnergy = root.smoothEnergy * 0.78 + target * 0.22
            root.phase += 0.035

            var speedMult = 1.0
            if (root.jarvisState === "THINKING" || root.jarvisState === "CONNECTING") speedMult = 3.2
            else if (root.jarvisState === "SPEAKING") speedMult = 2.0
            else if (root.jarvisState === "LISTENING") speedMult = 1.5
            else if (root.jarvisState === "STANDBY") speedMult = 0.45

            root.ringAngle1 = (root.ringAngle1 + 0.006 * speedMult) % (Math.PI * 2)
            root.ringAngle2 = (root.ringAngle2 - 0.011 * speedMult) % (Math.PI * 2)
            root.ringAngle3 = (root.ringAngle3 + 0.019 * speedMult) % (Math.PI * 2)
            canvas.requestPaint()
        }
    }

    Canvas {
        id: canvas
        anchors.fill: parent
        antialiasing: true

        onPaint: {
            var ctx = getContext("2d")
            var w = width
            var h = height
            var cx = w / 2
            var cy = h / 2
            var baseR = Math.min(w, h) * 0.34

            ctx.clearRect(0, 0, w, h)

            var breath = 0.5 + 0.5 * Math.sin(root.phase)
            var energy = root.isActive ? (0.18 + root.smoothEnergy * 0.95) : (0.08 + breath * 0.06)
            var col1 = root.primaryColor
            var col2 = root.secondaryColor

            // 1. Ambient radial glow
            var glowR = baseR * (1.45 + energy * 0.35)
            var grad = ctx.createRadialGradient(cx, cy, baseR * 0.15, cx, cy, glowR)
            grad.addColorStop(0.0, Qt.rgba(col1.r, col1.g, col1.b, root.isActive ? 0.28 + energy * 0.20 : 0.10 + breath * 0.05))
            grad.addColorStop(0.55, Qt.rgba(col2.r, col2.g, col2.b, root.isActive ? 0.09 : 0.03))
            grad.addColorStop(1.0, "rgba(0,0,0,0)")
            ctx.fillStyle = grad
            ctx.beginPath()
            ctx.arc(cx, cy, glowR, 0, Math.PI * 2)
            ctx.fill()

            // 2. Outer calibrated degree tick ring (60 ticks)
            var outerR = baseR * 1.18
            ctx.save()
            ctx.translate(cx, cy)
            ctx.rotate(root.ringAngle1 * 0.3)
            for (var t = 0; t < 60; t++) {
                var ang = (t / 60) * Math.PI * 2
                var major = (t % 5 === 0)
                var rIn = outerR - (major ? 14 : 7)
                var rOut = outerR
                ctx.strokeStyle = Qt.rgba(col1.r, col1.g, col1.b, major ? (root.isActive ? 0.65 : 0.28) : (root.isActive ? 0.25 : 0.12))
                ctx.lineWidth = major ? 2.0 : 1.0
                ctx.beginPath()
                ctx.moveTo(Math.cos(ang) * rIn, Math.sin(ang) * rIn)
                ctx.lineTo(Math.cos(ang) * rOut, Math.sin(ang) * rOut)
                ctx.stroke()
            }
            ctx.restore()

            // 3. Rotating segmented Stark outer arc ring
            ctx.save()
            ctx.translate(cx, cy)
            ctx.rotate(root.ringAngle1)
            ctx.strokeStyle = Qt.rgba(col1.r, col1.g, col1.b, root.isActive ? 0.85 : 0.38)
            ctx.lineWidth = 4.0
            for (var s = 0; s < 4; s++) {
                var a0 = s * (Math.PI / 2) + 0.14
                var a1 = (s + 1) * (Math.PI / 2) - 0.14
                ctx.beginPath()
                ctx.arc(0, 0, baseR * 1.03, a0, a1)
                ctx.stroke()
            }
            ctx.restore()

            // 4. Counter-rotating precision dashed ring
            ctx.save()
            ctx.translate(cx, cy)
            ctx.rotate(root.ringAngle2)
            ctx.strokeStyle = Qt.rgba(col2.r, col2.g, col2.b, root.isActive ? 0.75 : 0.30)
            ctx.lineWidth = 2.5
            for (var d = 0; d < 12; d++) {
                var da0 = d * (Math.PI / 6) + 0.06
                var da1 = da0 + 0.30
                ctx.beginPath()
                ctx.arc(0, 0, baseR * 0.90, da0, da1)
                ctx.stroke()
            }
            ctx.restore()

            // 5. 48-ray symmetrical radial audio spectrum (mirrored 24 bands)
            var specBaseR = baseR * 0.68
            var maxBarLen = baseR * 0.44
            var bArr = root.bands || []
            var numRays = 48
            ctx.save()
            ctx.translate(cx, cy)
            for (var i = 0; i < numRays; i++) {
                var idx = i < 24 ? i : (47 - i)
                var bVal = (idx < bArr.length) ? bArr[idx] : 0.0
                var ambient = root.isActive ? (0.08 + 0.05 * Math.sin(root.phase * 2.0 + i * 0.4)) : (0.04 + 0.03 * Math.sin(root.phase + i * 0.35))
                var val = Math.min(1.0, Math.max(ambient, bVal))
                var rayAng = (i / numRays) * Math.PI * 2 - Math.PI / 2
                var len = val * maxBarLen * (root.isActive ? 1.0 : 0.35)

                ctx.strokeStyle = Qt.rgba(col1.r, col1.g, col1.b, root.isActive ? (0.35 + val * 0.65) : 0.25)
                ctx.lineWidth = 3.2
                ctx.lineCap = "round"
                ctx.beginPath()
                ctx.moveTo(Math.cos(rayAng) * specBaseR, Math.sin(rayAng) * specBaseR)
                ctx.lineTo(Math.cos(rayAng) * (specBaseR + len), Math.sin(rayAng) * (specBaseR + len))
                ctx.stroke()
            }
            ctx.restore()

            // 6. Fast inner reactor arc
            ctx.save()
            ctx.translate(cx, cy)
            ctx.rotate(root.ringAngle3)
            ctx.strokeStyle = Qt.rgba(col1.r, col1.g, col1.b, root.isActive ? 0.95 : 0.45)
            ctx.lineWidth = 3.0
            for (var k = 0; k < 3; k++) {
                var ka0 = k * (Math.PI * 2 / 3) + 0.25
                var ka1 = ka0 + 1.35
                ctx.beginPath()
                ctx.arc(0, 0, baseR * 0.58, ka0, ka1)
                ctx.stroke()
            }
            ctx.restore()

            // 7. Core dark disk with luminous edge
            var coreR = baseR * (0.48 + (root.isActive ? root.smoothEnergy * 0.05 : breath * 0.015))
            ctx.fillStyle = "rgba(4, 10, 19, 0.92)"
            ctx.beginPath()
            ctx.arc(cx, cy, coreR, 0, Math.PI * 2)
            ctx.fill()

            ctx.strokeStyle = Qt.rgba(col1.r, col1.g, col1.b, root.isActive ? 0.90 : 0.45)
            ctx.lineWidth = 2.0
            ctx.beginPath()
            ctx.arc(cx, cy, coreR, 0, Math.PI * 2)
            ctx.stroke()
        }
    }

    // Center state label overlay
    Column {
        anchors.centerIn: parent
        spacing: 6

        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: root.stateLabel
            color: root.primaryColor
            font.family: "JetBrains Mono, monospace"
            font.pixelSize: 28
            font.bold: true
            font.letterSpacing: 5
        }

        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text: root.subLabel
            color: "#80DEEA"
            opacity: root.isActive ? 0.85 : 0.55
            font.family: "JetBrains Mono, monospace"
            font.pixelSize: 12
            font.letterSpacing: 2
        }
    }
}
