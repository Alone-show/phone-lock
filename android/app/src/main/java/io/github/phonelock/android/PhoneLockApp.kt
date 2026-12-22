package io.github.phonelock.android

import android.app.Application
import io.github.phonelock.android.adb.AdbBossManager
import io.github.phonelock.android.controller.AppController

class PhoneLockApp : Application() {
    lateinit var controller: AppController
        private set

    override fun onCreate() {
        super.onCreate()
        AdbBossManager.init(this)
        controller = AppController(this)
    }
}
