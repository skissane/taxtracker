"""Tests for mailtracker/gmail_sync.py, with Gmail's HTTP faked."""

import datetime
import email.parser
import email.policy
import json
import urllib.parse
from collections.abc import Callable
from typing import Any, override
from unittest import mock

import requests
from django.test import SimpleTestCase

from lifetracker.mailtracker import gmail, gmail_sync
from lifetracker.mailtracker.models import GmailConnection, MailAccount, MailLabel
from lifetracker.mailtracker.sync import AttachmentInfo, LabelInfo, Mailbox, MessageState
from tests.mailtracker.test_gmail import fake_response

BATCH_BOUNDARY = "batch_response"


def batch_response(parts: dict[str, tuple[int, Any]]) -> requests.Response:
    """A batch response with, for each Content-ID, its part's status and JSON body."""
    body = "".join(
        f"--{BATCH_BOUNDARY}\r\nContent-Type: application/http\r\nContent-ID: <response-{content_id}>\r\n\r\n"
        f"HTTP/1.1 {status} X\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(data)}\r\n"
        for content_id, (status, data) in parts.items()
    )
    response = fake_response(200, (body + f"--{BATCH_BOUNDARY}--\r\n").encode())
    response.headers["Content-Type"] = f"multipart/mixed; boundary={BATCH_BOUNDARY}"
    return response


def batch_requests(body: bytes, content_type: str) -> dict[str, str]:
    """A batch request's inner request lines, by Content-ID."""
    parsed = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\n\r\n" + body
    )
    requests_by_id: dict[str, str] = {}
    for part in parsed.iter_parts():
        payload = part.get_payload(decode=True)
        assert isinstance(payload, bytes)
        requests_by_id[str(part["Content-ID"]).strip("<>")] = payload.decode().split("\r\n")[0]
    return requests_by_id


def rate_limited() -> tuple[int, Any]:
    return 403, {"error": {"code": 403, "message": "Slow down", "errors": [{"reason": "rateLimitExceeded"}]}}


def metadata(message_id: str, *, mime_type: str = "text/plain", **fields: Any) -> dict[str, Any]:
    return {
        "id": message_id,
        "threadId": f"t-{message_id}",
        "labelIds": ["INBOX", "UNREAD"],
        "internalDate": "1767000000000",
        "sizeEstimate": 2048,
        "payload": {
            "mimeType": mime_type,
            "headers": [
                {"name": "From", "value": "=?utf-8?q?Caf=C3=A9?= <cafe@example.com>"},
                {"name": "To", "value": "Me <me@example.com>, other@example.com"},
                {"name": "Subject", "value": "Your order"},
                {"name": "Date", "value": "Mon, 29 Dec 2026 10:00:00 +1100"},
                {"name": "Message-ID", "value": "<order@example.com>"},
            ],
        },
    } | fields


class Gmail:
    """A fake Gmail: ``answers`` maps a (method, path) to what it answers,
    in turn, and ``calls`` records each request."""

    def __init__(self, answers: dict[tuple[str, str], list[requests.Response]]) -> None:
        self.answers = answers
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        path = urllib.parse.urlsplit(url).path
        self.calls.append((method, path, kwargs))
        return self.answers[method, path].pop(0)

    def batches(self) -> list[dict[str, str]]:
        return [
            batch_requests(kwargs["data"], kwargs["headers"]["Content-Type"])
            for method, path, kwargs in self.calls
            if path == "/batch/gmail/v1"
        ]


class GmailAdapterTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        patcher = mock.patch.object(gmail, "access_token", return_value="access-1")
        self.access_token = patcher.start()
        self.addCleanup(patcher.stop)
        self.sleeps: list[float] = []

    def _adapter(self, fake: Gmail) -> gmail_sync.GmailAdapter:
        connection = GmailConnection(account=MailAccount(email="me@example.com"))
        adapter = gmail_sync.GmailAdapter(connection, sleep=self.sleeps.append)
        patcher = mock.patch.object(adapter._session, "request", side_effect=fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        return adapter

    def _batch(self, *answers: requests.Response) -> Callable[[], Gmail]:
        return lambda: Gmail({("POST", "/batch/gmail/v1"): list(answers)})

    def test_uses_access_token(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): [fake_response(200, {})]})
        self._adapter(fake).labels()
        self.assertEqual(self._adapter(fake)._session.headers["Authorization"], "Bearer access-1")

    def test_labels(self) -> None:
        answer = {"labels": [{"id": "INBOX", "name": "INBOX", "type": "system"}, {"id": "Label_1", "name": "Work"}]}
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): [fake_response(200, answer)]})
        self.assertEqual(
            self._adapter(fake).labels(),
            [LabelInfo("INBOX", "INBOX", MailLabel.Type.SYSTEM), LabelInfo("Label_1", "Work", MailLabel.Type.USER)],
        )

    def test_message_ids_paginates(self) -> None:
        pages = [
            fake_response(200, {"messages": [{"id": "a"}, {"id": "b"}], "nextPageToken": "p2"}),
            fake_response(200, {"messages": [{"id": "c"}]}),
        ]
        fake = Gmail({("GET", "/gmail/v1/users/me/messages"): pages})
        since = datetime.datetime(2026, 12, 22, tzinfo=datetime.UTC)
        self.assertEqual(self._adapter(fake).message_ids(since), ["a", "b", "c"])
        params = [kwargs["params"] for _, _, kwargs in fake.calls]
        self.assertEqual(params[0]["q"], f"after:{int(since.timestamp())} -in:drafts")
        self.assertNotIn("includeSpamTrash", params[0])
        self.assertEqual(params[1]["pageToken"], "p2")

    def test_retries_rate_limited_request(self) -> None:
        answers = [fake_response(429, {}), fake_response(503, b"not json"), fake_response(200, {"labels": []})]
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): answers})
        self.assertEqual(self._adapter(fake).labels(), [])
        self.assertEqual(self.sleeps, [1, 2])

    def test_gives_up(self) -> None:
        answers = [fake_response(429, {"error": {"message": "Too many"}})] * 6
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): answers})
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "429: Too many"):
            self._adapter(fake).labels()
        self.assertEqual(self.sleeps, [1, 2, 4, 8, 16])

    def test_other_error_fails_at_once(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): [fake_response(403, rate_limited()[1] | {"error": {}})]})
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "labels: 403"):
            self._adapter(fake).labels()
        self.assertEqual(self.sleeps, [])

    def test_unreachable(self) -> None:
        fake = Gmail({})
        adapter = self._adapter(fake)
        with (
            mock.patch.object(adapter._session, "request", side_effect=requests.ConnectionError("down")),
            self.assertRaisesRegex(gmail_sync.GmailApiError, "Couldn't reach Gmail: down"),
        ):
            adapter.labels()

    def test_messages(self) -> None:
        with_attachment = metadata("m2", mime_type="multipart/mixed", labelIds=["INBOX"])
        full = {
            "id": "m2",
            "payload": {
                "parts": [
                    {"mimeType": "text/plain", "filename": "", "body": {"size": 10}},
                    {"mimeType": "application/pdf", "filename": "invoice.pdf", "body": {"size": 1234}},
                    {"mimeType": "multipart/related", "parts": [{"filename": "logo.png", "body": {}}]},
                ]
            },
        }
        fake = self._batch(
            batch_response({"m1": (200, metadata("m1")), "m2": (200, with_attachment), "gone": (404, {})}),
            batch_response({"m2": (200, full)}),
        )()
        m1, m2 = self._adapter(fake).messages(["m1", "m2", "gone"])
        first, second = fake.batches()
        self.assertEqual(set(first), {"m1", "m2", "gone"})
        self.assertTrue(first["m1"].startswith("GET /gmail/v1/users/me/messages/m1?format=metadata&metadataHeaders="))
        self.assertEqual(second, {"m2": "GET /gmail/v1/users/me/messages/m2?format=full HTTP/1.1"})
        self.assertEqual(m1.sender, Mailbox("Café", "cafe@example.com"))
        self.assertEqual(m1.to, [Mailbox("Me", "me@example.com"), Mailbox("", "other@example.com")])
        self.assertEqual(
            (m1.thread_id, m1.subject, m1.message_id_header), ("t-m1", "Your order", "<order@example.com>")
        )
        self.assertEqual(m1.date_header, datetime.datetime(2026, 12, 28, 23, 0, tzinfo=datetime.UTC))
        self.assertEqual(m1.received_at, datetime.datetime.fromtimestamp(1767000000, tz=datetime.UTC))
        self.assertEqual((m1.is_read, m1.size_estimate, m1.attachments), (False, 2048, ()))
        self.assertTrue(m2.is_read)
        self.assertEqual(
            m2.attachments,
            [AttachmentInfo("invoice.pdf", "application/pdf", 1234), AttachmentInfo("logo.png", "", None)],
        )

    def test_messages_skip_drafts_and_spam(self) -> None:
        fake = self._batch(
            batch_response(
                {"d": (200, metadata("d", labelIds=["DRAFT"])), "s": (200, metadata("s", labelIds=["SPAM"]))}
            )
        )()
        self.assertEqual(self._adapter(fake).messages(["d", "s"]), [])

    def test_odd_headers(self) -> None:
        odd = metadata("m1")
        odd["payload"]["headers"] = [
            {"name": "from", "value": "Undisclosed recipients:;"},
            {"name": "Date", "value": "not a date"},
            {"name": "Subject", "value": "=?bogus-charset?q?x?="},
        ]
        naive = metadata("m2")
        naive["payload"]["headers"] = [{"name": "Date", "value": "Mon, 29 Dec 2026 10:00:00 -0000"}]
        fake = self._batch(batch_response({"m1": (200, odd), "m2": (200, naive)}))()
        m1, m2 = self._adapter(fake).messages(["m1", "m2"])
        self.assertEqual(m1.sender, Mailbox("Undisclosed recipients:;", ""))
        self.assertIsNone(m1.date_header)
        self.assertEqual(m1.subject, "=?bogus-charset?q?x?=")
        self.assertEqual(m2.date_header, datetime.datetime(2026, 12, 29, 10, 0, tzinfo=datetime.UTC))

    def test_states_in_batches_retrying_rate_limited(self) -> None:
        ids = [f"m{i}" for i in range(gmail_sync.BATCH_SIZE + 1)]
        first = {message_id: (200, {"id": message_id, "labelIds": ["INBOX"]}) for message_id in ids[1:-1]}
        first["m0"] = rate_limited()
        fake = self._batch(
            batch_response(first),
            batch_response({"m0": (200, {"id": "m0", "labelIds": ["UNREAD", "Label_1"]})}),
            batch_response({ids[-1]: (200, {"id": ids[-1], "labelIds": ["TRASH"]})}),
        )()
        states = self._adapter(fake).states(ids)
        self.assertEqual([len(batch) for batch in fake.batches()], [gmail_sync.BATCH_SIZE, 1, 1])
        self.assertEqual(self.sleeps, [1])
        self.assertEqual(len(states), gmail_sync.BATCH_SIZE)
        self.assertIn(MessageState("m0", False, frozenset({"UNREAD", "Label_1"})), states)
        self.assertIn(MessageState("m1", True, frozenset({"INBOX"})), states)

    def test_batch_part_errors(self) -> None:
        cases = {
            "refused": (batch_response({"m1": (400, {"error": {"message": "Bad"}})}), "message m1: 400: Bad"),
            "missing": (batch_response({"m2": (200, {})}), "nothing for message m1"),
            "not multipart": (fake_response(200, {}), "wasn't multipart"),
        }
        for name, (answer, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(gmail_sync.GmailApiError, message):
                self._adapter(self._batch(answer)()).states(["m1"])

    def test_batch_part_not_http_response(self) -> None:
        answer = batch_response({"m1": (200, {})})
        answer._content = answer.content.replace(b"HTTP/1.1 200 X", b"garbage")
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "no status"):
            self._adapter(self._batch(answer)()).states(["m1"])

    def test_batch_gives_up_on_rate_limit(self) -> None:
        fake = self._batch(*[batch_response({"m1": rate_limited()}) for _ in range(6)])()
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "message m1: 403: Slow down"):
            self._adapter(fake).states(["m1"])
        self.assertEqual(self.sleeps, [1, 2, 4, 8, 16])

    def test_needs_reconnect_propagates(self) -> None:
        self.access_token.side_effect = gmail.NeedsReconnectError("Needs reconnecting")
        with self.assertRaises(gmail.NeedsReconnectError):
            self._adapter(Gmail({}))
