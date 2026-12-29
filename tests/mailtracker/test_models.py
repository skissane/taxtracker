from django.db import IntegrityError
from django.test import TestCase

from lifetracker.mailtracker.models import MailAccount, MailAttachment, MailLabel
from tests.mailtracker.factories import make_message


class MailModelTests(TestCase):
    def test_account_defaults(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        self.assertEqual(str(account), "me@example.com")
        self.assertEqual(account.provider, MailAccount.Provider.GMAIL)
        self.assertEqual(account.lookback_days, 7)

    def test_label_str_and_uniqueness(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        label = MailLabel.objects.create(account=account, label_id="INBOX", name="INBOX", type=MailLabel.Type.SYSTEM)
        self.assertEqual(str(label), "INBOX (me@example.com)")
        other = MailAccount.objects.create(email="other@example.com")
        MailLabel.objects.create(account=other, label_id="INBOX", name="INBOX")
        with self.assertRaises(IntegrityError):
            MailLabel.objects.create(account=account, label_id="INBOX", name="Inbox again")

    def test_message_str_and_uniqueness(self) -> None:
        account = MailAccount.objects.create(email="me@example.com")
        message = make_message(account, "m1", subject="Hello")
        self.assertEqual(str(message), "Hello")
        self.assertEqual(message.to, [])
        self.assertEqual(str(make_message(account, "m2")), "(no subject)")
        with self.assertRaises(IntegrityError):
            make_message(account, "m1")

    def test_attachment_str(self) -> None:
        message = make_message(MailAccount.objects.create(email="me@example.com"), "m1")
        self.assertEqual(str(MailAttachment.objects.create(message=message, filename="a.pdf")), "a.pdf")
        self.assertEqual(str(MailAttachment.objects.create(message=message)), "(no filename)")
