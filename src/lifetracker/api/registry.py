"""What the REST API exposes of each model, decided model by model.

Every concrete model, Django's own and installed packages' included, is in
``MODELS``: either ``Exposed``, with its read schema and the fields that schema
leaves out (each with why), or ``Excluded``, with why. ``SENSITIVE_FIELDS``
names fields no schema may ever include. ``tests/api/test_registry.py`` fails
on a model or field that's in neither (or in both), and on an exposed
sensitive field, so a new model or field needs a deliberate API decision in
the PR that adds it.

A schema's field matches a model field by its name, or for a foreign key also
its ``attname`` (``user_id``).
"""

import dataclasses
from collections.abc import Mapping

from ninja import Schema

from lifetracker.core.api import CloudBackupStatusOut, FileExtensionOut, FileTypeOut, MimeTypeOut
from lifetracker.mailtracker.api import (
    GmailConnectionOut,
    MailAccountOut,
    MailAttachmentOut,
    MailingListOut,
    MailLabelOut,
    MailMessageOut,
    MailSyncRunOut,
)
from lifetracker.tasktracker.api import TaskAttachmentOut, TaskOut, TaskTypeOut
from lifetracker.taxtracker.api import (
    AttachmentOut,
    FinancialYearOut,
    FinancialYearStatusHistoryOut,
    ItemOut,
    ReceivedDocumentOut,
)


@dataclasses.dataclass(frozen=True)
class Exposed:
    schema: type[Schema]
    # Model fields the schema leaves out, each with why.
    excluded_fields: Mapping[str, str] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class Excluded:
    reason: str


_FILE = "Internal storage reference. Attachments expose metadata only."
_DJANGO_INTERNAL = "Django's own bookkeeping, not the app's data."

MODELS: Mapping[str, Exposed | Excluded] = {
    "admin.LogEntry": Excluded(_DJANGO_INTERNAL),
    "auth.Permission": Excluded(_DJANGO_INTERNAL),
    "auth.Group": Excluded(_DJANGO_INTERNAL),
    "auth.User": Excluded("Accounts are managed in the admin only."),
    "contenttypes.ContentType": Excluded(_DJANGO_INTERNAL),
    "sessions.Session": Excluded("Session data is a credential."),
    "django_google_sso.GoogleSSOUser": Excluded("Accounts are managed in the admin only."),
    "core.FileType": Exposed(FileTypeOut),
    "core.MimeType": Exposed(MimeTypeOut),
    "core.FileExtension": Exposed(FileExtensionOut),
    "core.DBStoredFile": Excluded("File content is to be served through its attachment's endpoint, not raw."),
    "core.CloudBackupStatus": Exposed(
        CloudBackupStatusOut,
        {
            "id": "Always 1, as there's only one row; the endpoint isn't a list.",
            "last_backup_object_key": "Identifies the private backup location.",
        },
    ),
    "core.AppIcon": Excluded("Served publicly at /app-icon.png already."),
    "core.APIToken": Excluded("Tokens are managed with the api_token command and the admin only."),
    "taxtracker.FinancialYear": Exposed(FinancialYearOut),
    "taxtracker.FinancialYearStatusHistory": Exposed(FinancialYearStatusHistoryOut),
    "taxtracker.Item": Exposed(ItemOut),
    "taxtracker.ReceivedDocument": Exposed(ReceivedDocumentOut),
    "taxtracker.Attachment": Exposed(AttachmentOut, {"file": _FILE}),
    "tasktracker.TaskType": Exposed(TaskTypeOut),
    "tasktracker.Task": Exposed(TaskOut),
    "tasktracker.TaskAttachment": Exposed(TaskAttachmentOut, {"file": _FILE}),
    "mailtracker.MailAccount": Exposed(
        MailAccountOut, {"sync_cursor": "The sync's own bookkeeping, meaningful only to the provider."}
    ),
    "mailtracker.MailLabel": Exposed(MailLabelOut),
    "mailtracker.MailingList": Exposed(
        MailingListOut, {"name_received_at": "The sync's own bookkeeping, for keeping the latest name."}
    ),
    "mailtracker.MailMessage": Exposed(MailMessageOut),
    "mailtracker.MailAttachment": Exposed(MailAttachmentOut),
    "mailtracker.MailSyncRun": Exposed(MailSyncRunOut),
    "mailtracker.GmailConnection": Exposed(
        GmailConnectionOut,
        {
            "encrypted_client_secret": "A credential, even encrypted.",
            "encrypted_refresh_token": "A credential, even encrypted.",
        },
    ),
}

# Fields that must never be in a schema, whatever their model's entry says.
SENSITIVE_FIELDS: Mapping[str, frozenset[str]] = {
    "auth.User": frozenset({"password"}),
    "sessions.Session": frozenset({"session_key", "session_data"}),
    "django_google_sso.GoogleSSOUser": frozenset({"google_id"}),
    "core.APIToken": frozenset({"jti"}),
    "core.CloudBackupStatus": frozenset({"last_backup_object_key"}),
    "mailtracker.GmailConnection": frozenset({"encrypted_client_secret", "encrypted_refresh_token"}),
}
