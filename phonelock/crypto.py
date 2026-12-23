"""Cryptographic building blocks for pairing and lock requests.

Only standard primitives are used: P-256 ECDH, SHA-256, HKDF-SHA256 and
HMAC-SHA256.  The exact byte layouts are documented in protocol/PROTOCOL.md and
checked by the shared test vectors.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from collections.abc import Iterable
from dataclasses import dataclass

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .constants import NONCE_BYTES
from .errors import ProtocolError

PAIR_TRANSCRIPT_LABEL = b"phonelock/v1/pair"
PAIR_KEY_INFO = b"phonelock/v1/pair-key"
SAS_INFO_PREFIX = b"phonelock/v1/sas"
CONFIRM_LABEL = b"phonelock/v1/confirm"
LOCK_LABEL = b"phonelock/v1/lock"
RESULT_LABEL = b"phonelock/v1/result"
GESTURE_LABEL = b"phonelock/v1/gesture"
GESTURE_RESULT_LABEL = b"phonelock/v1/gesture-result"
COMMAND_LABEL = b"phonelock/v1/command"
COMMAND_RESULT_LABEL = b"phonelock/v1/command-result"

CURVE = ec.SECP256R1()


def lp(data: bytes) -> bytes:
    if len(data) > 0xFFFFFFFF:
        raise ValueError("value is too long")
    return len(data).to_bytes(4, "big") + data


def lp_text(value: str) -> bytes:
    return lp(value.encode("utf-8"))


def random_bytes(size: int = NONCE_BYTES) -> bytes:
    return secrets.token_bytes(size)


def new_ephemeral_key() -> ec.EllipticCurvePrivateKey:
    return ec.generate_private_key(CURVE)


def private_key_from_scalar(value: int) -> ec.EllipticCurvePrivateKey:
    """Construct a P-256 key from a scalar (used for published test vectors only)."""
    return ec.derive_private_key(value, CURVE)


def public_key_der(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def load_peer_public_key(der: bytes) -> ec.EllipticCurvePublicKey:
    if not der or len(der) > 512:
        raise ProtocolError("invalid peer public key length")
    try:
        key = serialization.load_der_public_key(der)
    except (ValueError, TypeError, UnsupportedAlgorithm) as exc:
        raise ProtocolError("invalid peer public key") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or key.curve.name != "secp256r1":
        raise ProtocolError("peer public key must be P-256")
    return key


def ecdh(private_key: ec.EllipticCurvePrivateKey, public_der: bytes) -> bytes:
    peer = load_peer_public_key(public_der)
    return private_key.exchange(ec.ECDH(), peer)


def hkdf_sha256(ikm: bytes, salt: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def sha256(data: bytes) -> bytes:
    return hashlib.sha256(data).digest()


@dataclass(frozen=True)
class PairMaterial:
    pair_key: bytes
    sas: str
    transcript_hash: bytes


def build_pair_transcript(
    initiator: Iterable[object],
    responder: Iterable[object],
) -> bytes:
    """Build T from the ordered hello fields.

    Each side is supplied as (device_id, name, kind, eph_pub_der, nonce).
    """

    chunks = [PAIR_TRANSCRIPT_LABEL]
    for side in (initiator, responder):
        device_id, name, kind, eph_pub, nonce = side  # type: ignore[misc]
        chunks.extend(
            [lp_text(device_id), lp_text(name), lp_text(kind), lp(eph_pub), lp(nonce)]
        )
    return b"".join(chunks)


def derive_pair_material(
    shared_secret: bytes,
    initiator_nonce: bytes,
    responder_nonce: bytes,
    transcript: bytes,
) -> PairMaterial:
    if len(shared_secret) != 32:
        raise ProtocolError("invalid ECDH shared secret length")
    salt = initiator_nonce + responder_nonce
    pair_key = hkdf_sha256(shared_secret, salt, PAIR_KEY_INFO, 32)
    transcript_hash = sha256(transcript)
    sas_material = hkdf_sha256(shared_secret, salt, SAS_INFO_PREFIX + transcript_hash, 8)
    sas_number = int.from_bytes(sas_material[:4], "big") % 1_000_000
    return PairMaterial(pair_key=pair_key, sas=f"{sas_number:06d}", transcript_hash=transcript_hash)


def hmac_sha256(key: bytes, message: bytes) -> bytes:
    return hmac.new(key, message, hashlib.sha256).digest()


def signature_matches(expected: bytes, received: bytes) -> bool:
    return hmac.compare_digest(expected, received)


def confirm_mac(pair_key: bytes, transcript_hash: bytes) -> bytes:
    return hmac_sha256(pair_key, CONFIRM_LABEL + lp(transcript_hash))


def lock_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
) -> bytes:
    return hmac_sha256(
        pair_key,
        LOCK_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge),
    )


def result_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
    status: str,
) -> bytes:
    return hmac_sha256(
        pair_key,
        RESULT_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge)
        + lp_text(status),
    )


def gesture_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
    gesture: str,
) -> bytes:
    return hmac_sha256(
        pair_key,
        GESTURE_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge)
        + lp_text(gesture),
    )


def gesture_result_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
    gesture: str,
    status: str,
) -> bytes:
    return hmac_sha256(
        pair_key,
        GESTURE_RESULT_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge)
        + lp_text(gesture)
        + lp_text(status),
    )


def command_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
    script_hash: bytes,
) -> bytes:
    return hmac_sha256(
        pair_key,
        COMMAND_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge)
        + lp(script_hash),
    )


def command_result_tag(
    pair_key: bytes,
    pc_id: str,
    phone_id: str,
    request_id: bytes,
    challenge: bytes,
    script_hash: bytes,
    status: str,
    exit_code: int,
) -> bytes:
    return hmac_sha256(
        pair_key,
        COMMAND_RESULT_LABEL
        + lp_text(pc_id)
        + lp_text(phone_id)
        + lp(request_id)
        + lp(challenge)
        + lp(script_hash)
        + lp_text(status)
        + lp_text(str(exit_code)),
    )
