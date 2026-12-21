package io.github.phonelock.android

import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.FrameException
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.net.LockDeviceState
import io.github.phonelock.android.net.LockRequestHandler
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

/** Loopback tests for the phone-side lock transaction, including signed results. */
class LockRequestHandlerTest {
    private val pcId = "pc-lock-test"
    private val phoneId = "phone-lock-test"
    private val key = ByteArray(32) { it.toByte() }
    private val record = PairedPeer(pcId, "测试电脑", Protocol.KIND_PC, Base64Codec.encode(key))

    private class FakeDevice(
        var adminActive: Boolean,
        var secure: Boolean,
        var failLock: Boolean = false,
    ) : LockDeviceState {
        var lockCalls = 0

        override fun isAdminActive(): Boolean = adminActive
        override fun isDeviceSecure(): Boolean = secure
        override fun lockNow() {
            lockCalls++
            if (failLock) throw SecurityException("denied by test")
        }
    }

    private fun runCase(device: FakeDevice, tamperCommit: Boolean = false): JSONObject? = runBlocking {
        val server = ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))
        val handler = LockRequestHandler(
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
        val requestId = ByteArray(16) { (0x10 + it).toByte() }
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
                        .put("type", "lock_begin")
                        .put("pc_id", pcId)
                        .put("phone_id", phoneId)
                        .put("request_id", Base64Codec.encode(requestId)),
                )
                val challenge = FrameCodec.readFrom(input)
                assertEquals("lock_challenge", challenge.getString("type"))
                assertArrayEquals(requestId, Base64Codec.decode(challenge.getString("request_id"), "request_id"))
                val nonce = Base64Codec.decode(challenge.getString("nonce"), "nonce")
                assertEquals(Protocol.NONCE_BYTES, nonce.size)

                val tag = Crypto.lockTag(key, pcId, phoneId, requestId, nonce).also {
                    if (tamperCommit) it[0] = (it[0].toInt() xor 0xFF).toByte()
                }
                FrameCodec.writeTo(
                    output,
                    JSONObject()
                        .put("v", 1)
                        .put("type", "lock_commit")
                        .put("request_id", Base64Codec.encode(requestId))
                        .put("tag", Base64Codec.encode(tag)),
                )

                if (tamperCommit) {
                    // No lock, no signed result: the phone simply closes the connection.
                    assertThrows(FrameException::class.java) { FrameCodec.readFrom(input) }
                } else {
                    val message = FrameCodec.readFrom(input)
                    assertEquals("lock_result", message.getString("type"))
                    assertEquals(Base64Codec.encode(requestId), message.getString("request_id"))
                    val status = message.getString("status")
                    assertArrayEquals(
                        Crypto.resultTag(key, pcId, phoneId, requestId, nonce, status),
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
    fun lockedStatusIsSignedAndCallsLockNowOnce() {
        val device = FakeDevice(adminActive = true, secure = true)
        val result = runCase(device)
        assertEquals("locked", result!!.getString("status"))
        assertEquals(1, device.lockCalls)
    }

    @Test
    fun missingAdminIsSignedAdminRequiredAndNeverLocks() {
        val device = FakeDevice(adminActive = false, secure = true)
        assertEquals("admin_required", runCase(device)!!.getString("status"))
        assertEquals(0, device.lockCalls)
    }

    @Test
    fun missingSecureLockIsSignedInsecureLockAndNeverLocks() {
        val device = FakeDevice(adminActive = true, secure = false)
        assertEquals("insecure_lock", runCase(device)!!.getString("status"))
        assertEquals(0, device.lockCalls)
    }

    @Test
    fun lockNowExceptionBecomesSignedSystemDenied() {
        val device = FakeDevice(adminActive = true, secure = true, failLock = true)
        assertEquals("system_denied", runCase(device)!!.getString("status"))
        assertEquals(1, device.lockCalls)
    }

    @Test
    fun badMacClosesWithoutLockingOrSignedResult() {
        val device = FakeDevice(adminActive = true, secure = true)
        val result = runCase(device, tamperCommit = true)
        assertNull(result)
        assertEquals(0, device.lockCalls)
    }
}
