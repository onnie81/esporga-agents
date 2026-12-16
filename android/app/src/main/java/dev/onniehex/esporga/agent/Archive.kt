// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import java.io.File
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.util.zip.GZIPOutputStream
import java.util.zip.ZipInputStream

object Archive {

    /** Extracts an uncompressed ustar archive into dir. */
    fun untar(archive: File, dir: File) {
        archive.inputStream().buffered().use { inp ->
            val header = ByteArray(512)
            while (true) {
                if (!readFully(inp, header)) break
                if (header.all { it == 0.toByte() }) break
                val name = cString(header, 0, 100)
                val prefix = cString(header, 345, 155)
                val full = if (prefix.isEmpty()) name else "$prefix/$name"
                val size = cString(header, 124, 12).trim().ifEmpty { "0" }.toLong(8)
                val type = header[156].toInt().toChar()
                val dest = safe(dir, full)
                when (type) {
                    '5' -> dest.mkdirs()
                    '0', '\u0000' -> {
                        dest.parentFile?.mkdirs()
                        dest.outputStream().use { out -> copy(inp, out, size) }
                    }
                    else -> skip(inp, size)
                }
                val pad = (512 - size % 512) % 512
                skip(inp, pad)
            }
        }
    }

    fun unzip(archive: File, dir: File) {
        ZipInputStream(archive.inputStream().buffered()).use { z ->
            while (true) {
                val e = z.nextEntry ?: break
                val dest = safe(dir, e.name)
                if (e.isDirectory) dest.mkdirs() else {
                    dest.parentFile?.mkdirs()
                    dest.outputStream().use { z.copyTo(it) }
                }
            }
        }
    }

    /** Writes every file under dir into a gzipped ustar archive. */
    fun tarGz(dir: File, archive: File) {
        GZIPOutputStream(archive.outputStream().buffered(), 1 shl 16).use { out ->
            dir.walkTopDown().filter { it.isFile }.forEach { f ->
                val rel = f.relativeTo(dir).path
                out.write(header(rel, f.length(), f.lastModified() / 1000))
                f.inputStream().use { it.copyTo(out, 1 shl 16) }
                val pad = ((512 - f.length() % 512) % 512).toInt()
                out.write(ByteArray(pad))
            }
            out.write(ByteArray(1024))
        }
    }

    private fun header(name: String, size: Long, mtime: Long): ByteArray {
        val h = ByteArray(512)
        var n = name
        var prefix = ""
        if (n.length > 100) {
            val cut = n.lastIndexOf('/', 154)
            if (cut <= 0 || n.length - cut - 1 > 100) throw IOException("path too long for tar: $name")
            prefix = n.substring(0, cut)
            n = n.substring(cut + 1)
        }
        put(h, 0, n, 100)
        put(h, 100, "0000644", 8)
        put(h, 108, "0000000", 8)
        put(h, 116, "0000000", 8)
        put(h, 124, "%011o".format(size), 12)
        put(h, 136, "%011o".format(mtime), 12)
        for (i in 148 until 156) h[i] = ' '.code.toByte()
        h[156] = '0'.code.toByte()
        put(h, 257, "ustar", 6)
        put(h, 263, "00", 2)
        put(h, 345, prefix, 155)
        val sum = h.sumOf { it.toInt() and 0xff }
        put(h, 148, "%06o".format(sum), 7)
        h[154] = 0
        h[155] = ' '.code.toByte()
        return h
    }

    private fun put(h: ByteArray, off: Int, s: String, len: Int) {
        val b = s.toByteArray()
        System.arraycopy(b, 0, h, off, minOf(b.size, len))
    }

    private fun safe(dir: File, name: String): File {
        val dest = File(dir, name)
        if (!dest.canonicalPath.startsWith(dir.canonicalPath)) throw IOException("bad path in archive: $name")
        return dest
    }

    private fun cString(b: ByteArray, off: Int, len: Int): String {
        var end = off
        while (end < off + len && b[end] != 0.toByte()) end++
        return String(b, off, end - off)
    }

    private fun readFully(inp: InputStream, buf: ByteArray): Boolean {
        var got = 0
        while (got < buf.size) {
            val n = inp.read(buf, got, buf.size - got)
            if (n < 0) {
                if (got == 0) return false
                throw IOException("truncated tar")
            }
            got += n
        }
        return true
    }

    private fun copy(inp: InputStream, out: OutputStream, size: Long) {
        val buf = ByteArray(1 shl 16)
        var left = size
        while (left > 0) {
            val n = inp.read(buf, 0, minOf(buf.size.toLong(), left).toInt())
            if (n < 0) throw IOException("truncated tar")
            out.write(buf, 0, n)
            left -= n
        }
    }

    private fun skip(inp: InputStream, size: Long) {
        var left = size
        while (left > 0) {
            val n = inp.skip(left)
            if (n <= 0) {
                if (inp.read() < 0) throw IOException("truncated tar")
                left--
            } else left -= n
        }
    }
}
