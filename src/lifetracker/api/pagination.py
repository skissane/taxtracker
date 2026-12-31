"""The page of results every list endpoint returns, its query parameters, and
the type of the integer filters they take.

Each list has a stable order, so a client can fetch it page by page with
``offset``. The shape is Ninja's own ``LimitOffsetPagination``'s.
"""

from collections.abc import Callable
from typing import Annotated

from django.db.models import Model, QuerySet
from ninja import Field, Schema

MAX_LIMIT = 1000
# The integers SQLite can bind, so a bigger offset or ID is a 422 rather than
# an OverflowError.
SQLITE_MIN_INTEGER = -(2**63)
SQLITE_MAX_INTEGER = 2**63 - 1
MAX_OFFSET = SQLITE_MAX_INTEGER

# A query parameter that filters on a primary or foreign key. Django already
# turns an out-of-range ``pk`` lookup into an empty result, but not a lookup
# on a foreign key, which SQLite then can't bind.
ID = Annotated[int, Field(ge=SQLITE_MIN_INTEGER, le=SQLITE_MAX_INTEGER)]


class PageParams(Schema):
    limit: int = Field(100, ge=1, le=MAX_LIMIT, description="How many items at most.")
    offset: int = Field(0, ge=0, le=MAX_OFFSET, description="How many items to skip.")


class Page[T](Schema):
    count: int = Field(description="How many items there are in all.")
    items: list[T]


def paginate[M: Model, T: Schema](queryset: QuerySet[M], page: PageParams, out: Callable[[M], T]) -> Page[T]:
    """*page* of the ordered *queryset*, each row converted with *out*."""
    window = queryset[page.offset : page.offset + page.limit]
    # Unparametrized, as Pydantic can't validate against a type variable; the
    # endpoint's ``response`` validates the items.
    return Page(count=queryset.count(), items=[out(row) for row in window])
