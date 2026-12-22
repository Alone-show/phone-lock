package io.github.phonelock.android.service

/**
 * Tracks the last launchable foreground app and decides what the boss-key toggle should do.
 * The state is intentionally kept in memory only.
 */
class BossKeyState {
    enum class Decision { GO_HOME, RESUME, NONE }

    data class Action(
        val decision: Decision,
        val packageName: String? = null,
    )

    data class Snapshot(
        val lastAppPackage: String?,
        val atHome: Boolean,
    )

    private var lastAppPackage: String? = null
    private var atHome = false
    private var homeGraceUntil = 0L

    @Synchronized
    fun onForegroundApp(packageName: String, atMillis: Long) {
        // A just-backgrounded app can still emit a late window-state event after Home.
        if (atHome && packageName == lastAppPackage && atMillis < homeGraceUntil) return
        lastAppPackage = packageName
        atHome = false
    }

    @Synchronized
    fun onHome(atMillis: Long) {
        atHome = true
        homeGraceUntil = atMillis + HOME_GRACE_MS
    }

    @Synchronized
    fun nextToggle(): Action = if (atHome) {
        lastAppPackage?.let { Action(Decision.RESUME, it) } ?: Action(Decision.NONE)
    } else {
        Action(Decision.GO_HOME)
    }

    @Synchronized
    fun markHome(atMillis: Long) {
        atHome = true
        homeGraceUntil = atMillis + HOME_GRACE_MS
    }

    @Synchronized
    fun markResumed(atMillis: Long) {
        atHome = false
        homeGraceUntil = 0
    }

    @Synchronized
    fun clearPreviousApp() {
        lastAppPackage = null
    }

    @Synchronized
    fun snapshot(): Snapshot = Snapshot(lastAppPackage, atHome)

    companion object {
        const val HOME_GRACE_MS = 2_500L
    }
}
