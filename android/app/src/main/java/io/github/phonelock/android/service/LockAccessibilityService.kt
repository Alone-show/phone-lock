package io.github.phonelock.android.service

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.provider.Settings
import android.view.WindowManager
import android.view.accessibility.AccessibilityManager
import android.view.accessibility.AccessibilityEvent
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Optional lock path that simulates the power button with GLOBAL_ACTION_LOCK_SCREEN.
 * It never reads window content; the service is only used to request a screen lock.
 */
class LockAccessibilityService : AccessibilityService() {
    override fun onServiceConnected() {
        instance = this
        LockAccessibility.refresh(applicationContext)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Intentionally empty: no screen content or user input is inspected.
    }

    override fun onInterrupt() = Unit

    override fun onUnbind(intent: Intent?): Boolean {
        if (instance === this) instance = null
        LockAccessibility.refresh(applicationContext)
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        if (instance === this) instance = null
        LockAccessibility.refresh(applicationContext)
        super.onDestroy()
    }

    private fun performLock(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.P) return false
        return try {
            performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN)
        } catch (exc: Exception) {
            false
        }
    }

    private fun performSwipeUp(): Boolean {
        val bounds = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            getSystemService(WindowManager::class.java).currentWindowMetrics.bounds
        } else {
            val metrics = resources.displayMetrics
            Rect(0, 0, metrics.widthPixels, metrics.heightPixels)
        }
        val width = bounds.width().toFloat()
        val height = bounds.height().toFloat()
        if (width <= 0f || height <= 0f) return false

        val centerX = bounds.centerX().toFloat()
        val startY = bounds.top + height * 0.78f
        val endY = bounds.top + height * 0.22f
        val path = Path().apply {
            moveTo(centerX, startY)
            lineTo(centerX, endY)
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, 260)
        val gesture = GestureDescription.Builder().addStroke(stroke).build()
        val latch = CountDownLatch(1)
        val completed = AtomicBoolean(false)
        val callback = object : GestureResultCallback() {
            override fun onCompleted(gestureDescription: GestureDescription?) {
                completed.set(true)
                latch.countDown()
            }

            override fun onCancelled(gestureDescription: GestureDescription?) {
                latch.countDown()
            }
        }
        val dispatched = try {
            dispatchGesture(gesture, callback, null)
        } catch (exc: Exception) {
            false
        }
        if (!dispatched) return false
        latch.await(1_500, TimeUnit.MILLISECONDS)
        return completed.get()
    }

    companion object {
        @Volatile
        private var instance: LockAccessibilityService? = null

        fun isConnected(): Boolean = instance != null

        /** Returns false when the optional accessibility path is unavailable. */
        fun lockScreen(): Boolean = instance?.performLock() == true

        /** Swipe from lower to upper screen, matching the next-video gesture in short-video apps. */
        fun swipeUp(): Boolean = instance?.performSwipeUp() == true
    }
}

/** Read-only helpers for the optional fingerprint-friendly lock mode. */
object LockAccessibility {
    data class State(val enabled: Boolean, val connected: Boolean)

    private val _state = MutableStateFlow(State(false, false))
    val state: StateFlow<State> = _state.asStateFlow()

    fun refresh(context: Context) {
        _state.value = State(
            enabled = isEnabled(context),
            connected = LockAccessibilityService.isConnected(),
        )
    }

    fun awaitConnected(context: Context, timeoutMs: Long = 1_500): Boolean {
        if (LockAccessibilityService.isConnected()) return true
        if (!isEnabled(context)) return false
        val deadline = System.nanoTime() + timeoutMs * 1_000_000L
        while (System.nanoTime() < deadline) {
            if (LockAccessibilityService.isConnected()) return true
            try {
                Thread.sleep(50)
            } catch (exc: InterruptedException) {
                Thread.currentThread().interrupt()
                return LockAccessibilityService.isConnected()
            }
        }
        return LockAccessibilityService.isConnected()
    }

    fun isEnabled(context: Context): Boolean {
        val expected = ComponentName(context, LockAccessibilityService::class.java)
        val enabledServices = try {
            Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            )
        } catch (exc: Exception) {
            null
        }
        val enabledInSettings = enabledServices?.split(':')?.any { value ->
            ComponentName.unflattenFromString(value) == expected
        } == true
        if (enabledInSettings) return true
        return try {
            val manager = context.getSystemService(AccessibilityManager::class.java) ?: return false
            manager.getEnabledAccessibilityServiceList(AccessibilityServiceInfo.FEEDBACK_ALL_MASK)
                .any { info ->
                    val serviceInfo = info.resolveInfo?.serviceInfo
                    serviceInfo?.packageName == expected.packageName &&
                        serviceInfo.name == expected.className
                }
        } catch (exc: Exception) {
            false
        }
    }
}
