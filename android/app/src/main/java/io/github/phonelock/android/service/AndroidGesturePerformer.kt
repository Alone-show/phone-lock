package io.github.phonelock.android.service

import io.github.phonelock.android.net.GestureDeviceState

/** Bridges authenticated gesture requests to the optional accessibility service. */
class AndroidGesturePerformer : GestureDeviceState {
    override fun isAccessibilityConnected(): Boolean = LockAccessibilityService.isConnected()

    override fun swipeUp(): Boolean = LockAccessibilityService.swipeUp()
}
