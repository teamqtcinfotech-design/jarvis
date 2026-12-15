package com.qtcinfotech.jarvis.wake

import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.provider.Settings
import android.util.TypedValue
import android.view.Gravity
import android.view.HapticFeedbackConstants
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import kotlin.math.abs
import kotlin.math.sin

/**
 * The floating JARVIS button (his ask, 26 Nov 2026): a small orb that sits over whatever app is open, like a chat
 * head. A tap opens JARVIS on the conversation, listening (WakeService.onBubbleTap); a drag moves it, and it
 * settles on the nearest edge, where he last left it. It is hidden while the JARVIS app itself is in front (the app
 * has its own orb) and while a voice-only conversation shows its strip.
 *
 * Needs "Display over other apps". Android never draws it over the lock screen: there the notification's
 * "Talk to JARVIS" button and the wake word do the same job.
 */
class FloatingBubble(private val context: Context, private val onTap: () -> Unit) {
    private val main = Handler(Looper.getMainLooper())
    private val wm = context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
    private val prefs = WakeBus.prefs(context)
    private var view: OrbView? = null
    private var params: WindowManager.LayoutParams? = null
    private var shown = false

    private fun dp(v: Float): Int = TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, v, context.resources.displayMetrics).toInt()

    fun canShow(): Boolean = Build.VERSION.SDK_INT < Build.VERSION_CODES.M || Settings.canDrawOverlays(context)

    fun show() {
        main.post {
            if (shown || !canShow()) return@post
            val v = view ?: OrbView(context).also { view = it }
            val p = params ?: params().also { params = it }
            try {
                wm.addView(v, p)
                shown = true
                v.start()
            } catch (_: Throwable) {
            }
        }
    }

    fun hide() {
        main.post {
            if (!shown) return@post
            shown = false
            try {
                view?.closeBell()
                view?.stop()
                wm.removeView(view)
            } catch (_: Throwable) {
            }
        }
    }

    private fun params(): WindowManager.LayoutParams {
        val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
        else @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE
        val size = dp(SIZE_DP)
        val metrics = context.resources.displayMetrics
        return WindowManager.LayoutParams(
            size, size, type,  // the orb alone; holding it opens the silent bell under it (the window grows for it)
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCH_MODAL
                or WindowManager.LayoutParams.FLAG_LAYOUT_IN_SCREEN,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.START
            // Where he last left it; the first time, the right edge a little below the middle.
            x = prefs.getInt(WakeBus.KEY_BUBBLE_X, metrics.widthPixels - size - dp(6f))
            y = prefs.getInt(WakeBus.KEY_BUBBLE_Y, (metrics.heightPixels * 0.58f).toInt())
        }
    }

    /** Drag and tap on the orb: a small move is a tap, a longer one carries it and lets it settle on an edge. Holding
     *  it opens the silent bell under it (his ask, 15 Dec 2026: no bell always on show; hold, then tap the bell). */
    private inner class OrbView(context: Context) : View(context) {
        private val began = SystemClock.uptimeMillis()
        private var running = false
        private val slop = ViewConfiguration.get(context).scaledTouchSlop
        private var downX = 0f
        private var downY = 0f
        private var startX = 0
        private var startY = 0
        private var dragging = false
        private val halo = Paint(Paint.ANTI_ALIAS_FLAG)
        private val picture = Paint(Paint.ANTI_ALIAS_FLAG or Paint.FILTER_BITMAP_FLAG)
        private var glow: Shader? = null
        // The app's logo (12 Dec 2026, his logo): the teal orb with the wave, the same on the home screen, the splash
        // and here.
        private val orb: Bitmap? = try {
            BitmapFactory.decodeResource(resources, R.drawable.jarvis_orb)
        } catch (_: Throwable) {
            null
        }
        private val orbBox = RectF()

        fun start() {
            running = true
            invalidate()
        }

        fun stop() {
            running = false
        }

        override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
            val r = w / 2f
            glow = RadialGradient(r, r, r, intArrayOf(Color.argb(130, 40, 210, 195), Color.argb(0, 40, 210, 195)), null, Shader.TileMode.CLAMP)
        }

        override fun onDraw(canvas: Canvas) {
            val w = width.toFloat()
            val cx = w / 2f
            val clock = SystemClock.uptimeMillis()
            if (clock - silentReadAt > 1000L) {  // read once a second, not every frame
                silentReadAt = clock
                silentCached = WakeBus.silentNow(context)
            }
            val silent = silentCached
            if (bellOpen && height > width) drawBell(canvas, w, silent)
            picture.alpha = if (silent) 140 else 255  // on silent the orb is dimmed, so it shows at a glance
            val t = (SystemClock.uptimeMillis() - began) / 1000f
            // A soft teal glow that breathes behind the orb.
            val pulse = 1f + 0.05f * sin(t * 1.6f)
            halo.shader = glow
            canvas.save()
            canvas.translate(cx, cx)
            canvas.scale(pulse, pulse)
            canvas.drawCircle(0f, 0f, cx, halo)
            canvas.restore()
            val r = cx * 0.78f
            val bmp = orb
            if (bmp != null) {
                orbBox.set(cx - r, cx - r, cx + r, cx + r)
                canvas.drawBitmap(bmp, null, orbBox, picture)
            } else {
                halo.shader = null
                halo.color = Color.rgb(15, 138, 126)
                canvas.drawCircle(cx, cx, r, halo)
            }
            if (running) postInvalidateOnAnimation()
        }

        override fun onTouchEvent(event: MotionEvent): Boolean {
            val p = params ?: return false
            when (event.actionMasked) {
                MotionEvent.ACTION_DOWN -> {
                    downX = event.rawX
                    downY = event.rawY
                    startX = p.x
                    startY = p.y
                    dragging = false
                    held = false
                    main.removeCallbacks(holdCheck)
                    if (event.y <= width) main.postDelayed(holdCheck, HOLD_MS)  // held on the orb: the bell opens
                    return true
                }
                MotionEvent.ACTION_MOVE -> {
                    val dx = event.rawX - downX
                    val dy = event.rawY - downY
                    if (!dragging && !held && (abs(dx) > slop || abs(dy) > slop)) {
                        dragging = true
                        main.removeCallbacks(holdCheck)
                        if (bellOpen) {
                            closeBell()  // carried away: the bell folds first, so the drag starts from the orb's place
                            startY = p.y
                        }
                    }
                    if (dragging) {
                        p.x = (startX + dx).toInt()
                        p.y = (startY + dy).toInt()
                        try {
                            wm.updateViewLayout(this, p)
                        } catch (_: Throwable) {
                        }
                    }
                    return true
                }
                MotionEvent.ACTION_UP, MotionEvent.ACTION_CANCEL -> {
                    main.removeCallbacks(holdCheck)
                    if (!dragging) {
                        if (event.actionMasked == MotionEvent.ACTION_UP && !held) {
                            performClick()
                            when {
                                bellOpen && event.y > width -> toggleSilent()  // the bell, opened by holding
                                bellOpen -> closeBell()                        // a tap on the orb folds it, nothing more
                                else -> onTap()                                // talk to JARVIS
                            }
                        }
                        held = false
                        return true
                    }
                    settle(p)
                    return true
                }
            }
            return false
        }

        override fun performClick(): Boolean {
            super.performClick()
            return true
        }

        private var silentReadAt = 0L
        private var silentCached = false
        private val pill = Paint(Paint.ANTI_ALIAS_FLAG)
        private val bellText = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }
        private val pillBox = RectF()
        private var held = false                 // this touch opened the bell: letting go does nothing more
        var bellOpen = false
            private set
        private var yBeforeBell: Int? = null     // moved up to make room for the bell near the bottom: put back after
        private val holdCheck = Runnable {
            if (!dragging) {
                held = true
                openBell()
            }
        }
        private val foldBell = Runnable { closeBell() }

        /** Held: the window grows to show the bell under the orb (lifted a little when the orb sits at the bottom), with
         *  a short buzz. It folds by itself after a few seconds untouched. */
        private fun openBell() {
            val p = params ?: return
            if (bellOpen) return
            bellOpen = true
            performHapticFeedback(HapticFeedbackConstants.LONG_PRESS)
            val need = dp(SIZE_DP) + dp(BELL_DP + BELL_GAP_DP)
            val maxY = resources.displayMetrics.heightPixels - need - dp(8f)
            yBeforeBell = null
            if (p.y > maxY) {
                yBeforeBell = p.y
                p.y = maxY
            }
            p.height = need
            try {
                wm.updateViewLayout(this, p)
            } catch (_: Throwable) {
            }
            silentReadAt = 0L  // the bell shows the switch as it is right now
            invalidate()
            main.removeCallbacks(foldBell)
            main.postDelayed(foldBell, BELL_OPEN_MS)
        }

        /** The bell folds back: the orb alone again, where it was. */
        fun closeBell() {
            main.removeCallbacks(foldBell)
            if (!bellOpen) return
            bellOpen = false
            val p = params ?: return
            p.height = dp(SIZE_DP)
            yBeforeBell?.let { p.y = it }
            yBeforeBell = null
            if (shown) {
                try {
                    wm.updateViewLayout(this, p)
                } catch (_: Throwable) {
                }
            }
            invalidate()
        }

        /** The silent bell under the orb: 🔔 on a dark pill while JARVIS speaks, 🔕 on amber while it is silent. */
        private fun drawBell(canvas: Canvas, w: Float, silent: Boolean) {
            val top = w + dp(BELL_GAP_DP)
            val pillW = w * 0.78f
            pillBox.set((w - pillW) / 2f, top, (w + pillW) / 2f, top + dp(BELL_DP))
            pill.color = if (silent) Color.argb(235, 214, 120, 32) else Color.argb(185, 18, 32, 38)
            val r = pillBox.height() / 2f
            canvas.drawRoundRect(pillBox, r, r, pill)
            bellText.textSize = pillBox.height() * 0.62f
            val y = pillBox.centerY() - (bellText.descent() + bellText.ascent()) / 2f
            canvas.drawText(if (silent) "🔕" else "🔔", pillBox.centerX(), y, bellText)
        }

        /** The bell was tapped: JARVIS silent until it is tapped again (his choice, 15 Dec 2026), or back on. Takes effect
         *  here at once; the server is told so the app, the pushes and the other phone parts follow. */
        private fun toggleSilent() {
            val on = !WakeBus.silentNow(context)
            WakeBus.silentSetAt = System.currentTimeMillis()
            WakeBus.setSilent(context, "", if (on) "always" else "")
            silentCached = on
            silentReadAt = SystemClock.uptimeMillis()
            invalidate()
            main.removeCallbacks(foldBell)
            main.postDelayed(foldBell, BELL_AFTER_TAP_MS)  // the new state shows for a moment, then the bell folds
            val hindi = prefs.getString(WakeBus.KEY_REPLY_LANG, "") == "hi"
            val line = when {
                on && hindi -> "JARVIS साइलेंट: कोई रिमाइंडर या नोटिफ़िकेशन न बोलेगा, न बजेगा। चालू करने के लिए बटन दबाकर रखिए और घंटी फिर दबाइए।"
                on -> "JARVIS is silent: no reminder or notification will speak or ring. To turn them on, hold the button and tap the bell again."
                hindi -> "JARVIS फिर से बोलेगा: रिमाइंडर और नोटिफ़िकेशन चालू।"
                else -> "JARVIS will speak again: reminders and notifications are on."
            }
            try {
                android.widget.Toast.makeText(context, line, android.widget.Toast.LENGTH_LONG).show()
            } catch (_: Throwable) {
            }
            android.util.Log.i("JarvisWake", "floating button: silent ${if (on) "on" else "off"}")
            Thread {
                val saved = Api.post(context, "/me/prefs/", org.json.JSONObject().put("alertsSilent", if (on) "on" else "off"), 15000)
                if (saved == null) android.util.Log.w("JarvisWake", "floating button: the server was not told (it is set on this phone)")
            }.start()
        }

        /** Let go: the orb slides to the nearest side edge and stays inside the screen; the place is remembered. */
        private fun settle(p: WindowManager.LayoutParams) {
            val metrics = resources.displayMetrics
            val size = width
            val edgeX = if (p.x + size / 2 < metrics.widthPixels / 2) dp(6f) else metrics.widthPixels - size - dp(6f)
            val top = dp(40f)
            val bottom = metrics.heightPixels - height - dp(40f)
            p.x = edgeX
            p.y = p.y.coerceIn(top, bottom)
            try {
                wm.updateViewLayout(this, p)
            } catch (_: Throwable) {
            }
            prefs.edit().putInt(WakeBus.KEY_BUBBLE_X, p.x).putInt(WakeBus.KEY_BUBBLE_Y, p.y).apply()
        }
    }

    companion object {
        private const val SIZE_DP = 58f
        private const val BELL_DP = 30f      // the silent bell's pill under the orb (shown only after holding it)
        private const val BELL_GAP_DP = 4f
        private const val HOLD_MS = 550L               // how long a hold opens the bell
        private const val BELL_OPEN_MS = 5_000L        // the bell folds by itself when it is not tapped
        private const val BELL_AFTER_TAP_MS = 1_500L   // after a tap: long enough to see 🔔 turn 🔕
    }
}
