package io.github.phonelock.android

import io.github.phonelock.android.service.BossKeyState
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class BossKeyStateTest {
    @Test
    fun goesHomeWhenNotAtHome() {
        val state = BossKeyState()
        assertEquals(BossKeyState.Decision.GO_HOME, state.nextToggle().decision)
    }

    @Test
    fun returnsToLastForegroundAppAfterGoingHome() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.video", 0)
        val goHome = state.nextToggle()
        assertEquals(BossKeyState.Decision.GO_HOME, goHome.decision)

        state.markHome(0)
        val resume = state.nextToggle()
        assertEquals(BossKeyState.Decision.RESUME, resume.decision)
        assertEquals("com.example.video", resume.packageName)
    }

    @Test
    fun homeEventKeepsLastAppForReturn() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.browser", 0)
        state.onHome(0)
        assertEquals("com.example.browser", state.nextToggle().packageName)
    }

    @Test
    fun noPreviousAppAtHome() {
        val state = BossKeyState()
        state.onHome(0)
        assertEquals(BossKeyState.Decision.NONE, state.nextToggle().decision)
    }

    @Test
    fun switchingToAnotherAppUpdatesTarget() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.first", 0)
        state.onHome(3_000)
        state.onForegroundApp("com.example.second", 3_100)
        assertFalse(state.snapshot().atHome)
        state.markHome(3_200)
        assertEquals("com.example.second", state.nextToggle().packageName)
    }

    @Test
    fun resumingClearsHomeStateAndClearingPreviousAppDisablesReturn() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.app", 0)
        state.markHome(3_000)
        state.markResumed(3_100)
        assertFalse(state.snapshot().atHome)
        assertTrue(state.snapshot().lastAppPackage == "com.example.app")

        state.markHome(3_200)
        state.clearPreviousApp()
        assertEquals(BossKeyState.Decision.NONE, state.nextToggle().decision)
    }

    @Test
    fun lateWindowEventFromJustLeftAppIsIgnored() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.video", 1_000)
        state.markHome(2_000)
        state.onForegroundApp("com.example.video", 2_500)

        assertTrue(state.snapshot().atHome)
        assertEquals(BossKeyState.Decision.RESUME, state.nextToggle().decision)
        assertEquals("com.example.video", state.nextToggle().packageName)
    }

    @Test
    fun anotherAppWithinGraceStillLeavesHomeState() {
        val state = BossKeyState()
        state.onForegroundApp("com.example.video", 1_000)
        state.markHome(2_000)
        state.onForegroundApp("com.example.browser", 2_500)

        assertFalse(state.snapshot().atHome)
        assertEquals(BossKeyState.Decision.GO_HOME, state.nextToggle().decision)
        assertEquals("com.example.browser", state.snapshot().lastAppPackage)
    }
}
