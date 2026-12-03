# Python Standard Library Dependencies
import json
import os
import subprocess
import threading

# External Dependency Imports
import pytest

# Internal Dependency Imports
from tiktok_scraper.Core import recorder

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The whole-session recorder with scrcpy and adb replaced by stand-ins. A stand-in scrcpy
# prints its scripted lines, then keeps "recording" until it is ended, as the real one does.

STARTED = "INFO: Recording started to mkv file: recording.mkv"


class FakeScrcpy:

    def __init__(self, lines, ends=False, exit_code=0, ignores_helper=False):
        self.lines = list(lines)
        self.ends = ends
        self.exit_code = exit_code
        # A scrcpy that does not exit when its helper on the phone is ended, and has to be cut off
        self.ignores_helper = ignores_helper
        self.finished = threading.Event()
        self.terminated = False
        # Printed once the process has been ended
        self.lines_at_end = []
        self.stdout = self

    def __iter__(self):
        for line in self.lines:
            yield line + "\n"
        if not self.ends:
            self.finished.wait(timeout=10)
        for line in self.lines_at_end:
            yield line + "\n"

    def poll(self):
        return self.exit_code if self.finished.is_set() or (self.ends and not self.lines) else None

    def wait(self, timeout=None):
        if self.ends:
            self.finished.set()
        if not self.finished.wait(timeout=timeout if timeout is not None else 10):
            raise subprocess.TimeoutExpired("scrcpy", timeout)
        return self.exit_code

    def terminate(self):
        self.terminated = True
        self.finished.set()

    def kill(self):
        self.terminate()


@pytest.fixture
def scrcpy(monkeypatch, tmp_path):
    # Returns (script, started, adb_calls): queue FakeScrcpy objects in script before starting a recorder
    script, started, adb_calls = [], [], []

    def popen(command, **kwargs):
        process = script.pop(0) if script else FakeScrcpy([STARTED])
        started.append((command, process))
        return process

    def run_adb(arguments, timeout=30):
        adb_calls.append(list(arguments))
        if "pkill" in arguments[-1]:
            # Ending the helper on the phone ends every scrcpy that is running, unless it is scripted not to
            for _, process in started:
                if not process.ignores_helper:
                    process.finished.set()
        return b""

    monkeypatch.setattr(recorder.subprocess, "Popen", popen)
    monkeypatch.setattr(recorder, "run_adb", run_adb)
    monkeypatch.setattr(recorder, "scrcpy_version", lambda: (3, 1))
    monkeypatch.setattr(recorder, "SECONDS_BETWEEN_PARTS", 0)
    monkeypatch.setattr(recorder, "START_SECONDS", 2)
    monkeypatch.setattr(recorder, "STOP_SECONDS", 1)
    monkeypatch.delenv("SCRCPY_PATH", raising=False)
    return script, started, adb_calls


def saved(folder):
    with open(os.path.join(folder, recorder.RECORD_FILE), encoding="utf-8") as file:
        return json.load(file)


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


def test_start_and_stop_write_one_part(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    # What scrcpy says as it is stopped on purpose is not a warning worth keeping
    script.append(FakeScrcpy([STARTED]))
    script[0].lines_at_end = ["WARN: Device disconnected"]
    session.start()
    assert session.recording()
    # The start time is on disk while the recording is still running, in case it is cut off
    running = saved(tmp_path)
    assert running["parts"][0]["file"] == "recording.mkv"
    assert running["parts"][0]["started_at"] is not None
    assert running["parts"][0]["start_time_from"] == "recorder"
    assert running["parts"][0]["ended_at"] is None

    result = session.stop()
    assert len(started) == 1
    assert not started[0][1].terminated, "scrcpy should have closed the file itself, not been cut off"
    assert result["parts"][0]["end"] == "stopped"
    assert result["parts"][0]["warnings"] == []
    assert result["parts"][0]["ended_at"] is not None
    assert saved(tmp_path) == result
    # Asked the phone to end scrcpy's helper: once before starting (leftovers) and once to stop
    assert sum("pkill" in call[-1] for call in adb_calls) == 2
    assert all(call[:2] == ["-s", "ABC123"] for call in adb_calls)


def test_scrcpy_that_will_not_stop_is_cut_off(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED], ignores_helper=True))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    result = session.stop()
    assert started[0][1].terminated
    assert result["parts"][0]["end"] == "stopped"


def test_recording_that_dies_carries_on_in_a_new_file(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy([STARTED, "ERROR: Device disconnected"], ends=True, exit_code=2))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    # Wait for the second scrcpy to be recording
    for _ in range(200):
        if len(session.parts) == 2 and session.parts[1]["started_at"]:
            break
        threading.Event().wait(0.01)
    result = session.stop()
    assert [part["file"] for part in result["parts"]] == ["recording.mkv", "recording_2.mkv"]
    assert result["parts"][0]["end"] == "ended by itself (exit code 2)"
    assert result["parts"][0]["warnings"] == ["ERROR: Device disconnected"]
    assert result["parts"][1]["end"] == "stopped"
    assert result["problem"] is None


def test_scrcpy_that_never_records_fails_the_start(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy(["ERROR: Could not find any ADB device"], ends=True, exit_code=1))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    with pytest.raises(RuntimeError, match="Could not find any ADB device"):
        session.start()
    # It is not tried again and again: the same fault would only repeat
    assert len(started) == 1
    assert saved(tmp_path)["problem"].startswith("scrcpy ended without recording")


def test_start_time_falls_back_to_launch_when_scrcpy_says_nothing(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy(["INFO: some other wording"]))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    part = saved(tmp_path)["parts"][0]
    assert part["started_at"] == part["launched_at"]
    assert part["start_time_from"] == "launch"
    result = session.stop()
    assert result["problem"] is None
    assert result["parts"][0]["end"] == "stopped"


def test_sound_warnings_are_kept_with_the_record(scrcpy, tmp_path):
    script, started, adb_calls = scrcpy
    script.append(FakeScrcpy(["WARN: Demuxer 'audio': stream explicitly disabled by the device", STARTED]))
    session = recorder.SessionRecorder("ABC123", str(tmp_path))
    session.start()
    result = session.stop()
    assert result["parts"][0]["warnings"] == ["WARN: Demuxer 'audio': stream explicitly disabled by the device"]


def test_time_limit_is_passed_on_and_ends_the_recording(scrcpy, tmp_path, monkeypatch):
    script, started, adb_calls = scrcpy
    # A scrcpy that reaches its own time limit: by then the recorder's deadline has passed too
    script.append(FakeScrcpy([STARTED], ends=True))
    session = recorder.SessionRecorder("ABC123", str(tmp_path), seconds=1.5)
    session.start()
    session.thread.join(timeout=5)
    assert any(part.startswith("--time-limit=1") for part in started[0][0])
    result = session.stop()
    assert len(result["parts"]) == 1
    assert result["parts"][0]["end"] == "time limit"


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
