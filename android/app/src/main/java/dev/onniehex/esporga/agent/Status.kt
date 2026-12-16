// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

object Status {
    @Volatile var state: String = "Starting"
    @Volatile var code: String = ""
    @Volatile var job: String = ""
    @Volatile var detail: String = ""
    @Volatile var server: String = ""
    @Volatile var lastPoll: Long = 0
    @Volatile var lastResult: String = ""
    @Volatile var games: String = ""
    @Volatile var front: Boolean = false
    @Volatile var cpuset: String = ""
    @Volatile var drivers: org.json.JSONArray = org.json.JSONArray()
}
