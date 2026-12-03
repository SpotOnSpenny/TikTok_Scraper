# Python Standard Library Dependencies
import importlib.util
import json
import os

# External Dependency Imports
import pytest

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The tool that turns a collected session back into a recording to try the rater on.
# The sessions here are a few made-up frames, each a flat grey, and short made-up ad clips.

av = pytest.importorskip("av")
cv2 = pytest.importorskip("cv2")
np = pytest.importorskip("numpy")

TOOL_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools", "make_test_recording.py")


@pytest.fixture
def tool():
    spec = importlib.util.spec_from_file_location("make_test_recording", TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def write_clip(path, grey, pictures=30, rate=30):
    # A short clip of one flat grey, at its own frame rate
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with av.open(path, "w") as container:
        stream = container.add_stream("libx264", rate=rate)
        stream.width, stream.height, stream.pix_fmt = 108, 228, "yuv420p"
        for number in range(pictures):
            frame = av.VideoFrame.from_ndarray(np.full((228, 108, 3), grey, dtype=np.uint8), format="bgr24")
            frame.pts = number
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def make_session(folder, ads=(False, True, False, True)):
    # Video number n's stored frame is a flat grey of level 40 * n
    os.makedirs(os.path.join(folder, "frames"))
    with open(os.path.join(folder, "impressions.jsonl"), "w", encoding="utf-8") as file:
        for index, is_ad in enumerate(ads, start=1):
            cv2.imwrite(os.path.join(folder, "frames", f"{index:06d}.jpg"), np.full((114, 54, 3), 40 * index, dtype=np.uint8))
            file.write(json.dumps({"index": index, "is_ad": is_ad, "frame_path": f"frames/{index:06d}.jpg"}) + "\n")
    return folder


def greys(path):
    # The grey level of each picture in a video, to the nearest 10
    with av.open(path) as video:
        return [int(round(frame.to_ndarray(format="gray").mean() / 10) * 10) for frame in video.decode(video.streams.video[0])]


def test_a_session_is_rebuilt_as_a_recording_the_rater_can_open(tmp_path, tool):
    from tiktok_scraper.Rater import compare, server
    session = make_session(str(tmp_path / "20261124at124812_18M_calgary_02NK"))
    # One clip for the first ad; the second ad has none and falls back to its frame
    write_clip(os.path.join(session, "20261124at124831_0_18M_calgary", "ad.mp4"), grey=200)
    made = tool.build(session, str(tmp_path / "out" / "recordings" / "test_one"), still_seconds=0.2, clip_seconds=0.5)
    assert (made["videos"], made["ads"], made["clips_used"]) == (4, 2, 1)
    # Three stills of 0.2 s and half a second of the clip
    assert made["seconds"] == pytest.approx(1.1, abs=0.05)
    with open(os.path.join(made["folder"], "recording.json"), encoding="utf-8") as file:
        record = json.load(file)
    assert record["made_from"] == "20261124at124812_18M_calgary_02NK"
    assert record["parts"][0]["file"] == "recording.mkv" and record["parts"][0]["started_at"] < record["parts"][0]["ended_at"]
    recording = os.path.join(made["folder"], "recording.mkv")
    with av.open(recording) as video:
        stream = video.streams.video[0]
        # The height scrcpy records at, and a width that keeps the frames' shape
        assert (stream.width, stream.height) == (606, 1280)
    # In the order the session saw them: video 1's frame, the first ad's clip, video 3's frame, the second ad's own frame
    assert greys(recording) == [40] * 6 + [200] * 15 + [120] * 6 + [160] * 6
    assert sorted(os.listdir(made["folder"])) == ["recording.json", "recording.mkv"]
    # The rater lists it and can make the copy the browser plays, with every picture from the first
    assert [part["file"] for part in compare.load_parts(made["folder"])] == ["recording.mkv"]
    assert server.find_recordings(str(tmp_path / "out")) == ["recordings/test_one"]
    server.make_playable(recording, recording + server.PLAYABLE_SUFFIX)
    assert greys(recording + server.PLAYABLE_SUFFIX) == greys(recording)


def test_clips_go_to_the_ads_in_the_order_they_were_seen(tmp_path, tool):
    session = make_session(str(tmp_path / "session"), ads=(True, False, True))
    write_clip(os.path.join(session, "20261124at124831_0_18M_calgary", "ad.mp4"), grey=200)
    # The second clip was recorded at half the frame rate: each of its pictures is shown for two of the recording's
    write_clip(os.path.join(session, "20261124at124900_1_18M_calgary", "ad.mp4"), grey=240, pictures=15, rate=15)
    made = tool.build(session, str(tmp_path / "out"), still_seconds=0.2, clip_seconds=0.4)
    assert made["clips_used"] == 2
    assert greys(os.path.join(made["folder"], "recording.mkv")) == [200] * 12 + [80] * 6 + [240] * 12


def test_a_clip_that_cannot_be_read_falls_back_to_the_stored_frame(tmp_path, tool, capsys):
    session = make_session(str(tmp_path / "session"), ads=(True, True))
    os.makedirs(os.path.join(session, "20261124at124831_0_18M_calgary"))
    with open(os.path.join(session, "20261124at124831_0_18M_calgary", "ad.mp4"), "wb") as file:
        file.write(b"cut off before anything was written")
    write_clip(os.path.join(session, "20261124at124900_1_18M_calgary", "ad.mp4"), grey=200)
    made = tool.build(session, str(tmp_path / "out"), still_seconds=0.2, clip_seconds=0.4)
    # The first ad is shown as its own frame, and is not counted as having had a clip
    assert (made["ads"], made["clips_used"]) == (2, 1)
    assert greys(os.path.join(made["folder"], "recording.mkv")) == [40] * 6 + [200] * 12
    assert "could not be read" in capsys.readouterr().out


def test_a_stored_frame_that_is_not_a_picture_stops_the_build_with_nothing_left_behind(tmp_path, tool):
    session = make_session(str(tmp_path / "session"))
    with open(os.path.join(session, "frames", "000003.jpg"), "wb") as file:
        file.write(b"not a jpeg")
    with pytest.raises(ValueError, match="frames/000003.jpg cannot be read"):
        tool.build(session, str(tmp_path / "out"))
    assert not os.path.exists(tmp_path / "out") or os.listdir(tmp_path / "out") == []


def test_a_session_with_no_frames_says_so(tmp_path, tool):
    session = tmp_path / "empty"
    os.makedirs(session)
    with open(session / "impressions.jsonl", "w", encoding="utf-8") as file:
        file.write(json.dumps({"index": 1, "is_ad": False, "frame_path": "frames/000001.jpg"}) + "\n")
    with pytest.raises(ValueError, match="no stored frames"):
        tool.build(str(session), str(tmp_path / "out"))
