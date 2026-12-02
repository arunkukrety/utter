package app.utter

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.view.View
import kotlin.math.max
import kotlin.math.sin

const val INK = 0xFF1C1B19.toInt()
const val SUB = 0xFF6B6A66.toInt()
const val FAINT = 0xFF9B9994.toInt()
const val PAPER = 0xFFF6F5F2.toInt()
const val LINE = 0xFFE6E4DF.toInt()
const val TINT = 0xFFECEBE6.toInt()
const val CHARCOAL = 0xFF18181B.toInt()
const val RED = 0xFFEF4444.toInt()
const val SNOW = 0xFFF4F4F5.toInt()

/** The logo's mark (red dot, three voice bars), drawn from the same 120-unit grid as utter.svg. */
object Mark {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)

    /** Draws the grid's area [x0, x0 + span) square into [left, top, left + size). */
    fun draw(c: Canvas, left: Float, top: Float, size: Float, bars: Int, x0: Float = 24f, span: Float = 72f) {
        val s = size / span
        fun x(v: Float) = left + (v - x0) * s
        fun y(v: Float) = top + (v - x0) * s
        p.color = RED
        c.drawCircle(x(37f), y(60f), 9f * s, p)
        p.color = bars
        for ((bx, h) in listOf(56f to 28f, 70f to 56f, 84f to 36f)) {
            c.drawRoundRect(RectF(x(bx), y(60f - h / 2), x(bx + 8f), y(60f + h / 2)), 4f * s, 4f * s, p)
        }
    }
}

/** The app icon: charcoal tile and the mark. */
class LogoView(context: Context, private val sizeDp: Int) : View(context) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = CHARCOAL }
    override fun onMeasure(w: Int, h: Int) = setMeasuredDimension(context.dp(sizeDp), context.dp(sizeDp))
    override fun onDraw(c: Canvas) {
        val s = width / 120f
        c.drawRoundRect(RectF(4 * s, 4 * s, 116 * s, 116 * s), 26 * s, 26 * s, p)
        Mark.draw(c, 0f, 0f, width.toFloat(), SNOW, x0 = 0f, span = 120f)
    }
}

/** The floating mic, the only thing Utter shows over other apps. A translucent charcoal circle with the mark; while
 *  recording, a red ring and five live voice bars (the middle bar is now, the outer ones a moment ago, so speech
 *  ripples outward); while the server writes the text, three rising dots. */
class BubbleView(context: Context) : View(context) {
    enum class State { IDLE, RECORDING, BUSY }

    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = CHARCOAL
        setShadowLayer(context.dpf(5f), 0f, context.dpf(2f), 0x40000000)
    }
    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = RED
        style = Paint.Style.STROKE
        strokeWidth = context.dpf(2.5f)
    }
    private val ink = Paint(Paint.ANTI_ALIAS_FLAG)
    private val history = ArrayList<Float>()
    private val bars = FloatArray(5)
    private var since = 0L

    var state = State.IDLE
        set(s) {
            if (s == field) return
            field = s
            since = SystemClock.uptimeMillis()
            history.clear()
            bars.fill(0f)
            contentDescription = when (s) {
                State.IDLE -> "Dictate with Utter"
                State.RECORDING -> "Recording. Tap to finish, hold to cancel."
                State.BUSY -> "Utter is writing"
            }
            invalidate()
        }

    init {
        setLayerType(LAYER_TYPE_SOFTWARE, null) // for the shadow
        alpha = 0.7f
        contentDescription = "Dictate with Utter"
        isClickable = true
    }

    private var flashColor = RED
    private var flashUntil = 0L

    /** A short ring around the idle circle in place of a message: red when something went wrong, white when the text went to the clipboard. */
    fun flash(problem: Boolean) {
        flashColor = if (problem) RED else SNOW
        flashUntil = SystemClock.uptimeMillis() + 900
        invalidate()
    }

    /** A new mic level, 0..1, about 20 times a second while recording. */
    fun push(level: Float) {
        history.add(level)
        if (history.size > 3) history.removeAt(0)
        invalidate()
    }

    override fun onDraw(c: Canvas) {
        val d = context.dpf(1f)
        val r = width / 2f - 7 * d
        val cx = width / 2f
        val cy = height / 2f
        c.drawCircle(cx, cy, r, fill)
        when (state) {
            State.IDLE -> {
                val m = r * 1.05f
                Mark.draw(c, cx - m / 2, cy - m / 2, m, SNOW)
                val left = flashUntil - SystemClock.uptimeMillis()
                if (left > 0) {
                    ring.color = flashColor
                    ring.alpha = (255 * minOf(1f, left / 450f)).toInt()
                    c.drawCircle(cx, cy, r - ring.strokeWidth / 2, ring)
                    ring.color = RED
                    postInvalidateOnAnimation()
                }
            }
            State.RECORDING -> {
                c.drawCircle(cx, cy, r - ring.strokeWidth / 2, ring)
                ink.color = SNOW
                for (i in bars.indices) {
                    val age = kotlin.math.abs(i - bars.size / 2)
                    val goal = if (history.size > age) history[history.size - 1 - age] else 0f
                    bars[i] += (goal - bars[i]) * 0.5f
                    val h = 4 * d + 18 * d * bars[i]
                    val x = cx - 13 * d + i * 6 * d
                    c.drawRoundRect(RectF(x - 1.5f * d, cy - h / 2, x + 1.5f * d, cy + h / 2), 1.5f * d, 1.5f * d, ink)
                }
                postInvalidateOnAnimation()
            }
            State.BUSY -> {
                val t = (SystemClock.uptimeMillis() - since) / 1000f
                for (i in 0 until 3) {
                    val lift = max(0f, sin(t * 6f - i * 0.7f))
                    ink.color = Color.argb((255 * (0.45f + 0.55f * lift)).toInt(), 245, 245, 245)
                    c.drawCircle(cx - 8 * d + i * 8 * d, cy - 3.5f * d * lift + d, 2.6f * d, ink)
                }
                postInvalidateOnAnimation()
            }
        }
    }
}
