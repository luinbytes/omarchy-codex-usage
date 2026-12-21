import QtQuick
import QtQuick.Effects
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

BarWidget {
  id: root
  moduleName: "lu.codex-usage"

  readonly property string scriptPath: String(Qt.resolvedUrl("usage.py")).replace(/^(?:file|qs):\/\//, "")
  property var usage: ({ available: false, remaining: null })
  readonly property var claude: usage.claude || ({ available: false, remaining: null })
  property bool popupOpen: false

  function close() { popupOpen = false }
  function refresh() {
    if (!usageProcess.running) usageProcess.running = true
  }
  function scheduleClose() { closeTimer.restart() }

  // log-filter:begin
  // Rebuild helper stderr from allowlisted constants only; nothing from the
  // original line is forwarded. The lists mirror usage.py.
  function helperWarning(text) {
    var actions = ["codex refresh", "claude refresh", "claude cache write", "claude cache clear", "claude renewal", "helper"]
    var types = ["AttributeError", "BrokenPipeError", "ClaudeAuthError", "ClaudeExpiredError", "ClaudeHTTPError",
      "ConnectionError", "EOFError", "Error", "FileNotFoundError", "JSONDecodeError",
      "KeyError", "OSError", "PermissionError", "RuntimeError", "TimeoutError",
      "TypeError", "UnicodeDecodeError", "ValueError"]
    var statuses = [301, 302, 303, 307, 308, 400, 401, 403, 404, 408, 429, 500, 502, 503, 504]
    var cachedNote = "; using cached usage"
    var parts = []
    var lines = String(text || "").split("\n")
    for (var i = 0; i < lines.length; i++) {
      if (lines[i] === "") continue
      var match = /^codex-quickshell-usage: ([a-z ]{1,32}) failed: ([A-Za-z]{1,32})(?: HTTP ([0-9]{3}))?(; using cached usage)?$/.exec(lines[i])
      var action = match ? actions.indexOf(match[1]) : -1
      var type = match ? types.indexOf(match[2]) : -1
      var status = match && match[3] ? statuses.indexOf(Number(match[3])) : -1
      if (action < 0 || type < 0 || (match[3] && status < 0)) return "AI usage: helper failed"
      parts.push(actions[action] + " failed: " + types[type]
        + (status < 0 ? "" : " HTTP " + statuses[status])
        + (match[4] ? cachedNote : ""))
    }
    return parts.length ? "AI usage: " + parts.join("; ") : ""
  }
  // log-filter:end

  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  Component.onCompleted: Qt.callLater(refresh)

  Process {
    id: usageProcess
    command: ["python3", root.scriptPath, "--quickshell"]
    stderr: StdioCollector {
      onStreamFinished: {
        var warning = root.helperWarning(text)
        if (warning) console.warn(warning)
      }
    }
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: {
        try {
          root.usage = JSON.parse(String(text || "{}"))
        } catch (_error) {
          root.usage = ({ available: false, remaining: null })
        }
      }
    }
  }

  Timer {
    interval: 180000
    running: true
    repeat: true
    onTriggered: root.refresh()
  }

  Timer {
    id: closeTimer
    interval: 180
    onTriggered: if (!button.tooltipHovered && !popup.containsMouse) root.popupOpen = false
  }

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    labelVisible: false
    hasVisualContent: true
    implicitWidth: barLabels.implicitWidth + scaledHorizontalMargin * 2
    tooltipText: ""

    Row {
      id: barLabels
      anchors.centerIn: parent
      spacing: Style.space(12)

      ProviderLabel {
        icon: "assets/codex.svg"
        usageState: root.usage
      }
      ProviderLabel {
        icon: "assets/claude.svg"
        usageState: root.claude
      }
    }

    onTooltipHoveredChanged: {
      if (tooltipHovered) {
        closeTimer.stop()
        root.popupOpen = true
        root.refresh()
      } else {
        root.scheduleClose()
      }
    }
    onPressed: function(button) {
      if (button === Qt.RightButton) root.refresh()
      else if (button === Qt.LeftButton) Quickshell.execDetached(["xdg-open", "https://chatgpt.com/codex"])
    }
  }

  component ProviderLabel: Row {
    required property string icon
    required property var usageState
    spacing: Style.space(5)

    Image {
      width: Style.space(14)
      height: width
      anchors.verticalCenter: parent.verticalCenter
      source: Qt.resolvedUrl(parent.icon)
      sourceSize.width: width * 2
      sourceSize.height: height * 2
      fillMode: Image.PreserveAspectFit
      layer.enabled: true
      layer.effect: MultiEffect {
        colorization: 1
        colorizationColor: root.bar.foreground
      }
    }
    Row {
      id: labelValues
      readonly property var usageState: parent.usageState
      anchors.verticalCenter: parent.verticalCenter

      Text {
        text: labelValues.usageState.available ? labelValues.usageState.remaining + "%" : "--"
        color: labelValues.usageState.available && labelValues.usageState.remaining <= 30
          ? Color.urgent : root.bar.foreground
        font.family: root.bar.fontFamily
        font.pixelSize: button.fontSize
      }
    }
  }

  component PaceGraph: Row {
        id: paceGraph
        required property var usageState
        property string periodLabel: "7D"
        width: parent.width
        spacing: Style.space(12)

        Column {
          width: Style.space(116)
          spacing: Style.space(2)

          Row {
            spacing: Style.space(10)
            Text {
              text: paceGraph.periodLabel
              color: Qt.darker(root.bar.foreground, 1.35)
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
            }
            Text {
              text: paceGraph.usageState.available ? paceGraph.usageState.status : "Unavailable"
              color: paceGraph.usageState.pace_state === "behind" ? Color.urgent : Color.accent
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.caption
              font.bold: true
            }
          }

          Row {
            spacing: Style.space(2)
            Text {
              text: paceGraph.usageState.available ? paceGraph.usageState.glyph : "—"
              color: paceGraph.usageState.pace_state === "behind" ? Color.urgent : Color.accent
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.title
              font.bold: true
            }
            Text {
              text: paceGraph.usageState.available ? paceGraph.usageState.margin : "—"
              color: paceGraph.usageState.pace_state === "behind" ? Color.urgent : Color.accent
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.display
              font.bold: true
            }
            Text {
              text: "%"
              color: Qt.darker(root.bar.foreground, 1.35)
              font.family: root.bar.fontFamily
              font.pixelSize: Style.font.body
              anchors.bottom: parent.bottom
              anchors.bottomMargin: Style.space(4)
            }
          }
        }

        Canvas {
          id: chart
          width: parent.width - Style.space(128)
          height: Style.space(62)
          antialiasing: true

          onWidthChanged: requestPaint()
          onHeightChanged: requestPaint()
          Connections {
            target: paceGraph
            function onUsageStateChanged() { chart.requestPaint() }
          }

          onPaint: {
            var ctx = getContext("2d")
            ctx.clearRect(0, 0, width, height)
            if (!paceGraph.usageState.available) return

            var left = 1, top = 4, right = width - 1, bottom = height - 2
            var plotWidth = right - left, plotHeight = bottom - top
            var elapsed = Math.max(0.001, Math.min(0.999, Number(paceGraph.usageState.elapsed)))
            var nowX = left + plotWidth * elapsed
            var actualY = top + plotHeight * Number(paceGraph.usageState.used) / 100
            var accent = paceGraph.usageState.pace_state === "behind" ? Color.urgent : Color.accent
            var segments = paceGraph.usageState.segments || []
            var slot = plotWidth / 7
            var referenceHeight = plotHeight * 0.46

            for (var i = 0; i < 7; i++) {
              var segment = segments[i] || [1, 1, null]
              var x = left + i * slot
              if (segment[2] === null) {
                ctx.fillStyle = Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, 0.06)
                ctx.fillRect(x, bottom - referenceHeight, slot - 1, referenceHeight)
                continue
              }
              var barWidth = Number(segment[0]) * (slot - 1)
              var totalHeight = Number(segment[1]) * referenceHeight
              ctx.fillStyle = Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, Number(segment[2]))
              ctx.fillRect(x, bottom - totalHeight, barWidth, totalHeight)
            }

            ctx.lineWidth = 1
            ctx.strokeStyle = Qt.rgba(root.bar.foreground.r, root.bar.foreground.g, root.bar.foreground.b, 0.25)
            ctx.setLineDash([2.5, 3])
            ctx.beginPath()
            ctx.moveTo(left, top)
            ctx.lineTo(right, bottom)
            ctx.stroke()

            if (paceGraph.usageState.show_projection) {
              ctx.strokeStyle = accent
              ctx.setLineDash([1, 4])
              ctx.beginPath()
              ctx.moveTo(nowX, actualY)
              ctx.lineTo(left + plotWidth * Number(paceGraph.usageState.projection_elapsed), top + plotHeight * Number(paceGraph.usageState.projected) / 100)
              ctx.stroke()
            }

            ctx.strokeStyle = accent
            ctx.lineWidth = 2.4
            ctx.setLineDash([])
            ctx.beginPath()
            ctx.moveTo(left, top)
            ctx.lineTo(nowX, actualY)
            ctx.stroke()
            ctx.fillStyle = accent
            ctx.beginPath()
            ctx.arc(nowX, actualY, 3.3, 0, Math.PI * 2)
            ctx.fill()
          }
        }
      }


  PopupCard {
    id: popup
    anchorItem: button
    bar: root.bar
    owner: root
    open: root.popupOpen
    triggerMode: "hover"
    contentWidth: popup.fittedContentWidth(Style.space(340))
    contentHeight: popup.fittedContentHeight(content.implicitHeight)

    onContainsMouseChanged: {
      if (containsMouse) closeTimer.stop()
      else root.scheduleClose()
    }

    Column {
      id: content
      anchors.fill: parent
      spacing: Style.space(10)

      Row {
        width: parent.width
        spacing: Style.space(7)

        Text {
          text: "●"
          color: Color.accent
          font.pixelSize: Style.font.caption
          anchors.verticalCenter: parent.verticalCenter
        }
        Text {
          text: "Codex"
          color: root.bar.foreground
          font.family: root.bar.fontFamily
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
        Text {
          text: "WEEKLY"
          color: Qt.darker(root.bar.foreground, 1.45)
          font.family: root.bar.fontFamily
          font.pixelSize: Style.font.caption
          horizontalAlignment: Text.AlignRight
          width: parent.width - Style.space(92)
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PaceGraph { usageState: root.usage }

      Text {
        text: root.usage.available ? "↻  7D  " + root.usage.reset : (root.usage.reason || "Right-click to retry")
        color: Qt.darker(root.bar.foreground, 1.35)
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.caption
      }

      PanelSeparator { foreground: root.bar.foreground }

      Row {
        width: parent.width
        spacing: Style.space(7)

        Text {
          id: claudeDot
          text: "●"
          color: Color.accent
          font.pixelSize: Style.font.caption
          anchors.verticalCenter: parent.verticalCenter
        }
        Text {
          id: claudeTitle
          text: "Claude"
          color: root.bar.foreground
          font.family: root.bar.fontFamily
          font.pixelSize: Style.font.subtitle
          font.bold: true
          anchors.verticalCenter: parent.verticalCenter
        }
        Text {
          text: "WEEKLY"
          color: Qt.darker(root.bar.foreground, 1.45)
          font.family: root.bar.fontFamily
          font.pixelSize: Style.font.caption
          horizontalAlignment: Text.AlignRight
          width: parent.width - claudeDot.implicitWidth - claudeTitle.implicitWidth - parent.spacing * 2
          anchors.verticalCenter: parent.verticalCenter
        }
      }

      PaceGraph { usageState: root.claude }

      Text {
        text: root.claude.available ? "↻  7D  " + root.claude.reset : (root.claude.reason || "Claude usage unavailable; right-click to retry")
        color: Qt.darker(root.bar.foreground, 1.35)
        font.family: root.bar.fontFamily
        font.pixelSize: Style.font.caption
      }
    }
  }
}
