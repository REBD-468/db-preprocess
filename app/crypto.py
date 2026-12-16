from __future__ import annotations

import base64
import hashlib
import re

from cryptography.fernet import Fernet

from app.config import SECRET_PATH


def _fernet() -> Fernet:
    SECRET_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not SECRET_PATH.exists():
        SECRET_PATH.write_bytes(Fernet.generate_key())
    raw = SECRET_PATH.read_bytes().strip()
    digest = hashlib.sha256(raw).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_conn_url(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def decrypt_conn_url(encrypted: str) -> str:
    return _fernet().decrypt(encrypted.encode()).decode()


def public_error(exc: BaseException) -> str:
    text = str(exc)
    text = re.sub(r"://[^\s/@]+@", "://***@", text)
    text = re.sub(r"(password|pwd)=([^\s&]+)", r"\1=***", text, flags=re.I)
    return text[:500]
