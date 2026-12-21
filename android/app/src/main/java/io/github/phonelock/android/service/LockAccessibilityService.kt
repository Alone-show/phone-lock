package io.github.phonelock.android.service

import android.accessibilityservice.AccessibilityService
import android.content.ComponentName
import android.content.Context
import android.os.Build
import android.provider.Settings
import android.view.accessibility.AccessibilityEvent

/**
 * Optional lock path that simulates the power button with GLOBAL_ACTION_LOCK_SCREEN.
 * It never reads window content; the service is only used to request a screen lock.
 */
class LockAccessibilityService : AccessibilityService() {
    override fun onServiceConnected() {
        instance = this
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        // Intentionally empty: no screen content or user input is inspected.
    }

    override fun onInterrupt() = Unit

    override fun onDestroy() {
        if (instance === this) instance = null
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

    companion object {
        @Volatile
        private var instance: LockAccessibilityService? = null

        fun isConnected(): Boolean = instance != null

        /** Returns false when the optional accessibility path is unavailable. */
        fun lockScreen(): Boolean = instance?.performLock() == true
    }
}

/** Read-only helpers for the optional fingerprint-friendly lock mode. */
object LockAccessibility {
    data class State(val enabled: Boolean, val connected: Boolean)

    fun state(context: Context): State = State(
        enabled = isEnabled(context),
        connected = LockAccessibilityService.isConnected(),
    )

    fun isEnabled(context: Context): Boolean {
        val expected = ComponentName(context, LockAccessibilityService::class.java)
        val enabledServices = try {
            Settings.Secure.getString(
                context.contentResolver,
                Settings.Secure.ENABLED_ACCESSIBILITY_SERVICES,
            )
        } catch (exc: Exception) {
            null
        } ?: return false
        return enabledServices.split(':').any { value ->
            ComponentName.unflattenFromString(value) == expected
        }
    }
}
