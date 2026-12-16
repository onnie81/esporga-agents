// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.PowerManager
import org.json.JSONObject
import java.io.File

class Telemetry(private val context: Context) {

    data class Zone(val type: String, val file: File)

    val zones: List<Zone> = (File("/sys/class/thermal").listFiles() ?: emptyArray())
        .filter { it.name.startsWith("thermal_zone") }
        .sortedBy { it.name.removePrefix("thermal_zone").toIntOrNull() ?: 0 }
        .mapNotNull { dir ->
            val type = runCatching { File(dir, "type").readText().trim() }.getOrNull() ?: return@mapNotNull null
            val temp = File(dir, "temp")
            if (runCatching { temp.readText() }.isSuccess) Zone(type, temp) else null
        }

    private val socZones = zones.filter { Regex("^(cpu|gpu|cpuss|gpuss|tsens)", RegexOption.IGNORE_CASE).containsMatchIn(it.type) }

    private val power = context.getSystemService(Context.POWER_SERVICE) as PowerManager

    private val cpuFreqs: List<File> = (0 until 16).map { File("/sys/devices/system/cpu/cpu$it/cpufreq/scaling_cur_freq") }
        .filter { runCatching { it.readText() }.isSuccess }

    private val gpuFreq: File? = listOf("/sys/class/kgsl/kgsl-3d0/gpuclk", "/sys/class/kgsl/kgsl-3d0/devfreq/cur_freq")
        .map(::File).firstOrNull { runCatching { it.readText() }.isSuccess }

    private val gpuBusy: File? = File("/sys/class/kgsl/kgsl-3d0/gpu_busy_percentage").takeIf { runCatching { it.readText() }.isSuccess }

    fun zoneTemp(z: Zone): Double? = runCatching {
        val v = z.file.readText().trim().toDouble()
        if (v > 1000) v / 1000.0 else v
    }.getOrNull()

    /** The hottest SoC sensor, or the battery when no SoC sensor is readable. */
    fun socTemp(): Double = socZones.mapNotNull(::zoneTemp).maxOrNull() ?: batteryTemp()

    fun batteryTemp(): Double {
        val i: Intent? = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        return (i?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0) / 10.0
    }

    fun charging(): Boolean {
        val i: Intent? = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        return (i?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
    }

    fun batteryLevel(): Int {
        val i: Intent? = context.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        return i?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
    }

    fun thermalStatus(): Int = if (Build.VERSION.SDK_INT >= 29) power.currentThermalStatus else -1

    fun headroom(): Float = if (Build.VERSION.SDK_INT >= 30) power.getThermalHeadroom(0) else Float.NaN

    fun csvHeader(): String = (listOf("ms", "soc_c", "battery_c", "thermal_status", "headroom", "screen_on", "gpu_freq", "gpu_busy") +
        cpuFreqs.indices.map { "cpu${it}_khz" } + zones.map { "z_" + it.type.replace(',', '_') }).joinToString(",")

    fun csvLine(t0: Long): String {
        val vals = mutableListOf<String>()
        vals += (System.currentTimeMillis() - t0).toString()
        vals += "%.1f".format(socTemp())
        vals += "%.1f".format(batteryTemp())
        vals += thermalStatus().toString()
        vals += "%.3f".format(headroom())
        vals += (if (power.isInteractive) "1" else "0")
        vals += gpuFreq?.let { runCatching { it.readText().trim() }.getOrNull() } ?: ""
        vals += gpuBusy?.let { runCatching { it.readText().trim().takeWhile { c -> c.isDigit() } }.getOrNull() } ?: ""
        cpuFreqs.forEach { vals += runCatching { it.readText().trim() }.getOrDefault("") }
        zones.forEach { vals += zoneTemp(it)?.let { t -> "%.1f".format(t) } ?: "" }
        return vals.joinToString(",")
    }

    fun snapshot(): JSONObject = JSONObject()
        .put("soc_c", socTemp())
        .put("battery_c", batteryTemp())
        .put("battery_pct", batteryLevel())
        .put("charging", charging())
        .put("thermal_status", thermalStatus())
        .put("headroom", headroom().toDouble().takeIf { !it.isNaN() } ?: JSONObject.NULL)
        .put("screen_on", power.isInteractive)
        .put("state", Status.state)
        .put("job", Status.job)
}
