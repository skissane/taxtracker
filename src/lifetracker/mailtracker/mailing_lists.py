"""Mailing lists, from messages' ``List-Id`` headers (issue #459).

RFC 2919's ``List-Id`` is an optional display phrase, then the list's
identifier in angle brackets, such as ``Python Announce <python-announce.python.org>``.
The identifier names the list, and is compared case-insensitively, ignoring
whitespace. The phrase can change, or be dropped, while the identifier stays.
"""

import dataclasses
import datetime
import re

from lifetracker.mailtracker.models import MailingList

_BRACKETED = re.compile(r"<([^<>]*)>")
_WHITESPACE = re.compile(r"\s+")
# MailingList's list_id and name.
_MAX_LENGTH = 255


@dataclasses.dataclass(frozen=True)
class ListId:
    """A ``List-Id`` header's identifier, normalized, and its display phrase."""

    list_id: str
    name: str


def parse_list_id(header: str) -> ListId | None:
    """The list a ``List-Id`` header names, or None if it names none.

    The identifier is the last one in angle brackets, or the whole header if
    it has none, as some senders leave them out.
    """
    matches = list(_BRACKETED.finditer(header))
    if matches:
        last = matches[-1]
        raw_id, phrase = last.group(1), header[: last.start()]
    else:
        raw_id, phrase = header, ""
    list_id = _WHITESPACE.sub("", raw_id).casefold()
    if not list_id:
        return None
    name = _WHITESPACE.sub(" ", phrase).strip()
    if len(name) >= 2 and name[0] == name[-1] == '"':
        name = name[1:-1].strip()
    return ListId(list_id[:_MAX_LENGTH], name[:_MAX_LENGTH])


def mailing_list_for(header: str, received_at: datetime.datetime) -> MailingList | None:
    """The mailing list a message's ``List-Id`` header names, stored if new.

    The list takes the message's display phrase as its name, if it has one,
    unless a later message already gave the list its name.
    """
    parsed = parse_list_id(header)
    if parsed is None:
        return None
    mailing_list, _ = MailingList.objects.get_or_create(list_id=parsed.list_id)
    newer = mailing_list.name_received_at is None or received_at >= mailing_list.name_received_at
    if parsed.name and newer and (mailing_list.name, mailing_list.name_received_at) != (parsed.name, received_at):
        mailing_list.name, mailing_list.name_received_at = parsed.name, received_at
        mailing_list.save(update_fields=["name", "name_received_at"])
    return mailing_list
