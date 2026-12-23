package io.github.phonelock.android.core

import java.io.ByteArrayOutputStream
import java.security.AlgorithmParameters
import java.security.GeneralSecurityException
import java.security.KeyFactory
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.PrivateKey
import java.security.PublicKey
import java.security.SecureRandom
import java.security.interfaces.ECPrivateKey
import java.security.interfaces.ECPublicKey
import java.security.spec.ECFieldFp
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.security.spec.X509EncodedKeySpec
import javax.crypto.KeyAgreement
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

data class DeviceIdentity(
    val deviceId: String,
    val name: String,
    val kind: String = Protocol.KIND_PHONE,
    val port: Int = Protocol.CONTROL_PORT,
) {
    fun validated(): DeviceIdentity {
        if (!ProtocolValidation.validDeviceId(deviceId) ||
            !ProtocolValidation.validName(name) ||
            !ProtocolValidation.validKind(kind) ||
            port !in 1..65535
        ) {
            throw ProtocolException("invalid local device identity")
        }
        return this
    }
}

/** One hello's fields, with [ephPub] as SubjectPublicKeyInfo DER and [nonce] as raw bytes. */
data class PeerHello(
    val deviceId: String,
    val name: String,
    val kind: String,
    val ephPub: ByteArray,
    val nonce: ByteArray,
)

data class PairMaterial(
    val pairKey: ByteArray,
    val sas: String,
    val transcriptHash: ByteArray,
)

/** Standard JCE primitives; byte layouts follow protocol/PROTOCOL.md exactly. */
object Crypto {
    private val PAIR_TRANSCRIPT_LABEL = "phonelock/v1/pair".toByteArray(Charsets.US_ASCII)
    private val PAIR_KEY_INFO = "phonelock/v1/pair-key".toByteArray(Charsets.US_ASCII)
    private val SAS_INFO_PREFIX = "phonelock/v1/sas".toByteArray(Charsets.US_ASCII)
    private val CONFIRM_LABEL = "phonelock/v1/confirm".toByteArray(Charsets.US_ASCII)
    private val LOCK_LABEL = "phonelock/v1/lock".toByteArray(Charsets.US_ASCII)
    private val RESULT_LABEL = "phonelock/v1/result".toByteArray(Charsets.US_ASCII)
    private val GESTURE_LABEL = "phonelock/v1/gesture".toByteArray(Charsets.US_ASCII)
    private val GESTURE_RESULT_LABEL = "phonelock/v1/gesture-result".toByteArray(Charsets.US_ASCII)
    private val COMMAND_LABEL = "phonelock/v1/command".toByteArray(Charsets.US_ASCII)
    private val COMMAND_RESULT_LABEL = "phonelock/v1/command-result".toByteArray(Charsets.US_ASCII)
    private val RANDOM = SecureRandom()

    private val p256Params: ECParameterSpec by lazy {
        val parameters = AlgorithmParameters.getInstance("EC")
        parameters.init(ECGenParameterSpec("secp256r1"))
        parameters.getParameterSpec(ECParameterSpec::class.java)
    }

    fun lp(data: ByteArray): ByteArray {
        if (data.size < 0) throw ProtocolException("value is too long")
        val out = ByteArray(4 + data.size)
        out[0] = (data.size ushr 24).toByte()
        out[1] = (data.size ushr 16).toByte()
        out[2] = (data.size ushr 8).toByte()
        out[3] = data.size.toByte()
        System.arraycopy(data, 0, out, 4, data.size)
        return out
    }

    fun lpText(value: String): ByteArray = lp(value.toByteArray(Charsets.UTF_8))

    fun sha256(data: ByteArray): ByteArray = MessageDigest.getInstance("SHA-256").digest(data)

    fun randomBytes(size: Int = Protocol.NONCE_BYTES): ByteArray {
        val out = ByteArray(size)
        RANDOM.nextBytes(out)
        return out
    }

    fun generateEphemeralKey(): ECPrivateKey {
        return generateEphemeralKeyPair().private as ECPrivateKey
    }

    fun generateEphemeralKeyPair(): KeyPair {
        return try {
            val generator = KeyPairGenerator.getInstance("EC")
            generator.initialize(ECGenParameterSpec("secp256r1"))
            generator.generateKeyPair()
        } catch (exc: GeneralSecurityException) {
            throw ProtocolException("P-256 key generation unavailable")
        }
    }

    fun publicKeyDer(publicKey: PublicKey): ByteArray = publicKey.encoded

    fun loadPeerPublicKey(der: ByteArray): ECPublicKey {
        if (der.isEmpty() || der.size > 512) {
            throw ProtocolException("invalid peer public key length")
        }
        val key: PublicKey = try {
            KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(der))
        } catch (exc: GeneralSecurityException) {
            throw ProtocolException("invalid peer public key")
        } catch (exc: IllegalArgumentException) {
            throw ProtocolException("invalid peer public key")
        }
        if (key !is ECPublicKey || !isP256(key.params)) {
            throw ProtocolException("peer public key must be P-256")
        }
        return key
    }

    fun ecdh(privateKey: ECPrivateKey, peerDer: ByteArray): ByteArray {
        val peer = loadPeerPublicKey(peerDer)
        return try {
            val agreement = KeyAgreement.getInstance("ECDH")
            agreement.init(privateKey)
            agreement.doPhase(peer, true)
            val shared = agreement.generateSecret()
            if (shared.size != 32) throw ProtocolException("invalid ECDH shared secret length")
            shared
        } catch (exc: GeneralSecurityException) {
            throw ProtocolException("ECDH failed")
        } catch (exc: IllegalStateException) {
            throw ProtocolException("ECDH failed")
        }
    }

    fun hkdfSha256(ikm: ByteArray, salt: ByteArray, info: ByteArray, length: Int): ByteArray {
        if (length < 0 || length > 255 * 32) throw ProtocolException("invalid HKDF length")
        val actualSalt = if (salt.isEmpty()) ByteArray(32) else salt
        val prk = hmacSha256(actualSalt, ikm)
        val out = ByteArray(length)
        var previous = ByteArray(0)
        var offset = 0
        var counter = 1
        while (offset < length) {
            val mac = Mac.getInstance("HmacSHA256")
            mac.init(SecretKeySpec(prk, "HmacSHA256"))
            mac.update(previous)
            mac.update(info)
            mac.update(counter.toByte())
            previous = mac.doFinal()
            val take = minOf(previous.size, length - offset)
            System.arraycopy(previous, 0, out, offset, take)
            offset += take
            counter++
        }
        return out
    }

    fun hmacSha256(key: ByteArray, message: ByteArray): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(key, "HmacSHA256"))
        return mac.doFinal(message)
    }

    fun constantTimeEquals(expected: ByteArray, received: ByteArray): Boolean =
        MessageDigest.isEqual(expected, received)

    fun buildPairTranscript(initiator: PeerHello, responder: PeerHello): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(PAIR_TRANSCRIPT_LABEL)
        for (hello in listOf(initiator, responder)) {
            out.write(lpText(hello.deviceId))
            out.write(lpText(hello.name))
            out.write(lpText(hello.kind))
            out.write(lp(hello.ephPub))
            out.write(lp(hello.nonce))
        }
        return out.toByteArray()
    }

    fun derivePairMaterial(
        sharedSecret: ByteArray,
        initiatorNonce: ByteArray,
        responderNonce: ByteArray,
        transcript: ByteArray,
    ): PairMaterial {
        if (sharedSecret.size != 32) throw ProtocolException("invalid ECDH shared secret length")
        if (initiatorNonce.size != Protocol.NONCE_BYTES || responderNonce.size != Protocol.NONCE_BYTES) {
            throw ProtocolException("invalid nonce length")
        }
        val salt = initiatorNonce + responderNonce
        val pairKey = hkdfSha256(sharedSecret, salt, PAIR_KEY_INFO, 32)
        val transcriptHash = sha256(transcript)
        val sasMaterial = hkdfSha256(sharedSecret, salt, SAS_INFO_PREFIX + transcriptHash, 8)
        val sasNumber = (((sasMaterial[0].toLong() and 0xFF) shl 24) or
            ((sasMaterial[1].toLong() and 0xFF) shl 16) or
            ((sasMaterial[2].toLong() and 0xFF) shl 8) or
            (sasMaterial[3].toLong() and 0xFF)) % 1_000_000L
        return PairMaterial(pairKey, sasNumber.toString().padStart(6, '0'), transcriptHash)
    }

    fun confirmMac(pairKey: ByteArray, transcriptHash: ByteArray): ByteArray =
        hmacSha256(pairKey, CONFIRM_LABEL + lp(transcriptHash))

    fun lockTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
    ): ByteArray = hmacSha256(
        pairKey,
        LOCK_LABEL + lpText(pcId) + lpText(phoneId) + lp(requestId) + lp(challenge),
    )

    fun resultTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        status: String,
    ): ByteArray = hmacSha256(
        pairKey,
        RESULT_LABEL + lpText(pcId) + lpText(phoneId) + lp(requestId) + lp(challenge) + lpText(status),
    )

    fun gestureTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        gesture: String,
    ): ByteArray = hmacSha256(
        pairKey,
        GESTURE_LABEL + lpText(pcId) + lpText(phoneId) + lp(requestId) + lp(challenge) + lpText(gesture),
    )

    fun gestureResultTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        gesture: String,
        status: String,
    ): ByteArray = hmacSha256(
        pairKey,
        GESTURE_RESULT_LABEL +
            lpText(pcId) +
            lpText(phoneId) +
            lp(requestId) +
            lp(challenge) +
            lpText(gesture) +
            lpText(status),
    )

    fun commandTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        scriptHash: ByteArray,
    ): ByteArray = hmacSha256(
        pairKey,
        COMMAND_LABEL +
            lpText(pcId) +
            lpText(phoneId) +
            lp(requestId) +
            lp(challenge) +
            lp(scriptHash),
    )

    fun commandResultTag(
        pairKey: ByteArray,
        pcId: String,
        phoneId: String,
        requestId: ByteArray,
        challenge: ByteArray,
        scriptHash: ByteArray,
        status: String,
        exitCode: Int,
    ): ByteArray = hmacSha256(
        pairKey,
        COMMAND_RESULT_LABEL +
            lpText(pcId) +
            lpText(phoneId) +
            lp(requestId) +
            lp(challenge) +
            lp(scriptHash) +
            lpText(status) +
            lpText(exitCode.toString()),
    )

    private fun isP256(params: ECParameterSpec): Boolean {
        val reference = p256Params
        val field = params.curve.field as? ECFieldFp ?: return false
        val referenceField = reference.curve.field as? ECFieldFp ?: return false
        return field.p == referenceField.p &&
            params.curve.a == reference.curve.a &&
            params.curve.b == reference.curve.b &&
            params.generator.affineX == reference.generator.affineX &&
            params.generator.affineY == reference.generator.affineY &&
            params.order == reference.order &&
            params.cofactor == reference.cofactor
    }
}
