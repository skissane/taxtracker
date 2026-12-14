"""Tests for the REST API's tax tracker endpoints (taxtracker/api.py)."""

import datetime
from typing import override

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from lifetracker.taxtracker.models import FinancialYear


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
