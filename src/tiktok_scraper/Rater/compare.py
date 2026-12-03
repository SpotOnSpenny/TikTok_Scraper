# Python Standard Library Dependencies
import datetime
import json
import math
import os
import re

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# The rater's side of the accuracy check, as plain data: where a person's ratings of a
# recording are kept, and how they are compared with what the detector logged.
#
# A rating is a list of ads, each the stretch of the recording during which the ad was on
# screen. The detector's log (impressions.jsonl) has one row per video with the times it
# appeared and was left. Both are on this computer's clock, so they are compared by time:
#
#   - a video in the log "is" a rated ad when the two overlap by at least half of the
#     shorter of them;
#   - a rated ad was caught if any video that is it was logged as an ad;
#   - a video logged as an ad that is no rated ad is a false flag.
#
# Only the part of the recording the rater actually watched is compared.

RECORD_FILE = "recording.json"
# The detector's logs a rating can be compared with: the collector's own, written while the session ran,
# and the one made afterwards by running the detector over the recording (see replay.py)
LOG_FILES = {"collector": "impressions.jsonl", "recording": "impressions_from_recording.jsonl"}
# A video in the log and a rated ad are the same thing when they overlap by this share of the shorter one
OVERLAP_SHARE = 0.5


def parse_time(text):
    # "2026-12-01T10:27:30.681-07:00" -> a datetime that knows its time zone
    return datetime.datetime.fromisoformat(text)


def time_text(moment):
    return moment.isoformat(timespec="milliseconds")


def clean_rater(name):
    # A rater's name as it goes into a file name: lower case letters, numbers and hyphens
    return re.sub(r"[^a-z0-9]+", "-", (name or "").strip().lower()).strip("-")


def ratings_path(folder, rater):
    return os.path.join(folder, f"ratings_{clean_rater(rater)}.json")


def load_parts(folder):
    # The recording's video files with the time each started, oldest first. Files that never recorded are left out.
    with open(os.path.join(folder, RECORD_FILE), encoding="utf-8") as file:
        record = json.load(file)
    parts = []
    for part in record.get("parts", []):
        if part.get("started_at") and os.path.exists(os.path.join(folder, part["file"])):
            parts.append({"file": part["file"], "started_at": part["started_at"], "ended_at": part.get("ended_at")})
    return parts


def logs_present(folder):
    # Which of the detector's logs this folder has: {"collector": True/False, "recording": True/False}
    return {name: os.path.exists(os.path.join(folder, file_name)) for name, file_name in LOG_FILES.items()}


def choose_log(folder, log=None):
    # The log to compare with: the one asked for, else the collector's own if there is one, else the
    # one made from the recording. None when there is none (or not the one asked for).
    present = logs_present(folder)
    if log:
        return log if present.get(log) else None
    return next((name for name in ["collector", "recording"] if present[name]), None)


def load_impressions(folder, log=None):
    # The rows of one of the detector's logs, or None when this folder does not have it
    log = choose_log(folder, log)
    if log is None:
        return None
    with open(os.path.join(folder, LOG_FILES[log]), encoding="utf-8") as file:
        return [json.loads(line) for line in file if line.strip()]


def empty_ratings(rater):
    return {"rater": clean_rater(rater), "finished": False, "saved_at": None, "compared_at": None, "edited_after_comparison": False, "parts": {}, "ads": []}


def load_ratings(folder, rater):
    path = ratings_path(folder, rater)
    if not os.path.exists(path):
        return empty_ratings(rater)
    with open(path, encoding="utf-8") as file:
        return json.load(file)


def list_raters(folder):
    # Everyone who has rated this recording: [{"rater", "finished", "ads", "saved_at"}]
    raters = []
    for name in sorted(os.listdir(folder)):
        match = re.fullmatch(r"ratings_([a-z0-9-]+)\.json", name)
        if match:
            with open(os.path.join(folder, name), encoding="utf-8") as file:
                ratings = json.load(file)
            raters.append({"rater": match.group(1), "finished": bool(ratings.get("finished")), "ads": len(ratings.get("ads", [])), "saved_at": ratings.get("saved_at")})
    return raters


def what_was_rated(ratings):
    # The part of a rating that the comparison rests on, for telling whether it changed
    ads = [(ad["part"], ad["start_s"], ad["end_s"], ad.get("label"), bool(ad.get("unsure"))) for ad in ratings.get("ads", [])]
    return sorted(ads, key=lambda ad: (ad[0], ad[1])), bool(ratings.get("finished"))


def save_ratings(folder, rater, submitted, now=None):
    # Checks what the rating page sent, adds clock times to each ad, and writes it. Returns what was written.
    # Raises ValueError when something in it is wrong.
    rater = clean_rater(rater)
    if not rater:
        raise ValueError("The rater needs a name.")
    parts = {part["file"]: part for part in load_parts(folder)}
    order = list(parts)
    previous = load_ratings(folder, rater)
    ads = []
    for ad in submitted.get("ads", []):
        part = ad.get("part")
        if part not in parts:
            raise ValueError(f"There is no video file called {part!r} in this recording.")
        start = float(ad["start_s"])
        end = None if ad.get("end_s") is None else float(ad["end_s"])
        if start < 0 or (end is not None and end <= start):
            raise ValueError("An ad must end after it starts.")
        began = parse_time(parts[part]["started_at"])
        ads.append({
            "part": part,
            "start_s": round(start, 3),
            "end_s": None if end is None else round(end, 3),
            "start_at": time_text(began + datetime.timedelta(seconds=start)),
            "end_at": None if end is None else time_text(began + datetime.timedelta(seconds=end)),
            "label": (ad.get("label") or "").strip()[:80] or None,
            "unsure": bool(ad.get("unsure")),
            "note": (ad.get("note") or "").strip()[:500]
        })
    ads.sort(key=lambda ad: (order.index(ad["part"]), ad["start_s"]))
    finished = bool(submitted.get("finished"))
    if finished and any(ad["end_s"] is None for ad in ads):
        raise ValueError("An ad has a start but no end. Mark where it ends, or delete it, before finishing.")
    rated = {}
    for part, details in (submitted.get("parts") or {}).items():
        if part in parts:
            rated[part] = {"rated_until_s": round(max(0.0, float(details.get("rated_until_s") or 0)), 3)}
    ratings = {
        "rater": rater,
        "finished": finished,
        "saved_at": time_text(now or datetime.datetime.now().astimezone()),
        "compared_at": previous.get("compared_at"),
        "edited_after_comparison": bool(previous.get("edited_after_comparison")),
        "parts": rated,
        "ads": ads
    }
    # A rating that is changed after its rater has seen the detector's answers is no longer independent
    # of them. That is allowed (a slip of the finger can be put right) but it is written down.
    if previous.get("compared_at") and what_was_rated(previous) != what_was_rated(ratings):
        ratings["edited_after_comparison"] = True
    write_ratings(folder, rater, ratings)
    return ratings


def write_ratings(folder, rater, ratings):
    path = ratings_path(folder, rater)
    with open(path + ".part", "w", encoding="utf-8") as file:
        json.dump(ratings, file, indent=1)
        file.flush()
        os.fsync(file.fileno())
    os.replace(path + ".part", path)


def overlap_seconds(start, end, other_start, other_end):
    return max(0.0, (min(end, other_end) - max(start, other_start)).total_seconds())


def wilson(successes, total, z=1.96):
    # The 95% range for a share, as (low, high), or None when there is nothing to take a share of
    if total == 0:
        return None
    share = successes / total
    centre = share + z * z / (2 * total)
    spread = z * math.sqrt(share * (1 - share) / total + z * z / (4 * total * total))
    bottom = 1 + z * z / total
    return (max(0.0, (centre - spread) / bottom), min(1.0, (centre + spread) / bottom))


def share(successes, total):
    return None if total == 0 else successes / total


def impression_times(row):
    # When a logged video was on screen, as (start, end), or None if the row has no usable times
    if not row.get("shown_at"):
        return None
    start = parse_time(row["shown_at"])
    if row.get("left_at"):
        end = parse_time(row["left_at"])
    elif row.get("dwell_s") is not None:
        end = start + datetime.timedelta(seconds=row["dwell_s"])
    else:
        return None
    return (start, end) if end > start else None


def watched_stretches(ratings, parts):
    # What the rater watched, as stretches of clock time: [(video file, start, end)]
    starts = {part["file"]: parse_time(part["started_at"]) for part in parts}
    watched = []
    for part, details in ratings.get("parts", {}).items():
        if part in starts and details.get("rated_until_s", 0) > 0:
            watched.append((part, starts[part], starts[part] + datetime.timedelta(seconds=details["rated_until_s"])))
    return watched


def match(ratings, impressions, parts):
    # Lines a rating up with a log. ratings: a rating as saved; impressions: the log's rows; parts: load_parts().
    # Returns (ads, videos, watched): the rated ads, each with the logged videos that are it; every logged
    # video the rater watched, with the number of the rated ad it is (or None); and what the rater watched.
    watched = watched_stretches(ratings, parts)

    def position(moment):
        # A clock time as a place in the recording: (video file, seconds in), or (None, None) outside it
        for part, start, end in watched:
            if start <= moment <= end:
                return part, round((moment - start).total_seconds(), 1)
        return None, None

    ads = []
    for number, ad in enumerate(ratings.get("ads", []), start=1):
        if ad.get("end_s") is None:
            continue
        # An ad marked beyond what the rater watched (by jumping ahead) is left out, as the videos there are
        if ad["start_s"] >= (ratings.get("parts", {}).get(ad["part"]) or {}).get("rated_until_s", 0):
            continue
        ads.append({
            "number": number, "part": ad["part"], "start_s": ad["start_s"], "end_s": ad["end_s"],
            "start": parse_time(ad["start_at"]), "end": parse_time(ad["end_at"]),
            "label": ad.get("label"), "unsure": bool(ad.get("unsure")), "note": ad.get("note") or "", "videos": []
        })

    videos = []
    for row_number, row in enumerate(impressions):
        times = impression_times(row)
        if times is None:
            continue
        start, end = times
        middle = start + (end - start) / 2
        # Only videos the rater watched are compared
        if not any(watched_start <= middle <= watched_end for _, watched_start, watched_end in watched):
            continue
        # Where the video begins in the recording (its middle, if it began before the recording did)
        part, seconds_in = position(start)
        if part is None:
            part, seconds_in = position(middle)
        video = {
            "row": row_number, "index": row.get("index"), "part": part, "at_s": seconds_in,
            "seconds": round((end - start).total_seconds(), 1), "flagged": bool(row.get("is_ad")),
            "account": row.get("account"), "caption": row.get("caption"), "matched_label": row.get("matched_label"),
            "matched_text": row.get("matched_text"), "match_score": row.get("match_score"), "frame_path": row.get("frame_path"),
            "rated_ad": None
        }
        best = 0.0
        for ad in ads:
            shared = overlap_seconds(start, end, ad["start"], ad["end"])
            shorter = min((end - start).total_seconds(), (ad["end"] - ad["start"]).total_seconds())
            if shared > 0 and shared >= OVERLAP_SHARE * shorter and shared > best:
                best = shared
                video["rated_ad"] = ad["number"]
        if video["rated_ad"] is not None:
            next(ad for ad in ads if ad["number"] == video["rated_ad"])["videos"].append(video)
        videos.append(video)
    return ads, videos, watched


def compare(ratings, impressions, parts):
    # ratings: a finished rating as saved; impressions: the log's rows; parts: load_parts().
    # Returns the counts, shares and the lists of misses and false flags.
    ads, videos, watched = match(ratings, impressions, parts)

    def summary_of(ad):
        return {key: ad[key] for key in ["number", "part", "start_s", "end_s", "label", "unsure", "note"]} | {
            "videos": [{key: video[key] for key in ["index", "at_s", "seconds", "flagged", "account", "caption", "matched_text", "match_score", "frame_path"]} for video in ad["videos"]]
        }

    caught = [ad for ad in ads if any(video["flagged"] for video in ad["videos"])]
    missed = [ad for ad in ads if ad not in caught]
    sure = [ad for ad in ads if not ad["unsure"]]
    sure_caught = [ad for ad in caught if not ad["unsure"]]
    flagged = [video for video in videos if video["flagged"]]
    right_flags = [video for video in flagged if video["rated_ad"] is not None]
    false_flags = [video for video in flagged if video["rated_ad"] is None]
    ordinary = [video for video in videos if video["rated_ad"] is None]
    return {
        "rater": ratings.get("rater"),
        "edited_after_comparison": bool(ratings.get("edited_after_comparison")),
        "watched_seconds": round(sum((end - start).total_seconds() for _, start, end in watched), 1),
        "videos_compared": len(videos),
        "rated_ads": len(ads),
        "rated_ads_unsure": len(ads) - len(sure),
        "caught": len(caught),
        "missed": len(missed),
        # Of the ads a person saw, the share the detector logged as ads
        "sensitivity": share(len(caught), len(ads)),
        "sensitivity_range": wilson(len(caught), len(ads)),
        "sensitivity_sure_only": share(len(sure_caught), len(sure)),
        "detector_flags": len(flagged),
        "right_flags": len(right_flags),
        "false_flags": len(false_flags),
        # Of the videos the detector logged as ads, the share a person agreed were ads
        "precision": share(len(right_flags), len(flagged)),
        "precision_range": wilson(len(right_flags), len(flagged)),
        # Of the videos that were no rated ad, the share the detector also left alone
        "ordinary_videos": len(ordinary),
        "specificity": share(len(ordinary) - len(false_flags), len(ordinary)),
        # Rated ads that no logged video lines up with: the log has a gap there, or the times do not match
        "rated_ads_with_no_video": len([ad for ad in ads if not ad["videos"]]),
        # Ads marked beyond what the rater watched, which are not compared
        "rated_ads_not_watched": len([ad for ad in ratings.get("ads", []) if ad.get("end_s") is not None]) - len(ads),
        "missed_ads": [summary_of(ad) for ad in missed],
        "caught_ads": [summary_of(ad) for ad in caught],
        "false_flag_videos": [{key: video[key] for key in ["index", "part", "at_s", "seconds", "account", "caption", "matched_label", "matched_text", "match_score", "frame_path"]} for video in false_flags]
    }


def compare_folder(folder, rater, mark_compared=True, now=None, log=None):
    # Compares one rater's finished rating of a recording with one of the detector's logs in the same
    # folder (see choose_log). Raises ValueError with a plain message when there is nothing to compare yet.
    ratings = load_ratings(folder, rater)
    if not ratings.get("finished"):
        raise ValueError("This rating is not finished yet. The detector's answers are only shown once it is, so that they cannot sway the rating.")
    chosen = choose_log(folder, log)
    if chosen is None:
        raise ValueError("This recording has no detector log to compare with yet. Run the detector over the recording first.")
    impressions = load_impressions(folder, chosen)
    if mark_compared and not ratings.get("compared_at"):
        ratings["compared_at"] = time_text(now or datetime.datetime.now().astimezone())
        write_ratings(folder, rater, ratings)
    result = compare(ratings, impressions, load_parts(folder))
    result["log"] = chosen
    result["logs_present"] = logs_present(folder)
    return result


def clock(seconds):
    # 754.2 -> "12:34"
    seconds = int(seconds or 0)
    return f"{seconds // 60}:{seconds % 60:02d}"


def percent(value, value_range=None):
    if value is None:
        return "n/a"
    text = f"{100 * value:.1f}%"
    if value_range:
        text += f" (95% range {100 * value_range[0]:.1f} to {100 * value_range[1]:.1f})"
    return text


def report(result):
    # The comparison as text, for the terminal
    source = {"collector": "the collector's own log", "recording": "the detector run over the recording"}.get(result.get("log"), "the detector's log")
    lines = [
        f"Rater {result['rater']} against {source}: {clock(result['watched_seconds'])} watched, {result['videos_compared']} logged videos compared",
        f"  Ads the rater marked:        {result['rated_ads']}" + (f" ({result['rated_ads_unsure']} marked unsure)" if result["rated_ads_unsure"] else ""),
        f"  ... caught by the detector:  {result['caught']}   = {percent(result['sensitivity'], result['sensitivity_range'])} of ads caught",
        f"  Videos the detector flagged: {result['detector_flags']}",
        f"  ... that the rater agreed:   {result['right_flags']}   = {percent(result['precision'], result['precision_range'])} of flags right",
        f"  Ordinary videos left alone:  {percent(result['specificity'])} of {result['ordinary_videos']}"
    ]
    if result["rated_ads_unsure"]:
        lines.append(f"  Leaving out the unsure ads, {percent(result['sensitivity_sure_only'])} of ads were caught")
    if result["rated_ads_not_watched"]:
        lines.append(f"  {result['rated_ads_not_watched']} ad(s) marked beyond what the rater watched were left out")
    if result["edited_after_comparison"]:
        lines.append("  NOTE: this rating was changed after its rater had seen the detector's answers.")
    if result["missed_ads"]:
        lines.append("  Missed ads:")
        for ad in result["missed_ads"]:
            seen = "; ".join(f"video {video['index']} ({video['account'] or 'no account read'})" for video in ad["videos"]) or "no logged video at that time"
            lines.append(f"    ad {ad['number']} at {clock(ad['start_s'])}-{clock(ad['end_s'])} in {ad['part']}: {seen}")
    if result["false_flag_videos"]:
        lines.append("  False flags:")
        for video in result["false_flag_videos"]:
            lines.append(f"    video {video['index']} at {clock(video['at_s'])} in {video['part']}: matched {video['matched_text']!r} as {video['matched_label']} ({video['account'] or 'no account read'})")
    return "\n".join(lines)


# Test code below
if __name__ == '__main__':
    pass # Replace this with function calls or test code
