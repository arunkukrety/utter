package app.utter

import android.content.ComponentName
import android.content.Context
import android.content.SharedPreferences
import android.media.MediaRecorder
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString.Companion.toByteString
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.concurrent.TimeUnit
import kotlin.math.min
import kotlin.math.sqrt

/** The Utter server: the same one, and the same protocol, as the desktop app. */
const val SERVER_URL = "wss://vint-hill-maus.tail6d5405.ts.net/stream"

fun Context.dp(v: Int): Int = (v * resources.displayMetrics.density + 0.5f).toInt()
fun Context.dpf(v: Float): Float = v * resources.displayMetrics.density

/** Everything the app remembers, in one small preferences file. */
object Prefs {
    private lateinit var sp: SharedPreferences

    fun init(c: Context) {
        if (!::sp.isInitialized) sp = c.applicationContext.getSharedPreferences("utter", Context.MODE_PRIVATE)
    }

    private fun str(k: String, d: String) = sp.getString(k, d) ?: d

    var key: String
        get() = str("key", "")
        set(v) = sp.edit().putString("key", v.trim()).apply()
    var language: String // "en" or "multi" (English + Hindi)
        get() = str("language", "en")
        set(v) = sp.edit().putString("language", v).apply()
    var script: String // how Hindi is written: "roman" or "devanagari"
        get() = str("script", "roman")
        set(v) = sp.edit().putString("script", v).apply()
    var side: String // which edge the floating mic sits on: "left" or "right"
        get() = str("side", "right")
        set(v) = sp.edit().putString("side", v).apply()
    var vibrate: Boolean
        get() = sp.getBoolean("vibrate", true)
        set(v) = sp.edit().putBoolean("vibrate", v).apply()
    var bubbleLift: Int // how far above the keyboard's top edge the floating mic sits, in px; -1 until moved
        get() = sp.getInt("bubble_lift", -1)
        set(v) = sp.edit().putInt("bubble_lift", v).apply()
    var bubbleY: Int // where it sits when no keyboard position is known, in px from the top; -1 until moved
        get() = sp.getInt("bubble_y", -1)
        set(v) = sp.edit().putInt("bubble_y", v).apply()
    var micOn: Boolean
        get() = sp.getBoolean("mic_on", true)
        set(v) = sp.edit().putBoolean("mic_on", v).apply()

    fun maskedKey(): String {
        val k = key
        return if (k.length > 8) "${k.take(4)}…${k.takeLast(4)}" else if (k.isEmpty()) "Not added" else "Saved"
    }

    /** Newest first: (epoch millis, text). Only the last 50 are kept. */
    fun history(): List<Pair<Long, String>> {
        val a = runCatching { JSONArray(str("history", "[]")) }.getOrDefault(JSONArray())
        return (0 until a.length()).map { a.getJSONObject(it).let { o -> o.getLong("t") to o.getString("text") } }
    }

    fun addHistory(text: String) {
        val list = listOf(System.currentTimeMillis() to text) + history().take(49)
        val a = JSONArray()
        list.forEach { (t, s) -> a.put(JSONObject().put("t", t).put("text", s)) }
        sp.edit().putString("history", a.toString()).apply()
    }
}

fun typeServiceOn(c: Context): Boolean {
    val enabled = Settings.Secure.getString(c.contentResolver, Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES) ?: return false
    val me = ComponentName(c, TypeService::class.java)
    return enabled.split(':').any { it.equals(me.flattenToString(), true) || it.equals(me.flattenToShortString(), true) }
}

/** Records the mic straight to Ogg Opus, the format the Utter server takes, so no audio library is needed. */
class Recorder(private val context: Context) {
    private var rec: MediaRecorder? = null
    private val file = File(context.cacheDir, "dictation.ogg")

    fun start() {
        file.delete()
        @Suppress("DEPRECATION")
        val r = if (Build.VERSION.SDK_INT >= 31) MediaRecorder(context) else MediaRecorder()
        r.setAudioSource(MediaRecorder.AudioSource.MIC)
        r.setOutputFormat(MediaRecorder.OutputFormat.OGG)
        r.setAudioEncoder(MediaRecorder.AudioEncoder.OPUS)
        r.setAudioChannels(1)
        r.setAudioSamplingRate(16000)
        r.setAudioEncodingBitRate(24000)
        r.setOutputFile(file.absolutePath)
        r.prepare()
        r.start()
        rec = r
    }

    /** 0..1, shaped so normal speech fills the bars. */
    fun level(): Float = min(1f, sqrt((rec?.maxAmplitude ?: 0) / 12000f))

    /** The recording, or null when it was too short to hold anything. */
    fun stop(): ByteArray? {
        val r = rec ?: return null
        rec = null
        val ok = runCatching { r.stop() }.isSuccess
        r.release()
        return if (ok && file.length() > 0) file.readBytes() else null
    }

    fun cancel() {
        rec?.let { r -> runCatching { r.stop() }; r.release() }
        rec = null
        file.delete()
    }
}

/** One dictation's trip to the server: opened when recording starts (so it is ready when you stop), then the
 *  audio and "end"; the server answers with the finished text. Calls back once, on the main thread. */
class ServerCall(private val onDone: (text: String?, raw: String?, problem: String?) -> Unit) {
    companion object {
        val client: OkHttpClient by lazy {
            OkHttpClient.Builder().connectTimeout(10, TimeUnit.SECONDS).pingInterval(15, TimeUnit.SECONDS).build()
        }
    }

    private val main = Handler(Looper.getMainLooper())
    private var ws: WebSocket? = null
    private var finished = false

    fun open() {
        val req = Request.Builder()
            .url("$SERVER_URL?language=${Prefs.language}&script=${Prefs.script}")
            .header("Authorization", "Bearer ${Prefs.key}")
            .build()
        ws = client.newWebSocket(req, object : WebSocketListener() {
            override fun onMessage(webSocket: WebSocket, text: String) {
                val o = runCatching { JSONObject(text) }.getOrNull()
                val out = o?.optString("text").orEmpty()
                if (out.isNotBlank()) {
                    done(out, o?.optString("raw"), null)
                } else {
                    val notice = o?.optString("notice").orEmpty()
                    done(null, null, notice.ifBlank { if (o?.has("error") == true) "Utter couldn't finish that one. Try again." else "Didn't catch that" })
                }
                webSocket.close(1000, null)
            }

            override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                done(null, null, when (response?.code) {
                    401, 403 -> "Your Utter key wasn't accepted"
                    else -> "Can't reach Utter. Check your internet."
                })
            }
        })
    }

    fun send(audio: ByteArray) {
        ws?.send(audio.toByteString(0, audio.size)) // OkHttp queues it if the connection is still opening
        ws?.send("end")
        main.postDelayed({ done(null, null, "Utter took too long. Try again.") }, 45_000)
    }

    fun cancel() {
        finished = true
        ws?.cancel()
    }

    private fun done(text: String?, raw: String?, problem: String?) {
        main.post {
            if (!finished) {
                finished = true
                onDone(text, raw, problem)
            }
        }
    }
}
