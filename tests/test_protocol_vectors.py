from __future__ import annotations

import base64
import json
from pathlib import Path

from phonelock.crypto import (
    build_pair_transcript,
    confirm_mac,
    command_result_tag,
    command_tag,
    derive_pair_material,
    ecdh,
    gesture_result_tag,
    gesture_tag,
    lock_tag,
    private_key_from_scalar,
    public_key_der,
    result_tag,
    sha256,
)

VECTORS = json.loads((Path(__file__).parents[1] / "protocol" / "test-vectors.json").read_text("utf-8"))


def b64d(value: str) -> bytes:
    return base64.b64decode(value)


def b64e(value: bytes) -> str:
    return base64.b64encode(value).decode("ascii")


def test_shared_pairing_vector() -> None:
    pair = VECTORS["pair"]
    i = pair["initiator"]
    r = pair["responder"]
    ik = private_key_from_scalar(int(i["private_scalar_hex"], 16))
    rk = private_key_from_scalar(int(r["private_scalar_hex"], 16))
    ipub = public_key_der(ik)
    rpub = public_key_der(rk)
    assert b64e(ipub) == i["eph_pub"]
    assert b64e(rpub) == r["eph_pub"]

    shared = ecdh(ik, rpub)
    assert shared == ecdh(rk, ipub)
    assert b64e(shared) == pair["shared_secret_b64"]

    transcript = build_pair_transcript(
        (i["device_id"], i["name"], i["kind"], ipub, b64d(i["nonce"])),
        (r["device_id"], r["name"], r["kind"], rpub, b64d(r["nonce"])),
    )
    assert b64e(sha256(transcript)) == pair["transcript_sha256_b64"]
    material = derive_pair_material(shared, b64d(i["nonce"]), b64d(r["nonce"]), transcript)
    assert b64e(material.pair_key) == pair["pair_key_b64"]
    assert material.sas == pair["sas"]
    assert b64e(confirm_mac(material.pair_key, material.transcript_hash)) == pair["confirm_mac_b64"]


def test_shared_lock_vector() -> None:
    lock = VECTORS["lock"]
    key = b64d(lock["pair_key_b64"])
    request_id = b64d(lock["request_id_b64"])
    challenge = b64d(lock["challenge_b64"])
    assert b64e(lock_tag(key, lock["pc_id"], lock["phone_id"], request_id, challenge)) == lock["lock_tag_b64"]
    for status, expected in lock["result_tags_b64"].items():
        assert b64e(result_tag(key, lock["pc_id"], lock["phone_id"], request_id, challenge, status)) == expected


def test_shared_gesture_vector() -> None:
    gesture = VECTORS["gesture"]
    key = b64d(gesture["pair_key_b64"])
    request_id = b64d(gesture["request_id_b64"])
    challenge = b64d(gesture["challenge_b64"])
    name = gesture["gesture"]
    assert (
        b64e(gesture_tag(key, gesture["pc_id"], gesture["phone_id"], request_id, challenge, name))
        == gesture["gesture_tag_b64"]
    )
    for status, expected in gesture["result_tags_b64"].items():
        assert (
            b64e(
                gesture_result_tag(
                    key,
                    gesture["pc_id"],
                    gesture["phone_id"],
                    request_id,
                    challenge,
                    name,
                    status,
                )
            )
            == expected
        )


def test_shared_boss_vector() -> None:
    boss = VECTORS["boss"]
    key = b64d(boss["pair_key_b64"])
    request_id = b64d(boss["request_id_b64"])
    challenge = b64d(boss["challenge_b64"])
    name = boss["gesture"]
    assert name == "boss_toggle"
    assert (
        b64e(gesture_tag(key, boss["pc_id"], boss["phone_id"], request_id, challenge, name))
        == boss["gesture_tag_b64"]
    )
    for status, expected in boss["result_tags_b64"].items():
        assert (
            b64e(
                gesture_result_tag(
                    key,
                    boss["pc_id"],
                    boss["phone_id"],
                    request_id,
                    challenge,
                    name,
                    status,
                )
            )
            == expected
        )


def test_shared_command_vector() -> None:
    command = VECTORS["command"]
    key = b64d(command["pair_key_b64"])
    request_id = b64d(command["request_id_b64"])
    challenge = b64d(command["challenge_b64"])
    script = command["script"].encode("utf-8")
    assert b64e(script) == command["script_b64"]
    assert b64e(sha256(script)) == command["script_sha256_b64"]
    assert (
        b64e(
            command_tag(
                key,
                command["pc_id"],
                command["phone_id"],
                request_id,
                challenge,
                sha256(script),
            )
        )
        == command["command_tag_b64"]
    )
    for label, expected in command["result_tags"].items():
        status, _, code = label.partition(":")
        exit_code = int(code) if code else -1
        assert (
            b64e(
                command_result_tag(
                    key,
                    command["pc_id"],
                    command["phone_id"],
                    request_id,
                    challenge,
                    sha256(script),
                    status,
                    exit_code,
                )
            )
            == expected
        )
