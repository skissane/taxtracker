"""The REST API's core endpoints: the client IP record (``client_ips``)."""

import datetime
import logging
import sqlite3

from django.http import HttpRequest
from ninja import Query, Router, Schema
from ninja.errors import HttpError

from lifetracker.api.pagination import Page, PageParams
from lifetracker.core import client_ips, sqlite_helpers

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
