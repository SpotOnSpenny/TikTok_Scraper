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
# The session here is three made-up frames and one short made-up ad clip.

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


def make_session(folder, tool):
    os.makedirs(os.path.join(folder, "frames"))
    with open(os.path.join(folder, "impressions.jsonl"), "w", encoding="utf-8") as file:
        for index, is_ad in enumerate([False, True, False, True], start=1):
            cv2.imwrite(os.path.join(folder, "frames", f"{index:06d}.jpg"), np.full((114, 54, 3), 40 * index, dtype=np.uint8))
            file.write(json.dumps({"index": index, "is_ad": is_ad, "frame_path": f"frames/{index:06d}.jpg"}) + "\n")
    # One clip for the first ad; the second ad has none and falls back to its frame
    os.makedirs(os.path.join(folder, "20261124at124831_0_18M_calgary"))
    clip = tool.Writer(os.path.join(folder, "20261124at124831_0_18M_calgary", "ad.mp4"), 108, 228)
    for _ in range(30):
        clip.add(np.full((228, 108, 3), 200, dtype=np.uint8))
    clip.close()
    return folder


def test_a_session_is_rebuilt_as_a_recording_the_rater_can_open(tmp_path, tool):
    session = make_session(str(tmp_path / "20261124at124812_18M_calgary_02NK"), tool)
    made = tool.build(session, str(tmp_path / "out" / "recordings" / "test_one"), still_seconds=0.2, clip_seconds=0.5)
    assert (made["videos"], made["ads"], made["clips_used"]) == (4, 2, 1)
    # Three stills of 0.2 s and half a second of the clip
    assert made["seconds"] == pytest.approx(1.1, abs=0.05)
    with open(os.path.join(made["folder"], "recording.json"), encoding="utf-8") as file:
        record = json.load(file)
    assert record["made_from"] == "20261124at124812_18M_calgary_02NK"
    assert record["parts"][0]["file"] == "recording.mkv" and record["parts"][0]["started_at"] < record["parts"][0]["ended_at"]
    with av.open(os.path.join(made["folder"], "recording.mkv")) as recording:
        stream = recording.streams.video[0]
        # The height scrcpy records at, and a width that keeps the frames' shape
        assert (stream.width, stream.height) == (606, 1280)
        assert sum(1 for _ in recording.decode(stream)) == 33


def test_a_session_with_no_frames_says_so(tmp_path, tool):
    session = tmp_path / "empty"
    os.makedirs(session)
    with open(session / "impressions.jsonl", "w", encoding="utf-8") as file:
        file.write(json.dumps({"index": 1, "is_ad": False, "frame_path": "frames/000001.jpg"}) + "\n")
    with pytest.raises(ValueError, match="no stored frames"):
        tool.build(str(session), str(tmp_path / "out"))
