import datetime
from collections.abc import Iterator
from typing import Any, override

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.views.main import ChangeList
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Exists, Max, Model, OuterRef, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.html import format_html, format_html_join

from lifetracker.core.encryption import DecryptionError
from lifetracker.mailtracker import gmail, sync, sync_runs
from lifetracker.mailtracker.gmail_sync import GmailAdapter
from lifetracker.mailtracker.models import (
    GmailConnection,
    MailAccount,
    MailAttachment,
    MailingList,
    MailLabel,
    MailMessage,
    MailSyncRun,
)

# The session's record of an authorization in progress: the account's pk, and
# gmail.start's state and code verifier.
_GMAIL_OAUTH_SESSION_KEY = "_mailtracker_gmail_oauth"
_SECRET_KEY_MISMATCH = "The client secret was stored with a different encryption key: enter it again."


class GmailConnectionForm(forms.ModelForm[GmailConnection]):
    """The client's fields, typed or from its downloaded JSON. The client
    secret is write-only: the form never shows a stored one."""

    client_secret = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Leave blank to keep the stored one.",
    )
    client_secret_file = forms.FileField(
        required=False,
        help_text=(
            "Or upload the client_secret_&lt;client id&gt;.json the Google Cloud Console downloads,"
            " which fills in the client ID, client secret and project ID."
        ),
    )

    class Meta:
        model = GmailConnection
        fields = ("client_id", "project_id")

    @override
    def clean(self) -> dict[str, Any]:
        super().clean()
        cleaned_data = self.cleaned_data
        if cleaned_data.get("client_secret_file") is None:
            self._check_new_client_has_secret(cleaned_data)
        else:
            self._read_client_secret_file(cleaned_data)
        if not self.errors and cleaned_data.get("client_id") and cleaned_data.get("client_secret"):
            self._check_client_with_google(cleaned_data["client_id"], cleaned_data["client_secret"])
        return cleaned_data

    def _read_client_secret_file(self, cleaned_data: dict[str, Any]) -> None:
        """Fill in the client's fields from the uploaded file."""
        upload = cleaned_data["client_secret_file"]
        if upload.size is None or upload.size > gmail.MAX_CLIENT_SECRET_FILE_SIZE:
            self.add_error("client_secret_file", "Too big to be a client secret file.")
            return
        try:
            parsed = gmail.parse_client_secret_file(upload.read())
        except ValueError as e:
            self.add_error("client_secret_file", str(e))
            return
        # The model's fields are set from cleaned_data after this.
        cleaned_data |= {
            "client_id": parsed.client_id,
            "client_secret": parsed.client_secret,
            "project_id": parsed.project_id,
        }

    def _check_client_with_google(self, client_id: str, client_secret: str) -> None:
        """Have Google check a new client ID or secret, so a wrong one shows now
        rather than after the consent screen."""
        try:
            gmail.check_client(client_id, client_secret)
        except gmail.ClientRejectedError as e:
            self.add_error(None, f"Google rejected this client ID and secret ({e}).")
        except gmail.TokenError as e:
            self.add_error(None, f"Couldn't check the client ID and secret with Google: {e}")

    def _check_new_client_has_secret(self, cleaned_data: dict[str, Any]) -> None:
        """A new client ID needs its own secret: the stored one is the old client's."""
        if self.instance.encrypted_client_secret and not cleaned_data.get("client_secret"):
            if cleaned_data.get("client_id", "") != self.initial.get("client_id", ""):
                self.add_error("client_secret", "Enter the new client's secret too.")

    @override
    def save(self, commit: bool = True) -> GmailConnection:
        connection = super().save(commit=False)
        if secret := self.cleaned_data.get("client_secret"):
            connection.set_client_secret(secret)
        # A refresh token is for the client that got it.
        if self.initial.get("client_id", "") != connection.client_id:
            connection.set_refresh_token("")
            connection.connected_at = None
            connection.needs_reconnect = False
        if commit:
            connection.save()
        return connection


class GmailConnectionInline(admin.StackedInline[GmailConnection, MailAccount]):
    model = GmailConnection
    form = GmailConnectionForm
    fields = (
        "client_id",
        "console_link",
        "project_id",
        "client_secret",
        "client_secret_set",
        "client_secret_file",
        "connection_status",
        "connected_at",
    )
    readonly_fields = ("console_link", "client_secret_set", "connection_status", "connected_at")
    max_num = 1

    @admin.display(description="Google Cloud Console")
    def console_link(self, obj: GmailConnection) -> str:
        if not obj.client_id:
            return "-"
        url = gmail.console_url(obj.client_id, obj.project_id)
        return format_html('<a href="{}" target="_blank" rel="noopener">The OAuth client\'s page</a>', url)

    @admin.display(description="Client secret stored")
    def client_secret_set(self, obj: GmailConnection) -> str:
        return "Yes" if obj.encrypted_client_secret else "No"

    @admin.display(description="Connection")
    def connection_status(self, obj: GmailConnection) -> str:
        if obj._state.adding:
            return "Save a client ID and client secret, then connect."
        callback = reverse("admin:mailtracker_mailaccount_gmail_callback")
        note = format_html(
            "<p>Register <code>{}</code>, on each address the app is served at, as an authorised redirect URI.</p>",
            callback,
        )
        if not obj.client_id or not obj.encrypted_client_secret:
            return format_html("{}{}", "Save a client ID and client secret, then connect.", note)
        url = reverse("admin:mailtracker_mailaccount_gmail_connect", args=[obj.account_id])
        label = "Reconnect" if obj.encrypted_refresh_token else "Connect"
        return format_html('{} <a class="button" href="{}">{}</a>{}', obj.status(), url, label, note)


# Runs the account page lists.
_RECENT_RUNS = 5


class SyncForm(forms.Form):
    full = forms.BooleanField(
        label="Full sync",
        required=False,
        help_text=(
            "Check every message in the window, rather than only what changed since the last sync."
            " A sync is full anyway when there's been no sync yet, or the last was too long ago."
        ),
    )
    lookback_days = forms.IntegerField(
        min_value=1,
        max_value=32767,
        help_text="For a full sync, this time only; the account's own setting is unchanged.",
    )


def _duration(value: datetime.timedelta | None) -> str:
    if value is None:
        return "-"
    seconds = round(value.total_seconds())
    return f"{seconds // 60} min {seconds % 60} s" if seconds >= 60 else f"{seconds} s"


def _run_progress(run: MailSyncRun) -> str:
    if run.status == MailSyncRun.Status.RUNNING:
        return f"{run.fetched} of {run.to_fetch} fetched"
    return sync.summary(run)


@admin.register(MailAccount)
class MailAccountAdmin(admin.ModelAdmin[MailAccount]):
    list_display = ("email", "display_name", "provider", "lookback_days", "last_synced_at", "connection_status")
    list_filter = ("provider",)
    list_select_related = ("gmail_connection",)
    search_fields = ("email", "display_name")
    fields = (
        "email",
        "display_name",
        "provider",
        "lookback_days",
        "last_synced_at",
        "last_sync_error",
        "recent_syncs",
    )
    # Sync sets these.
    readonly_fields = ("last_synced_at", "last_sync_error", "recent_syncs")
    inlines = [GmailConnectionInline]

    @admin.display(description="Recent syncs")
    def recent_syncs(self, obj: MailAccount) -> str:
        if obj._state.adding:
            return "-"
        runs = list(obj.sync_runs.all()[:_RECENT_RUNS])
        if not runs:
            return "Never synced."
        rows = format_html_join(
            "",
            '<tr><td><a href="{}">{}</a></td><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>',
            (
                (
                    reverse("admin:mailtracker_mailsyncrun_change", args=[run.pk]),
                    timezone.localtime(run.started_at).strftime("%Y-%m-%d %H:%M"),
                    run.get_kind_display(),
                    run.outcome(),
                    _duration(run.duration()),
                    _run_progress(run),
                )
                for run in runs
            ),
        )
        all_url = reverse("admin:mailtracker_mailsyncrun_changelist") + f"?account__id__exact={obj.pk}"
        return format_html(
            "<table><thead><tr><th>Started</th><th>Kind</th><th>Status</th><th>Took</th><th>Result</th></tr></thead>"
            '<tbody>{}</tbody></table><p><a href="{}">All syncs</a></p>',
            rows,
            all_url,
        )

    @admin.display(description="Connection")
    def connection_status(self, obj: MailAccount) -> str:
        connection: GmailConnection | None = getattr(obj, "gmail_connection", None)
        return connection.status() if connection is not None else "Not connected"

    @override
    def get_urls(self) -> list[URLPattern]:
        custom = [
            path(
                "<int:account_id>/gmail/connect/",
                self.admin_site.admin_view(self.gmail_connect_view),
                name="mailtracker_mailaccount_gmail_connect",
            ),
            path(
                "<int:account_id>/sync/",
                self.admin_site.admin_view(self.sync_view),
                name="mailtracker_mailaccount_sync",
            ),
            # One URL for every account, as each must be registered on the
            # OAuth client; the session says which account it's for.
            path(
                "gmail/callback/",
                self.admin_site.admin_view(self.gmail_callback_view),
                name="mailtracker_mailaccount_gmail_callback",
            ),
        ]
        return custom + super().get_urls()

    @staticmethod
    def _gmail_redirect_uri(request: HttpRequest) -> str:
        return request.build_absolute_uri(reverse("admin:mailtracker_mailaccount_gmail_callback"))

    def _changeable_account(self, request: HttpRequest, account_id: int) -> MailAccount:
        account = get_object_or_404(MailAccount, pk=account_id)
        if not self.has_change_permission(request, account):
            raise PermissionDenied
        return account

    def sync_view(self, request: HttpRequest, account_id: int) -> HttpResponse:
        """Start syncing the account's messages from its provider in the
        background, after asking whether in full and how far back, then show
        the run."""
        account = self._changeable_account(request, account_id)
        change_url = reverse("admin:mailtracker_mailaccount_change", args=[account.pk])
        found = GmailConnection.objects.filter(account=account).first()
        status = found.status() if found is not None else "Not connected"
        if found is None or status != "Connected":
            messages.error(request, f"Connect the account before syncing it ({status}).")
            return redirect(change_url)
        connection = found
        form = SyncForm(request.POST or None, initial={"lookback_days": account.lookback_days})
        if request.method == "POST" and form.is_valid():
            run, started = sync_runs.start(
                account,
                lambda: GmailAdapter(connection),
                full=form.cleaned_data["full"],
                lookback_days=form.cleaned_data["lookback_days"],
            )
            if not started:
                messages.warning(request, f"A sync of {account} is already running.")
            return redirect("admin:mailtracker_mailsyncrun_change", run.pk)
        sync_runs.expire_stale(account)
        context = {
            **self.admin_site.each_context(request),
            "title": f"Sync {account}",
            "opts": self.opts,
            "account": account,
            "running": account.sync_runs.filter(status=MailSyncRun.Status.RUNNING).first(),
            "form": form,
        }
        return render(request, "admin/mailtracker/mailaccount/sync.html", context)

    def gmail_connect_view(self, request: HttpRequest, account_id: int) -> HttpResponse:
        """Send the owner to Google to grant access to the account's mailbox."""
        account = self._changeable_account(request, account_id)
        change_url = reverse("admin:mailtracker_mailaccount_change", args=[account.pk])
        connection = GmailConnection.objects.filter(account=account).first()
        if connection is None or not connection.client_id or not connection.encrypted_client_secret:
            messages.error(request, "Save the OAuth client's ID and secret first.")
            return redirect(change_url)
        # Here, rather than once Google sends the owner back.
        try:
            connection.client_secret()
        except DecryptionError:
            messages.error(request, _SECRET_KEY_MISMATCH)
            return redirect(change_url)
        authorization = gmail.start(connection, self._gmail_redirect_uri(request))
        request.session[_GMAIL_OAUTH_SESSION_KEY] = {
            "account_id": account.pk,
            "state": authorization.state,
            "code_verifier": authorization.code_verifier,
        }
        return HttpResponseRedirect(authorization.url)

    def gmail_callback_view(self, request: HttpRequest) -> HttpResponse:
        """Where Google sends the owner back to, with a code for the refresh token."""
        pending = request.session.pop(_GMAIL_OAUTH_SESSION_KEY, None)
        if pending is None or not constant_time_compare(request.GET.get("state", ""), pending["state"]):
            messages.error(request, "That authorization wasn't started here, or was already used: connect again.")
            return redirect("admin:mailtracker_mailaccount_changelist")
        account = self._changeable_account(request, pending["account_id"])
        change_url = reverse("admin:mailtracker_mailaccount_change", args=[account.pk])
        if error := request.GET.get("error"):
            messages.error(request, f"Google didn't grant access: {error}")
            return redirect(change_url)
        connection = GmailConnection.objects.filter(account=account).first()
        code = request.GET.get("code", "")
        if connection is None or not code:
            messages.error(request, "Connecting failed: connect again.")
            return redirect(change_url)
        redirect_uri = self._gmail_redirect_uri(request)
        try:
            refresh_token = gmail.finish(connection, redirect_uri, pending["code_verifier"], code)
        except gmail.ConnectError as e:
            messages.error(request, str(e))
            return redirect(change_url)
        except DecryptionError:
            messages.error(request, _SECRET_KEY_MISMATCH)
            return redirect(change_url)
        connection.set_refresh_token(refresh_token)
        connection.connected_at = timezone.now()
        connection.needs_reconnect = False
        connection.save()
        messages.success(request, f"Connected {account} to Gmail.")
        return redirect(change_url)


class _ReadOnlyMixin:
    """No adding, changing or deleting: sync is what writes these rows."""

    def has_add_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Model | None = None) -> bool:
        return False


# How often a running sync's page reloads.
_RUN_REFRESH_SECONDS = 3


@admin.register(MailSyncRun)
class MailSyncRunAdmin(admin.ModelAdmin[MailSyncRun]):
    """Read-only, as only syncs write runs. A running run's page reloads
    itself, to show its progress."""

    list_display = ("started_at", "account", "kind", "outcome", "took", "result", "quota_units")
    list_filter = ("account", "status", "kind")
    list_select_related = ("account",)
    date_hierarchy = "started_at"
    fields = (
        "account",
        "kind",
        "lookback_days",
        "outcome",
        "started_at",
        "finished_at",
        "took",
        "heartbeat_at",
        "progress",
        "new",
        "updated",
        "gone",
        "quota_units",
        "waited",
        "error",
    )
    readonly_fields = ("outcome", "took", "progress", "waited")

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: MailSyncRun | None = None) -> bool:
        return False

    @override
    def has_delete_permission(self, request: HttpRequest, obj: MailSyncRun | None = None) -> bool:
        return False

    @admin.display(description="Status")
    def outcome(self, obj: MailSyncRun) -> str:
        return obj.outcome()

    @admin.display(description="Took")
    def took(self, obj: MailSyncRun) -> str:
        return _duration(obj.duration())

    @admin.display(description="Waited")
    def waited(self, obj: MailSyncRun) -> str:
        """``wait_seconds`` the way ``took`` shows a duration."""
        return _duration(datetime.timedelta(seconds=obj.wait_seconds))

    @admin.display(description="Result")
    def result(self, obj: MailSyncRun) -> str:
        return _run_progress(obj)

    @admin.display(description="Progress")
    def progress(self, obj: MailSyncRun) -> str:
        return f"{obj.fetched} of {obj.to_fetch} messages fetched"

    @override
    def change_view(
        self, request: HttpRequest, object_id: str, form_url: str = "", extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        run = self.get_object(request, object_id)
        running = run is not None and run.status == MailSyncRun.Status.RUNNING and not run.is_stale()
        extra_context = {**(extra_context or {}), "refresh_seconds": _RUN_REFRESH_SECONDS if running else None}
        return super().change_view(request, object_id, form_url, extra_context)


class HasMessagesListFilter(admin.SimpleListFilter):
    """Labels or lists with messages, or without, by the ``message_count``
    their admin's queryset annotates. Those with messages unless asked."""

    title = "has messages"
    parameter_name = "has_messages"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]) -> list[tuple[str, str]]:
        return [("yes", "Yes"), ("no", "No"), ("all", "All")]

    @override
    def value(self) -> str:
        return super().value() or "yes"

    @override
    def choices(self, changelist: ChangeList) -> Iterator[Any]:
        # Without the usual first choice, "All", which drops the parameter,
        # as no parameter means "yes" here: "all" stands in for it.
        choices = super().choices(changelist)
        next(choices, None)
        yield from choices

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        match self.value():
            case "yes":
                return queryset.filter(message_count__gt=0)
            case "no":
                return queryset.filter(message_count=0)
            case _:
                return queryset


# What a label's or list's admin annotates, for _MessageStatsAdmin. Each
# annotates in its own get_queryset, as the stubs can't type it here.
_MESSAGE_STATS = {"message_count": Count("messages"), "latest_message": Max("messages__received_at")}


class _MessageStatsAdmin[M: MailLabel | MailingList](_ReadOnlyMixin, admin.ModelAdmin[M]):
    """A label's or list's message count, linked to its messages, and when
    its latest message was received, from ``_MESSAGE_STATS``. Both count gone
    messages."""

    # The messages page's filter for one label or list.
    message_filter: str

    @admin.display(description="Messages", ordering="message_count")
    def message_count(self, obj: M) -> str:
        url = reverse("admin:mailtracker_mailmessage_changelist") + f"?{self.message_filter}={obj.pk}"
        return format_html('<a href="{}">{}</a>', url, getattr(obj, "message_count", 0))

    @admin.display(description="Latest message", ordering="latest_message")
    def latest_message(self, obj: M) -> datetime.datetime | None:
        return getattr(obj, "latest_message", None)


@admin.register(MailLabel)
class MailLabelAdmin(_MessageStatsAdmin[MailLabel]):
    list_display = ("name", "account", "type", "label_id", "message_count", "latest_message")
    list_filter = (HasMessagesListFilter, "account", "type")
    list_select_related = ("account",)
    search_fields = ("name", "label_id")
    fields = ("account", "name", "type", "label_id", "message_count", "latest_message")
    readonly_fields = ("message_count", "latest_message")
    message_filter = "label"

    @override
    def get_queryset(self, request: HttpRequest) -> QuerySet[MailLabel]:
        return super().get_queryset(request).annotate(**_MESSAGE_STATS)


@admin.register(MailingList)
class MailingListAdmin(_MessageStatsAdmin[MailingList]):
    list_display = ("name", "list_id", "message_count", "latest_message")
    list_display_links = ("name", "list_id")
    list_filter = (HasMessagesListFilter,)
    search_fields = ("name", "list_id")
    fields = ("name", "list_id", "message_count", "latest_message")
    readonly_fields = ("message_count", "latest_message")
    message_filter = "mailing_list"

    @override
    def get_queryset(self, request: HttpRequest) -> QuerySet[MailingList]:
        return super().get_queryset(request).annotate(**_MESSAGE_STATS)


class MailAttachmentInline(_ReadOnlyMixin, admin.TabularInline[MailAttachment, MailMessage]):
    model = MailAttachment
    fields = ("filename", "mime_type", "size")


class LabelListFilter(admin.SimpleListFilter):
    """The labels some message has, each named with its account in one query."""

    title = "label"
    parameter_name = "label"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[MailMessage]) -> list[tuple[str, str]]:
        labels = MailLabel.objects.select_related("account").filter(messages__isnull=False).distinct()
        return [(str(label.pk), str(label)) for label in labels]

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[MailMessage]) -> QuerySet[MailMessage]:
        value = self.value()
        # Ignore a hand-edited value that isn't a pk rather than fail with a 500.
        if value is None or not value.isdecimal():
            return queryset
        return queryset.filter(labels__pk=value)


class MailingListListFilter(admin.SimpleListFilter):
    """On no list, on any, or on one list that some message is on."""

    title = "mailing list"
    parameter_name = "mailing_list"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[MailMessage]) -> list[tuple[str, str]]:
        lists = MailingList.objects.filter(messages__isnull=False).distinct()
        return [("none", "Not on a list"), ("any", "On any list")] + [(str(m.pk), str(m)) for m in lists]

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[MailMessage]) -> QuerySet[MailMessage]:
        value = self.value()
        if value == "none":
            return queryset.filter(mailing_list__isnull=True)
        if value == "any":
            return queryset.filter(mailing_list__isnull=False)
        # Ignore a hand-edited value that isn't a pk rather than fail with a 500.
        if value is None or not value.isdecimal():
            return queryset
        return queryset.filter(mailing_list__pk=value)


class HasAttachmentsListFilter(admin.SimpleListFilter):
    title = "has attachments"
    parameter_name = "has_attachments"

    @override
    def lookups(self, request: HttpRequest, model_admin: admin.ModelAdmin[MailMessage]) -> list[tuple[str, str]]:
        return [("yes", "Yes"), ("no", "No")]

    @override
    def queryset(self, request: HttpRequest, queryset: QuerySet[MailMessage]) -> QuerySet[MailMessage]:
        has_attachments = Exists(MailAttachment.objects.filter(message=OuterRef("pk")))
        match self.value():
            case "yes":
                return queryset.filter(has_attachments)
            case "no":
                return queryset.filter(~has_attachments)
            case _:
                return queryset


@admin.register(MailMessage)
class MailMessageAdmin(_ReadOnlyMixin, admin.ModelAdmin[MailMessage]):
    list_display = ("received_at", "sender", "subject", "account", "is_read", "gone")
    list_display_links = ("received_at", "subject")
    list_filter = (
        "account",
        LabelListFilter,
        MailingListListFilter,
        "is_read",
        HasAttachmentsListFilter,
        "gone",
        "received_at",
    )
    list_select_related = ("account",)
    search_fields = ("from_name", "from_address", "subject")
    date_hierarchy = "received_at"
    inlines = [MailAttachmentInline]
    fields = (
        "account",
        "open_in_gmail",
        "subject",
        "sender",
        "to",
        "cc",
        "bcc",
        "date_header",
        "received_at",
        "is_read",
        "label_names",
        "mailing_list",
        "list_id_header",
        "list_unsubscribe",
        "size_estimate",
        "provider_message_id",
        "thread_id",
        "message_id_header",
        "first_seen",
        "last_synced",
        "gone",
    )
    readonly_fields = ("open_in_gmail", "sender", "label_names")

    @admin.display(description="Gmail")
    def open_in_gmail(self, obj: MailMessage) -> str:
        # Gmail is the only provider so far.
        url = gmail.message_url(obj.account.email, obj.provider_message_id)
        return format_html('<a href="{}" target="_blank" rel="noopener">Open in Gmail</a>', url)

    @admin.display(description="From", ordering="from_address")
    def sender(self, obj: MailMessage) -> str:
        if obj.from_name and obj.from_address:
            return f"{obj.from_name} <{obj.from_address}>"
        return obj.from_name or obj.from_address

    @admin.display(description="Labels")
    def label_names(self, obj: MailMessage) -> str:
        return ", ".join(label.name for label in obj.labels.order_by("name")) or "-"
