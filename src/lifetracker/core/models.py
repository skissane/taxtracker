import os
import re
from pathlib import Path
from typing import Any, override

from django.conf import settings
from django.core.exceptions import SuspiciousFileOperation, ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.db import models
from django.db.models.functions import Length
from django.urls import reverse
from django.utils.deconstruct import deconstructible


class FileType(models.Model):
    """A recognised file type with associated MIME types and file extensions."""

    short_name = models.CharField(
        max_length=50,
        unique=True,
        help_text="Short human-readable name, e.g. PDF",
    )
    full_name = models.CharField(
        max_length=255,
        unique=True,
        help_text="Full human-readable name, e.g. PDF Document",
    )

    class Meta:
        ordering = ["short_name"]
        verbose_name = "File Type"
        verbose_name_plural = "File Types"

    @override
    def __str__(self) -> str:
        return self.short_name


_MIME_TYPE_RE = re.compile(
    r"^[a-zA-Z0-9][a-zA-Z0-9!#$&\-^_]*"
    r"/[a-zA-Z0-9][a-zA-Z0-9!#$&\-^_.+]*$"
)


class MimeType(models.Model):
    """A MIME type associated with a FileType."""

    file_type = models.ForeignKey(
        FileType,
        on_delete=models.CASCADE,
        related_name="mime_types",
    )
    mime_type = models.CharField(
        max_length=255,
        help_text="MIME type string, e.g. application/pdf",
    )
    is_primary = models.BooleanField(
        default=False,
        help_text="Whether this is the primary MIME type for this file type.",
    )

    class Meta:
        ordering = ["-is_primary", "mime_type"]
        verbose_name = "MIME Type"
        verbose_name_plural = "MIME Types"
        constraints = [
            models.UniqueConstraint(
                fields=["mime_type"],
                name="unique_mime_type",
            ),
            models.UniqueConstraint(
                fields=["file_type"],
                condition=models.Q(is_primary=True),
                name="unique_primary_mime_type_per_file_type",
            ),
        ]

    @override
    def __str__(self) -> str:
        return self.mime_type

    @override
    def clean(self) -> None:
        if self.mime_type and not _MIME_TYPE_RE.match(self.mime_type):
            raise ValidationError(
                {
                    "mime_type": (
                        "Invalid MIME type. Must be 'type/subtype' using only "
                        "letters, digits and !#$&-^_ (type) or !#$&-^_.+ (subtype)."
                    )
                }
            )


_EXTENSION_INVALID_RE = re.compile(r"[\s./]")


class FileExtension(models.Model):
    """A file extension associated with a FileType."""

    file_type = models.ForeignKey(
        FileType,
        on_delete=models.CASCADE,
        related_name="file_extensions",
    )
    extension = models.CharField(
        max_length=20,
        help_text="Extension without leading dot, e.g. pdf. Always stored lowercase.",
    )
    is_primary = models.BooleanField(
        default=False,
        help_text="Whether this is the primary extension for this file type.",
    )

    class Meta:
        ordering = ["-is_primary", "extension"]
        verbose_name = "File Extension"
        verbose_name_plural = "File Extensions"
        constraints = [
            models.UniqueConstraint(
                fields=["extension"],
                name="unique_file_extension",
            ),
            models.UniqueConstraint(
                fields=["file_type"],
                condition=models.Q(is_primary=True),
                name="unique_primary_extension_per_file_type",
            ),
        ]

    @override
    def __str__(self) -> str:
        return self.extension

    @override
    def clean(self) -> None:
        if self.extension:
            self.extension = self.extension.lower()
            if _EXTENSION_INVALID_RE.search(self.extension):
                raise ValidationError({"extension": ("File extension must not contain whitespace, a dot, or a slash.")})

    @override
    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.extension:
            self.extension = self.extension.lower()
        super().save(*args, **kwargs)


class DBStoredFile(models.Model):
    """Binary file content stored in the database."""

    filename = models.CharField(max_length=255)
    content = models.BinaryField()

    class Meta:
        verbose_name = "Stored File"
        verbose_name_plural = "Stored Files"

    @override
    def __str__(self) -> str:
        return self.filename


@deconstructible
class DatabaseStorage(Storage):
    """Django storage backend that saves file content in the database."""

    _PREFIX = "db/"
    # "db/<pk>/" with the largest BigAutoField pk.
    _MAX_PREFIX_CHARS = len(f"{_PREFIX}{(1 << 63) - 1}/")

    def _open(self, name: str, mode: str = "rb") -> ContentFile[bytes]:
        pk = self._name_to_pk(name)
        obj = DBStoredFile.objects.get(pk=pk)
        return ContentFile(bytes(obj.content), name=name)

    def _save(self, name: str, content: Any) -> str:
        filename = os.path.basename(name)
        data = content.read()
        obj = DBStoredFile.objects.create(filename=filename, content=data)
        return f"{self._PREFIX}{obj.pk}/{filename}"

    @override
    def exists(self, name: str) -> bool:
        try:
            pk = self._name_to_pk(name)
            return DBStoredFile.objects.filter(pk=pk).exists()
        except ValueError:
            return False

    @override
    def url(self, name: str | None) -> str:
        pk = self._name_to_pk(name)
        return reverse("admin:core_dbstoredfile_serve_file", args=[pk])

    @override
    def delete(self, name: str) -> None:
        try:
            pk = self._name_to_pk(name)
            DBStoredFile.objects.filter(pk=pk).delete()
        except ValueError:
            pass

    @override
    def size(self, name: str) -> int:
        pk = self._name_to_pk(name)
        # LENGTH() of a blob reads only its size, not the content.
        return DBStoredFile.objects.filter(pk=pk).annotate(size=Length("content")).values_list("size", flat=True).get()

    @override
    def get_available_name(self, name: str, max_length: int | None = None) -> str:
        # Each save creates a new record so there are no name conflicts.
        # _save returns "db/<pk>/<filename>", so leave room for that prefix with the longest pk.
        if max_length:
            max_length -= self._MAX_PREFIX_CHARS
            if max_length <= 0:
                raise SuspiciousFileOperation(
                    f"max_length leaves no room for a filename after the {self._PREFIX}<pk>/ prefix"
                )
            if len(name) > max_length:
                stem = Path(name).stem
                suffix = Path(name).suffix
                allowed = max_length - len(suffix)
                name = stem[:allowed] + suffix if allowed > 0 else name[:max_length]
        return name

    def _name_to_pk(self, name: object) -> int:
        # Expected format: "db/<pk>/<filename>"
        if not isinstance(name, str):
            raise ValueError(f"Expected str, got {type(name).__name__}: {name!r}")
        parts = name.split("/", 2)
        if len(parts) >= 2 and parts[0] == "db":
            try:
                return int(parts[1])
            except ValueError:
                raise ValueError(f"Invalid database storage path: {name!r}") from None
        raise ValueError(f"Invalid database storage path: {name!r}")


database_storage = DatabaseStorage()


# The only allowed primary key for CloudBackupStatus, which is a single row.
CLOUD_BACKUP_STATUS_PK = 1


class CloudBackupStatus(models.Model):
    """Tracks the latest successful cloud backup upload."""

    last_backup_at = models.DateTimeField(null=True, blank=True)
    # 1024 is S3's maximum object key length.
    last_backup_object_key = models.CharField(max_length=1024, blank=True)
    last_backup_size = models.PositiveBigIntegerField(
        null=True, blank=True, help_text="Size of the last backup, in bytes."
    )

    class Meta:
        verbose_name = "Cloud Backup Status"
        # Shown in the admin index, where the entry leads to the backups page.
        verbose_name_plural = "Backups"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pk=CLOUD_BACKUP_STATUS_PK),
                name="cloudbackupstatus_singleton",
            ),
        ]

    @override
    def __str__(self) -> str:
        if self.last_backup_at is None:
            return "Cloud backup status: never backed up"
        return f"Cloud backup status: last backup at {self.last_backup_at}"


# The only allowed primary key for AppIcon, which is a single row.
APP_ICON_PK = 1


class AppIcon(models.Model):
    """An uploaded replacement for the default app icon (see core/app_icon.py).

    No row means the default. Replacing the icon deletes the row and creates a
    new one, so the old file goes with it (``delete_stored_files``).
    """

    image = models.FileField(storage=database_storage)
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    # Of the image's bytes; its start versions the icon's URL.
    sha256 = models.CharField(max_length=64)
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "App Icon"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(pk=APP_ICON_PK),
                name="appicon_singleton",
            ),
        ]

    @override
    def __str__(self) -> str:
        return f"App icon uploaded at {self.uploaded_at}"

    @property
    def version(self) -> str:
        return self.sha256[:16]


class APIToken(models.Model):
    """A long-lived token for the REST API (see core/api_tokens.py).

    The token itself, a JWT, is shown once when it's created and never stored:
    this row records its ``jti``, so it can be revoked, and its scope, which
    the JWT also carries but this row decides.
    """

    SCOPE_READ = "read"
    SCOPE_READ_WRITE = "read-write"
    SCOPE_CHOICES = [
        (SCOPE_READ, "Read only"),
        (SCOPE_READ_WRITE, "Read and write"),
    ]

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="api_tokens")
    name = models.CharField(max_length=100, help_text="What the token is for.")
    jti = models.CharField(max_length=64, unique=True, editable=False)
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default=SCOPE_READ)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        verbose_name = "API Token"

    @override
    def __str__(self) -> str:
        return f"API token {self.name!r} for {self.user}"
