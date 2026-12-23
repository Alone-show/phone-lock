package io.github.phonelock.android

import io.github.phonelock.android.adb.AdbBossManager
import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.FrameException
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.data.PairedPeer
import io.github.phonelock.android.net.CommandDeviceState
import io.github.phonelock.android.net.CommandRequestHandler
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Test
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket

class CommandRequestHandlerTest {
    private val pcId = "pc-command-test"
    private val phoneId = "phone-command-test"
    private val key = ByteArray(32) { it.toByte() }
    private val record = PairedPeer(pcId, "测试电脑", Protocol.KIND_PC, Base64Codec.encode(key))
    private val script = "# 测试\nam start -n com.example.app/.MainActivity\n"

    private class FakeDevice(
        var enabled: Boolean = true,
        var result: AdbBossManager.ShellResult = AdbBossManager.ShellResult(
            AdbBossManager.ShellStatus.COMPLETED,
            0,
        ),
    ) : CommandDeviceState {
        var calls = 0
        var lastScript: String? = null
        override fun commandsEnabled(): Boolean = enabled
        override fun runScript(script: String): AdbBossManager.ShellResult {
            calls++
            lastScript = script
            return result
        }
    }

    private fun runCase(
        device: FakeDevice,
        tamperCommit: Boolean = false,
    ): JSONObject? = runBlocking {
        val server = ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))
        val handler = CommandRequestHandler(
            ownDeviceId = phoneId,
            findPairedPc = { id -> if (id == pcId) record else null },
            deviceState = device,
        )
        val serverJob = launch(Dispatchers.IO) {
            try {
                server.accept().use { socket ->
                    socket.soTimeout = 5_000
                    handler.handle(socket, FrameCodec.readFrom(socket.getInputStream()))
                }
            } catch (_: Exception) {
                // The client assertion reports the failure.
            }
        }
        val requestId = ByteArray(16) { (0x40 + it).toByte() }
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
                        .put("type", "command_begin")
                        .put("pc_id", pcId)
                        .put("phone_id", phoneId)
                        .put("request_id", Base64Codec.encode(requestId))
                        .put("script", Base64Codec.encode(script.toByteArray(Charsets.UTF_8))),
                )
                val challenge = FrameCodec.readFrom(input)
                val nonce = Base64Codec.decode(challenge.getString("nonce"), "nonce")
                val hash = Crypto.sha256(script.toByteArray(Charsets.UTF_8))
                val tag = Crypto.commandTag(key, pcId, phoneId, requestId, nonce, hash).also {
                    if (tamperCommit) it[0] = (it[0].toInt() xor 0xFF).toByte()
                }
                FrameCodec.writeTo(
                    output,
                    JSONObject()
                        .put("v", 1)
                        .put("type", "command_commit")
                        .put("request_id", Base64Codec.encode(requestId))
                        .put("tag", Base64Codec.encode(tag)),
                )
                if (tamperCommit) {
                    assertThrows(FrameException::class.java) { FrameCodec.readFrom(input) }
                } else {
                    val message = FrameCodec.readFrom(input)
                    assertEquals("command_result", message.getString("type"))
                    val status = message.getString("status")
                    val exitCode = message.getInt("exit_code")
                    assertEquals(
                        Base64Codec.encode(
                            Crypto.commandResultTag(
                                key, pcId, phoneId, requestId, nonce, hash, status, exitCode
                            )
                        ),
                        message.getString("tag"),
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
    fun enabledScriptRunsOnceAndSuccessIsSigned() {
        val device = FakeDevice()
        val result = runCase(device)!!
        assertEquals(1, device.calls)
        assertEquals(script, device.lastScript)
        assertEquals(Protocol.COMMAND_OK, result.getString("status"))
        assertEquals(0, result.getInt("exit_code"))
    }

    @Test
    fun disabledPhoneNeverExecutesScript() {
        val device = FakeDevice(enabled = false)
        val result = runCase(device)!!
        assertEquals(0, device.calls)
        assertEquals(Protocol.COMMAND_DISABLED, result.getString("status"))
        assertEquals(-1, result.getInt("exit_code"))
    }

    @Test
    fun nonzeroExitAndAdbUnavailableBecomeSignedStatuses() {
        val failed = runCase(
            FakeDevice(
                result = AdbBossManager.ShellResult(
                    AdbBossManager.ShellStatus.COMPLETED,
                    42,
                )
            )
        )!!
        assertEquals(Protocol.COMMAND_FAILED, failed.getString("status"))
        assertEquals(42, failed.getInt("exit_code"))

        val adb = runCase(
            FakeDevice(
                result = AdbBossManager.ShellResult(AdbBossManager.ShellStatus.ADB_REQUIRED)
            )
        )!!
        assertEquals(Protocol.COMMAND_ADB_REQUIRED, adb.getString("status"))
        assertEquals(-1, adb.getInt("exit_code"))
    }

    @Test
    fun tamperedCommitNeverExecutesOrReturnsResult() {
        val device = FakeDevice()
        assertNull(runCase(device, tamperCommit = true))
        assertEquals(0, device.calls)
    }
}
