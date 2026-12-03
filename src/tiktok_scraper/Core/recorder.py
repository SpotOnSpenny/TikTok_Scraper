# Python Standard Library Dependencies
import argparse
import atexit
import collections
import datetime
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time

# Internal Dependency Imports
from tiktok_scraper.Core.phone import adb_path, run_adb, choose_phone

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
# How long to wait for scrcpy to say it is recording before taking the time it was started as the start of the video
START_SECONDS = 20
# How much longer than that scrcpy may take to be started at all, before the recording is given up on
SLOW_START_SECONDS = 10
# How long scrcpy is given to close the file after being asked to stop, before it is cut off
STOP_SECONDS = 15
# If scrcpy ends by itself (the phone dropped off USB for a moment) the recording goes on in a new
# file, up to this many files a session
PARTS_ALLOWED = 6
SECONDS_BETWEEN_PARTS = 2
# Once a file has been recorded, a new start that records nothing (the phone is still off USB) is tried
# again, waiting twice as long each time up to the longest wait. After this many tries in a row, about
# six minutes in all, the recording is given up on.
RESTART_TRIES_ALLOWED = 10
LONGEST_SECONDS_BETWEEN_TRIES = 60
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
    except OSError as error:
        # It is there but will not run, such as a Windows .exe on a computer that cannot run one
        raise RuntimeError(f"scrcpy ({scrcpy_path()}) could not be run: {type(error).__name__}: {error}. Check SCRCPY_PATH.")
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


def own_group():
    # The settings that start scrcpy outside this program's group in the terminal. Ctrl+C goes to every
    # program in that group at once, so scrcpy would exit before it was asked to and look as if it had
    # died. Kept out of the group, it is only ever ended by stop().
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)}
    return {"start_new_session": True}


def write_json_safely(path, data):
    # Written to a second file which then takes the place of the first in one step. Whatever is reading
    # the file (the rater page), and a program killed half way through, see the old file or the new one
    # and never half of one.
    temporary = path + ".tmp"
    try:
        with open(temporary, "w", encoding="utf-8") as file:
            json.dump(data, file, indent=1)
            file.flush()
            os.fsync(file.fileno())
        for attempt in range(5):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                # Windows refuses while another program has the file open, which lasts a moment
                if attempt == 4:
                    raise
                time.sleep(0.1)
    except Exception:
        try:
            os.remove(temporary)
        except OSError:
            pass
        raise


class SessionRecorder:

    def __init__(self, serial, folder, seconds=None, sound=True, clock=time.time, pause=None):
        # seconds is the longest the recording may run (a backstop: if the program that started it dies,
        # the recording still ends). None means until stop() is called.
        # clock and pause are only given by tests: clock() tells the time as time.time does, and
        # pause(seconds) is the wait between one try at recording and the next.
        self.serial = serial
        self.folder = folder
        self.seconds = seconds
        self.sound = sound
        self.clock = clock
        # Set by stop(), which also ends a wait between tries early
        self.stopping = threading.Event()
        self.pause = pause or self.stopping.wait
        self.version = None
        self.deadline = None
        self.parts = []
        self.problem = None
        self.wanted = False
        self.process = None
        self.thread = None
        # The part scrcpy is writing now, and whether that part has begun to record
        self.current = None
        self.part_recording = False
        # True once any part has recorded
        self.has_recorded = False
        # New starts, after the first file, that recorded nothing: how many in all (they leave no part
        # behind) and how many in a row
        self.failed_restarts = 0
        self.restart_tries = 0
        # True if scrcpy had to be ended by force, so its file may not have been finished off
        self.cut_off = False
        # True once start() has said whether the recording began
        self.start_answered = False
        # Set once the first file is being written, or it is known that it will not be
        self.settled = threading.Event()
        # Held to change or read anything above: the recording thread, the one that waits for a start
        # time and whoever calls stop() all do
        self.lock = threading.RLock()

    def as_record(self):
        # What the session record says about the recording
        with self.lock:
            return {
                "recorder": "scrcpy " + ".".join(str(number) for number in self.version) if self.version else None,
                "sound_asked_for": self.sound,
                "max_size": MAX_SIZE,
                "bit_rate": BIT_RATE,
                "max_fps": MAX_FPS,
                "problem": self.problem,
                "failed_restarts": self.failed_restarts,
                "parts": [dict(part, warnings=list(part["warnings"])) for part in self.parts]
            }

    def save(self):
        # Kept on disk as it goes, so a recording that is cut off still has its start times
        with self.lock:
            write_json_safely(os.path.join(self.folder, RECORD_FILE), self.as_record())

    def end_helper_on_phone(self):
        # Ending scrcpy's helper on the phone makes scrcpy close the video file properly and exit, the
        # same as unplugging the phone would. Returns None, or what went wrong in words. The phone's
        # answer ends in a number: 0 when a helper was ended and 1 when none was running, which is not a fault.
        try:
            answer = run_adb(["-s", self.serial, "shell", f"pkill -f '{HELPER_ON_PHONE}'; echo ended:$?"], timeout=10).decode(errors="replace")
        except RuntimeError as error:
            return str(error)
        match = re.search(r"ended:(\d+)", answer)
        if match and match.group(1) in ["0", "1"]:
            return None
        return "the phone answered " + (" ".join(answer.split())[:200] or "nothing")

    def start(self):
        # Begins recording and returns once the file is being written. Raises if it cannot record.
        self.version = scrcpy_version()
        os.makedirs(self.folder, exist_ok=True)
        # A recorder left over from a session that was killed would otherwise keep running beside this one
        warning = self.end_helper_on_phone()
        if warning:
            print("Could not check the phone for a recording left running: " + warning)
        self.deadline = self.clock() + self.seconds if self.seconds is not None else None
        self.wanted = True
        # Ctrl+C does not end scrcpy (see own_group), so it is stopped when this program ends, however that comes about
        atexit.register(self.stop)
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()
        # Settled when scrcpy says it is recording, when it has run for START_SECONDS without saying so
        # (see mark_started), or when it has failed
        settled = self.settled.wait(timeout=START_SECONDS + SLOW_START_SECONDS)
        with self.lock:
            self.start_answered = True
            problem = self.problem
        if problem is None and not settled:
            problem = f"scrcpy was too slow to start: it was not recording after {START_SECONDS + SLOW_START_SECONDS:.0f} seconds."
        if problem is not None:
            self.stop()
            raise RuntimeError(problem)

    def mark_started(self, part, source):
        # Sets when a part's video begins. source is "recorder" when scrcpy has just said the file is open.
        # It is "launch" when scrcpy has said nothing for START_SECONDS (its wording may have changed) and
        # the time it was started is used instead. That guess is early by however long scrcpy took to get
        # going, so if scrcpy does say so afterwards, its time takes the guess's place.
        resumed = False
        try:
            with self.lock:
                if part is not self.current:
                    return
                if source == "launch":
                    if self.part_recording:
                        return
                    part["started_at"] = part["launched_at"]
                elif part["start_time_from"] == "recorder":
                    return
                else:
                    part["started_at"] = now_text()
                part["start_time_from"] = source
                self.part_recording = True
                self.has_recorded = True
                resumed = self.restart_tries > 0
                self.restart_tries = 0
                self.save()
        finally:
            self.settled.set()
        if resumed:
            print("The session recording is going again, in " + part["file"] + ".")

    def guess_start(self, part):
        # Run START_SECONDS after a part's scrcpy was started. If writing the record fails here, the
        # recording thread meets the same fault the next time it writes, and reports it.
        try:
            self.mark_started(part, "launch")
        except Exception:
            pass

    def run(self):
        # The recording thread. If it ends for any reason but being stopped or reaching the time limit,
        # the reason is kept as the problem and said once, so that a recording never just goes quiet.
        try:
            reason = self.record_parts()
        except Exception as error:
            reason = f"the recorder itself failed ({type(error).__name__}: {error})"
            try:
                self.abandon_part()
            except Exception:
                pass
        if reason is not None:
            with self.lock:
                self.problem = reason
                self.wanted = False
                # Until start() has answered, it is start() that passes the problem on
                say = self.start_answered
            try:
                self.save()
            except Exception:
                # Writing the record may be the very thing that failed
                pass
            if say:
                print("The session recording has stopped: " + reason)
        self.settled.set()

    def record_parts(self):
        # Records one file after another until the recording is stopped or its time is up. Returns None
        # for those two, and otherwise the reason the recording has ended for good.
        wait = SECONDS_BETWEEN_PARTS
        while True:
            with self.lock:
                if not self.wanted:
                    return None
            remaining = None
            if self.deadline is not None:
                remaining = self.deadline - self.clock()
                if remaining < 1:
                    return None
            name = "recording.mkv" if not self.parts else f"recording_{len(self.parts) + 1}.mkv"
            command = scrcpy_command(self.serial, os.path.join(self.folder, name), self.version, remaining, self.sound)
            environment = scrcpy_environment()
            part = {"file": name, "launched_at": now_text(), "started_at": None, "start_time_from": None, "ended_at": None, "end": None, "exit_code": None, "warnings": []}
            try:
                process = subprocess.Popen(
                    command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                    env=environment, text=True, errors="replace", **own_group()
                )
            except OSError as error:
                return f"scrcpy could not be started ({type(error).__name__}: {error})"
            with self.lock:
                wanted = self.wanted
                if wanted:
                    self.process = process
                    self.current = part
                    self.part_recording = False
                    self.parts.append(part)
                    self.save()
            if not wanted:
                # stop() was called while this scrcpy was being started and saw only the one before it,
                # so this one is ended here. It has had no time to record anything.
                self.cut_off_process(process)
                self.end_helper_on_phone()
                return None
            # If scrcpy says nothing about recording, the time it was started is taken as the start
            timer = threading.Timer(START_SECONDS, self.guess_start, args=(part,))
            timer.daemon = True
            timer.start()
            last_lines = collections.deque(maxlen=5)
            try:
                for line in process.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    last_lines.append(line)
                    if "recording started" in line.lower():
                        # scrcpy says this when the first picture has arrived and the file is open
                        self.mark_started(part, "recorder")
                    elif re.match(r"(WARN|ERROR)\b", line) and self.wanted and len(part["warnings"]) < 10:
                        # Kept with the record: this is where a recording made without sound says so. What
                        # scrcpy says while it is being stopped on purpose is left out.
                        with self.lock:
                            part["warnings"].append(line)
                code = process.wait()
            finally:
                timer.cancel()
            said = " | ".join(last_lines) or f"exit code {code}"
            with self.lock:
                wanted = self.wanted
                recorded = self.part_recording
                self.current = None
                part["ended_at"] = now_text()
                part["exit_code"] = code
                if not wanted:
                    # "stopped" is scrcpy closing the file itself when asked. Cut off, the file may not have
                    # been finished off: it still plays, though jumping about in it is slower.
                    part["end"] = "cut off" if self.cut_off else "stopped"
                elif self.deadline is not None and self.clock() >= self.deadline - 2:
                    part["end"] = "time limit"
                else:
                    part["end"] = f"ended by itself (exit code {code})"
                ended_early = wanted and part["end"] != "time limit"
                # A new start that recorded nothing, after a file that did record
                failed_restart = ended_early and not recorded and self.has_recorded
                if failed_restart:
                    # It leaves no part behind, and the next try uses its file name again
                    self.parts.remove(part)
                    self.failed_restarts += 1
                    self.restart_tries += 1
                self.save()
            if not ended_early:
                return None
            if failed_restart:
                # The phone may only be off USB for a while, so this is tried again, but not for ever
                if self.restart_tries >= RESTART_TRIES_ALLOWED:
                    return f"scrcpy ended by itself and could not be started again in {self.restart_tries} tries: {said}"
                wait = min(wait * 2, LONGEST_SECONDS_BETWEEN_TRIES)
            elif not recorded:
                # The first file: starting again would only fail the same way
                return "scrcpy ended without recording anything: " + said
            elif len(self.parts) >= PARTS_ALLOWED:
                return f"scrcpy ended by itself {len(self.parts)} times, which is as many files as one session may have"
            else:
                wait = SECONDS_BETWEEN_PARTS
            if self.deadline is not None and self.deadline - self.clock() - wait < 1:
                # The time limit would come before another file could be started
                return f"scrcpy ended by itself and could not be started again before the time limit: {said}" if failed_restart else None
            if not failed_restart:
                print(f"The session recording stopped by itself ({part['end']}). Carrying on in a new file.")
            elif self.restart_tries == 1:
                print(f"The session recording could not be started again ({said}). Trying again, waiting longer each time.")
            self.pause(wait)

    def is_recording(self):
        # True while a file is being written
        return self.process is not None and self.process.poll() is None

    def cut_off_process(self, process):
        # Ends a scrcpy by force
        self.cut_off = True
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()

    def abandon_part(self):
        # For when the recording thread itself has failed: scrcpy must not be left running with nothing
        # reading what it says
        process = self.process
        if process is None or process.poll() is not None:
            return
        self.cut_off_process(process)
        with self.lock:
            if self.current is not None:
                self.current.update({"ended_at": now_text(), "end": "cut off", "exit_code": process.poll()})
                self.current = None

    def stop(self):
        # Ends the recording, waits for the file to be closed and returns the record of it. Calling it
        # again, or when nothing is recording, does no harm.
        with self.lock:
            # From here the recording thread starts nothing new, and ends a scrcpy it was in the middle of starting
            self.wanted = False
        self.stopping.set()
        atexit.unregister(self.stop)
        process, thread = self.process, self.thread
        if process is not None and process.poll() is None:
            warning = self.end_helper_on_phone()
            with self.lock:
                if warning and self.current is not None:
                    self.current["warnings"].append("Could not ask the phone to end the recording: " + warning)
            try:
                process.wait(timeout=STOP_SECONDS)
            except subprocess.TimeoutExpired:
                self.cut_off_process(process)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=10)
        return self.as_record()


# Test code below
if __name__ == '__main__':
    # Records the phone by itself, for a recording of hand scrolling or a check that recording works
    from dotenv import load_dotenv
    load_dotenv()
    parser = argparse.ArgumentParser(description="Record everything a phone shows, for a person to code afterwards")
    parser.add_argument("--minutes", type=float, default=None, help="how long to record for (default: until Ctrl+C)")
    parser.add_argument("--serial", default=None, help="which phone, when several are plugged in (see adb devices): its serial number or the end of it")
    parser.add_argument("--no-sound", action="store_true", help="record the picture only")
    args = parser.parse_args()
    try:
        # The phone is chosen as the collector chooses it. Nothing is asked, and nothing is sent to the
        # phone; when no phone is chosen, the reason has been printed.
        phone = choose_phone(args.serial, ask=False)
    except RuntimeError as error:
        print(error)
        quit(2)
    if phone is None:
        quit(1)

    def interrupt(number, frame):
        raise KeyboardInterrupt

    # Closing the terminal, or the program being told to end, stops the recording as Ctrl+C does.
    # scrcpy would otherwise carry on by itself, with no time limit if no --minutes was given.
    for name in ["SIGTERM", "SIGHUP"]:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), interrupt)
    source_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    folder = os.path.join(source_dir, "Output", "recordings", f"{datetime.datetime.now():%Y%m%dat%H%M%S}_{phone.serial[-4:]}")
    recorder = SessionRecorder(phone.serial, folder, seconds=args.minutes * 60 if args.minutes else None, sound=not args.no_sound)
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
    # A recording that ended with a problem has already said so (see run)
