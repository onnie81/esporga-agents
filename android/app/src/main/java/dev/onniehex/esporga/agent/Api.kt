// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import java.security.MessageDigest

class UnauthorizedException : IOException("unauthorized")

class Api(private val base: String, private val token: () -> String?) {

    private fun open(path: String, method: String): HttpURLConnection {
        val c = URL(base.trimEnd('/') + path).openConnection() as HttpURLConnection
        c.requestMethod = method
        c.connectTimeout = 20_000
        c.readTimeout = 120_000
        c.setRequestProperty("User-Agent", "esporga-agent/${BuildConfig.VERSION_NAME}")
        token()?.let { c.setRequestProperty("Authorization", "Bearer $it") }
        return c
    }

    private fun check(c: HttpURLConnection): Int {
        val code = c.responseCode
        if (code == 401) throw UnauthorizedException()
        if (code == 403) throw RefusedException(c.url.path)
        if (code >= 400) throw IOException("HTTP $code for ${c.url.path}")
        return code
    }

    private fun postJson(path: String, body: JSONObject): HttpURLConnection {
        val c = open(path, "POST")
        val bytes = body.toString().toByteArray()
        c.doOutput = true
        c.setRequestProperty("Content-Type", "application/json")
        c.setFixedLengthStreamingMode(bytes.size)
        c.outputStream.use { it.write(bytes) }
        return c
    }

    fun enroll(info: JSONObject): JSONObject {
        val c = postJson("/v1/enroll", info)
        try {
            check(c)
            return JSONObject(c.inputStream.bufferedReader().readText())
        } finally {
            c.disconnect()
        }
    }

    fun telemetry(t: JSONObject) {
        val c = postJson("/v1/telemetry", t)
        try { check(c) } finally { c.disconnect() }
    }

    fun poll(): JSONObject? {
        val c = open("/v1/poll", "GET")
        try {
            if (check(c) == 204) return null
            return JSONObject(c.inputStream.bufferedReader().readText())
        } finally {
            c.disconnect()
        }
    }

    /** Downloads a blob to dest, resuming a partial download, and checks its hash. */
    fun download(sha: String, dest: File, onProgress: (Long) -> Unit = {}) {
        if (dest.exists() && sha256(dest) == sha) return
        dest.parentFile?.mkdirs()
        val part = File(dest.path + ".part")
        for (attempt in 1..5) {
            val c = open("/v1/blob/$sha", "GET")
            try {
                if (part.exists() && part.length() > 0) c.setRequestProperty("Range", "bytes=${part.length()}-")
                val code = check(c)
                val append = code == 206
                FileOutputStream(part, append).use { out ->
                    c.inputStream.use { inp ->
                        val buf = ByteArray(1 shl 20)
                        var total = if (append) part.length() else 0L
                        while (true) {
                            val n = inp.read(buf)
                            if (n < 0) break
                            out.write(buf, 0, n)
                            total += n
                            onProgress(total)
                        }
                    }
                }
                if (sha256(part) == sha) {
                    if (!part.renameTo(dest)) throw IOException("rename failed for $dest")
                    return
                }
                part.delete()
            } catch (e: UnauthorizedException) {
                throw e
            } catch (e: IOException) {
                if (attempt == 5) throw e
                Thread.sleep(5_000L * attempt)
            } finally {
                c.disconnect()
            }
        }
        throw IOException("blob $sha did not verify")
    }

    fun upload(jobId: Long, archive: File, status: String, exit: Int) {
        val c = open("/v1/result/$jobId", "POST")
        try {
            c.doOutput = true
            c.setRequestProperty("Content-Type", "application/gzip")
            c.setRequestProperty("X-Esporga-Status", status)
            c.setRequestProperty("X-Esporga-Exit", exit.toString())
            c.setFixedLengthStreamingMode(archive.length())
            c.outputStream.use { out -> archive.inputStream().use { it.copyTo(out, 1 shl 20) } }
            check(c)
        } finally {
            c.disconnect()
        }
    }

    companion object {
        fun sha256(f: File): String {
            val md = MessageDigest.getInstance("SHA-256")
            f.inputStream().use { inp ->
                val buf = ByteArray(1 shl 20)
                while (true) {
                    val n = inp.read(buf)
                    if (n < 0) break
                    md.update(buf, 0, n)
                }
            }
            return md.digest().joinToString("") { "%02x".format(it) }
        }
    }
}

/** The server will not send this blob to this device (HTTP 403). */
class RefusedException(path: String) : Exception("HTTP 403 for $path")
