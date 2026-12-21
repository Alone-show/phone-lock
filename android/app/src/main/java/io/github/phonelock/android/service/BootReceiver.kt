package io.github.phonelock.android.service

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import androidx.core.content.ContextCompat
import io.github.phonelock.android.controller.AppController

/**
 * Best-effort restore after reboot. Starting a foreground service from the background can be
 * restricted by the OS; any failure is deliberately ignored and never crashes the receiver.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != Intent.ACTION_BOOT_COMPLETED &&
            intent.action != Intent.ACTION_MY_PACKAGE_REPLACED &&
            intent.action != Intent.ACTION_USER_UNLOCKED
        ) {
            return
        }
        try {
            val prefs = context.getSharedPreferences(AppController.PREFS_NAME, Context.MODE_PRIVATE)
            if (!prefs.getBoolean(AppController.KEY_SERVICE_ENABLED, false)) return
            ContextCompat.startForegroundService(
                context,
                Intent(context, LockForegroundService::class.java),
            )
        } catch (exc: Throwable) {
            // Boot-time foreground-service restrictions are outside our control.
            Log.w("PhoneLock", "Could not restore lock service after ${intent.action}", exc)
        }
    }
}
