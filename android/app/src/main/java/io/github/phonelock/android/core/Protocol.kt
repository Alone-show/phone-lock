package io.github.phonelock.android.core

import org.json.JSONException
import org.json.JSONObject
import org.json.JSONTokener
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.charset.CharacterCodingException
import java.nio.charset.CodingErrorAction
import java.util.Base64

/** All wire-level constants from protocol/PROTOCOL.md. */
object Protocol {
    const val VERSION = 1

    const val DISCOVERY_PORT = 53319
    const val CONTROL_PORT = 53320
    const val MULTICAST_GROUP = "224.0.0.167"

    const val ANNOUNCE_INTERVAL_MS = 2_000L
    const val PEER_TIMEOUT_MS = 8_000L

    const val MAX_FRAME_BYTES = 65_536
    const val MAX_DEVICE_ID_CHARS = 64
    const val MAX_NAME_BYTES = 64
    const val NONCE_BYTES = 16

    const val PAIR_TIMEOUT_MS = 60_000L
    const val PAIR_CONNECT_TIMEOUT_MS = 5_000L
    const val LOCK_TIMEOUT_MS = 5_000L
    const val LOCK_CONNECT_TIMEOUT_MS = 3_000L
    const val GESTURE_TIMEOUT_MS = 5_000L
    const val ACCESSIBILITY_CONNECT_WAIT_MS = 1_500L
    const val COMMAND_MAX_SCRIPT_BYTES = 8 * 1024
    const val COMMAND_TIMEOUT_MS = 20_000L

    const val KIND_PC = "pc"
    const val KIND_PHONE = "phone"

    const val STATUS_LOCKED = "locked"
    const val STATUS_ADMIN_REQUIRED = "admin_required"
    const val STATUS_INSECURE_LOCK = "insecure_lock"
    const val STATUS_SYSTEM_DENIED = "system_denied"

    const val GESTURE_SWIPE_UP = "swipe_up"
    const val ACTION_BOSS_TOGGLE = "boss_toggle"
    const val STATUS_SWIPED = "swiped"
    const val STATUS_WENT_HOME = "went_home"
    const val STATUS_RESUMED = "resumed"
    const val STATUS_NO_PREVIOUS_APP = "no_previous_app"
    const val STATUS_LAUNCH_FAILED = "launch_failed"
    const val STATUS_ACTION_FAILED = "action_failed"
    const val STATUS_ACCESSIBILITY_REQUIRED = "accessibility_required"
    const val STATUS_GESTURE_FAILED = "gesture_failed"

    const val COMMAND_OK = "ok"
    const val COMMAND_FAILED = "failed"
    const val COMMAND_DISABLED = "commands_disabled"
    const val COMMAND_ADB_REQUIRED = "adb_required"
    const val COMMAND_BUSY = "busy"
    const val COMMAND_TIMEOUT = "timeout"
    const val COMMAND_EXECUTION_ERROR = "execution_error"
}

class ProtocolException(message: String) : Exception(message)

open class FrameException(message: String) : Exception(message)

class FrameClosedException(message: String) : FrameException(message)

/** 4-byte big-endian length prefix plus a UTF-8 JSON object, 1..65536 payload bytes. */
object FrameCodec {
    fun encode(message: JSONObject): ByteArray {
        val payload: ByteArray = try {
            message.toString().toByteArray(Charsets.UTF_8)
        } catch (exc: Exception) {
            throw FrameException("message is not JSON serializable")
        }
        if (payload.isEmpty() || payload.size > Protocol.MAX_FRAME_BYTES) {
            throw FrameException("frame size ${payload.size} is outside 1..${Protocol.MAX_FRAME_BYTES}")
        }
        val frame = ByteArray(4 + payload.size)
        frame[0] = (payload.size ushr 24).toByte()
        frame[1] = (payload.size ushr 16).toByte()
        frame[2] = (payload.size ushr 8).toByte()
        frame[3] = payload.size.toByte()
        System.arraycopy(payload, 0, frame, 4, payload.size)
        return frame
    }

    fun writeTo(output: OutputStream, message: JSONObject) {
        output.write(encode(message))
        output.flush()
    }

    fun readFrom(input: InputStream): JSONObject {
        val header = readFully(input, 4)
        val length = ((header[0].toInt() and 0xFF) shl 24) or
            ((header[1].toInt() and 0xFF) shl 16) or
            ((header[2].toInt() and 0xFF) shl 8) or
            (header[3].toInt() and 0xFF)
        if (length < 1 || length > Protocol.MAX_FRAME_BYTES) {
            throw FrameException("frame length $length is invalid")
        }
        val payload = readFully(input, length)
        return decode(payload)
    }

    fun decode(payload: ByteArray): JSONObject {
        if (payload.isEmpty() || payload.size > Protocol.MAX_FRAME_BYTES) {
            throw FrameException("frame size is outside the allowed range")
        }
        val text: String = try {
            Charsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(payload))
                .toString()
        } catch (exc: CharacterCodingException) {
            throw FrameException("frame is not valid UTF-8")
        }

        val tokener = JSONTokener(text)
        val value: Any = try {
            tokener.nextValue()
        } catch (exc: JSONException) {
            throw FrameException("frame is not valid JSON")
        }
        if (value !is JSONObject) {
            throw FrameException("frame must contain a JSON object")
        }
        try {
            if (tokener.nextClean() != '\u0000') {
                throw FrameException("frame contains trailing data")
            }
        } catch (exc: JSONException) {
            throw FrameException("frame is not valid JSON")
        }

        val version = value.opt("v")
        if (version !is Number || version.toDouble() != 1.0) {
            throw FrameException("unsupported protocol version")
        }
        val type = value.opt("type")
        if (type !is String || type.isEmpty()) {
            throw FrameException("message has no type")
        }
        return value
    }

    private fun readFully(input: InputStream, size: Int): ByteArray {
        val buffer = ByteArray(size)
        var read = 0
        while (read < size) {
            val count = try {
                input.read(buffer, read, size - read)
            } catch (exc: java.net.SocketTimeoutException) {
                throw exc
            } catch (exc: java.io.IOException) {
                throw exc
            }
            if (count < 0) {
                throw FrameClosedException("connection closed while reading a frame")
            }
            read += count
        }
        return buffer
    }
}

object ProtocolValidation {
    private val DEVICE_ID = Regex("^[A-Za-z0-9._-]{1,64}$")
    private val WHITESPACE = Regex("\\s+")

    fun validDeviceId(value: Any?): Boolean =
        value is String && value.length <= Protocol.MAX_DEVICE_ID_CHARS && DEVICE_ID.matches(value)

    fun validKind(value: Any?): Boolean =
        value == Protocol.KIND_PC || value == Protocol.KIND_PHONE

    fun validName(value: Any?): Boolean {
        if (value !is String || value.isEmpty()) return false
        var index = 0
        while (index < value.length) {
            val char = value[index]
            if (char.code < 0x20 || char.code == 0x7F) return false
            if (Character.isHighSurrogate(char)) {
                if (index + 1 >= value.length || !Character.isLowSurrogate(value[index + 1])) return false
                index += 2
                continue
            }
            if (Character.isLowSurrogate(char)) return false
            index++
        }
        val size = value.toByteArray(Charsets.UTF_8).size
        return size in 1..Protocol.MAX_NAME_BYTES
    }

    /** Port must be a JSON integer (not a fractional number or boolean) in 1..65535. */
    fun validPort(value: Any?): Int? = when (value) {
        is Int -> value.takeIf { it in 1..65535 }
        is Long -> value.takeIf { it in 1L..65535L }?.toInt()
        else -> null
    }

    /** Single-line, non-empty, at most [limit] UTF-8 bytes; mirrors the desktop's clip_utf8 helper. */
    fun clipName(value: String?, limit: Int = Protocol.MAX_NAME_BYTES): String {
        if (value.isNullOrEmpty()) return "Unnamed"
        val normalized = value.trim().replace(WHITESPACE, " ")
        val out = StringBuilder()
        var used = 0
        for (raw in normalized.codePoints().toArray()) {
            val codePoint = when {
                raw in 0xD800..0xDFFF -> ' '.code
                raw < 0x20 || raw == 0x7F || Character.isISOControl(raw) -> ' '.code
                else -> raw
            }
            val chunk = String(Character.toChars(codePoint))
            val size = chunk.toByteArray(Charsets.UTF_8).size
            if (used + size > limit) break
            out.append(chunk)
            used += size
        }
        return out.toString().trim().replace(WHITESPACE, " ").ifEmpty { "Unnamed" }
    }
}

object Base64Codec {
    fun encode(bytes: ByteArray): String = Base64.getEncoder().encodeToString(bytes)

    /** Strict standard Base64 with padding, as required by the protocol. */
    fun decode(value: Any?, field: String): ByteArray {
        if (value !is String) throw ProtocolException("$field must be a base64 string")
        if (!isStrictStandardBase64(value)) throw ProtocolException("$field is not valid base64")
        return try {
            Base64.getDecoder().decode(value)
        } catch (exc: IllegalArgumentException) {
            throw ProtocolException("$field is not valid base64")
        }
    }

    fun decodeOrNull(value: Any?): ByteArray? = try {
        decode(value, "value")
    } catch (exc: ProtocolException) {
        null
    }

    /** java.util.Base64's basic decoder is lenient about missing padding; the protocol is not. */
    private fun isStrictStandardBase64(value: String): Boolean {
        if (value.length % 4 != 0) return false
        for (index in value.indices) {
            val char = value[index]
            if (char == '=') {
                val padding = value.length - index
                if (padding !in 1..2) return false
                for (tail in index until value.length) {
                    if (value[tail] != '=') return false
                }
                return true
            }
            val valid = char in 'A'..'Z' || char in 'a'..'z' || char in '0'..'9' || char == '+' || char == '/'
            if (!valid) return false
        }
        return true
    }
}
