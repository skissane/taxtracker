"""Read-only core endpoints."""

import datetime
import logging
import sqlite3

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema
from ninja.errors import HttpError

from lifetracker.api.pagination import Page, PageParams
from lifetracker.core import client_ips, sqlite_helpers
from lifetracker.core.models import CloudBackupStatus, FileExtension, FileType, MimeType

logger = logging.getLogger(__name__)

router = Router(tags=["core"])


class ClientIP(Schema):
    """One client IP's row of the record. Times are UTC."""

    ip: str
    first_seen: datetime.datetime
    last_seen: datetime.datetime
    requests: int
    rejected: int
    logged_in: int
    first_logged_in: datetime.datetime | None
    last_logged_in: datetime.datetime | None
    last_request: str
    last_status: int | None
    last_user_agent: str
    country: str | None
    country_name: str | None
    asn: int | None
    as_org: str | None
    private_relay: bool | None
    relay_country: str | None
    relay_region: str | None
    relay_city: str | None


@router.get("/client-ips", response=Page[ClientIP])
def list_client_ips(
    request: HttpRequest,
    page: Query[PageParams],
    logged_in: bool = False,
    seen_since: datetime.datetime | None = None,
) -> Page[ClientIP]:
    """Every IP requests came from, first seen first: only those with requests
    that had a valid JWT if ``logged_in``, and only those seen at or after
    ``seen_since`` if given (a time with a time zone)."""
    if seen_since is not None and seen_since.tzinfo is None:
        raise HttpError(422, "seen_since needs a time zone, e.g. 2026-12-01T00:00:00Z.")
    config = client_ips.config_from_env()
    if config.db_path is None:
        raise HttpError(503, "Client IPs aren't recorded here.")
    # The collector creates the record at its first request.
    if not config.db_path.exists():
        return Page[ClientIP](count=0, items=[])
    since = None if seen_since is None else seen_since.timestamp()
    try:
        connection = sqlite_helpers.connect_read_only(config.db_path)
        try:
            count = client_ips.ip_count(connection, logged_in_only=logged_in, seen_since=since)
            rows = client_ips.export_rows(
                connection, logged_in_only=logged_in, seen_since=since, limit=page.limit, offset=page.offset
            )
            items = [ClientIP.model_validate(row) for row in rows]
        finally:
            connection.close()
    except sqlite3.Error:
        logger.exception("Couldn't read %s", config.db_path)
        raise HttpError(503, "The client IP record can't be read.")
    return Page[ClientIP](count=count, items=items)


class FileTypeOut(Schema):
    id: int
    short_name: str
    full_name: str


def _file_type_out(row: FileType) -> FileTypeOut:
    return FileTypeOut(
        id=row.pk,
        short_name=row.short_name,
        full_name=row.full_name,
    )


@router.get("/file-types", response=Page[FileTypeOut])
def list_file_types(request: HttpRequest, page: Query[PageParams]) -> Page[FileTypeOut]:
    queryset = FileType.objects.order_by("short_name", "pk")
    items = [_file_type_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[FileTypeOut](count=queryset.count(), items=items)


@router.get("/file-types/{id}", response=FileTypeOut)
def get_file_type(request: HttpRequest, id: int) -> FileTypeOut:
    return _file_type_out(get_object_or_404(FileType, pk=id))


class MimeTypeOut(Schema):
    id: int
    file_type_id: int
    mime_type: str
    is_primary: bool


def _mime_type_out(row: MimeType) -> MimeTypeOut:
    return MimeTypeOut(
        id=row.pk,
        file_type_id=row.file_type_id,
        mime_type=row.mime_type,
        is_primary=row.is_primary,
    )


@router.get("/mime-types", response=Page[MimeTypeOut])
def list_mime_types(
    request: HttpRequest, page: Query[PageParams], file_type_id: int | None = None, is_primary: bool | None = None
) -> Page[MimeTypeOut]:
    queryset = MimeType.objects.order_by("file_type_id", "mime_type", "pk")
    if file_type_id is not None:
        queryset = queryset.filter(file_type_id=file_type_id)
    if is_primary is not None:
        queryset = queryset.filter(is_primary=is_primary)
    items = [_mime_type_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[MimeTypeOut](count=queryset.count(), items=items)


@router.get("/mime-types/{id}", response=MimeTypeOut)
def get_mime_type(request: HttpRequest, id: int) -> MimeTypeOut:
    return _mime_type_out(get_object_or_404(MimeType, pk=id))


class FileExtensionOut(Schema):
    id: int
    file_type_id: int
    extension: str
    is_primary: bool


def _file_extension_out(row: FileExtension) -> FileExtensionOut:
    return FileExtensionOut(
        id=row.pk,
        file_type_id=row.file_type_id,
        extension=row.extension,
        is_primary=row.is_primary,
    )


@router.get("/file-extensions", response=Page[FileExtensionOut])
def list_file_extensions(
    request: HttpRequest, page: Query[PageParams], file_type_id: int | None = None, is_primary: bool | None = None
) -> Page[FileExtensionOut]:
    queryset = FileExtension.objects.order_by("file_type_id", "extension", "pk")
    if file_type_id is not None:
        queryset = queryset.filter(file_type_id=file_type_id)
    if is_primary is not None:
        queryset = queryset.filter(is_primary=is_primary)
    items = [_file_extension_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[FileExtensionOut](count=queryset.count(), items=items)


@router.get("/file-extensions/{id}", response=FileExtensionOut)
def get_file_extension(request: HttpRequest, id: int) -> FileExtensionOut:
    return _file_extension_out(get_object_or_404(FileExtension, pk=id))


class CloudBackupStatusOut(Schema):
    id: int
    last_backup_at: datetime.datetime | None
    last_backup_size: int | None


def _cloud_backup_status_out(row: CloudBackupStatus) -> CloudBackupStatusOut:
    return CloudBackupStatusOut(
        id=row.pk,
        last_backup_at=row.last_backup_at,
        last_backup_size=row.last_backup_size,
    )


@router.get("/cloud-backup-status", response=Page[CloudBackupStatusOut])
def list_cloud_backup_status(request: HttpRequest, page: Query[PageParams]) -> Page[CloudBackupStatusOut]:
    queryset = CloudBackupStatus.objects.order_by("pk")
    items = [_cloud_backup_status_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[CloudBackupStatusOut](count=queryset.count(), items=items)


@router.get("/cloud-backup-status/{id}", response=CloudBackupStatusOut)
def get_cloud_backup_status(request: HttpRequest, id: int) -> CloudBackupStatusOut:
    return _cloud_backup_status_out(get_object_or_404(CloudBackupStatus, pk=id))
