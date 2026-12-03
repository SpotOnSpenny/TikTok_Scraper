# Python Standard Library Dependencies
import argparse
import collections
import datetime
import json
import os
import re
import shutil
import subprocess
import threading
import time

# Internal Dependency Imports
from tiktok_scraper.Core.phone import adb_path, run_adb, list_phones

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# A recording of everything the phone showed (and played) during a session, for a person to
# watch afterwards and code by hand. It does not pass through the ad detector: it is made by
# a separate program (scrcpy) that copies the phone's screen and sound into one video file
# on this computer, whatever the collector does or misses. Comparing a rater's list of ads
# against the session's impressions.jsonl is how the detector's accuracy is measured.
#
# It can run beside a collection (--record on the collector) or by itself while someone
# scrolls the phone by hand:
#
#   python -m tiktok_scraper.Core.recorder --minutes 30
#
# Run it from the src folder. Ctrl+C stops it. Needs scrcpy 2.1 or newer on the PATH, or its
# location in the SCRCPY_PATH environment variable. The recorder never touches the phone's
# screen: scrcpy is started with control switched off.
#
# The video is .mkv because that format can still be played if the recorder is cut off;
# an .mp4 that is not closed properly cannot be opened at all.

# The longer side of the video in pixels, the bit rate and the frames per second. Enough to read the
# "Ad" badge and captions comfortably; about 1.4 GB an hour.
MAX_SIZE = 1280
BIT_RATE = "3M"
MAX_FPS = 30
# Oldest scrcpy that has every option used here
OLDEST_VERSION = (2, 1)
# How long to wait for scrcpy to say it is recording before carrying on regardless
START_SECONDS = 20
# How long scrcpy is given to close the file after being asked to stop, before it is cut off
STOP_SECONDS = 15
# If scrcpy ends by itself (the phone dropped off USB for a moment) the recording goes on in a new
# file, up to this many files a session
PARTS_ALLOWED = 6
SECONDS_BETWEEN_PARTS = 2
# scrcpy's helper program on the phone. The square brackets stop the search matching the search command itself.
HELPER_ON_PHONE = "com.genymobile.scrcpy.[S]erver"
RECORD_FILE = "recording.json"


def scrcpy_path():
    return os.environ.get("SCRCPY_PATH") or "scrcpy"


def scrcpy_version():
    # The installed scrcpy's version as a tuple, (5, 0, 1) for 5.0.1. Raises if it is missing or too old.
    try:
        result = subprocess.run([scrcpy_path(), "--version"], capture_output=True, timeout=20)
    except (FileNotFoundError, PermissionError):
        raise RuntimeError("scrcpy was not found. Install it (on Windows: winget install Genymobile.scrcpy) and add it to the PATH, or set SCRCPY_PATH.")
    except subprocess.TimeoutExpired:
        raise RuntimeError("scrcpy did not answer when asked for its version.")
    text = (result.stdout + result.stderr).decode(errors="replace")
    match = re.search(r"scrcpy v?(\d+)\.(\d+)(?:\.(\d+))?", text)
    if not match:
        raise RuntimeError("Could not tell which version of scrcpy is installed: " + text.strip()[:200])
    version = tuple(int(number) for number in match.groups() if number is not None)
    if version < OLDEST_VERSION:
        raise RuntimeError(f"scrcpy {'.'.join(str(number) for number in version)} is too old to record a session; version {OLDEST_VERSION[0]}.{OLDEST_VERSION[1]} or newer is needed.")
    return version


def windows_program_from_linux(program):
    # True when a Windows .exe is being run from WSL, which needs paths handed over in Windows form
    return os.name == "posix" and program.lower().endswith(".exe")


def path_for_scrcpy(path):
    # The file path in the form scrcpy will understand
    if not windows_program_from_linux(scrcpy_path()):
        return path
    try:
        result = subprocess.run(["wslpath", "-w", path], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return path
    return result.stdout.decode().strip() or path


def scrcpy_environment():
    # scrcpy talks to the phone through adb. It is pointed at the same adb the collector uses, since
    # two different adb versions on one computer keep shutting each other's connection down.
    environment = dict(os.environ)
    adb = shutil.which(adb_path())
    if adb:
        environment["ADB"] = adb
        if windows_program_from_linux(scrcpy_path()):
            # WSL only hands a variable to a Windows program if WSLENV names it; /p turns the path into a Windows one
            names = [name for name in environment.get("WSLENV", "").split(":") if name and name.split("/")[0] != "ADB"]
            environment["WSLENV"] = ":".join(names + ["ADB/p"])
    return environment


def scrcpy_command(serial, video_path, version, seconds=None, sound=True):
    command = [
        scrcpy_path(), "-s", serial,
        "--record=" + path_for_scrcpy(video_path), "--record-format=mkv",
        # Nothing is shown or played on this computer, and nothing is sent to the phone
        "--no-playback", "--no-control",
        f"--max-size={MAX_SIZE}", f"--video-bit-rate={BIT_RATE}", f"--max-fps={MAX_FPS}"
    ]
    if version >= (3, 0):
        command.append("--no-window")
    if not sound:
        command.append("--no-audio")
    if seconds is not None:
        command.append(f"--time-limit={max(1, int(seconds))}")
    return command


def now_text():
    # Local time to the millisecond, the same form as the times in impressions.jsonl
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


class SessionRecorder:

    def __init__(self, serial, folder, seconds=None, sound=True):
        # seconds is the longest the recording may run (a backstop: if the program that started it dies,
        # the recording still ends). None means until stop() is called.
        self.serial = serial
        self.folder = folder
        self.seconds = seconds
        self.sound = sound
        self.version = None
        self.deadline = None
        self.parts = []
        self.problem = None
        self.wanted = False
        self.process = None
        self.thread = None
        # Set once the first file is being written, or it is known that it will not be
        self.settled = threading.Event()
        self.lock = threading.Lock()

    def record(self):
        # What the session record says about the recording
        return {
            "recorder": "scrcpy " + ".".join(str(number) for number in self.version) if self.version else None,
            "sound_asked_for": self.sound,
            "max_size": MAX_SIZE,
            "bit_rate": BIT_RATE,
            "max_fps": MAX_FPS,
            "problem": self.problem,
            "parts": [dict(part) for part in self.parts]
        }

    def save(self):
        # Kept on disk as it goes, so a recording that is cut off still has its start times
        with self.lock:
            with open(os.path.join(self.folder, RECORD_FILE), "w", encoding="utf-8") as file:
                json.dump(self.record(), file, indent=1)

    def end_helper_on_phone(self):
        # Ending scrcpy's helper on the phone makes scrcpy close the video file properly and exit, the
        # same as unplugging the phone would. Nothing running is not an error.
        try:
            run_adb(["-s", self.serial, "shell", f"pkill -f '{HELPER_ON_PHONE}'"], timeout=10)
        except RuntimeError:
            pass

    def start(self):
        # Begins recording and returns once the file is being written. Raises if it cannot record.
        self.version = scrcpy_version()
        os.makedirs(self.folder, exist_ok=True)
        # A recorder left over from a session that was killed would otherwise keep running beside this one
        self.end_helper_on_phone()
        self.deadline = time.time() + self.seconds if self.seconds is not None else None
        self.wanted = True
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        if not self.settled.wait(timeout=START_SECONDS):
            # scrcpy is running but has not said it is recording (its wording may have changed):
            # the time it was started is used as the start of the video
            if self.parts and self.parts[-1]["started_at"] is None:
                self.parts[-1]["started_at"] = self.parts[-1]["launched_at"]
                self.parts[-1]["start_time_from"] = "launch"
                self.save()
        if self.problem is not None:
            self.wanted = False
            raise RuntimeError(self.problem)

    def run(self):
        while self.wanted and len(self.parts) < PARTS_ALLOWED:
            remaining = None
            if self.deadline is not None:
                remaining = self.deadline - time.time()
                if remaining < 1:
                    break
            name = "recording.mkv" if not self.parts else f"recording_{len(self.parts) + 1}.mkv"
            part = {"file": name, "launched_at": now_text(), "started_at": None, "start_time_from": None, "ended_at": None, "end": None, "warnings": []}
            try:
                process = subprocess.Popen(
                    scrcpy_command(self.serial, os.path.join(self.folder, name), self.version, remaining, self.sound),
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    env=scrcpy_environment(), text=True, errors="replace"
                )
            except OSError as error:
                self.problem = f"scrcpy could not be started ({type(error).__name__}: {error})"
                break
            self.process = process
            self.parts.append(part)
            self.save()
            last_lines = collections.deque(maxlen=5)
            for line in process.stdout:
                line = line.strip()
                if not line:
                    continue
                last_lines.append(line)
                if part["started_at"] is None and "recording started" in line.lower():
                    # scrcpy says this when the first picture has arrived and the file is open
                    part["started_at"] = now_text()
                    part["start_time_from"] = "recorder"
                    self.save()
                    self.settled.set()
                elif re.match(r"(WARN|ERROR)\b", line) and self.wanted and len(part["warnings"]) < 10:
                    # Kept with the record: this is where a recording made without sound says so. What
                    # scrcpy says while it is being stopped on purpose is left out.
                    part["warnings"].append(line)
            code = process.wait()
            part["ended_at"] = now_text()
            if not self.wanted:
                part["end"] = "stopped"
            elif self.deadline is not None and time.time() >= self.deadline - 2:
                part["end"] = "time limit"
            else:
                part["end"] = f"ended by itself (exit code {code})"
            never_recorded = part["started_at"] is None
            if never_recorded and self.wanted:
                # Starting again would only fail the same way
                self.problem = "scrcpy ended without recording anything: " + (" | ".join(last_lines) or f"exit code {code}")
            self.save()
            if never_recorded or not self.wanted or part["end"] == "time limit":
                break
            print(f"The session recording stopped by itself ({part['end']}). Carrying on in a new file.")
            time.sleep(SECONDS_BETWEEN_PARTS)
        self.settled.set()

    def recording(self):
        # True while a file is being written
        return self.process is not None and self.process.poll() is None

    def stop(self):
        # Ends the recording, waits for the file to be closed and returns the record of it
        self.wanted = False
        process, thread = self.process, self.thread
        if process is not None and process.poll() is None:
            self.end_helper_on_phone()
            try:
                process.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                # Cut off. The .mkv can still be played, though jumping about in it is slower.
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=10)
        return self.record()


# Test code below
if __name__ == '__main__':
    # Records the phone by itself, for a recording of hand scrolling or a check that recording works
    from dotenv import load_dotenv
    load_dotenv()
    parser = argparse.ArgumentParser(description="Record everything a phone shows, for a person to code afterwards")
    parser.add_argument("--minutes", type=float, default=None, help="how long to record for (default: until Ctrl+C)")
    parser.add_argument("--serial", default=None, help="which phone, when several are plugged in (see adb devices)")
    parser.add_argument("--no-sound", action="store_true", help="record the picture only")
    args = parser.parse_args()
    try:
        ready = [serial for serial, state in list_phones() if state == "device"]
    except RuntimeError as error:
        print(error)
        quit(2)
    if args.serial:
        ready = [serial for serial in ready if serial == args.serial]
    if len(ready) != 1:
        print("No phone is ready." if not ready else "Several phones are plugged in; pick one with --serial: " + ", ".join(ready))
        quit(1)
    source_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    folder = os.path.join(source_dir, "Output", "recordings", f"{datetime.datetime.now():%Y%m%dat%H%M%S}_{ready[0][-4:]}")
    recorder = SessionRecorder(ready[0], folder, seconds=args.minutes * 60 if args.minutes else None, sound=not args.no_sound)
    try:
        recorder.start()
    except RuntimeError as error:
        print(error)
        quit(1)
    print("Recording to " + folder + ". Press Ctrl+C to stop.")
    try:
        while recorder.thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        print("Stopping the recording...")
    result = recorder.stop()
    for part in result["parts"]:
        print(f"  {part['file']}: {part['started_at']} to {part['ended_at']} ({part['end']})")
    if result["problem"]:
        print(result["problem"])
