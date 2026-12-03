# Python Standard Library Dependencies
import argparse
import collections
import glob
import json
import os
import statistics
import sys

# Internal Dependency Imports
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src"))
from tiktok_scraper.Core.impression import clean_label

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# How many ads each account is being shown, day by day, from the session folders on this
# computer. It is the early warning for an account that has stopped receiving ads: two
# test accounts went from more than 10 ads per 100 videos to none within a day in November
# 2026, and nothing in a single session's output makes that obvious.
#
#   python tools/ad_rate.py                    every account, one line per day
#   python tools/ad_rate.py --account a01      one account
#   python tools/ad_rate.py --sessions         one line per session
#
# Sessions are grouped by the account label given to the collector with --account. Sessions
# without a label are grouped by demographic, city and phone, which is only right if one
# account was used on that phone. --account here takes either kind of name as the report
# prints it; capitals, spaces and underscores make no difference.
#
# It ends with exit code 2 when an account's ad rate has dropped, so a script that runs it
# can tell, and 0 otherwise. A session whose files cannot be read is named and left out.

REPO_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(REPO_DIR, "src", "Output")
# A day with fewer videos than this says too little about the ad rate to judge or to judge others by
MIN_VIDEOS = 50
# A day is flagged when its ads per 100 videos is below this share of the account's best earlier day
DROP_SHARE = 1 / 3
# The newest sessions are also judged by themselves, back to at least this many videos, so that a
# drop part-way through a day shows up the same day
LATEST_VIDEOS = 100


def load_session(folder):
    # One session's counts, or None if the folder is not a session with a log. Raises ValueError, saying
    # which file, when the session's files cannot be read.
    log_path = os.path.join(folder, "impressions.jsonl")
    if not os.path.exists(log_path):
        return None
    with open(log_path, encoding="utf-8") as file:
        lines = [line for line in file if line.strip()]
    rows = []
    for number, line in enumerate(lines, start=1):
        try:
            rows.append(json.loads(line))
        except ValueError:
            # A collector that was cut off can leave half a line at the very end. The rows before it are
            # whole and are counted. A bad line anywhere else means the file cannot be trusted.
            if number < len(lines):
                raise ValueError(f"line {number} of impressions.jsonl cannot be read")
    if not rows:
        return None
    record = {}
    record_path = os.path.join(folder, "session.json")
    if os.path.exists(record_path):
        with open(record_path, encoding="utf-8") as file:
            try:
                record = json.load(file)
            except ValueError:
                raise ValueError("session.json cannot be read")
    first = rows[0]
    label = record.get("account_label") or first.get("account_label")
    serial = (record.get("device") or {}).get("serial") or ""
    return {
        "session_id": first.get("session_id") or os.path.basename(folder),
        "account": label or "_".join(part for part in [first.get("demographic"), first.get("location"), serial[-4:]] if part),
        "labelled": bool(label),
        "day": (first.get("shown_at") or "")[:10],
        "started": first.get("shown_at") or "",
        "videos": len(rows),
        "ads": sum(1 for row in rows if row.get("is_ad")),
        "seconds_on_screen": [row["dwell_s"] for row in rows if not row.get("is_ad") and row.get("dwell_s") is not None],
        "dwell_setting": record.get("dwell_seconds")
    }


def load_sessions(folders, unreadable=None):
    # Every session in these folders, oldest first. One that cannot be read is left out and, if a list is
    # given as unreadable, added to it as (folder name, what is wrong), so that one damaged session does not
    # stop every other account being checked.
    sessions = []
    for output_dir in folders:
        for folder in sorted(glob.glob(os.path.join(output_dir, "*"))):
            if os.path.isdir(folder):
                try:
                    session = load_session(folder)
                except (OSError, ValueError) as error:
                    if unreadable is not None:
                        unreadable.append((os.path.basename(folder), str(error)))
                    continue
                if session is not None:
                    sessions.append(session)
    return sorted(sessions, key=lambda session: session["started"])


def same_account(name, asked):
    # Whether a session's account name is the one asked for, however either was typed
    return clean_label(name) == clean_label(asked)


def per_100(ads, videos):
    return 100 * ads / videos if videos else 0.0


def days_of(sessions):
    # One account's sessions -> one line per day, oldest first, each marked if the ad rate has dropped
    by_day = collections.OrderedDict()
    for session in sessions:
        day = by_day.setdefault(session["day"], {"day": session["day"], "sessions": 0, "videos": 0, "ads": 0, "seconds_on_screen": []})
        day["sessions"] += 1
        day["videos"] += session["videos"]
        day["ads"] += session["ads"]
        day["seconds_on_screen"] += session["seconds_on_screen"]
    days = list(by_day.values())
    best = None
    for day in days:
        day["per_100"] = per_100(day["ads"], day["videos"])
        day["median_seconds"] = statistics.median(day["seconds_on_screen"]) if day["seconds_on_screen"] else None
        day["dropped"] = bool(best and day["videos"] >= MIN_VIDEOS and day["per_100"] < best * DROP_SHARE)
        day["best_before"] = best
        if day["videos"] >= MIN_VIDEOS:
            best = max(best or 0.0, day["per_100"])
    return days


def latest_of(sessions):
    # The newest sessions of one account, back far enough to hold LATEST_VIDEOS videos (or all there are)
    videos = ads = 0
    for session in reversed(sessions):
        videos += session["videos"]
        ads += session["ads"]
        if videos >= LATEST_VIDEOS:
            break
    return {"videos": videos, "ads": ads, "per_100": per_100(ads, videos)}


def by_account(sessions):
    accounts = collections.OrderedDict()
    for session in sessions:
        accounts.setdefault(session["account"], []).append(session)
    return accounts


def report(sessions, show_sessions=False):
    # Prints the table and returns the accounts whose latest day is flagged
    starved = []
    for account, its_sessions in by_account(sessions).items():
        labelled = its_sessions[-1]["labelled"]
        print(f"\nAccount {account}" + ("" if labelled else "  (no account label: grouped by demographic, city and phone)"))
        print(f"  {'day':<12}{'sessions':>9}{'videos':>8}{'ads':>6}{'ads/100':>9}{'median s on screen':>20}")
        days = days_of(its_sessions)
        for day in days:
            seconds = f"{day['median_seconds']:.1f}" if day["median_seconds"] is not None else "-"
            note = f"   <-- down from {day['best_before']:.1f} on this account's best earlier day" if day["dropped"] else ""
            print(f"  {day['day']:<12}{day['sessions']:>9}{day['videos']:>8}{day['ads']:>6}{day['per_100']:>9.1f}{seconds:>20}{note}")
            if show_sessions:
                for session in its_sessions:
                    if session["day"] == day["day"]:
                        print(f"      {session['session_id']:<44}{session['videos']:>6} videos{session['ads']:>5} ads{per_100(session['ads'], session['videos']):>7.1f}/100")
        latest = latest_of(its_sessions)
        best = max([day["per_100"] for day in days if day["videos"] >= MIN_VIDEOS], default=0.0)
        latest_dropped = latest["videos"] >= MIN_VIDEOS and best > 0 and latest["per_100"] < best * DROP_SHARE
        print(f"  newest {latest['videos']} videos: {latest['ads']} ads ({latest['per_100']:.1f} per 100)" + ("   <-- dropped" if latest_dropped else ""))
        if latest_dropped or (days and days[-1]["dropped"]):
            starved.append(account)
    if starved:
        print("\nWARNING: the ad rate has dropped on " + ", ".join(starved) + ". Stop collecting on it and look before running more sessions.")
    return starved


def main(arguments=None):
    # Prints the report. Returns the exit code: 2 when an account's ad rate has dropped, else 0.
    parser = argparse.ArgumentParser(description="Ads per 100 videos for each account, by day")
    parser.add_argument("--account", default=None, help="only this account, by its label or by the name this report prints for it")
    parser.add_argument("--sessions", action="store_true", help="also list each session")
    parser.add_argument("--dir", action="append", default=None, help="a folder of session folders (default: src/Output); can be given more than once")
    args = parser.parse_args(arguments)
    unreadable = []
    found = load_sessions(args.dir or [OUTPUT_DIR], unreadable)
    if args.account:
        found = [session for session in found if same_account(session["account"], args.account)]
    starved = []
    if not found:
        print("No sessions with a log were found" + (f" for the account {args.account!r}." if args.account else "."))
    else:
        starved = report(found, show_sessions=args.sessions)
    for name, reason in unreadable:
        print(f"LEFT OUT, could not be read: {name} ({reason}). Its videos and ads are not in the figures above.")
    return 2 if starved else 0


# Test code below
if __name__ == '__main__':
    sys.exit(main())
