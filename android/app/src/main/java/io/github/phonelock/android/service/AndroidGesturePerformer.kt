package io.github.phonelock.android.service

import android.content.Context
import io.github.phonelock.android.net.GestureDeviceState

/** Bridges authenticated gesture requests to the optional accessibility service. */
class AndroidGesturePerformer(
    private val context: Context,
) : GestureDeviceState {
    override fun isAccessibilityConnected(): Boolean = LockAccessibilityService.isConnected()

    override fun awaitAccessibilityConnected(timeoutMs: Long): Boolean =
        LockAccessibility.awaitConnected(context, timeoutMs)

    override fun swipeUp(): Boolean = LockAccessibilityService.swipeUp()

    override fun bossToggle(): String = LockAccessibilityService.bossToggle()
}
