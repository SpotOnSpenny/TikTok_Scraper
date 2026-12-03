# Python Standard Library Dependencies
import importlib.util
import json
import os

# External Dependency Imports
import pytest

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The ad-rate report (tools/ad_rate.py) on made-up session folders.

TOOL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "ad_rate.py")


@pytest.fixture
def ad_rate():
    spec = importlib.util.spec_from_file_location("ad_rate", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_session(output_dir, day, time, videos, ads, label=None, serial="98141FFAZ002NK", record=True):
    session_id = f"{day.replace('-', '')}at{time.replace(':', '')}_18M_calgary_{serial[-4:]}"
    folder = os.path.join(output_dir, session_id)
    os.makedirs(folder)
    with open(os.path.join(folder, "impressions.jsonl"), "w", encoding="utf-8") as file:
        for index in range(videos):
            row = {
                "session_id": session_id, "index": index + 1, "shown_at": f"{day}T{time}.000-07:00", "dwell_s": 5.5,
                # "account" in a row is the account that posted the video, not the one watching
                "account": "some creator", "is_ad": index < ads, "demographic": "18M", "location": "calgary"
            }
            if label:
                row["account_label"] = label
            file.write(json.dumps(row) + "\n")
    if record:
        with open(os.path.join(folder, "session.json"), "w", encoding="utf-8") as file:
            json.dump({"session_id": session_id, "account_label": label, "device": {"serial": serial}, "dwell_seconds": 5.0}, file)
    return folder


def test_sessions_are_grouped_by_label_and_counted_by_day(ad_rate, tmp_path):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=100, ads=20, label="a01")
    make_session(tmp_path, "2026-12-02", "15:00:00", videos=100, ads=30, label="a01")
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=80, ads=16, label="a01")
    # Another account on the same phone is kept apart by its label
    make_session(tmp_path, "2026-12-02", "12:00:00", videos=60, ads=0, label="a02")
    os.makedirs(tmp_path / "recordings")
    accounts = ad_rate.by_account(ad_rate.load_sessions([str(tmp_path)]))
    assert list(accounts) == ["a01", "a02"]
    days = ad_rate.days_of(accounts["a01"])
    assert [(day["day"], day["sessions"], day["videos"], day["ads"]) for day in days] == [("2026-12-02", 2, 200, 50), ("2026-12-03", 1, 80, 16)]
    assert days[0]["per_100"] == 25.0 and days[1]["per_100"] == 20.0
    assert not any(day["dropped"] for day in days)


def test_sessions_without_a_label_fall_back_to_demographic_city_and_phone(ad_rate, tmp_path):
    make_session(tmp_path, "2026-11-24", "09:00:00", videos=10, ads=1)
    # An older session folder with no session.json still counts, from its rows alone
    make_session(tmp_path, "2026-11-24", "10:00:00", videos=10, ads=1, record=False)
    sessions = ad_rate.load_sessions([str(tmp_path)])
    assert [session["account"] for session in sessions] == ["18M_calgary_02NK", "18M_calgary"]
    assert not sessions[0]["labelled"]


def test_a_day_far_below_the_best_earlier_day_is_flagged(ad_rate, tmp_path, capsys):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=150, ads=30, label="a01")
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=200, ads=1, label="a01")
    starved = ad_rate.report(ad_rate.load_sessions([str(tmp_path)]))
    assert starved == ["a01"]
    printed = capsys.readouterr().out
    assert "down from 20.0" in printed and "WARNING" in printed


def test_a_drop_part_way_through_a_day_is_caught_the_same_day(ad_rate, tmp_path):
    # The day as a whole still looks fine: only the newest sessions show the ads have gone
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=140, ads=44, label="a01")
    make_session(tmp_path, "2026-12-02", "14:30:00", videos=60, ads=0, label="a01")
    make_session(tmp_path, "2026-12-02", "15:30:00", videos=60, ads=1, label="a01")
    sessions = ad_rate.load_sessions([str(tmp_path)])
    assert not ad_rate.days_of(sessions)[-1]["dropped"]
    assert ad_rate.latest_of(sessions) == {"videos": 120, "ads": 1, "per_100": pytest.approx(100 / 120)}
    assert ad_rate.report(sessions) == ["a01"]


def test_a_few_videos_are_not_enough_to_raise_the_alarm(ad_rate, tmp_path):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=150, ads=30, label="a01")
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=12, ads=0, label="a01")
    sessions = ad_rate.load_sessions([str(tmp_path)])
    # The newest 162 videos still hold the first day's ads, and 12 videos alone prove nothing
    assert ad_rate.report(sessions) == []


def test_an_account_that_never_had_ads_is_not_called_a_drop(ad_rate, tmp_path):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=300, ads=0, label="a03")
    assert ad_rate.report(ad_rate.load_sessions([str(tmp_path)])) == []


def test_a_day_with_few_videos_does_not_set_the_bar_for_later_days(ad_rate, tmp_path):
    # Five ads in ten videos is 50 per 100, but ten videos say too little to judge later days by
    make_session(tmp_path, "2026-12-01", "09:00:00", videos=10, ads=5, label="a01")
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=200, ads=20, label="a01")
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=200, ads=18, label="a01")
    sessions = ad_rate.load_sessions([str(tmp_path)])
    days = ad_rate.days_of(sessions)
    assert [day["dropped"] for day in days] == [False, False, False]
    assert [day["best_before"] for day in days] == [None, None, 10.0]
    # Nor does it set the bar the newest videos are held to
    assert ad_rate.report(sessions) == []


def test_the_label_is_taken_from_the_rows_when_the_session_record_has_none(ad_rate, tmp_path):
    folder = make_session(tmp_path, "2026-12-02", "09:00:00", videos=10, ads=1, label="a01")
    os.remove(os.path.join(folder, "session.json"))
    session, = ad_rate.load_sessions([str(tmp_path)])
    assert session["account"] == "a01" and session["labelled"]


@pytest.mark.parametrize("asked, found", [("a-01", 2), ("A_01", 2), (" a 01 ", 2), ("18M_calgary_02NK", 1), ("18m-calgary-02nk", 1), ("a02", 0)])
def test_one_account_can_be_asked_for_however_its_name_is_typed(ad_rate, tmp_path, capsys, asked, found):
    # The collector stores a label typed as "A_01" as "a-01"
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=60, ads=6, label="a-01")
    make_session(tmp_path, "2026-12-02", "10:00:00", videos=60, ads=6, label="a-01")
    make_session(tmp_path, "2026-12-02", "11:00:00", videos=60, ads=6)
    assert ad_rate.main(["--dir", str(tmp_path), "--account", asked, "--sessions"]) == 0
    printed = capsys.readouterr().out
    # Each session listed has a line ending in its own ads per 100
    assert printed.count("/100\n") == found
    assert ("No sessions with a log were found for the account" in printed) == (found == 0)


def test_the_exit_code_says_when_an_account_has_dropped(ad_rate, tmp_path, capsys):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=150, ads=30, label="a01")
    assert ad_rate.main(["--dir", str(tmp_path)]) == 0
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=200, ads=1, label="a01")
    assert ad_rate.main(["--dir", str(tmp_path)]) == 2
    assert "WARNING" in capsys.readouterr().out


def test_a_session_that_cannot_be_read_is_named_and_the_rest_still_reported(ad_rate, tmp_path, capsys):
    make_session(tmp_path, "2026-12-02", "09:00:00", videos=150, ads=30, label="a01")
    make_session(tmp_path, "2026-12-03", "09:00:00", videos=200, ads=1, label="a01")
    # A collector that was cut off left half a line at the end: the whole rows before it still count
    cut_off = make_session(tmp_path, "2026-12-03", "12:00:00", videos=40, ads=0, label="a01")
    with open(os.path.join(cut_off, "impressions.jsonl"), "a", encoding="utf-8") as file:
        file.write('{"session_id": "x", "index": 41, "shown_at": "2026-12-0')
    # A bad line in the middle, and a session record cut short: neither can be trusted
    damaged = make_session(tmp_path, "2026-12-03", "13:00:00", videos=30, ads=0, label="a02")
    with open(os.path.join(damaged, "impressions.jsonl"), encoding="utf-8") as file:
        lines = file.read().splitlines()
    with open(os.path.join(damaged, "impressions.jsonl"), "w", encoding="utf-8") as file:
        file.write("\n".join(lines[:5] + ['{"index": 6, "shown'] + lines[6:]) + "\n")
    half = make_session(tmp_path, "2026-12-03", "14:00:00", videos=30, ads=0, label="a03")
    with open(os.path.join(half, "session.json"), "w", encoding="utf-8") as file:
        file.write('{"session_id": "20261203at140000_18M_calgary_02NK", "account_la')
    unreadable = []
    sessions = ad_rate.load_sessions([str(tmp_path)], unreadable)
    assert [(session["account"], session["videos"]) for session in sessions] == [("a01", 150), ("a01", 200), ("a01", 40)]
    assert unreadable == [(os.path.basename(damaged), "line 6 of impressions.jsonl cannot be read"), (os.path.basename(half), "session.json cannot be read")]
    # The account that dropped still gets its warning, and the sessions left out are named
    assert ad_rate.main(["--dir", str(tmp_path)]) == 2
    printed = capsys.readouterr().out
    assert "WARNING: the ad rate has dropped on a01" in printed and printed.count("LEFT OUT, could not be read") == 2
