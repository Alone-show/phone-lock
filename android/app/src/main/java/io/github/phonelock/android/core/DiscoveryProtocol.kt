package io.github.phonelock.android.core

import org.json.JSONException
import org.json.JSONObject
import org.json.JSONTokener
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction

data class DiscoveredPeer(
    val deviceId: String,
    val name: String,
    val kind: String,
    val host: String,
    val port: Int,
    val lastSeenMs: Long,
)

/** Unauthenticated UDP discovery. Announcements only locate devices; they never grant trust. */
object DiscoveryProtocol {
    private const val MAX_ANNOUNCE_BYTES = 2048

    fun announceMessage(identity: DeviceIdentity): JSONObject {
        identity.validated()
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "announce")
            .put("device_id", identity.deviceId)
            .put("name", identity.name)
            .put("kind", identity.kind)
            .put("port", identity.port)
    }

    fun encodeAnnounce(identity: DeviceIdentity): ByteArray =
        announceMessage(identity).toString().toByteArray(Charsets.UTF_8)

    fun parseAnnounce(data: ByteArray, host: String, nowMs: Long): DiscoveredPeer? {
        if (data.isEmpty() || data.size > MAX_ANNOUNCE_BYTES || host.isEmpty()) return null
        val text: String = try {
            Charsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(data))
                .toString()
        } catch (exc: CharacterCodingException) {
            return null
        }
        val tokener = JSONTokener(text)
        val value: Any = try {
            tokener.nextValue()
        } catch (exc: JSONException) {
            return null
        }
        if (value !is JSONObject) return null
        try {
            if (tokener.nextClean() != '\u0000') return null
        } catch (exc: JSONException) {
            return null
        }
        val version = value.opt("v")
        if (version !is Number || version.toDouble() != 1.0) return null
        if (value.opt("type") != "announce") return null
        val deviceId = value.opt("device_id")
        val name = value.opt("name")
        val kind = value.opt("kind")
        if (!ProtocolValidation.validDeviceId(deviceId) ||
            !ProtocolValidation.validName(name) ||
            !ProtocolValidation.validKind(kind)
        ) {
            return null
        }
        val port = ProtocolValidation.validPort(value.opt("port")) ?: return null
        return DiscoveredPeer(
            deviceId = deviceId as String,
            name = name as String,
            kind = kind as String,
            host = host,
            port = port,
            lastSeenMs = nowMs,
        )
    }
}
