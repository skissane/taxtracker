"""Shared behaviour for every module's attachment models.

An attachment model (e.g. taxtracker's ``Attachment``, tasktracker's
``TaskAttachment``) subclasses the abstract ``AttachmentBase``, which gives it
``title``, ``date``, ``notes`` and ``file`` fields, the file stored via
``database_storage``. The subclass adds a ``file_type`` foreign key, as each
needs its own reverse accessor name. ``AttachmentBase`` fills the blank
``title``, ``date`` and ``file_type`` in from the uploaded file's name on save;
``delete_stored_files`` (connected in ``CoreConfig.ready``) removes the stored
file whenever such a row is deleted.
``orphaned_stored_file_pks`` finds stored files that no row refers to any more.
"""

import datetime
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, override

from django.apps import apps
from django.db import models

from lifetracker.core.models import DatabaseStorage, DBStoredFile, FileExtension, FileType, database_storage

# Matches YYYY[-]MM[-]DD where YYYY is not preceded by a digit.
# The separator between year/month and month/day is independently optional.
_DATE_IN_FILENAME_RE = re.compile(r"(?<!\d)(\d{4})-?(\d{2})-?(\d{2})")


def extract_date_from_filename(name: str) -> datetime.date | None:
    """Return the first valid calendar date found in *name*, or ``None``."""
    for m in _DATE_IN_FILENAME_RE.finditer(name):
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            continue
    return None


def file_type_for_filename(name: str) -> FileType | None:
    """Return the ``FileType`` registered for *name*'s extension, or ``None``."""
    ext = Path(name).suffix.lstrip(".").lower()
    if not ext:
        return None
    fe = FileExtension.objects.select_related("file_type").filter(extension=ext).first()
    return fe.file_type if fe else None


class AttachmentBase(models.Model):
    """An attachment's shared fields. On save, fills a blank ``title``,
    ``file_type`` and ``date`` from the uploaded file's name."""

    title = models.CharField(
        max_length=255,
        blank=True,
        help_text="Leave blank to auto-populate from the uploaded file name.",
    )
    date = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Optional date for this attachment. "
            "Leave blank to auto-extract from the filename, "
            "or if no date can be found in the filename."
        ),
    )
    notes = models.TextField(blank=True)
    file = models.FileField(storage=database_storage)

    if TYPE_CHECKING:
        # Provided by the subclass.
        file_type: FileType | None
        file_type_id: int | None

    class Meta:
        abstract = True

    def file_label(self) -> str:
        """The title, else the file's name, for ``__str__``."""
        if self.title:
            return self.title
        if self.file.name:
            return Path(self.file.name).name
        return "(no file)"

    @override
    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.file.name:
            name = Path(self.file.name).name
            if not self.title:
                self.title = name
            if not self.file_type_id:
                self.file_type = file_type_for_filename(name)
            if self.date is None:
                self.date = extract_date_from_filename(name)
        super().save(*args, **kwargs)


def database_storage_file_fields(model: type[models.Model]) -> list[Any]:
    """Return *model*'s ``FileField``s whose storage is a ``DatabaseStorage``."""
    return [
        field
        for field in model._meta.concrete_fields
        if isinstance(field, models.FileField) and isinstance(field.storage, DatabaseStorage)
    ]


def delete_stored_files(sender: type[models.Model], instance: models.Model, **kwargs: Any) -> None:
    """``post_delete`` receiver: delete the row's files from the database.

    A signal rather than a ``delete()`` override, so the files also go when
    the row is deleted by a cascade (e.g. deleting its Item or Task) or a
    ``QuerySet.delete()`` (e.g. the admin's "Delete selected" action), neither
    of which calls ``Model.delete()``.
    """
    for field in database_storage_file_fields(sender):
        file = getattr(instance, field.attname)
        if file:
            file.storage.delete(file.name)


def orphaned_stored_file_pks() -> list[int]:
    """Return the sorted primary keys of the ``DBStoredFile``s that no
    ``DatabaseStorage`` ``FileField`` on any installed model refers to.

    Rows deleted before ``delete_stored_files`` was connected (by a cascade or
    a ``QuerySet.delete()``) left their files behind; this finds them.
    """
    referenced = set()
    for model in apps.get_models():
        for field in database_storage_file_fields(model):
            names = (
                model._base_manager.exclude(**{field.attname: ""})
                .exclude(**{f"{field.attname}__isnull": True})
                .values_list(field.attname, flat=True)
                .iterator()
            )
            for name in names:
                try:
                    referenced.add(field.storage._name_to_pk(name))
                except ValueError:
                    pass
    return [pk for pk in DBStoredFile.objects.order_by("pk").values_list("pk", flat=True) if pk not in referenced]
