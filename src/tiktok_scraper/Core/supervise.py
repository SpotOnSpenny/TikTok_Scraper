# Python Standard Library Dependencies
import argparse
import datetime
import os
import subprocess
import sys
import time

# Internal Dependency Imports
from tiktok_scraper.Core import runlog

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# Keeps a collection going unattended. It starts the collector as a separate program and,
# if that stops with an error (the phone dropped off USB, an upload failed, something
# crashed), waits and starts it again until the hours asked for are up. Every start, stop
# and restart is written to Output/run_log.jsonl.
#
#   python -m tiktok_scraper.Core.supervise --hours 2 --city calgary --demographic 18M
#
# Run it from the src folder. Ctrl+C stops the collector and the supervisor together.

# The collector's exit codes
COMPLETED = 0          # the time was up, or the operator stopped it
BAD_SETTINGS = 2       # a setting was wrong or missing; starting again would not help
# After a failure the wait before starting again doubles each time, from the first to the longest
FIRST_WAIT_SECONDS = 30
LONGEST_WAIT_SECONDS = 300
# More failures than this within an hour and the supervisor gives up
RESTARTS_PER_HOUR = 6
# With less than this left, another start is not worth making
LEAST_SECONDS_WORTH_STARTING = 60


# After Ctrl+C the collector is given this long to finish its log, its uploads and the phone's shutdown
SHUTDOWN_SECONDS = 120


def run_collector(command):
    # Runs the collector and returns its exit code. On Ctrl+C the collector gets the same interrupt and
    # shuts itself down; this waits for it to finish instead of cutting it off, then passes the interrupt on.
    process = subprocess.Popen(command)
    try:
        return process.wait()
    except KeyboardInterrupt:
        try:
            process.wait(timeout=SHUTDOWN_SECONDS)
        except subprocess.TimeoutExpired:
            process.kill()
        raise


def output_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "Output")


def supervise(settings, hours, run=run_collector, sleep=time.sleep, now=datetime.datetime.now, log_dir=None):
    # settings is the collector's command-line settings, for example ["--interface", "phone", "--city", "calgary"].
    # Returns "completed", "gave up: ..." or "stopped by operator".
    log_dir = log_dir or output_dir()
    end = now() + datetime.timedelta(hours=hours)
    failures = []
    runlog.record(log_dir, "supervisor_start", hours=hours, until=end.isoformat(timespec="seconds"), settings=settings)
    outcome = "completed"
    try:
        while True:
            if (end - now()).total_seconds() < LEAST_SECONDS_WORTH_STARTING:
                break
            command = [sys.executable, "-m", "tiktok_scraper.Core.main"] + list(settings) + ["--until", end.isoformat(timespec="seconds"), "--unattended"]
            code = run(command)
            if code == COMPLETED:
                break
            if code == BAD_SETTINGS:
                outcome = "gave up: the collector reported a wrong or missing setting"
                break
            failures = [moment for moment in failures if (now() - moment).total_seconds() < 3600] + [now()]
            if len(failures) > RESTARTS_PER_HOUR:
                outcome = f"gave up: the collector failed more than {RESTARTS_PER_HOUR} times in an hour"
                break
            wait = min(LONGEST_WAIT_SECONDS, FIRST_WAIT_SECONDS * 2 ** (len(failures) - 1))
            if (end - now()).total_seconds() - wait < LEAST_SECONDS_WORTH_STARTING:
                outcome = "completed"
                runlog.record(log_dir, "restart_skipped", exit_code=code, reason="the time is nearly up")
                break
            runlog.record(log_dir, "restart", exit_code=code, failures_this_hour=len(failures), wait_seconds=wait)
            print(f"The collector stopped with an error (exit code {code}). Starting it again in {wait} seconds.")
            sleep(wait)
    except KeyboardInterrupt:
        outcome = "stopped by operator"
    runlog.record(log_dir, "supervisor_end", outcome=outcome)
    print("Supervisor finished: " + outcome)
    return outcome


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Run the collector unattended, starting it again after failures")
    parser.add_argument("--hours", type=float, required=True, help="how long to collect for")
    parser.add_argument("--city", required=True, help="the city the collector is physically in")
    parser.add_argument("--demographic", required=True, help="the demographic of the logged-in account")
    parser.add_argument("--interface", default="phone", choices=["phone"], help="only the phone can run unattended")
    parser.add_argument("--serial", default=None, help="which phone, when several are plugged in (see adb devices)")
    parser.add_argument("--account", default=None, help="a label for the logged-in TikTok account, such as a01, recorded with every session")
    parser.add_argument("--record", action="store_true", help="also record everything the phone shows, for a person to code afterwards (needs scrcpy)")
    args = parser.parse_args()
    settings = ["--interface", args.interface, "--city", args.city, "--demographic", args.demographic]
    if args.serial:
        settings += ["--serial", args.serial]
    if args.account:
        settings += ["--account", args.account]
    if args.record:
        settings.append("--record")
    outcome = supervise(settings, args.hours)
    sys.exit(0 if outcome in ("completed", "stopped by operator") else 1)
