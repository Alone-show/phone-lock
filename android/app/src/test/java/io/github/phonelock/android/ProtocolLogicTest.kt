package io.github.phonelock.android

import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.DeviceIdentity
import io.github.phonelock.android.core.DiscoveryProtocol
import io.github.phonelock.android.core.FrameCodec
import io.github.phonelock.android.core.FrameException
import io.github.phonelock.android.core.LockProtocol
import io.github.phonelock.android.core.PairingProtocol
import io.github.phonelock.android.core.PairingReply
import io.github.phonelock.android.core.Protocol
import io.github.phonelock.android.core.ProtocolException
import io.github.phonelock.android.core.ProtocolValidation
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.nio.ByteBuffer
import java.util.concurrent.atomic.AtomicInteger

class ProtocolLogicTest {
    private val identity = DeviceIdentity("phone-self", "测试手机", Protocol.KIND_PHONE, Protocol.CONTROL_PORT)
    private val pc = DeviceIdentity("pc-12345678", "测试电脑", Protocol.KIND_PC, Protocol.CONTROL_PORT)

    @Test
    fun frameRoundTripUsesBigEndianLengthAndUtf8Json() {
        val message = JSONObject()
            .put("v", 1)
            .put("type", "announce")
            .put("name", "你好，电脑")
        val frame = FrameCodec.encode(message)
        val payload = frame.copyOfRange(4, frame.size)
        val declared = ((frame[0].toInt() and 0xFF) shl 24) or
            ((frame[1].toInt() and 0xFF) shl 16) or
            ((frame[2].toInt() and 0xFF) shl 8) or
            (frame[3].toInt() and 0xFF)
        assertEquals(payload.size, declared)
        assertEquals(payload.size, ByteBuffer.wrap(frame, 0, 4).int)
        assertEquals("你好，电脑", FrameCodec.decode(payload).getString("name"))
        assertEquals("你好，电脑", FrameCodec.readFrom(ByteArrayInputStream(frame)).getString("name"))
    }

    @Test
    fun frameSizeBoundaryIsInclusiveAt65536AndRejectsZeroOrLarger() {
        val base = JSONObject().put("v", 1).put("type", "x").put("data", "")
        val baseLength = base.toString().toByteArray(Charsets.UTF_8).size
        val maxPayload = Protocol.MAX_FRAME_BYTES
        base.put("data", "a".repeat(maxPayload - baseLength))
        val payload = base.toString().toByteArray(Charsets.UTF_8)
        assertEquals(maxPayload, payload.size)
        val frame = FrameCodec.encode(base)
        assertEquals(maxPayload + 4, frame.size)
        assertEquals(maxPayload - baseLength, FrameCodec.decode(payload).getString("data").length)

        base.put("data", "a".repeat(maxPayload - baseLength + 1))
        assertThrows(FrameException::class.java) { FrameCodec.encode(base) }
        assertThrows(FrameException::class.java) { FrameCodec.decode(ByteArray(maxPayload + 1) { 'a'.code.toByte() }) }
        assertThrows(FrameException::class.java) { FrameCodec.decode(ByteArray(0)) }
    }

    @Test
    fun streamReaderRejectsInvalidLengthPrefixes() {
        assertThrows(FrameException::class.java) {
            FrameCodec.readFrom(ByteArrayInputStream(byteArrayOf(0, 0, 0, 0)))
        }
        val tooBig = ByteBuffer.allocate(4).putInt(Protocol.MAX_FRAME_BYTES + 1).array()
        assertThrows(FrameException::class.java) { FrameCodec.readFrom(ByteArrayInputStream(tooBig)) }
        val truncated = ByteBuffer.allocate(4).putInt(5).array() + byteArrayOf('{'.code.toByte(), '}'.code.toByte())
        assertThrows(FrameException::class.java) { FrameCodec.readFrom(ByteArrayInputStream(truncated)) }
    }

    @Test
    fun frameDecoderRejectsInvalidJsonVersionTypeAndUtf8() {
        val invalid = listOf(
            "[]".toByteArray(),
            "{\"v\":2,\"type\":\"x\"}".toByteArray(),
            "{\"v\":1}".toByteArray(),
            "{\"v\":1,\"type\":\"\"}".toByteArray(),
            "{\"v\":1,\"type\":7}".toByteArray(),
            "{\"v\":1,\"type\":\"x\"} trailing".toByteArray(),
            "{".toByteArray(),
            byteArrayOf(0x7B, 0xFF.toByte(), 0x7D),
        )
        for (payload in invalid) {
            assertThrows(FrameException::class.java) { FrameCodec.decode(payload) }
        }
        // Unknown fields are ignored and numeric version 1.0 still means v=1.
        val accepted = FrameCodec.decode("{\"v\":1.0,\"type\":\"x\",\"unknown\":{\"a\":[1,2]}}".toByteArray())
        assertEquals("x", accepted.getString("type"))
    }

    @Test
    fun identityValidationFollowsProtocolLimits() {
        assertTrue(ProtocolValidation.validDeviceId("A-Z_0.9"))
        assertTrue(ProtocolValidation.validDeviceId("a".repeat(64)))
        assertFalse(ProtocolValidation.validDeviceId("a".repeat(65)))
        assertFalse(ProtocolValidation.validDeviceId(""))
        assertFalse(ProtocolValidation.validDeviceId("has space"))
        assertFalse(ProtocolValidation.validDeviceId("中文"))
        assertFalse(ProtocolValidation.validDeviceId(null))

        assertTrue(ProtocolValidation.validKind("pc"))
        assertTrue(ProtocolValidation.validKind("phone"))
        assertFalse(ProtocolValidation.validKind("tablet"))
        assertFalse(ProtocolValidation.validKind(null))

        assertTrue(ProtocolValidation.validName("a"))
        assertTrue(ProtocolValidation.validName("中".repeat(21))) // 63 UTF-8 bytes
        assertFalse(ProtocolValidation.validName("中".repeat(22))) // 66 UTF-8 bytes
        assertFalse(ProtocolValidation.validName(""))
        assertFalse(ProtocolValidation.validName("bad\nname"))
        assertFalse(ProtocolValidation.validName("bad\u0000name"))
        assertFalse(ProtocolValidation.validName("bad\u007fname"))
        assertFalse(ProtocolValidation.validName(42))

        assertEquals(3, ProtocolValidation.validPort(3))
        assertNull(ProtocolValidation.validPort(0))
        assertNull(ProtocolValidation.validPort(65536))
        assertNull(ProtocolValidation.validPort(3.5))
        assertNull(ProtocolValidation.validPort("3"))
        assertNull(ProtocolValidation.validPort(true))

        val clipped = ProtocolValidation.clipName("  我的\n电脑  " + "很长".repeat(100))
        assertTrue(ProtocolValidation.validName(clipped))
        assertFalse(clipped.contains('\n'))
        assertTrue(clipped.toByteArray(Charsets.UTF_8).size <= 64)
    }

    @Test
    fun base64IsStrictStandardEncodingWithPadding() {
        val bytes = byteArrayOf(0, 1, 2, 3)
        assertEquals("AAECAw==", Base64Codec.encode(bytes))
        assertArrayEquals(bytes, Base64Codec.decode("AAECAw==", "x"))
        for (bad in listOf("AAECAw", "AAEC Aw==", "AAECAw==\n", "!!!!", "AAECAw=")) {
            assertThrows(ProtocolException::class.java) { Base64Codec.decode(bad, "x") }
            assertNull(Base64Codec.decodeOrNull(bad))
        }
        assertNull(Base64Codec.decodeOrNull(12))
    }

    @Test
    fun helloValidationRejectsMalformedAndSelfHello() {
        val fresh = PairingProtocol.newHello(pc)
        assertNotNull(PairingProtocol.parseHello(fresh.message, identity.deviceId))
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(fresh.message, pc.deviceId)
        }
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(JSONObject(fresh.message.toString()).put("nonce", Base64Codec.encode(ByteArray(15))), identity.deviceId)
        }
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(JSONObject(fresh.message.toString()).put("nonce", "@@@"), identity.deviceId)
        }
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(JSONObject(fresh.message.toString()).put("eph_pub", Base64Codec.encode(ByteArray(10) { 1 })), identity.deviceId)
        }
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(JSONObject(fresh.message.toString()).put("kind", "tablet"), identity.deviceId)
        }
        assertThrows(ProtocolException::class.java) {
            PairingProtocol.parseHello(JSONObject(fresh.message.toString()).put("type", "lock_begin"), identity.deviceId)
        }
    }

    @Test
    fun responderIsNotAvailableWhenForegroundFlagIsFalse() {
        assertEquals("not_available", PairingProtocol.availability(visible = false, busy = false))
        assertEquals("not_available", PairingProtocol.availability(visible = false, busy = true))
        assertEquals("busy", PairingProtocol.availability(visible = true, busy = true))
        assertNull(PairingProtocol.availability(visible = true, busy = false))

        val reject = PairingProtocol.rejectMessage("not_available")
        assertEquals(1, reject.getInt("v"))
        assertEquals("pair_reject", reject.getString("type"))
        assertEquals("not_available", reject.getString("reason"))

        // The responder replies to a hello with pair_reject before ever creating a SAS or key.
        assertEquals("not_available", PairingProtocol.availability(false, false))
        assertFalse(reject.has("mac"))
        assertFalse(reject.has("eph_pub"))
    }

    @Test
    fun peerRejectAndBadConfirmNeverConfirm() {
        val material = Crypto.derivePairMaterial(
            ByteArray(32) { 7 },
            ByteArray(16) { 1 },
            ByteArray(16) { 2 },
            "transcript".toByteArray(),
        )
        val expected = PairingProtocol.expectedConfirmMac(material)

        assertEquals(PairingReply.Rejected("peer_declined"), PairingProtocol.evaluateReply(JSONObject().put("type", "pair_reject").put("reason", "declined"), expected))
        assertEquals(PairingReply.Rejected("timeout"), PairingProtocol.evaluateReply(JSONObject().put("type", "pair_reject").put("reason", "timeout"), expected))
        assertEquals(PairingReply.Rejected("peer_declined"), PairingProtocol.evaluateReply(JSONObject().put("type", "pair_reject"), expected))
        assertEquals(PairingReply.Rejected("x".repeat(32)), PairingProtocol.evaluateReply(JSONObject().put("type", "pair_reject").put("reason", "x".repeat(100)), expected))
        assertEquals(PairingReply.ProtocolError("protocol_error"), PairingProtocol.evaluateReply(JSONObject().put("type", "pair_confirm").put("mac", "!!!"), expected))

        val badMac = expected.copyOf().also { it[0] = (it[0].toInt() xor 0xFF).toByte() }
        assertEquals(
            PairingReply.ProtocolError("auth_failed"),
            PairingProtocol.evaluateReply(JSONObject().put("type", "pair_confirm").put("mac", Base64Codec.encode(badMac)), expected),
        )
        assertEquals(
            PairingReply.ProtocolError("protocol_error"),
            PairingProtocol.evaluateReply(JSONObject().put("type", "lock_result"), expected),
        )
        assertEquals(
            PairingReply.Confirmed,
            PairingProtocol.evaluateReply(JSONObject().put("type", "pair_confirm").put("mac", Base64Codec.encode(expected)), expected),
        )

        // The rejection message itself is bounded/sanitized and carries no key material.
        assertEquals("pair_reject", PairingProtocol.rejectMessage("declined").getString("type"))
        assertEquals(32, PairingProtocol.rejectMessage("x".repeat(100)).getString("reason").length)
        assertEquals("declined", PairingProtocol.rejectMessage("").getString("reason"))
    }

    @Test
    fun lockPreflightChoosesTheRightStatusAndOnlyThenCallsLockNow() {
        val calls = AtomicInteger(0)
        val locked = LockProtocol.resolveStatus(adminActive = true, deviceSecure = true) { calls.incrementAndGet() }
        assertEquals("locked", locked)
        assertEquals(1, calls.get())

        assertEquals(
            "admin_required",
            LockProtocol.resolveStatus(adminActive = false, deviceSecure = true) { calls.incrementAndGet() },
        )
        assertEquals(
            "admin_required",
            LockProtocol.resolveStatus(adminActive = false, deviceSecure = false) { calls.incrementAndGet() },
        )
        assertEquals(
            "insecure_lock",
            LockProtocol.resolveStatus(adminActive = true, deviceSecure = false) { calls.incrementAndGet() },
        )
        assertEquals(1, calls.get()) // never called for a failed pre-flight

        assertEquals(
            "system_denied",
            LockProtocol.resolveStatus(adminActive = true, deviceSecure = true) {
                calls.incrementAndGet()
                throw SecurityException("denied by system")
            },
        )
        assertEquals(2, calls.get())
        assertTrue(LockProtocol.RESULT_STATUSES.containsAll(listOf("locked", "admin_required", "insecure_lock", "system_denied")))
        assertEquals(4, LockProtocol.RESULT_STATUSES.size)
    }

    @Test
    fun discoveryAnnounceRoundTripsAndRejectsBadAnnouncements() {
        val encoded = DiscoveryProtocol.encodeAnnounce(identity)
        val parsed = DiscoveryProtocol.parseAnnounce(encoded, "192.168.1.20", 1234L)
        assertNotNull(parsed)
        assertEquals(identity.deviceId, parsed!!.deviceId)
        assertEquals(identity.name, parsed.name)
        assertEquals(identity.kind, parsed.kind)
        assertEquals(Protocol.CONTROL_PORT, parsed.port)
        assertEquals("192.168.1.20", parsed.host)

        val base = JSONObject(String(encoded, Charsets.UTF_8))
        fun parse(value: JSONObject) = DiscoveryProtocol.parseAnnounce(value.toString().toByteArray(), "192.168.1.20", 1L)
        assertNull(DiscoveryProtocol.parseAnnounce(ByteArray(0), "192.168.1.20", 1L))
        assertNull(DiscoveryProtocol.parseAnnounce(ByteArray(2049) { ' '.code.toByte() }, "192.168.1.20", 1L))
        assertNull(DiscoveryProtocol.parseAnnounce(encoded, "", 1L))
        assertNull(parse(JSONObject(base.toString()).put("v", 2)))
        assertNull(parse(JSONObject(base.toString()).put("type", "pair_hello")))
        val withFractionalPort = base.toString().replace("\"port\":53320", "\"port\":53320.0")
        assertNull(DiscoveryProtocol.parseAnnounce(withFractionalPort.toByteArray(), "192.168.1.20", 1L))
        assertNull(parse(JSONObject(base.toString()).put("port", "53320")))
        assertNull(parse(JSONObject(base.toString()).put("port", 0)))
        assertNull(parse(JSONObject(base.toString()).put("device_id", "bad id")))
        assertNull(parse(JSONObject(base.toString()).put("name", "")))
        assertNull(parse(JSONObject(base.toString()).put("kind", "tablet")))
    }
}
