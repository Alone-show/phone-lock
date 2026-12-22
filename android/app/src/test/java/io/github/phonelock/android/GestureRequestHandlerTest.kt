package io.github.phonelock.android

import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.FrameException
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.net.GestureDeviceState
import io.github.phonelock.android.net.GestureRequestHandler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket

/** Loopback tests for the phone-side gesture transaction and signed results. */
class GestureRequestHandlerTest {
    private val pcId = "pc-gesture-test"
    private val phoneId = "phone-gesture-test"
    private val key = ByteArray(32) { it.toByte() }
    private val record = PairedPeer(pcId, "测试电脑", Protocol.KIND_PC, Base64Codec.encode(key))
    private val gesture = Protocol.GESTURE_SWIPE_UP

    private class FakeDevice(
        var accessibilityConnected: Boolean,
        var swipeResult: Boolean = true,
        var bossStatus: String = Protocol.STATUS_WENT_HOME,
    ) : GestureDeviceState {
        var swipeCalls = 0
        var bossCalls = 0
        var awaitCalls = 0
        var awaitResult: Boolean? = null

        override fun isAccessibilityConnected(): Boolean = accessibilityConnected
        override fun awaitAccessibilityConnected(timeoutMs: Long): Boolean {
            awaitCalls++
            return awaitResult ?: accessibilityConnected
        }
        override fun swipeUp(): Boolean {
            swipeCalls++
            return swipeResult
        }
        override fun bossToggle(): String {
            bossCalls++
            return bossStatus
        }
    }

    private fun runCase(
        device: FakeDevice,
        tamperCommit: Boolean = false,
        action: String = gesture,
    ): JSONObject? = runBlocking {
        val server = ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))
        val handler = GestureRequestHandler(
            ownDeviceId = phoneId,
            findPairedPc = { id -> if (id == pcId) record else null },
            deviceState = device,
        )
        val serverJob = launch(Dispatchers.IO) {
            try {
                server.accept().use { socket ->
                    socket.soTimeout = 5_000
                    val first = FrameCodec.readFrom(socket.getInputStream())
                    handler.handle(socket, first)
                }
            } catch (_: Exception) {
                // The client assertion reports the failure.
            }
        }
        val requestId = ByteArray(16) { (0x30 + it).toByte() }
        var result: JSONObject? = null
        try {
            Socket("127.0.0.1", server.localPort).use { client ->
                client.soTimeout = 5_000
                val output = client.getOutputStream()
                val input = client.getInputStream()
                FrameCodec.writeTo(
                    output,
                    JSONObject()
                        .put("v", 1)
                        .put("type", "gesture_begin")
                        .put("pc_id", pcId)
                        .put("phone_id", phoneId)
                        .put("request_id", Base64Codec.encode(requestId))
                        .put("gesture", action),
                )
                val challenge = FrameCodec.readFrom(input)
                assertEquals("gesture_challenge", challenge.getString("type"))
                assertArrayEquals(requestId, Base64Codec.decode(challenge.getString("request_id"), "request_id"))
                val nonce = Base64Codec.decode(challenge.getString("nonce"), "nonce")
                assertEquals(Protocol.NONCE_BYTES, nonce.size)

                val tag = Crypto.gestureTag(key, pcId, phoneId, requestId, nonce, action).also {
                    if (tamperCommit) it[0] = (it[0].toInt() xor 0xFF).toByte()
                }
                FrameCodec.writeTo(
                    output,
                    JSONObject()
                        .put("v", 1)
                        .put("type", "gesture_commit")
                        .put("request_id", Base64Codec.encode(requestId))
                        .put("tag", Base64Codec.encode(tag)),
                )

                if (tamperCommit) {
                    assertThrows(FrameException::class.java) { FrameCodec.readFrom(input) }
                } else {
                    val message = FrameCodec.readFrom(input)
                    assertEquals("gesture_result", message.getString("type"))
                    assertEquals(Base64Codec.encode(requestId), message.getString("request_id"))
                    assertEquals(action, message.getString("gesture"))
                    val status = message.getString("status")
                    assertArrayEquals(
                        Crypto.gestureResultTag(key, pcId, phoneId, requestId, nonce, action, status),
                        Base64Codec.decode(message.getString("tag"), "tag"),
                    )
                    result = message
                }
            }
        } finally {
            server.close()
            serverJob.join()
        }
        result
    }

    @Test
    fun swipedStatusIsSignedAndCallsSwipeOnce() {
        val device = FakeDevice(accessibilityConnected = true)
        val result = runCase(device)
        assertEquals(Protocol.STATUS_SWIPED, result!!.getString("status"))
        assertEquals(1, device.swipeCalls)
    }

    @Test
    fun missingAccessibilityIsSignedAccessibilityRequiredAndNeverSwipes() {
        val device = FakeDevice(accessibilityConnected = false)
        assertEquals(Protocol.STATUS_ACCESSIBILITY_REQUIRED, runCase(device)!!.getString("status"))
        assertEquals(0, device.swipeCalls)
    }

    @Test
    fun waitsForAccessibilityThenSwipes() {
        val device = FakeDevice(accessibilityConnected = false)
        device.awaitResult = true
        val result = runCase(device)
        assertEquals(Protocol.STATUS_SWIPED, result!!.getString("status"))
        assertEquals(1, device.awaitCalls)
        assertEquals(1, device.swipeCalls)
    }

    @Test
    fun failedSwipeIsSignedGestureFailed() {
        val device = FakeDevice(accessibilityConnected = true, swipeResult = false)
        assertEquals(Protocol.STATUS_GESTURE_FAILED, runCase(device)!!.getString("status"))
        assertEquals(1, device.swipeCalls)
    }

    @Test
    fun badMacClosesWithoutSwipingOrSignedResult() {
        val device = FakeDevice(accessibilityConnected = true)
        val result = runCase(device, tamperCommit = true)
        assertNull(result)
        assertEquals(0, device.swipeCalls)
    }

    @Test
    fun bossToggleWentHomeIsSigned() {
        val device = FakeDevice(accessibilityConnected = true, bossStatus = Protocol.STATUS_WENT_HOME)
        val result = runCase(device, action = Protocol.ACTION_BOSS_TOGGLE)
        assertEquals(Protocol.STATUS_WENT_HOME, result!!.getString("status"))
        assertEquals(1, device.bossCalls)
        assertEquals(0, device.swipeCalls)
    }

    @Test
    fun bossToggleResumedIsSigned() {
        val device = FakeDevice(accessibilityConnected = true, bossStatus = Protocol.STATUS_RESUMED)
        val result = runCase(device, action = Protocol.ACTION_BOSS_TOGGLE)
        assertEquals(Protocol.STATUS_RESUMED, result!!.getString("status"))
        assertEquals(1, device.bossCalls)
    }

    @Test
    fun bossToggleWithoutPreviousAppIsSigned() {
        val device = FakeDevice(
            accessibilityConnected = true,
            bossStatus = Protocol.STATUS_NO_PREVIOUS_APP,
        )
        val result = runCase(device, action = Protocol.ACTION_BOSS_TOGGLE)
        assertEquals(Protocol.STATUS_NO_PREVIOUS_APP, result!!.getString("status"))
        assertEquals(1, device.bossCalls)
    }

    @Test
    fun bossToggleRequiresAccessibility() {
        val device = FakeDevice(accessibilityConnected = false)
        val result = runCase(device, action = Protocol.ACTION_BOSS_TOGGLE)
        assertEquals(Protocol.STATUS_ACCESSIBILITY_REQUIRED, result!!.getString("status"))
        assertEquals(0, device.bossCalls)
    }
}
