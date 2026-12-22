package io.github.phonelock.android.adb

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException

/** Discovers the loopback ports advertised by Android's Wireless Debugging service. */
object AdbNsd {
    const val PAIRING_SERVICE = "_adb-tls-pairing._tcp"
    const val CONNECT_SERVICE = "_adb-tls-connect._tcp"

    suspend fun discoverPort(
        context: Context,
        serviceType: String,
        timeoutMs: Long = 15_000,
    ): Int? = withTimeoutOrNull(timeoutMs) {
        discoverOnce(context.applicationContext, serviceType)
    }

    private suspend fun discoverOnce(context: Context, serviceType: String): Int =
        withContext(Dispatchers.Main.immediate) {
            suspendCancellableCoroutine { continuation ->
                val manager = context.getSystemService(Context.NSD_SERVICE) as? NsdManager
                if (manager == null) {
                    continuation.resumeWithException(IllegalStateException("NsdManager unavailable"))
                    return@suspendCancellableCoroutine
                }
                var stopped = false
                var resolving = false
                val listener = object : NsdManager.DiscoveryListener {
                    override fun onDiscoveryStarted(regType: String) = Unit

                    override fun onServiceFound(service: NsdServiceInfo) {
                        if (resolving || stopped) return
                        resolving = true
                        try {
                            manager.resolveService(
                                service,
                                object : NsdManager.ResolveListener {
                                    override fun onResolveFailed(
                                        serviceInfo: NsdServiceInfo,
                                        errorCode: Int,
                                    ) {
                                        resolving = false
                                    }

                                    override fun onServiceResolved(serviceInfo: NsdServiceInfo) {
                                        stopDiscovery()
                                        if (continuation.isActive) {
                                            continuation.resume(serviceInfo.port)
                                        }
                                    }
                                },
                            )
                        } catch (exc: Exception) {
                            resolving = false
                        }
                    }

                    override fun onServiceLost(service: NsdServiceInfo) = Unit
                    override fun onDiscoveryStopped(serviceType: String) = Unit

                    override fun onStartDiscoveryFailed(serviceType: String, errorCode: Int) {
                        stopDiscovery()
                        if (continuation.isActive) {
                            continuation.resumeWithException(
                                IllegalStateException("NSD discovery failed ($errorCode)"),
                            )
                        }
                    }

                    override fun onStopDiscoveryFailed(serviceType: String, errorCode: Int) = Unit

                    private fun stopDiscovery() {
                        if (stopped) return
                        stopped = true
                        try {
                            manager.stopServiceDiscovery(this)
                        } catch (exc: Exception) {
                            // Already stopped or the callback is no longer registered.
                        }
                    }

                }
                continuation.invokeOnCancellation {
                    try {
                        if (!stopped) {
                            stopped = true
                            manager.stopServiceDiscovery(listener)
                        }
                    } catch (exc: Exception) {
                        // Discovery is already gone.
                    }
                }
                try {
                    manager.discoverServices(serviceType, NsdManager.PROTOCOL_DNS_SD, listener)
                } catch (exc: Exception) {
                    if (continuation.isActive) {
                        continuation.resumeWithException(exc)
                    }
                }
            }
        }
}
