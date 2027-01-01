import logging
import threading
import time
from typing import cast

import pytest

from galaxy.app_unittest_utils.job_runner_support import MockJobWrapper
from galaxy.app_unittest_utils.tools_support import UsesTools
from galaxy.exceptions import ConfigurationError
from galaxy.jobs import MinimalJobWrapper
from galaxy.jobs.runners import BaseJobRunner
from galaxy.util.unittest import TestCase

INTERVAL = 0.02
THRESHOLD = 0.1


class BlockingJobRunner(BaseJobRunner):
    runner_name = "BlockingRunner"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.done = threading.Event()

    def queue_job(self, job_wrapper: MinimalJobWrapper) -> None:
        self._block()

    def finish_job(self, job_state) -> None:
        self._block()
        self.done.set()

    def _block(self):
        self.entered.set()
        assert self.release.wait(30)


class WaitingJobRunner(BlockingJobRunner):
    queue_job_waits_for_job = True


def _wait_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "Timed out waiting for condition"
        time.sleep(0.01)


class TestJobRunnerWatchdog(TestCase, UsesTools):
    def setUp(self):
        self.setup_app()
        self._init_tool()
        self.app.config.job_runner_watchdog_threshold = THRESHOLD  # type: ignore[assignment]
        self.app.config.job_runner_watchdog_interval = INTERVAL  # type: ignore[assignment]
        self.app.config.monitor_thread_join_timeout = 10
        self.job_wrapper = cast(
            MinimalJobWrapper, MockJobWrapper(self.app, self.test_directory, self.tool, job_id=4242)
        )
        self.runner: BlockingJobRunner | None = None

    def tearDown(self):
        if self.runner:
            self.runner.release.set()
            self.runner.shutdown()
        self.tear_down_app()

    def _start(self, runner_class=BlockingJobRunner) -> BlockingJobRunner:
        self.runner = runner = runner_class(self.app, 1)
        runner.start()
        return runner

    def _watchdog_threads(self):
        return [t for t in threading.enumerate() if t.name == "BlockingRunner.watchdog_thread"]

    def _reports(self, caplog):
        return [r for r in caplog.records if "exceeded the watchdog threshold" in r.getMessage()]

    @pytest.mark.parametrize("level", ["ERROR", "WARNING"])
    def test_reports_overdue_item_once(self, caplog, level):
        self.app.config.job_runner_watchdog_log_level = level
        runner = self._start()
        runner.work_queue.put((runner.finish_job, self.job_wrapper))
        _wait_until(lambda: self._reports(caplog))
        time.sleep(INTERVAL * 10)
        (record,) = self._reports(caplog)
        assert record.levelno == getattr(logging, level)
        message = record.getMessage()
        assert "job 4242 " in message
        assert "threshold in finish_job" in message
        assert "in _block" in message
        assert "1 of 1 workers busy, 0 items queued" in message
        # Sentry groups by the unformatted message
        assert "BlockingRunner" in record.msg and "finish_job" in record.msg
        assert "4242" not in record.msg

        runner.release.set()
        assert runner.done.wait(10)
        _wait_until(lambda: not runner._work_items)
        time.sleep(INTERVAL * 10)
        assert len(self._reports(caplog)) == 1

    def test_watchdog_stops_with_runner(self):
        runner = self._start()
        assert self._watchdog_threads()
        runner.shutdown()
        _wait_until(lambda: not self._watchdog_threads())

    def test_next_item_on_same_thread_is_reported(self, caplog):
        runner = self._start()
        for expected_reports in (1, 2):
            runner.release.clear()
            runner.done.clear()
            runner.work_queue.put((runner.finish_job, self.job_wrapper))
            _wait_until(lambda expected=expected_reports: len(self._reports(caplog)) == expected)
            runner.release.set()
            assert runner.done.wait(10)

    def test_reports_item_stuck_looking_up_the_job(self, caplog):
        runner = self._start()
        self.job_wrapper.get_id_tag = runner._block  # type: ignore[method-assign]
        runner.work_queue.put((runner.finish_job, self.job_wrapper))
        _wait_until(lambda: self._reports(caplog))
        assert "in _block" in self._reports(caplog)[0].getMessage()

    def test_queue_job_waiting_for_job_is_not_reported(self, caplog):
        runner = self._start(WaitingJobRunner)
        runner.mark_as_queued(self.job_wrapper)
        assert runner.entered.wait(10)
        time.sleep(THRESHOLD + INTERVAL * 10)
        assert not self._reports(caplog)

    def test_zero_threshold_disables_watchdog(self, caplog):
        self.app.config.job_runner_watchdog_threshold = 0
        runner = self._start()
        runner.work_queue.put((runner.finish_job, self.job_wrapper))
        assert runner.entered.wait(10)
        assert not self._watchdog_threads()
        time.sleep(INTERVAL * 10)
        assert not self._reports(caplog)

    def test_invalid_log_level(self):
        self.app.config.job_runner_watchdog_log_level = "LOUD"
        with pytest.raises(ConfigurationError, match="LOUD"):
            BlockingJobRunner(self.app, 1).start()
