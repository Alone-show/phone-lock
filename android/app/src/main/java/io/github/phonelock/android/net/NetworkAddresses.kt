package io.github.phonelock.android.net

import java.net.Inet4Address
import java.net.NetworkInterface

data class Ipv4Interface(
    val networkInterface: NetworkInterface,
    val address: Inet4Address,
    val broadcast: Inet4Address?,
)

/** All currently usable IPv4 interfaces, excluding loopback and link-local addresses. */
fun activeIpv4Interfaces(): List<Ipv4Interface> {
    val result = mutableListOf<Ipv4Interface>()
    val interfaces = try {
        NetworkInterface.getNetworkInterfaces()
    } catch (exc: Exception) {
        null
    } ?: return result
    while (interfaces.hasMoreElements()) {
        val networkInterface = interfaces.nextElement()
        try {
            if (!networkInterface.isUp || networkInterface.isLoopback) continue
            for (interfaceAddress in networkInterface.interfaceAddresses) {
                val address = interfaceAddress.address
                if (address !is Inet4Address || address.isLoopbackAddress || address.isLinkLocalAddress) continue
                result.add(
                    Ipv4Interface(
                        networkInterface,
                        address,
                        interfaceAddress.broadcast as? Inet4Address,
                    ),
                )
            }
        } catch (_: Exception) {
            // An interface can disappear while we enumerate; skip it.
        }
    }
    return result
}

fun localIpv4Addresses(): List<String> =
    activeIpv4Interfaces().mapNotNull { it.address.hostAddress }.distinct()
