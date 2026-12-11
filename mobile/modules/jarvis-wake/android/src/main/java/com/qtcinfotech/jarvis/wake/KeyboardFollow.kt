package com.qtcinfotech.jarvis.wake

import android.app.Activity
import android.view.WindowManager
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsAnimationCompat
import androidx.core.view.WindowInsetsCompat

/**
 * The chat's type box rides up WITH the keyboard (11 Dec 2026, his report: "when clicking the input box the keyboard
 * opens and the box is too far away from it, then it is correct once typing starts").
 *
 * The app's window is "adjustPan": Android slides the whole window up to keep the focused box in view, and on his
 * phone (edge-to-edge, three-button bar) it slid too far until the first letter made it look again. While the chat is
 * open this turns the slide off (adjust nothing) and tells the app, at the moment the keyboard STARTS to move, how
 * high it will end up (above the navigation bar, in dp — the same number React Native's keyboard events carry) and
 * how long the move takes, so the app moves the box in step, once. Switched off again when the chat closes, so every
 * other screen keeps Android's own slide.
 */
object KeyboardFollow {
    private var savedMode: Int? = null
    private var active = false

    fun set(activity: Activity?, on: Boolean, emit: (height: Double, duration: Long) -> Unit) {
        val a = activity ?: return
        a.runOnUiThread {
            val window = a.window ?: return@runOnUiThread
            val decor = window.decorView
            if (on && !active) {
                active = true
                val mode = window.attributes.softInputMode
                savedMode = mode
                val adjustMask = WindowManager.LayoutParams.SOFT_INPUT_MASK_ADJUST
                window.setSoftInputMode((mode and adjustMask.inv()) or WindowManager.LayoutParams.SOFT_INPUT_ADJUST_NOTHING)
                val density = a.resources.displayMetrics.density
                ViewCompat.setWindowInsetsAnimationCallback(
                    decor,
                    object : WindowInsetsAnimationCompat.Callback(DISPATCH_MODE_CONTINUE_ON_SUBTREE) {
                        override fun onStart(
                            animation: WindowInsetsAnimationCompat,
                            bounds: WindowInsetsAnimationCompat.BoundsCompat,
                        ): WindowInsetsAnimationCompat.BoundsCompat {
                            if (animation.typeMask and WindowInsetsCompat.Type.ime() != 0) {
                                // By onStart the window already holds the END state of the move.
                                val insets = ViewCompat.getRootWindowInsets(decor)
                                val shown = insets?.isVisible(WindowInsetsCompat.Type.ime()) == true
                                val ime = insets?.getInsets(WindowInsetsCompat.Type.ime())?.bottom ?: 0
                                val bars = insets?.getInsets(WindowInsetsCompat.Type.systemBars())?.bottom ?: 0
                                val px = if (shown) (ime - bars).coerceAtLeast(0) else 0
                                try {
                                    emit(px / density.toDouble(), animation.durationMillis)
                                } catch (_: Throwable) {
                                }
                            }
                            return bounds
                        }

                        override fun onProgress(
                            insets: WindowInsetsCompat,
                            runningAnimations: MutableList<WindowInsetsAnimationCompat>,
                        ): WindowInsetsCompat = insets
                    },
                )
            } else if (!on && active) {
                active = false
                ViewCompat.setWindowInsetsAnimationCallback(decor, null)
                savedMode?.let { window.setSoftInputMode(it) }
                savedMode = null
            }
        }
    }
}
