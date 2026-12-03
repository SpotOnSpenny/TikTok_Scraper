# Python Standard Library Dependencies
import json
import os
import subprocess
import threading
import types

# External Dependency Imports
import pytest

# Internal Dependency Imports
from tiktok_scraper.Core import recorder

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The whole-session recorder with scrcpy and adb replaced by stand-ins. A stand-in scrcpy
# prints its scripted lines, then keeps "recording" until it is ended, as the real one does.
# Nothing here waits on the real clock for a result: tests that are about time give the
# recorder a clock that only moves when it is told to.

STARTED = "INFO: Recording started to mkv file: recording.mkv"
NO_PHONE = "ERROR: Could not find any ADB device"


class FakeScrcpy:

    def __init__(self, lines, ends=False, exit_code=0, ignores_helper=False):
        # lines is what it prints, in order. An Event in the list is waited for before going on, and
        # a function in the list is called (to move a test's clock on, for one).
        self.lines = list(lines)
        self.ends = ends
        self.exit_code = exit_code
        # A scrcpy that does not exit when its helper on the phone is ended, and has to be cut off
        self.ignores_helper = ignores_helper
        self.finished = threading.Event()
        self.terminated = False
        # Printed once the process has been ended
        self.lines_at_end = []
        # What Popen was given besides the command
        self.settings = {}
        self.stdout = self

    def __iter__(self):
        for line in self.lines:
            if isinstance(line, threading.Event):
                while not line.is_set() and not self.finished.is_set():
                    line.wait(0.01)
            elif callable(line):
                line()
            else:
                yield line + "\n"
        if self.ends:
            self.finished.set()
        else:
            self.finished.wait(timeout=10)
        for line in self.lines_at_end:
            yield line + "\n"

    def poll(self):
        return self.exit_code if self.finished.is_set() else None

    def wait(self, timeout=None):
        if not self.finished.wait(timeout=timeout if timeout is not None else 10):
            raise subprocess.TimeoutExpired("scrcpy", timeout)
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.finished.set()

    def kill(self):
        self.terminate()


class FakeClock:
    # A clock that only moves when a test moves it on, or when the recorder waits between tries

    def __init__(self):
        self.now = 1000.0
        self.pauses = []

    def time(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds

    def pause(self, seconds):
        self.pauses.append(seconds)
        self.now += seconds


def wait_until(condition, seconds=5):
    # For something another thread is about to do. The time is only used up when a test is failing.
    for _ in range(int(seconds * 100)):
        if condition():
            return True
        threading.Event().wait(0.01)
    return False


@pytest.fixture
def scrcpy(monkeypatch, tmp_path):
    # Gives (script, started, adb_calls). Queue up in script what each start of scrcpy gets, before
    # starting a recorder: a FakeScrcpy, an error for Popen to raise, or a function that returns a
    # FakeScrcpy (for something to happen while scrcpy is being started).
    script, started, adb_calls, sessions = [], [], [], []

    def popen(command, **settings):
        process = script.pop(0) if script else FakeScrcpy([STARTED])
        if isinstance(process, Exception):
            raise process
        if not isinstance(process, FakeScrcpy):
            process = process()
        process.settings = settings
        started.append((command, process))
        return process

    def run_adb(arguments, timeout=30):
        adb_calls.append(list(arguments))
        if "pkill" in arguments[-1]:
            # Ending the helper on the phone ends every scrcpy that is running, unless it is scripted not to
            for _, process in started:
                if not process.ignores_helper:
                    process.finished.set()
            return b"ended:0\n"
        return b""

    real_start = recorder.SessionRecorder.start

    def start(session):
        sessions.append(session)
        return real_start(session)

    registered = []
    monkeypatch.setattr(recorder.subprocess, "Popen", popen)
    monkeypatch.setattr(recorder, "run_adb", run_adb)
    monkeypatch.setattr(recorder, "scrcpy_version", lambda: (3, 1))
    monkeypatch.setattr(recorder.SessionRecorder, "start", start)
    # Nothing is left to run when the tests themselves end
    monkeypatch.setattr(recorder, "atexit", types.SimpleNamespace(
        registered=registered, register=registered.append, unregister=lambda function: registered.remove(function) if function in registered else None
    ))
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 0)
    monkeypatch.setattr(recorder, "START_SECONDS", 2)
    monkeypatch.setattr(recorder, "STOP_SECONDS", 0.05)
    monkeypatch.delenv("SCRCPY_PATH", raising=False)
    yield script, started, adb_calls
    # No recorder outlives its test, whatever the test did: one left running would start the real scrcpy
    # once the stand-ins are taken away
    for session in sessions:
        session.stop()
        if session.thread is not None:
            session.thread.join(timeout=10)


def saved(folder):
    with open(os.path.join(folder, recorder.RECORD_FILE), encoding="utf-8") as file:
        return json.load(file)


def second_file_started(session):
    # Asked of the recorder itself, which answers only once it has finished writing what it changed
    parts = session.as_record()["parts"]
    return len(parts) == 2 and parts[1]["started_at"] is not None


def time_limit(command):
    # The --time-limit a scrcpy was started with, in seconds
    return [int(part.split("=")[1]) for part in command if part.startswith("--time-limit=")][0]


def test_command_records_without_showing_or_controlling():
    command = recorder.scrcpy_command("ABC123", "/out/recording.mkv", (3, 1), seconds=90.7)
    assert command[:3] == ["scrcpy", "-s", "ABC123"]
    assert "--record=/out/recording.mkv" in command
    # The recorder must never touch the phone or open a window on the computer
    assert "--no-control" in command and "--no-playback" in command and "--no-window" in command
    assert "--time-limit=90" in command
    assert "--no-audio" not in command


def test_command_for_older_scrcpy_and_no_sound():
    command = recorder.scrcpy_command("ABC123", "/out/recording.mkv", (2, 4), sound=False)
    # --no-window only exists from version 3
    assert "--no-window" not in command
    assert "--no-audio" in command
    assert not any(part.startswith("--time-limit") for part in command)


@pytest.mark.parametrize("output, expected", [
    (b"scrcpy 3.1 <https://github.com/Genymobile/scrcpy>\n\nDependencies:", (3, 1)),
    (b"scrcpy v2.4 <https://github.com/Genymobile/scrcpy>", (2, 4)),
    (b"scrcpy 5.0.1 <https://github.com/Genymobile/scrcpy>", (5, 0, 1)),
])
def test_version_is_read(monkeypatch, output, expected):
    monkeypatch.setattr(recorder.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, output, b""))
    assert recorder.scrcpy_version() == expected


def test_old_or_missing_scrcpy_is_a_plain_message(monkeypatch):
    monkeypatch.setattr(recorder.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, b"scrcpy 1.25 <...>", b""))
    with pytest.raises(RuntimeError, match="too old"):
        recorder.scrcpy_version()

    def missing(*a, **k):
        raise FileNotFoundError()
    monkeypatch.setattr(recorder.subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="winget install"):
        recorder.scrcpy_version()


def test_a_scrcpy_that_cannot_be_run_is_a_plain_message_too(monkeypatch):
    # A Windows .exe where Windows programs cannot be run: not "missing", but still a wrong setting
    # and not a fault to crash on
    def will_not_run(*a, **k):
        raise OSError(8, "Exec format error")
    monkeypatch.setenv("SCRCPY_PATH", "/mnt/c/tools/scrcpy.exe")
    monkeypatch.setattr(recorder.subprocess, "run", will_not_run)
    with pytest.raises(RuntimeError, match=r"/mnt/c/tools/scrcpy\.exe\) could not be run: OSError: .*Exec format error"):
        recorder.scrcpy_version()


# ------------------------------ starting and stopping ------------------------------

def test_start_and_stop_write_one_part(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    # What scrcpy says as it is stopped on purpose is not a warning worth keeping
    script.append(FakeScrcpy([STARTED]))
    script[0].lines_at_end = ["WARN: Device disconnected"]
    session.start()
    assert session.is_recording()
    # The start time is on disk while the recording is still running, in case it is cut off
    running = saved(tmp_path)
    assert running["parts"][0]["file"] == "recording.mkv"
    assert running["parts"][0]["started_at"] is not None
    assert running["parts"][0]["start_time_from"] == "recorder"
    assert running["parts"][0]["ended_at"] is None

    result = session.stop()
    assert not session.is_recording()
    assert len(started) == 1
    assert not started[0][1].terminated, "scrcpy should have closed the file itself, not been cut off"
    assert result["parts"][0]["end"] == "stopped"
    assert result["parts"][0]["exit_code"] == 0
    assert result["parts"][0]["warnings"] == []
    assert result["parts"][0]["ended_at"] is not None
    assert result["problem"] is None and result["failed_restarts"] == 0
    assert saved(tmp_path) == result
    # Asked the phone to end scrcpy's helper: once before starting (leftovers) and once to stop
    assert sum("pkill" in call[-1] for call in adb_calls) == 2
    assert all(call[:2] == ["-s", "ABC123"] for call in adb_calls)


def test_scrcpy_is_started_where_ctrl_c_does_not_reach_it(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    # In a group of its own: a Ctrl+C in the terminal would otherwise end it before stop() was called,
    # and the recorder would take that for scrcpy dying and start a second file
    assert started[0][1].settings["start_new_session"] is True
    assert "creationflags" not in started[0][1].settings
    session.stop()
    # Windows has its own way of saying the same
    with monkeypatch.context() as patch:
        patch.setattr(recorder.os, "name", "nt")
        assert recorder.own_group() == {"creationflags": 0x200}


def test_the_recording_is_stopped_when_the_program_ends(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    # Since Ctrl+C no longer ends scrcpy, a program that ends without calling stop() must still stop it
    assert recorder.atexit.registered == [session.stop]
    session.stop()
    assert recorder.atexit.registered == []


def test_stopping_twice_does_no_harm(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    first = session.stop()
    assert session.stop() == first
    assert first["parts"][0]["end"] == "stopped"
    # The phone was not asked a second time to end a recording that had already ended
    assert sum("pkill" in call[-1] for call in adb_calls) == 2


def test_scrcpy_that_will_not_stop_is_cut_off_and_the_record_says_so(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED], ignores_helper=True, exit_code=-15))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    result = session.stop()
    assert started[0][1].terminated
    # Not "stopped": the file may not have been finished off
    assert result["parts"][0]["end"] == "cut off"
    assert result["parts"][0]["exit_code"] == -15
    assert saved(tmp_path) == result


def test_scrcpy_that_never_records_fails_the_start(scrcpy, tmp_path, capsys):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([NO_PHONE], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    with pytest.raises(RuntimeError, match="Could not find any ADB device"):
        session.start()
    # It is not tried again and again: the same fault would only repeat
    assert len(started) == 1
    assert saved(tmp_path)["problem"].startswith("scrcpy ended without recording")
    # The caller is told by start() failing, so nothing more is printed about it
    assert "has stopped" not in capsys.readouterr().out


def test_scrcpy_that_cannot_be_started_fails_the_start(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(OSError(8, "Exec format error"))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    with pytest.raises(RuntimeError, match=r"scrcpy could not be started \(OSError: .*Exec format error"):
        session.start()
    assert session.as_record()["parts"] == []


def test_scrcpy_that_is_too_slow_to_be_started_fails_the_start(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    late = FakeScrcpy([STARTED])

    def held_up():
        # Starting scrcpy takes until after the recorder has given up waiting
        wait_until(lambda: not session.wanted)
        return late
    script.append(held_up)
    monkeypatch.setattr(recorder, "START_SECONDS", 0.05)
    monkeypatch.setattr(recorder, "SLOW_START_SECONDS", 0)
    with pytest.raises(RuntimeError, match="too slow to start"):
        session.start()
    session.thread.join(timeout=5)
    # The scrcpy that did turn up afterwards is not left recording
    assert late.terminated and not session.is_recording()
    assert session.as_record()["parts"] == []


def test_sound_warnings_are_kept_with_the_record(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy(["WARN: Demuxer 'audio': stream explicitly disabled by the device", STARTED]))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    result = session.stop()
    assert result["parts"][0]["warnings"] == ["WARN: Demuxer 'audio': stream explicitly disabled by the device"]


# ------------------------------ when the video starts ------------------------------

def test_start_time_falls_back_to_launch_when_scrcpy_says_nothing(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy(["INFO: some other wording"]))
    monkeypatch.setattr(recorder, "START_SECONDS", 0.05)
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    part = saved(tmp_path)["parts"][0]
    assert part["started_at"] == part["launched_at"]
    assert part["start_time_from"] == "launch"
    result = session.stop()
    assert result["problem"] is None
    assert result["parts"][0]["end"] == "stopped"


def test_a_guessed_start_time_is_put_right_when_scrcpy_does_say(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    says_so = threading.Event()
    script.append(FakeScrcpy(["INFO: Device: connecting", says_so, STARTED]))
    monkeypatch.setattr(recorder, "START_SECONDS", 0.05)
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    guessed = saved(tmp_path)["parts"][0]
    assert guessed["start_time_from"] == "launch" and guessed["started_at"] == guessed["launched_at"]
    # scrcpy was only slow. Its own time is later than the guess, and every time worked out from the
    # recording would be early by the difference if the guess were kept.
    says_so.set()
    assert wait_until(lambda: session.as_record()["parts"][0]["start_time_from"] == "recorder")
    part = saved(tmp_path)["parts"][0]
    assert part["start_time_from"] == "recorder"
    assert part["started_at"] > part["launched_at"]
    assert session.stop()["parts"][0]["started_at"] == part["started_at"]


def test_a_part_that_only_has_a_guessed_start_still_counts_as_recorded(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    dies = threading.Event()
    script.append(FakeScrcpy(["INFO: some other wording", dies], ends=True, exit_code=2))
    monkeypatch.setattr(recorder, "START_SECONDS", 0.05)
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    dies.set()
    # It ran long enough to have recorded, so its file is kept and the recording carries on in a second
    assert wait_until(lambda: second_file_started(session))
    result = session.stop()
    assert [part["file"] for part in result["parts"]] == ["recording.mkv", "recording_2.mkv"]
    assert result["parts"][0]["start_time_from"] == "launch"


# ------------------------------ scrcpy ending by itself ------------------------------

def test_recording_that_dies_carries_on_in_a_new_file(scrcpy, tmp_path, capsys):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED, "ERROR: Device disconnected"], ends=True, exit_code=2))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    assert wait_until(lambda: second_file_started(session))
    result = session.stop()
    assert [part["file"] for part in result["parts"]] == ["recording.mkv", "recording_2.mkv"]
    assert result["parts"][0]["end"] == "ended by itself (exit code 2)"
    assert result["parts"][0]["exit_code"] == 2
    assert result["parts"][0]["warnings"] == ["ERROR: Device disconnected"]
    assert result["parts"][1]["end"] == "stopped"
    assert result["problem"] is None
    assert capsys.readouterr().out.count("Carrying on in a new file") == 1


def test_time_limit_is_passed_on_and_ends_the_recording(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    # A scrcpy that runs for the whole 90 seconds it was given and then ends, as it is meant to
    script.append(FakeScrcpy([STARTED, lambda: clock.advance(90)], ends=True))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), seconds=90, clock=clock.time, pause=clock.pause)
    session.start()
    session.thread.join(timeout=5)
    assert time_limit(started[0][0]) == 90
    result = session.stop()
    # Reaching the time limit is not scrcpy dying: no second file, and nothing wrong
    assert len(started) == 1 and len(result["parts"]) == 1
    assert result["parts"][0]["end"] == "time limit"
    assert result["problem"] is None


def test_a_new_file_only_gets_the_time_that_is_left(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    # scrcpy dies 30 seconds into a recording of 90, and the second file runs to the end
    script.append(FakeScrcpy([STARTED, lambda: clock.advance(30)], ends=True, exit_code=2))
    script.append(FakeScrcpy([STARTED, lambda: clock.advance(60)], ends=True))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), seconds=90, clock=clock.time, pause=clock.pause)
    session.start()
    session.thread.join(timeout=5)
    assert [time_limit(command) for command, _ in started] == [90, 60]
    result = session.stop()
    assert [part["end"] for part in result["parts"]] == ["ended by itself (exit code 2)", "time limit"]
    assert result["problem"] is None


def test_no_new_file_is_started_with_no_time_left_for_it(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 2)
    # scrcpy dies with 2.5 seconds to go: after the wait between files there would be half a second left
    script.append(FakeScrcpy([STARTED, lambda: clock.advance(87.5)], ends=True, exit_code=2))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), seconds=90, clock=clock.time, pause=clock.pause)
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive() and len(started) == 1
    assert session.stop()["problem"] is None
    # It does not say it is carrying on when it is not
    assert "Carrying on" not in capsys.readouterr().out


def test_no_more_than_the_allowed_number_of_files(scrcpy, tmp_path, capsys):
    script, started, adb_calls = scrcpy
    for _ in range(recorder.PARTS_ALLOWED):
        script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive()
    assert len(started) == recorder.PARTS_ALLOWED
    result = session.stop()
    assert len(result["parts"]) == recorder.PARTS_ALLOWED
    assert "as many files as one session may have" in result["problem"]
    assert saved(tmp_path)["problem"] == result["problem"]
    out = capsys.readouterr().out
    # After the last file it says the recording has stopped, not that it is carrying on
    assert out.count("Carrying on in a new file") == recorder.PARTS_ALLOWED - 1
    assert out.count("The session recording has stopped: ") == 1


def test_a_new_start_that_records_nothing_is_tried_again_with_a_growing_wait(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 2)
    # The phone drops off USB: scrcpy dies, three new starts find no phone, and the fourth records
    script.append(FakeScrcpy([STARTED, "ERROR: Device disconnected"], ends=True, exit_code=2))
    for _ in range(3):
        script.append(FakeScrcpy([NO_PHONE], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), clock=clock.time, pause=clock.pause)
    session.start()
    assert wait_until(lambda: second_file_started(session))
    assert len(started) == 5
    assert clock.pauses == [2, 4, 8, 16]
    # The starts that recorded nothing are counted, but are not parts and use up no file name
    assert all(any(part.endswith("recording_2.mkv") for part in command) for command, _ in started[1:])
    running = saved(tmp_path)
    assert [part["file"] for part in running["parts"]] == ["recording.mkv", "recording_2.mkv"]
    assert running["failed_restarts"] == 3
    assert running["problem"] is None
    result = session.stop()
    assert result["parts"][1]["end"] == "stopped" and result["problem"] is None
    out = capsys.readouterr().out
    assert out.count("could not be started again") == 1
    assert "The session recording is going again, in recording_2.mkv." in out


def test_starts_that_record_nothing_do_not_use_up_the_allowed_files(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    for _ in range(recorder.PARTS_ALLOWED):
        script.append(FakeScrcpy([NO_PHONE], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    # More starts than there are files allowed, and the recording still carries on once the phone is back
    assert wait_until(lambda: second_file_started(session))
    result = session.stop()
    assert len(started) == recorder.PARTS_ALLOWED + 2
    assert result["problem"] is None and result["failed_restarts"] == recorder.PARTS_ALLOWED


def test_new_starts_that_keep_recording_nothing_are_given_up_on_and_it_says_so(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 2)
    script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    for _ in range(recorder.RESTART_TRIES_ALLOWED):
        script.append(FakeScrcpy([NO_PHONE], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), clock=clock.time, pause=clock.pause)
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive() and not session.is_recording()
    assert len(started) == 1 + recorder.RESTART_TRIES_ALLOWED
    # The wait doubles up to the longest, and no further
    assert clock.pauses == [2, 4, 8, 16, 32, 60, 60, 60, 60, 60]
    result = session.stop()
    assert result["problem"] == f"scrcpy ended by itself and could not be started again in {recorder.RESTART_TRIES_ALLOWED} tries: {NO_PHONE}"
    assert [part["file"] for part in result["parts"]] == ["recording.mkv"]
    assert saved(tmp_path) == result
    # Said once, in plain words, and not left as a thread that just went quiet
    assert capsys.readouterr().out.count("The session recording has stopped: scrcpy ended by itself and could not be started again") == 1


def test_trying_again_never_waits_past_the_time_limit(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    clock = FakeClock()
    began = clock.now
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 2)
    script.append(FakeScrcpy([STARTED, lambda: clock.advance(10)], ends=True, exit_code=2))
    for _ in range(recorder.RESTART_TRIES_ALLOWED):
        script.append(FakeScrcpy([NO_PHONE], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), seconds=100, clock=clock.time, pause=clock.pause)
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive()
    # 10 seconds recorded, then waits of 2, 4, 8, 16 and 32: the next, of 60, would pass the 100 seconds
    assert clock.pauses == [2, 4, 8, 16, 32]
    assert clock.now - began < 100
    assert "could not be started again before the time limit" in session.stop()["problem"]


def test_scrcpy_that_cannot_be_started_a_second_time_stops_the_recording_and_says_so(scrcpy, tmp_path, capsys):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    script.append(OSError(8, "Exec format error"))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive()
    result = session.stop()
    assert result["problem"].startswith("scrcpy could not be started (OSError:")
    assert len(result["parts"]) == 1
    assert "The session recording has stopped: scrcpy could not be started" in capsys.readouterr().out


def test_a_fault_in_the_recorder_itself_ends_scrcpy_and_is_said(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    says_so = threading.Event()
    script.append(FakeScrcpy(["INFO: Device: connecting", says_so, STARTED]))
    monkeypatch.setattr(recorder, "START_SECONDS", 0.05)
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()

    def disk_full(path, data):
        raise OSError(28, "No space left on device")
    # The next time the record is written (when scrcpy says it has started), the disk is full
    monkeypatch.setattr(recorder, "write_json_safely", disk_full)
    says_so.set()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive()
    # scrcpy is not left running with nobody reading what it says
    assert started[0][1].terminated and not session.is_recording()
    result = session.stop()
    assert result["problem"].startswith("the recorder itself failed (OSError:") and "No space left on device" in result["problem"]
    assert result["parts"][0]["end"] == "cut off"
    assert capsys.readouterr().out.count("The session recording has stopped: the recorder itself failed") == 1


# ------------------------------ stopping while scrcpy is being started ------------------------------

def test_stop_called_from_inside_the_start_of_a_new_file_leaves_nothing_recording(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    late = FakeScrcpy([STARTED])
    results = []

    def stop_runs_first():
        # stop() runs from start to finish after the recorder has decided to start a second scrcpy
        # and before that scrcpy exists
        results.append(session.stop())
        return late
    script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    script.append(stop_runs_first)
    session.start()
    session.thread.join(timeout=5)
    assert not session.thread.is_alive()
    assert [part["file"] for part in results[0]["parts"]] == ["recording.mkv"]
    # The second scrcpy is ended as soon as it exists, and never becomes a part
    assert late.terminated and not session.is_recording()
    assert [part["file"] for part in session.stop()["parts"]] == ["recording.mkv"]
    assert [part["file"] for part in saved(tmp_path)["parts"]] == ["recording.mkv"]


def test_stop_from_another_thread_while_a_new_file_is_being_started(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    late = FakeScrcpy([STARTED])
    being_started, results = threading.Event(), []

    def held_up():
        # Starting scrcpy takes a while, and stop() is called in the middle of it
        being_started.set()
        wait_until(lambda: not session.wanted)
        return late
    script.append(FakeScrcpy([STARTED], ends=True, exit_code=2))
    script.append(held_up)
    session.start()
    assert being_started.wait(timeout=5)
    results.append(session.stop())
    # stop() does not come back until the recording thread has dealt with the scrcpy it was starting
    assert not session.thread.is_alive()
    assert late.terminated and not session.is_recording()
    assert [part["file"] for part in results[0]["parts"]] == ["recording.mkv"]


# ------------------------------ ending scrcpy's helper on the phone ------------------------------

@pytest.mark.parametrize("answer, problem", [
    (b"ended:0\n", None),
    # Nothing was running: not a fault
    (b"ended:1\n", None),
    (b"ended:2\n", "the phone answered ended:2"),
    (b"", "the phone answered nothing"),
    (RuntimeError("adb -s ABC123 shell pkill failed: error: device offline"), "adb -s ABC123 shell pkill failed: error: device offline"),
])
def test_only_nothing_to_end_is_ignored_when_ending_the_helper(monkeypatch, tmp_path, answer, problem):
    def run_adb(arguments, timeout=30):
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(recorder, "run_adb", run_adb)
    assert recorder.SessionRecorder("ABC123", str(tmp_path)).end_helper_on_phone() == problem


def test_a_phone_that_cannot_be_asked_to_stop_is_a_warning_on_the_part(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()

    def offline(arguments, timeout=30):
        raise RuntimeError("adb -s ABC123 shell pkill failed: error: device offline")
    monkeypatch.setattr(recorder, "run_adb", offline)
    result = session.stop()
    assert result["parts"][0]["warnings"] == ["Could not ask the phone to end the recording: adb -s ABC123 shell pkill failed: error: device offline"]
    # scrcpy was never told to close the file, so it had to be cut off
    assert result["parts"][0]["end"] == "cut off"
    assert saved(tmp_path) == result


def test_a_failed_check_for_a_leftover_recording_is_said_at_the_start(scrcpy, tmp_path, monkeypatch, capsys):
    script, started, adb_calls = scrcpy
    monkeypatch.setattr(recorder, "run_adb", lambda arguments, timeout=30: b"ended:127\n")
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    assert "Could not check the phone for a recording left running: the phone answered ended:127" in capsys.readouterr().out
    started[0][1].finished.set()
    session.stop()


# ------------------------------ files ------------------------------

def test_a_write_that_fails_leaves_the_file_as_it_was(tmp_path, monkeypatch):
    path = str(tmp_path / recorder.RECORD_FILE)
    recorder.write_json_safely(path, {"problem": None, "parts": [1]})

    def half_written(data, file, indent=None):
        file.write('{"problem": nu')
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(recorder.json, "dump", half_written)
    with pytest.raises(OSError):
        recorder.write_json_safely(path, {"problem": "new", "parts": [1, 2]})
    monkeypatch.undo()
    # Whoever reads the file never finds half of one, and nothing else is left lying in the folder
    assert saved(tmp_path) == {"problem": None, "parts": [1]}
    assert os.listdir(tmp_path) == [recorder.RECORD_FILE]


def test_the_file_is_swapped_in_one_step(tmp_path, monkeypatch):
    path = str(tmp_path / recorder.RECORD_FILE)
    recorder.write_json_safely(path, {"parts": []})
    swaps = []
    real_replace = os.replace

    def replace(source, target):
        # The new file is whole, and beside the old one, before it takes its place
        with open(source, encoding="utf-8") as file:
            swaps.append((os.path.dirname(source), target, json.load(file)))
        real_replace(source, target)
    monkeypatch.setattr(recorder.os, "replace", replace)
    recorder.write_json_safely(path, {"parts": [1]})
    assert swaps == [(str(tmp_path), path, {"parts": [1]})]
    assert saved(tmp_path) == {"parts": [1]}


def test_windows_scrcpy_from_wsl_gets_windows_paths(monkeypatch):
    monkeypatch.setenv("SCRCPY_PATH", "/mnt/c/tools/scrcpy.exe")
    monkeypatch.setenv("ADB_PATH", "/mnt/c/tools/adb.exe")
    monkeypatch.setenv("WSLENV", "OTHER:ADB/u")
    monkeypatch.setattr(recorder.os, "name", "posix")
    monkeypatch.setattr(recorder.shutil, "which", lambda program: program)
    monkeypatch.setattr(recorder.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, b"C:\\out\\recording.mkv\n", b""))
    assert recorder.path_for_scrcpy("/mnt/c/out/recording.mkv") == "C:\\out\\recording.mkv"
    environment = recorder.scrcpy_environment()
    # scrcpy is pointed at the collector's adb, and WSL is told to hand that over as a Windows path
    assert environment["ADB"] == "/mnt/c/tools/adb.exe"
    assert environment["WSLENV"] == "OTHER:ADB/p"


def test_native_scrcpy_gets_the_path_as_it_is(monkeypatch):
    monkeypatch.setenv("SCRCPY_PATH", "/usr/bin/scrcpy")
    assert recorder.path_for_scrcpy("/out/recording.mkv") == "/out/recording.mkv"
