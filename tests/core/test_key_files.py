"""Tests for core/key_files.py."""

import stat
import tempfile
from pathlib import Path
from typing import override

from django.test import SimpleTestCase

from lifetracker.core.key_files import create_private_file


class CreatePrivateFileTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.dir = Path(temp_dir.name) / "config"
        self.path = self.dir / "key"

    def test_creates_file_and_directory(self) -> None:
        self.assertEqual(create_private_file(self.path, b"mine"), (b"mine", True))
        self.assertEqual(self.path.read_bytes(), b"mine")
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(list(self.dir.iterdir()), [self.path])

    def test_keeps_file_another_process_wrote_first(self) -> None:
        self.dir.mkdir()
        self.path.write_bytes(b"theirs")
        self.assertEqual(create_private_file(self.path, b"mine"), (b"theirs", False))
        self.assertEqual(self.path.read_bytes(), b"theirs")
        self.assertEqual(list(self.dir.iterdir()), [self.path])
