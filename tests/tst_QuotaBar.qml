// SPDX-FileCopyrightText: 2026 KDE Agents Usage contributors
// SPDX-License-Identifier: MIT

import QtQuick
import QtTest
import "../package/contents/ui"

TestCase {
    name: "QuotaBar"

    QuotaBar {
        id: bar
        width: 200
        windowData: ({})
        remaining: 40
        fillColor: "green"
        nowMs: 1000000
    }

    function test_pace() {
        bar.windowData = {key: "5h", resets_at: 1000 + 18000}
        compare(bar.pace, 1)
        bar.nowMs += 13500000
        compare(bar.pace, 0.25)
        bar.nowMs += 4500000
        compare(bar.pace, -1)

        for (const key of ["7d", "7d-sonnet", "7d-opus"]) {
            bar.windowData = {key: key, resets_at: bar.nowMs / 1000 + 302400}
            compare(bar.pace, 0.5)
        }
        bar.remaining = null
        compare(bar.pace, -1)
        bar.remaining = 0
        compare(bar.pace, 0.5)
        bar.windowData = {key: "$", resets_at: 20000}
        compare(bar.pace, -1)
        bar.windowData = {key: "5h", resets_at: 40000}
        compare(bar.pace, -1)
        bar.windowData = {key: "5h"}
        compare(bar.pace, -1)
    }
}
