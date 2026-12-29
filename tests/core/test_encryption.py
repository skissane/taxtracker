"""Tests for core/encryption.py."""

import stat
import tempfile
from pathlib import Path
from typing import override
from unittest import mock

from cryptography.fernet import Fernet
from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from lifetracker.core import encryption


class EncryptionTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.dir = Path(temp_dir.name) / "config"
        self.path = self.dir / "encryption_key"
        self._use_key_file(self.path)

    def _use_key_file(self, path: Path) -> None:
        override = override_settings(LIFETRACKER_ENCRYPTION_KEY_FILE=path)
        override.enable()
        self.addCleanup(override.disable)
        self.addCleanup(encryption._fernets.pop, path, None)

    def test_round_trip_creates_private_key_file(self) -> None:
        with self.assertLogs("lifetracker.core.encryption", "INFO"):
            ciphertext = encryption.encrypt("secret")
        self.assertNotIn("secret", ciphertext)
        self.assertEqual(encryption.decrypt(ciphertext), "secret")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        Fernet(self.path.read_bytes().strip())

    def test_keeps_key_another_process_created_first(self) -> None:
        key = Fernet.generate_key()
        with (
            mock.patch.object(encryption, "create_private_file", return_value=(key, False)),
            self.assertNoLogs("lifetracker.core.encryption"),
        ):
            ciphertext = encryption.encrypt("secret")
        self.assertEqual(Fernet(key).decrypt(ciphertext), b"secret")

    def test_uses_existing_key(self) -> None:
        self.dir.mkdir()
        key = Fernet.generate_key()
        self.path.write_bytes(key + b"\n")
        self.assertEqual(Fernet(key).decrypt(encryption.encrypt("secret")), b"secret")

    def test_other_key_fails_to_decrypt(self) -> None:
        ciphertext = encryption.encrypt("secret")
        self._use_key_file(self.dir / "other_key")
        with self.assertRaises(encryption.DecryptionError):
            encryption.decrypt(ciphertext)
        with self.assertRaises(encryption.DecryptionError):
            encryption.decrypt("not a token")

    def test_rejects_file_that_is_not_a_key(self) -> None:
        self.dir.mkdir()
        self.path.write_bytes(b"not a key")
        with self.assertRaisesRegex(ImproperlyConfigured, "isn't a Fernet key"):
            encryption.encrypt("secret")
