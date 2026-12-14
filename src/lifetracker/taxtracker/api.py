"""The REST API's tax tracker endpoints. Read-only."""

import datetime

from django.http import HttpRequest
from django.shortcuts import get_object_or_404
from ninja import Query, Router, Schema

from lifetracker.api.pagination import Page, PageParams
from lifetracker.taxtracker.models import FinancialYear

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
