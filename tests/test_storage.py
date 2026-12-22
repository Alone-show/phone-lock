from __future__ import annotations

import json
import os
import stat

import pytest

from phonelock.config import load_config, save_config
from phonelock.errors import ConfigError
from phonelock.pairing import PairSuccess, PeerInfo
from phonelock.storage import atomic_write_json
from phonelock.trust import TrustStore


def mode_of(path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def test_config_roundtrip_and_permissions(tmp_path) -> None:
    path = tmp_path / "cfg" / "config.json"
    config = load_config(path)
    assert path.exists()
    if os.name != "nt":
        assert mode_of(path) == 0o600
    assert config.device_id
    saved = load_config(path)
    assert saved.device_id == config.device_id
    config.active_phone_id = "phone-1"
    config.swipe_hotkey_preferred = "ALT+W"
    config.boss_hotkey_preferred = "ALT+B"
    save_config(config, path)
    again = load_config(path)
    assert again.active_phone_id == "phone-1"
    assert again.swipe_hotkey_preferred == "ALT+W"
    assert again.boss_hotkey_preferred == "ALT+B"


def test_corrupt_config_raises(tmp_path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{bad", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(path)


def test_atomic_write_replaces_existing(tmp_path) -> None:
    path = tmp_path / "value.json"
    atomic_write_json(path, {"a": 1})
    atomic_write_json(path, {"a": 2})
    assert json.loads(path.read_text("utf-8")) == {"a": 2}


def _success(key: bytes = b"k" * 32) -> PairSuccess:
    return PairSuccess(PeerInfo("phone-1", "Phone", "phone"), key, "123456", "initiated")


def test_trust_store_persists_key_and_address(tmp_path) -> None:
    path = tmp_path / "trust.json"
    store = TrustStore(path)
    peer = store.upsert(_success())
    assert peer.pair_key == b"k" * 32
    if os.name != "nt":
        assert mode_of(path) == 0o600

    reloaded = TrustStore(path)
    assert reloaded.get("phone-1").pair_key == b"k" * 32
    assert reloaded.get("phone-1").last_host is None
    assert reloaded.set_last_address("phone-1", "192.168.1.20", 53320)
    assert not reloaded.set_last_address("phone-1", "192.168.1.20", 53320)
    assert TrustStore(path).get("phone-1").last_host == "192.168.1.20"
    assert reloaded.remove("phone-1")
    assert not TrustStore(path).remove("phone-1")


def test_trust_store_rejects_computer_pairs(tmp_path) -> None:
    store = TrustStore(tmp_path / "trust.json")
    bad = PairSuccess(PeerInfo("pc-1", "PC", "pc"), b"k" * 32, "123456", "incoming")
    with pytest.raises(ValueError):
        store.upsert(bad)


def test_trust_store_corrupt_file(tmp_path) -> None:
    path = tmp_path / "trust.json"
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(ConfigError):
        TrustStore(path)
