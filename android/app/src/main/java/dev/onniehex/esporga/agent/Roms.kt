// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.os.Environment
import io.airlift.compress.zstd.ZstdInputStream
import org.json.JSONObject
import java.io.File
import java.io.FileInputStream
import java.io.InputStream
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Finds game files already on the device: first the exact file by size and content hash, then the same game by
 * title ID and uncompressed size, which matches a CCI however it was compressed. Results are cached by path,
 * size and mtime.
 */
class Roms(private val indexFile: File) {

    data class Match(val file: File, val how: String)

    private val extensions = setOf("3ds", "cci", "cxi", "zcci", "zcxi")
    private val index: JSONObject = runCatching { JSONObject(indexFile.readText()) }.getOrDefault(JSONObject())

    private fun roots(): List<File> {
        val r = mutableListOf(Environment.getExternalStorageDirectory())
        File("/storage").listFiles()?.filter { it.isDirectory && it.name != "emulated" && it.name != "self" }?.let { r += it }
        return r.filter { it.canRead() }
    }

    private fun gameFiles(): List<File> {
        val out = mutableListOf<File>()
        for (root in roots()) {
            root.walkTopDown()
                .maxDepth(7)
                .onEnter { d -> !(d.name == "Android" || d.name.startsWith(".")) }
                .filter { it.isFile && it.extension.lowercase() in extensions }
                .forEach { out += it }
        }
        return out
    }

    /** Game files per folder, for the status screen and telemetry. */
    fun summary(): String {
        val files = gameFiles()
        if (files.isEmpty()) return "0"
        val byDir = files.groupBy { it.parentFile?.absolutePath ?: "" }.entries.sortedByDescending { it.value.size }
        return "${files.size} · " + byDir.take(3).joinToString(" · ") { "${it.key.removePrefix(Environment.getExternalStorageDirectory().absolutePath + "/")} ${it.value.size}" }
    }

    private fun cached(f: File): JSONObject {
        val c = index.optJSONObject(f.absolutePath)
        if (c != null && c.optLong("size") == f.length() && c.optLong("mtime") == f.lastModified()) return c
        val n = JSONObject().put("size", f.length()).put("mtime", f.lastModified())
        index.put(f.absolutePath, n)
        return n
    }

    private fun save() {
        runCatching { indexFile.writeText(index.toString()) }
    }

    fun find(sha: String, size: Long, titleId: String, usize: Long): Match? {
        val files = gameFiles()
        Status.detail = "Checking ${files.size} game files"
        for (f in files.filter { it.length() == size }) {
            val c = cached(f)
            if (!c.has("sha256")) {
                Status.detail = "Hashing ${f.name}"
                c.put("sha256", Api.sha256(f))
                save()
            }
            if (c.getString("sha256") == sha) return Match(f, "sha256")
        }
        if (titleId.isEmpty()) return null
        for (f in files) {
            val c = cached(f)
            if (!c.has("title_id")) {
                val id = runCatching { ident(f) }.getOrNull()
                c.put("title_id", id?.first ?: "").put("usize", id?.second ?: 0L)
                save()
            }
            if (c.getString("title_id") == titleId && (usize == 0L || c.optLong("usize") == usize)) return Match(f, "title_id")
        }
        return null
    }

    companion object {
        /** Title ID and uncompressed size of a CCI or CXI, plain or Z3DS-compressed. */
        fun ident(f: File): Pair<String, Long> {
            val head = ByteArray(32)
            RandomAccessFile(f, "r").use { it.readFully(head) }
            val hb = ByteBuffer.wrap(head).order(ByteOrder.LITTLE_ENDIAN)
            val data = ByteArray(0x200)
            val under: String
            val usize: Long
            if (String(head, 0, 4, Charsets.US_ASCII) == "Z3DS") {
                under = String(head, 4, 4, Charsets.US_ASCII)
                val start = (hb.getShort(10).toInt() and 0xffff) + hb.getInt(12)
                usize = hb.getLong(24)
                val inp = FileInputStream(f)
                inp.channel.position(start.toLong())
                ZstdInputStream(inp).use { readFully(it, data) }
            } else {
                RandomAccessFile(f, "r").use { it.readFully(data) }
                under = String(data, 0x100, 4, Charsets.US_ASCII)
                usize = f.length()
            }
            val off = if (under == "NCCH") 0x118 else 0x108
            val id = ByteBuffer.wrap(data).order(ByteOrder.LITTLE_ENDIAN).getLong(off)
            return "%016x".format(id) to usize
        }

        private fun readFully(inp: InputStream, buf: ByteArray) {
            var got = 0
            while (got < buf.size) {
                val n = inp.read(buf, got, buf.size - got)
                if (n < 0) break
                got += n
            }
        }
    }
}
