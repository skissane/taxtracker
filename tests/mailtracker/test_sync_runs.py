"""Tests for mailtracker/sync_runs.py."""

import datetime
import threading
from collections.abc import Callable
from pathlib import Path
from typing import override
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from lifetracker.core import idle_watchdog
from lifetracker.mailtracker import sync, sync_runs
from lifetracker.mailtracker.models import MailAccount, MailSyncRun
from lifetracker.mailtracker.sync import Changes
from tests.mailtracker.test_sync import FakeAdapter, info


def _inline(target: Callable[[], None]) -> None:
    target()


class StartTests(TestCase):
    @override
    def setUp(self) -> None:
        self.account = MailAccount.objects.create(email="me@example.com", lookback_days=7)
        self.adapter = FakeAdapter({"m1": info("m1", received_at=timezone.now() - datetime.timedelta(days=1))})
        patcher = mock.patch.object(sync_runs, "_start_thread", side_effect=_inline)
        self.start_thread = patcher.start()
        self.addCleanup(patcher.stop)
        # Never beats in these tests, so its thread opens no database connection.
        heartbeat_patcher = mock.patch.object(sync_runs, "HEARTBEAT_SECONDS", 3600)
        heartbeat_patcher.start()
        self.addCleanup(heartbeat_patcher.stop)

    def _start(self, *, full: bool = False, lookback_days: int = 7) -> tuple[MailSyncRun, bool]:
        return sync_runs.start(self.account, lambda: self.adapter, full=full, lookback_days=lookback_days)

    def test_runs_sync(self) -> None:
        run, started = self._start(lookback_days=3)
        self.assertTrue(started)
        run.refresh_from_db()
        self.assertEqual((run.kind, run.lookback_days), (MailSyncRun.Kind.FULL, 3))
        self.assertEqual((run.status, run.new), (MailSyncRun.Status.SUCCEEDED, 1))
        self.start_thread.assert_called_once()

    def test_incremental_once_there_is_a_cursor(self) -> None:
        MailAccount.objects.filter(pk=self.account.pk).update(sync_cursor="h1")
        self.adapter.history = Changes([], [], [], "h2")
        run, _ = self._start()
        self.assertEqual(MailSyncRun.objects.get(pk=run.pk).kind, MailSyncRun.Kind.INCREMENTAL)
        self.assertEqual(self.adapter.asked_changes, ["h1"])
        self.assertIsNone(run.lookback_days)

    def test_full_when_asked(self) -> None:
        MailAccount.objects.filter(pk=self.account.pk).update(sync_cursor="h1")
        run, _ = self._start(full=True)
        self.assertEqual(MailSyncRun.objects.get(pk=run.pk).kind, MailSyncRun.Kind.FULL)

    def test_failure_is_recorded_not_raised(self) -> None:
        self.adapter.fail = RuntimeError("Gmail is down")
        with self.assertLogs(sync.logger, "ERROR"):
            run, _ = self._start()
        run.refresh_from_db()
        self.assertEqual((run.status, run.error), (MailSyncRun.Status.FAILED, "Gmail is down"))

    def test_returns_running_sync(self) -> None:
        running = MailSyncRun.objects.create(account=self.account)
        self.assertEqual(self._start(), (running, False))
        self.start_thread.assert_not_called()

    def test_expires_stale_sync(self) -> None:
        stale = MailSyncRun.objects.create(
            account=self.account, heartbeat_at=timezone.now() - MailSyncRun.STALE_AFTER * 2
        )
        run, started = self._start()
        self.assertTrue(started)
        stale.refresh_from_db()
        self.assertEqual((stale.status, stale.error), (MailSyncRun.Status.FAILED, sync_runs.STOPPED_ERROR))
        self.assertIsNotNone(stale.finished_at)

    def test_expired_sync_is_the_accounts_last_error(self) -> None:
        MailSyncRun.objects.create(account=self.account, heartbeat_at=timezone.now() - MailSyncRun.STALE_AFTER * 2)
        self.assertEqual(sync_runs.expire_stale(self.account), 1)
        self.account.refresh_from_db()
        self.assertEqual(self.account.last_sync_error, sync_runs.STOPPED_ERROR)

    def test_expire_stale_leaves_live_and_other_accounts_runs(self) -> None:
        old = timezone.now() - MailSyncRun.STALE_AFTER * 2
        live = MailSyncRun.objects.create(account=self.account)
        other = MailSyncRun.objects.create(account=MailAccount.objects.create(email="o@example.com"), heartbeat_at=old)
        self.assertEqual(sync_runs.expire_stale(self.account), 0)
        for run in (live, other):
            run.refresh_from_db()
            self.assertEqual(run.status, MailSyncRun.Status.RUNNING)


class HeartbeatTests(TestCase):
    def test_beat_sets_heartbeat_and_marks_activity(self) -> None:
        run = MailSyncRun.objects.create(
            account=MailAccount.objects.create(email="me@example.com"),
            heartbeat_at=timezone.now() - datetime.timedelta(hours=1),
        )
        request_file = Path("/nonexistent/request-file")
        with (
            mock.patch.object(sync_runs, "_REQUEST_FILE", request_file),
            mock.patch.object(idle_watchdog, "record_request") as record_request,
        ):
            sync_runs._Heartbeat(run.pk).beat()
        run.refresh_from_db()
        self.assertLess(timezone.now() - run.heartbeat_at, datetime.timedelta(minutes=1))
        record_request.assert_called_once_with(request_file)

    def test_beats_until_done_despite_errors(self) -> None:
        beats = threading.Semaphore(0)
        calls: list[int] = []

        def beat() -> None:
            calls.append(1)
            beats.release()
            if len(calls) == 1:
                raise RuntimeError("database is locked")

        heartbeat = sync_runs._Heartbeat(1, interval=0.001)
        with (
            mock.patch.object(heartbeat, "beat", side_effect=beat),
            self.assertLogs(sync_runs.logger, "ERROR"),
            heartbeat,
        ):
            self.assertTrue(beats.acquire(timeout=5))
            self.assertTrue(beats.acquire(timeout=5))
        self.assertGreaterEqual(len(calls), 2)
        self.assertFalse(heartbeat._thread.is_alive())


class StartThreadTests(TestCase):
    def test_runs_target_in_a_daemon_thread(self) -> None:
        done = threading.Event()
        seen: list[threading.Thread] = []

        def target() -> None:
            seen.append(threading.current_thread())
            done.set()

        sync_runs._start_thread(target)
        self.assertTrue(done.wait(timeout=5))
        self.assertIsNot(seen[0], threading.current_thread())
        self.assertTrue(seen[0].daemon)
