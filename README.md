# TikTok Scraper

Scrolls the TikTok For You feed on an Android phone, logs one row and one screenshot for
every video it sees, and records and uploads the ads it finds.

The phone is plugged into a computer by USB and driven from there. Nothing is installed on the
phone apart from TikTok. A BlueStacks emulator window and the TikTok website can also be used
(see [Other interfaces](#other-interfaces)), but the phone is the route that is tested and
recommended.

- [What you need](#what-you-need)
- [One-time setup](#one-time-setup)
- [Running a collection](#running-a-collection)
- [Running unattended](#running-unattended)
- [What a session produces](#what-a-session-produces)
- [Quick test run](#quick-test-run)
- [Settings](#settings)
- [Troubleshooting](#troubleshooting)
- [Other interfaces](#other-interfaces)
- [For developers](#for-developers)

## What you need

- A computer running Windows, with internet. (Linux and WSL also work for the phone route.)
- An Android phone (tested on a Pixel 4 with Android 12), with a USB cable that carries data.
- A Wi-Fi network for the phone. The USB cable carries commands only, not internet.
- A TikTok account for the phone to be logged into.
- An AWS access key that can write to the S3 bucket the ads are uploaded to.
- No VPN on the phone. TikTok serves no ads through one. (TikTok only sees the phone's connection, so a
  VPN on the computer does not matter for the phone route.)

## One-time setup

### 1. Get the code

Install [Git](https://git-scm.com/downloads) if the computer does not have it, then in a terminal:

```
git clone https://github.com/SpotOnSpenny/TikTok_Scraper.git
cd TikTok_Scraper
```

### 2. Create the Python environment

The collector is tested on Python 3.12, and one of its parts does not work on 3.13. The conda
environment in this repository pins the right version, whatever Python the computer has.

1. Install Miniforge (a small version of conda). On Windows:
   ```
   winget install -e --id CondaForge.Miniforge3
   ```
2. Open **Miniforge Prompt** from the Start menu and go to the `TikTok_Scraper` folder.
3. Create the environment. This downloads a few gigabytes and takes several minutes:
   ```
   conda env create -f environment.yml
   ```
4. Activate it. Do this every time you open a new terminal to run the collector:
   ```
   conda activate tiktok-scraper
   ```

After pulling new code later, bring the environment up to date with
`conda env update -f environment.yml --prune`.

### 3. Install adb

`adb` is Google's tool for controlling an Android phone over USB. On Windows:

```
winget install Google.PlatformTools
```

Close and reopen the terminal, then check it runs:

```
adb version
```

If the command is not found, see [Troubleshooting](#troubleshooting).

### 4. Fill in the settings file

Copy `src/.envexample` to a new file called `src/.env` and open it in a text editor. Fill in:

| Setting | What to put |
|---|---|
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | The AWS key that can write to the bucket |
| `S3_BUCKET` | The name of the bucket recorded ads are uploaded to |
| `PAPERTRAIL_PORT` | The Papertrail port number, for the 15-minute progress messages. Leave empty to go without them |
| `LOGGING_LEVEL` | `info` |
| `ADB_PATH` | Leave empty unless `adb` is not on the PATH; then the full path to `adb.exe` |
| `SCRCPY_PATH` | Only for [recording whole sessions](#recording-a-whole-session). Leave empty unless `scrcpy` is not on the PATH; then the full path to `scrcpy.exe` |

Leave the other lines empty to use the defaults. They are explained under [Settings](#settings).
`src/.env` holds secrets and is never committed to git.

### 5. Prepare the phone

1. **Switch on USB debugging.** In the phone's Settings, open *About phone* and tap *Build
   number* seven times. Go back, open *System > Developer options*, and switch on *USB debugging*.
2. **Remove the screen lock** (Settings > Security > Screen lock > None), so the phone never
   needs unlocking during a run.
3. **Connect the phone to Wi-Fi**, with no VPN app running on it.
4. **Install TikTok** from the Play Store (the full app, not TikTok Lite) and log in with the
   account you are collecting under. Do not log in with "Continue with Google", and decline
   contact syncing.
5. **Plug the phone into the computer.** A prompt appears on the phone: *Allow USB debugging?*
   Tick *Always allow from this computer* and accept.
6. **Check the computer can see it:**
   ```
   adb devices
   ```
   The phone should be listed with the word `device` beside it. `unauthorized` means the prompt
   on the phone has not been accepted yet.

## Running a collection

1. Turn off any VPN on the phone.
2. Plug in the phone. It can be asleep or on its home screen: the collector wakes it, clears the
   lock screen (there must be no passcode), closes TikTok if it is open and starts it afresh on the
   **For You** feed, and turns away TikTok's opening pop-ups.
3. Open Miniforge Prompt, go to the repository, and activate the environment:
   ```
   conda activate tiktok-scraper
   cd src
   ```
4. **Check the phone first** (optional, takes a few seconds):
   ```
   python -m tiktok_scraper.Core.phone
   ```
   It prints the phone's model and TikTok version, saves `phone_check.jpg`, and swipes once.
   The video on the phone should change.
5. **Start the collector:**
   ```
   python -m tiktok_scraper.Core.main
   ```
6. **Answer its questions:**

   | Question | Answer |
   |---|---|
   | Interface | `phone` |
   | Time in hours | A whole number, 1 or more |
   | City this collection is running from | The city you are physically in, for example `calgary` or `red deer` |
   | Hit enter when the phone is ready | Press Enter. If several phones are plugged in, it then asks which one |
   | Demographic of the account | One of `4M`, `4F`, `7F`, `6M`, `9F`, `10M`, `18M`, `18F` |

   Once the phone is found, the collector prints where the phone's internet connection appears
   to be. If that is not where the phone is, a VPN is on: stop and switch it off on the phone.

7. **Leave it running.** Do not touch the phone. The console prints one line per video:
   - `No ad found at index: 12 (2 reads, 5.3s)` for an ordinary video, which is then swiped away.
   - `Ad found at index: 13` for an ad, which is then recorded for 20 seconds and uploaded.
   - `Swipe not confirmed ..., swiping again` when a swipe did not change the video.

8. **Stopping.** The collector stops by itself when the hours are up, after finishing the video
   or ad that is on screen. It then closes TikTok and turns the phone's screen off. To stop early, press **Ctrl+C** once and wait: it finishes the log
   and the uploads, which can take up to 30 seconds.

The computer's mouse and keyboard are free to use while the phone route runs. It is built so that
several phones can run at once, each from its own terminal, though that has not been tried yet.

## Running unattended

For long runs with nobody watching, start the collector through the supervisor. It asks nothing,
and if the collector stops with an error (the phone dropped off USB, an upload failed, something
crashed) it waits and starts it again until the hours are up. From the `src` folder:

```
python -m tiktok_scraper.Core.supervise --hours 2 --city calgary --demographic 18M
```

Add `--serial <serial>` when several phones are plugged in (`adb devices` lists them; the last
few characters are enough). Ctrl+C stops the collector and the supervisor together.

Add `--account <label>` to say which TikTok account is logged in, for example `--account a01`.
Use a label of your own, not the account's real name. It is written into the session record and
every row of the log, and it is what the [ad-rate check](#checking-an-account-is-still-getting-ads)
groups sessions by. Labels are stored in lower case with hyphens in place of spaces and
underscores, so `A_01` is stored as `a-01`.

- After a failure it waits 30 seconds, then 60, 120, 240 and at most 300, before starting again.
- A restarted session stops at the original end time; it does not get a fresh set of hours.
- After more than six failures in an hour it gives up.
- It does not restart when a setting is wrong (an unknown demographic, for example).

Every start, stop and restart is written to `src/Output/run_log.jsonl`, one line each, with the
time, the session, why it ended and how many videos and ads it had seen (and, for a session
started with `--record`, whether the recording had a problem and how many files it made). That
file is the place to look to see whether the collector was running at a given time:

```python
import pandas
runs = pandas.read_json("src/Output/run_log.jsonl", lines=True)
```

The collector itself also takes its settings on the command line, which skips the questions:

```
python -m tiktok_scraper.Core.main --interface phone --hours 2 --city calgary --demographic 18M
```

The phone must have no screen lock for unattended running: if it locks, the collector cannot
get back in.

## Recording a whole session

The collector only keeps a video of what it decides is an ad. To check that decision, a person
needs to see everything the phone showed, including the ads the collector missed. Adding
`--record` makes a second, separate program (scrcpy) copy the phone's screen and sound into one
video file for the whole session. It does not pass through the ad detector, and it never touches
the phone's screen.

Install scrcpy once (version 2.1 or newer). On Windows:

```
winget install Genymobile.scrcpy
```

Close and reopen the terminal and check that `scrcpy --version` runs. Then add `--record` to any
of the ways of starting a phone session:

```
python -m tiktok_scraper.Core.main --interface phone --hours 1 --city calgary --demographic 18M --record
python -m tiktok_scraper.Core.supervise --hours 2 --city calgary --demographic 18M --record
python tools/phone_test.py --minutes 10 --record
```

The session folder then also holds:

| File | Contents |
|---|---|
| `recording.mkv` | Everything the phone showed, with sound on Android 11 and newer. About 1.4 GB an hour. Opens in VLC |
| `recording.json` | For each video file: when it started and ended, by this computer's clock, how it ended (`stopped`, `time limit`, `cut off` if scrcpy had to be ended by force, or the fault), scrcpy's exit code and any warnings (for example that sound could not be recorded). Also `problem`, if the recording stopped for good before the session did, and `failed_restarts`. The same details are in `session.json` |

To find a moment from the log in the video, subtract the recording's `started_at` from the
row's `shown_at`: a video shown at 14:05:30 in a recording that started at 14:00:10 is 5 minutes
20 seconds in. If the phone drops off USB for a moment, the recording carries on in
`recording_2.mkv`, with its own start time. If it cannot start again straight away it keeps
trying for about six minutes, waiting longer each time, and then gives up. The collector carries
on either way: a recording that has stopped for good is printed, written to the run log as
`recording_stopped`, and noted in the session's `session_end` line (`recording_problem`).

Ctrl+C in the terminal does not reach scrcpy directly. The collector stops the recording itself
so that the video file is closed properly.

While a session is being recorded, the phone's sound comes out of the recording and not the
phone's speaker.

To record the phone by itself, with someone scrolling by hand and no collector running, run this
from the `src` folder. It records into `src/Output/recordings` for 30 minutes, or until Ctrl+C
if that comes first. Leave `--minutes` off to record until Ctrl+C. With several phones plugged
in, add `--serial` (the last few characters are enough):

```
python -m tiktok_scraper.Core.recorder --minutes 30
```

Recordings show other people's videos, like the frames do. They stay on the collection computer
and are never committed to git.

## Rating a recording by hand

To measure how well the detector finds ads, a person watches a session recording, marks every
ad, and the marks are compared with the detector's log. The rater is a small web page that runs
on this computer only. From the `src` folder:

```
python -m tiktok_scraper.Rater.server
```

Then open `http://127.0.0.1:8765` in a browser. It lists every recording in `src/Output`.

1. Type your initials in the **Rating as** box at the top right. Your ratings are saved under
   that name, so two people can rate the same recording separately. There are no accounts or
   passwords: the page trusts the name typed, so use your own.
2. If the recording's **Detector** column says *not run yet*, click **Run detector** (see
   [below](#running-the-detector-over-a-recording)). It runs in the background, so you can
   start rating straight away.
3. Click **Rate** on the recording and play the video.
4. When an ad comes on, pause, step back to its first moment and press **S** (or the big
   button). At its last moment press **E**. Each ad appears in the list, where you can say
   what marked it as an ad, tick **unsure**, add a note, move its start or end, or delete it.
5. Watch to the end and click **Mark as finished**. Ratings are saved as you go, so you can
   stop and carry on later.
6. Click **Compare with detector**.
7. Open **Statistics** at the top for every recording taken together (see
   [below](#statistics-over-every-recording)).

| Key | Does |
|---|---|
| Space | Play or pause |
| S, E | Ad starts here, ad ends here |
| Left, Right | Back or forward 2 seconds (10 with Shift) |
| `,` and `.` | Back or forward one frame |
| `[` and `]` | Slower or faster (0.5× to 3×) |

The comparison shows the share of rated ads the detector caught, the share of the detector's
flags that were right, each with a 95% range, and two lists: the ads it missed and the videos it
flagged that were not ads. Each has the stored frame and a **Watch** button that plays that
moment. The same figures print in the terminal with:

```
python -m tiktok_scraper.Rater.server --compare <session folder name> --rater <initials>
```

How the comparison is kept fair:

- The detector's answers are not shown anywhere until a rating is marked finished, and the list
  of recordings does not show how many ads another rater found.
- This rests on each rater using their own name. Because there are no accounts, someone who
  types another rater's initials sees that rater's marks and, if that rating is finished, the
  detector's answers. The page cannot prevent this; it is a rule for the raters to keep.
- Only the part of the recording that was played through is compared. Jumping ahead does not
  count as watching. An ad counts when it starts inside what was watched and has an end; a
  logged video counts when its middle is inside what was watched, or when it is one of those
  ads.
- A rating can be reopened after the comparison to correct a slip. If the ads (where they start
  and end, their label, or **unsure**) or how far was watched are then changed, the rating file
  records it and the comparison and statistics say so. Reopening and finishing again with
  nothing changed is not recorded, and neither is editing a note.
- A finished rating cannot be changed until it is reopened, and a save from a page that is out
  of date (the same rating open in two tabs) is refused, not written over the newer one.
- A logged video counts as a rated ad when the two overlap by at least half of the shorter one,
  so a mark that runs a second into the next video does not claim that video. A logged video
  under two marks belongs to the one it shares more with.
- In a recording made with `--record`, the collector's own behaviour gives its answers away: it
  stays about 5 seconds on an ordinary video and about 20 seconds on one it has flagged, so a
  rater can tell which videos were flagged before finishing. Ratings of those recordings are
  not blind to the detector. A recording of hand scrolling, scored by running the detector over
  it afterwards, does not have this problem.

Ratings are saved in the recording's folder as `ratings_<initials>.json`. The first time a
recording is opened, a copy that browsers can play (`recording.mkv.rater.mp4`) is made beside
it.

### Running the detector over a recording

A session recorded with `--record` already has the collector's log to compare with. A recording
of hand scrolling has none, so the detector is run over the recording itself: **Run detector**
on the page, or from the `src` folder:

```
python -m tiktok_scraper.Rater.server --detect recordings/<folder name>
```

It looks at what was on screen about once a second, reads each look with the collector's own
code (same part of the screen, same OCR engine, same label rules), and starts a new video
whenever the account and caption change. It takes roughly a third as long as the recording, and
writes `impressions_from_recording.jsonl` and `frames_from_recording/` beside it. Only one runs
at a time. The page shows how far it has got and how many videos it found, never what it flagged.
A run that is stopped or fails leaves an earlier run's log and frames as they were, and a file
that no picture can be read from fails the run instead of counting as "no ads found".

This lets a real account be scored without the collector ever driving it. But it is not the
collector running live, and its figures should be used to develop the method, not quoted as the
collector's accuracy:

- The collector swipes on after about 5 seconds (`DWELL_SECONDS`), so it never sees a label that
  appears later than that. A recording of someone watching a video for 20 seconds is read for
  the whole 20.
- A new video is recognised only by its text changing. The collector also knows when it swiped.
- The recording is smaller and more compressed than the phone's live picture. Small pictures
  are enlarged before they are read, which is not the same as reading the phone's own picture.
- The collector can fall back on the text the phone itself reports when a picture cannot be
  read. A recording has only the picture.
- A change of video is noticed at the next look, so start and end times can be a second late.

When a session has both logs, the comparison uses the collector's own and offers a button to
switch to the run over the recording.

### Statistics over every recording

The **Statistics** page takes every finished rating together. It has four parts:

- **The detector against the raters.** Ads caught, flags that were right and ordinary videos
  left alone, each with a 95% range, and Cohen's kappa video by video, for each rater and for
  all ratings together. Below that: ads per 100 logged videos (the ads the rater marked, and the
  videos the detector flagged, each divided by the videos in the log), rated ads broken down by
  what marked them, and the detector's flags broken down by the label it read. Where two people rated a recording, it also says how the detector did on
  the videos they agreed about, and whose side it took on the ones they did not.
- **Rater against rater**, for each pair who finished the same recording: the ads both marked
  and the ones only one did, how far apart their start and end marks are, whether they gave the
  same label, their agreement video by video (kappa, and agreement on ads and on ordinary videos
  separately), and Krippendorff's alpha over all raters.
- **Each rater**: recordings rated, time watched, ads marked, how many were unsure, and what
  marked them.
- **Recording by recording**, with a link to each comparison.

The main figures print in the terminal. `--json` gives all of them, including the tables the
terminal leaves out (flags by label, each recording, each rater's labels, the kappa ranges):

```
python -m tiktok_scraper.Rater.server --statistics
python -m tiktok_scraper.Rater.server --statistics --json > statistics.json
```

Things to know when reading them:

- The page only counts recordings that the person looking has finished rating, and says how many
  it left out. Otherwise it would show a rater what the detector, or another rater, found in a
  recording they have yet to rate. Looking at the page is recorded in your ratings the same way
  a comparison is. From the terminal, `--statistics` counts every recording unless `--rater` is
  given, so do not run it without `--rater` if you still have recordings to rate. Printing in
  the terminal (`--compare`, `--statistics`) is not recorded in anyone's ratings.
- A recording whose files cannot be read is left out and named, on the page and in the
  terminal. A recording whose start time had to be guessed (scrcpy did not report it) is
  pointed out, because its ads may be lined up against the log a little out of place.
- The collector's own log and a run over the recording are never added together. The page counts
  one kind and has a switch when both exist; in the terminal, use `--log collector` or
  `--log recording`.
- A recording that two people rated is counted once for each of them in "All ratings".
- Two raters are compared only over the part of a recording both watched.

### Trying the rater out without a real recording

To try the page before there is a real recording to rate, a session collected earlier can be
turned back into one. From the repository folder:

```
python tools/make_test_recording.py <session folder name>
```

It puts the session's videos back in the order they were seen. Each ordinary video is its stored
frame held for five seconds. Each ad is a clip the collector kept, if any are still on this
computer: the collector deletes an ad's clip once it has been uploaded, so a session collected
with uploads on has none, and every ad is then its stored frame too. Clips are handed to the
ads in order, so when only some are left an ad can appear with another ad's clip. The result
goes in `src/Output/rater_test`, which the rater does not list by default, so test ratings never
end up among real ones. Serve it from the `src` folder with:

```
python -m tiktok_scraper.Rater.server --output Output/rater_test --port 8798
```

It is for trying the page, not for measuring anything: the stills do not move and there is no
sound.

## Checking an account is still getting ads

An account can stop being shown ads. Two test accounts went from more than 10 ads per 100 videos
to none within a day, and nothing in one session's output makes that obvious. After each day's
sessions, run this from the repository folder:

```
python tools/ad_rate.py
```

It prints, for each account, the videos, ads and ads per 100 videos for every day, and the same
for the newest 100 or so videos. It prints a warning when an account's rate has fallen below a
third of its best earlier day. Stop collecting on that account and look at it by hand before
running more sessions. `--sessions` lists each session, and `--account a01` shows one account,
by its label or by the name the report prints for it (capitals, spaces and underscores make no
difference).

It ends with exit code 2 when an account's rate has dropped and 0 otherwise, so a script that
runs it after each day can tell. A session whose files cannot be read is named and left out; the
other accounts are still checked.

Sessions started without `--account` are grouped by demographic, city and phone, which is only
right if one account was used on that phone.

## What a session produces

Each run creates one folder in `src/Output`, named with the start time, demographic, city and
the last four characters of the phone's serial number. It contains:

| File | Contents |
|---|---|
| `impressions.jsonl` | One line per video: when it appeared and was left, how long it was on screen, the account and caption that were read, whether it was an ad and which label showed it, the swipe, and how the screen was read |
| `frames/` | One screenshot per video, numbered to match the log |
| `Data Key.csv` | One line per ad that was recorded |
| `session.json` | The account label, the phone model, Android and TikTok versions, the seed the swipes were drawn from, the location, the phone's public network (and the computer's, separately), the settings used, the version of the collector, and when and why the session ended |

Recorded ads are uploaded to the S3 bucket as `<time>_<demographic>_<city>.mp4` and then removed
from the computer. If an upload fails, the recording stays in the session folder.

To read the log in Python:

```python
import pandas
log = pandas.read_json("src/Output/<session folder>/impressions.jsonl", lines=True)
```

## Quick test run

To check everything works without answering questions or uploading anything, run this from the
repository folder (not `src`), with the phone plugged in:

```
python tools/phone_test.py --minutes 3
```

It runs the collector for three minutes, stops it, and prints a summary: how many videos and
ads, any failed swipes, how long each read took, and where the session folder is. Recorded ads
stay in the session folder and are **not** uploaded unless `--upload` is added.
`python tools/phone_test.py --help` lists the other options.

## Settings

All of these go in `src/.env`. Empty means the default.

| Setting | Default | Meaning |
|---|---|---|
| `READS_PER_VIDEO` | `2` | How many times each video is read before it is swiped away. A second read catches an ad label that appeared late or was misread |
| `DWELL_SECONDS` | `5` | The least time each video stays on screen. `0` swipes as soon as the reads are done |
| `OCR_ENGINE` | automatic | The program that reads text from the screenshot. The collector uses the fast one (RapidOCR) when it works on the computer and the slower one (EasyOCR) when it does not. Set `rapidocr` or `easyocr` only to force one |
| `OCR_THREADS` | `4` | Processor threads the fast OCR engine may use. More is not faster: on a 12-core laptop a read took 0.5 s on 4 threads and 1.2 s on all of them |
| `SCREEN_READER` | `ocr` | `ocr` reads a screenshot and asks the phone for its on-screen text only when the screenshot shows nothing. `ui` asks the phone first, which is exact but takes about 5 seconds a read |
| `PHONE_STREAM` | on | The phone's screen is watched as live video, which is much quicker than asking for a screenshot at every read. `0` uses screenshots. Screenshots are also used automatically if the live video cannot start |
| `SWIPE_RANDOM` | on | Each swipe to the next video is drawn afresh: its start point, length, lean and speed all vary within set limits, and the swipe sent is written in the log. `0` sends the same straight swipe every time |
| `UPLOAD_ADS` | on | `0` keeps recorded ads in the session folder and uploads nothing. For test runs |

## Troubleshooting

**`adb` is not recognised.** Close and reopen the terminal after installing it. If it is still
not found, find `adb.exe` (winget puts it under
`%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools...\platform-tools`) and put its
full path in `ADB_PATH` in `src/.env`.

**`adb devices` shows nothing.** Try another USB cable or port; some cables only charge. Check
USB debugging is still on.

**`adb devices` shows `unauthorized`.** Unlock the phone and accept the *Allow USB debugging*
prompt. If no prompt appears, unplug and replug the phone.

**"No phone found" when the collector starts.** The same causes as the two above.

**The phone has no internet.** Connect it to Wi-Fi. If it is connected but still reports no
internet, check its date and time are set automatically, and that the network does not need a
sign-in page. The computer can also share its connection: Settings > Network & internet >
Mobile hotspot.

**No ads appear at all.** Check for a VPN on the phone. A brand new account can
also see no ads for its first hours or days.

**"RapidOCR could not start, so EasyOCR is being used instead".** The collector carries on with
the slower reader. This usually means the environment is not the Python 3.12 one: run
`conda activate tiktok-scraper` and start again.

**"The specified log level of ... was invalid".** Set `LOGGING_LEVEL = "info"` in `src/.env`.
The run is not affected; only the Papertrail messages are.

**"invalid literal for int() with base 10: ''".** `PAPERTRAIL_PORT` is empty. The run is not
affected; no Papertrail messages are sent.

**"An error occurred while processing the ad".** An upload failed, usually because of a wrong
AWS key or bucket name in `src/.env`. The session ends once the video on screen is finished, so
that recordings do not pile up unsent; under the supervisor it is then started again. The
recordings that were not uploaded stay in the session folder.

**`git pull` says there is no tracking information.** Run `git checkout main`, then `git pull origin main`.

**"The phone is locked and could not be opened".** The phone has a PIN, pattern or password.
Set its screen lock to None (Settings > Security > Screen lock); the collector does not, and
should not, get past a passcode.

**The collector keeps printing "Swipe not confirmed".** Something on the phone is blocking the
feed, such as a pop-up. After five failed swipes the collector looks for a button that turns the
pop-up away ("Don't allow", "Not now", "Skip" and the like) and taps it; if there is none it
presses back to refresh the feed. It never taps a button that agrees to something. If it does
not recover, dismiss the pop-up on the phone by hand.

## Other interfaces

**BlueStacks (`mobile`).** Drives TikTok in a BlueStacks emulator window on Windows. It uses the
real mouse, so only one emulator can run per computer and the mouse must be left alone. In
recent tests TikTok did not play video properly in BlueStacks 5 and asked for extra verification
at sign-up, which is why the phone route replaced it.

**Website (`web`).** Drives tiktok.com in Chrome. It does not currently start: the Chrome driver
files it expects are no longer in the repository. The website also shows different ads from the
app.

## For developers

```
pip install -r requirements-dev.txt
python -m pytest
```

The tests need no phone, emulator or OCR engine.

| Path | What it is |
|---|---|
| `src/tiktok_scraper/Core/main.py` | Start-up questions, session folder, threads |
| `src/tiktok_scraper/Core/collector.py` | The collection loop, the same for every device |
| `src/tiktok_scraper/Core/phone.py` | An Android phone over adb |
| `src/tiktok_scraper/Core/recorder.py` | The whole-session recording (scrcpy), for hand coding |
| `src/tiktok_scraper/Core/bluestacks.py` | A BlueStacks window on Windows |
| `src/tiktok_scraper/Core/impression.py` | Ad-label matching, the same-video check and the log writer |
| `src/tiktok_scraper/Rater/` | The hand-rating web page, its local server, the comparison with the detector (`compare.py`) and the statistics over every rating (`pooled.py`) |
| `tools/phone_test.py` | The quick test run |
| `tools/ad_rate.py` | Ads per 100 videos for each account, by day |
| `tools/make_test_recording.py` | Turns a collected session back into a recording, to try the rater on |
| `tools/make_fixtures.py` | Builds test fixtures from the S3 ad videos or from session frames |
| `tools/tune_thresholds.py` | Scores the label and same-video settings on a fixture folder |

Fixtures made from session frames go in `tests/fixtures/local`, which git ignores, because the
frames show other people's videos. Do not commit session folders or frames.

On Windows with WSL, the collector can run in WSL and drive the Windows `adb.exe`: set
`ADB_PATH` to its `/mnt/c/...` path. The same goes for `SCRCPY_PATH` and `scrcpy.exe`.
