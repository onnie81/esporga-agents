// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.os.Environment
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.zip.ZipFile

/** Finds Adreno driver packages already on the device: zips whose meta.json names the driver library. */
class Drivers(private val indexFile: File) {
    private val index: JSONObject = runCatching { JSONObject(indexFile.readText()) }.getOrDefault(JSONObject())

    private fun roots(): List<File> {
        val r = mutableListOf(Environment.getExternalStorageDirectory())
        File("/storage").listFiles()?.filter { it.isDirectory && it.name != "emulated" && it.name != "self" }?.let { r += it }
        return r.filter { it.canRead() }
    }

    private fun zips(): List<File> {
        val out = mutableListOf<File>()
        for (root in roots()) {
            root.walkTopDown()
                .maxDepth(7)
                .onEnter { d -> !(d.name == "Android" || d.name.startsWith(".")) }
                .filter { it.isFile && it.extension.lowercase() == "zip" && it.length() < (128L shl 20) }
                .forEach { out += it }
        }
        return out
    }

    private fun meta(f: File): JSONObject? = runCatching {
        ZipFile(f).use { z ->
            val e = z.getEntry("meta.json") ?: return null
            val m = JSONObject(z.getInputStream(e).bufferedReader().readText())
            if (!m.has("libraryName")) return null
            JSONObject().put("name", m.optString("name")).put("description", m.optString("description"))
                .put("version", m.optString("driverVersion")).put("author", m.optString("author"))
                .put("lib", m.getString("libraryName"))
        }
    }.getOrNull()

    @Synchronized
    fun list(): JSONArray {
        val out = JSONArray()
        var dirty = false
        for (f in zips()) {
            val old = index.optJSONObject(f.absolutePath)
            val c = if (old != null && old.optLong("size") == f.length() && old.optLong("mtime") == f.lastModified()) old else {
                val n = JSONObject().put("size", f.length()).put("mtime", f.lastModified())
                meta(f)?.let { m -> n.put("meta", m).put("sha256", Api.sha256(f)) }
                index.put(f.absolutePath, n)
                dirty = true
                n
            }
            c.optJSONObject("meta")?.let { m -> out.put(JSONObject(m.toString()).put("sha256", c.getString("sha256")).put("path", f.absolutePath)) }
        }
        if (dirty) runCatching { indexFile.writeText(index.toString()) }
        return out
    }

    fun find(sha: String): File? {
        val l = list()
        for (i in 0 until l.length()) {
            val d = l.getJSONObject(i)
            if (d.getString("sha256") == sha) return File(d.getString("path"))
        }
        return null
    }
}
