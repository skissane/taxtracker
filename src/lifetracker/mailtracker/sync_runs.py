"""Running syncs in the background (issue #455).

A sync of a few hundred Gmail messages takes minutes, as it keeps under Gmail's
quota, so ``start()`` records a ``MailSyncRun`` and does it in a thread of its
own, and the admin shows the run's progress. While it runs, a second thread
sets the run's heartbeat and marks activity for the idle watchdog, so the
machine isn't stopped under it. A run killed with its process, such as by a
deploy, stops beating, and the next ``start()`` for the account marks it
failed.
"""

import datetime
import functools
import logging
import threading
from collections.abc import Callable
from types import TracebackType

from django import db
from django.db import transaction
from django.utils import timezone

from lifetracker.core import idle_watchdog
from lifetracker.mailtracker import sync
from lifetracker.mailtracker.models import MailAccount, MailSyncRun

logger = logging.getLogger(__name__)

HEARTBEAT_SECONDS = 10.0
STOPPED_ERROR = "Stopped without finishing, such as when the app restarted."
_REQUEST_FILE = idle_watchdog.request_file_from_env()


def expire_stale(account: MailAccount, now: datetime.datetime | None = None) -> int:
    """Mark the account's runs whose heartbeat has stopped as failed, with
    the account's ``last_sync_error``, and return how many."""
    now = timezone.now() if now is None else now
    stale = MailSyncRun.objects.filter(
        account=account, status=MailSyncRun.Status.RUNNING, heartbeat_at__lt=now - MailSyncRun.STALE_AFTER
    )
    expired = stale.update(status=MailSyncRun.Status.FAILED, finished_at=now, error=STOPPED_ERROR)
    if expired:
        account.last_sync_error = STOPPED_ERROR
        account.save(update_fields=["last_sync_error"])
    return expired


def _start_thread(target: Callable[[], None]) -> None:
    """Run ``target`` in a daemon thread, closing its database connections after."""

    def closing() -> None:
        try:
            target()
        finally:
            db.connections.close_all()

    threading.Thread(target=closing, name="mail-sync", daemon=True).start()


class _Heartbeat:
    """While in use, a thread that every ``interval`` seconds sets the run's
    ``heartbeat_at`` and marks activity for the idle watchdog."""

    def __init__(self, run_pk: int, interval: float | None = None) -> None:
        self._run_pk = run_pk
        self._interval = HEARTBEAT_SECONDS if interval is None else interval
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="mail-sync-heartbeat", daemon=True)

    def beat(self) -> None:
        MailSyncRun.objects.filter(pk=self._run_pk).update(heartbeat_at=timezone.now())
        idle_watchdog.record_request(_REQUEST_FILE)

    def _loop(self) -> None:
        try:
            while not self._stop.wait(self._interval):
                try:
                    self.beat()
                except Exception:
                    # Such as the database being locked for too long: the next beat may work.
                    logger.exception("Mail sync heartbeat failed")
        finally:
            db.connections.close_all()

    def __enter__(self) -> None:
        self._thread.start()

    def __exit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None
    ) -> None:
        self._stop.set()
        self._thread.join()


def _run_in_background(run_pk: int, connect: Callable[[], sync.MailAdapter]) -> None:
    run = MailSyncRun.objects.select_related("account").get(pk=run_pk)
    with _Heartbeat(run_pk):
        try:
            sync.run(run, connect)
        except sync.SyncError:
            pass  # sync.run recorded it on the run and logged it.


def start(
    account: MailAccount, connect: Callable[[], sync.MailAdapter], *, full: bool, lookback_days: int
) -> tuple[MailSyncRun, bool]:
    """Start syncing ``account`` in the background, with the adapter that
    ``connect`` returns, unless a sync of it is already running.

    The sync is incremental unless ``full`` is set or the account has no
    cursor yet. A full sync looks back ``lookback_days``. Returns the run, and
    whether this started it (False if it was already running).
    """
    with transaction.atomic():
        expire_stale(account)
        running = MailSyncRun.objects.filter(account=account, status=MailSyncRun.Status.RUNNING).first()
        if running is not None:
            return running, False
        account.refresh_from_db(fields=["sync_cursor"])
        incremental = not full and bool(account.sync_cursor)
        run = MailSyncRun.objects.create(
            account=account,
            kind=MailSyncRun.Kind.INCREMENTAL if incremental else MailSyncRun.Kind.FULL,
            lookback_days=None if incremental else lookback_days,
        )
    _start_thread(functools.partial(_run_in_background, run.pk, connect))
    return run, True
