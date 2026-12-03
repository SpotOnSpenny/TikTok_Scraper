# Python Standard Library Dependencies
import datetime
import json
import math
import os
import re

# Internal Dependency Imports
from tiktok_scraper.Core.impression import BADGE_LABELS, SPONSORED_FLAGS, clean_label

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
# Only the part of the recording the rater actually watched is compared: a rated ad counts
# when it starts inside what was watched, and a logged video counts when its middle is
# inside what was watched or it is one of those ads.
#
# The page has no accounts. A rater is whoever the "Rating as" box says, taken on trust,
# so the rules about not seeing answers early guard against being swayed by accident, not
# against someone set on looking.

RECORD_FILE = "recording.json"
# The detector's logs a rating can be compared with: the collector's own, written while the session ran,
# and the one made afterwards by running the detector over the recording (see replay.py)
LOG_FILES = {"collector": "impressions.jsonl", "recording": "impressions_from_recording.jsonl"}
# A video in the log and a rated ad are the same thing when they overlap by this share of the shorter one
OVERLAP_SHARE = 0.5
# What a rater can say marked an ad as an ad, as (the name that is stored, the name the page shows). The
# stored names of the detector's own labels are spelled as the detector spells them, so the two can be
# set side by side.
RATER_LABELS = ([(badge, badge + " badge") for badge in BADGE_LABELS] + [(flag, flag) for flag in SPONSORED_FLAGS]
                + [(name, name) for name in ["Paid partnership", "No label", "Other"]])


class Conflict(ValueError):
    # The rating on disk is not the one the page started from
    pass


class Damaged(ValueError):
    # A file already in the recording's folder cannot be read. Kept apart from a mistake in what a rater sent,
    # so that the rater is not told their rating was wrong when the fault is in a file on this computer.
    pass


def problem_in_words(error):
    # What went wrong with a recording's files, for a person to read
    return str(error) if isinstance(error, Damaged) else f"{type(error).__name__}: {error}"


def parse_time(text):
    # "2026-12-01T10:27:30.681-07:00" -> a datetime that knows its time zone. Times from different time zones
    # compare correctly; a time that does not say its zone cannot be compared with one that does, so it is refused.
    moment = datetime.datetime.fromisoformat(text)
    if moment.tzinfo is None:
        raise ValueError(f"The time {text!r} does not say which time zone it is in.")
    return moment


def time_text(moment):
    return moment.isoformat(timespec="milliseconds")


def clean_rater(name):
    # A rater's name as it goes into a file name: lower case letters, numbers and hyphens
    return clean_label(name)


def stored_label(text, strict=True):
    # What a rater said marked an ad, as its stored name: "ad badge" -> "Ad". None for nothing said.
    # A name that is not one of RATER_LABELS raises ValueError, or is kept as it is when not strict.
    text = (text or "").strip()
    if not text:
        return None
    known = {name.lower(): stored for stored, shown in RATER_LABELS for name in (stored, shown)}
    if text.lower() in known:
        return known[text.lower()]
    if strict:
        raise ValueError(f"{text[:80]!r} is not one of the labels an ad can be marked with.")
    return text[:80]


def ratings_path(folder, rater):
    return os.path.join(folder, f"ratings_{clean_rater(rater)}.json")


def load_parts(folder):
    # The recording's video files with the time each started, oldest first. Files that never recorded are left out.
    with open(os.path.join(folder, RECORD_FILE), encoding="utf-8") as file:
        try:
            record = json.load(file)
        except ValueError:
            raise Damaged(f"{RECORD_FILE} cannot be read. It may have been cut off while it was being written.")
    parts = []
    for part in record.get("parts", []):
        if part.get("started_at") and os.path.exists(os.path.join(folder, part["file"])):
            # start_time_from says how the start time is known: "launch" is a guess (see recorder.py)
            parts.append({"file": part["file"], "started_at": part["started_at"], "ended_at": part.get("ended_at"), "start_time_from": part.get("start_time_from")})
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
    rows = []
    with open(os.path.join(folder, LOG_FILES[log]), encoding="utf-8") as file:
        for number, line in enumerate(file, start=1):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    raise Damaged(f"Line {number} of {LOG_FILES[log]} cannot be read. The log may have been cut off while it was being written.")
    return rows


def empty_ratings(rater):
    return {"rater": clean_rater(rater), "finished": False, "saved_at": None, "compared_at": None, "edited_after_comparison": False, "parts": {}, "ads": []}


def load_ratings(folder, rater):
    path = ratings_path(folder, rater)
    if not os.path.exists(path):
        return empty_ratings(rater)
    with open(path, encoding="utf-8") as file:
        try:
            ratings = json.load(file)
        except ValueError:
            raise Damaged(f"{os.path.basename(path)} cannot be read.")
    for ad in ratings.get("ads", []):
        # Ratings saved before the labels were given the detector's spelling
        ad["label"] = stored_label(ad.get("label"), strict=False)
    return ratings


def list_raters(folder):
    # Everyone who has rated this recording: [{"rater", "finished", "saved_at"}]. How many ads each found
    # is left out on purpose: the list is shown to people who have yet to rate the recording.
    raters = []
    for name in sorted(os.listdir(folder)):
        match = re.fullmatch(r"ratings_([a-z0-9-]+)\.json", name)
        if match:
            ratings = load_ratings(folder, match.group(1))
            raters.append({"rater": match.group(1), "finished": bool(ratings.get("finished")), "saved_at": ratings.get("saved_at")})
    return raters


def what_was_rated(ratings):
    # The part of a rating that the figures rest on, for telling whether it changed: the ads and how far
    # was watched. Notes are left out, and so is reopening by itself, which changes nothing that is counted.
    ads = [(ad["part"], ad["start_s"], ad["end_s"], ad.get("label"), bool(ad.get("unsure"))) for ad in ratings.get("ads", [])]
    watched = [(part, details.get("rated_until_s") or 0) for part, details in ratings.get("parts", {}).items() if details.get("rated_until_s")]
    return sorted(ads, key=lambda ad: (ad[0], ad[1], ad[2] is None, ad[2] or 0)), sorted(watched)


def number_from(value, what):
    # A number from the page, or ValueError saying what was not one
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} is not a number.")
    return float(value)


def read_submission(submitted, parts):
    # Checks what the rating page sent. Returns (ads, watched, finished) as they will be stored, the ads
    # without their clock times. Raises ValueError, in words a rater can act on, when something is wrong.
    if not isinstance(submitted, dict) or not isinstance(submitted.get("ads") or [], list) or not isinstance(submitted.get("parts") or {}, dict):
        raise ValueError("The rating sent could not be read.")
    order = list(parts)
    ads = []
    for ad in submitted.get("ads") or []:
        if not isinstance(ad, dict):
            raise ValueError("The rating sent could not be read.")
        if ad.get("part") not in parts:
            raise ValueError(f"There is no video file called {ad.get('part')!r} in this recording.")
        start = number_from(ad.get("start_s"), "An ad's start")
        end = None if ad.get("end_s") is None else number_from(ad["end_s"], "An ad's end")
        # Compared as they are stored, so that a start and an end on the same frame cannot round to the same time
        start, end = round(start, 3), None if end is None else round(end, 3)
        if start < 0 or (end is not None and end <= start):
            raise ValueError("An ad must end after it starts.")
        ads.append({"part": ad["part"], "start_s": start, "end_s": end, "label": stored_label(ad.get("label") if isinstance(ad.get("label"), str) else None),
                    "unsure": bool(ad.get("unsure")), "note": (ad.get("note") if isinstance(ad.get("note"), str) else "").strip()[:500]})
    ads.sort(key=lambda ad: (order.index(ad["part"]), ad["start_s"]))
    finished = bool(submitted.get("finished"))
    if finished and any(ad["end_s"] is None for ad in ads):
        raise ValueError("An ad has a start but no end. Mark where it ends, or delete it, before finishing.")
    watched = {}
    for part, details in (submitted.get("parts") or {}).items():
        if part in parts and isinstance(details, dict):
            watched[part] = {"rated_until_s": round(max(0.0, number_from(details.get("rated_until_s") or 0, "How far was watched")), 3)}
    return ads, watched, finished


def save_ratings(folder, rater, submitted, now=None):
    # Checks what the rating page sent, adds clock times to each ad, and writes it. Returns what was written.
    # Raises ValueError when something in it is wrong, and Conflict (a ValueError) when the rating on disk is
    # not the one the page started from. Anything else that goes wrong is this program's fault, not the page's.
    rater = clean_rater(rater)
    if not rater:
        raise ValueError("The rater needs a name.")
    parts = {part["file"]: part for part in load_parts(folder)}
    previous = load_ratings(folder, rater)
    ads, watched, finished = read_submission(submitted, parts)
    # The page says which saved rating it started from. If that is no longer the one on disk, another tab
    # (or another person using the same name) has saved since, and writing would throw their work away.
    if "based_on" in submitted and submitted["based_on"] != previous.get("saved_at"):
        raise Conflict("This rating was changed somewhere else after this page loaded it: in another tab, or by someone using the same name. "
                       "What is on this page has NOT been saved. Reload the page to see the saved rating.")
    for ad in ads:
        began = parse_time(parts[ad["part"]]["started_at"])
        # Clock times, for anyone reading the file. The comparison works them out afresh from the recording's record.
        ad["start_at"] = time_text(began + datetime.timedelta(seconds=ad["start_s"]))
        ad["end_at"] = None if ad["end_s"] is None else time_text(began + datetime.timedelta(seconds=ad["end_s"]))
    ratings = {
        "rater": rater,
        "finished": finished,
        "saved_at": time_text(now or datetime.datetime.now().astimezone()),
        "compared_at": previous.get("compared_at"),
        "edited_after_comparison": bool(previous.get("edited_after_comparison")),
        "parts": watched,
        "ads": ads
    }
    changed = what_was_rated(previous) != what_was_rated(ratings)
    # A finished rating stays as it is until it is reopened. Playing a finished rating's video must not
    # stretch what counts as watched, since no ad can be marked in a rating that is finished.
    if previous.get("finished") and finished:
        if changed:
            raise ValueError("This rating is finished. Reopen it before changing it.")
        return previous
    # A rating that is changed after its rater has seen the detector's answers is no longer independent
    # of them. That is allowed (a slip of the finger can be put right) but it is written down.
    if previous.get("compared_at") and changed:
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


def counted_ads(ratings):
    # The ads of a rating that are counted, as [(its number in the rating, the ad)]: those with an end that
    # start inside what the rater watched. An ad marked further on, by jumping ahead, is left out.
    counted = []
    for number, ad in enumerate(ratings.get("ads", []), start=1):
        if ad.get("end_s") is not None and ad["start_s"] < ((ratings.get("parts", {}).get(ad["part"]) or {}).get("rated_until_s") or 0):
            counted.append((number, ad))
    return counted


def place_in_recording(moment, parts):
    # A clock time as a place in the recording: (video file, seconds in), or (None, None) before it began
    place = (None, None)
    for part in parts:
        start = parse_time(part["started_at"])
        if start <= moment:
            place = (part["file"], round((moment - start).total_seconds(), 1))
    return place


def match(ratings, impressions, parts):
    # Lines a rating up with a log. ratings: a rating as saved; impressions: the log's rows; parts: load_parts().
    # Returns (ads, videos, watched): the rated ads, each with the logged videos that are it; every logged
    # video that is compared, with the number of the rated ad it is (or None); and what the rater watched.
    watched = watched_stretches(ratings, parts)
    starts = {part["file"]: parse_time(part["started_at"]) for part in parts}

    ads = []
    for number, ad in counted_ads(ratings):
        if ad["part"] not in starts:
            continue
        # Clock times are worked out here from the recording's record, not taken from the rating file, so
        # that the ads and what was watched always sit on the same clock
        began = starts[ad["part"]]
        ads.append({
            "number": number, "part": ad["part"], "start_s": ad["start_s"], "end_s": ad["end_s"],
            "start": began + datetime.timedelta(seconds=ad["start_s"]), "end": began + datetime.timedelta(seconds=ad["end_s"]),
            "label": ad.get("label"), "unsure": bool(ad.get("unsure")), "note": ad.get("note") or "", "videos": []
        })

    videos = []
    for row_number, row in enumerate(impressions):
        times = impression_times(row)
        if times is None:
            continue
        start, end = times
        middle = start + (end - start) / 2
        rated_ad, best = None, 0.0
        for ad in ads:
            shared = overlap_seconds(start, end, ad["start"], ad["end"])
            shorter = min((end - start).total_seconds(), (ad["end"] - ad["start"]).total_seconds())
            # With two ads over one video, the one that shares more of it is the one the video is
            if shared > 0 and shared >= OVERLAP_SHARE * shorter and shared > best:
                rated_ad, best = ad, shared
        # Only videos the rater watched are compared. A video that is one of the counted ads is compared even
        # when the watching stopped part-way through it: the ad counts, so the video that is it must too, or a
        # detector that was right would be marked as having missed it.
        if rated_ad is None and not any(watched_start <= middle <= watched_end for _, watched_start, watched_end in watched):
            continue
        # Where the video begins in the recording (its middle, if it began before the recording did)
        part, seconds_in = place_in_recording(start, parts)
        if part is None:
            part, seconds_in = place_in_recording(middle, parts)
        video = {
            "row": row_number, "index": row.get("index"), "part": part, "at_s": seconds_in,
            "seconds": round((end - start).total_seconds(), 1), "flagged": bool(row.get("is_ad")),
            "account": row.get("account"), "caption": row.get("caption"), "matched_label": row.get("matched_label"),
            "matched_text": row.get("matched_text"), "match_score": row.get("match_score"), "frame_path": row.get("frame_path"),
            "rated_ad": None if rated_ad is None else rated_ad["number"]
        }
        if rated_ad is not None:
            rated_ad["videos"].append(video)
        videos.append(video)
    return ads, videos, watched


def figures(ratings, ads, videos, watched, parts):
    # The counts, shares and the lists of misses and false flags, from what match() returned

    def summary_of(ad):
        return {key: ad[key] for key in ["number", "part", "start_s", "end_s", "label", "unsure", "note"]} | {
            "videos": [{key: video[key] for key in ["index", "at_s", "seconds", "flagged", "account", "caption", "matched_text", "match_score", "frame_path"]} for video in ad["videos"]]
        }

    # A rated ad is caught when any of the videos that are it was flagged
    caught = [ad for ad in ads if any(video["flagged"] for video in ad["videos"])]
    missed = [ad for ad in ads if ad not in caught]
    sure = [ad for ad in ads if not ad["unsure"]]
    sure_caught = [ad for ad in caught if not ad["unsure"]]
    flagged = [video for video in videos if video["flagged"]]
    right_flags = [video for video in flagged if video["rated_ad"] is not None]
    false_flags = [video for video in flagged if video["rated_ad"] is None]
    ordinary = [video for video in videos if video["rated_ad"] is None]
    watched_files = {file for file, _, _ in watched}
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
        "rated_ads_not_watched": len([ad for ad in ratings.get("ads", []) if ad.get("end_s") is not None]) - len(counted_ads(ratings)),
        # Watched video files whose start time is a guess (the recorder never said when it began), so the
        # rating and the log may not line up there and real ads can look missed
        "start_time_guessed": [part["file"] for part in parts if part.get("start_time_from") == "launch" and part["file"] in watched_files],
        "missed_ads": [summary_of(ad) for ad in missed],
        "caught_ads": [summary_of(ad) for ad in caught],
        "false_flag_videos": [{key: video[key] for key in ["index", "part", "at_s", "seconds", "account", "caption", "matched_label", "matched_text", "match_score", "frame_path"]} for video in false_flags]
    }


def compare(ratings, impressions, parts):
    # ratings: a finished rating as saved; impressions: the log's rows; parts: load_parts().
    return figures(ratings, *match(ratings, impressions, parts), parts)


def mark_seen_now(folder, rater, now=None):
    # Writes into a rating that its rater has now seen the detector's answers, the first time they do
    ratings = load_ratings(folder, rater)
    if not ratings.get("compared_at"):
        ratings["compared_at"] = time_text(now or datetime.datetime.now().astimezone())
        write_ratings(folder, rater, ratings)


def compare_folder(folder, rater, mark_seen=False, now=None, log=None):
    # Compares one rater's finished rating of a recording with one of the detector's logs in the same
    # folder (see choose_log). Raises ValueError with a plain message when there is nothing to compare yet.
    # mark_seen: write down that the rater has seen the answers. Only the page does: printing a comparison
    # in the terminal is the researcher looking, not the rater.
    ratings = load_ratings(folder, rater)
    if not ratings.get("finished"):
        raise ValueError("This rating is not finished yet. The detector's answers are only shown once it is, so that they cannot sway the rating.")
    chosen = choose_log(folder, log)
    if chosen is None:
        raise ValueError("This recording has no detector log to compare with yet. Run the detector over the recording first.")
    result = compare(ratings, load_impressions(folder, chosen), load_parts(folder))
    result["log"] = chosen
    result["logs_present"] = logs_present(folder)
    # Written down only once there are figures to show, so that a comparison that failed is not counted as seen
    if mark_seen:
        mark_seen_now(folder, rater, now)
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
    if result["start_time_guessed"]:
        lines.append(f"  NOTE: the start time of {', '.join(result['start_time_guessed'])} is a guess, so the rating and the log may not line up there.")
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
