package io.github.phonelock.android.core

import org.json.JSONObject

data class LockBegin(
    val pcId: String,
    val phoneId: String,
    val requestId: ByteArray,
)

object LockProtocol {
    val RESULT_STATUSES: Set<String> = setOf(
        Protocol.STATUS_LOCKED,
        Protocol.STATUS_ADMIN_REQUIRED,
        Protocol.STATUS_INSECURE_LOCK,
        Protocol.STATUS_SYSTEM_DENIED,
    )

    /** Structural validation only; trust lookup is done by the caller. */
    fun parseBegin(message: JSONObject): LockBegin? {
        if (message.opt("type") != "lock_begin") return null
        val pcId = message.opt("pc_id")
        val phoneId = message.opt("phone_id")
        if (!ProtocolValidation.validDeviceId(pcId) || !ProtocolValidation.validDeviceId(phoneId)) return null
        val requestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return null
        if (requestId.size != Protocol.NONCE_BYTES) return null
        return LockBegin(pcId as String, phoneId as String, requestId)
    }

    fun rejectMessage(reason: String = "unknown_peer"): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "lock_reject")
        .put("reason", reason.take(32).ifEmpty { "unknown_peer" })

    fun challengeMessage(requestId: ByteArray, nonce: ByteArray): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "lock_challenge")
        .put("request_id", Base64Codec.encode(requestId))
        .put("nonce", Base64Codec.encode(nonce))

    /**
     * Constant-time verification of lock_commit. The request id must match the id saved for
     * this connection, and the MAC must cover this pc, phone, request id and fresh challenge.
     */
    fun validateCommit(
        message: JSONObject,
        expectedRequestId: ByteArray,
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        challenge: ByteArray,
    ): Boolean {
        if (message.opt("type") != "lock_commit") return false
        val receivedRequestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return false
        if (!receivedRequestId.contentEquals(expectedRequestId)) return false
        val receivedTag = Base64Codec.decodeOrNull(message.opt("tag")) ?: return false
        val expectedTag = Crypto.lockTag(pairKey, pcId, phoneId, expectedRequestId, challenge)
        return Crypto.constantTimeEquals(expectedTag, receivedTag)
    }

    /** Pre-flight checks required before ever calling lockNow(). */
    fun precheckStatus(adminActive: Boolean, deviceSecure: Boolean): String? = when {
        !adminActive -> Protocol.STATUS_ADMIN_REQUIRED
        !deviceSecure -> Protocol.STATUS_INSECURE_LOCK
        else -> null
    }

    /**
     * Resolve the result status for an authenticated commit. [lockNow] is invoked only after
     * both preconditions pass; any exception it throws becomes system_denied.
     */
    fun resolveStatus(adminActive: Boolean, deviceSecure: Boolean, lockNow: () -> Unit): String {
        val blocked = precheckStatus(adminActive, deviceSecure)
        if (blocked != null) return blocked
        return try {
            lockNow()
            Protocol.STATUS_LOCKED
        } catch (exc: Exception) {
            Protocol.STATUS_SYSTEM_DENIED
        }
    }

    fun resultMessage(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        status: String,
    ): JSONObject {
        if (status !in RESULT_STATUSES) throw ProtocolException("invalid lock result status")
        val tag = Crypto.resultTag(pairKey, pcId, phoneId, requestId, challenge, status)
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "lock_result")
            .put("request_id", Base64Codec.encode(requestId))
            .put("status", status)
            .put("tag", Base64Codec.encode(tag))
    }
}
