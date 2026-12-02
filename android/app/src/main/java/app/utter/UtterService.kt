package app.utter

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.PixelFormat
import android.os.Build
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.provider.Settings
import android.view.Gravity
import android.view.WindowManager
import android.widget.Toast

/** The floating mic and the recording. A foreground service started from the app while it is open, so the mic may
 *  be used later from over any app. The mic itself is on only between a tap on the bubble and the tick. */
class UtterService : Service() {
    companion object {
        var instance: UtterService? = null

        fun start(c: Context) {
            if (c.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED)
                c.startForegroundService(Intent(c, UtterService::class.java))
        }

        fun stop(c: Context) = c.stopService(Intent(c, UtterService::class.java))
    }

    private lateinit var wm: WindowManager
    private val main = Handler(Looper.getMainLooper())
    private var bubble: BubbleView? = null
    private var pill: PillView? = null
    private var recorder: Recorder? = null
    private var call: ServerCall? = null
    private var keyboardOpen = false
    private var keyboardTop = 0
    private var started = 0L

    private val tick = object : Runnable {
        override fun run() {
            val r = recorder ?: return
            pill?.push(r.level(), SystemClock.elapsedRealtime() - started)
            main.postDelayed(this, 50)
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onCreate() {
        super.onCreate()
        Prefs.init(this)
        instance = this
        wm = getSystemService(WindowManager::class.java)
        startAsForeground()
        TypeService.instance?.report()
        refreshBubble()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        refreshBubble()
        return START_STICKY
    }

    override fun onDestroy() {
        cancelRecording()
        removeBubble()
        instance = null
        super.onDestroy()
    }

    private fun startAsForeground() {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("utter", "Floating mic", NotificationManager.IMPORTANCE_MIN))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n = Notification.Builder(this, "utter")
            .setSmallIcon(R.drawable.ic_notification)
            .setContentTitle("Utter is ready")
            .setContentText("The mic shows up when you type")
            .setContentIntent(open)
            .setOngoing(true)
            .build()
        startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
    }

    /** From TypeService: a keyboard opened or closed, and where its top edge is. */
    fun onKeyboard(open: Boolean, top: Int) {
        if (open == keyboardOpen && top == keyboardTop) return
        keyboardOpen = open
        keyboardTop = top
        refreshBubble()
    }

    private fun params(w: Int, h: Int) = WindowManager.LayoutParams(
        w, h, WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
        WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL or
            WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
        PixelFormat.TRANSLUCENT,
    )

    /** Shown while a keyboard is open (or always, when TypeService is off), and never while recording. */
    fun refreshBubble() {
        val show = pill == null && Prefs.micOn && Settings.canDrawOverlays(this) && (TypeService.instance == null || keyboardOpen)
        if (!show) {
            removeBubble()
            return
        }
        val size = dp(64)
        val p = params(size, size).apply {
            gravity = Gravity.TOP or (if (Prefs.side == "left") Gravity.START else Gravity.END)
            x = dp(4)
            y = if (keyboardOpen) keyboardTop - size - dp(4) else (resources.displayMetrics.heightPixels * 0.55f).toInt()
        }
        val b = bubble
        if (b == null) {
            val v = BubbleView(this)
            v.setOnClickListener { startRecording() }
            runCatching { wm.addView(v, p) }.onSuccess { bubble = v }
        } else {
            runCatching { wm.updateViewLayout(b, p) }
        }
    }

    private fun removeBubble() {
        bubble?.let { runCatching { wm.removeView(it) } }
        bubble = null
    }

    fun startRecording() {
        if (pill != null) return
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED || Prefs.key.isBlank()) {
            startActivity(Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            return
        }
        val r = Recorder(this)
        if (runCatching { r.start() }.isFailure) {
            r.cancel()
            toast("The mic is busy in another app")
            return
        }
        recorder = r
        buzz()
        call = ServerCall { text, _, problem -> onReply(text, problem) }.also { it.open() }
        removeBubble()
        val w = dp(296)
        val h = dp(64)
        val v = PillView(this, onCancel = { cancelRecording() }, onDone = { finishRecording() })
        val p = params(w, h).apply {
            gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
            y = if (keyboardOpen) keyboardTop - h - dp(8) else (resources.displayMetrics.heightPixels * 0.6f).toInt()
        }
        runCatching { wm.addView(v, p) }.onSuccess { pill = v }
        started = SystemClock.elapsedRealtime()
        main.post(tick)
    }

    private fun finishRecording() {
        val r = recorder ?: return
        recorder = null
        main.removeCallbacks(tick)
        buzz()
        val audio = r.stop()
        if (audio == null) {
            call?.cancel()
            call = null
            closePill()
            toast("Didn't catch that")
            return
        }
        pill?.finishing()
        call?.send(audio)
    }

    private fun onReply(text: String?, problem: String?) {
        call = null
        closePill()
        if (text != null) {
            Prefs.addHistory(text)
            if (TypeService.instance?.insert(text) != true) {
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Utter", text))
                toast("Copied. Paste it where you want it.")
            }
        } else if (problem != null) {
            toast(problem)
        }
    }

    private fun cancelRecording() {
        main.removeCallbacks(tick)
        recorder?.cancel()
        recorder = null
        call?.cancel()
        call = null
        closePill()
    }

    private fun closePill() {
        pill?.let { runCatching { wm.removeView(it) } }
        pill = null
        refreshBubble()
    }

    @Suppress("DEPRECATION")
    private fun buzz() {
        if (!Prefs.vibrate) return
        val v: Vibrator = if (Build.VERSION.SDK_INT >= 31) getSystemService(VibratorManager::class.java).defaultVibrator
                          else getSystemService(Vibrator::class.java)
        runCatching { v.vibrate(VibrationEffect.createPredefined(VibrationEffect.EFFECT_TICK)) }
    }

    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_SHORT).show()
}
