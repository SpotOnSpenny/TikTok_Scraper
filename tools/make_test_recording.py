# Python Standard Library Dependencies
import argparse
import datetime
import glob
import json
import os

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# Makes a recording to try the rater on, out of a session that was collected earlier:
#
#   python tools/make_test_recording.py 20261124at124812_18M_calgary_02NK
#
# The session's videos are put back in the order they were seen. An ordinary video is
# its stored frame held still for a few seconds. An ad is a clip the collector kept, if
# any are still on this computer: the collector deletes each ad's clip once it has been
# uploaded, so a session collected with uploads on has none, and every ad is then its
# stored frame like any other video. Clips are handed to the ads in order, so when only
# some are left an ad can be shown with another ad's clip. The result plays like a short
# session and has real TikTok screens in it, so the detector can be run over it and a
# person can rate it. It has no sound.
#
# It is for trying the rater out, not for measuring anything: the stills do not move,
# and the stored frames are half the size of the phone's screen.
#
# The recording goes in src/Output/rater_test, which the rater does not list by
# default, so test ratings never end up among real ones. Serve it from the src folder:
#
#   python -m tiktok_scraper.Rater.server --output Output/rater_test --port 8798
#
# Like everything in Output, it shows other people's videos and must not be committed.

# The size scrcpy records a Pixel 4 at
HEIGHT = 1280
FRAMES_A_SECOND = 30
BIT_RATE = 3_000_000
SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")


def even(number):
    return int(round(number / 2)) * 2


class Writer:
    # One video file, written a picture at a time

    def __init__(self, path, width, height):
        import av
        self.av = av
        self.container = av.open(path, "w")
        self.stream = self.container.add_stream("libx264", rate=FRAMES_A_SECOND)
        self.stream.width, self.stream.height = width, height
        self.stream.pix_fmt = "yuv420p"
        self.stream.bit_rate = BIT_RATE
        # Pictures are stored in the order they are shown, as scrcpy stores a phone's
        self.stream.codec_context.max_b_frames = 0
        self.size = (width, height)
        self.written = 0

    def add(self, image):
        # image: a BGR picture of any size
        import cv2
        if (image.shape[1], image.shape[0]) != self.size:
            image = cv2.resize(image, self.size, interpolation=cv2.INTER_AREA if image.shape[1] > self.size[0] else cv2.INTER_CUBIC)
        frame = self.av.VideoFrame.from_ndarray(image, format="bgr24")
        frame.pts = self.written
        self.written += 1
        for packet in self.stream.encode(frame):
            self.container.mux(packet)

    def seconds(self):
        return self.written / FRAMES_A_SECOND

    def close(self):
        for packet in self.stream.encode():
            self.container.mux(packet)
        self.container.close()


def add_still(writer, image, seconds):
    for _ in range(int(round(seconds * FRAMES_A_SECOND))):
        writer.add(image)


def add_clip(writer, path, seconds):
    # The first seconds of a clip, at the recording's own frame rate whatever the clip's is.
    # Returns how many pictures were added: none if the clip could not be read.
    import av
    wanted, last = 0, int(round(seconds * FRAMES_A_SECOND))
    try:
        with av.open(path) as clip:
            for frame in clip.decode(clip.streams.video[0]):
                if frame.time is None:
                    continue
                image = None
                while wanted < last and frame.time >= wanted / FRAMES_A_SECOND:
                    image = frame.to_ndarray(format="bgr24") if image is None else image
                    writer.add(image)
                    wanted += 1
                if wanted >= last:
                    break
    except (av.error.FFmpegError, IndexError) as error:
        # Not a video, or one with no picture in it (a clip cut short when the collector was stopped)
        print(f"The clip {path} could not be read ({type(error).__name__}), so it is left out.")
    return wanted


def build(session, target, still_seconds=5.0, clip_seconds=12.0, now=None):
    # session: a session folder with impressions.jsonl, frames and (if it met ads) ad clips.
    # Returns what was made: {"folder", "seconds", "videos", "ads", "clips_used"}
    import cv2
    with open(os.path.join(session, "impressions.jsonl"), encoding="utf-8") as file:
        rows = [json.loads(line) for line in file if line.strip()]
    rows = [row for row in rows if row.get("frame_path") and os.path.exists(os.path.join(session, row["frame_path"]))]
    if not rows:
        raise ValueError("That session has no stored frames to build a recording from.")
    # The collector names each ad's folder with the time and the ad's number, so sorted is the order they were seen
    clips = sorted(glob.glob(os.path.join(session, "*", "ad.mp4")))
    # Every stored frame is read before anything is written, so a frame that cannot be read stops the
    # build here and not with half a recording on disk
    stills = [cv2.imread(os.path.join(session, row["frame_path"])) for row in rows]
    for row, still in zip(rows, stills):
        if still is None:
            raise ValueError(f"The stored frame {row['frame_path']} cannot be read as a picture.")
    os.makedirs(target, exist_ok=True)
    made = os.path.join(target, "recording.mkv")
    writer = Writer(made + ".part.mkv", even(HEIGHT * stills[0].shape[1] / stills[0].shape[0]), HEIGHT)
    ads = clips_used = 0
    try:
        for row, still in zip(rows, stills):
            if row.get("is_ad"):
                ads += 1
                # A clip that gives no picture is passed over, and the ad falls back to its stored frame
                if clips and add_clip(writer, clips.pop(0), clip_seconds):
                    clips_used += 1
                    continue
            add_still(writer, still, still_seconds)
        seconds = writer.seconds()
        writer.close()
    except BaseException:
        # Nothing half-made is left behind under any name
        try:
            writer.container.close()
        finally:
            os.remove(made + ".part.mkv")
        raise
    os.replace(made + ".part.mkv", made)
    ended = now or datetime.datetime.now().astimezone()
    started = ended - datetime.timedelta(seconds=seconds)
    record = {
        "recorder": "test recording made by tools/make_test_recording.py",
        "made_from": os.path.basename(os.path.normpath(session)),
        "sound_asked_for": False,
        "problem": None,
        "parts": [{"file": "recording.mkv", "started_at": started.isoformat(timespec="milliseconds"), "start_time_from": "made",
                   "ended_at": ended.isoformat(timespec="milliseconds"), "end": "made", "warnings": []}]
    }
    with open(os.path.join(target, "recording.json"), "w", encoding="utf-8") as file:
        json.dump(record, file, indent=1)
    return {"folder": target, "seconds": round(seconds, 1), "videos": len(rows), "ads": ads, "clips_used": clips_used}


# Test code below
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Make a recording to try the rater on, from a session collected earlier")
    parser.add_argument("session", help="a session folder in src/Output (its name, or a path)")
    parser.add_argument("--out", default=None, help="the folder of test recordings (default: src/Output/rater_test)")
    parser.add_argument("--still-seconds", type=float, default=5.0, help="how long each ordinary video is shown")
    parser.add_argument("--clip-seconds", type=float, default=12.0, help="how much of each ad clip is used")
    args = parser.parse_args()
    session = args.session if os.path.isdir(args.session) else os.path.join(SRC, "Output", args.session)
    if not os.path.exists(os.path.join(session, "impressions.jsonl")):
        print("There is no session with a log at " + session)
        quit(1)
    out = args.out or os.path.join(SRC, "Output", "rater_test")
    name = "test_" + os.path.basename(os.path.normpath(session)).split("_")[0]
    try:
        made = build(session, os.path.join(out, "recordings", name), args.still_seconds, args.clip_seconds)
    except ValueError as error:
        print(error)
        quit(1)
    print(f"Made a {made['seconds']} second recording of {made['videos']} videos, {made['ads']} of them ads ({made['clips_used']} from clips), in {made['folder']}")
    print("To rate it, from the src folder:")
    print(f"  python -m tiktok_scraper.Rater.server --output {os.path.relpath(out, SRC)} --port 8798")
    if made["ads"] > made["clips_used"]:
        print(f"{made['ads'] - made['clips_used']} of the ads had no clip left on this computer and are shown as their stored frame.")
