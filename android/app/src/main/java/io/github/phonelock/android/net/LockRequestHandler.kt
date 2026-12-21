package io.github.phonelock.android.net

import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameClosedException
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.LockProtocol
import io.github.phonelock.android.core.Protocol
import org.json.JSONObject
import java.io.IOException
import java.net.Socket
import java.net.SocketTimeoutException

/** The Android operations the lock transaction is allowed to perform. */
interface LockDeviceState {
    fun isAdminActive(): Boolean
    fun isDeviceSecure(): Boolean
    fun lockNow()
}

/**
 * Handles one authenticated lock request. A bad MAC closes the connection without locking and
 * without any signed result. Pre-flight checks run before lockNow(); the signed result is sent
 * even after lockNow() succeeds, best effort.
 */
class LockRequestHandler(
    private val ownDeviceId: String,
    private val findPairedPc: (String) -> io.github.phonelock.android.data.PairedPeer?,
    private val deviceState: LockDeviceState,
) {
    fun handle(socket: Socket, firstMessage: JSONObject) {
        val begin = LockProtocol.parseBegin(firstMessage) ?: return
        val record = findPairedPc(begin.pcId)
        if (begin.phoneId != ownDeviceId || record == null || record.kind != Protocol.KIND_PC) {
            sendQuietly(socket, LockProtocol.rejectMessage("unknown_peer"))
            return
        }
        val pairKey = try {
            record.pairKey()
        } catch (exc: Exception) {
            sendQuietly(socket, LockProtocol.rejectMessage("unknown_peer"))
            return
        }
        val deadline = System.nanoTime() + Protocol.LOCK_TIMEOUT_MS * 1_000_000L
        val nonce = Crypto.randomBytes(Protocol.NONCE_BYTES)
        sendQuietly(socket, LockProtocol.challengeMessage(begin.requestId, nonce))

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

        if (!LockProtocol.validateCommit(
                message = commit,
                expectedRequestId = begin.requestId,
                pairKey = pairKey,
                pcId = begin.pcId,
                phoneId = begin.phoneId,
                challenge = nonce,
            )
        ) {
            // Deliberately silent: no lock, no signed failure, just close.
            return
        }

        val adminActive = try {
            deviceState.isAdminActive()
        } catch (exc: Exception) {
            false
        }
        val deviceSecure = try {
            deviceState.isDeviceSecure()
        } catch (exc: Exception) {
            false
        }
        val status = LockProtocol.resolveStatus(adminActive, deviceSecure) {
            deviceState.lockNow()
        }
        val result = LockProtocol.resultMessage(
            pairKey = pairKey,
            pcId = begin.pcId,
            phoneId = begin.phoneId,
            requestId = begin.requestId,
            challenge = nonce,
            status = status,
        )
        // The screen may already be locked here; still try to deliver the signed result.
        sendQuietly(socket, result)
    }

    private fun sendQuietly(socket: Socket, message: JSONObject) {
        try {
            FrameCodec.writeTo(socket.getOutputStream(), message)
        } catch (_: Exception) {
            // If the peer disappeared, closing the connection is sufficient.
        }
    }
}
