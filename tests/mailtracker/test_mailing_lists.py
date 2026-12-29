"""Tests for mailtracker/mailing_lists.py."""

import datetime

from django.test import TestCase

from lifetracker.mailtracker.mailing_lists import ListId, mailing_list_for, parse_list_id
from lifetracker.mailtracker.models import MailingList

WHEN = datetime.datetime(2026, 12, 1, 9, 30, tzinfo=datetime.UTC)


class ParseListIdTests(TestCase):
    def test_parses(self) -> None:
        cases = {
            "Python Announce <python-announce.python.org>": ListId("python-announce.python.org", "Python Announce"),
            "<Bar.Example.COM>": ListId("bar.example.com", ""),
            '"Quoted  name" < bar .example.com\r\n >': ListId("bar.example.com", "Quoted name"),
            "Odd <x> name <real.example.com>": ListId("real.example.com", "Odd <x> name"),
            "  bare.example.com ": ListId("bare.example.com", ""),
        }
        for header, expected in cases.items():
            with self.subTest(header):
                self.assertEqual(parse_list_id(header), expected)

    def test_names_no_list(self) -> None:
        for header in ("", "   ", "Name <>", "Name < >"):
            with self.subTest(header):
                self.assertIsNone(parse_list_id(header))


class MailingListForTests(TestCase):
    def test_none_without_list(self) -> None:
        self.assertIsNone(mailing_list_for("", WHEN))
        self.assertFalse(MailingList.objects.exists())

    def test_one_list_per_normalized_id(self) -> None:
        first = mailing_list_for("Bar <Bar.example.com>", WHEN)
        self.assertEqual(mailing_list_for("<bar.EXAMPLE.com>", WHEN), first)
        self.assertEqual(MailingList.objects.count(), 1)

    def test_takes_latest_messages_name(self) -> None:
        later = WHEN + datetime.timedelta(days=1)
        mailing_list_for("Old name <news.example.com>", WHEN)
        mailing_list_for("New name <news.example.com>", later)
        # An earlier message, synced after, and one with no name, leave it.
        mailing_list_for("Older name <news.example.com>", WHEN - datetime.timedelta(days=1))
        mailing_list_for("<news.example.com>", later + datetime.timedelta(days=1))
        news = MailingList.objects.get()
        self.assertEqual((news.name, news.name_received_at, str(news)), ("New name", later, "New name"))

    def test_str_without_name(self) -> None:
        self.assertEqual(str(mailing_list_for("<news.example.com>", WHEN)), "news.example.com")
