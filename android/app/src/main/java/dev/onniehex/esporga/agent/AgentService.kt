// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.net.wifi.WifiManager
import android.os.IBinder
import android.os.PowerManager
import android.os.Environment
import java.io.File
import java.util.UUID

class AgentService : Service() {

    companion object {
        private const val CHANNEL = "esporga"
        private const val NOTIFICATION = 1
        private const val BASELINE_WINDOW_MS = 30 * 60 * 1000L

        fun start(context: Context) {
            context.startForegroundService(Intent(context, AgentService::class.java))
        }
    }

    private lateinit var prefs: SharedPreferences
    private var worker: Thread? = null
    private var wake: PowerManager.WakeLock? = null
    private var wifi: WifiManager.WifiLock? = null
    private val idleTemps = ArrayDeque<Pair<Long, Double>>()

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        prefs = getSharedPreferences("agent", MODE_PRIVATE)
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CHANNEL, "Esporga agent", NotificationManager.IMPORTANCE_LOW))
        startForeground(NOTIFICATION, notification("Starting"))
        wake = (getSystemService(POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "esporga:agent").apply { acquire() }
        @Suppress("DEPRECATION")
        wifi = (applicationContext.getSystemService(WIFI_SERVICE) as WifiManager)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "esporga:agent").apply { acquire() }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (worker == null) worker = Thread({ loop() }, "esporga-agent").apply { start() }
        return START_STICKY
    }

    override fun onDestroy() {
        wake?.release()
        wifi?.release()
        super.onDestroy()
    }

    private fun notification(text: String): Notification =
        Notification.Builder(this, CHANNEL)
            .setSmallIcon(android.R.drawable.stat_notify_sync)
            .setContentTitle("Esporga")
            .setContentText(text)
            .setOngoing(true)
            .build()

    private fun notify(text: String) {
        getSystemService(NotificationManager::class.java).notify(NOTIFICATION, notification(text))
    }

    private fun serverUrl(): String {
        prefs.getString("server", null)?.takeIf { it.startsWith("http") }?.let { return it.trimEnd('/') }
        val file = File(Environment.getExternalStorageDirectory(), "esporga/server.txt")
        return runCatching { file.readText().trim() }.getOrNull()?.takeIf { it.startsWith("http") }?.trimEnd('/') ?: BuildConfig.SERVER_URL
    }

    private fun romStore(): File =
        prefs.getString("rom_store", null)?.takeIf { it.isNotBlank() }?.let { File(it) }
            ?: File(Environment.getExternalStorageDirectory(), "Esporga/ROMs")

    private fun baseline(): Double = idleTemps.minOfOrNull { it.second } ?: Telemetry(this).socTemp()

    private fun recordIdle(t: Double) {
        val now = System.currentTimeMillis()
        idleTemps.addLast(now to t)
        while (idleTemps.isNotEmpty() && now - idleTemps.first().first > BASELINE_WINDOW_MS) idleTemps.removeFirst()
    }

    private fun deviceId(): String = prefs.getString("device_id", null) ?: UUID.randomUUID().toString().also {
        prefs.edit().putString("device_id", it).apply()
    }

    private fun loop() {
        var server = ""
        val telemetry = Telemetry(this)
        val drivers = Drivers(File(filesDir, "driverindex.json"))
        var api = Api(server) { prefs.getString("token", null) }
        var runner = JobRunner(this, api, telemetry, Roms(File(filesDir, "romindex.json")), drivers, { romStore() }) { baseline() }
        Thread {
            while (true) {
                runCatching { Status.drivers = drivers.list() }
                Thread.sleep(600_000)
            }
        }.apply { isDaemon = true }.start()
        Thread { Status.games = runCatching { Roms(File(filesDir, "romindex.json")).summary() }.getOrDefault("?") }.start()
        var lastTelemetry = 0L
        while (true) {
            try {
                val url = serverUrl()
                if (url != server) {
                    if (server.isNotEmpty()) prefs.edit().remove("token").apply()
                    server = url
                    Status.server = server
                    api = Api(server) { prefs.getString("token", null) }
                    runner = JobRunner(this, api, telemetry, Roms(File(filesDir, "romindex.json")), drivers, { romStore() }) { baseline() }
                }
                if (server.isEmpty()) {
                    Status.state = "No server"
                    notify("No server")
                    Thread.sleep(2_000)
                    continue
                }
                if (prefs.getString("token", null) == null) {
                    val r = api.enroll(JobRunner.deviceInfo(this).put("device_id", deviceId()))
                    val token = r.optString("token", "")
                    if (token.isNotEmpty()) {
                        prefs.edit().putString("token", token).putString("name", r.optString("name")).apply()
                        Status.code = ""
                        continue
                    }
                    Status.code = r.optString("code")
                    Status.state = "Waiting for approval"
                    notify("Enrollment code ${Status.code}")
                    Thread.sleep(10_000)
                    continue
                }
                val now = System.currentTimeMillis()
                recordIdle(telemetry.socTemp())
                if (now - lastTelemetry > 30_000) {
                    api.telemetry(telemetry.snapshot().put("baseline_c", baseline()).put("games", Status.games).put("drivers", Status.drivers).put("device", JobRunner.deviceInfo(this)))
                    lastTelemetry = now
                }
                Status.state = "Idle"
                Status.lastPoll = now
                val job = api.poll()
                if (job != null) {
                    notify("Running ${job.optString("label")} ${job.optString("game")}")
                    runner.run(job)
                    Status.job = ""
                    continue
                }
                notify("Idle · ${Status.lastResult}")
                Thread.sleep(10_000)
            } catch (e: UnauthorizedException) {
                prefs.edit().remove("token").putString("device_id", UUID.randomUUID().toString()).apply()
            } catch (e: Exception) {
                Status.state = "Offline"
                Status.detail = e.toString()
                notify("Offline: ${e.message}")
                Thread.sleep(30_000)
            }
        }
    }
}
