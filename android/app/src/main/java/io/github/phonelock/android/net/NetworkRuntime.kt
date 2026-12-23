package io.github.phonelock.android.net

import io.github.phonelock.android.controller.PairingPromptManager
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.DiscoveredPeer
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.core.PairingOutcome
import io.github.phonelock.android.core.PairingProtocol
import io.github.phonelock.android.data.PairingStore
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import java.net.Socket
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Owns the service-lifetime TCP listener, UDP discovery and pairing serialization.
 * A single SupervisorJob keeps one failed connection from taking down the rest.
 */
class NetworkRuntime(
    private val identity: DeviceIdentity,
    private val promptManager: PairingPromptManager,
    private val store: PairingStore,
    private val deviceState: LockDeviceState,
    private val gestureState: GestureDeviceState,
    private val commandState: CommandDeviceState,
    private val isAppVisible: () -> Boolean,
    private val onPairingOutcome: (PairingOutcome) -> Unit,
    private val onIncomingPairingRejected: (String) -> Unit,
) {
    private val scope = CoroutineScope(
        SupervisorJob() + Dispatchers.IO + CoroutineExceptionHandler { _, _ -> },
    )
    private val _peers = MutableStateFlow<List<DiscoveredPeer>>(emptyList())
    val peers: StateFlow<List<DiscoveredPeer>> = _peers.asStateFlow()

    private val pairingBusy = AtomicBoolean(false)
    private val session = PairingSession(
        prompts = promptManager,
        onFinished = onPairingOutcome,
        canPrompt = isAppVisible,
    )
    private val lockHandler = LockRequestHandler(identity.deviceId, store::find, deviceState)
    private val gestureHandler = GestureRequestHandler(identity.deviceId, store::find, gestureState)
    private val commandHandler = CommandRequestHandler(identity.deviceId, store::find, commandState)
    private var server: TcpServer? = null
    private var discovery: UdpDiscovery? = null
    private var started = false

    /**
     * Starts TCP first (essential), then discovery. Returns a user-facing warning if discovery
     * could not start; throws only when the TCP control port cannot be bound.
     */
    @Synchronized
    fun start(): String? {
        if (started) return null
        val tcp = TcpServer(scope, ::handleConnection)
        tcp.start()
        server = tcp
        started = true

        var warning: String? = null
        val udp = UdpDiscovery(identity, scope)
        try {
            udp.start()
            discovery = udp
            scope.launch { udp.peers.collect { _peers.value = it } }
        } catch (exc: Exception) {
            android.util.Log.w("PhoneLock", "UDP discovery failed to start", exc)
            udp.stop()
            warning = "局域网发现启动失败（UDP 53319 不可用），仍可接收来自已配对电脑的锁控请求。"
        }
        return warning
    }

    fun tryBeginOutgoingPairing(): Boolean = pairingBusy.compareAndSet(false, true)

    fun endOutgoingPairing() {
        pairingBusy.set(false)
    }

    suspend fun initiatePairing(peer: DiscoveredPeer): PairingOutcome =
        session.initiate(peer.host, peer.port, identity)

    @Synchronized
    fun stop() {
        if (!started && server == null) return
        started = false
        // Unblock a dialog that is waiting for the user; no key is ever saved here.
        promptManager.cancelPending()
        server?.stop()
        server = null
        discovery?.stop()
        discovery = null
        _peers.value = emptyList()
        pairingBusy.set(false)
        scope.cancel()
    }

    private suspend fun handleConnection(socket: Socket) {
        val acceptedAt = System.nanoTime()
        try {
            socket.tcpNoDelay = true
            socket.soTimeout = FIRST_FRAME_TIMEOUT_MS
            val first = FrameCodec.readFrom(socket.getInputStream())
            when (first.opt("type")) {
                "pair_hello" -> handlePairHello(socket, first, acceptedAt)
                "lock_begin" -> lockHandler.handle(socket, first)
                "gesture_begin" -> gestureHandler.handle(socket, first)
                "command_begin" -> commandHandler.handle(socket, first)
                else -> Unit // Unknown/invalid messages are disconnected without a reply.
            }
        } catch (exc: CancellationException) {
            throw exc
        } catch (exc: Exception) {
            // Invalid frames, timeouts and dropped peers only end this connection.
        }
    }

    private suspend fun handlePairHello(socket: Socket, first: org.json.JSONObject, acceptedAt: Long) {
        val unavailable = PairingProtocol.availability(isAppVisible(), busy = false)
        if (unavailable != null) {
            sendReject(socket, unavailable)
            onIncomingPairingRejected(unavailable)
            return
        }
        if (!pairingBusy.compareAndSet(false, true)) {
            sendReject(socket, "busy")
            onIncomingPairingRejected("busy")
            return
        }
        try {
            val deadline = acceptedAt + Protocol.PAIR_TIMEOUT_MS * 1_000_000L
            session.respond(socket, first, identity, deadline)
        } finally {
            pairingBusy.set(false)
        }
    }

    private fun sendReject(socket: Socket, reason: String) {
        try {
            FrameCodec.writeTo(socket.getOutputStream(), PairingProtocol.rejectMessage(reason))
        } catch (_: Exception) {
            // Peer already gone.
        }
    }

    private companion object {
        const val FIRST_FRAME_TIMEOUT_MS = 10_000
    }
}
