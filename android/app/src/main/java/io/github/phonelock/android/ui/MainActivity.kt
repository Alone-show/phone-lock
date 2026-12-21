package io.github.phonelock.android.ui

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.core.content.ContextCompat
import io.github.phonelock.android.PhoneLockApp
import io.github.phonelock.android.controller.AppController
import io.github.phonelock.android.service.LockForegroundService

class MainActivity : ComponentActivity() {
    private val controller: AppController
        get() = (application as PhoneLockApp).controller

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent {
            PhoneLockTheme {
                PhoneLockScreen(controller = controller)
            }
        }
    }

    override fun onStart() {
        super.onStart()
        controller.setAppVisible(true)
        // Restore a service the user previously enabled (rotation or activity recreation).
        if (controller.serviceDesired && !controller.serviceRunning.value) {
            try {
                ContextCompat.startForegroundService(
                    this,
                    Intent(this, LockForegroundService::class.java),
                )
            } catch (exc: Exception) {
                controller.reportServiceFailure("无法启动锁屏服务，请稍后重试")
            }
        }
    }

    override fun onStop() {
        // A configuration change recreates the activity but the app is still in front of the user;
        // do not cancel a pairing dialog in that case.
        if (!isChangingConfigurations) {
            controller.setAppVisible(false)
        }
        super.onStop()
    }
}
