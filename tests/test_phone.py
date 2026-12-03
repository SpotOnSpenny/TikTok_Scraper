# Python Standard Library Dependencies
import subprocess
from unittest import mock

# External Dependency Imports
import cv2
import numpy
import pytest

# Internal Dependency Imports
from tiktok_scraper.Core import phone

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# Checks the adb commands the phone device sends, with adb itself replaced by a stand-in.


class FakeAdb:
    # Records every adb call and answers from a table of {words in the command: output}

    def __init__(self, answers=None):
        self.calls = []
        self.answers = answers or {}

    def __call__(self, command, capture_output=True, timeout=None):
        arguments = command[1:]
        self.calls.append(arguments)
        text = " ".join(arguments)
        for key, output in self.answers.items():
            if key in text:
                if isinstance(output, Exception):
                    raise output
                return subprocess.CompletedProcess(command, 0, stdout=output, stderr=b"")
        return subprocess.CompletedProcess(command, 0, stdout=b"", stderr=b"")


class FakeStream:
    # Stands in for the live picture: remembers being started and stopped, and gives a scripted image

    def __init__(self, command):
        self.command = command
        self.events = []
        self.image = None

    def start(self):
        self.events.append("start")

    def stop(self):
        self.events.append("stop")

    def latest(self, wait=3.0):
        return self.image


@pytest.fixture
def adb(monkeypatch):
    # A phone that is unlocked, has TikTok installed, and shows it in front once started
    fake = FakeAdb({
        "pm path com.zhiliaoapp.musically": b"package:/data/app/tiktok/base.apk\n",
        "grep mCurrentFocus": b"  mCurrentFocus=Window{ab03802 u0 com.zhiliaoapp.musically/com.ss.android.ugc.aweme.splash.SplashActivity}\n",
        "grep isKeyguardShowing": b"    isKeyguardShowing=false\n",
    })
    monkeypatch.setattr(phone.subprocess, "run", fake)
    monkeypatch.setattr(phone, "ScreenStream", FakeStream)
    monkeypatch.setattr(phone.time, "sleep", lambda seconds: None)
    monkeypatch.delenv("ADB_PATH", raising=False)
    monkeypatch.delenv("PHONE_STREAM", raising=False)
    return fake


def screenshot_png(width, height):
    ok, png = cv2.imencode(".png", numpy.full((height, width, 3), 90, dtype=numpy.uint8))
    return png.tobytes()


def test_list_phones(adb):
    adb.answers["devices"] = b"List of devices attached\nR58M12ABCDE\tdevice\nZY22XYZ987\tunauthorized\n\n"
    assert phone.list_phones() == [("R58M12ABCDE", "device"), ("ZY22XYZ987", "unauthorized")]


def test_choose_phone_with_one_ready_phone(adb):
    adb.answers["devices"] = b"List of devices attached\nR58M12ABCDE\tdevice\n"
    assert phone.choose_phone().serial == "R58M12ABCDE"


def test_choose_phone_refuses_an_unauthorised_phone(adb):
    adb.answers["devices"] = b"List of devices attached\nR58M12ABCDE\tunauthorized\n"
    assert phone.choose_phone() is None


def test_choose_phone_with_none_connected(adb):
    adb.answers["devices"] = b"List of devices attached\n\n"
    assert phone.choose_phone() is None


def test_choose_between_two_phones(adb, monkeypatch):
    adb.answers["devices"] = b"List of devices attached\nAAAA1111\tdevice\nBBBB2222\tdevice\n"
    monkeypatch.setattr("builtins.input", lambda prompt: "1")
    assert phone.choose_phone().serial == "BBBB2222"


def raw_screenshot(width, height, header_bytes=16, pixel_format=1):
    # A screen that is pure red, in the form "screencap" sends without -p
    import struct
    pixels = numpy.zeros((height, width, 4), dtype=numpy.uint8)
    pixels[:, :, 0] = 255
    pixels[:, :, 3] = 255
    header = struct.pack("<III", width, height, pixel_format) + b"\x00" * (header_bytes - 12)
    return header + pixels.tobytes()


def test_choose_phone_by_serial_or_its_last_characters(adb):
    adb.answers["devices"] = b"List of devices attached\nAAAA1111\tdevice\nBBBB2222\tdevice\n"
    assert phone.choose_phone("BBBB2222").serial == "BBBB2222"
    assert phone.choose_phone("1111").serial == "AAAA1111"
    assert phone.choose_phone("CCCC3333") is None


def test_choose_phone_does_not_ask_when_nobody_is_there(adb, monkeypatch):
    adb.answers["devices"] = b"List of devices attached\nAAAA1111\tdevice\nBBBB2222\tdevice\n"
    monkeypatch.setattr("builtins.input", lambda prompt: pytest.fail("nobody should be asked"))
    assert phone.choose_phone(ask=False) is None
    adb.answers["devices"] = b"List of devices attached\nAAAA1111\tdevice\n"
    assert phone.choose_phone(ask=False).serial == "AAAA1111"


@pytest.mark.parametrize("header_bytes", [12, 16])
def test_read_frame_uses_the_uncompressed_screenshot(adb, header_bytes):
    adb.answers["screencap"] = raw_screenshot(108, 240, header_bytes)
    device = phone.PhoneDevice("R58M12ABCDE")
    image = device.read_frame()
    assert image.shape == (240, 108, 3)
    # Red on the phone is red in the image (OpenCV keeps blue first)
    assert image[0, 0].tolist() == [0, 0, 255]
    assert device.size == (108, 240)
    assert adb.calls == [["-s", "R58M12ABCDE", "exec-out", "screencap"]]


def test_read_frame_falls_back_to_png_and_stays_there(adb):
    # This phone answers the uncompressed request with something else; the PNG request works
    adb.answers["screencap -p"] = screenshot_png(1080, 2400)
    adb.answers["screencap"] = raw_screenshot(108, 240, pixel_format=4)
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.read_frame().shape == (2400, 1080, 3)
    assert device.read_frame().shape == (2400, 1080, 3)
    assert [call[2:] for call in adb.calls] == [["exec-out", "screencap"], ["exec-out", "screencap", "-p"], ["exec-out", "screencap", "-p"]]


@pytest.mark.parametrize("raw", [b"", b"short", b"\x00" * 40])
def test_decode_raw_screenshot_is_none_for_anything_else(raw):
    assert phone.decode_raw_screenshot(raw) is None


def test_read_frame_raises_on_rubbish(adb):
    adb.answers["screencap"] = b"not a screenshot of either kind"
    with pytest.raises(RuntimeError):
        phone.PhoneDevice("R58M12ABCDE").read_frame()


@pytest.mark.parametrize("value, on", [
    (None, True), ("", True), ("1", True), ("yes", True), ("anything else", True),
    ("0", False), ("false", False), ("No", False), (" OFF ", False),
])
def test_a_setting_is_on_unless_it_is_switched_off(monkeypatch, value, on):
    # One rule for every on/off setting, so that SWIPE_RANDOM and PHONE_STREAM are switched off the same way
    if value is None:
        monkeypatch.delenv("SOME_SETTING", raising=False)
    else:
        monkeypatch.setenv("SOME_SETTING", value)
    assert phone.setting_is_on("SOME_SETTING") is on


@pytest.mark.parametrize("value, random_swipes, live_picture", [(None, True, True), ("off", False, False)])
def test_swipes_and_the_live_picture_are_both_switched_by_that_rule(adb, monkeypatch, value, random_swipes, live_picture):
    for name in ["SWIPE_RANDOM", "PHONE_STREAM"]:
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    assert (device.swipe_seed is not None) is random_swipes
    assert (device.stream is not None) is live_picture


def test_fixed_swipe_goes_to_this_phone_in_the_middle_of_its_screen(adb, monkeypatch):
    monkeypatch.setenv("SWIPE_RANDOM", "0")
    device = phone.PhoneDevice("R58M12ABCDE")
    device.size = (1080, 2400)
    assert device.swipe_seed is None
    assert device.swipe_up() == {"x": 540, "y_start": 1800, "x_end": 540, "y_end": 600, "duration_ms": 300}
    assert adb.calls[-1] == ["-s", "R58M12ABCDE", "shell", "input swipe 540 1800 540 600 300"]


def test_swipe_reads_the_screen_size_first_if_it_is_not_known(adb, monkeypatch):
    monkeypatch.setenv("SWIPE_RANDOM", "0")
    adb.answers["screencap"] = raw_screenshot(720, 1600)
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.swipe_up()["x"] == 360
    assert adb.calls[-1][-1] == "input swipe 360 1200 360 400 300"


def test_swipes_vary_and_stay_clear_of_the_buttons_and_the_caption(adb, monkeypatch):
    monkeypatch.delenv("SWIPE_RANDOM", raising=False)
    device = phone.PhoneDevice("R58M12ABCDE", swipe_seed=7)
    device.size = (1080, 2400)
    swipes = [device.swipe_up() for _ in range(300)]
    assert len({tuple(swipe.values()) for swipe in swipes}) > 290, "the swipes should not repeat"
    for swipe in swipes:
        # Left of the like, comment and share buttons on the right edge, and not at the left edge either
        assert 0.44 * 1080 <= swipe["x"] <= 0.71 * 1080
        assert 0.38 * 1080 <= swipe["x_end"] <= 0.73 * 1080
        # Starts above the caption and the navigation bar, and travels far enough to bring the next video on
        assert 0.55 * 2400 <= swipe["y_start"] <= 0.69 * 2400
        assert 0.39 * 2400 <= swipe["y_start"] - swipe["y_end"] <= 0.51 * 2400
        assert swipe["y_end"] >= 0.05 * 2400
        assert 220 <= swipe["duration_ms"] <= 380
    # What is logged is exactly what was sent to the phone
    last = swipes[-1]
    assert adb.calls[-1][-1] == f"input swipe {last['x']} {last['y_start']} {last['x_end']} {last['y_end']} {last['duration_ms']}"


def test_the_seed_gives_the_same_swipes_again_and_is_in_the_record(adb, monkeypatch):
    monkeypatch.delenv("SWIPE_RANDOM", raising=False)
    first, second, other = (phone.PhoneDevice("R58M12ABCDE", swipe_seed=seed) for seed in (11, 11, 12))
    for device in (first, second, other):
        device.size = (1080, 2400)
    first_swipes = [first.swipe_up() for _ in range(5)]
    assert first_swipes == [second.swipe_up() for _ in range(5)]
    assert first_swipes != [other.swipe_up() for _ in range(5)]
    assert first.describe()["swipe_seed"] == 11
    # With no seed given, each session draws its own
    assert phone.PhoneDevice("R58M12ABCDE").swipe_seed != phone.PhoneDevice("R58M12ABCDE").swipe_seed


def test_refresh_presses_back_and_trim_does_nothing(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.trim()
    assert adb.calls == []
    device.refresh()
    assert adb.calls[-1][-1] == "input keyevent KEYCODE_BACK"
    assert not any("monkey" in call[-1] for call in adb.calls)


def test_record_ad_records_copies_and_cleans_up(adb, tmp_path):
    adb.answers["cat /sdcard/tiktok_scraper_ad.mp4"] = b"video bytes"
    device = phone.PhoneDevice("R58M12ABCDE")
    result = device.record_ad(str(tmp_path), 20)
    assert result == {"video_path": str(tmp_path / "ad.mp4")}
    assert (tmp_path / "ad.mp4").read_bytes() == b"video bytes"
    commands = [" ".join(call[2:]) for call in adb.calls]
    assert commands == [
        "shell screenrecord --time-limit 20 --bit-rate 4000000 /sdcard/tiktok_scraper_ad.mp4",
        "exec-out cat /sdcard/tiktok_scraper_ad.mp4",
        "shell rm /sdcard/tiktok_scraper_ad.mp4"
    ]


def shell_commands(adb):
    return [call[-1] for call in adb.calls if call[2] == "shell"]


def test_prepare_wakes_the_phone_and_starts_tiktok_afresh(adb):
    adb.answers["wm size"] = b"Physical size: 1080x2280\n"
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    commands = shell_commands(adb)
    assert commands[:2] == ["input keyevent KEYCODE_WAKEUP", "svc power stayon true"]
    assert "am force-stop com.zhiliaoapp.musically" in commands
    start = commands.index("monkey -p com.zhiliaoapp.musically -c android.intent.category.LAUNCHER 1")
    assert commands.index("am force-stop com.zhiliaoapp.musically") < start
    assert device.size == (1080, 2280)
    # The live picture is only started once TikTok is in front
    assert device.stream.events == ["start"]


def test_close_closes_the_app_and_turns_the_screen_off(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    adb.calls.clear()
    device.close()
    assert shell_commands(adb) == ["am force-stop com.zhiliaoapp.musically", "input keyevent KEYCODE_HOME", "svc power stayon false", "input keyevent KEYCODE_SLEEP"]
    assert device.stream.events == ["start", "stop"]


def test_close_tries_every_step_even_when_the_phone_has_stopped_answering(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    adb.calls.clear()
    adb.answers["am force-stop"] = RuntimeError("device offline")
    with pytest.raises(RuntimeError):
        device.close()
    assert shell_commands(adb)[-1] == "input keyevent KEYCODE_SLEEP"


def test_a_lock_screen_without_a_passcode_is_cleared(adb):
    adb.answers["wm size"] = b"Physical size: 1080x2280\n"
    showing = [b"    isKeyguardShowing=true\n", b"    isKeyguardShowing=false\n"]
    real = adb.__call__

    def answer(command, capture_output=True, timeout=None):
        if "isKeyguardShowing" in " ".join(command):
            adb.answers["grep isKeyguardShowing"] = showing.pop(0) if len(showing) > 1 else showing[0]
        return real(command, capture_output, timeout)
    phone.subprocess.run = answer
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    assert "wm dismiss-keyguard" in shell_commands(adb)


def test_a_swipe_lock_is_swiped_away_when_dismissing_it_is_not_enough(adb):
    # The screen size has to be known by the time the lock screen is dealt with
    adb.answers["wm size"] = b"Physical size: 1080x2400\n"
    real = adb.__call__

    def answer(command, capture_output=True, timeout=None):
        text = " ".join(command)
        if "input swipe 540 1920 540 480 200" in text:
            adb.answers["grep isKeyguardShowing"] = b"    isKeyguardShowing=false\n"
        return real(command, capture_output, timeout)
    adb.answers["grep isKeyguardShowing"] = b"    isKeyguardShowing=true\n"
    phone.subprocess.run = answer
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    commands = shell_commands(adb)
    assert "input swipe 540 1920 540 480 200" in commands
    assert commands.index("wm size") < commands.index("wm dismiss-keyguard")


def test_a_passcode_lock_stops_the_run_with_a_plain_message(adb):
    adb.answers["grep isKeyguardShowing"] = b"    isKeyguardShowing=true\n"
    device = phone.PhoneDevice("R58M12ABCDE")
    with pytest.raises(RuntimeError, match="Set its screen lock to None"):
        device.prepare()
    # TikTok is not started behind a locked screen
    assert not any("monkey" in command for command in shell_commands(adb))


def test_prepare_says_so_when_tiktok_is_not_installed(adb):
    del adb.answers["pm path com.zhiliaoapp.musically"]
    with pytest.raises(RuntimeError, match="TikTok is not installed"):
        phone.PhoneDevice("R58M12ABCDE").prepare()


def test_prepare_gives_up_if_tiktok_never_comes_to_the_front(adb):
    adb.answers["grep mCurrentFocus"] = b"  mCurrentFocus=Window{1 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity}\n"
    with pytest.raises(RuntimeError, match="did not come to the front"):
        phone.PhoneDevice("R58M12ABCDE").prepare()


def test_refresh_starts_tiktok_again_if_it_is_no_longer_in_front(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    adb.calls.clear()
    fronts = [b"  mCurrentFocus=Window{1 u0 com.google.android.apps.nexuslauncher/.NexusLauncherActivity}\n"]
    real = adb.__call__

    def answer(command, capture_output=True, timeout=None):
        if "mCurrentFocus" in " ".join(command):
            adb.answers["grep mCurrentFocus"] = fronts.pop(0) if fronts else b"  mCurrentFocus=Window{2 u0 com.zhiliaoapp.musically/x}\n"
        return real(command, capture_output, timeout)
    phone.subprocess.run = answer
    device.refresh()
    commands = shell_commands(adb)
    assert "monkey -p com.zhiliaoapp.musically -c android.intent.category.LAUNCHER 1" in commands
    assert "input keyevent KEYCODE_BACK" not in commands


def test_read_text_reports_the_full_screen_size_once_known(adb):
    adb.answers["uiautomator dump /dev/tty"] = UI_DUMP.replace(b"[0,0][1080,2280]", b"[0,0][1080,2226]")
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.read_text()[1] == (1080, 2226)
    device.size = (1080, 2280)
    assert device.read_text()[1] == (1080, 2280)


def test_describe_reads_model_and_tiktok_version(adb):
    adb.answers.update({
        "ro.product.model": b"SM-A536W\n",
        "ro.product.manufacturer": b"samsung\n",
        "ro.build.version.release": b"13\n",
        "wm size": b"Physical size: 1080x2400\n",
        "dumpsys package com.zhiliaoapp.musically": b"  Packages:\n    versionCode=2023700030\n    versionName=37.0.3\n"
    })
    details = phone.PhoneDevice("R58M12ABCDE", swipe_seed=5).describe()
    assert details == {
        "device_kind": "phone", "serial": "R58M12ABCDE", "swipe_seed": 5, "model": "SM-A536W", "manufacturer": "samsung",
        "android_version": "13", "screen_size": "Physical size: 1080x2400",
        "tiktok_package": "com.zhiliaoapp.musically", "tiktok_version": "37.0.3"
    }


def test_describe_without_tiktok_installed(adb):
    details = phone.PhoneDevice("R58M12ABCDE").describe()
    assert details["tiktok_version"] is None
    assert details["model"] is None


def test_adb_failure_raises_with_the_message(monkeypatch):
    failed = subprocess.CompletedProcess(["adb"], 1, stdout=b"", stderr=b"error: device offline")
    monkeypatch.setattr(phone.subprocess, "run", lambda *args, **kwargs: failed)
    with pytest.raises(RuntimeError, match="device offline"):
        phone.PhoneDevice("R58M12ABCDE").shell("input keyevent KEYCODE_BACK")


def test_missing_adb_gives_a_plain_message(monkeypatch):
    def missing(*args, **kwargs):
        raise FileNotFoundError()
    monkeypatch.setattr(phone.subprocess, "run", missing)
    with pytest.raises(RuntimeError, match="adb was not found"):
        phone.list_phones()


# ------------------------------ on-screen text from the phone ------------------------------

UI_DUMP = (
    b"<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">"
    b"<node index=\"0\" text=\"\" class=\"android.widget.FrameLayout\" bounds=\"[0,0][1080,2280]\">"
    b"<node text=\"For You\" resource-id=\"x:id/text1\" class=\"android.widget.TextView\" bounds=\"[567,101][788,297]\" />"
    b"<node text=\"Shayne Vibes Truth\" resource-id=\"x:id/title\" class=\"android.widget.TextView\" bounds=\"[41,1710][536,1778]\" />"
    b"<node text=\"\" content-desc=\"Like\" class=\"android.widget.ImageView\" bounds=\"[894,949][1046,1101]\" />"
    b"<node text=\"Ad\" resource-id=\"x:id/fux\" class=\"android.widget.TextView\" bounds=\"[58,1883][99,1927]\" />"
    b"<node text=\"hidden\" class=\"android.widget.TextView\" bounds=\"[0,0][0,0]\" />"
    b"</node></hierarchy>"
)


def test_parse_ui_dump_keeps_visible_text_and_the_screen_size():
    nodes, size = phone.parse_ui_dump(UI_DUMP + b"UI hierchary dumped to: /dev/tty\n")
    assert size == (1080, 2280)
    assert nodes == [((567, 101, 788, 297), "For You"), ((41, 1710, 536, 1778), "Shayne Vibes Truth"), ((58, 1883, 99, 1927), "Ad")]


@pytest.mark.parametrize("raw", [b"", b"ERROR: could not get idle state.\n", b"<?xml version='1.0'?><hierarchy><node bounds=", b"<?xml?><hierarchy></hierarchy>"])
def test_parse_ui_dump_is_none_without_a_usable_dump(raw):
    assert phone.parse_ui_dump(raw) is None


def test_read_text_takes_the_dump_straight_from_adb(adb):
    adb.answers["uiautomator dump /dev/tty"] = UI_DUMP
    device = phone.PhoneDevice("R58M12ABCDE")
    nodes, size = device.read_text()
    assert size == (1080, 2280) and len(nodes) == 3
    assert adb.calls == [["-s", "R58M12ABCDE", "exec-out", "uiautomator", "dump", "/dev/tty"]]


DUMPED = b"UI hierchary dumped to: /sdcard/tiktok_scraper_ui.xml\n"


def test_read_text_switches_to_a_file_on_phones_that_do_not_print_the_dump(adb):
    adb.answers["uiautomator dump /sdcard/tiktok_scraper_ui.xml"] = DUMPED
    adb.answers["cat /sdcard/tiktok_scraper_ui.xml"] = UI_DUMP
    device = phone.PhoneDevice("R58M12ABCDE")
    assert len(device.read_text()[0]) == 3
    assert len(device.read_text()[0]) == 3
    commands = [" ".join(call[2:]) for call in adb.calls]
    # The direct way is tried once, then the file way is used from then on, clearing the old file each time
    file_way = ["shell rm -f /sdcard/tiktok_scraper_ui.xml", "shell uiautomator dump /sdcard/tiktok_scraper_ui.xml", "exec-out cat /sdcard/tiktok_scraper_ui.xml"]
    assert commands == ["exec-out uiautomator dump /dev/tty"] + file_way + file_way


def test_a_failed_dump_never_hands_back_an_earlier_screen(adb):
    adb.answers["uiautomator dump /sdcard/tiktok_scraper_ui.xml"] = DUMPED
    adb.answers["cat /sdcard/tiktok_scraper_ui.xml"] = UI_DUMP
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.read_text() is not None
    # The next dump fails. The file from the first one is still what "cat" would return in this stand-in,
    # as it would be on a phone if it were not removed; the reader must not use it.
    adb.answers["uiautomator dump /sdcard/tiktok_scraper_ui.xml"] = b"ERROR: could not get idle state.\n"
    adb.calls.clear()
    assert device.read_text() is None
    assert not any("cat" in call for call in adb.calls)


def test_one_failed_dump_does_not_change_how_the_phone_is_read(adb):
    adb.answers["uiautomator dump /dev/tty"] = b"ERROR: could not get idle state.\n"
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.read_text() is None
    assert device.dump_to_stdout is None
    adb.answers["uiautomator dump /dev/tty"] = UI_DUMP
    assert device.read_text() is not None
    assert device.dump_to_stdout is True


def test_read_text_is_none_when_the_phone_cannot_dump(adb):
    adb.answers["uiautomator dump /dev/tty"] = UI_DUMP
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.read_text() is not None
    adb.answers["uiautomator dump /dev/tty"] = b"ERROR: could not get idle state.\n"
    assert device.read_text() is None


def test_an_adb_command_that_hangs_is_reported_plainly(monkeypatch):
    def hang(command, capture_output=True, timeout=None):
        raise subprocess.TimeoutExpired(command, timeout)
    monkeypatch.setattr(phone.subprocess, "run", hang)
    with pytest.raises(RuntimeError, match="did not answer within 30 seconds"):
        phone.PhoneDevice("R58M12ABCDE").read_frame()


# ----------------------------------- live picture -----------------------------------

def test_prepare_starts_the_live_picture_and_close_stops_it(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    assert device.stream.command == ["adb", "-s", "R58M12ABCDE"]
    device.close()
    assert device.stream.events == ["start", "stop"]


def test_live_picture_can_be_switched_off(adb, monkeypatch):
    monkeypatch.setenv("PHONE_STREAM", "0")
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    assert device.stream is None


def test_read_frame_uses_the_live_picture_without_asking_the_phone(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    device.stream.image = numpy.zeros((2280, 1080, 3), dtype=numpy.uint8)
    asked_before = len(adb.calls)
    assert device.read_frame().shape == (2280, 1080, 3)
    assert len(adb.calls) == asked_before


def test_read_frame_takes_a_screenshot_when_there_is_no_live_picture(adb):
    adb.answers["screencap"] = raw_screenshot(108, 240)
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    assert device.read_frame().shape == (240, 108, 3)


def test_the_live_picture_is_stopped_while_an_ad_is_recorded(adb, tmp_path):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    device.record_ad(str(tmp_path), 20)
    assert device.stream.events == ["start", "stop", "start"]


def test_the_live_picture_comes_back_even_if_the_recording_fails(adb, tmp_path):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    adb.answers["screenrecord"] = RuntimeError("device offline")
    with pytest.raises(RuntimeError):
        device.record_ad(str(tmp_path), 20)
    assert device.stream.events == ["start", "stop", "start"]


# ----------------------------------- the phone's own network -----------------------------------

def test_public_network_is_asked_from_the_phone(adb):
    adb.answers["nc -w 8 ip-api.com 80"] = (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n\r\n"
        b'{"status":"success","countryCode":"CA","regionName":"Alberta","city":"Calgary","org":"OXIO","as":"AS398721 OXIO","query":"203.0.113.9"}'
    )
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.public_network() == {"ip": "203.0.113.9", "city": "Calgary", "region": "Alberta", "country": "CA", "org": "AS398721 OXIO"}
    assert adb.calls[-1][:3] == ["-s", "R58M12ABCDE", "shell"]
    assert "Host: ip-api.com" in adb.calls[-1][3]


@pytest.mark.parametrize("answer", [b"", b"HTTP/1.1 200 OK\r\n\r\nnot json", b'HTTP/1.1 200 OK\r\n\r\n{"status":"fail","message":"reserved range"}'])
def test_public_network_is_none_when_the_lookup_gives_nothing_useful(adb, answer):
    adb.answers["nc -w 8 ip-api.com 80"] = answer
    assert phone.PhoneDevice("R58M12ABCDE").public_network() is None


def test_public_network_is_none_when_the_phone_cannot_be_asked(adb):
    adb.answers["nc -w 8 ip-api.com 80"] = RuntimeError("device offline")
    assert phone.PhoneDevice("R58M12ABCDE").public_network() is None


# ----------------------------------- pop-ups -----------------------------------

def dump_with(*buttons):
    nodes = b"".join(
        b"<node text=\"" + text.encode() + b"\" class=\"android.widget.Button\" bounds=\"" + bounds.encode() + b"\" />"
        for text, bounds in buttons
    )
    return (b"<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation=\"0\">"
            b"<node text=\"\" class=\"android.widget.FrameLayout\" bounds=\"[0,0][1080,2280]\">" + nodes + b"</node></hierarchy>")


def test_dismiss_popup_taps_the_refusing_button(adb, capsys):
    adb.answers["uiautomator dump /dev/tty"] = dump_with(("Don\u2019t allow", "[86,1272][538,1432]"), ("Open settings", "[540,1272][994,1432]"))
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.dismiss_popup() == "Don\u2019t allow"
    assert adb.calls[-1][-1] == "input tap 312 1352"
    assert "Dismissed a pop-up" in capsys.readouterr().out


@pytest.mark.parametrize("buttons", [
    [("Open settings", "[540,1272][994,1432]"), ("Allow", "[86,1272][538,1432]")],
    [("OK", "[86,1272][538,1432]"), ("Accept all", "[540,1272][994,1432]")],
    [("Closely watched trains", "[41,1710][536,1778]")],
])
def test_dismiss_popup_never_taps_a_button_that_agrees(adb, buttons):
    adb.answers["uiautomator dump /dev/tty"] = dump_with(*buttons)
    device = phone.PhoneDevice("R58M12ABCDE")
    assert device.dismiss_popup() is None
    assert not any("input tap" in call[-1] for call in adb.calls)


def test_dismiss_popup_is_none_when_the_phone_gives_no_text(adb):
    assert phone.PhoneDevice("R58M12ABCDE").dismiss_popup() is None


def test_starting_tiktok_turns_away_its_opening_popup(adb):
    adb.answers["uiautomator dump /dev/tty"] = dump_with(("Not now", "[86,1272][538,1432]"))
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    taps = [command for command in shell_commands(adb) if command.startswith("input tap")]
    assert taps == ["input tap 312 1352"] * 3


def test_refresh_turns_a_popup_away_instead_of_pressing_back(adb):
    device = phone.PhoneDevice("R58M12ABCDE")
    device.prepare()
    adb.calls.clear()
    # By now the phone has shown it does not print its text directly, so it is read from the file
    adb.answers["uiautomator dump /sdcard/tiktok_scraper_ui.xml"] = DUMPED
    adb.answers["cat /sdcard/tiktok_scraper_ui.xml"] = dump_with(("Skip", "[86,1272][538,1432]"))
    device.refresh()
    commands = shell_commands(adb)
    assert "input tap 312 1352" in commands and "input keyevent KEYCODE_BACK" not in commands
