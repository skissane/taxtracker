"""The Gmail adapter for ``sync`` (issues #451 and #455), over Gmail's REST API.

It lists the labels, then the ids of messages after the cutoff, leaving out
drafts (by the query) and spam and trash (as ``includeSpamTrash`` is off). Or
for an incremental sync, it asks ``history.list`` what changed since the
mailbox's history id at the last sync. New messages are fetched with
``format=metadata``, and again with ``format=full`` only when their top-level
type is ``multipart/mixed``, the usual sign of attachments, for the
attachments' names, types and sizes. Their data is never fetched. Messages
already stored are fetched with ``format=metadata`` too, but only for the
mailing list headers, with their labels and read status. That costs the same
as ``format=minimal``, and fills in those headers on messages stored before the
sync fetched them (issue #459). Messages are fetched in batch requests.

Gmail allows each user 6,000 quota units a minute, and a message costs 20 units
(60 with ``format=full``), so a sync of a few hundred messages needs minutes.
``_Quota`` paces requests to stay under that, and a request Gmail still
rate-limits is retried with exponential backoff, for long enough that the
minute's quota resets.
"""

import collections
import dataclasses
import datetime
import email.header
import email.parser
import email.policy
import email.utils
import json
import secrets
import time
import urllib.parse
from collections.abc import Callable, Iterator, Sequence
from typing import Any

import requests

from lifetracker.mailtracker import gmail
from lifetracker.mailtracker.models import GmailConnection, MailLabel
from lifetracker.mailtracker.sync import (
    AttachmentInfo,
    Changes,
    LabelInfo,
    Mailbox,
    MessageInfo,
    MessageState,
    Usage,
)

API_ROOT = "https://gmail.googleapis.com"
BATCH_URL = f"{API_ROOT}/batch/gmail/v1"
_MESSAGES_PATH = "/gmail/v1/users/me/messages"
_HISTORY_PATH = "/gmail/v1/users/me/history"
_PROFILE_PATH = "/gmail/v1/users/me/profile"
_LABELS_PATH = "/gmail/v1/users/me/labels"
# Gmail allows 100 calls a batch, but advises fewer to avoid rate limits.
BATCH_SIZE = 50
# Gmail's most ids a page of messages.list.
_PAGE_SIZE = 500
_LIST_HEADERS = ("List-Id", "List-Unsubscribe")
_METADATA_HEADERS = ("From", "To", "Cc", "Bcc", "Subject", "Date", "Message-ID", *_LIST_HEADERS)
# A message with any of these isn't mail to track. The list query already
# leaves them out, but its index can lag behind a message's labels.
_EXCLUDED_LABELS = frozenset({"DRAFT", "SPAM", "TRASH"})
_RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded"})
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Waits of 1, 2, 4, 8, 16, 32, 64 and 64 seconds, then give up: over three
# minutes, so a rate limit has a few chances to reset.
_MAX_RETRIES = 8
_MAX_RETRY_WAIT_SECONDS = 64
_TIMEOUT_SECONDS = 60

# Gmail's quota is 6,000 units a minute per user; this leaves room for any other
# client of the same Google Cloud project, and for Gmail counting differently.
UNITS_PER_MINUTE = 5000
_QUOTA_WINDOW_SECONDS = 60.0
# What each method costs, in quota units.
_LABELS_COST = 1
_PROFILE_COST = 1
_HISTORY_COST = 2
_LIST_COST = 5
_GET_COST = 20
_GET_FULL_COST = 60
_HISTORY_TYPES = ("messageAdded", "messageDeleted", "labelAdded", "labelRemoved")


class GmailApiError(Exception):
    """Gmail refused a request (with its HTTP ``status``), or couldn't be reached (``status`` None)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _retry_wait(attempt: int) -> float:
    return float(min(2**attempt, _MAX_RETRY_WAIT_SECONDS))


@dataclasses.dataclass(frozen=True)
class _Response:
    status: int
    body: Any

    def _error(self) -> dict[str, Any]:
        error = self.body.get("error") if isinstance(self.body, dict) else None
        return error if isinstance(error, dict) else {}

    def _reasons(self) -> list[str]:
        errors = self._error().get("errors")
        return (
            [str(e["reason"]) for e in errors if isinstance(e, dict) and "reason" in e]
            if isinstance(errors, list)
            else []
        )

    def error_message(self) -> str:
        """The status, with Gmail's reasons and message if it gave them."""
        reasons = " ".join(f"({reason})" for reason in self._reasons())
        status = f"{self.status} {reasons}" if reasons else str(self.status)
        message = self._error().get("message")
        return f"{status}: {message}" if message else status

    def should_retry(self) -> bool:
        if self.status in _RETRY_STATUSES:
            return True
        if self.status != 403:
            return False
        # Google's newer quota errors say RESOURCE_EXHAUSTED, with or without a reason.
        return self._error().get("status") == "RESOURCE_EXHAUSTED" or bool(_RATE_LIMIT_REASONS & set(self._reasons()))


def _json(content: bytes) -> Any:
    try:
        return json.loads(content)
    except ValueError:
        return None


def _parse_batch(content_type: str, content: bytes) -> dict[str, _Response]:
    """A batch response's parts' responses, by their requests' Content-IDs."""
    parsed = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + content
    )
    if not parsed.is_multipart():
        raise GmailApiError("Gmail's batch response wasn't multipart.")
    responses: dict[str, _Response] = {}
    for part in parsed.iter_parts():
        content_id = str(part.get("Content-ID", "")).strip("<>").removeprefix("response-")
        payload = part.get_payload(decode=True)
        # Not bytes for a part that is itself multipart, which then has no status.
        head, _, body = (payload if isinstance(payload, bytes) else b"").replace(b"\r\n", b"\n").partition(b"\n\n")
        status_line = head.split(b"\n", 1)[0].split()
        if len(status_line) < 2 or not status_line[1].isdigit():
            raise GmailApiError("Gmail's batch response had a part with no status.")
        responses[content_id] = _Response(int(status_line[1]), _json(body))
    return responses


def _sort_batch(
    ids: Sequence[str], responses: dict[str, _Response], *, can_retry: bool
) -> tuple[list[dict[str, Any]], list[str]]:
    """The messages a batch found, and the ids to try again, leaving out
    those that have gone (404). Raises ``GmailApiError`` for any other failure."""
    found: list[dict[str, Any]] = []
    retry: list[str] = []
    for message_id in ids:
        response = responses.get(message_id)
        if response is None:
            raise GmailApiError(f"Gmail's batch response had nothing for message {message_id}.")
        if response.status == 200 and isinstance(response.body, dict):
            found.append(response.body)
        elif response.should_retry() and can_retry:
            retry.append(message_id)
        elif response.status != 404:
            raise GmailApiError(f"Gmail refused message {message_id}: {response.error_message()}", response.status)
    return found, retry


def _decode_header(value: str) -> str:
    """``value`` with any RFC 2047 encoded words decoded."""
    try:
        return str(email.header.make_header(email.header.decode_header(value)))
    except ValueError, LookupError:
        return value


def _addresses(value: str) -> list[Mailbox]:
    return [Mailbox(_decode_header(name), address) for name, address in email.utils.getaddresses([value]) if address]


def _date(value: str) -> datetime.datetime | None:
    try:
        date = email.utils.parsedate_to_datetime(value)
    except TypeError, ValueError:
        return None
    return date if date.tzinfo is not None else date.replace(tzinfo=datetime.UTC)


def _attachments(payload: dict[str, Any]) -> Iterator[AttachmentInfo]:
    """The parts of a ``format=full`` payload that have a filename."""
    for part in payload.get("parts", []):
        if filename := part.get("filename"):
            size = part.get("body", {}).get("size")
            yield AttachmentInfo(filename, part.get("mimeType", ""), size if isinstance(size, int) else None)
        yield from _attachments(part)


def _headers(data: dict[str, Any]) -> dict[str, str]:
    """A ``format=metadata`` message's headers, by casefolded name, the first of each."""
    headers: dict[str, str] = {}
    for header in data.get("payload", {}).get("headers", []):
        headers.setdefault(str(header.get("name", "")).casefold(), str(header.get("value", "")))
    return headers


def _state(data: dict[str, Any], headers: dict[str, str]) -> MessageState:
    label_ids = frozenset(data.get("labelIds", []))
    return MessageState(
        str(data["id"]),
        "UNREAD" not in label_ids,
        label_ids,
        list_id_header=_decode_header(headers.get("list-id", "")),
        list_unsubscribe=headers.get("list-unsubscribe", ""),
    )


def _message_info(data: dict[str, Any], attachments: Sequence[AttachmentInfo]) -> MessageInfo:
    """A ``format=metadata`` message as a ``MessageInfo``."""
    headers = _headers(data)
    senders = _addresses(headers.get("from", ""))
    state = _state(data, headers)
    return MessageInfo(
        provider_message_id=state.provider_message_id,
        is_read=state.is_read,
        label_ids=state.label_ids,
        list_id_header=state.list_id_header,
        list_unsubscribe=state.list_unsubscribe,
        thread_id=str(data.get("threadId", "")),
        message_id_header=headers.get("message-id", ""),
        sender=senders[0] if senders else Mailbox(_decode_header(headers.get("from", "")), ""),
        to=_addresses(headers.get("to", "")),
        cc=_addresses(headers.get("cc", "")),
        bcc=_addresses(headers.get("bcc", "")),
        subject=_decode_header(headers.get("subject", "")),
        date_header=_date(headers["date"]) if "date" in headers else None,
        received_at=datetime.datetime.fromtimestamp(int(data["internalDate"]) / 1000, tz=datetime.UTC),
        size_estimate=data.get("sizeEstimate"),
        attachments=attachments,
    )


def _has_attachments(data: dict[str, Any]) -> bool:
    return str(data.get("payload", {}).get("mimeType", "")).casefold() == "multipart/mixed"


class _Quota:
    """Paces requests to spend at most ``units_per_minute`` quota units in any
    minute, and counts the units spent and the time waited."""

    def __init__(self, units_per_minute: int, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
        self._units_per_minute = units_per_minute
        self._clock = clock
        self._sleep = sleep
        # When each request in the last minute was sent, and what it cost.
        self._spent: collections.deque[tuple[float, int]] = collections.deque()
        self.used = 0
        self.waited = 0.0

    def wait(self, seconds: float) -> None:
        self._sleep(seconds)
        self.waited += seconds

    def spend(self, units: int) -> None:
        """Wait until ``units`` more fit in the last minute's budget, then
        count them as spent. A request that costs more than the whole budget
        waits only for the window to empty."""
        while True:
            now = self._clock()
            while self._spent and self._spent[0][0] <= now - _QUOTA_WINDOW_SECONDS:
                self._spent.popleft()
            if not self._spent or sum(cost for _, cost in self._spent) + units <= self._units_per_minute:
                break
            self.wait(self._spent[0][0] + _QUOTA_WINDOW_SECONDS - now)
        self._spent.append((self._clock(), units))
        self.used += units


class GmailAdapter:
    """Reads a Gmail account, with a fresh access token from its connection."""

    def __init__(
        self,
        connection: GmailConnection,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        units_per_minute: int = UNITS_PER_MINUTE,
    ) -> None:
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {gmail.access_token(connection)}"
        self._quota = _Quota(units_per_minute, clock, sleep)

    def usage(self) -> Usage:
        return Usage(quota_units=self._quota.used, wait_seconds=self._quota.waited)

    def _send(self, method: str, url: str, cost: int, **kwargs: Any) -> requests.Response:
        """Send a request that costs ``cost`` quota units, retrying with
        backoff while Gmail rate-limits it."""
        attempt = 0
        while True:
            self._quota.spend(cost)
            try:
                response = self._session.request(method, url, timeout=_TIMEOUT_SECONDS, **kwargs)
            except requests.RequestException as e:
                raise GmailApiError(f"Couldn't reach Gmail: {e}") from e
            if response.ok:
                return response
            result = _Response(response.status_code, _json(response.content))
            if not result.should_retry() or attempt == _MAX_RETRIES:
                path = urllib.parse.urlsplit(url).path
                raise GmailApiError(f"Gmail refused {path}: {result.error_message()}", response.status_code)
            self._quota.wait(_retry_wait(attempt))
            attempt += 1

    def _get(self, path: str, params: Any, cost: int) -> Any:
        return self._send("GET", API_ROOT + path, cost, params=params).json()

    def labels(self) -> list[LabelInfo]:
        data = self._get(_LABELS_PATH, {}, _LABELS_COST)
        return [
            LabelInfo(
                label["id"],
                label.get("name", label["id"]),
                MailLabel.Type.SYSTEM if label.get("type") == "system" else MailLabel.Type.USER,
            )
            for label in data.get("labels", [])
        ]

    def message_ids(self, since: datetime.datetime) -> list[str]:
        params: dict[str, Any] = {"q": f"after:{int(since.timestamp())} -in:drafts", "maxResults": _PAGE_SIZE}
        ids: list[str] = []
        while True:
            data = self._get(_MESSAGES_PATH, params, _LIST_COST)
            ids.extend(m["id"] for m in data.get("messages", []))
            if not (page_token := data.get("nextPageToken")):
                return ids
            params["pageToken"] = page_token

    def cursor(self) -> str:
        return str(self._get(_PROFILE_PATH, {}, _PROFILE_COST)["historyId"])

    def changes(self, cursor: str) -> Changes | None:
        params: list[tuple[str, str]] = [("startHistoryId", cursor), ("maxResults", str(_PAGE_SIZE))]
        params += [("historyTypes", history_type) for history_type in _HISTORY_TYPES]
        # Dicts, as ordered sets.
        added: dict[str, None] = {}
        changed: dict[str, None] = {}
        deleted: set[str] = set()
        while True:
            try:
                data = self._get(_HISTORY_PATH, params, _HISTORY_COST)
            except GmailApiError as e:
                # Gmail keeps history for a week or so, then answers 404.
                if e.status == 404:
                    return None
                raise
            for record in data.get("history", []):
                added |= dict.fromkeys(entry["message"]["id"] for entry in record.get("messagesAdded", []))
                for key in ("labelsAdded", "labelsRemoved"):
                    changed |= dict.fromkeys(entry["message"]["id"] for entry in record.get(key, []))
                deleted.update(entry["message"]["id"] for entry in record.get("messagesDeleted", []))
            if not (page_token := data.get("nextPageToken")):
                return Changes(
                    added=[i for i in added if i not in deleted],
                    changed=[i for i in changed if i not in deleted and i not in added],
                    deleted=sorted(deleted),
                    cursor=str(data.get("historyId", cursor)),
                )
            params = [(name, value) for name, value in params if name != "pageToken"] + [("pageToken", page_token)]

    def _batch_get(self, ids: Sequence[str], query: list[tuple[str, str]], cost: int) -> Iterator[dict[str, Any]]:
        """GET each message in batches, each GET costing ``cost`` quota units,
        leaving out those that have gone (404)."""
        query_string = urllib.parse.urlencode(query)
        for start in range(0, len(ids), BATCH_SIZE):
            yield from self._batch_chunk(ids[start : start + BATCH_SIZE], query_string, cost)

    def _batch_chunk(self, ids: Sequence[str], query_string: str, cost: int) -> Iterator[dict[str, Any]]:
        pending = list(ids)
        attempt = 0
        while pending:
            responses = self._send_batch(pending, query_string, cost)
            found, pending = _sort_batch(pending, responses, can_retry=attempt < _MAX_RETRIES)
            yield from found
            if pending:
                self._quota.wait(_retry_wait(attempt))
                attempt += 1

    def _send_batch(self, ids: Sequence[str], query_string: str, cost: int) -> dict[str, _Response]:
        boundary = f"batch_{secrets.token_hex(16)}"
        parts = [
            f"--{boundary}\r\nContent-Type: application/http\r\nContent-ID: <{message_id}>\r\n\r\n"
            f"GET {_MESSAGES_PATH}/{urllib.parse.quote(message_id, safe='')}?{query_string} HTTP/1.1\r\n\r\n"
            for message_id in ids
        ]
        body = "".join(parts) + f"--{boundary}--\r\n"
        response = self._send(
            "POST",
            BATCH_URL,
            cost * len(ids),
            data=body.encode(),
            headers={"Content-Type": f"multipart/mixed; boundary={boundary}"},
        )
        return _parse_batch(response.headers.get("Content-Type", ""), response.content)

    @staticmethod
    def _tracked(data: dict[str, Any]) -> bool:
        return not _EXCLUDED_LABELS & set(data.get("labelIds", []))

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        metadata_query = [("format", "metadata")] + [("metadataHeaders", name) for name in _METADATA_HEADERS]
        found = [data for data in self._batch_get(ids, metadata_query, _GET_COST) if self._tracked(data)]
        with_attachments = [data["id"] for data in found if _has_attachments(data)]
        attachments = {
            data["id"]: list(_attachments(data.get("payload", {})))
            for data in self._batch_get(with_attachments, [("format", "full")], _GET_FULL_COST)
        }
        return [_message_info(data, attachments.get(data["id"], ())) for data in found]

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        query = [("format", "metadata")] + [("metadataHeaders", name) for name in _LIST_HEADERS]
        found = self._batch_get(ids, query, _GET_COST)
        return [_state(data, _headers(data)) for data in found if self._tracked(data)]
