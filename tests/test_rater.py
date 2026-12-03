# Python Standard Library Dependencies
import datetime
import json
import os
import shutil
import subprocess
import threading
import time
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


def make_recording(output_dir, name="20261202at100000_18M_calgary_02NK", videos=None, parts=1, log=True, log_time=None):
    # videos: [(start_s, end_s, is_ad)] on the recording's clock. log_time: how the log writes a time, if not as at() does.
    log_time = log_time or at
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
                    "index": index, "shown_at": log_time(start), "left_at": log_time(end), "dwell_s": end - start, "is_ad": is_ad,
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
    # The label is stored under the detector's own name for it, whichever way the page wrote it
    assert saved["ads"][1]["label"] == "Ad" and saved["ads"][1]["note"] == "shoes"
    assert compare.load_ratings(folder, "sf") == saved
    # The list of raters says who and whether they finished, never how many ads they found
    assert compare.list_raters(folder) == [{"rater": "sf", "finished": False, "saved_at": saved["saved_at"]}]


@pytest.mark.parametrize("submitted, message", [
    ({"ads": [{"part": "recording.mkv", "start_s": 30, "end_s": 20}]}, "end after it starts"),
    ({"ads": [{"part": "../../etc/passwd", "start_s": 1, "end_s": 2}]}, "no video file"),
    ({"finished": True, "ads": [{"part": "recording.mkv", "start_s": 30, "end_s": None}]}, "no end"),
    # A start and an end that are the same once stored (the same frame of the video)
    ({"ads": [{"part": "recording.mkv", "start_s": 10.0004, "end_s": 10.0003}]}, "end after it starts"),
    ({"ads": [{"part": "recording.mkv", "start_s": 10.0001, "end_s": 10.0004}]}, "end after it starts"),
    ({"ads": [{"part": "recording.mkv", "end_s": 20}]}, "start is not a number"),
    ({"ads": [{"part": "recording.mkv", "start_s": "ten", "end_s": 20}]}, "start is not a number"),
    ({"ads": [{"part": "recording.mkv", "start_s": 1, "end_s": float("inf")}]}, "end is not a number"),
    ({"ads": [{"part": "recording.mkv", "start_s": 1, "end_s": 2, "label": "Brand deal"}]}, "not one of the labels"),
    ({"ads": ["not an ad"]}, "could not be read"),
    ({"ads": {"part": "recording.mkv"}}, "could not be read"),
    ({"parts": [1, 2], "ads": []}, "could not be read"),
    (["a list"], "could not be read"),
    ("a string", "could not be read"),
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
        compare.compare_folder(folder, "sf", mark_seen=True)
    assert compare.load_ratings(folder, "sf")["compared_at"] is None


def test_a_recording_without_a_log_says_so(tmp_path):
    folder = make_recording(tmp_path, name="recordings/20261202at100000_02NK", log=False)
    rate(folder, [(20, 30)])
    with pytest.raises(ValueError, match="no detector log"):
        compare.compare_folder(folder, "sf")


def seen_rating(tmp_path):
    # A finished rating whose rater has seen the comparison
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30, {"label": "Ad", "note": "shoes"})], watched=100)
    compare.compare_folder(folder, "sf", mark_seen=True)
    seen = compare.load_ratings(folder, "sf")
    assert seen["compared_at"] is not None and not seen["edited_after_comparison"]
    return folder, seen


def test_changing_a_rating_after_seeing_the_comparison_is_recorded(tmp_path):
    folder, seen = seen_rating(tmp_path)
    # Reopening it to add the ad the detector found, after seeing that it found it, is marked
    changed = rate(folder, [(20, 30, {"label": "Ad", "note": "shoes"}), (60, 70)], watched=100, finished=False)
    assert changed["edited_after_comparison"] and changed["compared_at"] == seen["compared_at"]
    # The mark stays once the rating is finished again, and when the ad is taken back out
    assert rate(folder, [(20, 30, {"label": "Ad", "note": "shoes"})], watched=100)["edited_after_comparison"]
    assert compare.compare_folder(folder, "sf")["edited_after_comparison"]
    assert "changed after" in compare.report(compare.compare_folder(folder, "sf"))


@pytest.mark.parametrize("ads, watched, edited", [
    # Reopening and finishing again with nothing changed is not a change
    ([(20, 30, {"label": "Ad", "note": "shoes"})], 100, False),
    # Nor is a note, which nothing is counted from
    ([(20, 30, {"label": "Ad", "note": "running shoes, the blue ones"})], 100, False),
    # Each thing the figures rest on is: where an ad is, what marked it, whether the rater was sure...
    ([(20, 31, {"label": "Ad", "note": "shoes"})], 100, True),
    ([(20, 30, {"label": "Sponsored", "note": "shoes"})], 100, True),
    ([(20, 30, {"label": "Ad", "note": "shoes", "unsure": True})], 100, True),
    # ...and how far was watched, which decides which of the detector's flags count as false
    ([(20, 30, {"label": "Ad", "note": "shoes"})], 600, True),
    ([(20, 30, {"label": "Ad", "note": "shoes"})], 50, True),
])
def test_what_counts_as_a_change_after_seeing_the_comparison(tmp_path, ads, watched, edited):
    folder, seen = seen_rating(tmp_path)
    assert rate(folder, ads, watched=watched, finished=False)["edited_after_comparison"] is edited
    assert rate(folder, ads, watched=watched)["edited_after_comparison"] is edited


def test_a_finished_rating_does_not_change_until_it_is_reopened(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    first = rate(folder, [(20, 30)], watched=44)
    # The page saves often: the same rating again is taken, and nothing is written
    assert rate(folder, [(20, 30)], watched=44) == first
    # Playing a finished rating's video must not stretch what was watched, where no ad could be marked
    with pytest.raises(ValueError, match="Reopen it"):
        rate(folder, [(20, 30)], watched=100)
    with pytest.raises(ValueError, match="Reopen it"):
        rate(folder, [(20, 30), (60, 70)], watched=44)
    assert compare.load_ratings(folder, "sf") == first
    assert compare.compare_folder(folder, "sf")["videos_compared"] == 4


def test_a_rating_saved_somewhere_else_is_not_overwritten(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # The page sends back which saved rating it started from
    first = compare.save_ratings(folder, "sf", {"based_on": None, "finished": False, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]},
                                 now=START)
    second = compare.save_ratings(folder, "sf", {"based_on": first["saved_at"], "finished": False, "ads": []}, now=START + datetime.timedelta(seconds=1))
    # A second tab that loaded the first save knows nothing of the second: its save is refused, not written over it
    with pytest.raises(compare.Conflict, match="NOT been saved"):
        compare.save_ratings(folder, "sf", {"based_on": first["saved_at"], "finished": False, "ads": [{"part": "recording.mkv", "start_s": 1, "end_s": 2}]})
    assert compare.load_ratings(folder, "sf") == second


def test_ratings_saved_with_the_older_label_names_are_read_under_the_new_ones(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    saved = rate(folder, [(20, 30)], finished=False)
    saved["ads"][0]["label"] = "Paid promotion"
    compare.write_ratings(folder, "sf", saved)
    assert compare.load_ratings(folder, "sf")["ads"][0]["label"] == "Paid Promotion"
    # Every label the detector can report is one a rater can give, under the same name
    stored = [name for name, shown in compare.RATER_LABELS]
    assert all(label in stored for label in compare.SPONSORED_FLAGS + compare.BADGE_LABELS)


def test_the_edge_of_what_was_watched_is_the_same_for_ads_and_videos(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # Watching stopped two seconds into the ad at 60 s, which the rater had marked and the detector flagged.
    # The ad counts (it starts inside what was watched), so the video that is it counts too, although its
    # middle is past where the watching stopped. The detector was right and is not marked as having missed it.
    rate(folder, [(60, 70)], watched=62)
    result = compare.compare_folder(folder, "sf")
    assert (result["rated_ads"], result["caught"], result["missed"], result["rated_ads_with_no_video"]) == (1, 1, 0, 0)
    assert result["sensitivity"] == 1.0
    # Videos 1 to 6 by their middles, and video 7 because it is the ad; video 3's flag is the one false flag
    assert result["videos_compared"] == 7 and result["false_flags"] == 1


def test_a_video_is_an_ad_when_half_of_the_shorter_overlaps(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # Exactly half of videos 3 and 4 each: both are the ad, and video 3's flag catches it
    rate(folder, [(25, 35)])
    result = compare.compare_folder(folder, "sf")
    assert [video["index"] for video in result["caught_ads"][0]["videos"]] == [3, 4]
    # Six seconds of video 3 and four of video 4: only video 3 is the ad
    rate(folder, [(24, 34)], finished=False)
    rate(folder, [(24, 34)])
    assert [video["index"] for video in compare.compare_folder(folder, "sf")["caught_ads"][0]["videos"]] == [3]
    # Four seconds of video 3 and six of the unflagged video 4: the ad is video 4, so it was missed
    rate(folder, [(26, 36)], finished=False)
    rate(folder, [(26, 36)])
    result = compare.compare_folder(folder, "sf")
    assert result["caught"] == 0 and [video["index"] for video in result["missed_ads"][0]["videos"]] == [4]
    # ...and the flag on video 3 is then a false one, with video 7's
    assert result["false_flags"] == 2


def test_an_ad_over_a_flagged_and_an_unflagged_video_is_caught(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    # One mark over videos 3 (flagged) and 4 (not): one flag among the videos that are the ad is enough
    rate(folder, [(20, 40)])
    result = compare.compare_folder(folder, "sf")
    assert (result["rated_ads"], result["caught"]) == (1, 1)
    assert [(video["index"], video["flagged"]) for video in result["caught_ads"][0]["videos"]] == [(3, True), (4, False)]
    # Video 4 is part of a rated ad, so it is not one of the ordinary videos the detector left alone
    assert result["ordinary_videos"] == 8


def test_one_logged_video_under_two_marks_is_the_ad_it_shares_more_with(tmp_path):
    # The log has one long flagged video where the rater marked two ads. A logged video is one thing, so it
    # can only be one of them: the one it shares more time with. The other mark has no video and is a miss.
    folder = make_recording(tmp_path, videos=[(0, 10, False), (10, 35, True), (35, 45, False)])
    rate(folder, [(11, 20), (22, 34)], watched=45)
    result = compare.compare_folder(folder, "sf")
    assert [ad["number"] for ad in result["caught_ads"]] == [2] and [ad["number"] for ad in result["missed_ads"]] == [1]
    assert result["rated_ads_with_no_video"] == 1 and result["right_flags"] == 1


def test_times_from_another_time_zone_line_up(tmp_path):
    # The same log written in UTC, as a log copied from another machine might be
    def in_utc(seconds):
        return (START + datetime.timedelta(seconds=seconds)).astimezone(datetime.timezone.utc).isoformat(timespec="milliseconds")
    folder = make_recording(tmp_path, videos=TEN_VIDEOS, log_time=in_utc)
    rate(folder, [(20.4, 29.5), (41, 50)])
    result = compare.compare_folder(folder, "sf")
    assert (result["caught"], result["missed"], result["false_flags"], result["videos_compared"]) == (1, 1, 1, 10)


def test_a_log_whose_times_have_no_time_zone_is_refused_in_words(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS, log_time=lambda seconds: (START + datetime.timedelta(seconds=seconds)).replace(tzinfo=None).isoformat())
    rate(folder, [(20, 30)])
    with pytest.raises(ValueError, match="time zone"):
        compare.compare_folder(folder, "sf", mark_seen=True)
    # A comparison that could not be made is not counted as seen
    assert compare.load_ratings(folder, "sf")["compared_at"] is None


def test_a_log_cut_off_part_way_through_a_line_says_which_line(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    with open(os.path.join(folder, "impressions.jsonl"), "a", encoding="utf-8") as file:
        file.write('{"index": 11, "shown_at": "2026-12-0')
    rate(folder, [(20, 30)])
    with pytest.raises(ValueError, match="Line 11 of impressions.jsonl"):
        compare.compare_folder(folder, "sf")


def test_a_start_time_that_was_a_guess_is_pointed_out(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    with open(os.path.join(folder, "recording.json"), encoding="utf-8") as file:
        record = json.load(file)
    # The recorder never heard scrcpy say it had started, so the start time is when it was launched
    record["parts"][0]["start_time_from"] = "launch"
    with open(os.path.join(folder, "recording.json"), "w", encoding="utf-8") as file:
        json.dump(record, file)
    rate(folder, [(20, 30)])
    result = compare.compare_folder(folder, "sf")
    assert result["start_time_guessed"] == ["recording.mkv"] and "is a guess" in compare.report(result)
    figures = pooled.pooled([(FIRST, folder)])
    assert figures["start_time_guessed"] == [FIRST] and "is a guess" in pooled.report(figures)


def test_ads_are_placed_by_the_recordings_own_record(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30)])
    assert compare.compare_folder(folder, "sf")["caught"] == 1
    # The recording's start time is put right afterwards: it really began 20 s later than first written.
    # The ad and what was watched both move with it, since both are worked out from the record.
    with open(os.path.join(folder, "recording.json"), encoding="utf-8") as file:
        record = json.load(file)
    record["parts"][0]["started_at"] = at(20)
    with open(os.path.join(folder, "recording.json"), "w", encoding="utf-8") as file:
        json.dump(record, file)
    result = compare.compare_folder(folder, "sf")
    # 20 to 30 s into the recording is now 40 to 50 s on the clock: video 5, which was not flagged
    assert result["caught"] == 0 and [video["index"] for video in result["missed_ads"][0]["videos"]] == [5]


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


def test_the_list_gives_nothing_away_about_ads(site):
    ask, output = site
    folder = str(output / FIRST)
    # One rater has finished and found two ads; the one looking at the list has only started
    rate(folder, [(20, 30), (40, 50)], watched=100, rater="jd")
    rate(folder, [], watched=10, finished=False, rater="sf")
    listed = json.loads(ask("/api/recordings")[2])[1]
    # Exactly these and nothing else: not what the detector found, and not how many ads another rater found
    assert set(listed) == {"id", "started_at", "parts", "logs", "has_log", "detector", "account_label", "demographic", "location", "model", "raters"}
    assert [set(entry) for entry in listed["raters"]] == [{"rater", "finished", "saved_at"}] * 2
    assert [(entry["rater"], entry["finished"]) for entry in listed["raters"]] == [("jd", True), ("sf", False)]
    assert all(set(part) == {"file", "started_at", "ended_at", "start_time_from"} for part in listed["parts"])
    assert listed["logs"] == {"collector": True, "recording": False} and listed["detector"] is None


def test_a_rating_is_read_by_whoever_gives_its_name(site):
    ask, output = site
    rate(str(output / FIRST), [(20, 30), (40, 50)], watched=100, rater="jd")
    # There are no accounts: the name in the request is all the server knows about who is asking, so it cannot
    # tell jd from someone who typed "jd". Keeping to one's own name is a rule for the raters (see the README).
    # What the server does guarantee is that nothing about jd's rating reaches a request made under another name.
    assert len(json.loads(ask("/api/ratings?folder=" + FIRST + "&rater=jd")[2])["ads"]) == 2
    assert json.loads(ask("/api/ratings?" + SESSION)[2])["ads"] == []
    assert b'"ads"' not in ask("/api/recordings")[2]


def test_a_damaged_folder_is_named_and_does_not_hide_the_others(site):
    ask, output = site
    rate(str(output / FIRST), [(20, 30)], watched=100)
    # A recording whose record was cut off while being written, and a copy that Windows gave a name with spaces
    broken = make_recording(output, name="20261206at100000_18M_calgary_02NK", videos=TEN_VIDEOS)
    rate(broken, [(20, 30)], watched=100)
    with open(os.path.join(broken, "recording.json"), "w", encoding="utf-8") as file:
        file.write('{"recorder": "scrcpy 5.0.1", "parts": [{"file": "recor')
    shutil.copytree(str(output / FIRST), str(output / (FIRST + " - Copy")))
    status, headers, body = ask("/api/recordings")
    listed = json.loads(body)
    assert status == 200 and [entry["id"] for entry in listed] == ["20261206at100000_18M_calgary_02NK", "recordings/20261203at090000_TXKX", FIRST]
    assert listed[0]["unreadable"].startswith("recording.json cannot be read") and "unreadable" not in listed[2]
    assert server.folders_left_out(str(output)) == [FIRST + " - Copy"]
    # The figures leave the damaged one out by name and still count the rest
    figures = json.loads(ask("/api/statistics?rater=sf")[2])
    assert figures["recordings"] == 1 and [entry["id"] for entry in figures["unreadable"]] == ["20261206at100000_18M_calgary_02NK"]
    assert "LEFT OUT, could not be read: 20261206at100000_18M_calgary_02NK" in pooled.report(figures)


def test_ratings_are_saved_and_read_back_through_the_server(site):
    ask, output = site
    status, headers, body = ask("/api/ratings?" + SESSION)
    assert status == 200 and json.loads(body)["ads"] == []
    # The labels an ad can be marked with come from the server, so the page and the figures use the same names
    assert json.loads(body)["labels"] == [list(label) for label in compare.RATER_LABELS]
    rating = {"finished": False, "parts": {"recording.mkv": {"rated_until_s": 50}}, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]}
    status, headers, body = ask("/api/ratings?" + SESSION, body=rating)
    assert status == 200 and json.loads(body)["ads"][0]["start_at"] == at(20)
    assert json.loads(ask("/api/ratings?" + SESSION)[2])["parts"] == {"recording.mkv": {"rated_until_s": 50.0}}
    assert os.path.exists(output / "20261202at100000_18M_calgary_02NK" / "ratings_sf.json")
    # A rating that makes no sense comes back as a plain message
    status, headers, body = ask("/api/ratings?" + SESSION, body={"ads": [{"part": "recording.mkv", "start_s": 9, "end_s": 3}]})
    assert status == 400 and "end after it starts" in json.loads(body)["error"]
    # So does something that is not a rating at all, or is far too long
    for nonsense in (["a", "list"], "a string", {"ads": [{"part": "recording.mkv"}]}):
        status, headers, body = ask("/api/ratings?" + SESSION, body=nonsense)
        assert status == 400 and json.loads(body)["error"]
    status, headers, body = ask("/api/ratings?" + SESSION, body={"ads": [], "padding": "x" * (server.LONGEST_BODY + 1)})
    assert status == 400 and "too long" in json.loads(body)["error"]


def test_a_save_from_a_page_that_is_out_of_date_is_refused(site):
    ask, output = site
    first = json.loads(ask("/api/ratings?" + SESSION, body={"based_on": None, "finished": False, "ads": []})[2])
    ask("/api/ratings?" + SESSION, body={"based_on": first["saved_at"], "finished": False, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]})
    # Another tab still holds the first save
    status, headers, body = ask("/api/ratings?" + SESSION, body={"based_on": first["saved_at"], "finished": False, "ads": []})
    assert status == 409 and "NOT been saved" in json.loads(body)["error"]
    assert len(json.loads(ask("/api/ratings?" + SESSION)[2])["ads"]) == 1


def test_a_damaged_rating_file_is_the_servers_problem_not_the_raters(site, capsys):
    ask, output = site
    with open(output / FIRST / "ratings_sf.json", "w", encoding="utf-8") as file:
        file.write('{"rater": "sf", "ads": [')
    status, headers, body = ask("/api/ratings?" + SESSION, body={"finished": False, "ads": []})
    # Named for what it is, so the rater does not go looking for a mistake in what they marked,
    # and printed where the server runs
    assert status == 500 and "ratings_sf.json cannot be read" in json.loads(body)["error"]
    assert "not with your rating" in json.loads(body)["error"]
    assert "ratings_sf.json cannot be read" in capsys.readouterr().out
    # The same for a log cut off part way through a line, which must not read as "this rating is not finished"
    os.remove(output / FIRST / "ratings_sf.json")
    rate(str(output / FIRST), [(20, 30)], watched=100)
    with open(output / FIRST / "impressions.jsonl", "a", encoding="utf-8") as file:
        file.write('{"session_id": "x", "index": 11, "shown')
    status, headers, body = ask("/api/compare?" + SESSION)
    assert status == 500 and "Line 11 of impressions.jsonl cannot be read" in json.loads(body)["error"]


def test_saves_and_comparisons_at_the_same_time_do_not_trip_over_each_other(site):
    ask, output = site
    rating = {"finished": True, "parts": {"recording.mkv": {"rated_until_s": 100}}, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]}
    ask("/api/ratings?" + SESSION, body=rating)
    statuses = []

    def hammer(path, body):
        for _ in range(25):
            statuses.append(ask(path, body=body)[0])
    threads = [threading.Thread(target=hammer, args=("/api/ratings?" + SESSION, rating)) for _ in range(3)]
    threads += [threading.Thread(target=hammer, args=("/api/compare?" + SESSION, None)), threading.Thread(target=hammer, args=("/api/statistics?rater=sf", None))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses == [200] * 125
    assert compare.load_ratings(str(output / FIRST), "sf")["finished"]
    assert not os.path.exists(output / FIRST / "ratings_sf.json.part")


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
    assert ask("/frame?folder=20261202at100000_18M_calgary_02NK&rater=jd&path=frames/000003.jpg")[0] == 409


def test_frames_from_a_run_over_the_recording_are_hidden_the_same_way(site):
    ask, output = site
    os.makedirs(output / FIRST / replay.FRAMES_FOLDER)
    with open(output / FIRST / replay.FRAMES_FOLDER / "000001.jpg", "wb") as file:
        file.write(b"\xff\xd8jpeg")
    path = "/frame?" + SESSION + "&path=" + replay.FRAMES_FOLDER + "/000001.jpg"
    assert ask(path)[0] == 409
    rate(str(output / FIRST), [(20, 30)], watched=100)
    status, headers, body = ask(path)
    assert status == 200 and body == b"\xff\xd8jpeg"
    # A run that is still being made is not served
    assert ask("/frame?" + SESSION + "&path=" + replay.FRAMES_FOLDER + replay.BEING_MADE + "/000001.jpg")[0] == 404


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
    assert status == 206 and body == whole[-24:] and headers["Content-Range"] == "bytes 1000-1023/1024"
    # An end past the end of the file is cut back to it; so is a tail longer than the file
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=1000-5000"})
    assert status == 206 and body == whole[1000:] and headers["Content-Range"] == "bytes 1000-1023/1024" and headers["Content-Length"] == "24"
    status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": "bytes=-5000"})
    assert status == 206 and body == whole and headers["Content-Range"] == "bytes 0-1023/1024"
    # A piece that starts past the end, or ends before it starts, cannot be given
    for impossible in ("bytes=5000-", "bytes=1024-", "bytes=200-100"):
        status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": impossible})
        assert status == 416 and headers["Content-Range"] == "bytes */1024"
    # A request for pieces in a form this server does not handle gets the whole file
    for unknown in ("bytes=abc", "bytes=0-1,5-6", "lines=1-2"):
        status, headers, body = ask("/video?" + SESSION + "&part=recording.mkv", headers={"Range": unknown})
        assert status == 200 and body == whole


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
    for host in ("evil.example", "127.0.0.1.evil.example", "localhost.evil.example:8765", "evil.example:8765"):
        assert ask("/api/recordings", headers={"Host": host})[0] == 403
    assert ask("/api/recordings", headers={"Host": "localhost:8765"})[0] == 200
    rating = {"finished": False, "ads": []}
    # A page on another site, or one with no site at all (a file, a sandboxed frame), can neither save nor read
    for origin in ("https://evil.example", "http://127.0.0.1.evil.example", "null"):
        assert ask("/api/ratings?" + SESSION, body=rating, headers={"Origin": origin})[0] == 403
        assert ask("/api/ratings?" + SESSION, headers={"Origin": origin})[0] == 403
        assert ask("/api/recordings", headers={"Origin": origin})[0] == 403
    assert ask("/api/ratings?" + SESSION, body=rating, headers={"Origin": "http://127.0.0.1:8765"})[0] == 200


def test_a_recording_beside_the_output_folder_cannot_be_reached(tmp_path):
    # The folder that is served has a real recording right above it, so a request that climbed out would find one
    make_recording(tmp_path / "Output", videos=TEN_VIDEOS)
    for name in ("recording.json", "recording.mkv", "recording.mkv" + server.PLAYABLE_SUFFIX):
        shutil.copy(str(tmp_path / "Output" / FIRST / name), str(tmp_path / name))
    assert server.folder_path(str(tmp_path / "Output"), FIRST) is not None
    for climbing in ("..", ".", "../Output/" + FIRST, FIRST + "/..", "recordings/..", ".hidden", "recordings/.."):
        assert server.folder_path(str(tmp_path / "Output"), climbing) is None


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
    # A recording that has changed since the copy was made is copied again
    later = time.time() + 60
    os.utime(os.path.join(folder, "recording.mkv"), (later, later))
    running = server.serve(str(tmp_path), port=0)
    try:
        running.playable_copy(folder, "recording.mkv")
    finally:
        running.server_close()
    assert len(made) == 2


def write_video(path, pictures, b_frames=True):
    # A small real video file. pictures: [(seconds, grey level)], one picture each, at those times.
    av = pytest.importorskip("av")
    np = pytest.importorskip("numpy")
    with av.open(path, "w") as container:
        stream = container.add_stream("libx264", rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 128, "yuv420p"
        if not b_frames:
            stream.codec_context.max_b_frames = 0
        for seconds, grey in pictures:
            frame = av.VideoFrame.from_ndarray(np.full((128, 64, 3), grey, dtype=np.uint8), format="bgr24")
            frame.pts = round(seconds * 30)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


@pytest.mark.parametrize("b_frames", [True, False])
def test_the_playable_copy_keeps_every_picture_from_the_first(tmp_path, b_frames):
    av = pytest.importorskip("av")
    # A video with pictures stored out of order has no decode time on its first packets when read from an .mkv.
    # Dropping those loses the opening picture, and with it everything up to the next whole picture.
    source = str(tmp_path / "recording.mkv")
    write_video(source, [(number / 30, (number * 3) % 250) for number in range(90)], b_frames)
    server.make_playable(source, source + server.PLAYABLE_SUFFIX)
    with av.open(source + server.PLAYABLE_SUFFIX) as playable:
        times = [frame.time for frame in playable.decode(playable.streams.video[0])]
    assert len(times) == 90 and times[0] == 0.0 and times[-1] == pytest.approx(89 / 30, abs=0.002)
    assert not os.path.exists(source + server.PLAYABLE_SUFFIX + ".part")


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
    # A recording as a list of (seconds, what the screen shows); each "picture" is what a look at it reads.
    # Like the real thing (replay.VideoFrames), a look gives the picture that was on screen at that time: the
    # last one at or before it. A recording has no picture for a stretch in which nothing on screen moved.
    def __init__(self, pictures, length=None):
        self.pictures = list(pictures)
        self.length = length if length is not None else (self.pictures[-1][0] if self.pictures else 0.0)
        self.last_time = 0.0
        self.closed = False

    def advance_to(self, seconds):
        if not self.pictures or seconds > max(self.length, self.pictures[-1][0]):
            self.last_time = max(self.length, self.pictures[-1][0]) if self.pictures else 0.0
            return None
        shown = [entry for entry in self.pictures if entry[0] <= seconds]
        time_, picture = shown[-1] if shown else self.pictures[0]
        self.last_time = max(seconds, time_)
        return self.last_time, picture

    def close(self):
        self.closed = True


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
    result = replay.run(folder, progress=looks.append, read=lambda picture: picture, save=lambda path, image: None,
                        open_frames=lambda path: FakeFrames(every_tenth([(0, 30, COOKING)])), should_stop=lambda: len(looks) >= 3)
    assert result is None
    assert compare.logs_present(folder)["recording"] is False
    assert sorted(os.listdir(folder)) == ["frames", "recording.json", "recording.mkv", "recording.mkv.rater.mp4"]


def save_marker(path, image):
    with open(path, "wb") as file:
        file.write(b"\xff\xd8jpeg")


def pictured(spans):
    # The same looks, each with a picture to store as the video's frame
    return [(start, end, dict(look, image="a picture")) for start, end, look in spans]


def test_running_again_replaces_the_earlier_run(tmp_path):
    folder = make_recording(tmp_path, log=False)
    replay.run(folder, read=lambda picture: picture, save=save_marker, open_frames=lambda path: FakeFrames(every_tenth(pictured([(0, 6, COOKING), (6, 12, SHOES), (12, 18, DANCE)]))), engine="test")
    assert sorted(os.listdir(os.path.join(folder, replay.FRAMES_FOLDER))) == ["000001.jpg", "000002.jpg", "000003.jpg"]
    replay.run(folder, read=lambda picture: picture, save=save_marker, open_frames=lambda path: FakeFrames(every_tenth(pictured([(0, 6, DANCE)]))), engine="test")
    rows = compare.load_impressions(folder, "recording")
    assert [row["account"] for row in rows] == ["dance daily"]
    # The earlier run's frames went with it, and the rows name the folder the frames are in now
    assert os.listdir(os.path.join(folder, replay.FRAMES_FOLDER)) == ["000001.jpg"] and rows[0]["frame_path"] == replay.FRAMES_FOLDER + "/000001.jpg"
    assert not any(name.endswith(replay.BEING_MADE) for name in os.listdir(folder))


def test_a_run_that_fails_or_is_stopped_leaves_the_earlier_run_in_place(tmp_path):
    folder = make_recording(tmp_path, log=False)
    first = replay.run(folder, read=lambda picture: picture, save=save_marker, open_frames=lambda path: FakeFrames(every_tenth(pictured([(0, 6, COOKING), (6, 12, SHOES_AD)]))), engine="test")

    def before():
        with open(os.path.join(folder, replay.RECORD_FILE), encoding="utf-8") as file:
            return compare.load_impressions(folder, "recording"), sorted(os.listdir(os.path.join(folder, replay.FRAMES_FOLDER))), json.load(file)
    kept = before()
    assert [row["account"] for row in kept[0]] == ["cooking with sam", "runfast shoes"] and kept[2] == first

    def reader_breaks(picture):
        raise RuntimeError("the screen reader stopped")
    with pytest.raises(RuntimeError):
        replay.run(folder, read=reader_breaks, save=save_marker, open_frames=lambda path: FakeFrames(every_tenth(pictured([(0, 6, DANCE)]))), engine="test")
    assert before() == kept
    # The video file cannot be opened at all
    def cannot_open(path):
        raise OSError("not a video")
    with pytest.raises(OSError):
        replay.run(folder, read=lambda picture: picture, save=save_marker, open_frames=cannot_open, engine="test")
    assert before() == kept
    looks = []
    assert replay.run(folder, progress=looks.append, read=lambda picture: picture, save=save_marker,
                      open_frames=lambda path: FakeFrames(every_tenth(pictured([(0, 30, DANCE)]))), should_stop=lambda: len(looks) >= 3) is None
    assert before() == kept
    assert not any(name.endswith(replay.BEING_MADE) for name in os.listdir(folder))


def test_a_file_no_picture_can_be_read_from_fails_the_run(tmp_path):
    # An empty log here would read as "the detector found no ads" and every rated ad would count as missed
    folder = make_recording(tmp_path, log=False, parts=2)
    files = {"recording.mkv": [(0, 5, COOKING)], "recording_2.mkv": []}
    opened = []

    def open_frames(path):
        opened.append(FakeFrames(every_tenth(files[os.path.basename(path)]), length=5.0))
        return opened[-1]
    with pytest.raises(ValueError, match="No picture could be read from recording_2.mkv"):
        replay.run(folder, read=lambda picture: picture, save=lambda path, image: None, open_frames=open_frames, engine="test")
    assert compare.logs_present(folder)["recording"] is False
    assert len(opened) == 2 and all(frames.closed for frames in opened)


def test_a_video_that_stays_still_is_read_as_what_was_on_screen(tmp_path):
    # A recording only has a picture when the screen changed. The ad's one picture comes at 6 s and nothing
    # moves until the next video at 20 s. Every look in between is still looking at the ad.
    folder = make_recording(tmp_path, log=False)
    pictures = every_tenth([(0, 6, COOKING)]) + [(6.0, SHOES_AD)] + every_tenth([(20, 26, DANCE)])
    reads = []
    replay.run(folder, read=lambda picture: reads.append(picture["text"]["account"]) or picture, save=lambda path, image: None,
               open_frames=lambda path: FakeFrames(pictures), engine="test")
    rows = compare.load_impressions(folder, "recording")
    assert [(row["account"], row["is_ad"]) for row in rows] == [("cooking with sam", False), ("runfast shoes", True), ("dance daily", False)]
    # The ad runs from 6 s to the look that first sees the next video, which is up to a second after 20 s
    assert compare.parse_time(rows[1]["shown_at"]) == compare.parse_time(at(6))
    assert 0 <= (compare.parse_time(rows[1]["left_at"]) - compare.parse_time(at(20))).total_seconds() < replay.SAMPLE_SECONDS
    # It counts as looked at each second it was on screen, but a picture that has not changed is only read once
    assert rows[1]["reads"] >= 14 and reads.count("runfast shoes") == 1


def test_video_frames_give_the_picture_on_screen_at_a_time(tmp_path):
    pytest.importorskip("av")
    # Pictures at 0 to 1 s, then nothing until 5 s (the screen was still), then 5 to 6 s. Grey level 40 before, 200 after.
    path = str(tmp_path / "recording.mkv")
    write_video(path, [(number / 30, 40) for number in range(31)] + [(5 + number / 30, 200) for number in range(31)], b_frames=False)
    frames = replay.VideoFrames(path)
    try:
        seen = []
        for seconds in (0.0, 0.5, 2.0, 4.9, 5.0, 5.5):
            at_s, image = frames.advance_to(seconds)
            seen.append((at_s, "before" if image.mean() < 120 else "after", image))
        # At 2 s and 4.9 s the screen still shows the last picture from before, not the next one
        assert [(at_s, which) for at_s, which, _ in seen] == [(0.0, "before"), (0.5, "before"), (2.0, "before"), (4.9, "before"), (5.0, "after"), (5.5, "after")]
        # A picture that has not changed is handed back as the same image, so it need not be read again
        assert seen[2][2] is seen[3][2] and seen[3][2] is not seen[4][2]
        assert frames.length == pytest.approx(6.0, abs=0.1)
        assert frames.advance_to(7.0) is None and frames.last_time == pytest.approx(6.0, abs=0.1)
    finally:
        frames.close()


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
    rate(first, [(20, 30, {"label": "Ad"}), (40, 50, {"label": "No label", "unsure": True})], watched=100, rater="sf")
    rate(first, [(21, 29, {"label": "Ad"}), (60, 70, {"label": "Sponsored"})], watched=100, rater="jd")
    second = make_recording(tmp_path, name=SECOND, videos=[(0, 10, False), (10, 20, True)])
    rate(second, [(10, 20, {"label": "Sponsored"})], watched=20, rater="sf")
    return [(FIRST, first), (SECOND, second)]


def test_agreement_between_two_judges():
    result = pooled.cohen(both=20, first_only=5, second_only=10, neither=15)
    assert result["kappa"] == pytest.approx(0.4) and result["agreement"] == pytest.approx(0.7)
    assert result["positive_agreement"] == pytest.approx(40 / 55) and result["negative_agreement"] == pytest.approx(30 / 45)
    # 1.96 * sqrt(0.7 * 0.3 / 50) / (1 - 0.5) = 0.254 either side
    low, high = result["kappa_range"]
    assert low == pytest.approx(0.146, abs=0.001) and high == pytest.approx(0.654, abs=0.001)
    # Two judges who never say yes agree completely, but there is nothing for kappa to measure
    nothing = pooled.cohen(both=0, first_only=0, second_only=0, neither=12)
    assert nothing["agreement"] == 1.0 and nothing["kappa"] is None
    assert pooled.cohen(both=0, first_only=0, second_only=0, neither=0)["agreement"] is None


def test_krippendorffs_alpha_matches_a_worked_example():
    # Krippendorff's own example for two observers and ten units
    first = [0, 1, 0, 0, 0, 0, 0, 0, 1, 0]
    second = [1, 1, 1, 0, 0, 1, 0, 0, 0, 0]
    result = pooled.krippendorff([list(pair) for pair in zip(first, second)])
    assert result["videos"] == 10 and result["alpha"] == pytest.approx(0.095, abs=0.001)
    # A video only one person judged shows nothing about agreement; all-the-same answers give no value
    assert pooled.krippendorff([[1], [0, 0], [1, 1]])["videos"] == 2
    assert pooled.krippendorff([[0, 0], [0, 0]])["alpha"] is None


def test_krippendorffs_alpha_with_three_judges_and_gaps():
    # Worked by hand. Each video's answers are paired off both ways round, each pair weighing 1 / (answers - 1):
    #   [1,1,1] gives yes-yes 3;  [0,0,0] gives no-no 3 (twice);  [0,0] no-no 2;  [1,1] yes-yes 2;
    #   [1,0,0] gives yes-no 1, no-yes 1 and no-no 1.
    # So yes-yes 5, no-no 9, mixed 2: 6 yeses and 10 noes among 16. Disagreement seen 2/16 = 0.125,
    # expected by chance 2 * 6 * 10 / (16 * 15) = 0.5, and alpha = 1 - 0.125 / 0.5.
    result = pooled.krippendorff([[1, 1, 1], [0, 0, 0], [1, 0, 0], [0, 0], [1, 1], [0, 0, 0]])
    assert result["videos"] == 6 and result["alpha"] == pytest.approx(0.75)


def test_the_detector_is_counted_against_every_rating(tmp_path):
    result = pooled.pooled(two_recordings(tmp_path))
    assert (result["recordings"], result["ratings"], result["log"], result["held_back"]) == (2, 3, "collector", [])
    everything = result["detector"]["all"]
    assert (everything["ratings"], everything["videos"], everything["rated_ads"], everything["caught"], everything["missed"]) == (3, 22, 5, 4, 1)
    assert (everything["detector_flags"], everything["right_flags"], everything["false_flags"]) == (5, 4, 1)
    assert everything["sensitivity"] == pytest.approx(0.8) and everything["precision"] == pytest.approx(0.8)
    assert everything["sensitivity_sure_only"] == 1.0
    assert everything["video_by_video"]["both"] == 4 and everything["video_by_video"]["first_only"] == 1 and everything["video_by_video"]["second_only"] == 1
    assert everything["ads_per_100_rater"] == pytest.approx(100 * 5 / 22) and everything["ads_per_100_detector"] == pytest.approx(100 * 5 / 22)
    by_rater = {row["rater"]: row for row in result["detector"]["by_rater"]}
    assert (by_rater["sf"]["rated_ads"], by_rater["sf"]["caught"], by_rater["sf"]["false_flags"]) == (3, 2, 1)
    assert (by_rater["jd"]["rated_ads"], by_rater["jd"]["caught"], by_rater["jd"]["false_flags"]) == (2, 2, 0)
    assert by_rater["jd"]["video_by_video"]["kappa"] == 1.0
    labels = {label["label"]: (label["rated"], label["caught"]) for label in result["detector"]["by_label"]}
    # The raters' labels carry the detector's own names, so the two tables can be read side by side
    assert labels == {"Ad": (2, 2), "Sponsored": (2, 2), "No label": (1, 0)}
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
    # jd called 18 s an ad and sf 20 s, 8 s of it the same: 8 s of the 30 s that either called an ad
    assert (pair["first_seconds"], pair["second_seconds"], pair["overlap_seconds"]) == (18.0, 20.0, 8.0)
    assert pair["time_overlap"] == pytest.approx(8 / 30)
    assert pair["video_by_video"] == pooled.cohen(both=1, first_only=1, second_only=1, neither=7)
    people = {person["rater"]: person for person in result["raters"]}
    assert (people["sf"]["recordings"], people["sf"]["ads"], people["sf"]["unsure"], people["sf"]["watched_seconds"]) == (2, 3, 1, 120.0)
    assert people["sf"]["labels"] == {"Ad": 1, "No label": 1, "Sponsored": 1}
    # 3 ads in 120 s watched
    assert people["sf"]["ads_per_hour"] == pytest.approx(90.0) and people["sf"]["unsure_share"] == pytest.approx(1 / 3)
    assert people["jd"]["median_ad_seconds"] == 9.0
    assert "jd and sf" in pooled.report(result) and "with jd on 2 of 2" in pooled.report(result)


def test_two_raters_are_only_compared_over_what_both_watched(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30), (80, 90)], watched=100, rater="sf")
    # jd stopped at 50 s, so sf's ad at 80 s is not something jd missed
    rate(folder, [(20, 30)], watched=50, rater="jd")
    pair, = pooled.pooled([(FIRST, folder)])["pairs"]
    assert (pair["matched"], pair["first_only"], pair["second_only"], pair["shared_seconds"]) == (1, 0, 0, 50.0)
    assert pair["video_by_video"]["total"] == 5


def test_a_rater_is_not_shown_recordings_they_have_not_finished(tmp_path):
    folders = two_recordings(tmp_path)
    result = pooled.pooled(folders, viewer="jd", mark_seen=True)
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
    # Nor is a name that comes to nothing once tidied: it must not be taken for the researcher, who sees it all
    for nobody in ("??", "", "  -  "):
        hidden = pooled.pooled(folders, viewer=nobody, mark_seen=True)
        assert hidden["recordings"] == 0 and hidden["held_back"] == [FIRST, SECOND] and hidden["detector"]["all"]["detector_flags"] == 0
    assert pooled.pooled(folders, viewer=None)["recordings"] == 2


def test_printing_the_figures_does_not_count_as_seeing_them(tmp_path):
    folders = two_recordings(tmp_path)
    pooled.pooled(folders, viewer="sf")
    pooled.pooled(folders)
    compare.compare_folder(folders[0][1], "sf")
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


def test_a_recording_with_both_logs_is_counted_from_the_one_asked_for(tmp_path):
    # The collector flagged videos 3 and 7; the run over the recording flagged only video 5
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    shutil.copy(os.path.join(folder, "impressions.jsonl"), os.path.join(folder, "collector.keep"))
    make_recording(tmp_path / "other", videos=[(10 * number, 10 * number + 10, number == 4) for number in range(10)])
    shutil.copy(str(tmp_path / "other" / FIRST / "impressions.jsonl"), os.path.join(folder, "impressions_from_recording.jsonl"))
    rate(folder, [(40, 50)], watched=100)
    live, replayed = pooled.pooled([(FIRST, folder)]), pooled.pooled([(FIRST, folder)], log="recording")
    assert (live["log"], live["detector"]["all"]["caught"], live["detector"]["all"]["false_flags"]) == ("collector", 0, 2)
    assert (replayed["log"], replayed["detector"]["all"]["caught"], replayed["detector"]["all"]["false_flags"]) == ("recording", 1, 0)
    assert replayed["by_recording"][0]["detector_flags"] == 1 and live["by_recording"][0]["detector_flags"] == 2


# Twenty videos of 10 s; the detector flagged videos 3, 7, 11, 15 and 17
TWENTY_VIDEOS = [(10 * number, 10 * number + 10, number in (2, 6, 10, 14, 16)) for number in range(20)]


def test_each_pooled_figure_against_a_hand_worked_example(tmp_path):
    # The rater marked videos 3, 7 and 9. So: 2 caught and 1 missed of 3 rated ads; 5 flags, 2 right and 3 false;
    # 17 ordinary videos, 14 of them left alone. Lopsided on purpose, so that no two figures come out the same.
    folder = make_recording(tmp_path, videos=TWENTY_VIDEOS)
    rate(folder, [(20, 30), (60, 70), (80, 90)], watched=200)
    result = pooled.pooled([(FIRST, folder)])
    counts = result["detector"]["all"]
    assert (counts["videos"], counts["rated_ads"], counts["caught"], counts["missed"]) == (20, 3, 2, 1)
    assert (counts["detector_flags"], counts["right_flags"], counts["false_flags"], counts["ordinary_videos"]) == (5, 2, 3, 17)
    assert counts["sensitivity"] == pytest.approx(2 / 3) and counts["precision"] == pytest.approx(2 / 5)
    assert counts["specificity"] == pytest.approx(14 / 17)
    assert counts["sensitivity_range"] == pytest.approx(compare.wilson(2, 3)) and counts["precision_range"] == pytest.approx(compare.wilson(2, 5))
    assert counts["specificity_range"] == pytest.approx(compare.wilson(14, 17))
    # 2 * (2/3) * (2/5) / (2/3 + 2/5)
    assert counts["f1"] == pytest.approx(0.5)
    # The rater is the first judge and the detector the second: one ad only the rater has, three flags only the detector has
    assert counts["video_by_video"] == pooled.cohen(both=2, first_only=1, second_only=3, neither=14)
    # Agreement 16/20; by chance 0.15 * 0.25 + 0.85 * 0.75 = 0.675; kappa = 0.125 / 0.325
    assert counts["video_by_video"]["kappa"] == pytest.approx(0.125 / 0.325)
    assert counts["video_by_video"]["positive_agreement"] == pytest.approx(4 / 8) and counts["video_by_video"]["negative_agreement"] == pytest.approx(28 / 32)
    assert counts["ads_per_100_rater"] == pytest.approx(15.0) and counts["ads_per_100_detector"] == pytest.approx(25.0)
    # 3 ads in 200 s watched
    person, = result["raters"]
    assert person["ads_per_hour"] == pytest.approx(54.0) and person["median_ad_seconds"] == 10.0
    text = pooled.report(result)
    assert "caught 2, missed 1" in text and "flagged 5, of them false 3" in text and "rater 15.0, detector 25.0" in text


def test_ads_per_100_videos_counts_each_rated_ad_once(tmp_path):
    # The log split one ad into two rows and flagged both; a second ad fell in a gap in the log
    folder = make_recording(tmp_path, videos=[(0, 10, False), (10, 15, True), (15, 20, True), (30, 40, False)])
    rate(folder, [(10, 20), (21, 29)], watched=40)
    counts = pooled.pooled([(FIRST, folder)])["detector"]["all"]
    assert (counts["videos"], counts["rated_ads"], counts["detector_flags"], counts["rated_ads_with_no_video"]) == (4, 2, 2, 1)
    # Two ads by the rater's count, however the log cut them up; two flagged videos by the detector's
    assert counts["ads_per_100_rater"] == pytest.approx(50.0) and counts["ads_per_100_detector"] == pytest.approx(50.0)
    assert counts["video_by_video"]["both"] == 2


def test_three_raters_one_of_whom_stopped_early(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 30)], watched=100, rater="jd")
    rate(folder, [(20, 30)], watched=58, rater="kt")
    rate(folder, [(20, 30), (40, 50)], watched=100, rater="sf")
    result = pooled.pooled([(FIRST, folder)])
    agreed, disputed = result["detector"]["agreed"], result["detector"]["disputed"]
    # All three call video 3 an ad. Video 5 splits them, sf against the other two. kt saw videos 1 to 6 only,
    # so 7 to 10 were judged by two: ordinary to both, though the detector flagged video 7.
    assert (agreed["videos"], agreed["ads"], agreed["ads_flagged"], agreed["ordinary"], agreed["ordinary_flagged"]) == (9, 1, 1, 8, 1)
    assert agreed["sensitivity"] == 1.0 and agreed["specificity"] == pytest.approx(7 / 8)
    assert agreed["specificity_range"] == pytest.approx(compare.wilson(7, 8))
    assert (disputed["videos"], disputed["flagged"]) == (1, 0)
    assert {side["rater"]: (side["detector_agreed"], side["videos"]) for side in disputed["by_rater"]} == {"jd": (1, 1), "kt": (1, 1), "sf": (0, 1)}
    # Six videos judged by three and four by two
    assert result["alpha"] == pooled.krippendorff([[0, 0, 0], [0, 0, 0], [1, 1, 1], [0, 0, 0], [0, 0, 1], [0, 0, 0], [0, 0], [0, 0], [0, 0], [0, 0]])
    assert [(pair["first"], pair["second"], pair["shared_seconds"]) for pair in result["pairs"]] == [("jd", "kt", 58.0), ("jd", "sf", 100.0), ("kt", "sf", 58.0)]


def test_marks_in_different_files_are_not_the_same_ad(tmp_path):
    folder = make_recording(tmp_path, videos=[(20, 30, True), (1020, 1030, True)], parts=2)
    both = {"recording.mkv": {"rated_until_s": 600}, "recording_2.mkv": {"rated_until_s": 600}}
    compare.save_ratings(folder, "sf", {"finished": True, "parts": both, "ads": [{"part": "recording.mkv", "start_s": 20, "end_s": 30}]})
    compare.save_ratings(folder, "jd", {"finished": True, "parts": both, "ads": [{"part": "recording_2.mkv", "start_s": 20, "end_s": 30}]})
    pair, = pooled.pooled([(FIRST, folder)])["pairs"]
    # The same seconds into two different files
    assert (pair["matched"], pair["first_only"], pair["second_only"], pair["overlap_seconds"]) == (0, 1, 1, 0.0)
    assert pair["shared_seconds"] == 1200.0 and pair["time_overlap"] == 0.0


def test_one_long_mark_against_two_short_ones_pairs_with_one_of_them(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(20, 40)], watched=100, rater="sf")
    rate(folder, [(20, 29), (31, 40)], watched=100, rater="jd")
    pair, = pooled.pooled([(FIRST, folder)])["pairs"]
    # jd is the first of the pair. Each mark is paired with at most one of the other rater's.
    assert (pair["matched"], pair["first_only"], pair["second_only"]) == (1, 1, 0)
    assert pair["ad_agreement"] == pytest.approx(2 / 3)


def test_a_mark_that_runs_past_what_both_watched_is_cut_off_there(tmp_path):
    folder = make_recording(tmp_path, videos=TEN_VIDEOS)
    rate(folder, [(45, 60)], watched=100, rater="sf")
    # jd stopped at 50 s, in the middle of the ad, having marked its start
    rate(folder, [(45, 50)], watched=50, rater="jd")
    pair, = pooled.pooled([(FIRST, folder)])["pairs"]
    assert (pair["matched"], pair["first_only"], pair["second_only"]) == (1, 0, 0)
    # Over the 50 s both watched, the two marks are the same five seconds
    assert pair["median_end_difference_s"] == 0.0 and pair["time_overlap"] == 1.0
    assert (pair["first_seconds"], pair["second_seconds"]) == (5.0, 5.0)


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
    # Seeing the figures on the page is written into the viewer's rating, as seeing a comparison is
    assert compare.load_ratings(folder, "sf")["compared_at"] is not None
    # A name that comes to nothing is asked to type one, not shown everything
    for nobody in ("%3F%3F", "", "%20-%20"):
        status, headers, body = ask("/api/statistics?rater=" + nobody)
        assert status == 400 and b"initials" in body
    # jd is part way through the same recording and gets nothing about it
    status, headers, body = ask("/api/statistics?rater=jd")
    figures = json.loads(body)
    assert figures["recordings"] == 0 and figures["held_back"] == [FIRST] and figures["by_recording"] == []
    assert figures["detector"]["all"]["detector_flags"] == 0
    assert compare.load_ratings(folder, "jd")["compared_at"] is None


def test_the_rule_for_what_counts_as_watched(tmp_path):
    # The rule lives in the page, as the function canCount. It is run here with node, if node is installed.
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the page's own code cannot be run")
    with open(server.PAGE_PATH, encoding="utf-8") as file:
        page = file.read()
    start = page.index("function canCount(")
    function = page[start:page.index("\n}\n", start) + 3]
    playing = {"seeking": False, "paused": False, "playbackRate": 1}
    cases = [
        # (state, video, now, done, counts)
        ("played on from the edge of what was watched", {"finished": False, "jumped": False, "lastTime": 10.0}, playing, 10.25, 10.0, True),
        ("played inside what was already watched", {"finished": False, "jumped": False, "lastTime": 5.0}, playing, 5.25, 10.0, False),
        ("the first report after a jump of two seconds", {"finished": False, "jumped": True, "lastTime": 10.0}, playing, 12.0, 10.0, False),
        ("a step forward while paused", {"finished": False, "jumped": False, "lastTime": 10.0}, dict(playing, paused=True), 12.0, 10.0, False),
        ("a report while the jump is still under way", {"finished": False, "jumped": False, "lastTime": 10.0}, dict(playing, seeking=True), 10.2, 10.0, False),
        ("playing on after a jump well past the edge", {"finished": False, "jumped": False, "lastTime": 24.0}, playing, 24.25, 14.0, False),
        ("a finished rating being played", {"finished": True, "jumped": False, "lastTime": 10.0}, playing, 10.25, 10.0, False),
        ("a gap too long to be playing, at this speed", {"finished": False, "jumped": False, "lastTime": 10.0}, playing, 13.0, 10.0, False),
        ("the same gap at three times the speed", {"finished": False, "jumped": False, "lastTime": 10.0}, dict(playing, playbackRate=3), 13.0, 10.0, True),
    ]
    script = function + "\nconst cases = " + json.dumps([case[1:5] for case in cases]) + ";\nconsole.log(JSON.stringify(cases.map((c) => canCount(c[0], c[1], c[2], c[3]))));"
    answers = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert {case[0]: answer for case, answer in zip(cases, answers)} == {case[0]: case[5] for case in cases}



def test_the_page_tidies_a_raters_name_the_way_the_server_does(tmp_path):
    # The page keeps its own copy of the rule (rater() in page.html). If the two differ, the page asks for
    # one rating and the server reads another.
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed, so the page's own code cannot be run")
    with open(server.PAGE_PATH, encoding="utf-8") as file:
        page = file.read()
    start = page.index("function rater() {")
    function = page[start:page.index("\n", start)]
    names = ["sf", " SF ", "J.D.", "Red Deer", "a_01", "??", "", "--a--b--", "Zo\u00eb", "x" * 40]
    script = "const raterBox = {value: ''};\n" + function + "\nconsole.log(JSON.stringify(" + json.dumps(names) + ".map((name) => { raterBox.value = name; return rater(); })));"
    answers = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout)
    assert answers == [compare.clean_rater(name) for name in names]
