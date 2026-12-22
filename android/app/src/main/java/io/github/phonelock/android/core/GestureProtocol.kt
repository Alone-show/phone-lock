package io.github.phonelock.android.core

import org.json.JSONObject

data class GestureBegin(
    val pcId: String,
    val phoneId: String,
    val requestId: ByteArray,
    val gesture: String,
)

object GestureProtocol {
    val RESULT_STATUSES: Set<String> = setOf(
        Protocol.STATUS_SWIPED,
        Protocol.STATUS_WENT_HOME,
        Protocol.STATUS_RESUMED,
        Protocol.STATUS_NO_PREVIOUS_APP,
        Protocol.STATUS_LAUNCH_FAILED,
        Protocol.STATUS_ACTION_FAILED,
        Protocol.STATUS_ACCESSIBILITY_REQUIRED,
        Protocol.STATUS_GESTURE_FAILED,
    )
    val SUPPORTED_GESTURES: Set<String> = setOf(
        Protocol.GESTURE_SWIPE_UP,
        Protocol.ACTION_BOSS_TOGGLE,
    )

    /** Structural validation only; trust lookup and accessibility checks are done by the caller. */
    fun parseBegin(message: JSONObject): GestureBegin? {
        if (message.opt("type") != "gesture_begin") return null
        val pcId = message.opt("pc_id")
        val phoneId = message.opt("phone_id")
        if (!ProtocolValidation.validDeviceId(pcId) || !ProtocolValidation.validDeviceId(phoneId)) return null
        val requestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return null
        if (requestId.size != Protocol.NONCE_BYTES) return null
        val gesture = message.opt("gesture")
        if (gesture !is String || gesture !in SUPPORTED_GESTURES) return null
        return GestureBegin(pcId as String, phoneId as String, requestId, gesture)
    }

    fun rejectMessage(reason: String = "unknown_peer"): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "gesture_reject")
        .put("reason", reason.take(32).ifEmpty { "unknown_peer" })

    fun challengeMessage(requestId: ByteArray, nonce: ByteArray): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "gesture_challenge")
        .put("request_id", Base64Codec.encode(requestId))
        .put("nonce", Base64Codec.encode(nonce))

    fun validateCommit(
        message: JSONObject,
        expectedRequestId: ByteArray,
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        challenge: ByteArray,
        gesture: String,
    ): Boolean {
        if (message.opt("type") != "gesture_commit") return false
        val receivedRequestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return false
        if (!receivedRequestId.contentEquals(expectedRequestId)) return false
        val receivedTag = Base64Codec.decodeOrNull(message.opt("tag")) ?: return false
        val expectedTag = Crypto.gestureTag(pairKey, pcId, phoneId, expectedRequestId, challenge, gesture)
        return Crypto.constantTimeEquals(expectedTag, receivedTag)
    }

    fun resultMessage(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        gesture: String,
        status: String,
    ): JSONObject {
        if (status !in RESULT_STATUSES) throw ProtocolException("invalid gesture result status")
        val tag = Crypto.gestureResultTag(
            pairKey,
            pcId,
            phoneId,
            requestId,
            challenge,
            gesture,
            status,
        )
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "gesture_result")
            .put("request_id", Base64Codec.encode(requestId))
            .put("gesture", gesture)
            .put("status", status)
            .put("tag", Base64Codec.encode(tag))
    }
}
