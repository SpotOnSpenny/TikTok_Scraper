# Python Standard Library Dependencies
import json
import os
import random
import re
import struct
import subprocess
import time
import xml.etree.ElementTree as ElementTree

# External Dependency Imports
import cv2
import numpy

# Internal Dependency Imports
from tiktok_scraper.Core.stream import ScreenStream

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# A real Android phone, driven over USB with adb (Android platform-tools). The phone needs
# USB debugging switched on and this computer authorised on it. Nothing here uses the
# computer's mouse, keyboard or screen, so several phones can run at once, each from its
# own copy of the scraper.
#
# adb is found on the PATH, or at the location given in the ADB_PATH environment variable.

TIKTOK_PACKAGES = ["com.zhiliaoapp.musically", "com.ss.android.ugc.trill"]
RECORDING_ON_PHONE = "/sdcard/tiktok_scraper_ad.mp4"
UI_DUMP_ON_PHONE = "/sdcard/tiktok_scraper_ui.xml"
SWIPE_MILLISECONDS = 300
# Each swipe to the next video is drawn afresh within these limits, so that no two are the same line.
# Positions are shares of the screen's width and height. The start is kept above the caption (a swipe
# that began on the caption of a photo post did not move it) and left of the like and comment buttons
# on the right edge. The line usually leans left as it rises, as a right thumb's does.
SWIPE_START_X = (0.45, 0.70)
SWIPE_START_Y = (0.56, 0.68)
SWIPE_LENGTH = (0.40, 0.50)
SWIPE_LEAN = (-0.06, 0.02)
SWIPE_MILLISECONDS_RANGE = (220, 380)
# Android's number for 4 bytes per pixel in red, green, blue, alpha order
RGBA_8888 = 1
# Buttons that turn a pop-up away without agreeing to anything. A pop-up over the feed blocks every
# swipe (TikTok asks for contacts access when it starts, for one), so these are tapped when found.
# Nothing that grants, accepts or opens settings is ever tapped.
DISMISS_BUTTONS = ["don't allow", "not now", "no thanks", "skip", "later", "maybe later", "deny", "decline", "cancel", "close", "got it"]
# How long TikTok is given to come to the front after it is started, and then to load its feed
APP_START_SECONDS = 20
FEED_LOAD_SECONDS = 4


def parse_ui_dump(raw):
    # Turns the output of "uiautomator dump" into ([((left, top, right, bottom), text)], (width, height)):
    # every element on screen that carries text, and the size of the screen. Returns None if raw holds no dump.
    start = raw.find(b"<?xml")
    end = raw.rfind(b"</hierarchy>")
    if start < 0 or end < 0:
        return None
    try:
        root = ElementTree.fromstring(raw[start:end + len(b"</hierarchy>")])
    except ElementTree.ParseError:
        return None
    nodes = []
    width, height = 0, 0
    for node in root.iter("node"):
        match = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]", node.get("bounds") or "")
        if not match:
            continue
        left, top, right, bottom = [int(value) for value in match.groups()]
        width, height = max(width, right), max(height, bottom)
        text = (node.get("text") or "").strip()
        if text and right > left and bottom > top:
            nodes.append(((left, top, right, bottom), text))
    if width == 0 or height == 0:
        return None
    return nodes, (width, height)


def decode_raw_screenshot(raw):
    # "screencap" without -p sends the width, height and pixel format as 4-byte numbers, then (on
    # newer Android) one more number, then 4 bytes per pixel. Returns a BGR image, or None if raw is
    # not that.
    if len(raw) < 16:
        return None
    width, height, pixel_format = struct.unpack("<III", raw[:12])
    header = len(raw) - width * height * 4
    if pixel_format != RGBA_8888 or width == 0 or height == 0 or header not in (12, 16):
        return None
    pixels = numpy.frombuffer(raw, dtype=numpy.uint8, offset=header).reshape(height, width, 4)
    return cv2.cvtColor(pixels, cv2.COLOR_RGBA2BGR)


def adb_path():
    return os.environ.get("ADB_PATH") or "adb"


def run_adb(arguments, timeout=30):
    # Runs adb and returns what it printed, as bytes. Raises if adb reports a failure.
    try:
        result = subprocess.run([adb_path()] + list(arguments), capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise RuntimeError("adb was not found. Install Android platform-tools and add it to the PATH, or set ADB_PATH.")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"adb {' '.join(arguments)} did not answer within {timeout} seconds. Is the phone awake and still plugged in?")
    if result.returncode != 0:
        raise RuntimeError(f"adb {' '.join(arguments)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def list_phones():
    # Returns [(serial, state)] for every phone adb can see. state is "device" when ready,
    # "unauthorized" when the phone has not yet allowed this computer.
    lines = run_adb(["devices"]).decode(errors="replace").splitlines()
    phones = []
    for line in lines[1:]:
        parts = line.split()
        if len(parts) >= 2:
            phones.append((parts[0], parts[1]))
    return phones


def choose_phone(serial=None, ask=True):
    # Returns a PhoneDevice for the phone to use, or None if there is none ready.
    # serial picks a phone by its serial number (or the end of it). Without one, a single connected
    # phone is used; with several, the person is asked, unless ask is False.
    phones = list_phones()
    if len(phones) == 0:
        print("No phone found. Plug it in with USB debugging switched on and try again.")
        return None
    for index, (found, state) in enumerate(phones):
        print(f"{index} - Phone found: {found} ({state})")
    index = 0
    if serial:
        matches = [position for position, (found, _) in enumerate(phones) if found == serial or found.endswith(serial)]
        if len(matches) != 1:
            print(f"Phone {serial} is not connected." if not matches else f"More than one phone ends in {serial}.")
            return None
        index = matches[0]
    elif len(phones) > 1:
        if not ask:
            print("Several phones are connected. Say which one with its serial number.")
            return None
        answer = input("Which phone should be used? (Enter its index): \n")
        if not answer.isdigit() or int(answer) > len(phones) - 1:
            print("Phone not found. Please try again.")
            return None
        index = int(answer)
    serial, state = phones[index]
    if state != "device":
        print(f"Phone {serial} is '{state}'. Unlock it and accept the 'Allow USB debugging' prompt, then try again.")
        return None
    return PhoneDevice(serial)


def setting_is_on(name):
    # A setting in src/.env that is on unless it is given as 0, false, no or off. Left out or empty, it is on.
    return (os.environ.get(name) or "").strip().lower() not in ["0", "false", "no", "off"]


class PhoneDevice:

    def __init__(self, serial, swipe_seed=None):
        self.serial = serial
        # The swipes are drawn from a seeded generator, and the seed goes in the session record, so the
        # exact swipes of a session can be worked out again. None when swipes are not randomised.
        self.swipe_seed = None
        self.swipe_random = None
        # SWIPE_RANDOM=0 in src/.env goes back to the same straight swipe every time
        if setting_is_on("SWIPE_RANDOM"):
            self.swipe_seed = swipe_seed if swipe_seed is not None else random.SystemRandom().randrange(2 ** 32)
            self.swipe_random = random.Random(self.swipe_seed)
        self.size = None
        self.raw_screenshots = True
        # The installed TikTok app's package name, once looked up
        self.package = None
        # The live picture of the screen, once prepare() has started it
        self.stream = None
        # None until the first dump shows whether this phone can print it straight to adb
        self.dump_to_stdout = None

    def adb(self, *arguments, timeout=30):
        return run_adb(["-s", self.serial] + list(arguments), timeout=timeout)

    def shell(self, command, timeout=30):
        return self.adb("shell", command, timeout=timeout).decode(errors="replace").strip()

    def prepare(self):
        # Gets the phone from wherever it was left (asleep, on its lock screen, on the home screen, in
        # another app) to TikTok's feed, so that all a run needs is TikTok installed and no passcode.
        # Wake the screen and keep it on while the phone is plugged in
        self.shell("input keyevent KEYCODE_WAKEUP")
        self.shell("svc power stayon true")
        # The full screen size, so positions mean the same whether they come from a screenshot or from the
        # phone's text. Read before unlocking, which needs it to swipe a lock screen away.
        match = re.search(r"(\d+)x(\d+)", self.shell("wm size"))
        if match:
            self.size = (int(match.group(1)), int(match.group(2)))
        self.unlock()
        self.open_app()
        # Start the live picture of the screen, which is much quicker to look at than a screenshot.
        # PHONE_STREAM=0 in src/.env switches it off; screenshots are also the fallback if it fails.
        if setting_is_on("PHONE_STREAM"):
            self.stream = ScreenStream([adb_path(), "-s", self.serial])
            self.stream.start()

    def lock_screen_showing(self):
        return "isKeyguardShowing=true" in self.shell("dumpsys window | grep isKeyguardShowing")

    def unlock(self):
        # Clears a lock screen that needs no passcode. A PIN, pattern or password cannot be got past,
        # and should not be: the phone has to be set up with no passcode for unattended running.
        for attempt in range(2):
            if not self.lock_screen_showing():
                return
            self.shell("wm dismiss-keyguard")
            time.sleep(1)
            if attempt == 1 and self.lock_screen_showing() and self.size:
                # Some lock screens want a swipe up
                width, height = self.size
                self.shell(f"input swipe {width // 2} {(height * 4) // 5} {width // 2} {height // 5} 200")
                time.sleep(1)
        if self.lock_screen_showing():
            raise RuntimeError("The phone is locked and could not be opened. Set its screen lock to None (Settings > Security > Screen lock).")

    def tiktok_package(self):
        # The name of the TikTok app installed on this phone, or None
        if self.package is None:
            for package in TIKTOK_PACKAGES:
                try:
                    if self.shell(f"pm path {package}").startswith("package:"):
                        self.package = package
                        break
                except RuntimeError:
                    continue
        return self.package

    def app_in_front(self):
        package = self.tiktok_package()
        return package is not None and package in self.shell("dumpsys window | grep mCurrentFocus")

    def open_app(self):
        # Starts TikTok afresh, which lands it on the For You feed whatever it was showing before
        package = self.tiktok_package()
        if package is None:
            raise RuntimeError("TikTok is not installed on the phone.")
        self.shell(f"am force-stop {package}")
        self.shell(f"monkey -p {package} -c android.intent.category.LAUNCHER 1")
        for _ in range(APP_START_SECONDS):
            time.sleep(1)
            if self.app_in_front():
                break
        else:
            raise RuntimeError(f"TikTok did not come to the front within {APP_START_SECONDS} seconds.")
        # Give the feed a moment to load its first video
        time.sleep(FEED_LOAD_SECONDS)
        # A freshly started TikTok often opens with a pop-up or two; turn them away
        for _ in range(3):
            if self.dismiss_popup() is None:
                break
            time.sleep(1)

    def dismiss_popup(self):
        # Looks at the text on screen for a button that turns a pop-up away, and taps it.
        # Returns the button's words, or None if there was none (or the phone gave no text).
        found = self.read_text()
        if found is None:
            return None
        nodes, _ = found
        for (left, top, right, bottom), text in nodes:
            if text.strip().lower().replace("\u2019", "'") in DISMISS_BUTTONS:
                self.shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")
                print(f"Dismissed a pop-up: {text.strip()}")
                return text.strip()
        return None

    def close(self):
        # Leaves the phone as a person would: app closed, screen off. Each step is tried even if another
        # fails, since this also runs when the session is ending because the phone stopped answering.
        if self.stream is not None:
            self.stream.stop()
        steps = [
            f"am force-stop {self.package}" if self.package else None,
            "input keyevent KEYCODE_HOME",
            # Let the screen time out normally again, and turn it off now
            "svc power stayon false",
            "input keyevent KEYCODE_SLEEP"
        ]
        problem = None
        for step in steps:
            if step is None:
                continue
            try:
                self.shell(step)
            except RuntimeError as error:
                problem = problem or error
        if problem is not None:
            raise problem

    def read_frame(self):
        # The phone's screen as a BGR image. The uncompressed form is asked for first: the phone then
        # skips compressing the picture to PNG, which took most of the time. If a phone answers in a
        # form that is not understood, PNG is used for it from then on.
        if self.stream is not None:
            # The live picture, when there is one, needs no request to the phone at all
            image = self.stream.latest()
            if image is not None:
                self.size = (image.shape[1], image.shape[0])
                return image
        if self.raw_screenshots:
            image = decode_raw_screenshot(self.adb("exec-out", "screencap"))
            if image is None:
                self.raw_screenshots = False
        if not self.raw_screenshots:
            png = self.adb("exec-out", "screencap", "-p")
            image = cv2.imdecode(numpy.frombuffer(png, dtype=numpy.uint8), cv2.IMREAD_COLOR)
        if image is None:
            raise RuntimeError(f"Could not read a screenshot from phone {self.serial}")
        self.size = (image.shape[1], image.shape[0])
        return image

    def read_text(self):
        # The text Android reports for what is on screen, with where each piece sits: exact, and no
        # image to analyse. Returns (nodes, screen size) as parse_ui_dump does, or None when the phone
        # gives no dump (it can fail while the screen will not hold still), so the caller can fall
        # back to reading a screenshot.
        try:
            found = None
            if self.dump_to_stdout is not False:
                raw = self.adb("exec-out", "uiautomator", "dump", "/dev/tty", timeout=20)
                found = parse_ui_dump(raw)
                if found is not None:
                    self.dump_to_stdout = True
                elif b"ERROR" in raw:
                    # The phone could not take a dump this time (the screen would not hold still)
                    return None
                elif self.dump_to_stdout is None:
                    # This phone does not print the dump directly; write it to a file and read that from now on
                    self.dump_to_stdout = False
            if self.dump_to_stdout is False:
                # The old file is removed first: a dump that fails writes nothing, and the file from an
                # earlier screen must not be read as if it were this one
                self.shell(f"rm -f {UI_DUMP_ON_PHONE}")
                if "dumped to" not in self.shell(f"uiautomator dump {UI_DUMP_ON_PHONE}", timeout=20).lower():
                    return None
                found = parse_ui_dump(self.adb("exec-out", "cat", UI_DUMP_ON_PHONE, timeout=20))
        except RuntimeError:
            return None
        if found is None:
            return None
        nodes, dumped_size = found
        # The dump leaves out the system bar at the bottom, so use the full screen size when it is known
        return nodes, self.size or dumped_size

    def swipe_up(self):
        # Drags upwards to bring the next video on. Returns what was sent, for the log.
        if self.size is None:
            self.read_frame()
        width, height = self.size
        if self.swipe_random is None:
            # The same swipe every time: from three quarters of the way down to one quarter, in the middle
            x = x_end = width // 2
            y_start = (height * 3) // 4
            y_end = height // 4
            duration = SWIPE_MILLISECONDS
        else:
            draw = self.swipe_random.uniform
            x = round(width * draw(*SWIPE_START_X))
            y_start = round(height * draw(*SWIPE_START_Y))
            y_end = round(y_start - height * draw(*SWIPE_LENGTH))
            x_end = round(x + width * draw(*SWIPE_LEAN))
            duration = round(draw(*SWIPE_MILLISECONDS_RANGE))
        self.shell(f"input swipe {x} {y_start} {x_end} {y_end} {duration}")
        return {"x": x, "y_start": y_start, "x_end": x_end, "y_end": y_end, "duration_ms": duration}

    def trim(self):
        # Memory trimming is an emulator feature; a phone looks after itself
        pass

    def refresh(self):
        print("Refreshing feed")
        if not self.app_in_front():
            # TikTok has closed or something else has come to the front: start it again
            print("TikTok is not in front. Starting it again.")
            self.open_app()
            return
        if self.dismiss_popup() is not None:
            # A pop-up was what was in the way; with it gone there is nothing to go back from
            return
        self.shell("input keyevent KEYCODE_BACK")

    def record_ad(self, folder, seconds):
        # Record the phone's screen on the phone, then copy the video over. No sound is recorded.
        video_path = os.path.join(folder, "ad.mp4")
        # The live picture uses the phone's screen recorder too, so it is stopped for the recording
        if self.stream is not None:
            self.stream.stop()
        try:
            self.shell(f"screenrecord --time-limit {int(seconds)} --bit-rate 4000000 {RECORDING_ON_PHONE}", timeout=seconds + 30)
            # Copied through adb's output, not "adb pull", so that no file path is handed to adb: the
            # Windows adb.exe can then be used from WSL, where it would not understand a Linux path
            with open(video_path, "wb") as file:
                file.write(self.adb("exec-out", "cat", RECORDING_ON_PHONE, timeout=180))
            self.shell(f"rm {RECORDING_ON_PHONE}")
        finally:
            if self.stream is not None:
                self.stream.start()
        return {"video_path": video_path}

    def public_network(self):
        # Where the internet sees the phone's own connection: {"ip", "city", "region", "country", "org"},
        # or None if it cannot be looked up. This is the network TikTok sees, which need not be the
        # computer's. The phone has no curl or wget, so the request is made with nc, over plain HTTP.
        request = "GET /json/?fields=status,countryCode,regionName,city,org,as,query HTTP/1.0\\r\\nHost: ip-api.com\\r\\nConnection: close\\r\\n\\r\\n"
        try:
            answer = self.shell(f"printf '{request}' | nc -w 8 ip-api.com 80", timeout=25)
            details = json.loads(answer.splitlines()[-1])
        except (RuntimeError, ValueError, IndexError):
            return None
        if details.get("status") != "success":
            return None
        return {
            "ip": details.get("query"), "city": details.get("city"), "region": details.get("regionName"),
            "country": details.get("countryCode"), "org": details.get("as") or details.get("org")
        }

    def describe(self):
        # What the session record should say about this phone. Anything that cannot be read is None.
        details = {"device_kind": "phone", "serial": self.serial, "swipe_seed": self.swipe_seed}
        for key, command in [
            ("model", "getprop ro.product.model"),
            ("manufacturer", "getprop ro.product.manufacturer"),
            ("android_version", "getprop ro.build.version.release"),
            ("screen_size", "wm size")
        ]:
            try:
                details[key] = self.shell(command) or None
            except RuntimeError:
                details[key] = None
        details["tiktok_package"] = None
        details["tiktok_version"] = None
        for package in TIKTOK_PACKAGES:
            try:
                match = re.search(r"versionName=(\S+)", self.shell(f"dumpsys package {package}"))
            except RuntimeError:
                match = None
            if match:
                details["tiktok_package"] = package
                details["tiktok_version"] = match.group(1)
                break
        return details


# Test code below
if __name__ == '__main__':
    # Quick check of a connected phone: prints its details, saves one screenshot and swipes once
    phone = choose_phone()
    if phone is not None:
        phone.prepare()
        print(phone.describe())
        cv2.imwrite("phone_check.jpg", phone.read_frame())
        print("Saved phone_check.jpg, now swiping once:", phone.swipe_up())
