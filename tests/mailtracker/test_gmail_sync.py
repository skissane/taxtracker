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
from lifetracker.mailtracker.sync import AttachmentInfo, Changes, LabelInfo, Mailbox, MessageState, Usage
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


# Every wait of a request retried until the adapter gives up.
ALL_RETRY_WAITS = [1, 2, 4, 8, 16, 32, 64, 64]


class GmailAdapterTests(SimpleTestCase):
    @override
    def setUp(self) -> None:
        patcher = mock.patch.object(gmail, "access_token", return_value="access-1")
        self.access_token = patcher.start()
        self.addCleanup(patcher.stop)
        self.sleeps: list[float] = []
        self.clock = 1000.0

    def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.clock += seconds

    def _adapter(self, fake: Gmail, units_per_minute: int = gmail_sync.UNITS_PER_MINUTE) -> gmail_sync.GmailAdapter:
        connection = GmailConnection(account=MailAccount(email="me@example.com"))
        adapter = gmail_sync.GmailAdapter(
            connection, sleep=self._sleep, clock=lambda: self.clock, units_per_minute=units_per_minute
        )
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
        answers = [fake_response(429, {"error": {"message": "Too many"}})] * (len(ALL_RETRY_WAITS) + 1)
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): answers})
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "429: Too many") as raised:
            self._adapter(fake).labels()
        self.assertEqual(self.sleeps, ALL_RETRY_WAITS)
        self.assertEqual(raised.exception.status, 429)

    def test_retries_quota_errors(self) -> None:
        cases = {
            "resource exhausted": {"error": {"code": 403, "status": "RESOURCE_EXHAUSTED", "message": "Quota exceeded"}},
            "quota exceeded": {"error": {"errors": [{"reason": "quotaExceeded", "domain": "usageLimits"}]}},
            "user rate limit": {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}},
        }
        for name, body in cases.items():
            with self.subTest(name):
                answers = [fake_response(403, body), fake_response(200, {"labels": []})]
                self.assertEqual(self._adapter(Gmail({("GET", "/gmail/v1/users/me/labels"): answers})).labels(), [])

    def test_error_message_names_reasons(self) -> None:
        body = {"error": {"message": "Daily Limit Exceeded", "errors": [{"reason": "dailyLimitExceeded"}]}}
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): [fake_response(403, body)]})
        with self.assertRaisesRegex(gmail_sync.GmailApiError, r"403 \(dailyLimitExceeded\): Daily Limit Exceeded"):
            self._adapter(fake).labels()
        self.assertEqual(self.sleeps, [])

    def test_paces_requests_to_quota(self) -> None:
        # Each labels.list costs 1 unit, so with 2 a minute the third waits for the first's minute to pass.
        fake = Gmail({("GET", "/gmail/v1/users/me/labels"): [fake_response(200, {"labels": []}) for _ in range(3)]})
        adapter = self._adapter(fake, units_per_minute=2)
        adapter.labels()
        self.clock += 10
        adapter.labels()
        adapter.labels()
        self.assertEqual(self.sleeps, [50])
        self.assertEqual(adapter.usage(), Usage(quota_units=3, wait_seconds=50))

    def test_request_over_budget_waits_for_empty_window(self) -> None:
        ids = [f"m{i}" for i in range(3)]
        fake = self._batch(
            batch_response({i: (200, {"id": i}) for i in ids[:1]}), batch_response({i: (200, {"id": i}) for i in ids})
        )()
        adapter = self._adapter(fake, units_per_minute=30)
        adapter.states(ids[:1])
        adapter.states(ids)
        # 20 units, then 60, more than the budget, once the 20 is a minute old.
        self.assertEqual(self.sleeps, [60])
        self.assertEqual(adapter.usage().quota_units, 80)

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

    def test_list_headers(self) -> None:
        with_list = metadata("m1")
        with_list["payload"]["headers"] += [
            {"name": "List-Id", "value": "=?utf-8?q?Caf=C3=A9_news?= <news.example.com>"},
            {"name": "List-Unsubscribe", "value": "<mailto:leave@example.com>"},
        ]
        state = {"id": "m1", "labelIds": ["INBOX"], "payload": {"headers": with_list["payload"]["headers"][-2:]}}
        fake = self._batch(batch_response({"m1": (200, with_list)}), batch_response({"m1": (200, state)}))()
        adapter = self._adapter(fake)
        [message] = adapter.messages(["m1"])
        [stored] = adapter.states(["m1"])
        for got in (message, stored):
            self.assertEqual(got.list_id_header, "Café news <news.example.com>")
            self.assertEqual(got.list_unsubscribe, "<mailto:leave@example.com>")
        get_message, get_state = (batch["m1"] for batch in fake.batches())
        self.assertIn("metadataHeaders=List-Id&metadataHeaders=List-Unsubscribe", get_message)
        self.assertEqual(
            get_state,
            "GET /gmail/v1/users/me/messages/m1"
            "?format=metadata&metadataHeaders=List-Id&metadataHeaders=List-Unsubscribe HTTP/1.1",
        )
        without = self._batch(batch_response({"m1": (200, metadata("m1"))}))()
        [plain] = self._adapter(without).states(["m1"])
        self.assertEqual((plain.list_id_header, plain.list_unsubscribe), ("", ""))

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
        fake = self._batch(*[batch_response({"m1": rate_limited()}) for _ in range(len(ALL_RETRY_WAITS) + 1)])()
        with self.assertRaisesRegex(gmail_sync.GmailApiError, r"message m1: 403 \(rateLimitExceeded\): Slow down"):
            self._adapter(fake).states(["m1"])
        self.assertEqual(self.sleeps, ALL_RETRY_WAITS)

    def test_batch_costs(self) -> None:
        with_attachment = metadata("m2", mime_type="multipart/mixed")
        fake = self._batch(
            batch_response({"m1": (200, metadata("m1")), "m2": (200, with_attachment)}),
            batch_response({"m2": (200, {"id": "m2", "payload": {}})}),
            batch_response({"m1": (200, {"id": "m1"})}),
        )()
        adapter = self._adapter(fake)
        adapter.messages(["m1", "m2"])
        adapter.states(["m1"])
        # Two metadata GETs at 20, one full at 60, and one for a state at 20.
        self.assertEqual(adapter.usage(), Usage(quota_units=120, wait_seconds=0))

    def test_cursor(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/profile"): [fake_response(200, {"historyId": 12345})]})
        self.assertEqual(self._adapter(fake).cursor(), "12345")

    def test_changes(self) -> None:
        def entries(*ids: str) -> list[dict[str, Any]]:
            return [{"message": {"id": i, "labelIds": ["INBOX"]}} for i in ids]

        pages = [
            fake_response(
                200,
                {
                    "history": [
                        {"id": "11", "messagesAdded": entries("new", "added-then-deleted")},
                        {"id": "12", "labelsAdded": entries("read", "new")},
                    ],
                    "nextPageToken": "p2",
                    "historyId": "15",
                },
            ),
            fake_response(
                200,
                {
                    "history": [
                        {"id": "13", "labelsRemoved": entries("read", "archived")},
                        {"id": "14", "messagesDeleted": entries("added-then-deleted", "old")},
                    ],
                    "historyId": "15",
                },
            ),
        ]
        fake = Gmail({("GET", "/gmail/v1/users/me/history"): pages})
        self.assertEqual(
            self._adapter(fake).changes("10"),
            Changes(added=["new"], changed=["read", "archived"], deleted=["added-then-deleted", "old"], cursor="15"),
        )
        first, second = (kwargs["params"] for _, _, kwargs in fake.calls)
        self.assertIn(("startHistoryId", "10"), first)
        self.assertEqual(
            {v for k, v in first if k == "historyTypes"},
            {"messageAdded", "messageDeleted", "labelAdded", "labelRemoved"},
        )
        self.assertEqual([v for k, v in second if k == "pageToken"], ["p2"])

    def test_no_changes(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/history"): [fake_response(200, {"historyId": "10"})]})
        self.assertEqual(self._adapter(fake).changes("10"), Changes([], [], [], "10"))

    def test_expired_cursor(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/history"): [fake_response(404, {"error": {"message": "Not found"}})]})
        self.assertIsNone(self._adapter(fake).changes("1"))

    def test_changes_error(self) -> None:
        fake = Gmail({("GET", "/gmail/v1/users/me/history"): [fake_response(400, {"error": {"message": "Bad"}})]})
        with self.assertRaisesRegex(gmail_sync.GmailApiError, "history: 400: Bad"):
            self._adapter(fake).changes("1")

    def test_needs_reconnect_propagates(self) -> None:
        self.access_token.side_effect = gmail.NeedsReconnectError("Needs reconnecting")
        with self.assertRaises(gmail.NeedsReconnectError):
            self._adapter(Gmail({}))
