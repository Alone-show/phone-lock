package io.github.phonelock.android

import io.github.phonelock.android.controller.PairingPromptManager
import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.PairingOutcome
import io.github.phonelock.android.core.PairingProtocol
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.net.PairingSession
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.atomic.AtomicReference

/** Loopback integration tests for the JVM-only pairing session; no Android APIs are involved. */
class PairingSessionTest {
    private val pc = DeviceIdentity("pc-session-test", "测试电脑", Protocol.KIND_PC, Protocol.CONTROL_PORT)
    private val phone = DeviceIdentity("phone-session-test", "测试手机", Protocol.KIND_PHONE, Protocol.CONTROL_PORT)

    private fun loopbackServer(): ServerSocket =
        ServerSocket(0, 1, InetAddress.getByName("127.0.0.1"))

    @Test
    fun bothSidesAgreeOnSasKeyAndPeerAfterMutualConfirmation() = runBlocking {
        val listener = loopbackServer()
        try {
            withTimeout(15_000) {
                val serverPrompts = PairingPromptManager()
                val clientPrompts = PairingPromptManager()
                val serverOutcome = CompletableDeferred<PairingOutcome>()
                val serverSas = AtomicReference<String>()
                val clientSas = AtomicReference<String>()
                val resolvers = listOf(
                    launch(Dispatchers.Default) {
                        serverPrompts.prompt.filterNotNull().collect { prompt ->
                            serverSas.set(prompt.sas)
                            serverPrompts.resolve(prompt.id, true)
                        }
                    },
                    launch(Dispatchers.Default) {
                        clientPrompts.prompt.filterNotNull().collect { prompt ->
                            clientSas.set(prompt.sas)
                            clientPrompts.resolve(prompt.id, true)
                        }
                    },
                )
                val serverJob = launch(Dispatchers.IO) {
                    listener.accept().use { socket ->
                        socket.soTimeout = 10_000
                        val first = FrameCodec.readFrom(socket.getInputStream())
                        val session = PairingSession(
                            prompts = serverPrompts,
                            onFinished = { outcome -> serverOutcome.complete(outcome) },
                        )
                        session.respond(socket, first, phone, System.nanoTime() + 10_000_000_000L)
                    }
                }

                val clientOutcome = PairingSession(
                    prompts = clientPrompts,
                    onFinished = {},
                ).initiate("127.0.0.1", listener.localPort, pc)
                val remoteOutcome = serverOutcome.await()

                val initiator = clientOutcome as? PairingOutcome.Success
                val responder = remoteOutcome as? PairingOutcome.Success
                assertNotNull("initiator should succeed", initiator)
                assertNotNull("responder should succeed", responder)
                initiator!!
                responder!!
                assertEquals(pc.deviceId, responder.peer.deviceId)
                assertEquals(phone.deviceId, initiator.peer.deviceId)
                assertTrue(initiator.pairKey.contentEquals(responder.pairKey))
                assertEquals(32, initiator.pairKey.size)
                assertEquals(6, initiator.sas.length)
                assertTrue(initiator.sas.all { it.isDigit() })
                assertEquals(initiator.sas, responder.sas)
                assertEquals(initiator.sas, clientSas.get())
                assertEquals(initiator.sas, serverSas.get())

                resolvers.forEach { it.cancel() }
                serverJob.join()
            }
        } finally {
            listener.close()
        }
    }

    @Test
    fun localDeclineSendsRejectAndNeitherSideReportsSuccess() = runBlocking {
        val listener = loopbackServer()
        try {
            withTimeout(15_000) {
                val serverPrompts = PairingPromptManager()
                val clientPrompts = PairingPromptManager()
                val serverOutcome = CompletableDeferred<PairingOutcome>()
                val resolvers = listOf(
                    launch(Dispatchers.Default) {
                        serverPrompts.prompt.filterNotNull().collect { prompt ->
                            serverPrompts.resolve(prompt.id, true)
                        }
                    },
                    launch(Dispatchers.Default) {
                        clientPrompts.prompt.filterNotNull().collect { prompt ->
                            clientPrompts.resolve(prompt.id, false)
                        }
                    },
                )
                val serverJob = launch(Dispatchers.IO) {
                    listener.accept().use { socket ->
                        socket.soTimeout = 10_000
                        val first = FrameCodec.readFrom(socket.getInputStream())
                        val session = PairingSession(
                            prompts = serverPrompts,
                            onFinished = { outcome -> serverOutcome.complete(outcome) },
                        )
                        session.respond(socket, first, phone, System.nanoTime() + 10_000_000_000L)
                    }
                }

                val clientOutcome = PairingSession(clientPrompts, onFinished = {})
                    .initiate("127.0.0.1", listener.localPort, pc)
                val remoteOutcome = serverOutcome.await()

                val clientFailure = clientOutcome as? PairingOutcome.Failure
                val serverFailure = remoteOutcome as? PairingOutcome.Failure
                assertNotNull(clientFailure)
                assertNotNull(serverFailure)
                assertEquals("declined", clientFailure!!.error)
                assertEquals("peer_declined", serverFailure!!.error)
                assertNull("declined initiator must not retain a key", (clientOutcome as? PairingOutcome.Success))
                assertNull("declined responder must not retain a key", (remoteOutcome as? PairingOutcome.Success))

                resolvers.forEach { it.cancel() }
                serverJob.join()
            }
        } finally {
            listener.close()
        }
    }

    @Test
    fun tamperedConfirmFromPeerIsRejectedAndNeverReportedAsSuccess() = runBlocking {
        val listener = loopbackServer()
        try {
            withTimeout(15_000) {
                val clientPrompts = PairingPromptManager()
                val clientFinished = AtomicReference<PairingOutcome?>()
                val resolver: Job = launch(Dispatchers.Default) {
                    clientPrompts.prompt.filterNotNull().collect { prompt ->
                        clientPrompts.resolve(prompt.id, true)
                    }
                }
                val serverJob = launch(Dispatchers.IO) {
                    listener.accept().use { socket ->
                        socket.soTimeout = 10_000
                        val clientHelloMessage = FrameCodec.readFrom(socket.getInputStream())
                        val clientHello = PairingProtocol.parseHello(clientHelloMessage, phone.deviceId)
                        val serverHello = PairingProtocol.newHello(phone)
                        FrameCodec.writeTo(socket.getOutputStream(), serverHello.message)
                        val material = PairingProtocol.buildPairMaterial(
                            serverHello.privateKey,
                            serverHello.hello,
                            clientHello.hello,
                            ownIsInitiator = false,
                        )
                        // Wait for the client's confirm, then answer with a deliberately corrupt MAC.
                        FrameCodec.readFrom(socket.getInputStream())
                        val expected = PairingProtocol.expectedConfirmMac(material)
                        val tampered = expected.copyOf().also { it[0] = (it[0].toInt() xor 0xFF).toByte() }
                        FrameCodec.writeTo(
                            socket.getOutputStream(),
                            JSONObject()
                                .put("v", 1)
                                .put("type", "pair_confirm")
                                .put("mac", Base64Codec.encode(tampered)),
                        )
                    }
                }

                val outcome = PairingSession(
                    prompts = clientPrompts,
                    onFinished = { finished -> clientFinished.set(finished) },
                ).initiate("127.0.0.1", listener.localPort, pc)

                val failure = outcome as? PairingOutcome.Failure
                assertNotNull(failure)
                assertEquals("auth_failed", failure!!.error)
                assertNull(clientFinished.get() as? PairingOutcome.Success)
                assertEquals("auth_failed", (clientFinished.get() as? PairingOutcome.Failure)?.error)

                resolver.cancel()
                serverJob.join()
            }
        } finally {
            listener.close()
        }
    }
}
