"""Management command: api_token.

Creates, lists and revokes REST API tokens (see ``core/api_tokens.py``), e.g.
``./flyssh.sh python manage.py api_token create --user admin --name laptop``.
``create`` prints the token, which isn't stored anywhere, so it can't be shown
again.
"""

import datetime
from typing import Any, override

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.utils import timezone

from lifetracker.core import api_tokens
from lifetracker.core.models import APIToken

DEFAULT_DAYS = 365


class Command(BaseCommand):
    help = "Create, list or revoke REST API tokens."

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        subparsers = parser.add_subparsers(dest="action", required=True)
        create = subparsers.add_parser("create", help="Create a token and print it.")
        create.add_argument("--user", required=True, help="The superuser's username.")
        create.add_argument("--name", required=True, help="What the token is for.")
        create.add_argument(
            "--scope",
            choices=[scope for scope, _ in APIToken.SCOPE_CHOICES],
            default=APIToken.SCOPE_READ,
            help="Default: %(default)s.",
        )
        create.add_argument(
            "--days", type=int, default=DEFAULT_DAYS, help="Days until it expires (default: %(default)s)."
        )
        subparsers.add_parser("list", help="List the tokens, newest first.")
        revoke = subparsers.add_parser("revoke", help="Revoke a token by its ID (from list).")
        revoke.add_argument("id", type=int)

    @override
    def handle(self, *args: Any, **options: Any) -> None:
        match options["action"]:
            case "create":
                self._create(options["user"], options["name"], options["scope"], options["days"])
            case "list":
                self._list()
            case _:
                self._revoke(options["id"])

    def _create(self, username: str, name: str, scope: str, days: int) -> None:
        if days < 1:
            raise CommandError("--days must be at least 1.")
        user = get_user_model().objects.filter(username=username).first()
        if user is None:
            raise CommandError(f"No user {username!r}.")
        if not (user.is_active and user.is_superuser):
            raise CommandError(f"{username!r} isn't an active superuser, so its tokens wouldn't work.")
        expires_at = timezone.now() + datetime.timedelta(days=days)
        row, token = api_tokens.create_token(user, name, scope=scope, expires_at=expires_at)
        self.stderr.write(f"Created token {row.pk} ({scope}), expiring {expires_at:%Y-%m-%d %H:%M} UTC:")
        self.stdout.write(token)

    def _list(self) -> None:
        for row in APIToken.objects.select_related("user"):
            if row.revoked_at is not None:
                state = f"revoked {row.revoked_at:%Y-%m-%d}"
            elif row.expires_at <= timezone.now():
                state = "expired"
            else:
                state = f"expires {row.expires_at:%Y-%m-%d}"
            self.stdout.write(f"{row.pk}\t{row.user}\t{row.scope}\t{state}\t{row.name}")

    def _revoke(self, pk: int) -> None:
        row = APIToken.objects.filter(pk=pk).first()
        if row is None:
            raise CommandError(f"No token {pk}.")
        if not api_tokens.revoke(row):
            raise CommandError(f"Token {pk} was already revoked.")
        self.stdout.write(f"Revoked token {pk}.")
