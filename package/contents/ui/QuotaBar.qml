// SPDX-FileCopyrightText: 2026 KDE Agents Usage contributors
// SPDX-License-Identifier: MIT

import QtQuick
import QtQuick.Controls as Controls
import org.kde.kirigami as Kirigami

Item {
    id: bar

    required property var windowData
    required property var remaining
    required property color fillColor
    required property double nowMs
    property string paceText

    // The fill shows quota left, so the reference follows time left.
    readonly property real pace: {
        if (remaining === null || !windowData.resets_at)
            return -1
        let hours
        switch (windowData.key) {
        case "5h":
            hours = 5
            break
        case "7d":
        case "7d-sonnet":
        case "7d-opus":
            hours = 7 * 24
            break
        default:
            return -1
        }
        const fraction = (windowData.resets_at * 1000 - nowMs) / (hours * 3600000)
        return fraction > 0 && fraction <= 1 ? fraction : -1
    }

    implicitHeight: Kirigami.Units.smallSpacing * 2

    Rectangle {
        anchors.fill: parent
        radius: height / 2
        color: Kirigami.Theme.disabledTextColor
        opacity: 0.22
    }
    Rectangle {
        width: bar.width * (bar.remaining === null ? 0 : bar.remaining / 100)
        height: bar.height
        radius: height / 2
        color: bar.fillColor

        Behavior on width {
            NumberAnimation { duration: Kirigami.Units.longDuration }
        }
    }
    Rectangle {
        visible: bar.pace >= 0
        width: 4
        height: bar.height + 4
        anchors.verticalCenter: parent.verticalCenter
        x: Math.max(0, Math.min(bar.width - width, Math.round(bar.width * bar.pace - width / 2)))
        radius: 2
        color: Kirigami.Theme.textColor
        border.color: Kirigami.Theme.backgroundColor
    }

    HoverHandler { id: hover }
    Controls.ToolTip.visible: hover.hovered && pace >= 0
    Controls.ToolTip.text: bar.paceText
}
