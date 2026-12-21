package io.github.phonelock.android.ui

import android.Manifest
import android.app.KeyguardManager
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Context
import android.content.pm.PackageManager
import android.os.Build
import android.os.PowerManager
import androidx.core.app.NotificationManagerCompat
import androidx.core.content.ContextCompat
import io.github.phonelock.android.admin.LockDeviceAdminReceiver

data class ChecklistState(
    val notificationsReady: Boolean,
    val adminActive: Boolean,
    val deviceSecure: Boolean,
    val batteryUnrestricted: Boolean,
) {
    val allDone: Boolean
        get() = notificationsReady && adminActive && deviceSecure && batteryUnrestricted
}

/** First-run checklist: notification permission, device admin, secure lock screen, battery. */
object Checklist {
    fun read(context: Context): ChecklistState {
        val notificationsReady = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            ContextCompat.checkSelfPermission(
                context,
                Manifest.permission.POST_NOTIFICATIONS,
            ) == PackageManager.PERMISSION_GRANTED
        } else {
            NotificationManagerCompat.from(context).areNotificationsEnabled()
        }

        val adminActive = try {
            val manager = context.getSystemService(DevicePolicyManager::class.java)
            val admin = ComponentName(context, LockDeviceAdminReceiver::class.java)
            manager?.isAdminActive(admin) == true
        } catch (exc: Exception) {
            false
        }

        val deviceSecure = try {
            val keyguard = context.getSystemService(KeyguardManager::class.java)
            keyguard?.isDeviceSecure == true
        } catch (exc: Exception) {
            false
        }

        val batteryUnrestricted = try {
            val power = context.getSystemService(PowerManager::class.java)
            power?.isIgnoringBatteryOptimizations(context.packageName) == true
        } catch (exc: Exception) {
            false
        }

        return ChecklistState(notificationsReady, adminActive, deviceSecure, batteryUnrestricted)
    }
}
