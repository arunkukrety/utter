package app.utter

import android.accessibilityservice.AccessibilityService
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Intent
import android.graphics.Rect
import android.os.Bundle
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityWindowInfo

/** Two jobs only: tell the floating mic when a keyboard is open (and where), and put the dictated text into the text
 *  box that has focus. It reads nothing else on screen and keeps nothing. */
class TypeService : AccessibilityService() {
    companion object {
        var instance: TypeService? = null
    }

    override fun onServiceConnected() {
        instance = this
        Prefs.init(this)
        report()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) = report()

    override fun onInterrupt() {}

    override fun onUnbind(intent: Intent?): Boolean {
        instance = null
        UtterService.instance?.refreshBubble() // without this service the mic shows all the time
        return super.onUnbind(intent)
    }

    fun report() {
        val ime = runCatching { windows.firstOrNull { it.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD } }.getOrNull()
        val r = Rect()
        ime?.getBoundsInScreen(r)
        UtterService.instance?.onKeyboard(ime != null, r.top)
    }

    /** Puts the text at the cursor of the focused text box. False when there is none. */
    fun insert(text: String): Boolean {
        val node = findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return false
        if (!node.isEditable) return false
        val current = if (node.isShowingHintText) "" else node.text?.toString().orEmpty()
        var start = node.textSelectionStart
        var end = node.textSelectionEnd
        if (start < 0 || end < 0 || start > current.length || end > current.length) {
            start = current.length
            end = start
        }
        val before = current.substring(0, minOf(start, end))
        val after = current.substring(maxOf(start, end))
        val piece = (if (before.isNotEmpty() && !before.last().isWhitespace()) " " else "") + text
        val args = Bundle().apply {
            putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, before + piece + after)
        }
        if (node.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) {
            val at = before.length + piece.length
            node.performAction(AccessibilityNodeInfo.ACTION_SET_SELECTION, Bundle().apply {
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_START_INT, at)
                putInt(AccessibilityNodeInfo.ACTION_ARGUMENT_SELECTION_END_INT, at)
            })
            return true
        }
        // some apps refuse a direct set: paste instead
        getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Utter", text))
        return node.performAction(AccessibilityNodeInfo.ACTION_PASTE)
    }
}
