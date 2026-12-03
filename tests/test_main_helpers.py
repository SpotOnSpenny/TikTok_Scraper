# Python Standard Library Dependencies
import datetime
import io
import json
import os
import sys
import threading
import types
from unittest import mock

# External Dependency Imports
import pytest

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The small helpers in main.py. main imports the browser and upload modules, which are
# replaced with stand-ins so the helpers can be tested without them installed.


@pytest.fixture
def main(monkeypatch):
    for name in ["boto3", "tiktok_scraper.Core.selenium_utils", "tiktok_scraper.Core.processing", "tiktok_scraper.Core.logger"]:
        monkeypatch.setitem(sys.modules, name, mock.MagicMock())
    monkeypatch.delitem(sys.modules, "tiktok_scraper.Core.main", raising=False)
    import tiktok_scraper.Core.main as module
    yield module
    sys.modules.pop("tiktok_scraper.Core.main", None)


@pytest.mark.parametrize("typed, cleaned", [
    ("Calgary", "calgary"),
    ("  Red Deer ", "red-deer"),
    ("Guadalajara (resort)", "guadalajara-resort"),
    ("St. John's", "st-john-s"),
    ("red_deer", "red-deer"),
    ("   ", ""),
])
def test_clean_location(main, typed, cleaned):
    assert main.clean_location(typed) == cleaned


def test_public_network_keeps_the_useful_fields(main, monkeypatch):
    body = json.dumps({"ip": "203.0.113.7", "city": "Calgary", "region": "Alberta", "country": "CA", "org": "AS852 TELUS", "loc": "51.0,-114.0", "timezone": "America/Edmonton"}).encode()
    response = mock.MagicMock()
    response.__enter__.return_value = io.BytesIO(body)
    monkeypatch.setattr(main.urllib.request, "urlopen", lambda url, timeout: response)
    assert main.public_network() == {"ip": "203.0.113.7", "city": "Calgary", "region": "Alberta", "country": "CA", "org": "AS852 TELUS", "timezone": "America/Edmonton"}


def test_public_network_is_none_when_the_lookup_fails(main, monkeypatch):
    def offline(url, timeout):
        raise OSError("no network")
    monkeypatch.setattr(main.urllib.request, "urlopen", offline)
    assert main.public_network() is None


@pytest.mark.parametrize("settings, message", [
    (dict(interface="mobile", hours=1, city="calgary", demographic="18M"), "only the phone interface"),
    (dict(interface="phone", city="calgary", demographic="18M"), "the hours"),
    (dict(interface="phone", hours=1, demographic="18M"), "the city"),
    (dict(interface="phone", hours=1, city="calgary"), "the demographic"),
])
def test_unattended_run_ends_at_once_when_a_setting_is_missing(main, capsys, monkeypatch, settings, message):
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("nobody should be asked"))
    with pytest.raises(SystemExit) as stopped:
        main.scrape_tiktok(unattended=True, **settings)
    assert stopped.value.code == main.BAD_SETTINGS
    assert message in capsys.readouterr().out


# ------------------------------ starting a session ------------------------------

class StartingDevice:
    # A phone for start-up tests: remembers what was asked of it

    def __init__(self, prepare_error=None):
        self.prepare_error = prepare_error
        self.asked = []

    def public_network(self):
        return None

    def prepare(self):
        self.asked.append("prepare")
        if self.prepare_error:
            raise self.prepare_error

    def close(self):
        self.asked.append("close")

    serial = "ABC1234"

    def describe(self):
        return {"device_kind": "phone", "serial": self.serial}


def stand_in_for_the_outside(main, monkeypatch):
    # The settings file, the network and the keyboard are stood in for, and what would go in the run
    # log is returned as a list of (event, fields)
    recorded = []
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(main, "public_network", lambda: None)
    monkeypatch.setattr(main.runlog, "record", lambda folder, event, **fields: recorded.append((event, fields)))
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("nobody should be asked"))
    for name in ("DWELL_SECONDS", "READS_PER_VIDEO", "SCREEN_READER"):
        monkeypatch.delenv(name, raising=False)
    return recorded


@pytest.fixture
def starting(main, monkeypatch):
    # scrape_tiktok up to the point where a session would begin, with the outside world stood in for
    recorded = stand_in_for_the_outside(main, monkeypatch)
    monkeypatch.setattr(main.os, "makedirs", lambda path, exist_ok=False: None)
    return main, recorded


def unattended(main, **changes):
    settings = dict(interface="phone", hours=1, city="Calgary", demographic="18m", unattended=True)
    settings.update(changes)
    return main.scrape_tiktok(**settings)


def test_a_screen_reader_that_cannot_start_ends_the_run_before_the_phone_is_touched(starting, monkeypatch, capsys):
    main, recorded = starting
    device = StartingDevice()
    monkeypatch.setattr(main, "choose_phone", lambda serial, ask=True: device)
    monkeypatch.setattr(main.collector, "engine_name", mock.Mock(side_effect=RuntimeError("RapidOCR could not start")))
    with pytest.raises(SystemExit) as stopped:
        unattended(main)
    assert stopped.value.code == main.BAD_SETTINGS
    assert device.asked == []
    assert recorded[-1][0] == "session_not_started" and "RapidOCR could not start" in recorded[-1][1]["reason"]
    # The demographic is stored in capitals however it was typed
    assert "demographic: 18M" in capsys.readouterr().out


def test_a_phone_that_cannot_be_made_ready_is_put_back_and_the_failure_recorded(starting, monkeypatch):
    main, recorded = starting
    device = StartingDevice(prepare_error=RuntimeError("The phone is locked and could not be opened."))
    monkeypatch.setattr(main, "choose_phone", lambda serial, ask=True: device)
    monkeypatch.setattr(main.collector, "engine_name", lambda: "rapidocr")
    with pytest.raises(SystemExit) as stopped:
        unattended(main)
    assert stopped.value.code == 1
    assert device.asked == ["prepare", "close"]
    assert recorded[-1][0] == "session_not_started" and "locked" in recorded[-1][1]["reason"]


def test_missing_adb_is_a_wrong_setting_not_a_passing_fault(starting, monkeypatch):
    main, recorded = starting
    monkeypatch.setattr(main, "choose_phone", mock.Mock(side_effect=RuntimeError("adb was not found.")))
    with pytest.raises(SystemExit) as stopped:
        unattended(main)
    assert stopped.value.code == main.BAD_SETTINGS
    assert recorded[-1][0] == "session_not_started"


def test_an_end_time_that_has_passed_is_refused(starting):
    import datetime
    main, recorded = starting
    with pytest.raises(SystemExit) as stopped:
        unattended(main, hours=None, end_time=datetime.datetime.now() - datetime.timedelta(minutes=5))
    assert stopped.value.code == main.BAD_SETTINGS


def test_an_end_time_with_a_time_zone_is_understood(starting, monkeypatch):
    import datetime
    main, recorded = starting
    monkeypatch.setattr(main, "choose_phone", mock.Mock(side_effect=RuntimeError("stop here")))
    in_an_hour = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=1)
    # Reaching the phone step (which this test stops at) means the end time was accepted
    with pytest.raises(SystemExit) as stopped:
        unattended(main, hours=None, end_time=in_an_hour)
    assert main.choose_phone.called and stopped.value.code == main.BAD_SETTINGS


def test_a_mistyped_number_in_the_settings_file_is_a_wrong_setting(starting, monkeypatch, capsys):
    main, recorded = starting
    monkeypatch.setenv("DWELL_SECONDS", "5s")
    with pytest.raises(SystemExit) as stopped:
        unattended(main)
    assert stopped.value.code == main.BAD_SETTINGS
    assert "DWELL_SECONDS" in capsys.readouterr().out


# ------------------------------ recording the whole session ------------------------------

def test_recording_without_scrcpy_ends_the_run_before_the_phone_is_touched(starting, monkeypatch, capsys):
    main, recorded = starting
    device = StartingDevice()
    monkeypatch.setattr(main, "choose_phone", lambda serial, ask=True: device)
    monkeypatch.setattr(main.recorder, "scrcpy_version", mock.Mock(side_effect=RuntimeError("scrcpy was not found.")))
    with pytest.raises(SystemExit) as stopped:
        unattended(main, record=True)
    # A missing program is a wrong setting: the supervisor must not keep starting the run again
    assert stopped.value.code == main.BAD_SETTINGS
    assert device.asked == []
    assert recorded[-1][0] == "session_not_started" and "scrcpy was not found" in recorded[-1][1]["reason"]


def test_only_a_phone_session_can_be_recorded(starting, capsys):
    main, recorded = starting
    with pytest.raises(SystemExit) as stopped:
        main.scrape_tiktok(interface="mobile", hours=1, city="Calgary", demographic="18M", record=True)
    assert stopped.value.code == main.BAD_SETTINGS
    assert "Only the phone interface can record" in capsys.readouterr().out


def test_a_recording_that_cannot_start_stops_the_session_and_puts_the_phone_back(starting, monkeypatch):
    main, recorded = starting
    device = StartingDevice()
    made = []

    class FailingRecorder:
        def __init__(self, serial, folder, seconds=None, sound=True):
            made.append(self)
            self.serial, self.seconds, self.stopped = serial, seconds, False

        def start(self):
            raise RuntimeError("scrcpy ended without recording anything: ERROR: Could not find any ADB device")

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(main, "choose_phone", lambda serial, ask=True: device)
    monkeypatch.setattr(main.collector, "engine_name", lambda: "rapidocr")
    monkeypatch.setattr(main.recorder, "scrcpy_version", lambda: (3, 1))
    monkeypatch.setattr(main.recorder, "SessionRecorder", FailingRecorder)
    monkeypatch.setattr(main.os, "mkdir", lambda path: None)
    monkeypatch.setattr(main.pandas, "DataFrame", mock.MagicMock())
    with pytest.raises(SystemExit) as stopped:
        unattended(main, record=True)
    assert stopped.value.code == 1
    assert made[0].serial == "ABC1234"
    # The recording is told to end by itself the whole margin after the planned end of the hour-long session
    assert made[0].seconds == pytest.approx(3600 + main.RECORDING_MARGIN_SECONDS, abs=5)
    assert made[0].stopped
    assert device.asked == ["prepare", "close"]
    assert recorded[-1][0] == "session_not_started" and "without recording" in recorded[-1][1]["reason"]


# ------------------------------ a recorded session, from start to finish ------------------------------

class StandInRecorder:
    # Records nothing: remembers what was asked of it, and gives the kind of record the real one does

    def __init__(self, serial, folder, seconds=None, sound=True):
        self.serial, self.folder, self.seconds = serial, folder, seconds
        self.events = []
        self.stopped = threading.Event()
        # Set by a test for a recorder that fails as it is stopped
        self.stop_error = None
        self.problem = None
        self.parts = [{"file": "recording.mkv", "started_at": "2026-12-01T10:00:00.000-07:00", "ended_at": None, "end": None}]

    def start(self):
        self.events.append("start")

    def as_record(self):
        return {"recorder": "scrcpy 3.1", "problem": self.problem, "parts": [dict(part) for part in self.parts]}

    def stop(self):
        self.events.append("stop")
        self.stopped.set()
        if self.stop_error is not None:
            raise self.stop_error
        self.parts[0].update({"ended_at": "2026-12-01T11:00:00.000-07:00", "end": "stopped"})
        return self.as_record()


@pytest.fixture
def running(main, monkeypatch, tmp_path):
    # A whole phone session with everything outside main.py stood in for: the phone, the recorder, the
    # loop that watches videos, the uploader and the clock. Output goes to a folder of the test's own.
    # stage.videos is what each look for an ad does (a list of functions given the impression log);
    # when they run out, the session's time is up.
    stage = types.SimpleNamespace(
        main=main, recorded=stand_in_for_the_outside(main, monkeypatch), device=StartingDevice(), recorders=[], videos=[],
        at_start=None, session_dir=None, meta=None, uploader_found_recording_stopped=None
    )

    class MovableNow(datetime.datetime):
        # The real time, plus however far a test has moved it on
        ahead = datetime.timedelta(0)

        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.now(tz) + cls.ahead

    def make_recorder(serial, folder, seconds=None, sound=True):
        stage.recorders.append(StandInRecorder(serial, folder, seconds, sound))
        return stage.recorders[-1]

    def find_ad(device, impression_log, stop_at=None):
        if stage.at_start is None:
            # What the session's record said while the session was still running
            stage.session_dir = impression_log.session_dir
            stage.meta = dict(impression_log.meta)
            with open(os.path.join(stage.session_dir, "session.json"), encoding="utf-8") as file:
                stage.at_start = json.load(file)
        if stage.videos:
            stage.videos.pop(0)(impression_log)
        else:
            time_is_up()
        return False

    def time_is_up():
        MovableNow.ahead = datetime.timedelta(hours=2)

    def uploader(stop_event, error_event, keystroke_event, job_queue, output_dir):
        # An uploader with work still to finish when the session ends. By the time it is waited for,
        # the recording should already have been stopped.
        while not (stop_event.is_set() or error_event.is_set() or keystroke_event.is_set()):
            threading.Event().wait(0.01)
        if stage.recorders and not stop_event.is_set():
            stage.uploader_found_recording_stopped = stage.recorders[0].stopped.wait(timeout=5)

    def final():
        with open(os.path.join(stage.session_dir, "session.json"), encoding="utf-8") as file:
            return json.load(file)

    def run(**changes):
        return unattended(main, record=True, **changes)

    monkeypatch.setattr(main, "__file__", str(tmp_path / "src" / "tiktok_scraper" / "Core" / "main.py"))
    monkeypatch.setattr(main, "datetime", types.SimpleNamespace(datetime=MovableNow, timedelta=datetime.timedelta))
    monkeypatch.setattr(main, "current_commit", lambda repo_dir: "0123abc")
    monkeypatch.setattr(main, "choose_phone", lambda serial, ask=True: stage.device)
    monkeypatch.setattr(main.collector, "engine_name", lambda: "rapidocr")
    monkeypatch.setattr(main.recorder, "scrcpy_version", lambda: (3, 1))
    monkeypatch.setattr(main.recorder, "SessionRecorder", make_recorder)
    monkeypatch.setattr(main, "find_ad", find_ad)
    monkeypatch.setattr(main, "capture_ad", lambda *a, **k: pytest.fail("no ad was found to capture"))
    monkeypatch.setattr(main, "process_ads", uploader)
    stage.run, stage.final, stage.time_is_up = run, final, time_is_up
    return stage


@pytest.mark.parametrize("typed, label", [("A01 ", "a01"), (None, None)])
def test_a_recorded_session_from_start_to_finish(running, tmp_path, typed, label):
    stage = running
    stage.run(account=typed)
    assert stage.session_dir.startswith(str(tmp_path / "src" / "Output"))
    session_recorder = stage.recorders[0]
    # Started on the session's phone, into the session's folder, and stopped when the session ended
    assert session_recorder.events == ["start", "stop"]
    assert (session_recorder.serial, session_recorder.folder) == ("ABC1234", stage.session_dir)
    # While the session ran, its record already said where the recording was and when it began
    assert stage.at_start["recording"] == {"recorder": "scrcpy 3.1", "problem": None, "parts": [
        {"file": "recording.mkv", "started_at": "2026-12-01T10:00:00.000-07:00", "ended_at": None, "end": None}
    ]}
    assert "ended_at" not in stage.at_start
    # At the end it says how the recording ended
    final = stage.final()
    assert final["recording"] == session_recorder.as_record()
    assert final["recording"]["parts"][0]["end"] == "stopped"
    assert final["end_reason"] == "completed"
    # The label of the account is in the session's record, every row's details and the run log
    assert stage.at_start["account_label"] == label and final["account_label"] == label
    assert stage.meta["account_label"] == label
    assert [event for event, _ in stage.recorded] == ["session_start", "session_end"]
    assert stage.recorded[0][1]["account_label"] == label
    assert stage.recorded[-1][1]["recording_problem"] is None and stage.recorded[-1][1]["recording_parts"] == 1
    assert stage.device.asked == ["prepare", "close"]


def test_an_account_label_with_no_letters_or_numbers_is_a_wrong_setting(starting, capsys):
    main, recorded = starting
    with pytest.raises(SystemExit) as stopped:
        unattended(main, account="--")
    # Not quietly dropped: the sessions of that account could then never be put together
    assert stopped.value.code == main.BAD_SETTINGS
    assert "The account label must contain letters or numbers." in capsys.readouterr().out


@pytest.mark.parametrize("fault, code, reason", [
    (KeyboardInterrupt(), 0, "stopped by operator"),
    (RuntimeError("the phone stopped answering"), 1, "error: RuntimeError: the phone stopped answering"),
])
def test_the_recording_is_stopped_before_the_uploads_are_waited_for(running, fault, code, reason):
    stage = running

    def session_ends(impression_log):
        raise fault
    stage.videos.append(session_ends)
    with pytest.raises(SystemExit) as stopped:
        stage.run()
    assert stopped.value.code == code
    # The recording ends when the session does, not however long afterwards the uploads take
    assert stage.uploader_found_recording_stopped is True
    assert stage.recorders[0].events == ["start", "stop"]
    final = stage.final()
    assert final["end_reason"] == reason
    assert final["recording"]["parts"][0]["end"] == "stopped"
    assert stage.recorded[-1][0] == "session_end" and stage.recorded[-1][1]["recording_parts"] == 1


@pytest.mark.parametrize("dies_in_the_last_video", [False, True])
def test_a_recording_that_dies_goes_in_the_run_log_once_and_the_session_carries_on(running, capsys, dies_in_the_last_video):
    stage = running
    problem = "scrcpy ended by itself and could not be started again in 10 tries: ERROR: Could not find any ADB device"
    in_the_log_during_the_session = []

    def recording_dies(impression_log):
        stage.recorders[0].problem = problem
        if dies_in_the_last_video:
            # The session's time is up before the collector looks at the recorder again
            stage.time_is_up()

    def later_video(impression_log):
        in_the_log_during_the_session.extend(event for event, _ in stage.recorded)
    stage.videos.extend([recording_dies, later_video, later_video])
    stage.run()
    assert [event for event, _ in stage.recorded] == ["session_start", "recording_stopped", "session_end"]
    if not dies_in_the_last_video:
        # Written when the collector next looked, not left until the session ended
        assert "recording_stopped" in in_the_log_during_the_session
    assert stage.recorded[1][1] == {"session_id": stage.at_start["session_id"], "problem": problem, "parts": 1}
    # What the collector logged is still good, so the session ran to its end
    assert stage.recorded[-1][1]["reason"] == "completed"
    assert stage.recorded[-1][1]["recording_problem"] == problem
    assert stage.final()["recording"]["problem"] == problem
    assert capsys.readouterr().out.count("The session recording has stopped and will not start again.") == 1


def test_a_recording_that_cannot_be_stopped_is_still_written_into_the_session_record(running):
    stage = running

    def stopping_will_fail(impression_log):
        stage.recorders[0].stop_error = RuntimeError("adb did not answer")
    stage.videos.append(stopping_will_fail)
    stage.run()
    final = stage.final()
    # Not the record as it stood at the start, which would read as a recording still going with nothing wrong
    assert final["recording"]["problem"] == "the recording could not be stopped (RuntimeError: adb did not answer)"
    assert final["recording"]["parts"] == stage.at_start["recording"]["parts"]
    assert stage.recorded[-1][1]["recording_problem"] == final["recording"]["problem"]
    assert final["end_reason"] == "completed"
    assert stage.device.asked == ["prepare", "close"]
