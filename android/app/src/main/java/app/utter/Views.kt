package app.utter

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.os.SystemClock
import android.view.MotionEvent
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

/** The floating mic: a translucent charcoal circle with the mark. While the server writes the text it shows three
 *  rising dots in place of the mark. */
class BubbleView(context: Context) : View(context) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = CHARCOAL
        setShadowLayer(context.dpf(5f), 0f, context.dpf(2f), 0x40000000)
    }
    private var busySince = 0L

    var busy: Boolean
        get() = busySince > 0
        set(v) {
            busySince = if (v) SystemClock.uptimeMillis() else 0L
            contentDescription = if (v) "Utter is writing" else "Dictate with Utter"
            invalidate()
        }

    init {
        setLayerType(LAYER_TYPE_SOFTWARE, null) // for the shadow
        alpha = 0.7f
        contentDescription = "Dictate with Utter"
        isClickable = true
    }

    override fun onDraw(c: Canvas) {
        val r = width / 2f - context.dpf(7f)
        val cx = width / 2f
        val cy = height / 2f
        c.drawCircle(cx, cy, r, p)
        if (busySince == 0L) {
            val m = r * 1.05f
            Mark.draw(c, cx - m / 2, cy - m / 2, m, SNOW)
            return
        }
        val d = context.dpf(1f)
        val t = (SystemClock.uptimeMillis() - busySince) / 1000f
        for (i in 0 until 3) {
            val lift = max(0f, sin(t * 6f - i * 0.7f))
            dot.color = Color.argb((255 * (0.45f + 0.55f * lift)).toInt(), 245, 245, 245)
            c.drawCircle(cx - 8 * d + i * 8 * d, cy - 3.5f * d * lift + d, 2.6f * d, dot)
        }
        postInvalidateOnAnimation()
    }

    private val dot = Paint(Paint.ANTI_ALIAS_FLAG)
}

/** The recording pill: cancel, red dot, live voice bars, the clock, and a white tick to finish. While the server
 *  works it shows only three rising dots. */
class PillView(context: Context, private val onCancel: () -> Unit, private val onDone: () -> Unit) : View(context) {
    private val p = Paint(Paint.ANTI_ALIAS_FLAG)
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFFD6D3CD.toInt(); textSize = context.dpf(14f) }
    private val levels = FloatArray(14)
    private var elapsed = 0L
    private var finishingSince = 0L

    init {
        setLayerType(LAYER_TYPE_SOFTWARE, null)
        contentDescription = "Recording. Tap the tick to finish."
    }

    fun push(level: Float, elapsedMs: Long) {
        System.arraycopy(levels, 1, levels, 0, levels.size - 1)
        levels[levels.size - 1] = level
        elapsed = elapsedMs
        invalidate()
    }

    fun finishing() {
        finishingSince = SystemClock.uptimeMillis()
        invalidate()
    }

    override fun onDraw(c: Canvas) {
        val d = context.dpf(1f)
        val h = height.toFloat()
        val cy = h / 2
        val inset = 6 * d
        p.color = CHARCOAL
        p.setShadowLayer(8 * d, 0f, 3 * d, 0x55000000)
        val body = if (finishingSince > 0) RectF(width / 2f - 38 * d, inset, width / 2f + 38 * d, h - inset)
                   else RectF(inset, inset, width - inset, h - inset)
        c.drawRoundRect(body, body.height() / 2, body.height() / 2, p)
        p.clearShadowLayer()
        if (finishingSince > 0) {
            val t = (SystemClock.uptimeMillis() - finishingSince) / 1000f
            for (i in 0 until 3) {
                val lift = max(0f, sin(t * 6f - i * 0.7f))
                p.color = Color.argb((255 * (0.45f + 0.55f * lift)).toInt(), 245, 245, 245)
                c.drawCircle(width / 2f - 10 * d + i * 10 * d, cy - 4 * d * lift + d, 3 * d, p)
            }
            postInvalidateOnAnimation()
            return
        }
        // cancel: a quiet circle with an x
        val left = body.left + 6 * d + 20 * d
        p.color = 0x1FFFFFFF
        c.drawCircle(left, cy, 20 * d, p)
        p.color = SNOW
        p.strokeWidth = 1.8f * d
        p.strokeCap = Paint.Cap.ROUND
        c.drawLine(left - 5 * d, cy - 5 * d, left + 5 * d, cy + 5 * d, p)
        c.drawLine(left + 5 * d, cy - 5 * d, left - 5 * d, cy + 5 * d, p)
        // done: a white circle with a charcoal tick
        val right = body.right - 6 * d - 20 * d
        p.color = Color.WHITE
        c.drawCircle(right, cy, 20 * d, p)
        p.color = CHARCOAL
        p.strokeWidth = 2.2f * d
        c.drawLine(right - 6 * d, cy + 0.5f * d, right - 2 * d, cy + 4.5f * d, p)
        c.drawLine(right - 2 * d, cy + 4.5f * d, right + 6 * d, cy - 4.5f * d, p)
        // red dot, bars, clock
        p.color = RED
        var x = left + 20 * d + 14 * d
        c.drawCircle(x, cy, 4.5f * d, p)
        x += 12 * d
        p.color = SNOW
        for (lv in levels) {
            val bh = 4 * d + 20 * d * lv
            c.drawRoundRect(RectF(x, cy - bh / 2, x + 3 * d, cy + bh / 2), 1.5f * d, 1.5f * d, p)
            x += 6 * d
        }
        val s = elapsed / 1000
        c.drawText("${s / 60}:${"%02d".format(s % 60)}", x + 6 * d, cy + 5 * d, text)
    }

    override fun onTouchEvent(e: MotionEvent): Boolean {
        if (e.action == MotionEvent.ACTION_UP && finishingSince == 0L) {
            val zone = context.dpf(64f)
            if (e.x < zone) onCancel() else if (e.x > width - zone) onDone()
        }
        return true
    }
}
