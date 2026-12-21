package io.github.phonelock.android.data

import android.content.SharedPreferences
import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.core.ProtocolValidation
import org.json.JSONArray
import org.json.JSONObject

data class PairedPeer(
    val deviceId: String,
    val name: String,
    val kind: String,
    val pairKeyBase64: String,
) {
    fun pairKey(): ByteArray = Base64Codec.decode(pairKeyBase64, "pair_key")
}

/**
 * Trust records live only in the app's private SharedPreferences. Backups and device transfer
 * are disabled in the manifest, and no record is written until pairing has been fully verified.
 */
class PairingStore(private val prefs: SharedPreferences) {
    private val lock = Any()

    fun all(): List<PairedPeer> = synchronized(lock) { readLocked() }

    fun find(deviceId: String): PairedPeer? = synchronized(lock) {
        readLocked().firstOrNull { it.deviceId == deviceId }
    }

    /** Insert or replace the key for the same peer id. Returns true only if the write committed. */
    fun upsert(peer: PairedPeer): Boolean = synchronized(lock) {
        if (!valid(peer)) return false
        val kept = readLocked().filterNot { it.deviceId == peer.deviceId } + peer
        writeLocked(kept)
    }

    fun remove(deviceId: String): Boolean = synchronized(lock) {
        val current = readLocked()
        val kept = current.filterNot { it.deviceId == deviceId }
        if (kept.size == current.size) return true
        writeLocked(kept)
    }

    private fun valid(peer: PairedPeer): Boolean {
        if (!ProtocolValidation.validDeviceId(peer.deviceId) ||
            !ProtocolValidation.validName(peer.name) ||
            !ProtocolValidation.validKind(peer.kind)
        ) {
            return false
        }
        val key = Base64Codec.decodeOrNull(peer.pairKeyBase64) ?: return false
        return key.size == 32
    }

    private fun readLocked(): List<PairedPeer> {
        val raw = prefs.getString(KEY_PAIRS, null) ?: return emptyList()
        val array = try {
            JSONArray(raw)
        } catch (exc: Exception) {
            return emptyList()
        }
        val byId = LinkedHashMap<String, PairedPeer>()
        for (index in 0 until array.length()) {
            val objectValue = array.optJSONObject(index) ?: continue
            val peer = fromJson(objectValue) ?: continue
            byId[peer.deviceId] = peer
        }
        return byId.values.toList()
    }

    private fun fromJson(objectValue: JSONObject): PairedPeer? {
        val deviceId = objectValue.opt("device_id")
        val name = objectValue.opt("name")
        val kind = objectValue.opt("kind")
        val pairKey = objectValue.opt("pair_key")
        if (!ProtocolValidation.validDeviceId(deviceId) ||
            !ProtocolValidation.validName(name) ||
            !ProtocolValidation.validKind(kind) ||
            pairKey !is String
        ) {
            return null
        }
        val decoded = Base64Codec.decodeOrNull(pairKey) ?: return null
        if (decoded.size != 32) return null
        return PairedPeer(deviceId as String, name as String, kind as String, Base64Codec.encode(decoded))
    }

    private fun writeLocked(peers: List<PairedPeer>): Boolean {
        val array = JSONArray()
        for (peer in peers) {
            array.put(
                JSONObject()
                    .put("device_id", peer.deviceId)
                    .put("name", peer.name)
                    .put("kind", peer.kind)
                    .put("pair_key", peer.pairKeyBase64),
            )
        }
        return prefs.edit().putString(KEY_PAIRS, array.toString()).commit()
    }

    private companion object {
        const val KEY_PAIRS = "paired_peers_v1"
    }
}
