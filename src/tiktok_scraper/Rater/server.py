# Python Standard Library Dependencies
import argparse
import glob
import json
import os
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Internal Dependency Imports
from tiktok_scraper.Rater import compare, pooled, replay

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# A small web page, served on this computer only, for a person to watch a session recording
# and mark where each ad starts and ends. When the rating is finished it is compared with
# what the detector logged for the same session.
#
#   python -m tiktok_scraper.Rater.server
#
# Run it from the src folder, then open http://127.0.0.1:8765 in a browser. It finds every
# recording in src/Output (made with --record, or with the recorder by itself).
#
# A recording made without the collector has no detector log. The page can run the detector
# over the recording itself (see replay.py), which takes roughly a third as long as the
# recording and shows its progress, but not what it found.
#
# The detector's answers are not shown anywhere until a rating is marked finished, so the
# rater cannot be swayed by them. Ratings are saved in the recording's own folder as
# ratings_<rater>.json. Nothing leaves this computer: the server only answers the browser
# on this machine, and the page loads nothing from the internet.
#
# There are no accounts: a rater is whoever the "Rating as" box names. The rules above keep
# an honest rater from being swayed by accident. They do not stop someone who types another
# person's name to look at their rating.
#
# The Statistics page takes every finished rating together (see pooled.py). It follows the
# same rule: a rater is only shown figures for recordings they have finished rating.

PORT = 8765
PAGE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "page.html")
# The recording copied into a form every browser can play, kept beside the original
PLAYABLE_SUFFIX = ".rater.mp4"
FOLDER_PATTERN = re.compile(r"(recordings/)?[A-Za-z0-9_][A-Za-z0-9_.-]*")
CHUNK = 256 * 1024
# The longest rating the page may send, in bytes
LONGEST_BODY = 2 * 1024 * 1024


def default_output_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "Output")


def find_recordings(output_dir):
    # Every folder in Output that holds a recording, as ids like "20261201at..." or "recordings/2026...", newest
    # first. A folder whose name the page could not ask for (a copy that Windows named "... - Copy", say) is
    # left out: see folders_left_out.
    found = []
    for pattern, prefix in [("*", ""), (os.path.join("recordings", "*"), "recordings/")]:
        for record in glob.glob(os.path.join(output_dir, pattern, compare.RECORD_FILE)):
            found.append(prefix + os.path.basename(os.path.dirname(record)))
    return sorted({name for name in found if FOLDER_PATTERN.fullmatch(name)}, key=lambda name: name.split("/")[-1], reverse=True)


def folders_left_out(output_dir):
    # Folders that hold a recording but are not listed, because of a space or other odd character in the name
    found = []
    for pattern in ["*", os.path.join("recordings", "*")]:
        for record in glob.glob(os.path.join(output_dir, pattern, compare.RECORD_FILE)):
            name = os.path.relpath(os.path.dirname(record), output_dir).replace(os.sep, "/")
            if not FOLDER_PATTERN.fullmatch(name):
                found.append(name)
    return sorted(found)


def folder_path(output_dir, folder_id):
    # The folder for an id from the page, or None if the id is not one of the recordings. Ids are
    # checked against a pattern and against the folder being there, so nothing outside Output can be reached.
    if not folder_id or not FOLDER_PATTERN.fullmatch(folder_id):
        return None
    path = os.path.join(output_dir, *folder_id.split("/"))
    return path if os.path.exists(os.path.join(path, compare.RECORD_FILE)) else None


def all_folders(output_dir):
    # Every recording as (id, folder path)
    return [(folder_id, folder_path(output_dir, folder_id)) for folder_id in find_recordings(output_dir)]


def describe_recording(output_dir, folder_id, jobs=None):
    # What the list of recordings shows. Nothing here says what the detector found.
    folder = folder_path(output_dir, folder_id)
    session = {}
    if os.path.exists(os.path.join(folder, "session.json")):
        with open(os.path.join(folder, "session.json"), encoding="utf-8") as file:
            session = json.load(file)
    parts = compare.load_parts(folder)
    return {
        "id": folder_id,
        "started_at": parts[0]["started_at"] if parts else None,
        "parts": parts,
        # Which detector logs there are to compare with, and how a run over the recording is going
        "logs": compare.logs_present(folder),
        "has_log": any(compare.logs_present(folder).values()),
        "detector": (jobs or {}).get(folder_id),
        "account_label": session.get("account_label"),
        "demographic": session.get("demographic"),
        "location": session.get("location"),
        "model": (session.get("device") or {}).get("model"),
        # Who has rated it and whether they have finished. Not how many ads they found.
        "raters": compare.list_raters(folder)
    }


def describe_all(output_dir, jobs=None):
    # The list of recordings. One whose files cannot be read is still listed, by name and with the reason,
    # so that one damaged folder does not hide all the others.
    listed = []
    for folder_id in find_recordings(output_dir):
        try:
            listed.append(describe_recording(output_dir, folder_id, jobs))
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            listed.append({"id": folder_id, "unreadable": compare.problem_in_words(error)})
    return listed


def with_decode_times(packets):
    # A recording's packets, each with the decode time an .mp4 needs. A video with pictures stored out of
    # order (B-frames) comes out of an .mkv with no decode time on its first few packets, the opening
    # picture among them. They are given times counting back from the first one that has it. Dropping
    # them instead loses the start of the video.
    waiting, last = {}, {}
    for packet in packets:
        if packet.size == 0:
            # The empty packet that marks the end
            continue
        stream = packet.stream.index
        if packet.dts is None:
            if stream not in last:
                waiting.setdefault(stream, []).append(packet)
                continue
            packet.dts = last[stream] + 1
        held = waiting.pop(stream, [])
        step = max(1, packet.duration or 1)
        for place, earlier in enumerate(held):
            earlier.dts = packet.dts - (len(held) - place) * step
            yield earlier
        last[stream] = packet.dts
        yield packet
    # A stream that never gave a decode time is taken to be in the order it should be shown
    for held in waiting.values():
        for place, packet in enumerate(held):
            packet.dts = packet.pts if packet.pts is not None else place
            yield packet


def make_playable(source, target):
    # Copies the recording's picture and sound, unchanged, into an .mp4 that browsers can play and jump about in
    import av
    with av.open(source) as recording, av.open(target + ".part", "w", format="mp4", options={"movflags": "faststart"}) as playable:
        streams = {}
        for stream in recording.streams:
            if stream.type in ("video", "audio"):
                # The name of this call changed between versions of the video library
                streams[stream.index] = playable.add_stream_from_template(stream) if hasattr(playable, "add_stream_from_template") else playable.add_stream(template=stream)
        for packet in with_decode_times(recording.demux([stream for stream in recording.streams if stream.index in streams])):
            packet.stream = streams[packet.stream.index]
            playable.mux(packet)
    os.replace(target + ".part", target)


def problem_in_words(error):
    # What the page is told when something went wrong that is not the rater's doing
    if isinstance(error, compare.Damaged):
        return f"{error} This is a problem with a file on this computer, not with your rating."
    return compare.problem_in_words(error)


class RaterServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, output_dir):
        super().__init__(address, Handler)
        self.output_dir = output_dir
        # One at a time for making playable copies and for writing ratings
        self.video_lock = threading.Lock()
        self.ratings_lock = threading.Lock()
        # Detector runs started from the page, by recording: {"state": "running"|"done"|"failed", "progress", "message"}.
        # A job is never changed once it is in here: set_job puts a new one in its place under the lock, so a
        # request that is reading one always sees it whole.
        self.jobs = {}
        self.jobs_lock = threading.Lock()

    def set_job(self, folder_id, **changes):
        with self.jobs_lock:
            self.jobs[folder_id] = dict(self.jobs.get(folder_id) or {}, **changes)

    def start_detector(self, folder_id, folder, run=None):
        # Starts the detector over one recording in the background. One runs at a time: reading the
        # screen uses most of the processor. Returns False if one is already running.
        with self.jobs_lock:
            if any(job["state"] == "running" for job in self.jobs.values()):
                return False
            self.jobs[folder_id] = {"state": "running", "progress": 0.0, "message": "Starting the screen reader"}
        threading.Thread(target=self.run_detector, args=(folder_id, folder, run or replay.run_with_collector_settings), daemon=True).start()
        return True

    def run_detector(self, folder_id, folder, run):
        try:
            record = run(folder, lambda share: self.set_job(folder_id, progress=round(share, 3), message="Reading the recording"))
            # How many videos it found is not an answer about ads, so it can be shown
            self.set_job(folder_id, state="done", progress=1.0, message=f"Finished: {record['videos']} video(s) found in {round(record['took_seconds'] / 60, 1)} minutes")
        except Exception as error:
            print(f"Rater: the detector failed on {folder_id} ({type(error).__name__}: {error})")
            # An earlier finished run, if there was one, is still in place
            self.set_job(folder_id, state="failed", message=str(error) if isinstance(error, ValueError) else f"{type(error).__name__}: {error}")

    def playable_copy(self, folder, part):
        # The path of the browser-playable copy of one video file, made (or made again) if needed
        source = os.path.join(folder, part)
        target = source + PLAYABLE_SUFFIX
        with self.video_lock:
            if not os.path.exists(target) or os.path.getmtime(target) < os.path.getmtime(source):
                make_playable(source, target)
        return target


class Handler(BaseHTTPRequestHandler):
    server_version = "TikTokRater"

    def log_message(self, format, *args):
        # Quiet: the terminal only shows problems
        pass

    def send_json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def fail(self, status, message):
        self.send_json({"error": message}, status)

    def from_this_computer(self):
        # Refuses requests that reached this server under another site's name
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            self.fail(403, "This page only works from this computer.")
            return False
        # A browser says which page a request came from; another website's page must not be able to save ratings
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).hostname not in ("127.0.0.1", "localhost"):
            self.fail(403, "This page only works from this computer.")
            return False
        return True

    def request_parts(self):
        url = urllib.parse.urlsplit(self.path)
        query = {key: values[0] for key, values in urllib.parse.parse_qs(url.query).items()}
        return url.path, query

    def folder_or_fail(self, query):
        folder = folder_path(self.server.output_dir, query.get("folder"))
        if folder is None:
            self.fail(404, "There is no recording with that name.")
        return folder

    def part_or_fail(self, folder, query):
        # Only the video files named in the recording's own record can be asked for
        if query.get("part") not in [part["file"] for part in compare.load_parts(folder)]:
            self.fail(404, "There is no video file with that name in this recording.")
            return None
        return query["part"]

    def do_GET(self):
        if not self.from_this_computer():
            return
        path, query = self.request_parts()
        try:
            if path == "/":
                self.send_file(PAGE_PATH, "text/html; charset=utf-8", cache=False)
            elif path == "/api/recordings":
                self.send_json(describe_all(self.server.output_dir, self.server.jobs))
            elif path == "/api/ratings":
                # A rater's own rating, with the labels an ad can be marked with
                folder = self.folder_or_fail(query)
                if folder:
                    self.send_json(dict(compare.load_ratings(folder, query.get("rater")), labels=compare.RATER_LABELS))
            elif path == "/api/compare":
                folder = self.folder_or_fail(query)
                if folder:
                    try:
                        with self.server.ratings_lock:
                            result = compare.compare_folder(folder, query.get("rater"), mark_seen=True, log=query.get("log") or None)
                    except compare.Damaged:
                        # A file on this computer is at fault, not the rating: reported and printed below
                        raise
                    except ValueError as error:
                        self.fail(409, str(error))
                    else:
                        self.send_json(result)
            elif path == "/api/statistics":
                if not compare.clean_rater(query.get("rater")):
                    self.fail(400, "Type your initials first. The figures only cover recordings you have finished rating.")
                else:
                    with self.server.ratings_lock:
                        figures = pooled.pooled(all_folders(self.server.output_dir), viewer=query.get("rater"), log=query.get("log") or None, mark_seen=True)
                    self.send_json(figures)
            elif path == "/video":
                folder = self.folder_or_fail(query)
                part = self.part_or_fail(folder, query) if folder else None
                if part:
                    self.send_file(self.server.playable_copy(folder, part), "video/mp4")
            elif path == "/frame":
                self.send_frame(query)
            else:
                self.fail(404, "Not found.")
        except ConnectionError:
            # The browser stopped listening, as it does whenever the video is moved to another place
            pass
        except Exception as error:
            print(f"Rater: {self.path} failed ({type(error).__name__}: {error})")
            try:
                self.fail(500, problem_in_words(error))
            except OSError:
                pass

    def do_POST(self):
        if not self.from_this_computer():
            return
        path, query = self.request_parts()
        try:
            if path not in ("/api/ratings", "/api/detect"):
                self.fail(404, "Not found.")
                return
            folder = self.folder_or_fail(query)
            if not folder:
                return
            if path == "/api/detect":
                if self.server.start_detector(query["folder"], folder):
                    self.send_json(self.server.jobs[query["folder"]], 202)
                else:
                    self.fail(409, "The detector is already running on a recording. Wait for it to finish.")
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > LONGEST_BODY:
                # What was sent is read and thrown away first (within reason), so that the browser gets this
                # answer and not a dropped connection
                left = min(max(length, 0), 16 * LONGEST_BODY)
                while left > 0:
                    piece = self.rfile.read(min(CHUNK, left))
                    if not piece:
                        break
                    left -= len(piece)
                self.close_connection = True
                self.fail(400, "The rating sent was empty or too long.")
                return
            try:
                submitted = json.loads(self.rfile.read(length))
            except ValueError:
                self.fail(400, "The rating sent could not be read.")
                return
            try:
                with self.server.ratings_lock:
                    saved = compare.save_ratings(folder, query.get("rater"), submitted)
            except compare.Conflict as error:
                self.fail(409, str(error))
                return
            except compare.Damaged:
                raise
            except ValueError as error:
                # Something wrong with what was sent, in words the rater can act on. Anything else that goes
                # wrong in saving is this program's fault and is reported as such below, not as the rater's.
                self.fail(400, str(error) or "The rating could not be read.")
                return
            self.send_json(saved)
        except ConnectionError:
            pass
        except Exception as error:
            print(f"Rater: {self.path} failed ({type(error).__name__}: {error})")
            try:
                self.fail(500, problem_in_words(error))
            except OSError:
                pass

    def send_frame(self, query):
        # A stored screenshot from the session, shown beside a miss or a false flag. Only for a rater who
        # has finished, since the frames are numbered by the detector's log.
        folder = self.folder_or_fail(query)
        if not folder:
            return
        if not compare.load_ratings(folder, query.get("rater")).get("finished"):
            self.fail(409, "This rating is not finished yet.")
            return
        name = query.get("path") or ""
        if not re.fullmatch(r"(frames|" + replay.FRAMES_FOLDER + r")/[A-Za-z0-9_-]+\.jpg", name) or not os.path.exists(os.path.join(folder, *name.split("/"))):
            self.fail(404, "There is no such frame.")
            return
        self.send_file(os.path.join(folder, *name.split("/")), "image/jpeg")

    def send_file(self, path, content_type, cache=True):
        # Sends a file, or the piece of it the browser asked for: a video is fetched in pieces, and
        # jumping to another place in it asks for the piece that starts there
        size = os.path.getsize(path)
        start, end, status = 0, size - 1, 200
        asked = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if asked and (asked.group(1) or asked.group(2)):
            if asked.group(1):
                start = int(asked.group(1))
                end = min(int(asked.group(2)), size - 1) if asked.group(2) else size - 1
            else:
                start = max(0, size - int(asked.group(2)))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.end_headers()
                return
            status = 206
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "private, max-age=3600" if cache else "no-store")
        self.end_headers()
        with open(path, "rb") as file:
            file.seek(start)
            left = end - start + 1
            while left > 0:
                piece = file.read(min(CHUNK, left))
                if not piece:
                    break
                self.wfile.write(piece)
                left -= len(piece)


def serve(output_dir=None, port=PORT):
    # Returns the server, already listening on this computer only; call serve_forever() on it
    return RaterServer(("127.0.0.1", port), output_dir or default_output_dir())


# Test code below
if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Rate session recordings by hand and compare with the detector")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--output", default=None, help="the folder of session folders (default: src/Output)")
    parser.add_argument("--compare", default=None, metavar="FOLDER", help="print the comparison for one recording and stop (needs --rater)")
    parser.add_argument("--rater", default=None, help="whose rating to compare")
    parser.add_argument("--log", default=None, choices=list(compare.LOG_FILES), help="which detector log to compare with (default: the collector's own if there is one)")
    parser.add_argument("--detect", default=None, metavar="FOLDER", help="run the detector over one recording and stop")
    parser.add_argument("--statistics", action="store_true", help="print the figures over every finished rating and stop. With --rater, only the recordings that rater has finished; without, all of them")
    parser.add_argument("--json", action="store_true", help="with --statistics, print the figures as JSON")
    args = parser.parse_args()
    output = args.output or default_output_dir()
    # The screen reader's settings (OCR engine and threads) come from src/.env, as they do for a collection
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    if args.detect:
        folder = folder_path(output, args.detect.replace("\\", "/").strip("/"))
        if folder is None:
            print("There is no recording with that name in " + output)
            quit(1)
        print("Running the detector over the recording. This takes roughly a third as long as the recording.")
        made = replay.run_with_collector_settings(folder, progress=lambda share: print(f"\r  {100 * share:.0f}%", end="", flush=True))
        print(f"\rDone: {made['videos']} video(s) found in {made['took_seconds']} seconds. Rate the recording, then compare.")
        quit(0)
    if args.statistics:
        # Printing, here and for --compare below, is the researcher looking. It does not count as the rater
        # having seen the answers: that is only written down when the page shows them.
        figures = pooled.pooled(all_folders(output), viewer=args.rater, log=args.log)
        print(json.dumps(figures, indent=1) if args.json else pooled.report(figures))
        quit(0)
    if args.compare:
        folder = folder_path(output, args.compare.replace("\\", "/").strip("/"))
        if folder is None:
            print("There is no recording with that name in " + output)
            quit(1)
        try:
            print(compare.report(compare.compare_folder(folder, args.rater, log=args.log)))
        except ValueError as error:
            print(error)
            quit(1)
        quit(0)
    try:
        server = serve(output, args.port)
    except OSError as error:
        print(f"Could not start on port {args.port} ({error}). Is the rater already running? Try --port with another number.")
        quit(1)
    print(f"Rater running. Open http://127.0.0.1:{args.port} in a browser. {len(find_recordings(output))} recording(s) found in {output}.")
    for name in folders_left_out(output):
        print(f"  Not listed: {name!r} holds a recording, but its name has a space or other character the page cannot use. Rename the folder to list it.")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
