"""The Gmail adapter for ``sync`` (issue #451), over Gmail's REST API.

It lists the labels, then the ids of messages after the cutoff, leaving out
drafts (by the query) and spam and trash (as ``includeSpamTrash`` is off).
New messages are fetched with ``format=metadata``, and again with
``format=full`` only when their top-level type is ``multipart/mixed``, the
usual sign of attachments, for the attachments' names, types and sizes. Their
data is never fetched. Messages already stored are fetched with
``format=minimal``, for their labels and read status. Messages are fetched in
batch requests, retrying those Gmail rate-limits with exponential backoff.
"""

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
from lifetracker.mailtracker.sync import AttachmentInfo, LabelInfo, Mailbox, MessageInfo, MessageState

API_ROOT = "https://gmail.googleapis.com"
BATCH_URL = f"{API_ROOT}/batch/gmail/v1"
_MESSAGES_PATH = "/gmail/v1/users/me/messages"
# Gmail allows 100 calls a batch, but advises fewer to avoid rate limits.
BATCH_SIZE = 50
# Gmail's most ids a page of messages.list.
_PAGE_SIZE = 500
_METADATA_HEADERS = ("From", "To", "Cc", "Bcc", "Subject", "Date", "Message-ID")
# A message with any of these isn't mail to track. The list query already
# leaves them out, but its index can lag behind a message's labels.
_EXCLUDED_LABELS = frozenset({"DRAFT", "SPAM", "TRASH"})
_RATE_LIMIT_REASONS = frozenset({"rateLimitExceeded", "userRateLimitExceeded"})
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
# Waits of 1, 2, 4, 8 and 16 seconds, then give up.
_MAX_RETRIES = 5
_TIMEOUT_SECONDS = 60


class GmailApiError(Exception):
    """Gmail refused a request, or couldn't be reached."""


@dataclasses.dataclass(frozen=True)
class _Response:
    status: int
    body: Any

    def error_message(self) -> str:
        error = self.body.get("error") if isinstance(self.body, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        return f"{self.status}: {message}" if message else str(self.status)

    def should_retry(self) -> bool:
        if self.status in _RETRY_STATUSES:
            return True
        if self.status != 403 or not isinstance(self.body, dict):
            return False
        errors = self.body.get("error", {}).get("errors", [])
        return any(isinstance(e, dict) and e.get("reason") in _RATE_LIMIT_REASONS for e in errors)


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
            raise GmailApiError(f"Gmail refused message {message_id}: {response.error_message()}")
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


def _state(data: dict[str, Any]) -> MessageState:
    label_ids = frozenset(data.get("labelIds", []))
    return MessageState(str(data["id"]), "UNREAD" not in label_ids, label_ids)


def _message_info(data: dict[str, Any], attachments: Sequence[AttachmentInfo]) -> MessageInfo:
    """A ``format=metadata`` message as a ``MessageInfo``."""
    payload = data.get("payload", {})
    headers: dict[str, str] = {}
    for header in payload.get("headers", []):
        headers.setdefault(str(header.get("name", "")).casefold(), str(header.get("value", "")))
    senders = _addresses(headers.get("from", ""))
    state = _state(data)
    return MessageInfo(
        provider_message_id=state.provider_message_id,
        is_read=state.is_read,
        label_ids=state.label_ids,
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


class GmailAdapter:
    """Reads a Gmail account, with a fresh access token from its connection."""

    def __init__(self, connection: GmailConnection, sleep: Callable[[float], None] = time.sleep) -> None:
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {gmail.access_token(connection)}"
        self._sleep = sleep

    def _send(self, method: str, url: str, **kwargs: Any) -> requests.Response:
        """Send a request, retrying with backoff while Gmail rate-limits it."""
        attempt = 0
        while True:
            try:
                response = self._session.request(method, url, timeout=_TIMEOUT_SECONDS, **kwargs)
            except requests.RequestException as e:
                raise GmailApiError(f"Couldn't reach Gmail: {e}") from e
            if response.ok:
                return response
            result = _Response(response.status_code, _json(response.content))
            if not result.should_retry() or attempt == _MAX_RETRIES:
                raise GmailApiError(f"Gmail refused {urllib.parse.urlsplit(url).path}: {result.error_message()}")
            self._sleep(2**attempt)
            attempt += 1

    def _get(self, path: str, params: dict[str, Any]) -> Any:
        return self._send("GET", API_ROOT + path, params=params).json()

    def labels(self) -> list[LabelInfo]:
        data = self._get("/gmail/v1/users/me/labels", {})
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
            data = self._get(_MESSAGES_PATH, params)
            ids.extend(m["id"] for m in data.get("messages", []))
            if not (page_token := data.get("nextPageToken")):
                return ids
            params["pageToken"] = page_token

    def _batch_get(self, ids: Sequence[str], query: list[tuple[str, str]]) -> Iterator[dict[str, Any]]:
        """GET each message in batches, leaving out those that have gone (404)."""
        query_string = urllib.parse.urlencode(query)
        for start in range(0, len(ids), BATCH_SIZE):
            yield from self._batch_chunk(ids[start : start + BATCH_SIZE], query_string)

    def _batch_chunk(self, ids: Sequence[str], query_string: str) -> Iterator[dict[str, Any]]:
        pending = list(ids)
        attempt = 0
        while pending:
            responses = self._send_batch(pending, query_string)
            found, pending = _sort_batch(pending, responses, can_retry=attempt < _MAX_RETRIES)
            yield from found
            if pending:
                self._sleep(2**attempt)
                attempt += 1

    def _send_batch(self, ids: Sequence[str], query_string: str) -> dict[str, _Response]:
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
            data=body.encode(),
            headers={"Content-Type": f"multipart/mixed; boundary={boundary}"},
        )
        return _parse_batch(response.headers.get("Content-Type", ""), response.content)

    @staticmethod
    def _tracked(data: dict[str, Any]) -> bool:
        return not _EXCLUDED_LABELS & set(data.get("labelIds", []))

    def messages(self, ids: Sequence[str]) -> list[MessageInfo]:
        metadata_query = [("format", "metadata")] + [("metadataHeaders", name) for name in _METADATA_HEADERS]
        found = [data for data in self._batch_get(ids, metadata_query) if self._tracked(data)]
        with_attachments = [data["id"] for data in found if _has_attachments(data)]
        attachments = {
            data["id"]: list(_attachments(data.get("payload", {})))
            for data in self._batch_get(with_attachments, [("format", "full")])
        }
        return [_message_info(data, attachments.get(data["id"], ())) for data in found]

    def states(self, ids: Sequence[str]) -> list[MessageState]:
        return [_state(data) for data in self._batch_get(ids, [("format", "minimal")]) if self._tracked(data)]
