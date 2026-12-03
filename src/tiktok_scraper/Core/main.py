# Python Standard Library Dependencies
import argparse
import datetime
import json
import os
import subprocess
import urllib.request
import threading
import queue

# External Dependency Imports
import pandas
import boto3
from dotenv import load_dotenv

# Internal Dependency Imports
from tiktok_scraper.Core.global_vars import monitoring_data
from tiktok_scraper.Core.selenium_utils import start_webdriver, search_for_ad
from tiktok_scraper.Core.processing import process_ad, finish_processing
from tiktok_scraper.Core.logger import start_logging
from tiktok_scraper.Core import collector, recorder, runlog
from tiktok_scraper.Core.collector import find_ad, capture_ad, process_ads
from tiktok_scraper.Core.impression import ImpressionLog, clean_label
from tiktok_scraper.Core.phone import choose_phone

#######################################################################################
#                                        Notes:                                       #
#######################################################################################

def clean_location(text):
    # "Red Deer" -> "red-deer": the location goes into folder and file names, and is cleaned by the
    # one rule for everything typed that does (see clean_label)
    return clean_label(text)

def public_network():
    # Where the internet sees this connection: {"ip", "city", "region", "country", "org", ...} or None
    try:
        with urllib.request.urlopen("https://ipinfo.io/json", timeout=10) as response:
            details = json.loads(response.read().decode())
        return {key: details.get(key) for key in ["ip", "city", "region", "country", "org", "timezone"]}
    except Exception:
        return None

def current_commit(repo_dir):
    # The commit of the scraper that is running, for the session record
    try:
        result = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo_dir, capture_output=True, timeout=10)
        return result.stdout.decode().strip() or None
    except Exception:
        return None

DEMOGRAPHICS = ["4M", "4F", "7F", "6M", "9F", "10M", "18M", "18F"]
# How the program ends, for whatever started it: 0 the time was up or the operator stopped it,
# 1 an error that starting again might get past, 2 a wrong or missing setting
BAD_SETTINGS = 2
# A session recording is told to end by itself this long after the planned end, in case the collector
# is killed and never stops it
RECORDING_MARGIN_SECONDS = 300

def note_recording_problem(session_recorder, output_dir, session_id, noted):
    # Looked at between videos and at the end of the session. A recording that has stopped for good goes
    # in the run log, once; the session carries on, since what the collector logs is still good. noted is
    # whether that has been done already, and what is returned is whether it has been done now.
    if noted or session_recorder.problem is None:
        return noted
    print("The session recording has stopped and will not start again. What the collector logs is not affected.")
    try:
        runlog.record(output_dir, "recording_stopped", session_id=session_id, problem=session_recorder.problem, parts=len(session_recorder.parts))
    except Exception as e:
        print(e)
    return True

def stop_recording(session_recorder, last_known):
    # Stops the session recording and returns the record of it for session.json. If stopping fails, what
    # is known of the recording is returned with that fault written in, so that the record does not read
    # as if all went well. last_known is the record as it stood when the session started.
    try:
        return session_recorder.stop()
    except Exception as e:
        print(e)
        try:
            known = session_recorder.as_record()
        except Exception:
            known = dict(last_known or {})
        fault = f"the recording could not be stopped ({type(e).__name__}: {e})"
        known["problem"] = f"{known['problem']}; {fault}" if known.get("problem") else fault
        return known

def scrape_tiktok(interface="web", hours=None, city=None, demographic=None, serial=None, end_time=None, unattended=False, record=False, account=None):
    # interface is "web" (browser), "mobile" (BlueStacks window) or "phone" (Android phone over adb).
    # hours, city and demographic are asked for at the keyboard when they are not given. end_time (a
    # datetime) can be given in place of hours. serial picks one of several phones. unattended means
    # nobody is at the keyboard: nothing is asked, and anything missing ends the program instead.
    # record keeps a video of everything the phone shows during the session, for a person to code afterwards.
    # account is a label for the TikTok account that is logged in (never its real name), so that the
    # sessions of one account can be put together afterwards.
    if interface not in ["web", "mobile", "phone"]:
        print("Interface must be web, mobile or phone.")
        quit(BAD_SETTINGS)
    app_interface = interface in ["mobile", "phone"]
    if account is not None:
        account = clean_label(account)
        if account == "":
            print("The account label must contain letters or numbers.")
            quit(BAD_SETTINGS)
    if record and interface != "phone":
        print("Only the phone interface can record the whole session.")
        quit(BAD_SETTINGS)
    if unattended:
        problems = []
        if interface != "phone":
            problems.append("only the phone interface can run unattended")
        if hours is None and end_time is None:
            problems.append("the hours (or an end time) must be given")
        if not city:
            problems.append("the city must be given")
        if not demographic:
            problems.append("the demographic must be given")
        if problems:
            print("Cannot run unattended: " + "; ".join(problems) + ".")
            quit(BAD_SETTINGS)

    # TODO - add support for custom output directory via environment variable
    # TODO - make console portion of CLI prettier and more user friendly
    # TODO - add better error handling for critical errors to log properly
    # TODO - catch the KeyboardInterrupt exception and close the webdriver and threads properly

    # Load the environment variables
    load_dotenv()
    try:
        collector.configure_from_environment()
    except ValueError as e:
        print(e)
        quit(BAD_SETTINGS)

    # Check for output dirs and create them if non_existent
    src_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    output_dir = os.path.join(src_dir, "Output")
    if app_interface:
        # Each app session keeps everything in its own folder inside Output, so earlier sessions can stay
        # where they are and several phones can run at once
        os.makedirs(output_dir, exist_ok=True)
    elif not os.path.exists(output_dir):
        os.mkdir(output_dir)
    else:
        print("Output directory already exists! Please clear the directory before running the scraper.")
        quit(1)

    # Initialize the queue and spreadsheet for processing ads, and s3 client for uploading videos
    processing_queue = queue.Queue()
    if interface == "web":
        data_key = pandas.DataFrame(columns=["Ad ID", "Found at Index", "Demographic", "Location", "Ad Length", "CTA Link", "Caption", "Posting Account"])
        data_key.to_csv(os.path.join(output_dir, "Data Key.csv"), index=False)
        s3_client = boto3.client("s3")

    # Initialize the scraper with user input
    if end_time is not None:
        if end_time.tzinfo is not None:
            # An end time given with a time zone is turned into this computer's local time
            end_time = end_time.astimezone().replace(tzinfo=None)
        if end_time <= datetime.datetime.now():
            print("The end time has already passed.")
            quit(BAD_SETTINGS)
        input_time = round((end_time - datetime.datetime.now()).total_seconds() / 3600, 3)
    elif hours is not None:
        if hours <= 0:
            print("The hours must be more than zero.")
            quit(BAD_SETTINGS)
        input_time = hours
    else:
        valid_time = False
        while not valid_time:
            input_time = input("Please enter the time in hours you would like to scrape TikTok for ads: ")
            if input_time.isdigit() and int(input_time) > 0:
                valid_time = True
                input_time = int(input_time)
            else:
                print("Invalid time entered, please enter a valid number of hours as a digit.")
    if end_time is None:
        end_time = datetime.datetime.now() + datetime.timedelta(hours=input_time)

    # Start the webdriver and allow the user to login
    if interface == "web":
        try:
            driver = start_webdriver()
        except Exception as e:
            print(e)
            quit(1)
    # Collection runs on the local connection: through a VPN TikTok serves no ads. The location is where
    # the collector physically is, and the public IP address is looked up so the record does not rest on typing.
    # With a phone, the connection that matters is the phone's own, looked up once the phone is chosen below.
    network = public_network()
    computer_network = None
    if interface != "phone":
        if network:
            print(f"This connection's public address is in {network.get('city')}, {network.get('region')}, {network.get('country')} ({network.get('org')}).")
            print("If that is a VPN or not where you are, stop and switch the VPN off: TikTok serves no ads through one.")
        else:
            print("Could not look up this connection's public address; the session will record the typed location only.")
    vpn = clean_location(city or "")
    if city is not None and vpn == "":
        print("The city must contain letters or numbers.")
        quit(BAD_SETTINGS)
    vpn_inted = vpn != ""
    while vpn_inted is False:
        vpn = clean_location(input("Please enter the city this collection is running from, and hit enter to continue."))
        if vpn != "":
            vpn_inted = True
        else:
            print("Please enter a location, using letters and numbers.")
    if interface == "web":
        driver.get("https://www.tiktok.com/")
    elif interface == "mobile":
        # Imported here because it needs Windows and the BlueStacks window
        from tiktok_scraper.Core.bluestacks import find_bluestacks_window, BlueStacksDevice
        print("Please open your emulator of choice and open the TikTok app.")
        hwnd = None
        while hwnd is None:
            window_name = input("Please enter the name of the window that contains the TikTok app: ")
            hwnd = find_bluestacks_window(window_name)
        device = BlueStacksDevice(hwnd)
    elif interface == "phone":
        # Look for the phone straight away. Unattended, it is either there or the program ends, to be
        # started again later; with someone at the keyboard, they are asked to get it ready.
        try:
            device = choose_phone(serial, ask=not unattended)
        except RuntimeError as e:
            # adb itself is missing or broken, which starting again will not mend
            print(e)
            runlog.record(output_dir, "session_not_started", reason=f"{type(e).__name__}: {e}", interface=interface, serial=serial)
            quit(BAD_SETTINGS)
        if device is None and unattended:
            runlog.record(output_dir, "session_not_started", reason="no phone ready", interface=interface, serial=serial)
            quit(1)
        if device is None:
            print("Please plug in the phone with USB debugging switched on, unlock it and open the TikTok app.")
        while device is None:
            input("Hit enter when the phone is ready.")
            device = choose_phone(serial)
        # TikTok sees the phone's connection, which need not be this computer's (the phone is on its own
        # Wi-Fi). Record the phone's as the session's network and keep the computer's beside it.
        computer_network = network
        network = device.public_network()
        if network:
            print(f"The phone's public address is in {network.get('city')}, {network.get('region')}, {network.get('country')} ({network.get('org')}).")
            print("If that is a VPN or not where the phone is, stop and switch the VPN off on the phone: TikTok serves no ads through one.")
        else:
            print("Could not look up the phone's public address; the session will record the typed location only.")
    if demographic is not None and demographic.upper() not in DEMOGRAPHICS:
        print(f"The demographic must be one of {', '.join(DEMOGRAPHICS)}.")
        quit(BAD_SETTINGS)
    demographic_logged_in = demographic is not None
    while demographic_logged_in is False:
        demographic = input("Please log in with a TikTok account, enter the demographic of the account, and hit enter to continue.")
        if demographic.upper() in DEMOGRAPHICS:
            demographic_logged_in = True
        else:
            print("Invalid demographic entered, please enter a relevant demographic.")
    # Stored in one spelling however it was typed, since it goes into folder names and upload names
    demographic = demographic.upper()
    print("Scraping TikTok under the demographic: " + demographic)
    
    # Update the global variables with the demographic and location
    monitoring_data["demographic"] = demographic
    monitoring_data["location"] = vpn
    data_lock = threading.Lock()
    stop_event = threading.Event()
    error_event = threading.Event()
    keystroke_event = threading.Event()

    # Start the session folder and the per-impression log: one row and one stored frame per video
    impression_log = None
    session_recorder = None
    if app_interface:
        if record:
            try:
                # Checked before the phone is touched, like the screen reader below: a missing recorder
                # is a set-up fault that starting again will not mend
                recorder.scrcpy_version()
            except RuntimeError as e:
                print(e)
                print("The session cannot be recorded. Exiting...")
                runlog.record(output_dir, "session_not_started", reason=f"{type(e).__name__}: {e}", interface=interface, serial=serial)
                quit(BAD_SETTINGS)
        try:
            # The screen reader is loaded before the phone is touched: if it cannot start, there is no
            # point waking the phone, and starting again would not help
            collector.engine_name()
        except Exception as e:
            print(e)
            print("The screen reader could not be started. Exiting...")
            runlog.record(output_dir, "session_not_started", reason=f"{type(e).__name__}: {e}", interface=interface, serial=serial)
            quit(BAD_SETTINGS)
        try:
            # Wakes the phone, clears its lock screen and starts TikTok afresh
            device.prepare()
            device_details = device.describe()
            session_id = f"{datetime.datetime.now():%Y%m%dat%H%M%S}_{demographic}_{vpn}"
            if device_details.get("serial"):
                session_id += "_" + device_details["serial"][-4:]
            session_dir = os.path.join(output_dir, session_id)
            os.mkdir(session_dir)
            pandas.DataFrame(columns=["Ad ID", "Demographic", "Location", "FPS", "Found At Index"]).to_csv(os.path.join(session_dir, "Data Key.csv"), index=False)
            if record:
                # Started before the first video is read, so every video in the log is also in the recording
                session_recorder = recorder.SessionRecorder(
                    device.serial, session_dir,
                    seconds=(end_time - datetime.datetime.now()).total_seconds() + RECORDING_MARGIN_SECONDS
                )
                session_recorder.start()
            session_record = {
                "session_id": session_id,
                "started_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "planned_hours": input_time,
                "planned_end": end_time.astimezone().isoformat(timespec="seconds"),
                "interface": interface,
                "demographic": demographic,
                # "account" in the log's rows is the account that posted each video, so the label of the
                # account doing the watching has its own name
                "account_label": account,
                "location": vpn,
                "network": network,
                "computer_network": computer_network,
                "collector_commit": current_commit(src_dir),
                "screen_reader": collector.SCREEN_READER,
                "ocr_engine": collector.engine_name(),
                "reads_per_video": collector.READS_PER_VIDEO,
                "uploads": collector.uploads_enabled(),
                "dwell_seconds": collector.DWELL_SECONDS,
                "unattended": unattended,
                "recording": session_recorder.as_record() if session_recorder is not None else None,
                "device": device_details
            }
            recorder.write_json_safely(os.path.join(session_dir, "session.json"), session_record)
            impression_log = ImpressionLog(session_dir, session_id, {"demographic": demographic, "location": vpn, "account_label": account})
        except Exception as e:
            # Anything that goes wrong before the session has begun is written down, and the phone is
            # put back as it was found, so a failed start does not leave it awake with TikTok open
            print(e)
            print("The session could not be started. Exiting...")
            runlog.record(output_dir, "session_not_started", reason=f"{type(e).__name__}: {e}", interface=interface, serial=serial)
            try:
                if session_recorder is not None:
                    session_recorder.stop()
                device.close()
            except Exception as closing_error:
                print(closing_error)
            quit(1)
        # One line in the run log for the start; the matching line for the end is written however it ends
        runlog.record(output_dir, "session_start", session_id=session_id, interface=interface, demographic=demographic, account_label=account, location=vpn,
                      device=device_details.get("serial") or device_details.get("window_title"), model=device_details.get("model"),
                      tiktok_version=device_details.get("tiktok_version"), collector_commit=session_record["collector_commit"],
                      planned_end=session_record["planned_end"], unattended=unattended)
        print("Session folder: " + session_dir)
        if session_recorder is not None:
            print("Recording the whole session to " + os.path.join(session_dir, session_recorder.parts[0]["file"]))
        if not collector.uploads_enabled():
            print("Test mode: recorded ads are kept in the session folder and NOT uploaded to S3 (UPLOAD_ADS is off).")
        if collector.SCREEN_READER == "ui":
            print("Taking the on-screen text from the phone first (slow), and reading a screenshot where it gives none.")
        print(f"Reading the screen with {collector.engine_name()}: at least {collector.READS_PER_VIDEO} reads and {collector.DWELL_SECONDS} seconds per video.")

    # Define and start the logging and scraping threads
    try:
        logging_thread = threading.Thread(target=start_logging, args = (f"{demographic}_{vpn}", stop_event, error_event, keystroke_event, data_lock))
        logging_thread.start()
    except Exception as e:
        print(e)
        print("An error occurred while starting the logger. Exiting...")
        quit(1)

    # Define and start the processing thread
    try:
        if interface == "web":
            processing_thread = threading.Thread(target=finish_processing, args = (stop_event, error_event, processing_queue, output_dir, s3_client))
        else:
            processing_thread = threading.Thread(target=process_ads, args = (stop_event, error_event, keystroke_event, processing_queue, session_dir))
        processing_thread.start()
    except Exception as e:
        print(e)
        print("An error occurred while starting the processing thread. Exiting...")
        error_event.set()
        logging_thread.join()
        quit(1)

    # Recursively scroll TikTok looking for ads until the designated time is up
    end_reason = "error: the program stopped without saying why"
    # The record of the recording once it has been stopped, and whether a recording that died has gone in the run log
    recording_ended = None
    recording_problem_noted = False
    try:
        while datetime.datetime.now() < end_time:
            if session_recorder is not None:
                recording_problem_noted = note_recording_problem(session_recorder, output_dir, session_id, recording_problem_noted)
            if app_interface and error_event.is_set():
                # The uploader has stopped. Ending here lets the session be started again with a working one,
                # in place of hours of recordings piling up on this computer
                raise RuntimeError("the uploader stopped after an error (see the message above)")
            if interface == "web":
                search_for_ad(driver)
                process_ad(driver, output_dir, data_lock, processing_queue)
            else:
                # find_ad comes back without an ad when the time is up
                if find_ad(device, impression_log, stop_at=end_time.timestamp()):
                    capture_ad(device, session_dir, data_lock, processing_queue, impression_log)
        end_reason = "completed"
    except KeyboardInterrupt:
        end_reason = "stopped by operator"
        print("Keyboard interrupt detected. Exiting...")
        # Close the last row now, so its end time is the moment of stopping and not when the other threads finish
        if impression_log is not None:
            impression_log.close("session_end")
        # The recording ends with the session, not after the uploads still waiting have finished
        if session_recorder is not None:
            recording_ended = stop_recording(session_recorder, session_record.get("recording"))
        keystroke_event.set()
        processing_thread.join()
        logging_thread.join()
        quit(0)
    except Exception as e:
        end_reason = f"error: {type(e).__name__}: {e}"
        print(e)
        print("An error occurred while scraping TikTok. Exiting...")
        if impression_log is not None:
            impression_log.close("session_end")
        if session_recorder is not None:
            recording_ended = stop_recording(session_recorder, session_record.get("recording"))
        error_event.set()
        logging_thread.join()
        processing_thread.join()
        quit(1)
    finally:
        # Write the row for the video still on screen, however the session ended
        if impression_log is not None:
            impression_log.close("session_end")
        if app_interface:
            # The end of the session goes in the run log and in the session's own record, whatever ended it
            ending = {
                "ended_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "end_reason": end_reason,
                "videos": monitoring_data["videos_watched"],
                "ads": monitoring_data["ads_found"]
            }
            if session_recorder is not None:
                # Stopped before the phone is closed (if it has not been already), and its record (files,
                # start and end times) kept with the session's
                if recording_ended is None:
                    recording_ended = stop_recording(session_recorder, session_record.get("recording"))
                ending["recording"] = recording_ended
                # A recording that died since it was last looked at still gets its line in the run log
                note_recording_problem(session_recorder, output_dir, session_id, recording_problem_noted)
            try:
                # The run log says how the recording went too. Both are empty for a session that was not recorded.
                runlog.record(output_dir, "session_end", session_id=session_id, reason=end_reason, videos=ending["videos"], ads=ending["ads"],
                              recording_problem=recording_ended.get("problem") if recording_ended else None,
                              recording_parts=len(recording_ended.get("parts") or []) if recording_ended else None)
                session_record.update(ending)
                recorder.write_json_safely(os.path.join(session_dir, "session.json"), session_record)
            except Exception as e:
                print(e)
            try:
                device.close()
            except Exception as e:
                print(e)

    # Stop the logging thread and close the webdriver
    stop_event.set()
    logging_thread.join()
    if interface == "web":
        driver.quit()
    processing_thread.join()
    print("Scraping complete. Please check the Output directory for the scraped ads.")



# Test code below
if __name__ == '__main__':
    # With nothing on the command line everything is asked at the keyboard, as before. Settings given
    # here are not asked for; with --unattended nothing is asked at all (see supervise.py).
    parser = argparse.ArgumentParser(description="Collect TikTok ads")
    parser.add_argument("--interface", choices=["web", "mobile", "phone"], default=None)
    parser.add_argument("--hours", type=float, default=None, help="how long to collect for")
    parser.add_argument("--until", default=None, help="when to stop, as a date and time such as 2026-12-01T15:30:00, in place of --hours")
    parser.add_argument("--city", default=None, help="the city the collector is physically in")
    parser.add_argument("--demographic", default=None, help="the demographic of the logged-in account: " + ", ".join(DEMOGRAPHICS))
    parser.add_argument("--serial", default=None, help="which phone, when several are plugged in (see adb devices)")
    parser.add_argument("--account", default=None, help="a label for the logged-in TikTok account, such as a01 (not its real name), recorded with the session")
    parser.add_argument("--unattended", action="store_true", help="ask nothing; stop if a setting is missing or no phone is ready")
    parser.add_argument("--record", action="store_true", help="also record everything the phone shows, for a person to code afterwards (phone only; needs scrcpy)")
    args = parser.parse_args()
    interface = args.interface or input("Please enter the interface you would like to use (web/mobile/phone): ")
    until = None
    if args.until:
        try:
            until = datetime.datetime.fromisoformat(args.until)
            if until.tzinfo is not None:
                until = until.astimezone().replace(tzinfo=None)
        except ValueError:
            print("--until must be a date and time such as 2026-12-01T15:30:00.")
            quit(BAD_SETTINGS)
    scrape_tiktok(interface, hours=args.hours, city=args.city, demographic=args.demographic, serial=args.serial, end_time=until, unattended=args.unattended, record=args.record, account=args.account)
