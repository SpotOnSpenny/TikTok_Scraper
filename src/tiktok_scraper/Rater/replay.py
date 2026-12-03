# Python Standard Library Dependencies
import datetime
import json
import os
import shutil
import time

# Internal Dependency Imports
from tiktok_scraper.Core.impression import BADGE_LABELS, ImpressionLog, LABEL_CUTOFF, SAME_VIDEO_THRESHOLD, SPONSORED_FLAGS, match_label, same_video, screen_text
from tiktok_scraper.Rater import compare

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The ad detector run over a recording, after the fact. It looks at the recording about
# once a second, reads each look with the collector's own screen reader (the same screen
# region, OCR engine and label rules), and writes a log in the same form as the
# collector's, one row per video, so a person's rating can be compared with it.
#
# This is what lets a recording of hand scrolling be scored: nothing has to drive the
# phone, so an account is never touched by the collector.
#
# It is NOT the same as the collector running live, and its figures should not be quoted
# as the collector's:
#   - the collector knows when it swiped, so it knows when a new video began; here a new
#     video is recognised only by its text changing;
#   - the collector swipes on after DWELL_SECONDS (5 by default), so it never sees a label
#     that shows later than that; here a video someone watched for 20 seconds is read for
#     the whole 20 (once a second, which is fewer looks a second than the collector's);
#   - the recording is smaller and more compressed than the phone's live picture, and a
#     recording narrow enough is enlarged before it is read, which a live read never is;
#   - when the collector reads no text from a screen it asks the phone for its text
#     instead; a recording has only the picture, so such a look stays empty;
#   - a change of video is noticed at the next look, so start and end times are up to a
#     second late.

# Seconds of recording between looks
SAMPLE_SECONDS = 1.0
# When the text changes, a second look this much later settles whether a new video has started: a look
# that lands in the middle of a swipe shows parts of two videos and would otherwise count as a video itself
CONFIRM_SECONDS = 0.4
LOG_FILE = compare.LOG_FILES["recording"]
FRAMES_FOLDER = "frames_from_recording"
RECORD_FILE = "detector_from_recording.json"
# A run is built under these names and only takes the real ones when it has finished, so that a run that
# fails or is stopped leaves the earlier run's log and frames as they were
BEING_MADE = ".part"


class VideoFrames:
    # The pictures of one video file, read forwards only

    def __init__(self, path):
        import av
        self.container = av.open(path)
        stream = self.container.streams.video[0]
        stream.thread_type = "AUTO"
        self.frames = self.container.decode(stream)
        if stream.duration is not None:
            self.length = float(stream.duration * stream.time_base)
        else:
            self.length = self.container.duration / 1000000 if self.container.duration else 0.0
        # The picture on screen at the last time asked for, and the one after it, which has to be read to
        # know that the first was still showing
        self.held = None
        self.held_image = None
        self.ahead = None
        self.ended = False
        # How far into the file the last look was
        self.last_time = 0.0

    def next_picture(self):
        for frame in self.frames:
            if frame.time is not None:
                return frame
        self.ended = True
        return None

    def advance_to(self, seconds):
        # What was on screen this many seconds in, as (the time, a BGR image), or None past the end of the file.
        # The recording only holds a picture when the screen changed. While nothing moves, the picture on
        # screen is the last one before the time asked for, not the next one after it, which may belong to
        # a later video. The same image object is returned for as long as the picture has not changed.
        while not self.ended and (self.ahead is None or self.ahead.time <= seconds):
            if self.ahead is not None:
                self.held, self.held_image = self.ahead, None
            self.ahead = self.next_picture()
        at = seconds
        if self.held is None:
            if self.ahead is None:
                # The file has no picture at all
                return None
            # Asked for a time before the first picture: the first is the nearest there is
            self.held, self.held_image, self.ahead = self.ahead, None, None
            at = self.held.time
        end = max(self.length, self.held.time)
        if self.ended and at > end:
            self.last_time = end
            return None
        if self.held_image is None:
            self.held_image = self.held.to_ndarray(format="bgr24")
        self.last_time = at
        return at, self.held_image

    def close(self):
        self.container.close()


class Still:
    # One picture, in the shape the collector's screen reader expects of a device

    def __init__(self, image):
        self.image = image

    def read_frame(self):
        return self.image


def read_image(image):
    # Reads one picture with the collector's own screen reader. Not quite as the collector reads a phone:
    # there is no phone to ask for its text when nothing is read, and a narrow picture is enlarged first
    # (see the notes at the top).
    from tiktok_scraper.Core import collector
    reading = collector.read_screen(Still(image))
    flag, score, matched_text = match_label(reading["results"], width=reading["region_width"])
    return {
        "text": screen_text(reading["results"], height=reading["region_height"], width=reading["region_width"]),
        "flag": flag, "score": score, "matched_text": matched_text,
        "read_ms": reading["read_ms"], "source": reading["source"], "image": reading["image"]
    }


def save_image(path, image):
    import cv2
    cv2.imwrite(path, image, [cv2.IMWRITE_JPEG_QUALITY, 80])


def open_video(log, at, look, save=save_image):
    frame_path = log.next_frame_path()
    if look.get("image") is not None:
        save(frame_path, look["image"])
    log.open(at, look["text"], look["flag"], look["score"], look["matched_text"], look["read_ms"], 0.0, frame_path,
             advance_confirmed=len(look["text"]["lines"]) > 0, first_read_at=at, text_source=look["source"])


def note_look(log, look):
    # Another look at the video already open
    log.note_read(look["text"])
    if look["flag"] is not None and not log.is_ad():
        log.mark_ad(look["flag"], look["score"], look["matched_text"])


def detect_part(frames, started, log, read=read_image, save=save_image, progress=None, should_stop=None):
    # Goes through one video file, opening a row in the log whenever the text on screen changes.
    # started is the clock time (seconds since 1970) of the file's first picture. Returns how many looks it took.
    wanted = 0.0
    looks = 0
    last_image, last_look = None, None

    def look_at(image):
        # A picture that has not changed since the last look reads the same, so it is not read again
        nonlocal last_image, last_look
        if last_look is None or image is not last_image:
            last_image, last_look = image, read(image)
        return last_look

    while not (should_stop and should_stop()):
        found = frames.advance_to(wanted)
        if found is None:
            break
        seconds, image = found
        look = look_at(image)
        looks += 1
        if not log.has_open():
            open_video(log, started + seconds, look, save)
        elif same_video(log.current_text(), look["text"]) is not False:
            # The same video, or nothing was read either time, so nothing shows a change
            note_look(log, look)
        else:
            # The text has changed. Look again a moment later before calling it a new video.
            again = frames.advance_to(seconds + CONFIRM_SECONDS)
            if again is None:
                log.close("advanced", at=started + seconds)
                open_video(log, started + seconds, look, save)
            else:
                later, later_image = again
                second = look_at(later_image)
                if same_video(log.current_text(), second["text"]) is not False:
                    # Back to the video that was already open: the odd look is dropped
                    note_look(log, second)
                else:
                    log.close("advanced", at=started + seconds)
                    # The video is logged from when its text first changed, with the settled look's text
                    open_video(log, started + seconds, second, save)
                    if same_video(look["text"], second["text"]) is True:
                        # Both looks were of the new video
                        note_look(log, look)
                seconds = later
        wanted = seconds + SAMPLE_SECONDS
        if progress:
            progress(seconds)
    if log.has_open():
        log.close("recording_end", at=started + max(frames.last_time, 0.0))
    return looks


def clear_unfinished(folder):
    # Removes what a run that failed or was stopped left behind. A finished run's files are not touched.
    if os.path.exists(os.path.join(folder, LOG_FILE + BEING_MADE)):
        os.remove(os.path.join(folder, LOG_FILE + BEING_MADE))
    shutil.rmtree(os.path.join(folder, FRAMES_FOLDER + BEING_MADE), ignore_errors=True)


def put_in_place(folder, record):
    # Gives a finished run its real names, in place of the earlier run's
    made = os.path.join(folder, LOG_FILE + BEING_MADE)
    rows = []
    if os.path.exists(made):
        with open(made, encoding="utf-8") as file:
            rows = [json.loads(line) for line in file if line.strip()]
    for row in rows:
        # The rows name their frames by the folder they were first saved in
        if row.get("frame_path"):
            row["frame_path"] = FRAMES_FOLDER + "/" + row["frame_path"].split("/")[-1]
    with open(made, "w", encoding="utf-8") as file:
        for row in rows:
            file.write(json.dumps(row) + "\n")
        file.flush()
        os.fsync(file.fileno())
    shutil.rmtree(os.path.join(folder, FRAMES_FOLDER), ignore_errors=True)
    os.makedirs(os.path.join(folder, FRAMES_FOLDER + BEING_MADE), exist_ok=True)
    os.replace(os.path.join(folder, FRAMES_FOLDER + BEING_MADE), os.path.join(folder, FRAMES_FOLDER))
    os.replace(made, os.path.join(folder, LOG_FILE))
    with open(os.path.join(folder, RECORD_FILE + BEING_MADE), "w", encoding="utf-8") as file:
        json.dump(record, file, indent=1)
    os.replace(os.path.join(folder, RECORD_FILE + BEING_MADE), os.path.join(folder, RECORD_FILE))


def run(folder, progress=None, should_stop=None, read=read_image, save=save_image, open_frames=VideoFrames, engine=None):
    # Runs the detector over every video file of a recording and writes its log beside the recording.
    # progress is called with the share done (0 to 1). Returns the record of the run, or None if stopped.
    # The log only appears under its real name once the run is complete, so a half-made one is never
    # compared, and an earlier run is only replaced by one that finished.
    parts = compare.load_parts(folder)
    if not parts:
        raise ValueError("This recording has no video file.")
    began = time.time()
    clear_unfinished(folder)
    opened = []
    try:
        for part in parts:
            opened.append(open_frames(os.path.join(folder, part["file"])))
        log = ImpressionLog(folder, os.path.basename(folder), {"detector_run": "recording"}, store=(LOG_FILE + BEING_MADE, FRAMES_FOLDER + BEING_MADE))
        total = sum(frames.length for frames in opened) or 1.0
        done = 0.0
        for part, frames in zip(parts, opened):
            started = compare.parse_time(part["started_at"]).timestamp()
            looks = detect_part(frames, started, log, read, save, (lambda seconds, before=done: progress(min(1.0, (before + seconds) / total))) if progress else None, should_stop)
            done += frames.length
            if should_stop and should_stop():
                clear_unfinished(folder)
                return None
            if not looks:
                # A log with nothing in it for this file would read as "the detector found no ads here" and
                # every ad rated in it would count as missed, so the run fails instead
                raise ValueError(f"No picture could be read from {part['file']}, so the detector cannot be run over this recording.")
    except BaseException:
        clear_unfinished(folder)
        raise
    finally:
        for frames in opened:
            frames.close()
    record = {
        "ran_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "took_seconds": round(time.time() - began, 1),
        "seconds_of_recording": round(total, 1),
        "videos": log.index,
        "ocr_engine": engine,
        "sample_seconds": SAMPLE_SECONDS,
        "confirm_seconds": CONFIRM_SECONDS,
        "labels": SPONSORED_FLAGS,
        "badge_labels": BADGE_LABELS,
        "label_cutoff": LABEL_CUTOFF,
        "same_video_threshold": SAME_VIDEO_THRESHOLD
    }
    put_in_place(folder, record)
    return record


def run_with_collector_settings(folder, progress=None, should_stop=None):
    # The run the web page starts: the screen reader is set up from src/.env as it is for a collection
    from tiktok_scraper.Core import collector
    collector.configure_from_environment()
    return run(folder, progress, should_stop, engine=collector.engine_name())


# Test code below
if __name__ == '__main__':
    pass # Replace this with function calls or test code
