package io.github.phonelock.android

import io.github.phonelock.android.core.Base64Codec
import io.github.phonelock.android.core.CommandProtocol
import io.github.phonelock.android.core.Crypto
import io.github.phonelock.android.core.GestureProtocol
import io.github.phonelock.android.core.LockProtocol
import io.github.phonelock.android.core.PairingProtocol
import io.github.phonelock.android.core.PairingReply
import io.github.phonelock.android.core.PeerHello
import io.github.phonelock.android.core.Protocol
import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.math.BigInteger
import java.util.Base64

class ProtocolVectorsTest {
    private val vectors: JSONObject = loadVectors()
    private val pair: JSONObject = vectors.getJSONObject("pair")
    private val lock: JSONObject = vectors.getJSONObject("lock")
    private val gesture: JSONObject = vectors.getJSONObject("gesture")
    private val boss: JSONObject = vectors.getJSONObject("boss")
    private val command: JSONObject = vectors.getJSONObject("command")

    private fun b64(value: String): ByteArray = Base64.getDecoder().decode(value)

    @Test
    fun pairingVectorMatchesEveryIntermediateValue() {
        val i = pair.getJSONObject("initiator")
        val r = pair.getJSONObject("responder")
        val iPriv = P256TestSupport.privateKey(BigInteger(i.getString("private_scalar_hex"), 16))
        val rPriv = P256TestSupport.privateKey(BigInteger(r.getString("private_scalar_hex"), 16))
        val iPub = P256TestSupport.publicKey(BigInteger(i.getString("private_scalar_hex"), 16))
        val rPub = P256TestSupport.publicKey(BigInteger(r.getString("private_scalar_hex"), 16))

        // eph_pub: the published SPKI DER must be the public point of the published scalar.
        assertEquals(i.getString("eph_pub"), Base64Codec.encode(iPub.encoded))
        assertEquals(r.getString("eph_pub"), Base64Codec.encode(rPub.encoded))

        // shared_secret: P-256 ECDH x-coordinate, identical from both sides.
        val sharedI = Crypto.ecdh(iPriv, rPub.encoded)
        val sharedR = Crypto.ecdh(rPriv, iPub.encoded)
        assertEquals(pair.getString("shared_secret_b64"), Base64Codec.encode(sharedI))
        assertArrayEquals(sharedI, sharedR)

        val iNonce = b64(i.getString("nonce"))
        val rNonce = b64(r.getString("nonce"))
        val iHello = PeerHello(i.getString("device_id"), i.getString("name"), i.getString("kind"), iPub.encoded, iNonce)
        val rHello = PeerHello(r.getString("device_id"), r.getString("name"), r.getString("kind"), rPub.encoded, rNonce)

        val transcript = Crypto.buildPairTranscript(iHello, rHello)
        val transcriptHash = Crypto.sha256(transcript)
        assertEquals(pair.getString("transcript_sha256_b64"), Base64Codec.encode(transcriptHash))

        val material = Crypto.derivePairMaterial(sharedI, iNonce, rNonce, transcript)
        assertEquals(pair.getString("pair_key_b64"), Base64Codec.encode(material.pairKey))
        assertEquals("482172", material.sas)
        assertEquals(pair.getString("sas"), material.sas)
        assertArrayEquals(transcriptHash, material.transcriptHash)
        assertEquals(pair.getString("confirm_mac_b64"), Base64Codec.encode(Crypto.confirmMac(material.pairKey, transcriptHash)))

        // The same material is reached through the production role-aware helper on both sides.
        val responderMaterial = pairMaterialFromBothSides(iPriv, rPriv, iHello, rHello)
        assertArrayEquals(material.pairKey, responderMaterial.pairKey)
        assertEquals(material.sas, responderMaterial.sas)

        val expectedMac = PairingProtocol.expectedConfirmMac(material)
        assertEquals(
            PairingReply.Confirmed,
            PairingProtocol.evaluateReply(PairingProtocol.confirmMessage(expectedMac), expectedMac),
        )
    }

    private fun pairMaterialFromBothSides(
        iPriv: java.security.interfaces.ECPrivateKey,
        rPriv: java.security.interfaces.ECPrivateKey,
        iHello: PeerHello,
        rHello: PeerHello,
    ): io.github.phonelock.android.core.PairMaterial {
        val initiator = PairingProtocol.buildPairMaterial(iPriv, iHello, rHello, ownIsInitiator = true)
        val responder = PairingProtocol.buildPairMaterial(rPriv, rHello, iHello, ownIsInitiator = false)
        assertEquals(initiator.sas, responder.sas)
        assertArrayEquals(initiator.transcriptHash, responder.transcriptHash)
        assertArrayEquals(initiator.pairKey, responder.pairKey)
        return initiator
    }

    @Test
    fun lockTagsAndAllFourResultTagsMatchTheVector() {
        val key = b64(lock.getString("pair_key_b64"))
        val pcId = lock.getString("pc_id")
        val phoneId = lock.getString("phone_id")
        val requestId = b64(lock.getString("request_id_b64"))
        val challenge = b64(lock.getString("challenge_b64"))

        assertEquals(
            lock.getString("lock_tag_b64"),
            Base64Codec.encode(Crypto.lockTag(key, pcId, phoneId, requestId, challenge)),
        )
        val resultTags = lock.getJSONObject("result_tags_b64")
        val statuses = listOf(
            Protocol.STATUS_LOCKED,
            Protocol.STATUS_ADMIN_REQUIRED,
            Protocol.STATUS_INSECURE_LOCK,
            Protocol.STATUS_SYSTEM_DENIED,
        )
        for (status in statuses) {
            val expected = resultTags.getString(status)
            assertEquals(
                expected,
                Base64Codec.encode(Crypto.resultTag(key, pcId, phoneId, requestId, challenge, status)),
            )
            val result = LockProtocol.resultMessage(key, pcId, phoneId, requestId, challenge, status)
            assertEquals("lock_result", result.getString("type"))
            assertEquals(status, result.getString("status"))
            assertEquals(lock.getString("request_id_b64"), result.getString("request_id"))
            assertEquals(expected, result.getString("tag"))
        }
    }

    @Test
    fun gestureTagsAndAllResultTagsMatchTheVector() {
        val key = b64(gesture.getString("pair_key_b64"))
        val pcId = gesture.getString("pc_id")
        val phoneId = gesture.getString("phone_id")
        val requestId = b64(gesture.getString("request_id_b64"))
        val challenge = b64(gesture.getString("challenge_b64"))
        val name = gesture.getString("gesture")

        assertEquals(
            gesture.getString("gesture_tag_b64"),
            Base64Codec.encode(Crypto.gestureTag(key, pcId, phoneId, requestId, challenge, name)),
        )
        val resultTags = gesture.getJSONObject("result_tags_b64")
        val statuses = resultTags.keys()
        while (statuses.hasNext()) {
            val status = statuses.next()
            val expected = resultTags.getString(status)
            assertEquals(
                expected,
                Base64Codec.encode(
                    Crypto.gestureResultTag(key, pcId, phoneId, requestId, challenge, name, status)
                ),
            )
            val result = GestureProtocol.resultMessage(
                key,
                pcId,
                phoneId,
                requestId,
                challenge,
                name,
                status,
            )
            assertEquals("gesture_result", result.getString("type"))
            assertEquals(status, result.getString("status"))
            assertEquals(name, result.getString("gesture"))
            assertEquals(expected, result.getString("tag"))
        }
    }

    @Test
    fun bossTagsAndAllResultTagsMatchTheVector() {
        val key = b64(boss.getString("pair_key_b64"))
        val pcId = boss.getString("pc_id")
        val phoneId = boss.getString("phone_id")
        val requestId = b64(boss.getString("request_id_b64"))
        val challenge = b64(boss.getString("challenge_b64"))
        val name = boss.getString("gesture")

        assertEquals("boss_toggle", name)
        assertEquals(
            boss.getString("gesture_tag_b64"),
            Base64Codec.encode(Crypto.gestureTag(key, pcId, phoneId, requestId, challenge, name)),
        )
        val resultTags = boss.getJSONObject("result_tags_b64")
        val statuses = resultTags.keys()
        while (statuses.hasNext()) {
            val status = statuses.next()
            val expected = resultTags.getString(status)
            assertEquals(
                expected,
                Base64Codec.encode(
                    Crypto.gestureResultTag(key, pcId, phoneId, requestId, challenge, name, status)
                ),
            )
            val result = GestureProtocol.resultMessage(
                key,
                pcId,
                phoneId,
                requestId,
                challenge,
                name,
                status,
            )
            assertEquals("gesture_result", result.getString("type"))
            assertEquals(status, result.getString("status"))
            assertEquals(name, result.getString("gesture"))
            assertEquals(expected, result.getString("tag"))
        }
    }

    @Test
    fun lockCommitAcceptsOnlyTheExactAuthenticatedVector() {
        val key = b64(lock.getString("pair_key_b64"))
        val pcId = lock.getString("pc_id")
        val phoneId = lock.getString("phone_id")
        val requestId = b64(lock.getString("request_id_b64"))
        val challenge = b64(lock.getString("challenge_b64"))
        val tag = lock.getString("lock_tag_b64")

        val begin = JSONObject()
            .put("v", 1)
            .put("type", "lock_begin")
            .put("pc_id", pcId)
            .put("phone_id", phoneId)
            .put("request_id", lock.getString("request_id_b64"))
        val parsed = LockProtocol.parseBegin(begin)
        assertNotNull(parsed)
        assertEquals(pcId, parsed!!.pcId)
        assertEquals(phoneId, parsed.phoneId)
        assertArrayEquals(requestId, parsed.requestId)

        fun commit(tagValue: String = tag, requestValue: String = lock.getString("request_id_b64")) =
            JSONObject()
                .put("v", 1)
                .put("type", "lock_commit")
                .put("request_id", requestValue)
                .put("tag", tagValue)

        assertTrue(LockProtocol.validateCommit(commit(), requestId, key, pcId, phoneId, challenge))

        val wrongTag = b64(tag).also { it[0] = (it[0].toInt() xor 0xFF).toByte() }
        assertFalse(LockProtocol.validateCommit(commit(tagValue = Base64Codec.encode(wrongTag)), requestId, key, pcId, phoneId, challenge))
        assertFalse(LockProtocol.validateCommit(commit(tagValue = "not-base64!"), requestId, key, pcId, phoneId, challenge))
        assertFalse(LockProtocol.validateCommit(commit(requestValue = Base64Codec.encode(ByteArray(16) { 9 })), requestId, key, pcId, phoneId, challenge))
        assertFalse(LockProtocol.validateCommit(commit(), requestId, key, pcId, phoneId, ByteArray(16) { 7 }))
        assertFalse(LockProtocol.validateCommit(commit(), requestId, key, "pc-other", phoneId, challenge))
        assertFalse(LockProtocol.validateCommit(JSONObject().put("v", 1).put("type", "lock_challenge"), requestId, key, pcId, phoneId, challenge))
        assertFalse(
            LockProtocol.validateCommit(
                JSONObject()
                    .put("v", 1)
                    .put("type", "lock_commit")
                    .put("request_id", lock.getString("request_id_b64"))
                    .put("tag", 12),
                requestId,
                key,
                pcId,
                phoneId,
                challenge,
            ),
        )
    }

    @Test
    fun lockBeginRejectsMalformedFields() {
        assertNull(LockProtocol.parseBegin(JSONObject().put("v", 1).put("type", "lock_hello")))
        assertNull(LockProtocol.parseBegin(JSONObject().put("v", 1).put("type", "lock_begin")))
        assertNull(
            LockProtocol.parseBegin(
                JSONObject()
                    .put("type", "lock_begin")
                    .put("pc_id", "pc")
                    .put("phone_id", "phone")
                    .put("request_id", Base64Codec.encode(ByteArray(15))),
            ),
        )
        assertNull(
            LockProtocol.parseBegin(
                JSONObject()
                    .put("type", "lock_begin")
                    .put("pc_id", "pc")
                    .put("phone_id", "phone")
                    .put("request_id", "@@@@"),
            ),
        )
        // A valid but foreign phone_id parses; the handler is responsible for lock_reject unknown_peer.
        val foreign = LockProtocol.parseBegin(
            JSONObject()
                .put("type", "lock_begin")
                .put("pc_id", "pc-123")
                .put("phone_id", "phone-other")
                .put("request_id", Base64Codec.encode(ByteArray(16))),
        )
        assertNotNull(foreign)
    }

    @Test
    fun commandTagsAndResultTagsMatchTheVector() {
        val key = b64(command.getString("pair_key_b64"))
        val pcId = command.getString("pc_id")
        val phoneId = command.getString("phone_id")
        val requestId = b64(command.getString("request_id_b64"))
        val challenge = b64(command.getString("challenge_b64"))
        val script = command.getString("script").toByteArray(Charsets.UTF_8)
        assertEquals(command.getString("script_b64"), Base64Codec.encode(script))
        assertEquals(
            command.getString("script_sha256_b64"),
            Base64Codec.encode(Crypto.sha256(script)),
        )
        assertEquals(
            command.getString("command_tag_b64"),
            Base64Codec.encode(
                Crypto.commandTag(key, pcId, phoneId, requestId, challenge, Crypto.sha256(script))
            ),
        )
        val results = command.getJSONObject("result_tags")
        val labels = results.keys()
        while (labels.hasNext()) {
            val label = labels.next()
            val parts = label.split(":", limit = 2)
            val status = parts[0]
            val exitCode = parts.getOrNull(1)?.toInt() ?: -1
            val message = CommandProtocol.resultMessage(
                key,
                pcId,
                phoneId,
                requestId,
                challenge,
                Crypto.sha256(script),
                status,
                exitCode,
            )
            assertEquals("command_result", message.getString("type"))
            assertEquals(status, message.getString("status"))
            assertEquals(exitCode, message.getInt("exit_code"))
            assertEquals(results.getString(label), message.getString("tag"))
        }
    }

    @Test
    fun commandBeginParsesValidScriptAndRejectsOversizedOrNulScript() {
        fun begin(script: ByteArray) = JSONObject()
            .put("type", "command_begin")
            .put("pc_id", "pc-123")
            .put("phone_id", "phone-123")
            .put("request_id", Base64Codec.encode(ByteArray(16)))
            .put("script", Base64Codec.encode(script))

        val parsed = CommandProtocol.parseBegin(begin("echo 中文\n".toByteArray(Charsets.UTF_8)))
        assertNotNull(parsed)
        assertEquals("echo 中文\n", parsed!!.script)
        assertNull(CommandProtocol.parseBegin(begin("x".repeat(Protocol.COMMAND_MAX_SCRIPT_BYTES + 1).toByteArray())))
        assertNull(CommandProtocol.parseBegin(begin(byteArrayOf(101, 99, 104, 111, 0))))
        assertNull(CommandProtocol.parseBegin(begin(byteArrayOf(0x20, 0x0a))))
    }

    private fun loadVectors(): JSONObject {
        val stream = javaClass.classLoader!!.getResourceAsStream("test-vectors.json")
            ?: error("shared test-vectors.json was not on the unit-test classpath")
        val text = stream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        return JSONObject(text)
    }
}
