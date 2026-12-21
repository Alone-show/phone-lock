package io.github.phonelock.android.net

import io.github.phonelock.android.controller.PairingPromptManager
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.FrameClosedException
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.FrameException
import io.github.phonelock.android.core.PairDirection
import io.github.phonelock.android.core.PairMaterial
import io.github.phonelock.android.core.PairingOutcome
import io.github.phonelock.android.core.PairingProtocol
import io.github.phonelock.android.core.PairingReply
import io.github.phonelock.android.core.PeerHello
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.core.ProtocolException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.selects.onTimeout
import kotlinx.coroutines.selects.select
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import org.json.JSONObject
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.interfaces.ECPrivateKey

internal fun remainingMillis(deadlineNanos: Long): Long =
    ((deadlineNanos - System.nanoTime()) / 1_000_000L).coerceAtLeast(0L)

internal fun closeQuietly(socket: Socket?) {
    try {
        socket?.close()
    } catch (_: IOException) {
        // Closing is best-effort.
    }
}

internal fun sendRejectQuietly(socket: Socket, reason: String) {
    try {
        FrameCodec.writeTo(socket.getOutputStream(), PairingProtocol.rejectMessage(reason))
    } catch (_: Exception) {
        // The peer may already be gone.
    }
}

/**
 * A complete pairing handshake over one TCP socket. The peer's final confirm is verified before
 * [onFinished] is called with Success; failure, reject, timeout, cancellation and disconnects
 * never produce Success, so the callback is the only place a key can be persisted.
 */
@OptIn(ExperimentalCoroutinesApi::class)
class PairingSession(
    private val prompts: PairingPromptManager,
    private val onFinished: (PairingOutcome) -> Unit,
    private val canPrompt: () -> Boolean = { true },
) {
    suspend fun initiate(host: String, port: Int, identity: DeviceIdentity): PairingOutcome =
        withContext(Dispatchers.IO) {
            val direction = PairDirection.INITIATED
            val deadline = System.nanoTime() + Protocol.PAIR_TIMEOUT_MS * 1_000_000L
            var socket: Socket? = null
            val outcome = try {
                val candidate = Socket()
                socket = candidate
                candidate.tcpNoDelay = true
                val connectMs = minOf(Protocol.PAIR_CONNECT_TIMEOUT_MS, remainingMillis(deadline))
                    .coerceAtLeast(1L).toInt()
                try {
                    candidate.connect(InetSocketAddress(host, port), connectMs)
                } catch (exc: SocketTimeoutException) {
                    return@withContext finish(PairingOutcome.Failure("timeout", direction))
                } catch (exc: IOException) {
                    return@withContext finish(PairingOutcome.Failure("unreachable", direction))
                }

                val own = PairingProtocol.newHello(identity)
                candidate.soTimeout = minOf(10_000L, remainingMillis(deadline)).coerceAtLeast(1L).toInt()
                FrameCodec.writeTo(candidate.getOutputStream(), own.message)

                candidate.soTimeout = minOf(15_000L, remainingMillis(deadline)).coerceAtLeast(1L).toInt()
                val reply = FrameCodec.readFrom(candidate.getInputStream())
                if (reply.opt("type") == "pair_reject") {
                    PairingOutcome.Failure(PairingProtocol.normalizePeerReject(reply.opt("reason")), direction)
                } else {
                    val decoded = try {
                        PairingProtocol.parseHello(reply, identity.deviceId)
                    } catch (exc: ProtocolException) {
                        sendRejectQuietly(candidate, "protocol_error")
                        null
                    }
                    if (decoded == null) {
                        PairingOutcome.Failure("protocol_error", direction)
                    } else {
                        confirmPhase(
                            socket = candidate,
                            own = own.hello,
                            privateKey = own.privateKey,
                            peer = decoded.hello,
                            ownIsInitiator = true,
                            direction = direction,
                            deadlineNanos = deadline,
                        )
                    }
                }
            } catch (exc: CancellationException) {
                throw exc
            } catch (exc: SocketTimeoutException) {
                PairingOutcome.Failure("timeout", direction)
            } catch (exc: FrameClosedException) {
                PairingOutcome.Failure("closed", direction)
            } catch (exc: FrameException) {
                PairingOutcome.Failure("protocol_error", direction)
            } catch (exc: ProtocolException) {
                PairingOutcome.Failure("protocol_error", direction)
            } catch (exc: IOException) {
                PairingOutcome.Failure("closed", direction)
            } catch (exc: Exception) {
                PairingOutcome.Failure("closed", direction)
            } finally {
                closeQuietly(socket)
            }
            finish(outcome)
        }

    suspend fun respond(
        socket: Socket,
        firstMessage: JSONObject,
        identity: DeviceIdentity,
        deadlineNanos: Long,
    ): PairingOutcome = withContext(Dispatchers.IO) {
        val direction = PairDirection.INCOMING
        val outcome = try {
            val decoded = try {
                PairingProtocol.parseHello(firstMessage, identity.deviceId)
            } catch (exc: ProtocolException) {
                sendRejectQuietly(socket, "protocol_error")
                return@withContext finish(PairingOutcome.Failure("protocol_error", direction))
            }
            val own = PairingProtocol.newHello(identity)
            socket.soTimeout = minOf(10_000L, remainingMillis(deadlineNanos)).coerceAtLeast(1L).toInt()
            FrameCodec.writeTo(socket.getOutputStream(), own.message)
            confirmPhase(
                socket = socket,
                own = own.hello,
                privateKey = own.privateKey,
                peer = decoded.hello,
                ownIsInitiator = false,
                direction = direction,
                deadlineNanos = deadlineNanos,
            )
        } catch (exc: CancellationException) {
            throw exc
        } catch (exc: SocketTimeoutException) {
            PairingOutcome.Failure("timeout", direction)
        } catch (exc: FrameClosedException) {
            PairingOutcome.Failure("closed", direction)
        } catch (exc: FrameException) {
            PairingOutcome.Failure("protocol_error", direction)
        } catch (exc: ProtocolException) {
            PairingOutcome.Failure("protocol_error", direction)
        } catch (exc: IOException) {
            PairingOutcome.Failure("closed", direction)
        } catch (exc: Exception) {
            PairingOutcome.Failure("closed", direction)
        }
        finish(outcome)
    }

    private fun finish(outcome: PairingOutcome): PairingOutcome {
        try {
            onFinished(outcome)
        } catch (_: Exception) {
            // A callback failure must not turn a failed pairing into a success or crash the server.
        }
        return outcome
    }

    private suspend fun confirmPhase(
        socket: Socket,
        own: PeerHello,
        privateKey: ECPrivateKey,
        peer: PeerHello,
        ownIsInitiator: Boolean,
        direction: PairDirection,
        deadlineNanos: Long,
    ): PairingOutcome {
        val material: PairMaterial = try {
            PairingProtocol.buildPairMaterial(privateKey, own, peer, ownIsInitiator)
        } catch (exc: ProtocolException) {
            return PairingOutcome.Failure("protocol_error", direction)
        }
        val expectedMac = PairingProtocol.expectedConfirmMac(material)
        val pending = prompts.open(peer.deviceId, peer.name, material.sas, direction)
        val promptId = pending.prompt.id
        if (!canPrompt()) {
            prompts.clear(promptId)
            sendRejectQuietly(socket, "not_available")
            return PairingOutcome.Failure("not_available", direction)
        }
        return try {
            coroutineScope {
                val remote = CompletableDeferred<PairingReply>()
                val reader: Job = launch(Dispatchers.IO) {
                    try {
                        val remaining = remainingMillis(deadlineNanos)
                        if (remaining <= 0L) {
                            remote.complete(PairingReply.ConnectionFailure("timeout"))
                            return@launch
                        }
                        socket.soTimeout = remaining.coerceAtMost(Int.MAX_VALUE.toLong()).toInt()
                        val message = FrameCodec.readFrom(socket.getInputStream())
                        remote.complete(PairingProtocol.evaluateReply(message, expectedMac))
                    } catch (exc: CancellationException) {
                        throw exc
                    } catch (exc: SocketTimeoutException) {
                        remote.complete(PairingReply.ConnectionFailure("timeout"))
                    } catch (exc: FrameClosedException) {
                        remote.complete(PairingReply.ConnectionFailure("closed"))
                    } catch (exc: FrameException) {
                        remote.complete(PairingReply.ProtocolError("protocol_error", sendReject = false))
                    } catch (exc: IOException) {
                        remote.complete(PairingReply.ConnectionFailure("closed"))
                    } catch (exc: Exception) {
                        remote.complete(PairingReply.ConnectionFailure("closed"))
                    }
                }
                val result = coordinate(
                    socket = socket,
                    pending = pending,
                    remote = remote,
                    expectedMac = expectedMac,
                    material = material,
                    peer = peer,
                    direction = direction,
                    deadlineNanos = deadlineNanos,
                )
                if (reader.isActive) {
                    // Unblocks a blocking read, then joins cancellation of the child.
                    closeQuietly(socket)
                    reader.cancel()
                }
                result
            }
        } finally {
            prompts.clear(promptId)
        }
    }

    private suspend fun coordinate(
        socket: Socket,
        pending: PairingPromptManager.Pending,
        remote: CompletableDeferred<PairingReply>,
        expectedMac: ByteArray,
        material: PairMaterial,
        peer: PeerHello,
        direction: PairDirection,
        deadlineNanos: Long,
    ): PairingOutcome {
        val promptId = pending.prompt.id
        val decision = pending.decision
        var local: Boolean? = null
        var remoteReply: PairingReply? = null
        var timedOut = false

        while (true) {
            if (remoteReply == null && remote.isCompleted) {
                remoteReply = completedRemote(remote)
            }
            val currentRemote = remoteReply
            if (currentRemote != null && currentRemote !is PairingReply.Confirmed) {
                prompts.clear(promptId)
                if (currentRemote is PairingReply.ProtocolError && currentRemote.sendReject) {
                    sendRejectQuietly(socket, currentRemote.reason)
                }
                return failureFromReply(currentRemote, direction)
            }
            if (local == null && decision.isCompleted) {
                local = completedDecision(decision)
            }
            if (local != null) break

            if (currentRemote is PairingReply.Confirmed) {
                val remaining = remainingMillis(deadlineNanos)
                if (remaining <= 0L) {
                    timedOut = true
                    break
                }
                local = withTimeoutOrNull(remaining) { decision.await() }
                if (local == null) timedOut = true
                break
            }

            val remaining = remainingMillis(deadlineNanos)
            if (remaining <= 0L) {
                timedOut = true
                break
            }
            select<Unit> {
                decision.onAwait { local = it }
                remote.onAwait { remoteReply = it }
                onTimeout(remaining) { timedOut = true }
            }
            if (timedOut) break
        }

        if (timedOut) {
            prompts.clear(promptId)
            sendRejectQuietly(socket, "timeout")
            return PairingOutcome.Failure("timeout", direction)
        }
        if (local == false) {
            prompts.clear(promptId)
            sendRejectQuietly(socket, "declined")
            return PairingOutcome.Failure("declined", direction)
        }

        // The user explicitly confirmed. Send our confirm now, even if the peer's confirm arrived early.
        if (remoteReply == null && remote.isCompleted) remoteReply = completedRemote(remote)
        prompts.clear(promptId)
        try {
            FrameCodec.writeTo(socket.getOutputStream(), PairingProtocol.confirmMessage(expectedMac))
        } catch (exc: IOException) {
            return PairingOutcome.Failure("closed", direction)
        }
        if (remoteReply == null) {
            val remaining = remainingMillis(deadlineNanos)
            if (remaining <= 0L) {
                sendRejectQuietly(socket, "timeout")
                return PairingOutcome.Failure("timeout", direction)
            }
            remoteReply = withTimeoutOrNull(remaining) { remote.await() }
            if (remoteReply == null) {
                sendRejectQuietly(socket, "timeout")
                return PairingOutcome.Failure("timeout", direction)
            }
        }
        val finalReply = remoteReply ?: return PairingOutcome.Failure("timeout", direction)
        return when (val reply = finalReply) {
            PairingReply.Confirmed -> PairingOutcome.Success(peer, material.pairKey, material.sas, direction)
            is PairingReply.Rejected -> PairingOutcome.Failure(reply.reason, direction)
            is PairingReply.ProtocolError -> {
                if (reply.sendReject) sendRejectQuietly(socket, reply.reason)
                PairingOutcome.Failure(reply.reason, direction)
            }
            is PairingReply.ConnectionFailure -> PairingOutcome.Failure(reply.error, direction)
        }
    }

    private fun failureFromReply(reply: PairingReply, direction: PairDirection): PairingOutcome.Failure =
        when (reply) {
            is PairingReply.Rejected -> PairingOutcome.Failure(reply.reason, direction)
            is PairingReply.ProtocolError -> PairingOutcome.Failure(reply.reason, direction)
            is PairingReply.ConnectionFailure -> PairingOutcome.Failure(reply.error, direction)
            PairingReply.Confirmed -> PairingOutcome.Failure("protocol_error", direction)
        }

    private fun completedRemote(remote: CompletableDeferred<PairingReply>): PairingReply = try {
        remote.getCompleted()
    } catch (exc: Exception) {
        PairingReply.ConnectionFailure("closed")
    }

    private fun completedDecision(decision: CompletableDeferred<Boolean>): Boolean? = try {
        decision.getCompleted()
    } catch (exc: Exception) {
        null
    }
}
