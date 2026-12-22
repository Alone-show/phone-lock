package io.github.phonelock.android.net

import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.FrameClosedException
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.GestureProtocol
import io.github.phonelock.android.core.Protocol
import org.json.JSONObject
import java.io.IOException
import java.net.Socket
import java.net.SocketTimeoutException

/** The Android operation an authenticated gesture request is allowed to perform. */
interface GestureDeviceState {
    fun isAccessibilityConnected(): Boolean
    fun awaitAccessibilityConnected(timeoutMs: Long): Boolean
    fun swipeUp(): Boolean
    fun bossToggle(): String
}

/**
 * Handles one authenticated short-video swipe. A bad MAC closes the connection without
 * dispatching a gesture or sending a signed result.
 */
class GestureRequestHandler(
    private val ownDeviceId: String,
    private val findPairedPc: (String) -> io.github.phonelock.android.data.PairedPeer?,
    private val deviceState: GestureDeviceState,
) {
    fun handle(socket: Socket, firstMessage: JSONObject) {
        val begin = GestureProtocol.parseBegin(firstMessage) ?: return
        val record = findPairedPc(begin.pcId)
        if (begin.phoneId != ownDeviceId || record == null || record.kind != Protocol.KIND_PC) {
            sendQuietly(socket, GestureProtocol.rejectMessage("unknown_peer"))
            return
        }
        val pairKey = try {
            record.pairKey()
        } catch (exc: Exception) {
            sendQuietly(socket, GestureProtocol.rejectMessage("unknown_peer"))
            return
        }
        val deadline = System.nanoTime() + Protocol.GESTURE_TIMEOUT_MS * 1_000_000L
        val nonce = Crypto.randomBytes(Protocol.NONCE_BYTES)
        sendQuietly(socket, GestureProtocol.challengeMessage(begin.requestId, nonce))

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

        if (!GestureProtocol.validateCommit(
                message = commit,
                expectedRequestId = begin.requestId,
                pairKey = pairKey,
                pcId = begin.pcId,
                phoneId = begin.phoneId,
                challenge = nonce,
                gesture = begin.gesture,
            )
        ) {
            return
        }

        val status = try {
            val connected = deviceState.isAccessibilityConnected() ||
                deviceState.awaitAccessibilityConnected(Protocol.ACCESSIBILITY_CONNECT_WAIT_MS)
            if (!connected) {
                Protocol.STATUS_ACCESSIBILITY_REQUIRED
            } else {
                when (begin.gesture) {
                    Protocol.GESTURE_SWIPE_UP ->
                        if (deviceState.swipeUp()) Protocol.STATUS_SWIPED else Protocol.STATUS_GESTURE_FAILED
                    Protocol.ACTION_BOSS_TOGGLE -> deviceState.bossToggle()
                    else -> Protocol.STATUS_GESTURE_FAILED
                }
            }
        } catch (exc: Exception) {
            Protocol.STATUS_GESTURE_FAILED
        }
        val result = GestureProtocol.resultMessage(
            pairKey = pairKey,
            pcId = begin.pcId,
            phoneId = begin.phoneId,
            requestId = begin.requestId,
            challenge = nonce,
            gesture = begin.gesture,
            status = status,
        )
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
