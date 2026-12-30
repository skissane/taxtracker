"""The REST API's tax tracker endpoints. Read-only."""

import datetime

from django.db.models import Q
from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema

from lifetracker.api.pagination import Page, PageParams
from lifetracker.taxtracker.models import Attachment, FinancialYear, FinancialYearStatusHistory, Item, ReceivedDocument

router = Router(tags=["taxtracker"])


class FinancialYearOut(Schema):
    """An Australian financial year, ending 30 June of ``year``."""

    id: int
    year: int
    status: str
    notes: str
    lodgement_date_override: datetime.date | None


def _financial_year_out(fy: FinancialYear) -> FinancialYearOut:
    return FinancialYearOut(
        id=fy.pk,
        year=fy.year,
        status=fy.status,
        notes=fy.notes,
        lodgement_date_override=fy.lodgement_date_override,
    )


@router.get("/financial-years", response=Page[FinancialYearOut])
def list_financial_years(request: HttpRequest, page: Query[PageParams]) -> Page[FinancialYearOut]:
    """Every financial year, earliest first."""
    queryset = FinancialYear.objects.order_by("year")
    items = [_financial_year_out(fy) for fy in queryset[page.offset : page.offset + page.limit]]
    return Page[FinancialYearOut](count=queryset.count(), items=items)


@router.get("/financial-years/{year}", response=FinancialYearOut)
def get_financial_year(request: HttpRequest, year: int) -> FinancialYearOut:
    """One financial year, by the year it ends in (e.g. 2024 for FY2024)."""
    return _financial_year_out(get_object_or_404(FinancialYear, year=year))


class ItemOut(Schema):
    id: int
    year_id: int
    parent_id: int | None
    title: str
    status: str
    notes: str
    order: int


def _item_out(row: Item) -> ItemOut:
    return ItemOut(
        id=row.pk,
        year_id=row.year_id,
        parent_id=row.parent_id,
        title=row.title,
        status=row.status,
        notes=row.notes,
        order=row.order,
    )


@router.get("/items", response=Page[ItemOut])
def list_items(
    request: HttpRequest,
    page: Query[PageParams],
    year: int | None = None,
    parent_id: int | None = None,
    status: str | None = None,
) -> Page[ItemOut]:
    queryset = Item.objects.order_by("year__year", "order", "title", "pk")
    if year is not None:
        queryset = queryset.filter(year__year=year)
    if parent_id is not None:
        queryset = queryset.filter(parent_id=parent_id)
    if status is not None:
        queryset = queryset.filter(status=status)
    items = [_item_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[ItemOut](count=queryset.count(), items=items)


@router.get("/items/{id}", response=ItemOut)
def get_item(request: HttpRequest, id: int) -> ItemOut:
    return _item_out(get_object_or_404(Item, pk=id))


class ReceivedDocumentOut(Schema):
    id: int
    year_id: int
    title: str
    date: datetime.date | None
    notes: str


def _received_document_out(row: ReceivedDocument) -> ReceivedDocumentOut:
    return ReceivedDocumentOut(
        id=row.pk,
        year_id=row.year_id,
        title=row.title,
        date=row.date,
        notes=row.notes,
    )


@router.get("/received-documents", response=Page[ReceivedDocumentOut])
def list_received_documents(
    request: HttpRequest, page: Query[PageParams], year: int | None = None
) -> Page[ReceivedDocumentOut]:
    queryset = ReceivedDocument.objects.order_by("-date", "title", "pk")
    if year is not None:
        queryset = queryset.filter(year__year=year)
    items = [_received_document_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[ReceivedDocumentOut](count=queryset.count(), items=items)


@router.get("/received-documents/{id}", response=ReceivedDocumentOut)
def get_received_document(request: HttpRequest, id: int) -> ReceivedDocumentOut:
    return _received_document_out(get_object_or_404(ReceivedDocument, pk=id))


class AttachmentOut(Schema):
    id: int
    item_id: int | None
    received_document_id: int | None
    file_type_id: int | None
    title: str
    date: datetime.date | None
    notes: str


def _attachment_out(row: Attachment) -> AttachmentOut:
    return AttachmentOut(
        id=row.pk,
        item_id=row.item_id,
        received_document_id=row.received_document_id,
        file_type_id=row.file_type_id,
        title=row.title,
        date=row.date,
        notes=row.notes,
    )


@router.get("/attachments", response=Page[AttachmentOut])
def list_attachments(
    request: HttpRequest,
    page: Query[PageParams],
    year: int | None = None,
    item_id: int | None = None,
    received_document_id: int | None = None,
    file_type_id: int | None = None,
) -> Page[AttachmentOut]:
    queryset = Attachment.objects.order_by("title", "pk")
    if year is not None:
        queryset = queryset.filter(Q(item__year__year=year) | Q(received_document__year__year=year))
    if item_id is not None:
        queryset = queryset.filter(item_id=item_id)
    if received_document_id is not None:
        queryset = queryset.filter(received_document_id=received_document_id)
    if file_type_id is not None:
        queryset = queryset.filter(file_type_id=file_type_id)
    items = [_attachment_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[AttachmentOut](count=queryset.count(), items=items)


@router.get("/attachments/{id}", response=AttachmentOut)
def get_attachment(request: HttpRequest, id: int) -> AttachmentOut:
    return _attachment_out(get_object_or_404(Attachment, pk=id))


class FinancialYearStatusHistoryOut(Schema):
    id: int
    financial_year_id: int
    from_status: str | None
    to_status: str
    transitioned_at: datetime.datetime


def _financial_year_status_history_out(row: FinancialYearStatusHistory) -> FinancialYearStatusHistoryOut:
    return FinancialYearStatusHistoryOut(
        id=row.pk,
        financial_year_id=row.financial_year_id,
        from_status=row.from_status,
        to_status=row.to_status,
        transitioned_at=row.transitioned_at,
    )


@router.get("/financial-year-status-history", response=Page[FinancialYearStatusHistoryOut])
def list_financial_year_status_history(
    request: HttpRequest, page: Query[PageParams], year: int | None = None
) -> Page[FinancialYearStatusHistoryOut]:
    queryset = FinancialYearStatusHistory.objects.order_by("-transitioned_at", "-pk")
    if year is not None:
        queryset = queryset.filter(financial_year__year=year)
    items = [_financial_year_status_history_out(row) for row in queryset[page.offset : page.offset + page.limit]]
    return Page[FinancialYearStatusHistoryOut](count=queryset.count(), items=items)


@router.get("/financial-year-status-history/{id}", response=FinancialYearStatusHistoryOut)
def get_financial_year_status_history(request: HttpRequest, id: int) -> FinancialYearStatusHistoryOut:
    return _financial_year_status_history_out(get_object_or_404(FinancialYearStatusHistory, pk=id))
