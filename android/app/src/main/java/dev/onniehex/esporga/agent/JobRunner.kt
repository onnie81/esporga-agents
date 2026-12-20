// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.Environment
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit

class JobRunner(
    private val context: Context,
    private val api: Api,
    private val telemetry: Telemetry,
    private val roms: Roms,
    private val drivers: Drivers,
    private val romStore: () -> File,
    private val baseline: () -> Double,
) {
    private val blobs = File(context.filesDir, "blobs")

    private fun blob(sha: String, name: String): File {
        val f = File(blobs, name)
        Status.detail = "Downloading $name"
        api.download(sha, f) { n -> Status.detail = "Downloading $name ${n / (1 shl 20)} MB" }
        return f
    }

    /** A ROM the device does not have, sent by the server into the ROM folder; kept there for later jobs. */
    private fun sentRom(rom: JSONObject): File {
        val name = rom.getString("name")
        val sha = rom.optString("sha256")
        if (!rom.optBoolean("download", true) || sha.isEmpty()) throw NoRomException("$name: not on the device, and the server does not send it")
        val dir = romStore().apply { mkdirs() }
        var dest = File(dir, name)
        if (dest.exists() && dest.length() != rom.optLong("size", -1)) dest = File(File(dir, sha.take(12)), name)
        Status.detail = "Downloading $name"
        try {
            api.download(sha, dest) { n -> Status.detail = "Downloading $name ${n / (1 shl 20)} MB" }
        } catch (e: RefusedException) {
            throw NoRomException("$name: not on the device, and the server does not send it to this device")
        }
        return dest
    }

    /** A driver the server sends, kept in Esporga/Drivers where the agent's list and emulators find it. */
    private fun sentDriver(name: String, sha: String): File {
        val dir = File(Environment.getExternalStorageDirectory(), "Esporga/Drivers").apply { mkdirs() }
        val f = File(dir, name.replace(Regex("[^A-Za-z0-9._-]"), "_") + ".zip")
        Status.detail = "Downloading $name"
        api.download(sha, f) { n -> Status.detail = "Downloading $name ${n / (1 shl 20)} MB" }
        runCatching { Status.drivers = drivers.list() }
        return f
    }

    private var driverSource = "stock"

    private fun driver(spec: JSONObject): Pair<File, String>? {
        val name = spec.optString("name", "stock")
        driverSource = "stock"
        if (name == "stock") return null
        val sha = spec.getString("sha256")
        val dir = File(context.filesDir, "drivers/$sha")
        val local = drivers.find(sha)
        val zip = local ?: sentDriver(name, sha)
        driverSource = "cached"
        if (!File(dir, ".ready").exists()) {
            dir.deleteRecursively()
            driverSource = if (local != null) "device ${local.absolutePath}" else "sent"
            Archive.unzip(zip, dir)
            File(dir, ".ready").writeText(name)
        }
        val meta = File(dir, "meta.json")
        val lib = runCatching { JSONObject(meta.readText()).getString("libraryName") }.getOrNull()
            ?: dir.listFiles()?.firstOrNull { it.name.endsWith(".so") }?.name
            ?: throw IllegalStateException("driver $name has no library")
        return dir to lib
    }

    /** Waits until the SoC is back near its idle temperature; returns the seconds waited. */
    private fun cooldown(spec: JSONObject?): Double {
        val delta = spec?.optDouble("delta_c", 2.0) ?: 2.0
        val maxS = spec?.optInt("max_s", 300) ?: 300
        val target = baseline() + delta
        val t0 = System.currentTimeMillis()
        while (true) {
            val t = telemetry.socTemp()
            val waited = (System.currentTimeMillis() - t0) / 1000.0
            if (t <= target || waited >= maxS) return waited
            Status.detail = "Cooling %.1f °C → %.1f °C".format(t, target)
            Thread.sleep(1000)
        }
    }

    /** Puts the ROMs of a fetch job in the ROM folder, unless the device already has them. */
    private fun fetch(spec: JSONObject) {
        val id = spec.getLong("id")
        Status.job = "${spec.optString("batch")} #${spec.optInt("seq")} fetch ${spec.optString("game")}"
        val jobDir = File(context.filesDir, "jobs/$id")
        safeDelete(jobDir)
        val out = File(jobDir, "out").apply { mkdirs() }
        val list = JSONArray()
        var status = "done"
        Status.state = "Downloading"
        val wanted = spec.getJSONArray("roms")
        for (i in 0 until wanted.length()) {
            val rom = wanted.getJSONObject(i)
            val t0 = System.currentTimeMillis()
            val entry = JSONObject().put("name", rom.getString("name")).put("sha256", rom.optString("sha256"))
            try {
                Status.detail = "Looking for ${rom.getString("name")}"
                val local = roms.find(rom.optString("sha256"), rom.optLong("size", -1), rom.optString("title_id"), rom.optLong("usize"))
                val file = local?.file ?: sentRom(rom)
                entry.put("path", file.absolutePath).put("source", if (local != null) "device" else "sent")
            } catch (e: UnauthorizedException) {
                throw e
            } catch (e: NoRomException) {
                entry.put("error", e.message)
                status = "no-rom"
            } catch (e: Exception) {
                entry.put("error", e.toString())
                status = "failed"
            }
            list.put(entry.put("seconds", (System.currentTimeMillis() - t0) / 1000.0))
        }
        val info = JSONObject().put("spec", spec).put("device", deviceInfo(context)).put("roms", list)
            .put("free_gb", romStore().apply { mkdirs() }.usableSpace / 1e9)
        File(out, "job.json").writeText(info.toString(2))
        Status.state = "Uploading"
        val archive = File(jobDir, "result.tar.gz")
        Archive.tarGz(out, archive)
        api.upload(id, archive, status, if (status == "done") 0 else 1)
        Status.lastResult = "#$id fetch $status"
        Status.games = runCatching { roms.summary() }.getOrDefault(Status.games)
        safeDelete(jobDir)
    }

    /** Runs one job and uploads its results. */
    fun run(spec: JSONObject) {
        if (spec.optString("kind") == "fetch") return fetch(spec)
        val id = spec.getLong("id")
        Status.job = "${spec.optString("batch")} #${spec.optInt("seq")} ${spec.optString("label")} ${spec.optString("game")}"
        val jobDir = File(context.filesDir, "jobs/$id")
        safeDelete(jobDir)
        val out = File(jobDir, "out").apply { mkdirs() }
        val home = File(jobDir, "home")
        File(home, "system").mkdirs()
        File(home, "saves/Azahar/cheats").mkdirs()
        val info = JSONObject().put("spec", spec).put("device", deviceInfo(context)).put("baseline_c", baseline())
        var status = "failed"
        var exit = -1
        try {
            val coreSpec = spec.getJSONObject("core")
            val core = blob(coreSpec.getString("sha256"), "${coreSpec.getString("sha256")}.so")
            val state = blob(spec.getJSONObject("state").getString("sha256"), "${spec.getJSONObject("state").getString("sha256")}.state")
            val saves = blob(spec.getJSONObject("saves").getString("sha256"), "${spec.getJSONObject("saves").getString("sha256")}.tar")
            Archive.untar(saves, File(home, "saves/Azahar"))
            val romSpec = spec.getJSONObject("rom")
            Status.detail = "Looking for ${romSpec.getString("name")}"
            val local = roms.find(romSpec.optString("sha256"), romSpec.optLong("size", -1), romSpec.optString("title_id"), romSpec.optLong("usize"))
            val rom = local?.file ?: sentRom(romSpec)
            info.put("rom_source", local?.how?.let { "device ($it)" } ?: "sent").put("rom_path", rom.absolutePath)
            val drv = driver(spec.getJSONObject("driver"))
            info.put("driver_source", driverSource)

            val warm = spec.optString("shader_cache", "warm") == "warm"
            val drvKey = spec.getJSONObject("driver").optString("sha256", "stock").take(16)
            val cacheRoot = if (warm) File(context.filesDir, "shadercache/${coreSpec.getString("sha256").take(16)}-$drvKey") else File(jobDir, "shadercache")
            val azCache = File(cacheRoot, "azahar").apply { mkdirs() }
            val mesaCache = File(cacheRoot, "mesa").apply { mkdirs() }
            info.put("shader_cache", if (warm && azCache.walkTopDown().any { it.isFile }) "warm" else "cold")
            val link = File(home, "saves/Azahar/shaders")
            safeDelete(link)
            java.nio.file.Files.createSymbolicLink(link.toPath(), azCache.toPath())

            Status.state = "Cooling"
            info.put("start_c", telemetry.socTemp())
            info.put("cooldown_s", cooldown(spec.optJSONObject("cooldown")))
            info.put("run_start_c", telemetry.socTemp())

            val nativeDir = context.applicationInfo.nativeLibraryDir
            val cmd = mutableListOf(
                "$nativeDir/libesporga_runner.so",
                "--core", core.absolutePath, "--rom", rom.absolutePath,
                "--system", File(home, "system").absolutePath, "--saves", File(home, "saves").absolutePath,
                "--frames", spec.getInt("frames").toString(), "--frame-log", File(out, "frames.log").absolutePath,
                "--hook-dir", nativeDir,
            )
            if (drv != null) cmd += listOf("--driver-dir", drv.first.absolutePath, "--driver-name", drv.second)
            spec.optJSONObject("options")?.let { o -> o.keys().forEach { k -> cmd += listOf("--option", "$k=${o.getString(k)}") } }
            spec.optJSONArray("shots")?.let { a -> for (i in 0 until a.length()) cmd += listOf("--shot", "${a.getInt(i)}:${File(out, "shot_${a.getInt(i)}.png").absolutePath}") }
            val pb = ProcessBuilder(cmd).directory(jobDir).redirectErrorStream(true).redirectOutput(File(out, "runner.log"))
            val env = pb.environment()
            spec.optJSONObject("env")?.let { e -> e.keys().forEach { k -> env[k] = e.getString(k) } }
            env["AZAHAR_RELOAD"] = "${spec.optInt("load_at", 30)}:${state.absolutePath}"
            env["AZAHAR_PERF_LOG"] = File(out, "perf.log").absolutePath
            env["AZAHAR_STALL_LOG"] = File(out, "stall.log").absolutePath
            env["HOME"] = home.absolutePath
            env["TMPDIR"] = context.cacheDir.absolutePath
            env["MESA_SHADER_CACHE_DIR"] = mesaCache.absolutePath

            Status.state = "Running"
            Status.detail = ""
            toFront()
            Status.cpuset = cpuset()
            info.put("cpuset", Status.cpuset)
            val t0 = System.currentTimeMillis()
            val proc = pb.start()
            val csv = File(out, "telemetry.csv").bufferedWriter()
            csv.write(telemetry.csvHeader() + "\n")
            val sampler = Thread {
                try {
                    while (true) {
                        csv.write(telemetry.csvLine(t0) + "\n")
                        Thread.sleep(250)
                    }
                } catch (_: InterruptedException) {
                }
            }.apply { start() }
            val timeout = (spec.optInt("timeout_s", 900)).toLong()
            val finished = proc.waitFor(timeout, TimeUnit.SECONDS)
            if (!finished) proc.destroyForcibly().waitFor()
            sampler.interrupt()
            sampler.join()
            csv.write(telemetry.csvLine(t0) + "\n")
            csv.close()
            exit = if (finished) proc.exitValue() else -2
            info.put("wall_ms", System.currentTimeMillis() - t0).put("exit", exit).put("timed_out", !finished)
            info.put("end_c", telemetry.socTemp())
            status = if (exit == 0) "done" else "failed"
        } catch (e: UnauthorizedException) {
            throw e
        } catch (e: NoRomException) {
            status = "no-rom"
            info.put("error", e.message)
        } catch (e: Exception) {
            info.put("error", e.toString())
            File(out, "agent_error.txt").writeText(e.stackTraceToString())
        }
        File(out, "job.json").writeText(info.toString(2))
        Status.state = "Uploading"
        val archive = File(jobDir, "result.tar.gz")
        Archive.tarGz(out, archive)
        api.upload(id, archive, status, exit)
        Status.lastResult = "#$id $status (exit $exit)"
        safeDelete(jobDir)
    }

    private fun cpuset() = runCatching { File("/proc/thread-self/cpuset").readText().trim() }.getOrDefault("?")

    /** The runner inherits this thread's cgroup when forked: top-app only while our screen is the one in front. */
    private fun toFront() {
        if (!Status.front) {
            runCatching {
                context.startActivity(Intent(context, MainActivity::class.java)
                    .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_REORDER_TO_FRONT))
            }
            val until = System.currentTimeMillis() + 5000
            while (!Status.front && System.currentTimeMillis() < until) Thread.sleep(50)
        }
        val until = System.currentTimeMillis() + 3000
        while (cpuset() != "/top-app" && System.currentTimeMillis() < until) Thread.sleep(50)
    }

    /** Deletes a tree without following links, so the linked shader caches survive. */
    private fun safeDelete(f: File) {
        if (java.nio.file.Files.isSymbolicLink(f.toPath())) {
            f.delete()
            return
        }
        if (f.isDirectory) f.listFiles()?.forEach { safeDelete(it) }
        f.delete()
    }

    companion object {
        fun deviceInfo(context: Context): JSONObject = JSONObject()
            .put("model", Build.MODEL)
            .put("manufacturer", Build.MANUFACTURER)
            .put("soc", if (Build.VERSION.SDK_INT >= 31) "${Build.SOC_MANUFACTURER} ${Build.SOC_MODEL}" else Build.HARDWARE)
            .put("android", Build.VERSION.RELEASE)
            .put("sdk", Build.VERSION.SDK_INT)
            .put("build", Build.DISPLAY)
            .put("agent", BuildConfig.VERSION_NAME)
            .put("abi", Build.SUPPORTED_ABIS.joinToString(","))
    }
}

class NoRomException(message: String) : Exception(message)
