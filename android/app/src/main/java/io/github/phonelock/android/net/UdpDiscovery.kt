package io.github.phonelock.android.net

import android.os.SystemClock
import io.github.phonelock.android.core.DiscoveredPeer
import io.github.phonelock.android.core.DiscoveryProtocol
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.Protocol
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import java.io.IOException
import java.net.DatagramPacket
import java.net.Inet4Address
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.MulticastSocket
import java.net.SocketAddress
import java.net.SocketException
import java.net.SocketTimeoutException

/**
 * Sends announces every ~2s over UDP 53319 to the multicast group and IPv4 broadcasts, and
 * tracks peers until ~8s pass without an announce. Announcements are never authentication.
 */
class UdpDiscovery(
    private val identity: DeviceIdentity,
    private val scope: CoroutineScope,
) {
    private val _peers = MutableStateFlow<List<DiscoveredPeer>>(emptyList())
    val peers: StateFlow<List<DiscoveredPeer>> = _peers.asStateFlow()

    private var listener: MulticastSocket? = null
    private var sender: MulticastSocket? = null
    private var groupAddress: Inet4Address? = null
    private var job: Job? = null
    private val knownPeers = HashMap<String, DiscoveredPeer>()
    private val joinedInterfaces = HashSet<String>()
    private var defaultJoinAttempted = false

    /** Binds the UDP ports. Join failures are non-fatal because broadcast is still available. */
    fun start() {
        if (listener != null) return
        val group = try {
            InetAddress.getByName(Protocol.MULTICAST_GROUP) as Inet4Address
        } catch (exc: Exception) {
            throw IOException("invalid multicast group", exc)
        }
        // Pass null so the socket is unbound before we explicitly bind the fixed
        // discovery port. The no-arg MulticastSocket() constructor is already
        // bound to an ephemeral port on Android, which makes bind(53319) fail.
        val receiveSocket = MulticastSocket(null)
        var sendSocket: MulticastSocket? = null
        try {
            receiveSocket.reuseAddress = true
            receiveSocket.broadcast = true
            receiveSocket.bind(InetSocketAddress(Protocol.DISCOVERY_PORT))
            receiveSocket.soTimeout = 250
            receiveSocket.timeToLive = 1

            sendSocket = MulticastSocket(null)
            sendSocket.reuseAddress = true
            sendSocket.broadcast = true
            sendSocket.bind(InetSocketAddress(0))
            sendSocket.timeToLive = 1
        } catch (exc: Exception) {
            try {
                receiveSocket.close()
            } catch (_: Exception) {
                // ignore
            }
            try {
                sendSocket?.close()
            } catch (_: Exception) {
                // ignore
            }
            throw IOException("cannot bind UDP discovery", exc)
        }
        listener = receiveSocket
        sender = sendSocket
        groupAddress = group
        job = scope.launch(Dispatchers.IO) { runLoop(receiveSocket, sendSocket, group) }
    }

    fun stop() {
        job?.cancel()
        job = null
        try {
            listener?.close()
        } catch (_: Exception) {
            // ignore
        }
        try {
            sender?.close()
        } catch (_: Exception) {
            // ignore
        }
        listener = null
        sender = null
        groupAddress = null
        synchronized(knownPeers) {
            knownPeers.clear()
        }
        joinedInterfaces.clear()
        defaultJoinAttempted = false
        _peers.value = emptyList()
    }

    private suspend fun runLoop(
        receiveSocket: MulticastSocket,
        sendSocket: MulticastSocket,
        group: Inet4Address,
    ) {
        val announce = DiscoveryProtocol.encodeAnnounce(identity)
        val buffer = ByteArray(4096)
        var nextAnnounce = 0L
        while (currentCoroutineContext().isActive) {
            val now = SystemClock.elapsedRealtime()
            if (now >= nextAnnounce) {
                val interfaces = activeIpv4Interfaces()
                joinMulticast(receiveSocket, group, interfaces)
                sendAnnouncement(sendSocket, group, announce, interfaces)
                nextAnnounce = now + Protocol.ANNOUNCE_INTERVAL_MS
            }

            try {
                val packet = DatagramPacket(buffer, buffer.size)
                receiveSocket.receive(packet)
                val source = packet.address
                if (source is Inet4Address) {
                    val host = source.hostAddress
                    if (host != null) {
                        handlePacket(packet.data, packet.length, host, SystemClock.elapsedRealtime())
                    }
                }
            } catch (exc: SocketTimeoutException) {
                // Periodic timeout lets us prune and refresh the announcement schedule.
            } catch (exc: SocketException) {
                if (receiveSocket.isClosed) break
            } catch (exc: IOException) {
                // Malformed/unreachable packet; keep listening.
            }

            val after = SystemClock.elapsedRealtime()
            prune(after)
            publish()
        }
    }

    private fun joinMulticast(
        receiveSocket: MulticastSocket,
        group: Inet4Address,
        interfaces: List<Ipv4Interface>,
    ) {
        val groupSocketAddress: SocketAddress = InetSocketAddress(group, Protocol.DISCOVERY_PORT)
        var joinedAny = false
        for (entry in interfaces) {
            try {
                receiveSocket.joinGroup(groupSocketAddress, entry.networkInterface)
                joinedAny = true
            } catch (_: Exception) {
                // Some interfaces (VPN, cellular) do not support multicast; ignore them.
            }
        }
        if (!joinedAny && !defaultJoinAttempted) {
            defaultJoinAttempted = true
            try {
                receiveSocket.joinGroup(groupSocketAddress, null)
            } catch (_: Exception) {
                // Broadcast discovery remains available without multicast membership.
            }
        }
    }

    private fun sendAnnouncement(
        sendSocket: MulticastSocket,
        group: Inet4Address,
        announce: ByteArray,
        interfaces: List<Ipv4Interface>,
    ) {
        val allOnes = try {
            InetAddress.getByName("255.255.255.255") as Inet4Address
        } catch (_: Exception) {
            null
        }
        val targets = LinkedHashSet<Inet4Address>()
        targets.add(group)
        for (entry in interfaces) {
            if (entry.broadcast != null) targets.add(entry.broadcast)
        }
        if (allOnes != null) targets.add(allOnes)

        for (entry in interfaces) {
            try {
                sendSocket.networkInterface = entry.networkInterface
            } catch (_: Exception) {
                continue
            }
            for (target in targets) {
                sendPacket(sendSocket, announce, target)
            }
        }
        if (interfaces.isEmpty()) {
            for (target in targets) {
                sendPacket(sendSocket, announce, target)
            }
        }
    }

    private fun sendPacket(sendSocket: MulticastSocket, data: ByteArray, target: Inet4Address) {
        try {
            val packet = DatagramPacket(data, data.size, target, Protocol.DISCOVERY_PORT)
            sendSocket.send(packet)
        } catch (_: IOException) {
            // Best effort; try every other target/interface.
        }
    }

    private fun handlePacket(data: ByteArray, length: Int, host: String, now: Long) {
        if (length <= 0 || length > data.size) return
        val bytes = data.copyOfRange(0, length)
        val peer = DiscoveryProtocol.parseAnnounce(bytes, host, now) ?: return
        if (peer.deviceId == identity.deviceId) return
        synchronized(knownPeers) {
            knownPeers[peer.deviceId] = peer
        }
    }

    private fun prune(now: Long) {
        synchronized(knownPeers) {
            val iterator = knownPeers.entries.iterator()
            while (iterator.hasNext()) {
                if (now - iterator.next().value.lastSeenMs > Protocol.PEER_TIMEOUT_MS) {
                    iterator.remove()
                }
            }
        }
    }

    private fun publish() {
        val snapshot = synchronized(knownPeers) {
            knownPeers.values
                .sortedWith(compareBy<DiscoveredPeer>({ it.kind }, { it.name.lowercase() }, { it.deviceId }))
                .map { it.copy(lastSeenMs = 0L) }
        }
        if (snapshot != _peers.value) {
            _peers.value = snapshot
        }
    }
}
