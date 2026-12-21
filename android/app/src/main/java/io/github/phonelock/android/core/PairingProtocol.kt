package io.github.phonelock.android.core

import org.json.JSONObject
import java.security.interfaces.ECPrivateKey
import java.security.interfaces.ECPublicKey

enum class PairDirection { INITIATED, INCOMING }

data class NewHello(
    val privateKey: ECPrivateKey,
    val publicKey: ECPublicKey,
    val hello: PeerHello,
    val message: JSONObject,
)

data class DecodedHello(
    val hello: PeerHello,
    val publicKey: ECPublicKey,
)

/** Result of examining the peer's one reply after hello: confirm, reject, or malformed. */
sealed interface PairingReply {
    data object Confirmed : PairingReply
    data class Rejected(val reason: String) : PairingReply
    data class ProtocolError(val reason: String, val sendReject: Boolean = true) : PairingReply
    data class ConnectionFailure(val error: String) : PairingReply
}

sealed class PairingOutcome {
    abstract val direction: PairDirection

    data class Success(
        val peer: PeerHello,
        val pairKey: ByteArray,
        val sas: String,
        override val direction: PairDirection,
    ) : PairingOutcome()

    data class Failure(
        val error: String,
        override val direction: PairDirection,
    ) : PairingOutcome()
}

object PairingProtocol {
    fun availability(visible: Boolean, busy: Boolean): String? = when {
        !visible -> "not_available"
        busy -> "busy"
        else -> null
    }

    fun rejectMessage(reason: String): JSONObject {
        val safe = reason.take(32).ifEmpty { "declined" }
        return JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "pair_reject")
            .put("reason", safe)
    }

    /** The responder reads availability before parsing/answering the hello so no SAS is exposed. */
    fun normalizePeerReject(reason: Any?): String {
        val text = (reason as? String)?.take(32)?.takeIf { it.isNotEmpty() } ?: "declined"
        return if (text == "declined") "peer_declined" else text
    }

    fun newHello(identity: DeviceIdentity): NewHello {
        identity.validated()
        val pair = Crypto.generateEphemeralKeyPair()
        val privateKey = pair.private as ECPrivateKey
        val publicKey = pair.public as ECPublicKey
        val ephPub = Crypto.publicKeyDer(publicKey)
        val nonce = Crypto.randomBytes(Protocol.NONCE_BYTES)
        val hello = PeerHello(identity.deviceId, identity.name, identity.kind, ephPub, nonce)
        val message = JSONObject()
            .put("v", Protocol.VERSION)
            .put("type", "pair_hello")
            .put("device_id", hello.deviceId)
            .put("name", hello.name)
            .put("kind", hello.kind)
            .put("eph_pub", Base64Codec.encode(ephPub))
            .put("nonce", Base64Codec.encode(nonce))
        return NewHello(privateKey, publicKey, hello, message)
    }

    fun parseHello(message: JSONObject, ownDeviceId: String): DecodedHello {
        if (message.opt("type") != "pair_hello") throw ProtocolException("protocol_error")
        val deviceId = message.opt("device_id")
        val name = message.opt("name")
        val kind = message.opt("kind")
        if (!ProtocolValidation.validDeviceId(deviceId) ||
            !ProtocolValidation.validName(name) ||
            !ProtocolValidation.validKind(kind)
        ) {
            throw ProtocolException("protocol_error")
        }
        if (deviceId == ownDeviceId) throw ProtocolException("self_pair")
        val ephPub = Base64Codec.decode(message.opt("eph_pub"), "eph_pub")
        val nonce = Base64Codec.decode(message.opt("nonce"), "nonce")
        if (nonce.size != Protocol.NONCE_BYTES || ephPub.isEmpty() || ephPub.size > 512) {
            throw ProtocolException("protocol_error")
        }
        val publicKey = Crypto.loadPeerPublicKey(ephPub)
        return DecodedHello(
            PeerHello(deviceId as String, name as String, kind as String, ephPub, nonce),
            publicKey,
        )
    }

    fun buildPairMaterial(
        privateKey: ECPrivateKey,
        ownHello: PeerHello,
        peerHello: PeerHello,
        ownIsInitiator: Boolean,
    ): PairMaterial {
        val shared = Crypto.ecdh(privateKey, peerHello.ephPub)
        return if (ownIsInitiator) {
            val transcript = Crypto.buildPairTranscript(ownHello, peerHello)
            Crypto.derivePairMaterial(shared, ownHello.nonce, peerHello.nonce, transcript)
        } else {
            val transcript = Crypto.buildPairTranscript(peerHello, ownHello)
            Crypto.derivePairMaterial(shared, peerHello.nonce, ownHello.nonce, transcript)
        }
    }

    fun expectedConfirmMac(material: PairMaterial): ByteArray =
        Crypto.confirmMac(material.pairKey, material.transcriptHash)

    fun confirmMessage(expectedMac: ByteArray): JSONObject = JSONObject()
        .put("v", Protocol.VERSION)
        .put("type", "pair_confirm")
        .put("mac", Base64Codec.encode(expectedMac))

    fun evaluateReply(message: JSONObject, expectedConfirmMac: ByteArray): PairingReply {
        return when (message.opt("type")) {
            "pair_reject" -> PairingReply.Rejected(normalizePeerReject(message.opt("reason")))
            "pair_confirm" -> {
                val received = try {
                    Base64Codec.decode(message.opt("mac"), "mac")
                } catch (exc: ProtocolException) {
                    return PairingReply.ProtocolError("protocol_error")
                }
                if (Crypto.constantTimeEquals(expectedConfirmMac, received)) {
                    PairingReply.Confirmed
                } else {
                    PairingReply.ProtocolError("auth_failed")
                }
            }
            else -> PairingReply.ProtocolError("protocol_error")
        }
    }
}
