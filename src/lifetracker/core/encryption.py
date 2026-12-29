"""Encryption of secrets stored in the database, such as OAuth refresh tokens.

They're encrypted with Fernet, whose key is ``LIFETRACKER_ENCRYPTION_KEY_FILE``
(by default ``encryption_key`` in the config directory, next to ``secret_key``),
created on first use. So a database download or a cloud backup holds only
ciphertext. A database restored somewhere without the key still loads, but
its secrets can't be decrypted, and have to be entered again.
"""

import logging
import threading
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from lifetracker.core.key_files import create_private_file

logger = logging.getLogger(__name__)

_fernets: dict[Path, Fernet] = {}
_fernets_lock = threading.Lock()


class DecryptionError(Exception):
    """The ciphertext wasn't encrypted with this key, or is corrupt."""


def _fernet() -> Fernet:
    """The ``Fernet`` for the key file, creating the key if need be.

    Loaded once per process, for each key file path.
    """
    path = Path(settings.LIFETRACKER_ENCRYPTION_KEY_FILE)
    with _fernets_lock:
        cached = _fernets.get(path)
        if cached is not None:
            return cached
        try:
            key = path.read_bytes()
        except FileNotFoundError:
            key, created = create_private_file(path, Fernet.generate_key() + b"\n")
            if created:
                logger.info("Created encryption key %s", path)
        try:
            fernet = Fernet(key.strip())
        except ValueError as e:
            raise ImproperlyConfigured(f"{path} isn't a Fernet key.") from e
        _fernets[path] = fernet
        return fernet


def encrypt(plaintext: str) -> str:
    """``plaintext``, encrypted with the key."""
    return _fernet().encrypt(plaintext.encode()).decode("ascii")


def decrypt(ciphertext: str) -> str:
    """What ``encrypt`` gave ``ciphertext`` for.

    Raises ``DecryptionError`` if it was encrypted with another key.
    """
    try:
        return _fernet().decrypt(ciphertext).decode()
    except InvalidToken as e:
        raise DecryptionError("Encrypted with a different key, or corrupt.") from e
