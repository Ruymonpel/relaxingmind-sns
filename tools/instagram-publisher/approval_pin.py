"""
대표님 PIN 서명 승인.

- setup: 대표님이 PIN을 정하면 서명용 열쇠 쌍(Ed25519)을 만들고,
  비밀 열쇠는 PIN으로 잠가서(scrypt + AES-GCM) 파일에 저장합니다. PIN 자체는 어디에도 저장하지 않습니다.
- sign: 승인할 때 PIN으로 비밀 열쇠를 풀어 게시물 내용 지문(hash)에 서명합니다.
- verify: 게시할 때 공개 열쇠로 서명을 확인합니다. 서명이 없거나, 내용이 바뀌었거나, PIN 없이 만든 가짜면 거부.

AI 직원은 PIN을 모르므로 서명을 만들 수 없습니다.
(한계: 같은 컴퓨터에서 AI가 열쇠 파일 자체를 바꿔치기할 수 있으면 막을 수 없으므로,
 관제탑에서 AI 직원의 파일·명령 권한을 제한하는 설정이 함께 필요합니다.)
"""
from __future__ import annotations

import json
import os
import secrets
import time

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

DEFAULT_KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "approver_key.json")
MIN_PIN_LEN = 6
SCRYPT_N = 2**15


class ApprovalError(Exception):
    pass


def key_file() -> str:
    return os.environ.get("IG_APPROVER_KEY_FILE", "").strip() or DEFAULT_KEY_FILE


def _derive(pin: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=SCRYPT_N, r=8, p=1).derive(pin.encode())


def check_pin_rule(pin: str) -> None:
    if len(pin) < MIN_PIN_LEN:
        raise ApprovalError(f"PIN은 {MIN_PIN_LEN}자리 이상이어야 해요. (8자리 이상 추천)")
    if len(set(pin)) <= 2 or pin in "01234567890123456789" or pin in "98765432109876543210":
        raise ApprovalError("너무 쉬운 PIN이에요. (같은 숫자 반복·연속 숫자 안 됨)")


def setup(pin: str, by: str, path: str | None = None) -> dict:
    """PIN으로 잠근 서명 열쇠 만들기 (처음 한 번, 또는 PIN을 바꿀 때)"""
    check_pin_rule(pin)
    priv = Ed25519PrivateKey.generate()
    raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    ct = AESGCM(_derive(pin, salt)).encrypt(nonce, raw, by.encode())
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    data = {"by": by, "salt": salt.hex(), "nonce": nonce.hex(), "ct": ct.hex(), "public_key": pub.hex(), "created": time.strftime("%Y-%m-%d %H:%M:%S")}
    path = path or key_file()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return {"ok": True, "by": by, "key_file": path}


def _load(path: str | None = None) -> dict:
    path = path or key_file()
    if not os.path.exists(path):
        raise ApprovalError("승인 PIN이 아직 설정되지 않았어요. (python ig_publish.py setup-pin)")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def sign(message: bytes, pin: str, path: str | None = None) -> tuple[str, str]:
    """PIN으로 서명. (서명, 승인자 이름) 반환. PIN이 틀리면 ApprovalError"""
    k = _load(path)
    try:
        raw = AESGCM(_derive(pin, bytes.fromhex(k["salt"]))).decrypt(bytes.fromhex(k["nonce"]), bytes.fromhex(k["ct"]), k["by"].encode())
    except InvalidTag:
        raise ApprovalError("PIN이 맞지 않아요.") from None
    return Ed25519PrivateKey.from_private_bytes(raw).sign(message).hex(), k["by"]


def verify(message: bytes, signature_hex: str, by: str, path: str | None = None) -> bool:
    try:
        k = _load(path)
    except ApprovalError:
        return False
    if not signature_hex or by != k.get("by"):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(k["public_key"])).verify(bytes.fromhex(signature_hex), message)
        return True
    except (InvalidSignature, ValueError):
        return False
