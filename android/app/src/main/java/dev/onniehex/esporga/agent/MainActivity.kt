// Copyright © 2026 Danele Murua
// SPDX-License-Identifier: MIT
package dev.onniehex.esporga.agent

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.Typeface
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.provider.DocumentsContract
import android.provider.Settings
import android.text.InputType
import android.view.WindowManager
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView

class MainActivity : Activity() {

    private val handler = Handler(Looper.getMainLooper())
    private lateinit var code: TextView
    private lateinit var lines: TextView
    private lateinit var files: Button
    private lateinit var battery: Button
    private lateinit var drawOver: Button
    private lateinit var server: EditText
    private lateinit var romFolder: EditText

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        val pad = (16 * resources.displayMetrics.density).toInt()
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(pad, pad, pad, pad)
            setBackgroundColor(Color.rgb(11, 13, 16))
        }
        code = TextView(this).apply {
            textSize = 48f
            typeface = Typeface.MONOSPACE
            setTextColor(Color.rgb(127, 224, 212))
        }
        lines = TextView(this).apply {
            textSize = 16f
            typeface = Typeface.MONOSPACE
            setTextColor(Color.rgb(232, 234, 237))
        }
        files = Button(this).apply {
            setOnClickListener {
                startActivity(Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:$packageName")))
            }
        }
        battery = Button(this).apply {
            setOnClickListener {
                startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, Uri.parse("package:$packageName")))
            }
        }
        drawOver = Button(this).apply {
            setOnClickListener {
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            }
        }
        val prefs = getSharedPreferences("agent", MODE_PRIVATE)
        server = EditText(this).apply {
            textSize = 16f
            typeface = Typeface.MONOSPACE
            setTextColor(Color.rgb(232, 234, 237))
            setHintTextColor(Color.rgb(120, 124, 130))
            hint = "Server URL"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            isSingleLine = true
            setText(prefs.getString("server", null) ?: BuildConfig.SERVER_URL)
        }
        romFolder = EditText(this).apply {
            textSize = 16f
            typeface = Typeface.MONOSPACE
            setTextColor(Color.rgb(232, 234, 237))
            setHintTextColor(Color.rgb(120, 124, 130))
            hint = "ROM folder"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            isSingleLine = true
            setText(prefs.getString("rom_store", null) ?: "${Environment.getExternalStorageDirectory()}/Esporga/ROMs")
        }
        val browse = Button(this).apply {
            text = "Browse"
            setOnClickListener { startActivityForResult(Intent(Intent.ACTION_OPEN_DOCUMENT_TREE), PICK_FOLDER) }
        }
        val save = Button(this).apply {
            text = "Save"
            setOnClickListener {
                prefs.edit().putString("server", server.text.toString().trim())
                    .putString("rom_store", romFolder.text.toString().trim()).apply()
            }
        }
        val buttons = LinearLayout(this).apply {
            orientation = if (resources.configuration.screenWidthDp < 600) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            isBaselineAligned = false
            addView(files)
            addView(battery)
            addView(drawOver)
        }
        root.addView(code)
        root.addView(lines)
        root.addView(server)
        root.addView(romFolder)
        root.addView(browse)
        root.addView(save)
        root.addView(buttons)
        setContentView(ScrollView(this).apply {
            setBackgroundColor(Color.rgb(11, 13, 16))
            addView(root)
        })
        if (Build.VERSION.SDK_INT >= 33) requestPermissions(arrayOf("android.permission.POST_NOTIFICATIONS"), 1)
        AgentService.start(this)
    }

    @Deprecated("Deprecated in Java")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        val uri = data?.data
        if (requestCode != PICK_FOLDER || resultCode != RESULT_OK || uri == null) return
        val path = folderPath(uri) ?: return
        romFolder.setText(path)
        getSharedPreferences("agent", MODE_PRIVATE).edit().putString("rom_store", path).apply()
    }

    /** The file path of a folder picked in the system picker: primary:<path> or <volume id>:<path>. */
    private fun folderPath(uri: Uri): String? {
        val id = runCatching { DocumentsContract.getTreeDocumentId(uri) }.getOrNull() ?: return null
        val volume = id.substringBefore(':')
        val rel = id.substringAfter(':', "").trim('/')
        val base = if (volume == "primary") Environment.getExternalStorageDirectory().absolutePath else "/storage/$volume"
        return if (rel.isEmpty()) base else "$base/$rel"
    }

    override fun onResume() {
        super.onResume()
        Status.front = true
        handler.post(refresh)
    }

    override fun onPause() {
        Status.front = false
        handler.removeCallbacks(refresh)
        super.onPause()
    }

    private val refresh = object : Runnable {
        override fun run() {
            code.text = Status.code
            val ago = if (Status.lastPoll > 0) "${(System.currentTimeMillis() - Status.lastPoll) / 1000} s" else "—"
            lines.text = listOf(
                "State      ${Status.state}",
                "Job        ${Status.job}",
                "Detail     ${Status.detail}",
                "Server     ${Status.server}",
                "Last poll  $ago",
                "Last       ${Status.lastResult}",
                "Cpuset     ${Status.cpuset.ifEmpty { "—" }}",
                "Games      ${Status.games}",
                "Drivers    ${(0 until Status.drivers.length()).joinToString(" · ") { Status.drivers.getJSONObject(it).optString("name") }.ifEmpty { "0" }}",
            ).joinToString("\n")
            files.text = if (Environment.isExternalStorageManager()) "All files access ✓" else "All files access"
            val pm = getSystemService(POWER_SERVICE) as PowerManager
            battery.text = if (pm.isIgnoringBatteryOptimizations(packageName)) "Battery unrestricted ✓" else "Battery unrestricted"
            drawOver.text = if (Settings.canDrawOverlays(this@MainActivity)) "Display over apps ✓" else "Display over apps"
            handler.postDelayed(this, 1000)
        }
    }

    companion object {
        private const val PICK_FOLDER = 2
    }
}
