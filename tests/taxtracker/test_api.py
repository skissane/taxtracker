"""Tests for the REST API's tax tracker endpoints (taxtracker/api.py)."""

import datetime
from typing import override

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.core.models import FileType
from lifetracker.taxtracker.models import Attachment, FinancialYear, FinancialYearStatusHistory, Item, ReceivedDocument
from tests.api.resources import ResourceTestCase


class FinancialYearAPITests(TestCase):
    @override
    def setUp(self) -> None:
        self.client.force_login(User.objects.create_superuser("admin", "admin@example.com", "password"))
        FinancialYear.objects.create(year=2025, notes="Notes")
        FinancialYear.objects.create(year=2024, lodgement_date_override=datetime.date(2025, 3, 31))

    def test_list_earliest_first(self) -> None:
        response = self.client.get(reverse("api:list_financial_years"))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["count"], 2)
        self.assertEqual([item["year"] for item in body["items"]], [2024, 2025])
        self.assertEqual(
            body["items"][0],
            {
                "id": FinancialYear.objects.get(year=2024).pk,
                "year": 2024,
                "status": "pending_submission",
                "notes": "",
                "lodgement_date_override": "2025-03-31",
            },
        )

    def test_list_pages(self) -> None:
        response = self.client.get(reverse("api:list_financial_years"), {"limit": 1, "offset": 1})
        self.assertEqual(response.json()["count"], 2)
        self.assertEqual([item["year"] for item in response.json()["items"]], [2025])

    def test_get(self) -> None:
        response = self.client.get(reverse("api:get_financial_year", args=[2025]))
        self.assertEqual(response.json()["notes"], "Notes")
        self.assertEqual(self.client.get(reverse("api:get_financial_year", args=[2030])).status_code, 404)


class TaxResourceTests(ResourceTestCase):
    def test_items(self) -> None:
        year = FinancialYear.objects.create(year=2025)
        root = Item.objects.create(year=year, title="Tax")
        children = [Item.objects.create(year=year, parent=root, title="Tax", status="done", order=2) for _ in range(2)]
        Item.objects.create(year=FinancialYear.objects.create(year=2024), title="Other")
        rows = [
            dict(id=i.pk, year_id=year.pk, parent_id=i.parent_id, title="Tax", status=i.status, notes="", order=i.order)
            for i in [root, *children]
        ]
        self.check_page("taxtracker/items", *rows, year=2025)
        self.check_page("taxtracker/items", *rows[1:], year=2025, parent_id=root.pk, status="done")
        self.check_page("taxtracker/items", parent_id=root.pk, status="pending")

    def test_documents_and_attachments(self) -> None:
        year = FinancialYear.objects.create(year=2025)
        item = Item.objects.create(year=year, title="Tax")
        doc = ReceivedDocument.objects.create(year=year, title="Letter")
        dated = [
            ReceivedDocument.objects.create(year=year, title="Letter", date=datetime.date(2025, 4, 1), notes="Signed")
            for _ in range(2)
        ]
        other = ReceivedDocument.objects.create(year=FinancialYear.objects.create(year=2024), title="Other")
        self.check_page(
            "taxtracker/received-documents",
            *(dict(id=d.pk, year_id=year.pk, title="Letter", date="2025-04-01", notes="Signed") for d in dated),
            dict(id=doc.pk, year_id=year.pk, title="Letter", date=None, notes=""),
            year=2025,
        )
        ft = FileType.objects.create(short_name="Test", full_name="Test file")
        a = Attachment.objects.create(item=item, title="Scan", file="private", file_type=ft)
        b = Attachment.objects.create(received_document=doc, title="Scan", file="secret")
        Attachment.objects.create(received_document=other, title="Other", file="hidden")
        first = dict(
            id=a.pk, item_id=item.pk, received_document_id=None, file_type_id=ft.pk, title="Scan", date=None, notes=""
        )
        second = dict(
            id=b.pk, item_id=None, received_document_id=doc.pk, file_type_id=None, title="Scan", date=None, notes=""
        )
        path = "taxtracker/attachments"
        self.check_page(path, first, second, year=2025)
        with self.assertNumQueries(4):
            self.client.get("/api/v1/taxtracker/attachments", {"year": 2025})
        self.check_page(path, first, file_type_id=ft.pk)
        self.check_page(path, first, item_id=item.pk, file_type_id=ft.pk)
        self.check_page(path, second, received_document_id=doc.pk)
        self.check_page(path, item_id=item.pk, received_document_id=doc.pk)

    def test_history(self) -> None:
        year = FinancialYear.objects.create(year=2025)
        FinancialYear.objects.create(year=2024)
        initial = year.status_history.get()
        initial.transitioned_at = datetime.datetime(2025, 1, 1, tzinfo=datetime.UTC)
        initial.save()
        change = FinancialYearStatusHistory.objects.create(
            financial_year=year, from_status=year.status, to_status="submitted", transitioned_at=initial.transitioned_at
        )
        stamp = "2025-01-01T00:00:00Z"
        self.check_page(
            "taxtracker/financial-year-status-history",
            dict(
                id=change.pk,
                financial_year_id=year.pk,
                from_status=year.status,
                to_status="submitted",
                transitioned_at=stamp,
            ),
            dict(
                id=initial.pk, financial_year_id=year.pk, from_status=None, to_status=year.status, transitioned_at=stamp
            ),
            year=2025,
        )
