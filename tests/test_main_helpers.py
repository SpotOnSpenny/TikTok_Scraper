# Python Standard Library Dependencies
import io
import json
import sys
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


@pytest.fixture
def starting(main, monkeypatch):
    # scrape_tiktok up to the point where a session would begin, with the outside world stood in for
    recorded = []
    monkeypatch.setattr(main, "load_dotenv", lambda: None)
    monkeypatch.setattr(main, "public_network", lambda: None)
    monkeypatch.setattr(main.runlog, "record", lambda folder, event, **fields: recorded.append((event, fields)))
    monkeypatch.setattr(main.os, "makedirs", lambda path, exist_ok=False: None)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("nobody should be asked"))
    for name in ("DWELL_SECONDS", "READS_PER_VIDEO", "SCREEN_READER"):
        monkeypatch.delenv(name, raising=False)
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
    # The recording is told to end by itself a little after the planned end of the hour-long session
    assert 3600 < made[0].seconds <= 3600 + main.RECORDING_MARGIN_SECONDS
    assert made[0].stopped
    assert device.asked == ["prepare", "close"]
    assert recorded[-1][0] == "session_not_started" and "without recording" in recorded[-1][1]["reason"]
