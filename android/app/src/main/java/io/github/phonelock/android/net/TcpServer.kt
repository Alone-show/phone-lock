package io.github.phonelock.android.net

import io.github.phonelock.android.core.Protocol
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import java.io.IOException
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.concurrent.ConcurrentHashMap

/** TCP 53320 listener; each accepted socket gets one bounded coroutine and one handler call. */
class TcpServer(
    private val scope: CoroutineScope,
    private val handler: suspend (Socket) -> Unit,
) {
    private var serverSocket: ServerSocket? = null
    private val activeSockets = ConcurrentHashMap.newKeySet<Socket>()
    private val permits = Semaphore(MAX_CONNECTIONS)
    @Volatile
    private var running = false

    fun start() {
        if (running) return
        val socket = ServerSocket()
        try {
            socket.reuseAddress = true
            socket.bind(InetSocketAddress(Protocol.CONTROL_PORT), 16)
        } catch (exc: IOException) {
            try {
                socket.close()
            } catch (_: IOException) {
                // ignore
            }
            throw exc
        }
        serverSocket = socket
        running = true
        scope.launch(Dispatchers.IO) { acceptLoop(socket) }
    }

    private suspend fun acceptLoop(server: ServerSocket) {
        while (running && currentCoroutineContext().isActive) {
            val client: Socket = try {
                server.accept()
            } catch (exc: IOException) {
                if (!running || server.isClosed) break
                delay(50)
                continue
            }
            if (!permits.tryAcquire()) {
                closeQuietly(client)
                continue
            }
            if (!running) {
                permits.release()
                closeQuietly(client)
                break
            }
            activeSockets.add(client)
            scope.launch(Dispatchers.IO) {
                try {
                    client.tcpNoDelay = true
                    handler(client)
                } catch (exc: CancellationException) {
                    throw exc
                } catch (exc: Exception) {
                    // One malformed or hostile connection must never stop the listener.
                } finally {
                    activeSockets.remove(client)
                    closeQuietly(client)
                    permits.release()
                }
            }
        }
    }

    fun stop() {
        running = false
        try {
            serverSocket?.close()
        } catch (_: IOException) {
            // ignore
        }
        serverSocket = null
        for (socket in activeSockets) {
            closeQuietly(socket)
        }
    }

    private companion object {
        const val MAX_CONNECTIONS = 32
    }
}
