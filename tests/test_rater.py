# Python Standard Library Dependencies
import datetime
import json
import os
import threading
import urllib.error
import urllib.request

# External Dependency Imports
import pytest

# Internal Dependency Imports
from tiktok_scraper.Rater import compare, pooled, server

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The rater: saving a person's ratings of a recording, comparing them with the detector's
# log, and the local web server behind the rating page. The recordings here are made-up
# folders; the "video" is a few bytes, already in its browser-playable form.

START = datetime.datetime(2026, 12, 2, 10, 0, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-7)))


def at(seconds):
    return (START + datetime.timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def make_recording(output_dir, name="20261202at100000_18M_calgary_02NK", videos=None, parts=1, log=True):
    # videos: [(start_s, end_s, is_ad)] on the recording's clock
    folder = os.path.join(output_dir, *name.split("/"))
    os.makedirs(os.path.join(folder, "frames"))
    files = ["recording.mkv"] + [f"recording_{number}.mkv" for number in range(2, parts + 1)]
    record = {"recorder": "scrcpy 5.0.1", "parts": [
        {"file": file, "started_at": at(1000 * number), "ended_at": at(1000 * number + 600)} for number, file in enumerate(files)
    ]}
    with open(os.path.join(folder, "recording.json"), "w", encoding="utf-8") as file:
        json.dump(record, file)
    for name_ in files:
        for path in (os.path.join(folder, name_), os.path.join(folder, name_ + server.PLAYABLE_SUFFIX)):
            with open(path, "wb") as file:
                file.write(bytes(range(256)) * 4)
    if log:
        with open(os.path.join(folder, "impressions.jsonl"), "w", encoding="utf-8") as file:
            for index, (start, end, is_ad) in enumerate(videos or [], start=1):
                file.write(json.dumps({
                    "index": index, "shown_at": at(start), "left_at": at(end), "dwell_s": end - start, "is_ad": is_ad,
                    "account": f"creator {index}", "caption": f"caption {index}", "matched_label": "Ad" if is_ad else None,
                    "matched_text": "Ad" if is_ad else "Friends", "match_score": 100 if is_ad else 38, "frame_path": f"frames/{index:06d}.jpg"
                }) + "\n")
                with open(os.path.join(folder, "frames", f"{index:06d}.jpg"), "wb") as frame:
                    frame.write(b"\xff\xd8jpeg")
        with open(os.path.join(folder, "session.json"), "w", encoding="utf-8") as file:
            json.dump({"account_label": "a01", "demographic": "18M", "location": "calgary", "device": {"model": "Pixel 4"}}, file)
    return folder


def rate(folder, ads, watched=600, finished=True, rater="sf", part="recording.mkv"):
    # ads: [(start_s, end_s)] or [(start_s, end_s, {"unsure": True, ...})]
    marked = [dict({"part": part, "start_s": ad[0], "end_s": ad[1]}, **(ad[2] if len(ad) > 2 else {})) for ad in ads]
    return compare.save_ratings(folder, rater, {"finished": finished, "parts": {part: {"rated_until_s": watched}}, "ads": marked})


# Ten videos of 10 s each from 0 to 100 s; videos 3 and 7 are flagged by the detector
TEN_VIDEOS = [(10 * number, 10 * number + 10, number in (2, 6)) for number in range(10)]


# ------------------------------ saving ratings ------------------------------

def test_saved_ads_get_clock_times_and_are_put_in_order(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    saved = rate(folder, [(61.5, 70.25, {"label": "Ad badge", "note": "  shoes "}), (20, 30)], finished=False, rater=" SF ")
    assert saved["rater"] == "sf"
    assert [(ad["start_s"], ad["end_s"]) for ad in saved["ads"]] == [(20.0, 30.0), (61.5, 70.25)]
    assert saved["ads"][1]["start_at"] == at(61.5) and saved["ads"][1]["end_at"] == at(70.25)
    assert saved["ads"][1]["label"] == "Ad badge" and saved["ads"][1]["note"] == "shoes"
    assert compare.load_ratings(folder, "sf") == saved
    assert compare.list_raters(folder) == [{"rater": "sf", "finished": False, "ads": 2, "saved_at": saved["saved_at"]}]


@pytest.mark.parametrize("submitted, message", [
    ({"ads": [{"part": "recording.mkv", "start_s": 30, "end_s": 20}]}, "end after it starts"),
    ({"ads": [{"part": "../../etc/passwd", "start_s": 1, "end_s": 2}]}, "no video file"),
    ({"finished": True, "ads": [{"part": "recording.mkv", "start_s": 30, "end_s": None}]}, "no end"),
])
def test_a_rating_that_makes_no_sense_is_refused(tmp_path, submitted, message):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    with pytest.raises(ValueError, match=message):
        compare.save_ratings(folder, "sf", submitted)
    assert not os.path.exists(compare.ratings_path(folder, "sf"))


def test_an_ad_still_being_marked_can_be_saved_while_rating_goes_on(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    saved = compare.save_ratings(folder, "sf", {"finished": False, "ads": [{"part": "recording.mkv", "start_s": 30, "end_s": None}]})
    assert saved["ads"][0]["end_s"] is None and saved["ads"][0]["end_at"] is None


def test_a_rater_needs_a_name(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    with pytest.raises(ValueError, match="needs a name"):
        compare.save_ratings(folder, " ?? ", {"ads": []})


# ------------------------------ comparing with the detector ------------------------------

def test_caught_missed_and_false_flags_are_counted(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # The rater saw ads at videos 3 (caught) and 5 (missed); the detector also flagged video 7 (false flag)
    rate(folder, [(20.4, 29.5), (41, 50)])
    result = compare.compare_folder(folder, "sf")
    assert (result["rated_ads"], result["caught"], result["missed"]) == (2, 1, 1)
    assert (result["detector_flags"], result["right_flags"], result["false_flags"]) == (2, 1, 1)
    assert result["sensitivity"] == 0.5 and result["precision"] == 0.5
    assert result["videos_compared"] == 10 and result["ordinary_videos"] == 8
    assert result["specificity"] == pytest.approx(7 / 8)
    # The miss says where it is in the recording and what the log has there
    missed = result["missed_ads"][0]
    assert (missed["number"], missed["part"], missed["start_s"]) == (2, "recording.mkv", 41.0)
    assert [video["index"] for video in missed["videos"]] == [5]
    assert missed["videos"][0]["frame_path"] == "frames/000005.jpg"
    flag = result["false_flag_videos"][0]
    assert (flag["index"], flag["part"], flag["at_s"]) == (7, "recording.mkv", 60.0)
    assert "ad 2 at 0:41-0:50" in compare.report(result) and "video 7 at 1:00" in compare.report(result)


def test_only_what_the_rater_watched_is_compared(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # Stopped watching at 44 s: the flag on video 7 (60-70 s) is outside what was rated, so it is not a false
    # flag, and video 5 (40-50 s) is left out because less than half of it was watched
    rate(folder, [(20, 30)], watched=44)
    result = compare.compare_folder(folder, "sf")
    assert result["videos_compared"] == 4
    assert (result["detector_flags"], result["false_flags"]) == (1, 0)
    assert result["sensitivity"] == 1.0 and result["precision"] == 1.0
    assert result["watched_seconds"] == 44.0


def test_an_ad_marked_beyond_what_was_watched_is_left_out(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # The rater played the first 44 s, then jumped ahead and marked something at 80 s without watching up to it
    rate(folder, [(20, 30), (80, 90)], watched=44)
    result = compare.compare_folder(folder, "sf")
    assert (result["rated_ads"], result["missed"], result["rated_ads_not_watched"]) == (1, 0, 1)
    assert "beyond what the rater watched" in compare.report(result)


def test_a_mark_that_only_clips_the_next_video_does_not_claim_it(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # The rater pressed "end" two seconds late, into video 4: that video is not part of the ad
    rate(folder, [(20, 32)])
    result = compare.compare_folder(folder, "sf")
    assert [video["index"] for video in result["caught_ads"][0]["videos"]] == [3]
    assert result["false_flags"] == 1  # video 7 only


def test_a_short_mark_inside_a_long_video_still_matches_it(tmp_path):
    # An ad the collector stayed on for 25 s to record; the rater marked only the 6 s the label showed
    folder = make_recording(tmp_path, videos=[(0, 10, False), (10, 35, True), (35, 45, False)])
    rate(folder, [(12, 18)], watched=45)
    result = compare.compare_folder(folder, "sf")
    assert (result["caught"], result["false_flags"]) == (1, 0)


def test_unsure_ads_are_counted_and_also_set_aside(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30), (40, 50, {"unsure": True})])
    result = compare.compare_folder(folder, "sf")
    assert result["sensitivity"] == 0.5
    assert result["rated_ads_unsure"] == 1 and result["sensitivity_sure_only"] == 1.0


def test_a_rated_ad_with_no_video_in_the_log_is_a_miss_and_is_pointed_out(tmp_path):
    folder = make_recording(tmp_path, videos=[(0, 10, False), (30, 40, False)])
    rate(folder, [(15, 25)], watched=40)
    result = compare.compare_folder(folder, "sf")
    assert result["missed"] == 1 and result["rated_ads_with_no_video"] == 1
    assert "no logged video at that time" in compare.report(result)


def test_ads_in_a_second_video_file_are_matched_by_its_own_start_time(tmp_path):
    # The second file starts 1000 s after the first; a video at 1020-1030 s is 20-30 s into it
    folder = make_recording(tmp_path, videos=[(20, 30, False), (1020, 1030, True)], parts=2)
    compare.save_ratings(folder, "sf", {"finished": True, "parts": {"recording.mkv": {"rated_until_s": 600}, "recording_2.mkv": {"rated_until_s": 600}},
                                        "ads": [{"part": "recording_2.mkv", "start_s": 21, "end_s": 29}]})
    result = compare.compare_folder(folder, "sf")
    assert (result["rated_ads"], result["caught"], result["false_flags"]) == (1, 1, 0)
    assert result["caught_ads"][0]["videos"][0]["index"] == 2


def test_nothing_is_compared_until_the_rating_is_finished(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30)], finished=False)
    with pytest.raises(ValueError, match="not finished"):
        compare.compare_folder(folder, "sf")
    assert compare.load_ratings(folder, "sf")["compared_at"] is None


def test_a_recording_without_a_log_says_so(tmp_path):
    folder = make_recording(tmp_path, name="recordings/20261202at100000_02NK", log=False)
    rate(folder, [(20, 30)])
    with pytest.raises(ValueError, match="no detector log"):
        compare.compare_folder(folder, "sf")


def test_changing_a_rating_after_seeing_the_comparison_is_recorded(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30)])
    compare.compare_folder(folder, "sf")
    seen = compare.load_ratings(folder, "sf")
    assert seen["compared_at"] is not None and not seen["edited_after_comparison"]
    # Saving the same rating again (the page saves often) changes nothing
    assert not rate(folder, [(20, 30)])["edited_after_comparison"]
    # Adding the ad the detector found, after seeing that it found it, is marked
    changed = rate(folder, [(20, 30), (60, 70)])
    assert changed["edited_after_comparison"] and changed["compared_at"] == seen["compared_at"]
    assert compare.compare_folder(folder, "sf")["edited_after_comparison"]
    assert "changed after" in compare.report(compare.compare_folder(folder, "sf"))


def test_wilson_range():
    assert compare.wilson(0, 0) is None
    low, high = compare.wilson(9, 10)
    assert low == pytest.approx(0.596, abs=0.002) and high == pytest.approx(0.982, abs=0.002)
    assert compare.wilson(10, 10)[1] == 1.0


# ------------------------------ the web server ------------------------------

@pytest.fixture
def site(tmp_path):
    make_recording(tmp_path, videos=TEN_VIDEOS)
    make_recording(tmp_path, name="recordings/20261203at090000_TXKX", log=False)
    # A session folder with no recording is not listed
    os.makedirs(tmp_path / "20261201at100000_18M_calgary_02NK")
    running = server.serve(str(tmp_path), port=0)
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{running.server_address[1]}"

    def ask(path, body=None, headers=None):
        # Returns (status, headers, body bytes)
        request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), headers=headers or {})
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read()
    yield ask, tmp_path
    running.shutdown()
    running.server_close()


SESSION = "folder=20261202at100000_18M_calgary_02NK&rater=sf"


def test_the_page_and_the_list_of_recordings(site):
    ask, output = site
    status, headers, body = ask("/")
    assert status == 200 and b"<title>Ad rater</title>" in body
    status, headers, body = ask("/api/recordings")
    recordings = json.loads(body)
    assert [recording["id"] for recording in recordings] == ["recordings/20261203at090000_TXKX", "20261202at100000_18M_calgary_02NK"]
    assert recordings[1]["account_label"] == "a01" and recordings[1]["has_log"] and not recordings[0]["has_log"]
    # The list must not give away what the detector found
    assert "is_ad" not in body.decode() and "ads_found" not in body.decode()


def test_ratings_are_saved_and_read_back_through_the_server(site):
    ask, output = site
    status, headers, body = ask("/api/ratings?" + SESSION)
    assert status == 200 and json.loads(body)["ads"] == []
    rating = {"finished": False, "parts": {"recording.mkv": {"rated_until_s": 50}}, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]}
    status, headers, body = ask("/api/ratings?" + SESSION, body=rating)
    assert status == 200 and json.loads(body)["ads"][0]["start_at"] == at(20)
    assert json.loads(ask("/api/ratings?" + SESSION)[2])["parts"] == {"recording.mkv": {"rated_until_s": 50.0}}
    assert os.path.exists(output / "20261202at100000_18M_calgary_02NK" / "ratings_sf.json")
    # A rating that makes no sense comes back as a plain message
    status, headers, body = ask("/api/ratings?" + SESSION, body={"ads": [{"part": "recording.mkv", "start_s": 9, "end_s": 3}]})
    assert status == 400 and "end after it starts" in json.loads(body)["error"]


def test_the_detector_stays_hidden_until_the_rating_is_finished(site):
    ask, output = site
    rating = {"finished": False, "parts": {"recording.mkv": {"rated_until_s": 600}}, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]}
    ask("/api/ratings?" + SESSION, body=rating)
    assert ask("/api/compare?" + SESSION)[0] == 409
    assert ask("/frame?" + SESSION + "&path=frames/000003.jpg")[0] == 409
    ask("/api/ratings?" + SESSION, body=dict(rating, finished=True))
    status, headers, body = ask("/api/compare?" + SESSION)
    assert status == 200 and json.loads(body)["caught"] == 1 and json.loads(body)["false_flags"] == 1
    status, headers, body = ask("/frame?" + SESSION + "&path=frames/000003.jpg")
    assert status == 200 and headers["Content-Type"] == "image/jpeg"
    # Another rater who has not finished still cannot see it
    assert ask("/api/compare?folder=20261202at100000_18M_calgary_02NK&rater=jd")[0] == 409


def test_the_video_is_sent_whole_or_in_the_piece_asked_for(site):
    ask, output = site
    whole = bytes(range(256)) * 4
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv")
    assert status == 200 and body == whole and headers["Accept-Ranges"] == "bytes" and headers["Content-Type"] == "video/mp4"
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=100-199"})
    assert status == 206 and body == whole[100:200] and headers["Content-Range"] == "bytes 100-199/1024"
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=1000-"})
    assert status == 206 and body == whole[1000:] and headers["Content-Range"] == "bytes 1000-1023/1024"
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=-24"})
    assert status == 206 and body == whole[-24:]
    assert ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=5000-"})[0] == 416


@pytest.mark.parametrize("path", [
    "/video?folder=..&rater=sf&part=recording.mkv",
    "/video?folder=../../etc&rater=sf&part=passwd",
    "/video?folder=20261202at100000_18M_calgary_02NK&rater=sf&part=session.json",
    "/video?folder=20261202at100000_18M_calgary_02NK&rater=sf&part=../ratings_sf.json",
    "/api/ratings?folder=20261201at100000_18M_calgary_02NK&rater=sf",
    "/api/ratings?folder=recordings/../20261202at100000_18M_calgary_02NK&rater=sf",
    "/frame?folder=20261202at100000_18M_calgary_02NK&rater=sf&path=../session.json",
    "/nothing-here",
])
def test_nothing_outside_the_recordings_can_be_reached(site, path):
    ask, output = site
    rate(str(output / "20261202at100000_18M_calgary_02NK"), [(20, 30)])
    assert ask(path)[0] == 404


def test_requests_from_another_site_are_refused(site):
    ask, output = site
    assert ask("/api/recordings", headers={"Host": "evil.example"})[0] == 403
    rating = {"finished": False, "ads": []}
    assert ask("/api/ratings?" + SESSION, body=rating, headers={"Origin": "https://evil.example"})[0] == 403
    assert ask("/api/ratings?" + SESSION, body=rating, headers={"Origin": "http://127.0.0.1:8765"})[0] == 200


def test_a_playable_copy_is_made_when_there_is_none(tmp_path, monkeypatch):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    os.remove(os.path.join(folder, "recording.mkv" + server.PLAYABLE_SUFFIX))
    made = []

    def make(source, target):
        made.append((os.path.basename(source), os.path.basename(target)))
        with open(target, "wb") as file:
            file.write(b"mp4")
    monkeypatch.setattr(server, "make_playable", make)
    running = server.serve(str(tmp_path), port=0)
    try:
        running.playable_copy(folder, "recording.mkv")
        # Not made a second time while the recording has not changed
        running.playable_copy(folder, "recording.mkv")
    finally:
        running.server_close()
    assert made == [("recording.mkv", "recording.mkv.rater.mp4")]


# ------------------------------ the detector run over a recording ------------------------------

from tiktok_scraper.Rater import replay


def words(account, caption, flag=None):
    # What one look at the screen gives back, in the shape replay.read_image returns
    lines = [line for line in [account, caption] if line]
    return {"text": {"account": account, "caption": caption, "lines": lines, "identifying": lines},
            "flag": flag, "score": 100 if flag else 30, "matched_text": flag or "Friends", "read_ms": 1.0, "source": "test", "image": None}


COOKING = words("cooking with sam", "the easiest weeknight pasta you will ever make #pasta #dinner")
SHOES = words("runfast shoes", "new season colours are here, shop the full range today #running")
SHOES_AD = words("runfast shoes", "new season colours are here, shop the full range today #running", flag="Ad")
DANCE = words("dance daily", "learning this routine took me three whole weeks #dance #fyp")
MID_SWIPE = words("cooking wi", "runfast sh the easiest new season")
NOTHING = words("", "")


class FakeFrames:
    # A recording as a list of (seconds, what the screen shows); each "picture" is what a look at it reads
    def __init__(self, pictures, length=None):
        self.pictures = list(pictures)
        self.length = length if length is not None else (self.pictures[-1][0] if self.pictures else 0.0)
        self.last_time = 0.0

    def advance_to(self, seconds):
        while self.pictures:
            time_, picture = self.pictures.pop(0)
            self.last_time = time_
            if time_ >= seconds:
                return time_, picture
        return None

    def close(self):
        pass


def every_tenth(spans):
    # spans: [(from_s, to_s, look)] -> a picture every 0.1 s
    pictures = []
    for start, end, look in spans:
        tick = round(start * 10)
        while tick < round(end * 10):
            pictures.append((tick / 10, look))
            tick += 1
    return pictures


def run_replay(tmp_path, spans, **kwargs):
    folder = make_recording(tmp_path, log=False, **kwargs)
    record = replay.run(folder, read=lambda picture: picture, save=lambda path, image: None,
                        open_frames=lambda path: FakeFrames(every_tenth(spans)), engine="test")
    return folder, record, compare.load_impressions(folder, "recording")


def test_a_recording_is_split_into_videos_where_the_text_changes(tmp_path):
    folder, record, rows = run_replay(tmp_path, [(0, 6, COOKING), (6, 14, SHOES_AD), (14, 20, DANCE)])
    assert [(row["account"], row["is_ad"]) for row in rows] == [("cooking with sam", False), ("runfast shoes", True), ("dance daily", False)]
    # Each video runs from the look where its text first changed to the next one's. The recording is looked
    # at once a second, so a change is noticed up to a second after it happened.
    for row, changed_at in zip(rows, [0, 6, 14]):
        late = (compare.parse_time(row["shown_at"]) - compare.parse_time(at(changed_at))).total_seconds()
        assert 0 <= late < replay.SAMPLE_SECONDS
    assert rows[1]["left_at"] == rows[2]["shown_at"]
    assert rows[1]["matched_label"] == "Ad" and rows[0]["reads"] >= 5
    assert rows[-1]["close_reason"] == "recording_end"
    assert rows[0]["detector_run"] == "recording" and rows[0]["frame_path"].startswith("frames_from_recording/")
    assert record["videos"] == 3 and record["ocr_engine"] == "test" and record["sample_seconds"] == replay.SAMPLE_SECONDS
    # The collector's own log name is left alone
    assert compare.logs_present(folder) == {"collector": False, "recording": True}


def test_a_look_that_lands_mid_swipe_is_not_a_video_of_its_own(tmp_path):
    # The look at 6.0 s catches the swipe between two videos; the settled look 0.4 s later is the new video
    folder, record, rows = run_replay(tmp_path, [(0, 6, COOKING), (6, 6.3, MID_SWIPE), (6.3, 12, SHOES)])
    assert [row["account"] for row in rows] == ["cooking with sam", "runfast shoes"]
    assert compare.parse_time(rows[1]["shown_at"]) == compare.parse_time(at(6))


def test_one_odd_look_does_not_split_a_video(tmp_path):
    # A single misread in the middle of a video: the second look shows the same video again
    folder, record, rows = run_replay(tmp_path, [(0, 5, COOKING), (5, 5.2, MID_SWIPE), (5.2, 10, COOKING)])
    assert [row["account"] for row in rows] == ["cooking with sam"]


def test_a_label_that_shows_late_still_marks_the_video(tmp_path):
    folder, record, rows = run_replay(tmp_path, [(0, 4, SHOES), (4, 9, SHOES_AD), (9, 12, DANCE)])
    assert [(row["account"], row["is_ad"]) for row in rows] == [("runfast shoes", True), ("dance daily", False)]
    assert rows[0]["label_read"] > 1


def test_looks_with_nothing_read_do_not_start_a_video_each(tmp_path):
    folder, record, rows = run_replay(tmp_path, [(0, 5, NOTHING), (5, 10, COOKING)])
    assert [row["account"] for row in rows] == ["", "cooking with sam"]
    assert not rows[0]["advance_confirmed"]


def test_a_second_video_file_is_timed_from_its_own_start(tmp_path):
    folder = make_recording(tmp_path, log=False, parts=2)
    files = {"recording.mkv": [(0, 5, COOKING)], "recording_2.mkv": [(0, 5, SHOES_AD)]}
    shares = []
    replay.run(folder, progress=shares.append, read=lambda picture: picture, save=lambda path, image: None,
               open_frames=lambda path: FakeFrames(every_tenth(files[os.path.basename(path)]), length=5.0), engine="test")
    rows = compare.load_impressions(folder, "recording")
    # The second file starts 1000 s after the first on the clock
    assert compare.parse_time(rows[1]["shown_at"]) == compare.parse_time(at(1000))
    assert shares == sorted(shares) and 0.4 < shares[len(shares) // 2] < 0.7 and shares[-1] <= 1.0


def test_a_run_that_is_stopped_leaves_no_log_to_compare(tmp_path):
    folder = make_recording(tmp_path, log=False)
    looks = []
    result = replay.run(folder, read=lambda picture: looks.append(picture) or picture, save=lambda path, image: None,
                        open_frames=lambda path: FakeFrames(every_tenth([(0, 30, COOKING)])), should_stop=lambda: len(looks) >= 3)
    assert result is None
    assert compare.logs_present(folder)["recording"] is False


def test_running_again_replaces_the_earlier_run(tmp_path):
    folder, record, rows = run_replay(tmp_path, [(0, 6, COOKING), (6, 12, SHOES)])
    replay.run(folder, read=lambda picture: picture, save=lambda path, image: None, open_frames=lambda path: FakeFrames(every_tenth([(0, 6, DANCE)])), engine="test")
    assert [row["account"] for row in compare.load_impressions(folder, "recording")] == ["dance daily"]


def test_a_rating_is_compared_with_the_run_over_the_recording(tmp_path):
    folder, record, rows = run_replay(tmp_path, [(0, 6, COOKING), (6, 14, SHOES_AD), (14, 20, DANCE), (20, 28, SHOES)])
    # The rater saw two ads: the detector flagged the first and missed the second (no label was read)
    rate(folder, [(6.3, 13.8), (20.5, 27.5)], watched=28)
    result = compare.compare_folder(folder, "sf")
    assert result["log"] == "recording"
    assert (result["rated_ads"], result["caught"], result["missed"], result["false_flags"]) == (2, 1, 1, 0)
    assert "the detector run over the recording" in compare.report(result)


def test_the_collectors_own_log_is_compared_first_when_both_are_there(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    replay.run(folder, read=lambda picture: picture, save=lambda path, image: None, open_frames=lambda path: FakeFrames(every_tenth([(0, 100, COOKING)])), engine="test")
    rate(folder, [(20, 30)], watched=100)
    assert compare.compare_folder(folder, "sf")["log"] == "collector"
    from_recording = compare.compare_folder(folder, "sf", log="recording")
    assert from_recording["log"] == "recording" and from_recording["caught"] == 0
    assert from_recording["logs_present"] == {"collector": True, "recording": True}


def test_the_page_can_start_the_detector_and_watch_it_finish(site, monkeypatch):
    ask, output = site
    hand_scrolled = "recordings/20261203at090000_TXKX"
    release = threading.Event()

    def fake_run(folder, progress=None, should_stop=None):
        progress(0.5)
        release.wait(timeout=10)
        return replay.run(folder, read=lambda picture: picture, save=lambda path, image: None,
                          open_frames=lambda path: FakeFrames(every_tenth([(0, 6, COOKING), (6, 12, SHOES_AD)])), engine="test")
    monkeypatch.setattr(server.replay, "run_with_collector_settings", fake_run)

    def listed():
        return next(recording for recording in json.loads(ask("/api/recordings")[2]) if recording["id"] == hand_scrolled)
    assert listed()["has_log"] is False and listed()["detector"] is None
    status, headers, body = ask("/api/detect?folder=" + hand_scrolled, body={})
    assert status == 202
    for _ in range(200):
        if listed()["detector"]["progress"] == 0.5:
            break
        threading.Event().wait(0.01)
    assert listed()["detector"]["state"] == "running"
    # Only one runs at a time
    assert ask("/api/detect?" + SESSION, body={})[0] == 409
    release.set()
    for _ in range(300):
        if listed()["detector"]["state"] != "running":
            break
        threading.Event().wait(0.01)
    done = listed()
    assert done["detector"]["state"] == "done" and done["has_log"] and done["logs"] == {"collector": False, "recording": True}
    # What the list says about the run does not give away what it found
    assert "ad" not in done["detector"]["message"].lower().replace("read", "")
    # The run is hidden until the rating is finished, then compared
    hand = "folder=" + hand_scrolled + "&rater=sf"
    assert ask("/api/compare?" + hand)[0] == 409
    ask("/api/ratings?" + hand, body={"finished": True, "parts": {"recording.mkv": {"rated_until_s": 12}}, "ads": [{"part": "recording.mkv", "start_s": 6.2, "end_s": 11.5}]})
    result = json.loads(ask("/api/compare?" + hand)[2])
    assert result["log"] == "recording" and result["caught"] == 1 and result["missed"] == 0


def test_a_detector_run_that_fails_says_why(site, monkeypatch):
    ask, output = site

    def broken(folder, progress=None, should_stop=None):
        raise RuntimeError("the screen reader could not start")
    monkeypatch.setattr(server.replay, "run_with_collector_settings", broken)
    ask("/api/detect?" + SESSION, body={})
    for _ in range(300):
        job = json.loads(ask("/api/recordings")[2])[1]["detector"]
        if job and job["state"] != "running":
            break
        threading.Event().wait(0.01)
    assert job["state"] == "failed" and "screen reader could not start" in job["message"]
    # A failed run does not block the next one
    assert ask("/api/detect?" + SESSION, body={})[0] == 202


# ------------------------------ every rating taken together ------------------------------

FIRST = "20261202at100000_18M_calgary_02NK"
SECOND = "20261204at100000_18M_calgary_02NK"


def two_recordings(tmp_path):
    # The first recording is rated by two people who agree on video 3 and each mark one ad the other does not
    # (sf video 5, jd video 7); the detector flagged videos 3 and 7. The second is rated by sf alone.
    first = make_recording(tmp_path, name=FIRST, videos=TEN_VIDEOS)
    rate(first, [(20, 30, {"label": "Ad badge"}), (40, 50, {"label": "No label", "unsure": True})], watched=100, rater="sf")
    rate(first, [(21, 29, {"label": "Ad badge"}), (60, 70, {"label": "Sponsored"})], watched=100, rater="jd")
    second = make_recording(tmp_path, name=SECOND, videos=[(0, 10, False), (10, 20, True)])
    rate(second, [(10, 20, {"label": "Sponsored"})], watched=20, rater="sf")
    return [(FIRST, first), (SECOND, second)]


def test_agreement_between_two_judges():
    result = pooled.cohen(20, 5, 10, 15)
    assert result["kappa"] == pytest.approx(0.4) and result["agreement"] == pytest.approx(0.7)
    assert result["positive_agreement"] == pytest.approx(40 / 55) and result["negative_agreement"] == pytest.approx(30 / 45)
    low, high = result["kappa_range"]
    assert low < 0.4 < high
    # Two judges who never say yes agree completely, but there is nothing for kappa to measure
    nothing = pooled.cohen(0, 0, 0, 12)
    assert nothing["agreement"] == 1.0 and nothing["kappa"] is None
    assert pooled.cohen(0, 0, 0, 0)["agreement"] is None


def test_krippendorffs_alpha_matches_a_worked_example():
    # Krippendorff's own example for two observers and ten units
    first = [0, 1, 0, 0, 0, 0, 0, 0, 1, 0]
    second = [1, 1, 1, 0, 0, 1, 0, 0, 0, 0]
    result = pooled.krippendorff([list(pair) for pair in zip(first, second)])
    assert result["videos"] == 10 and result["alpha"] == pytest.approx(0.095, abs=0.001)
    # A video only one person judged shows nothing about agreement; all-the-same answers give no value
    assert pooled.krippendorff([[1], [0, 0], [1, 1]])["videos"] == 2
    assert pooled.krippendorff([[0, 0], [0, 0]])["alpha"] is None


def test_the_detector_is_counted_against_every_rating(tmp_path):
    result = pooled.pooled(two_recordings(tmp_path))
    assert (result["recordings"], result["ratings"], result["log"], result["held_back"]) == (2, 3, "collector", [])
    everything = result["detector"]["all"]
    assert (everything["ratings"], everything["videos"], everything["rated_ads"], everything["caught"], everything["missed"]) == (3, 22, 5, 4, 1)
    assert (everything["detector_flags"], everything["right_flags"], everything["false_flags"]) == (5, 4, 1)
    assert everything["sensitivity"] == pytest.approx(0.8) and everything["precision"] == pytest.approx(0.8)
    assert everything["sensitivity_sure_only"] == 1.0
    assert everything["agreement"]["both"] == 4 and everything["agreement"]["first_only"] == 1 and everything["agreement"]["second_only"] == 1
    assert everything["ads_per_100_rater"] == pytest.approx(100 * 5 / 22) and everything["ads_per_100_detector"] == pytest.approx(100 * 5 / 22)
    by_rater = {row["rater"]: row for row in result["detector"]["by_rater"]}
    assert (by_rater["sf"]["rated_ads"], by_rater["sf"]["caught"], by_rater["sf"]["false_flags"]) == (3, 2, 1)
    assert (by_rater["jd"]["rated_ads"], by_rater["jd"]["caught"], by_rater["jd"]["false_flags"]) == (2, 2, 0)
    assert by_rater["jd"]["agreement"]["kappa"] == 1.0
    labels = {label["label"]: (label["rated"], label["caught"]) for label in result["detector"]["by_label"]}
    assert labels == {"Ad badge": (2, 2), "Sponsored": (2, 2), "No label": (1, 0)}
    # Every flag in these made-up logs was for the text "Ad"; one of the five was not an ad to its rater
    assert [(reason["label"], reason["flags"], reason["right"]) for reason in result["detector"]["flags_by_label"]] == [("Ad", 5, 4)]


def test_videos_the_raters_agree_and_disagree_about(tmp_path):
    result = pooled.pooled(two_recordings(tmp_path))
    agreed = result["detector"]["agreed"]
    # Only the first recording has two raters: they agree on video 3 (an ad) and on seven ordinary videos
    assert (agreed["recordings"], agreed["videos"], agreed["ads"], agreed["ads_flagged"], agreed["ordinary"], agreed["ordinary_flagged"]) == (1, 8, 1, 1, 7, 0)
    disputed = result["detector"]["disputed"]
    # Videos 5 and 7 split them; the detector flagged 7, which is jd's reading of both
    assert (disputed["videos"], disputed["flagged"]) == (2, 1)
    assert {side["rater"]: (side["detector_agreed"], side["videos"]) for side in disputed["by_rater"]} == {"jd": (2, 2), "sf": (0, 2)}
    assert result["alpha"]["videos"] == 10 and result["alpha"]["alpha"] is not None


def test_rater_against_rater(tmp_path):
    result = pooled.pooled(two_recordings(tmp_path))
    pair, = result["pairs"]
    assert (pair["first"], pair["second"], pair["recordings"], pair["shared_seconds"]) == ("jd", "sf", 1, 100.0)
    assert (pair["matched"], pair["first_only"], pair["second_only"]) == (1, 1, 1)
    assert pair["ad_agreement"] == pytest.approx(0.5)
    assert (pair["median_start_difference_s"], pair["median_end_difference_s"]) == (1.0, 1.0)
    assert (pair["labels_compared"], pair["labels_same"]) == (1, 1)
    # 8 s of the 28 s either of them called an ad were called one by both
    assert pair["time_overlap"] == pytest.approx(8 / 30)
    assert (pair["videos"]["both"], pair["videos"]["first_only"], pair["videos"]["second_only"], pair["videos"]["neither"]) == (1, 1, 1, 7)
    people = {person["rater"]: person for person in result["raters"]}
    assert (people["sf"]["recordings"], people["sf"]["ads"], people["sf"]["unsure"], people["sf"]["watched_seconds"]) == (2, 3, 1, 120.0)
    assert people["sf"]["labels"] == {"Ad badge": 1, "No label": 1, "Sponsored": 1}
    assert people["jd"]["median_ad_seconds"] == 9.0
    assert "jd and sf" in pooled.report(result) and "with jd on 2 of 2" in pooled.report(result)


def test_two_raters_are_only_compared_over_what_both_watched(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30), (80, 90)], watched=100, rater="sf")
    # jd stopped at 50 s, so sf's ad at 80 s is not something jd missed
    rate(folder, [(20, 30)], watched=50, rater="jd")
    pair, = pooled.pooled([(FIRST, folder)])["pairs"]
    assert (pair["matched"], pair["first_only"], pair["second_only"], pair["shared_seconds"]) == (1, 0, 0, 50.0)
    assert pair["videos"]["total"] == 5


def test_a_rater_is_not_shown_recordings_they_have_not_finished(tmp_path):
    folders = two_recordings(tmp_path)
    result = pooled.pooled(folders, viewer="jd")
    assert result["recordings"] == 1 and result["held_back"] == [SECOND]
    assert [row["id"] for row in result["by_recording"]] == [FIRST]
    assert result["detector"]["all"]["ratings"] == 2
    # Seeing the figures is written down like seeing a comparison, for the viewer only
    assert compare.load_ratings(folders[0][1], "jd")["compared_at"] is not None
    assert compare.load_ratings(folders[0][1], "sf")["compared_at"] is None
    # A rating started but not finished holds its recording back as well
    rate(folders[1][1], [], watched=5, finished=False, rater="jd")
    assert pooled.pooled(folders, viewer="jd")["held_back"] == [SECOND]
    # Someone who has rated nothing is shown nothing
    assert pooled.pooled(folders, viewer="new")["recordings"] == 0


def test_printing_the_figures_does_not_count_as_seeing_them(tmp_path):
    folders = two_recordings(tmp_path)
    pooled.pooled(folders, viewer="sf", mark_seen=False)
    pooled.pooled(folders)
    assert compare.load_ratings(folders[0][1], "sf")["compared_at"] is None


def test_the_two_kinds_of_log_are_never_mixed(tmp_path):
    folders = two_recordings(tmp_path)
    # A third recording has only a detector run over the recording
    third = make_recording(tmp_path, name="recordings/20261205at100000_TXKX", videos=[(0, 10, True)])
    os.replace(os.path.join(third, "impressions.jsonl"), os.path.join(third, "impressions_from_recording.jsonl"))
    rate(third, [(0, 10)], watched=10, rater="sf")
    folders.append(("recordings/20261205at100000_TXKX", third))
    result = pooled.pooled(folders)
    assert result["log"] == "collector" and result["logs"] == {"collector": 2, "recording": 1}
    assert result["recordings"] == 3 and result["detector"]["all"]["ratings"] == 3
    # The rater's own figures still take in all three recordings
    assert {person["rater"]: person["recordings"] for person in result["raters"]}["sf"] == 3
    replayed = pooled.pooled(folders, log="recording")
    assert (replayed["detector"]["all"]["ratings"], replayed["detector"]["all"]["caught"]) == (1, 1)
    # With nothing but runs over recordings, those are what is counted
    assert pooled.pooled(folders[2:])["log"] == "recording"


def test_the_statistics_page_gets_only_what_its_rater_may_see(site):
    ask, output = site
    folder = str(output / FIRST)
    rate(folder, [(20, 30)], watched=100, rater="sf")
    rate(folder, [(20, 30)], watched=100, finished=False, rater="jd")
    status, headers, body = ask("/api/statistics")
    assert status == 400 and b"initials" in body
    status, headers, body = ask("/api/statistics?rater=sf")
    figures = json.loads(body)
    assert status == 200 and figures["recordings"] == 1 and figures["detector"]["all"]["caught"] == 1
    # jd is part way through the same recording and gets nothing about it
    status, headers, body = ask("/api/statistics?rater=jd")
    figures = json.loads(body)
    assert figures["recordings"] == 0 and figures["held_back"] == [FIRST] and figures["by_recording"] == []
    assert figures["detector"]["all"]["detector_flags"] == 0

