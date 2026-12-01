# Python Standard Library Dependencies
import datetime

# External Dependency Imports
import pytest

# Internal Dependency Imports
from tiktok_scraper.Core import runlog, supervise

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The run log, and the supervisor with the collector and the clock replaced by stand-ins.


class Clock:

    def __init__(self):
        self.moment = datetime.datetime(2026, 12, 1, 9, 0, 0)
        self.slept = []

    def now(self):
        return self.moment

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.moment += datetime.timedelta(seconds=seconds)


def collector_that(clock, outcomes):
    # Each run of the collector lasts the given minutes and ends with the given exit code
    script = list(outcomes)
    commands = []

    def run(command):
        commands.append(command)
        minutes, code = script.pop(0)
        if code == "ctrl-c":
            raise KeyboardInterrupt
        clock.moment += datetime.timedelta(minutes=minutes)
        return code
    return run, commands


def events(folder):
    return [line["event"] for line in runlog.read(str(folder))]


def test_run_log_lines_are_dated_and_read_back(tmp_path):
    written = runlog.record(str(tmp_path), "session_start", session_id="abc", device="PHONE1")
    assert written["event"] == "session_start" and written["at"]
    runlog.record(str(tmp_path), "session_end", session_id="abc", reason="completed", videos=12, ads=3)
    lines = runlog.read(str(tmp_path))
    assert [line["event"] for line in lines] == ["session_start", "session_end"]
    assert lines[1]["videos"] == 12
    assert runlog.read(str(tmp_path / "nothing here")) == []


def test_a_clean_run_is_started_once(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(120, 0)])
    assert supervise.supervise(["--interface", "phone"], 2, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)) == "completed"
    assert len(commands) == 1
    assert commands[0][-3:] == ["--until", "2026-12-01T11:00:00", "--unattended"]
    assert commands[0][1:3] == ["-m", "tiktok_scraper.Core.main"]
    assert events(tmp_path) == ["supervisor_start", "supervisor_end"]


def test_a_failed_run_is_started_again_with_the_same_end_time(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(30, 1), (89, 0)])
    assert supervise.supervise(["--interface", "phone"], 2, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)) == "completed"
    assert len(commands) == 2
    # Both runs are told to stop at the original end time, not two hours after the restart
    assert commands[0][-2] == commands[1][-2] == "2026-12-01T11:00:00"
    assert clock.slept == [30]
    restart = [line for line in runlog.read(str(tmp_path)) if line["event"] == "restart"][0]
    assert restart["exit_code"] == 1 and restart["wait_seconds"] == 30 and restart["failures_this_hour"] == 1


def test_the_wait_doubles_and_the_supervisor_gives_up_on_repeated_failure(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(0, 1)] * 20)
    outcome = supervise.supervise([], 10, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path))
    assert outcome.startswith("gave up")
    assert clock.slept == [30, 60, 120, 240, 300, 300]
    assert len(commands) == supervise.RESTARTS_PER_HOUR + 1
    assert runlog.read(str(tmp_path))[-1]["outcome"] == outcome


def test_failures_an_hour_apart_do_not_add_up(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(70, 1)] * 5 + [(1, 0)])
    assert supervise.supervise([], 10, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)) == "completed"
    # Each failure came more than an hour after the last, so every wait is the first, short one
    assert clock.slept == [30] * 5


def test_a_wrong_setting_is_not_retried(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(0, supervise.BAD_SETTINGS)])
    assert supervise.supervise([], 2, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)).startswith("gave up")
    assert len(commands) == 1 and clock.slept == []


def test_no_restart_when_the_time_is_nearly_up(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(119.8, 1)])
    assert supervise.supervise([], 2, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)) == "completed"
    assert len(commands) == 1
    assert "restart_skipped" in events(tmp_path)


def test_ctrl_c_ends_the_supervisor_and_is_logged(tmp_path):
    clock = Clock()
    run, commands = collector_that(clock, [(10, "ctrl-c")])
    assert supervise.supervise([], 2, run=run, sleep=clock.sleep, now=clock.now, log_dir=str(tmp_path)) == "stopped by operator"
    assert runlog.read(str(tmp_path))[-1] == {**runlog.read(str(tmp_path))[-1], "event": "supervisor_end", "outcome": "stopped by operator"}


class FakeProcess:
    # A collector that takes one more wait to finish after Ctrl+C, or never finishes

    def __init__(self, finishes=True):
        self.finishes = finishes
        self.waits = []
        self.killed = False

    def wait(self, timeout=None):
        self.waits.append(timeout)
        if len(self.waits) == 1:
            raise KeyboardInterrupt
        if not self.finishes:
            raise supervise.subprocess.TimeoutExpired("collector", timeout)
        return 0

    def kill(self):
        self.killed = True


def test_ctrl_c_waits_for_the_collector_to_shut_itself_down(monkeypatch):
    process = FakeProcess()
    monkeypatch.setattr(supervise.subprocess, "Popen", lambda command: process)
    with pytest.raises(KeyboardInterrupt):
        supervise.run_collector(["python", "-m", "collector"])
    assert process.waits == [None, supervise.SHUTDOWN_SECONDS]
    assert process.killed is False


def test_a_collector_that_will_not_stop_after_ctrl_c_is_ended(monkeypatch):
    process = FakeProcess(finishes=False)
    monkeypatch.setattr(supervise.subprocess, "Popen", lambda command: process)
    with pytest.raises(KeyboardInterrupt):
        supervise.run_collector(["python", "-m", "collector"])
    assert process.killed is True
