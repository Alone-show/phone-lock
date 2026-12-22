package io.github.phonelock.android.service

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.graphics.Path
import android.graphics.Rect
import android.os.Build
import android.os.SystemClock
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
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.adb.AdbBossManager

/**
 * Optional accessibility actions: lock, swipe, and the boss-key home/return toggle.
 * It never reads window content.
 */
class LockAccessibilityService : AccessibilityService() {
    private val bossState = BossKeyState()
    @Volatile
    private var homePackages: Set<String> = emptySet()
    private var homePackagesLoaded = false
    private val launchableCache = mutableMapOf<String, Boolean>()

    override fun onServiceConnected() {
        instance = this
        loadHomePackages()
        LockAccessibility.refresh(applicationContext)
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        if (event?.eventType != AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED) return
        val pkg = event.packageName?.toString() ?: return
        if (pkg == packageName || pkg == SYSTEM_UI_PACKAGE) return
        if (!homePackagesLoaded) loadHomePackages()
        if (pkg in homePackages) {
            bossState.onHome(event.eventTime)
            return
        }
        val launchable = launchableCache.getOrPut(pkg) {
            packageManager.getLaunchIntentForPackage(pkg) != null
        }
        if (launchable) bossState.onForegroundApp(pkg, event.eventTime)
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
        val bounds = currentWindowBounds() ?: return false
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
        return dispatchGestureAndWait(gesture)
    }

    private fun currentWindowBounds(): Rect? {
        val bounds = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            getSystemService(WindowManager::class.java).currentWindowMetrics.bounds
        } else {
            val metrics = resources.displayMetrics
            Rect(0, 0, metrics.widthPixels, metrics.heightPixels)
        }
        return bounds.takeIf { it.width() > 0 && it.height() > 0 }
    }

    private fun dispatchGestureAndWait(gesture: GestureDescription, timeoutMs: Long = 1_500): Boolean {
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
        latch.await(timeoutMs, TimeUnit.MILLISECONDS)
        return completed.get()
    }

    private fun resumeFromRecents(): Boolean {
        if (!performGlobalAction(GLOBAL_ACTION_RECENTS)) return false
        // Let the recents animation settle, then tap the most recent card at the screen center.
        SystemClock.sleep(450)
        val bounds = currentWindowBounds() ?: return false
        val x = bounds.exactCenterX()
        val y = bounds.top + bounds.height() * 0.48f
        val path = Path().apply {
            moveTo(x, y)
            lineTo(x, y)
        }
        val stroke = GestureDescription.StrokeDescription(path, 0, 80)
        val gesture = GestureDescription.Builder().addStroke(stroke).build()
        return dispatchGestureAndWait(gesture)
    }

    private fun loadHomePackages() {
        val homeIntent = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME)
        val infos = try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
                packageManager.queryIntentActivities(
                    homeIntent,
                    PackageManager.ResolveInfoFlags.of(PackageManager.MATCH_ALL.toLong()),
                )
            } else {
                @Suppress("DEPRECATION")
                packageManager.queryIntentActivities(homeIntent, PackageManager.MATCH_ALL)
            }
        } catch (exc: Exception) {
            emptyList()
        }
        val packages = infos.map { it.activityInfo.packageName }.toMutableSet()
        val defaultHome = packageManager.resolveActivity(homeIntent, PackageManager.MATCH_DEFAULT_ONLY)
        defaultHome?.activityInfo?.packageName?.let { packages.add(it) }
        homePackages = packages
        homePackagesLoaded = true
    }

    fun bossToggle(): String {
        val action = bossState.nextToggle()
        return when (action.decision) {
            BossKeyState.Decision.GO_HOME -> {
                if (performGlobalAction(GLOBAL_ACTION_HOME)) {
                    bossState.markHome(SystemClock.uptimeMillis())
                    Protocol.STATUS_WENT_HOME
                } else {
                    Protocol.STATUS_ACTION_FAILED
                }
            }
            BossKeyState.Decision.RESUME -> {
                val pkg = action.packageName ?: return Protocol.STATUS_NO_PREVIOUS_APP
                if (AdbBossManager.startPackage(pkg)) {
                    bossState.markResumed(SystemClock.uptimeMillis())
                    Protocol.STATUS_RESUMED
                } else if (resumeFromRecents()) {
                    bossState.markResumed(SystemClock.uptimeMillis())
                    Protocol.STATUS_RESUMED
                } else {
                    Protocol.STATUS_LAUNCH_FAILED
                }
            }
            BossKeyState.Decision.NONE -> Protocol.STATUS_NO_PREVIOUS_APP
        }
    }

    companion object {
        private const val SYSTEM_UI_PACKAGE = "com.android.systemui"

        @Volatile
        private var instance: LockAccessibilityService? = null

        fun isConnected(): Boolean = instance != null

        /** Returns false when the optional accessibility path is unavailable. */
        fun lockScreen(): Boolean = instance?.performLock() == true

        /** Swipe from lower to upper screen, matching the next-video gesture in short-video apps. */
        fun swipeUp(): Boolean = instance?.performSwipeUp() == true

        /** Boss key: go home when in an app, or return to the last launchable app when at home. */
        fun bossToggle(): String = instance?.bossToggle() ?: Protocol.STATUS_ACCESSIBILITY_REQUIRED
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
