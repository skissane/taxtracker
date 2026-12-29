"""Mail message metadata, synced from a mail provider (issue #448).

These models hold only provider-neutral fields, so another provider (Microsoft
Graph, JMAP or plain IMAP) can be added without migrating them. Each
provider's connection details live in a model of its own, one-to-one with
``MailAccount``, such as ``GmailConnection``.
"""

import datetime
from typing import override

from django.db import models
from django.utils import timezone

from lifetracker.core import encryption


class MailAccount(models.Model):
    class Provider(models.TextChoices):
        GMAIL = "gmail", "Gmail"

    email = models.EmailField(unique=True)
    provider = models.CharField(max_length=20, choices=Provider.choices, default=Provider.GMAIL)
    display_name = models.CharField(max_length=200, blank=True)
    lookback_days = models.PositiveSmallIntegerField(
        default=7, help_text="How many days back a sync looks for messages."
    )
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_sync_error = models.TextField(blank=True, help_text="Why the last sync failed, or blank if it didn't.")
    sync_cursor = models.CharField(
        max_length=255,
        blank=True,
        editable=False,
        help_text="Where the next incremental sync starts (Gmail's history id), or blank if it must be full.",
    )

    class Meta:
        ordering = ["email"]
        verbose_name = "Mail Account"
        verbose_name_plural = "Mail Accounts"

    @override
    def __str__(self) -> str:
        return self.email


class MailLabel(models.Model):
    """Whatever the provider groups mail by: Gmail labels, IMAP folders and
    keywords, or Microsoft folders and categories."""

    class Type(models.TextChoices):
        SYSTEM = "system", "System"
        USER = "user", "User"

    account = models.ForeignKey(MailAccount, on_delete=models.CASCADE, related_name="labels")
    label_id = models.CharField(max_length=255, help_text="The provider's id for the label.")
    name = models.CharField(max_length=255)
    type = models.CharField(max_length=10, choices=Type.choices, default=Type.USER)

    class Meta:
        ordering = ["account", "name"]
        verbose_name = "Mail Label"
        verbose_name_plural = "Mail Labels"
        constraints = [
            models.UniqueConstraint(fields=["account", "label_id"], name="maillabel_unique_account_label_id"),
        ]

    @override
    def __str__(self) -> str:
        return f"{self.name} ({self.account})"


class MailingList(models.Model):
    """A mailing list, as a message's ``List-Id`` header names it (RFC 2919).

    Lists aren't per account: the same list id is the same list in any mailbox.
    """

    list_id = models.CharField(
        "list id",
        max_length=255,
        unique=True,
        help_text="The identifier inside the header's angle brackets, without whitespace and casefolded.",
    )
    name = models.CharField(
        max_length=255, blank=True, help_text="The display phrase of the latest message that has one."
    )
    name_received_at = models.DateTimeField(
        null=True, blank=True, editable=False, help_text="When the message that gave the name was received."
    )

    class Meta:
        ordering = ["name", "list_id"]
        verbose_name = "Mailing List"
        verbose_name_plural = "Mailing Lists"

    @override
    def __str__(self) -> str:
        return self.name or self.list_id


class MailMessage(models.Model):
    account = models.ForeignKey(MailAccount, on_delete=models.CASCADE, related_name="messages")
    provider_message_id = models.CharField(max_length=255, help_text="The provider's id for the message.")
    thread_id = models.CharField(max_length=255, blank=True, help_text="Blank if the provider has no threads.")
    message_id_header = models.TextField("Message-ID", blank=True, help_text="The RFC 822 Message-ID header.")
    from_name = models.CharField(max_length=255, blank=True)
    from_address = models.CharField(max_length=320, blank=True)
    # Each a list of {"name": ..., "address": ...}.
    to = models.JSONField(default=list, blank=True)
    cc = models.JSONField(default=list, blank=True)
    bcc = models.JSONField(default=list, blank=True, help_text="Usually only on messages you sent.")
    subject = models.TextField(blank=True)
    date_header = models.DateTimeField("Date header", null=True, blank=True)
    received_at = models.DateTimeField(help_text="When the provider received it (e.g. Gmail's internalDate).")
    is_read = models.BooleanField("read", default=False)
    size_estimate = models.PositiveIntegerField(null=True, blank=True, help_text="In bytes, as the provider gives it.")
    labels = models.ManyToManyField(MailLabel, blank=True, related_name="messages")
    list_id_header = models.TextField(
        "List-Id", blank=True, help_text="The RFC 2919 List-Id header, with any RFC 2047 encoded words decoded."
    )
    mailing_list = models.ForeignKey(
        MailingList, on_delete=models.SET_NULL, null=True, blank=True, related_name="messages"
    )
    list_unsubscribe = models.TextField(
        "List-Unsubscribe", blank=True, help_text="The RFC 2369 List-Unsubscribe header."
    )
    first_seen = models.DateTimeField(auto_now_add=True)
    last_synced = models.DateTimeField()
    gone = models.BooleanField(default=False, help_text="No longer seen at the provider inside the sync window.")

    class Meta:
        ordering = ["-received_at", "-pk"]
        verbose_name = "Mail Message"
        verbose_name_plural = "Mail Messages"
        constraints = [
            models.UniqueConstraint(
                fields=["account", "provider_message_id"], name="mailmessage_unique_account_provider_message_id"
            ),
        ]
        indexes = [models.Index(fields=["received_at"], name="mailmessage_received_at")]

    @override
    def __str__(self) -> str:
        return self.subject or "(no subject)"


class MailAttachment(models.Model):
    message = models.ForeignKey(MailMessage, on_delete=models.CASCADE, related_name="attachments")
    filename = models.CharField(max_length=255, blank=True)
    mime_type = models.CharField("MIME type", max_length=255, blank=True)
    size = models.PositiveIntegerField(null=True, blank=True, help_text="In bytes.")

    class Meta:
        ordering = ["message", "filename", "pk"]
        verbose_name = "Mail Attachment"
        verbose_name_plural = "Mail Attachments"

    @override
    def __str__(self) -> str:
        return self.filename or "(no filename)"


class MailSyncRun(models.Model):
    """One sync of an account: what it did, how long it took, and how it ended.

    A run is done in a background thread, which sets ``heartbeat_at`` while it
    runs. A running run whose heartbeat has stopped was killed, such as by the
    app restarting, and ``is_stale()`` says so.
    """

    class Kind(models.TextChoices):
        FULL = "full", "Full"
        INCREMENTAL = "incremental", "Incremental"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    # A heartbeat is due every few seconds, so this allows for a busy
    # database, but is short enough that a killed run soon shows as one.
    STALE_AFTER = datetime.timedelta(minutes=2)

    account = models.ForeignKey(MailAccount, on_delete=models.CASCADE, related_name="sync_runs")
    kind = models.CharField(
        max_length=20,
        choices=Kind.choices,
        default=Kind.FULL,
        help_text="A full sync checks every message in the window; an incremental one only what changed.",
    )
    lookback_days = models.PositiveSmallIntegerField(null=True, blank=True, help_text="A full sync's window.")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField(default=timezone.now)
    finished_at = models.DateTimeField(null=True, blank=True)
    heartbeat_at = models.DateTimeField(default=timezone.now, help_text="When the run last showed it was alive.")
    to_fetch = models.PositiveIntegerField(default=0, help_text="Messages the run is to fetch.")
    fetched = models.PositiveIntegerField(default=0, help_text="Messages fetched so far.")
    new = models.PositiveIntegerField(default=0, help_text="Messages stored for the first time.")
    updated = models.PositiveIntegerField(default=0, help_text="Stored messages whose status and labels were updated.")
    gone = models.PositiveIntegerField(default=0, help_text="Stored messages marked gone.")
    quota_units = models.PositiveIntegerField(
        null=True, blank=True, help_text="The provider's API quota used, if it counts one (Gmail's quota units)."
    )
    wait_seconds = models.FloatField(
        default=0,
        help_text="Time spent waiting on the provider: keeping under its quota, and backing off after errors.",
    )
    error = models.TextField(blank=True, help_text="Why the run failed, or blank if it didn't.")

    class Meta:
        ordering = ["-started_at", "-pk"]
        verbose_name = "Mail Sync Run"
        verbose_name_plural = "Mail Sync Runs"
        constraints = [
            models.UniqueConstraint(
                fields=["account"],
                condition=models.Q(status="running"),
                name="mailsyncrun_one_running_per_account",
            ),
        ]

    @override
    def __str__(self) -> str:
        return f"{self.get_kind_display()} sync of {self.account} at {self.started_at:%Y-%m-%d %H:%M}"

    def is_stale(self, now: datetime.datetime | None = None) -> bool:
        """Whether the run is still marked running, but its heartbeat stopped."""
        now = timezone.now() if now is None else now
        return self.status == self.Status.RUNNING and now - self.heartbeat_at > self.STALE_AFTER

    def duration(self) -> datetime.timedelta | None:
        """How long the run took, or None while it runs."""
        return None if self.finished_at is None else self.finished_at - self.started_at

    def outcome(self) -> str:
        """The run's status, as the admin shows it."""
        if self.is_stale():
            return "Stopped (no heartbeat)"
        return self.get_status_display()


class GmailConnection(models.Model):
    """A Gmail account's OAuth client and the refresh token its owner granted.

    The client secret and refresh token are stored encrypted (see
    ``core.encryption``), and only ever read through ``client_secret()`` and
    ``refresh_token()``.
    """

    account = models.OneToOneField(MailAccount, on_delete=models.CASCADE, related_name="gmail_connection")
    client_id = models.CharField(
        "OAuth client ID", max_length=255, blank=True, help_text="Of a Web application OAuth client."
    )
    project_id = models.CharField("Google Cloud project ID", max_length=255, blank=True)
    encrypted_client_secret = models.TextField(blank=True, editable=False)
    encrypted_refresh_token = models.TextField(blank=True, editable=False)
    connected_at = models.DateTimeField(null=True, blank=True, help_text="When the owner last granted access.")
    needs_reconnect = models.BooleanField(
        default=False, help_text="Google refused the refresh token, which was revoked or has expired."
    )

    class Meta:
        verbose_name = "Gmail Connection"
        verbose_name_plural = "Gmail Connections"

    @override
    def __str__(self) -> str:
        return f"Gmail connection for {self.account}"

    def client_secret(self) -> str:
        """The client secret, or "" if none is set.

        Raises ``DecryptionError`` if it was stored with another key.
        """
        return encryption.decrypt(self.encrypted_client_secret) if self.encrypted_client_secret else ""

    def set_client_secret(self, value: str) -> None:
        self.encrypted_client_secret = encryption.encrypt(value) if value else ""

    def refresh_token(self) -> str:
        """The refresh token, or "" if there's none.

        Raises ``DecryptionError`` if it was stored with another key.
        """
        return encryption.decrypt(self.encrypted_refresh_token) if self.encrypted_refresh_token else ""

    def set_refresh_token(self, value: str) -> None:
        self.encrypted_refresh_token = encryption.encrypt(value) if value else ""

    def status(self) -> str:
        """Whether a sync can use the connection, and if not what to do, as the admin shows it."""
        try:
            self.client_secret()
        except encryption.DecryptionError:
            return "Client secret stored with a different encryption key: enter it again, then reconnect"
        if not self.encrypted_refresh_token:
            return "Not connected"
        if self.needs_reconnect:
            return "Needs reconnecting"
        try:
            self.refresh_token()
        except encryption.DecryptionError:
            return "Needs reconnecting (stored with a different encryption key)"
        return "Connected"
