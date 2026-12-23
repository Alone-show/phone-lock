package io.github.phonelock.android.net

import io.github.phonelock.android.adb.AdbBossManager
import io.github.phonelock.android.core.CommandProtocol
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameClosedException
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.Protocol
import org.json.JSONObject
import java.io.IOException
import java.net.Socket
import java.net.SocketTimeoutException

/** Gate and executor for authenticated custom shell scripts. */
interface CommandDeviceState {
    fun commandsEnabled(): Boolean
    fun runScript(script: String): AdbBossManager.ShellResult
}

/**
 * Handles one authenticated custom script. The script is not run until the paired PC proves
 * possession of the pairing key over this connection's fresh nonce.
 */
class CommandRequestHandler(
    private val ownDeviceId: String,
    private val findPairedPc: (String) -> io.github.phonelock.android.data.PairedPeer?,
    private val deviceState: CommandDeviceState,
) {
    fun handle(socket: Socket, firstMessage: JSONObject) {
        val begin = CommandProtocol.parseBegin(firstMessage) ?: return
        val record = findPairedPc(begin.pcId)
        if (begin.phoneId != ownDeviceId || record == null || record.kind != Protocol.KIND_PC) {
            sendQuietly(socket, CommandProtocol.rejectMessage("unknown_peer"))
            return
        }
        val pairKey = try {
            record.pairKey()
        } catch (exc: Exception) {
            sendQuietly(socket, CommandProtocol.rejectMessage("unknown_peer"))
            return
        }
        val scriptHash = Crypto.sha256(begin.script.toByteArray(Charsets.UTF_8))
        val deadline = System.nanoTime() + Protocol.COMMAND_TIMEOUT_MS * 1_000_000L
        val nonce = Crypto.randomBytes(Protocol.NONCE_BYTES)
        sendQuietly(socket, CommandProtocol.challengeMessage(begin.requestId, nonce))

        val commit = try {
            val remaining = remainingMillis(deadline)
            if (remaining <= 0L) return
            socket.soTimeout = remaining.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
            FrameCodec.readFrom(socket.getInputStream())
        } catch (exc: SocketTimeoutException) {
            return
        } catch (exc: FrameClosedException) {
            return
        } catch (exc: IOException) {
            return
        } catch (exc: Exception) {
            return
        }

        if (!CommandProtocol.validateCommit(
                message = commit,
                expectedRequestId = begin.requestId,
                pairKey = pairKey,
                pcId = begin.pcId,
                phoneId = begin.phoneId,
                challenge = nonce,
                scriptHash = scriptHash,
            )
        ) {
            return
        }

        val result = if (!deviceState.commandsEnabled()) {
            CommandResult(Protocol.COMMAND_DISABLED, -1)
        } else {
            val shell = deviceState.runScript(begin.script)
            when (shell.status) {
                AdbBossManager.ShellStatus.COMPLETED ->
                    if (shell.exitCode == 0) {
                        CommandResult(Protocol.COMMAND_OK, 0)
                    } else {
                        CommandResult(
                            Protocol.COMMAND_FAILED,
                            shell.exitCode.coerceIn(1, 255),
                        )
                    }
                AdbBossManager.ShellStatus.ADB_REQUIRED ->
                    CommandResult(Protocol.COMMAND_ADB_REQUIRED, -1)
                AdbBossManager.ShellStatus.BUSY ->
                    CommandResult(Protocol.COMMAND_BUSY, -1)
                AdbBossManager.ShellStatus.TIMEOUT ->
                    CommandResult(Protocol.COMMAND_TIMEOUT, -1)
                AdbBossManager.ShellStatus.EXECUTION_ERROR ->
                    CommandResult(Protocol.COMMAND_EXECUTION_ERROR, -1)
                }
        }
        val message = CommandProtocol.resultMessage(
            pairKey = pairKey,
            pcId = begin.pcId,
            phoneId = begin.phoneId,
            requestId = begin.requestId,
            challenge = nonce,
            scriptHash = scriptHash,
            status = result.status,
            exitCode = result.exitCode,
        )
        sendQuietly(socket, message)
    }

    private data class CommandResult(val status: String, val exitCode: Int)

    private fun remainingMillis(deadline: Long): Long {
        val remaining = deadline - System.nanoTime()
        return if (remaining <= 0L) 0 else remaining / 1_000_000L
    }

    private fun sendQuietly(socket: Socket, message: JSONObject) {
        try {
            FrameCodec.writeTo(socket.getOutputStream(), message)
        } catch (_: Exception) {
            // If the peer disappeared, closing the connection is sufficient.
        }
    }
}
