package app.utter

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import android.text.InputType
import android.text.format.DateFormat
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.WindowInsets
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.Switch
import android.widget.TextView
import android.widget.Toast

/** One screen: setup until the four permissions are in place, then home (floating mic, try it, recent, settings).
 *  Plain framework views, no support libraries, to keep the app small. */
class MainActivity : Activity() {
    private var tryRecorder: Recorder? = null
    private var tryCall: ServerCall? = null
    private var tryResult: Pair<String?, String?>? = null // (what you said, what Utter wrote)
    private var tryProblem: String? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Prefs.init(this)
        @Suppress("DEPRECATION")
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR or View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR
        @Suppress("DEPRECATION")
        window.statusBarColor = PAPER
        @Suppress("DEPRECATION")
        window.navigationBarColor = PAPER
    }

    override fun onResume() {
        super.onResume()
        render()
    }

    override fun onPause() {
        stopTry(cancel = true)
        super.onPause()
    }

    override fun onRequestPermissionsResult(code: Int, permissions: Array<out String>, results: IntArray) = render()

    private fun micGranted() = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    private fun setupDone() = Prefs.key.isNotBlank() && micGranted() && Settings.canDrawOverlays(this) && typeServiceOn(this)

    private fun render() {
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        if (setupDone()) {
            if (Prefs.micOn) UtterService.start(this)
            home(root)
        } else {
            setup(root)
        }
        val scroll = ScrollView(this).apply {
            setBackgroundColor(PAPER)
            isFillViewport = true
            addView(root)
        }
        scroll.setOnApplyWindowInsetsListener { _, insets ->
            val (top, bottom) = bars(insets)
            root.setPadding(dp(20), top + dp(20), dp(20), bottom + dp(28))
            insets
        }
        setContentView(scroll)
    }

    /** The status and navigation bar heights: the app draws edge to edge on Android 15. */
    @Suppress("DEPRECATION")
    private fun bars(insets: WindowInsets): Pair<Int, Int> =
        if (Build.VERSION.SDK_INT >= 30) insets.getInsets(WindowInsets.Type.systemBars()).let { it.top to it.bottom }
        else insets.systemWindowInsetTop to insets.systemWindowInsetBottom

    // ---- building blocks ----
    private fun text(s: String, size: Float = 15f, color: Int = INK, bold: Boolean = false) = TextView(this).apply {
        text = s
        textSize = size
        setTextColor(color)
        if (bold) typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        setLineSpacing(0f, 1.15f)
    }

    private fun rounded(color: Int, radiusDp: Int, stroke: Int? = null) = GradientDrawable().apply {
        setColor(color)
        cornerRadius = dpf(radiusDp.toFloat())
        if (stroke != null) setStroke(dp(1), stroke)
    }

    private fun button(s: String, primary: Boolean, onClick: () -> Unit) = TextView(this).apply {
        text = s
        textSize = 14f
        typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
        gravity = Gravity.CENTER
        minHeight = dp(40)
        setPadding(dp(18), 0, dp(18), 0)
        setTextColor(if (primary) 0xFFFFFFFF.toInt() else INK)
        background = if (primary) rounded(INK, 8) else rounded(0xFFFFFFFF.toInt(), 8, LINE)
        setOnClickListener { onClick() }
    }

    private fun h2(s: String) = text(s, 15f, INK, bold = true).apply { setPadding(0, dp(26), 0, dp(4)) }

    private fun divider() = View(this).apply {
        setBackgroundColor(LINE)
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1))
    }

    private fun row(title: String, sub: String?, control: View?, onClick: (() -> Unit)? = null): LinearLayout {
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(text(title))
            if (!sub.isNullOrBlank()) addView(text(sub, 13f, SUB).apply { setPadding(0, dp(2), 0, 0) })
        }
        return LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(56)
            setPadding(0, dp(8), 0, dp(8))
            addView(col, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            if (control != null) addView(control)
            if (onClick != null) setOnClickListener { onClick() }
        }
    }

    private fun toggle(on: Boolean, onChange: (Boolean) -> Unit) = Switch(this).apply {
        isChecked = on
        setOnCheckedChangeListener { _, v -> onChange(v) }
    }

    /** A small segmented control: options as (label, value). */
    private fun choice(options: List<Pair<String, String>>, current: String, onPick: (String) -> Unit): LinearLayout {
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            background = rounded(TINT, 8)
            setPadding(dp(3), dp(3), dp(3), dp(3))
        }
        for ((label, value) in options) {
            val on = value == current
            box.addView(TextView(this).apply {
                text = label
                textSize = 14f
                gravity = Gravity.CENTER
                minHeight = dp(36)
                setPadding(dp(12), 0, dp(12), 0)
                setTextColor(if (on) INK else SUB)
                if (on) {
                    typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
                    background = rounded(0xFFFFFFFF.toInt(), 6)
                }
                setOnClickListener { onPick(value); render() }
            })
        }
        return box
    }

    // ---- setup ----
    private fun setup(root: LinearLayout) {
        root.addView(LogoView(this, 44).apply { setPadding(0, dp(16), 0, 0) })
        root.addView(text("Set up Utter", 26f, bold = true).apply { setPadding(0, dp(18), 0, dp(6)) })
        root.addView(text("Four steps, once. Then a small mic shows up whenever you type, in any app.", 15f, SUB)
            .apply { setPadding(0, 0, 0, dp(18)) })
        val keyDone = Prefs.key.isNotBlank()
        val steps = listOf(keyDone, micGranted(), Settings.canDrawOverlays(this), typeServiceOn(this))
        val now = steps.indexOfFirst { !it }

        val keyAction = if (keyDone) null else LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(10), 0, 0)
            val field = EditText(this@MainActivity).apply {
                hint = "Paste your Utter key"
                textSize = 15f
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
                background = rounded(0xFFFFFFFF.toInt(), 8, LINE)
                setPadding(dp(12), dp(10), dp(12), dp(10))
            }
            addView(field, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            addView(button("Save", true) {
                if (field.text.isNotBlank()) {
                    Prefs.key = field.text.toString()
                    render()
                }
            }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { marginStart = dp(8) })
        }
        step(root, 1, "Utter key", if (keyDone) Prefs.maskedKey() else "From your Utter account.", steps[0], now == 0, keyAction)
        step(root, 2, "Microphone", "To hear you while you dictate.", steps[1], now == 1,
            button("Allow", true) {
                val ask = mutableListOf(Manifest.permission.RECORD_AUDIO)
                if (Build.VERSION.SDK_INT >= 33) ask += Manifest.permission.POST_NOTIFICATIONS
                requestPermissions(ask.toTypedArray(), 1)
            })
        step(root, 3, "Show over other apps", "So the mic can float above whatever you're typing in.", steps[2], now == 2,
            button("Allow", true) {
                startActivity(Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, Uri.parse("package:$packageName")))
            })
        step(root, 4, "Type for you",
            "Utter puts your words into the text box you're in, and shows its mic while a keyboard is open. It doesn't read the rest of your screen.\n\nIf the switch is greyed out: open App info for Utter, tap ⋮ at the top, then Allow restricted settings.",
            steps[3], now == 3,
            button("Open settings", true) { startActivity(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)) })
    }

    private fun step(root: LinearLayout, n: Int, title: String, sub: String, done: Boolean, current: Boolean, action: View?) {
        root.addView(divider())
        val badge = TextView(this).apply {
            gravity = Gravity.CENTER
            textSize = 13f
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
            if (done) {
                text = "✓"
                setTextColor(0xFFFFFFFF.toInt())
                background = rounded(INK, 13)
            } else {
                text = "$n"
                setTextColor(if (current) INK else FAINT)
                background = rounded(PAPER, 13, if (current) INK else 0xFFCFCCC5.toInt())
            }
        }
        val col = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(text(title, 15f, if (done || current) INK else SUB, bold = true))
            addView(text(sub, 13f, SUB).apply { setPadding(0, dp(4), 0, 0) })
            if (current && action != null) addView(action, LinearLayout.LayoutParams(
                if (action is LinearLayout) ViewGroup.LayoutParams.MATCH_PARENT else ViewGroup.LayoutParams.WRAP_CONTENT,
                ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(10) })
        }
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(0, dp(16), 0, dp(16))
            addView(badge, LinearLayout.LayoutParams(dp(26), dp(26)).apply { marginEnd = dp(14) })
            addView(col, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        })
    }

    // ---- home ----
    private fun home(root: LinearLayout) {
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding(0, dp(8), 0, dp(14))
            addView(LogoView(this@MainActivity, 30))
            addView(text("Utter", 20f, bold = true).apply { setPadding(dp(10), 0, 0, 0) })
        })
        root.addView(row("Floating mic", "Shows up when you type, in any app", toggle(Prefs.micOn) { on ->
            Prefs.micOn = on
            if (on) UtterService.start(this) else UtterService.stop(this)
        }))

        // try it: the pill's look, a mic button, the result underneath
        val listening = tryRecorder != null
        val waiting = tryCall != null && !listening
        val mic = FrameLayout(this).apply {
            background = rounded(if (listening) RED else 0xFFFFFFFF.toInt(), 22)
            contentDescription = if (listening) "Stop" else "Try it"
            addView(TextView(this@MainActivity).apply {
                text = if (listening) "■" else "●"
                textSize = if (listening) 14f else 16f
                setTextColor(if (listening) 0xFFFFFFFF.toInt() else RED)
                gravity = Gravity.CENTER
            }, FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
            setOnClickListener { if (tryRecorder != null) stopTry(cancel = false) else if (tryCall == null) startTry() }
        }
        root.addView(LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
            background = rounded(CHARCOAL, 12)
            setPadding(dp(8), dp(8), dp(14), dp(8))
            addView(mic, LinearLayout.LayoutParams(dp(44), dp(44)).apply { marginEnd = dp(12) })
            addView(text(when {
                listening -> "Listening. Press again to stop."
                waiting -> "Writing it…"
                else -> "Try it: press and say something"
            }, 14f, 0xFFD6D3CD.toInt()))
        }, LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT).apply { topMargin = dp(18) })
        tryResult?.let { (raw, out) ->
            if (!raw.isNullOrBlank()) root.addView(text(raw, 13f, FAINT).apply { setPadding(dp(2), dp(12), 0, 0) })
            root.addView(text(out.orEmpty(), 16f).apply { setPadding(dp(2), dp(4), 0, 0); setTextIsSelectable(true) })
        }
        tryProblem?.let { root.addView(text(it, 14f, SUB).apply { setPadding(dp(2), dp(12), 0, 0) }) }

        val recent = Prefs.history().take(5)
        if (recent.isNotEmpty()) {
            root.addView(h2("Recent"))
            recent.forEachIndexed { i, (t, s) ->
                if (i > 0) root.addView(divider())
                root.addView(LinearLayout(this).apply {
                    orientation = LinearLayout.HORIZONTAL
                    setPadding(0, dp(12), 0, dp(12))
                    addView(text(DateFormat.getTimeFormat(this@MainActivity).format(java.util.Date(t)), 13f, FAINT),
                        LinearLayout.LayoutParams(dp(56), ViewGroup.LayoutParams.WRAP_CONTENT))
                    addView(text(s), LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                    setOnClickListener {
                        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Utter", s))
                        Toast.makeText(this@MainActivity, "Copied", Toast.LENGTH_SHORT).show()
                    }
                })
            }
        }

        root.addView(h2("Settings"))
        root.addView(row("Utter key", Prefs.maskedKey(), button("Change", false) { changeKey() }))
        root.addView(divider())
        root.addView(row("Language", null, choice(listOf("English" to "en", "English + Hindi" to "multi"), Prefs.language) { Prefs.language = it }))
        if (Prefs.language == "multi") {
            root.addView(divider())
            root.addView(row("Write Hindi as", null, choice(listOf("Roman" to "roman", "Devanagari" to "devanagari"), Prefs.script) { Prefs.script = it }))
        }
        root.addView(divider())
        root.addView(row("Side of the screen", null, choice(listOf("Left" to "left", "Right" to "right"), Prefs.side) {
            Prefs.side = it
            UtterService.instance?.refreshBubble()
        }))
        root.addView(divider())
        root.addView(row("Vibrate on start and stop", null, toggle(Prefs.vibrate) { Prefs.vibrate = it }))
        root.addView(divider())
        @Suppress("DEPRECATION")
        val version = packageManager.getPackageInfo(packageName, 0).versionName
        root.addView(row("Utter $version", null, null))
    }

    private fun changeKey() {
        val field = EditText(this).apply {
            hint = "Paste your Utter key"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val box = FrameLayout(this).apply { setPadding(dp(20), dp(8), dp(20), 0); addView(field) }
        AlertDialog.Builder(this)
            .setTitle("Utter key")
            .setView(box)
            .setPositiveButton("Save") { _, _ -> if (field.text.isNotBlank()) { Prefs.key = field.text.toString(); render() } }
            .setNegativeButton("Cancel", null)
            .show()
    }

    // ---- try it, in the app ----
    private fun startTry() {
        val r = Recorder(this)
        if (runCatching { r.start() }.isFailure) {
            r.cancel()
            Toast.makeText(this, "The mic is busy in another app", Toast.LENGTH_SHORT).show()
            return
        }
        tryRecorder = r
        tryResult = null
        tryProblem = null
        tryCall = ServerCall { text, raw, problem ->
            tryCall = null
            if (text != null) {
                tryResult = raw to text
                Prefs.addHistory(text)
            } else {
                tryProblem = problem
            }
            if (!isFinishing) render()
        }.also { it.open() }
        render()
    }

    private fun stopTry(cancel: Boolean) {
        val r = tryRecorder ?: return
        tryRecorder = null
        if (cancel) {
            r.cancel()
            tryCall?.cancel()
            tryCall = null
            return
        }
        val audio = r.stop()
        if (audio == null) {
            tryCall?.cancel()
            tryCall = null
            tryProblem = "Didn't catch that"
        } else {
            tryCall?.send(audio)
        }
        render()
    }
}
