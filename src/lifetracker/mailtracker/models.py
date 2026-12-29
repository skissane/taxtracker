"""Mail message metadata, synced from a mail provider (issue #448).

These models hold only provider-neutral fields, so another provider (Microsoft
Graph, JMAP or plain IMAP) can be added without migrating them. Each
provider's connection details live in a model of its own, one-to-one with
``MailAccount``, such as ``GmailConnection``.
"""

from typing import override

from django.db import models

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
