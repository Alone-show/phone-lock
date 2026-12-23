package io.github.phonelock.android.core

import org.json.JSONObject
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction

data class CommandBegin(
    val pcId: String,
    val phoneId: String,
    val requestId: ByteArray,
    val script: String,
)

object CommandProtocol {
    val RESULT_STATUSES: Set<String> = setOf(
        Protocol.COMMAND_OK,
        Protocol.COMMAND_FAILED,
        Protocol.COMMAND_DISABLED,
        Protocol.COMMAND_ADB_REQUIRED,
        Protocol.COMMAND_BUSY,
        Protocol.COMMAND_TIMEOUT,
        Protocol.COMMAND_EXECUTION_ERROR,
    )

    fun parseBegin(message: JSONObject): CommandBegin? {
        if (message.opt("type") != "command_begin") return null
        val pcId = message.opt("pc_id")
        val phoneId = message.opt("phone_id")
        if (!ProtocolValidation.validDeviceId(pcId) || !ProtocolValidation.validDeviceId(phoneId)) return null
        val requestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return null
        if (requestId.size != Protocol.NONCE_BYTES) return null
        val raw = Base64Codec.decodeOrNull(message.opt("script")) ?: return null
        if (raw.isEmpty() || raw.size > Protocol.COMMAND_MAX_SCRIPT_BYTES) return null
        if (raw.any { it == 0.toByte() }) return null
        val script = decodeStrictUtf8(raw) ?: return null
        if (script.isBlank()) return null
        return CommandBegin(pcId as String, phoneId as String, requestId, script)
    }

    fun rejectMessage(reason: String = "unknown_peer"): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "command_reject")
        .put("reason", reason.take(32).ifEmpty { "unknown_peer" })

    fun challengeMessage(requestId: ByteArray, nonce: ByteArray): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "command_challenge")
        .put("request_id", Base64Codec.encode(requestId))
        .put("nonce", Base64Codec.encode(nonce))

    fun validateCommit(
        message: JSONObject,
        expectedRequestId: ByteArray,
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        challenge: ByteArray,
        scriptHash: ByteArray,
    ): Boolean {
        if (message.opt("type") != "command_commit") return false
        val requestId = Base64Codec.decodeOrNull(message.opt("request_id")) ?: return false
        if (!requestId.contentEquals(expectedRequestId)) return false
        val receivedTag = Base64Codec.decodeOrNull(message.opt("tag")) ?: return false
        val expectedTag = Crypto.commandTag(pairKey, pcId, phoneId, expectedRequestId, challenge, scriptHash)
        return Crypto.constantTimeEquals(expectedTag, receivedTag)
    }

    fun resultMessage(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        scriptHash: ByteArray,
        status: String,
        exitCode: Int,
    ): JSONObject {
        if (status !in RESULT_STATUSES) throw ProtocolException("invalid command result status")
        if (status == Protocol.COMMAND_OK && exitCode != 0) throw ProtocolException("invalid command exit code")
        if (status == Protocol.COMMAND_FAILED && (exitCode <= 0 || exitCode > 255)) {
            throw ProtocolException("invalid command exit code")
        }
        if (status !in setOf(Protocol.COMMAND_OK, Protocol.COMMAND_FAILED) && exitCode != -1) {
            throw ProtocolException("invalid command exit code")
        }
        val tag = Crypto.commandResultTag(
            pairKey,
            pcId,
            phoneId,
            requestId,
            challenge,
            scriptHash,
            status,
            exitCode,
        )
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "command_result")
            .put("request_id", Base64Codec.encode(requestId))
            .put("status", status)
            .put("exit_code", exitCode)
            .put("tag", Base64Codec.encode(tag))
    }

    private fun decodeStrictUtf8(raw: ByteArray): String? = try {
        Charsets.UTF_8.newDecoder()
            .onMalformedInput(CodingErrorAction.REPORT)
            .onUnmappableCharacter(CodingErrorAction.REPORT)
            .decode(ByteBuffer.wrap(raw))
            .toString()
    } catch (exc: CharacterCodingException) {
        null
    }
}
