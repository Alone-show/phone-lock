package io.github.phonelock.android.admin

import android.app.admin.DevicePolicyManager
import android.app.KeyguardManager
import android.content.ComponentName
import android.content.Context
import io.github.phonelock.android.net.LockDeviceState
import io.github.phonelock.android.service.LockAccessibility
import io.github.phonelock.android.service.LockAccessibilityService

/** Reads the real DevicePolicyManager/KeyguardManager state for a lock request. */
class AndroidDeviceLocker(
    context: Context,
    private val preferAccessibility: () -> Boolean = { false },
) : LockDeviceState {
    private val appContext = context.applicationContext
    private val devicePolicyManager =
        appContext.getSystemService(DevicePolicyManager::class.java)
    private val keyguardManager = appContext.getSystemService(KeyguardManager::class.java)
    private val admin = ComponentName(appContext, LockDeviceAdminReceiver::class.java)

    override fun isAdminActive(): Boolean = devicePolicyManager.isAdminActive(admin)

    override fun isDeviceSecure(): Boolean = keyguardManager.isDeviceSecure

    @Suppress("DEPRECATION")
    override fun lockNow() {
        if (preferAccessibility()) {
            val connected = LockAccessibilityService.isConnected() ||
                LockAccessibility.awaitConnected(appContext)
            if (connected && LockAccessibilityService.lockScreen()) return
        }
        devicePolicyManager.lockNow()
    }
}
