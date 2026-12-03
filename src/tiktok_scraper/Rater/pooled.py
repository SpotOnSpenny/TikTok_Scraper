# Python Standard Library Dependencies
import datetime
import itertools
import math
import statistics

# Internal Dependency Imports
from tiktok_scraper.Rater import compare

#######################################################################################
#                                        Notes:                                       #
#######################################################################################
# Every finished rating of every recording, taken together: how the detector did against
# each rater and against all of them, how far the raters agree with each other, and what
# each rater's ratings look like. One recording at a time is compare.py's job.
#
# Three kinds of figure come out of this:
#
#   - the detector against the raters. A recording that two people rated counts once for
#     each of them, so "all ratings" is a count of ratings, not of recordings. The videos
#     that every rater of a recording agreed on are also counted by themselves.
#   - rater against rater, for each pair that finished the same recording: which ads both
#     marked, how far apart their start and end marks are, and their agreement video by
#     video (Cohen's kappa), with Krippendorff's alpha over all raters at once.
#   - each rater by themselves: how much they watched and what they marked.
#
# The collector's own log and a detector run over a recording are never mixed: one or the
# other is chosen and only recordings that have it are counted for the detector.
#
# A rater must not learn what the detector (or another rater) found in a recording they
# have yet to rate. When the figures are made for a viewer, recordings that viewer has not
# finished are left out altogether, and seeing the figures is written into the viewer's own
# ratings the same way seeing a comparison is.

# The name given to rated ads whose rater did not say what marked them
NOT_SAID = "not said"
COUNTS = ["ratings", "watched_seconds", "videos", "rated_ads", "rated_ads_unsure", "caught", "caught_sure", "missed", "rated_ads_with_no_video",
          "detector_flags", "right_flags", "false_flags", "ordinary_videos", "both", "rater_only", "detector_only", "neither", "edited_after_comparison"]


def cohen(both, first_only, second_only, neither):
    # How far two judges agree on a yes/no question, from the four counts of their answers.
    # kappa is agreement beyond what chance would give; its range is the usual large-sample one.
    # The positive and negative agreement say how far they agree on the yeses and on the noes
    # separately, which matters here because ads are rare and kappa alone can mislead.
    total = both + first_only + second_only + neither
    result = {"both": both, "first_only": first_only, "second_only": second_only, "neither": neither, "total": total,
              "agreement": None, "kappa": None, "kappa_range": None,
              "positive_agreement": compare.share(2 * both, 2 * both + first_only + second_only),
              "negative_agreement": compare.share(2 * neither, 2 * neither + first_only + second_only)}
    if total == 0:
        return result
    observed = (both + neither) / total
    first_yes = (both + first_only) / total
    second_yes = (both + second_only) / total
    chance = first_yes * second_yes + (1 - first_yes) * (1 - second_yes)
    result["agreement"] = observed
    # With no yeses at all (or no noes) from either judge, chance agreement is complete and kappa has no value
    if chance < 1:
        kappa = (observed - chance) / (1 - chance)
        spread = 1.96 * math.sqrt(observed * (1 - observed) / total) / (1 - chance)
        result["kappa"] = kappa
        result["kappa_range"] = (max(-1.0, kappa - spread), min(1.0, kappa + spread))
    return result


def krippendorff(units):
    # Krippendorff's alpha for yes/no answers. units: for each video, the answers of everyone who judged
    # it (any number of judges, not the same ones each time). Videos with one answer cannot show agreement
    # and are left out. None when every answer is the same, since there is then nothing to agree about.
    pairs = {(False, False): 0.0, (False, True): 0.0, (True, False): 0.0, (True, True): 0.0}
    used = 0
    for answers in units:
        if len(answers) < 2:
            continue
        used += 1
        for first, second in itertools.permutations(range(len(answers)), 2):
            pairs[(bool(answers[first]), bool(answers[second]))] += 1 / (len(answers) - 1)
    yes = pairs[(True, True)] + pairs[(True, False)]
    no = pairs[(False, False)] + pairs[(False, True)]
    total = yes + no
    alpha = None
    if total > 1 and yes > 0 and no > 0:
        observed = (pairs[(True, False)] + pairs[(False, True)]) / total
        expected = 2 * yes * no / (total * (total - 1))
        alpha = 1 - observed / expected
    return {"videos": used, "alpha": alpha}


def watched_seconds(ratings):
    return sum(details.get("rated_until_s") or 0 for details in ratings.get("parts", {}).values())


def finished_ads(ratings):
    # The ads a rating counts: those with an end, that start inside what the rater watched
    return [ad for ad in ratings.get("ads", [])
            if ad.get("end_s") is not None and ad["start_s"] < (ratings.get("parts", {}).get(ad["part"]) or {}).get("rated_until_s", 0)]


def add_rating(tally, result, videos):
    # Adds one rating's comparison with the detector to a running total
    tally["ratings"] += 1
    for name in ["watched_seconds", "rated_ads", "rated_ads_unsure", "caught", "missed", "rated_ads_with_no_video", "detector_flags", "right_flags", "false_flags", "ordinary_videos"]:
        tally[name] += result[name]
    tally["videos"] += result["videos_compared"]
    tally["caught_sure"] += sum(1 for ad in result["caught_ads"] if not ad["unsure"])
    tally["edited_after_comparison"] += 1 if result["edited_after_comparison"] else 0
    # Video by video: was it one of the rater's ads, and did the detector flag it
    for video in videos:
        rated = video["rated_ad"] is not None
        tally["both" if rated and video["flagged"] else "rater_only" if rated else "detector_only" if video["flagged"] else "neither"] += 1


def finish(tally):
    # The shares that go with a total
    done = dict(tally)
    done["watched_seconds"] = round(tally["watched_seconds"], 1)
    done["sensitivity"] = compare.share(tally["caught"], tally["rated_ads"])
    done["sensitivity_range"] = compare.wilson(tally["caught"], tally["rated_ads"])
    done["sensitivity_sure_only"] = compare.share(tally["caught_sure"], tally["rated_ads"] - tally["rated_ads_unsure"])
    done["precision"] = compare.share(tally["right_flags"], tally["detector_flags"])
    done["precision_range"] = compare.wilson(tally["right_flags"], tally["detector_flags"])
    left_alone = tally["ordinary_videos"] - tally["false_flags"]
    done["specificity"] = compare.share(left_alone, tally["ordinary_videos"])
    done["specificity_range"] = compare.wilson(left_alone, tally["ordinary_videos"])
    done["f1"] = None
    if done["sensitivity"] is not None and done["precision"] is not None and done["sensitivity"] + done["precision"] > 0:
        done["f1"] = 2 * done["sensitivity"] * done["precision"] / (done["sensitivity"] + done["precision"])
    # The rater is the first judge and the detector the second
    done["agreement"] = cohen(tally["both"], tally["rater_only"], tally["detector_only"], tally["neither"])
    # What the study measures in the end: ads per 100 videos, by the rater's count and by the detector's
    done["ads_per_100_rater"] = None if not tally["videos"] else 100 * (tally["both"] + tally["rater_only"]) / tally["videos"]
    done["ads_per_100_detector"] = None if not tally["videos"] else 100 * (tally["both"] + tally["detector_only"]) / tally["videos"]
    return done


def gather(folders, viewer=None, mark_seen=True, now=None):
    # folders: [(recording id, folder path)]. Returns (included, held_back): the recordings with at least
    # one finished rating, each with its finished ratings, and the ids left out because the viewer has not
    # finished rating them. With no viewer, nothing is held back and nothing is written.
    viewer = compare.clean_rater(viewer) if viewer else None
    included, held_back = [], []
    for folder_id, path in folders:
        finished = [entry["rater"] for entry in compare.list_raters(path) if entry["finished"]]
        if not finished:
            continue
        if viewer and viewer not in finished:
            held_back.append(folder_id)
            continue
        if viewer and mark_seen:
            mine = compare.load_ratings(path, viewer)
            if not mine.get("compared_at"):
                mine["compared_at"] = compare.time_text(now or datetime.datetime.now().astimezone())
                compare.write_ratings(path, viewer, mine)
        included.append({"id": folder_id, "path": path, "parts": compare.load_parts(path), "logs": compare.logs_present(path),
                         "ratings": {rater: compare.load_ratings(path, rater) for rater in finished}})
    return included, held_back


def ads_within(ratings, limits):
    # A rating's ads that start inside what both raters of a pair watched, cut off where that ends.
    # limits: {video file: seconds both watched}
    ads = []
    for ad in finished_ads(ratings):
        limit = limits.get(ad["part"], 0)
        if ad["start_s"] < limit:
            ads.append({"part": ad["part"], "start": ad["start_s"], "end": min(ad["end_s"], limit), "label": ad.get("label")})
    return ads


def pair_in_recording(first, second):
    # Two raters' ratings of the same recording, ad by ad. Two marks are the same ad when they overlap
    # by at least half of the shorter one, the rule used between a rater and the log.
    files = set(first.get("parts", {})) & set(second.get("parts", {}))
    limits = {file: min(first["parts"][file].get("rated_until_s") or 0, second["parts"][file].get("rated_until_s") or 0) for file in files}
    first_ads, second_ads = ads_within(first, limits), ads_within(second, limits)
    overlap, candidates = 0.0, []
    for first_number, one in enumerate(first_ads):
        for second_number, other in enumerate(second_ads):
            if one["part"] != other["part"]:
                continue
            shared = max(0.0, min(one["end"], other["end"]) - max(one["start"], other["start"]))
            overlap += shared
            if shared > 0 and shared >= compare.OVERLAP_SHARE * min(one["end"] - one["start"], other["end"] - other["start"]):
                candidates.append((shared, first_number, second_number))
    # Each mark is paired with at most one of the other rater's, the biggest overlaps first
    pairs, used_first, used_second = [], set(), set()
    for shared, first_number, second_number in sorted(candidates, reverse=True):
        if first_number not in used_first and second_number not in used_second:
            used_first.add(first_number)
            used_second.add(second_number)
            pairs.append((first_ads[first_number], second_ads[second_number]))
    return {
        "shared_seconds": sum(limits.values()),
        "matched": len(pairs), "first_only": len(first_ads) - len(pairs), "second_only": len(second_ads) - len(pairs),
        "start_differences": [abs(one["start"] - other["start"]) for one, other in pairs],
        "end_differences": [abs(one["end"] - other["end"]) for one, other in pairs],
        "labels_compared": sum(1 for one, other in pairs if one["label"] and other["label"]),
        "labels_same": sum(1 for one, other in pairs if one["label"] and one["label"] == other["label"]),
        "first_seconds": sum(ad["end"] - ad["start"] for ad in first_ads), "second_seconds": sum(ad["end"] - ad["start"] for ad in second_ads),
        "overlap_seconds": overlap
    }


def median(values):
    return None if not values else round(statistics.median(values), 2)


def pooled(folders, viewer=None, log=None, mark_seen=True, now=None):
    # The figures over every recording in folders ([(recording id, folder path)]). See the notes at the top.
    included, held_back = gather(folders, viewer, mark_seen, now)
    logs = {name: sum(1 for recording in included if recording["logs"][name]) for name in compare.LOG_FILES}
    if log not in compare.LOG_FILES:
        log = "recording" if logs["recording"] and not logs["collector"] else "collector"

    total, by_rater, labels, flag_labels = dict.fromkeys(COUNTS, 0), {}, {}, {}
    raters, pairs, units, by_recording = {}, {}, [], []
    agreed = {"recordings": 0, "videos": 0, "ads": 0, "ads_flagged": 0, "ordinary": 0, "ordinary_flagged": 0}
    disputed = {"videos": 0, "flagged": 0, "by_rater": {}}

    for recording in included:
        row = {"id": recording["id"], "started_at": recording["parts"][0]["started_at"] if recording["parts"] else None,
               "logs": recording["logs"], "videos": None, "detector_flags": None, "ratings": []}
        impressions = compare.load_impressions(recording["path"], log) if recording["logs"][log] else None
        if impressions is not None:
            timed = [entry for entry in impressions if compare.impression_times(entry)]
            row["videos"] = len(timed)
            row["detector_flags"] = sum(1 for entry in timed if entry.get("is_ad"))
        verdicts, flagged = {}, {}
        for rater, ratings in recording["ratings"].items():
            ads = finished_ads(ratings)
            entry = {"rater": rater, "ads": len(ads), "watched_seconds": round(watched_seconds(ratings), 1), "edited_after_comparison": bool(ratings.get("edited_after_comparison"))}
            # The rater by themselves
            person = raters.setdefault(rater, {"rater": rater, "recordings": 0, "watched_seconds": 0.0, "ads": 0, "unsure": 0, "ad_seconds": [], "labels": {}, "edited_after_comparison": 0})
            person["recordings"] += 1
            person["watched_seconds"] += watched_seconds(ratings)
            person["ads"] += len(ads)
            person["unsure"] += sum(1 for ad in ads if ad.get("unsure"))
            person["ad_seconds"] += [ad["end_s"] - ad["start_s"] for ad in ads]
            person["edited_after_comparison"] += 1 if ratings.get("edited_after_comparison") else 0
            for ad in ads:
                person["labels"][ad.get("label") or NOT_SAID] = person["labels"].get(ad.get("label") or NOT_SAID, 0) + 1
            # The detector against this rater
            if impressions is not None:
                result = compare.compare(ratings, impressions, recording["parts"])
                _, videos, _ = compare.match(ratings, impressions, recording["parts"])
                for tally in (total, by_rater.setdefault(rater, dict.fromkeys(COUNTS, 0))):
                    add_rating(tally, result, videos)
                verdicts[rater] = {video["row"]: video["rated_ad"] is not None for video in videos}
                flagged.update({video["row"]: video["flagged"] for video in videos})
                for caught, group in ((True, result["caught_ads"]), (False, result["missed_ads"])):
                    for ad in group:
                        label = labels.setdefault(ad["label"] or NOT_SAID, {"label": ad["label"] or NOT_SAID, "rated": 0, "caught": 0})
                        label["rated"] += 1
                        label["caught"] += 1 if caught else 0
                for video in videos:
                    if video["flagged"]:
                        reason = flag_labels.setdefault(video["matched_label"] or NOT_SAID, {"label": video["matched_label"] or NOT_SAID, "flags": 0, "right": 0})
                        reason["flags"] += 1
                        reason["right"] += 1 if video["rated_ad"] is not None else 0
                entry.update({name: result[name] for name in ["videos_compared", "rated_ads", "caught", "missed", "false_flags"]})
            row["ratings"].append(entry)

        # Rater against rater, for every pair that finished this recording
        for first, second in itertools.combinations(sorted(recording["ratings"]), 2):
            pair = pairs.setdefault((first, second), {"first": first, "second": second, "recordings": 0, "shared_seconds": 0.0, "matched": 0, "first_only": 0, "second_only": 0,
                                                      "start_differences": [], "end_differences": [], "labels_compared": 0, "labels_same": 0,
                                                      "first_seconds": 0.0, "second_seconds": 0.0, "overlap_seconds": 0.0, "videos": [0, 0, 0, 0]})
            pair["recordings"] += 1
            for name, value in pair_in_recording(recording["ratings"][first], recording["ratings"][second]).items():
                pair[name] += value
            if first in verdicts and second in verdicts:
                for video in set(verdicts[first]) & set(verdicts[second]):
                    one, other = verdicts[first][video], verdicts[second][video]
                    pair["videos"][0 if one and other else 1 if one else 2 if other else 3] += 1

        # The videos that more than one rater judged: where they all agree, and where they do not
        if len(verdicts) >= 2:
            agreed["recordings"] += 1
            for video, is_flagged in flagged.items():
                votes = {rater: answers[video] for rater, answers in verdicts.items() if video in answers}
                if len(votes) < 2:
                    continue
                units.append(list(votes.values()))
                if all(votes.values()) or not any(votes.values()):
                    agreed["videos"] += 1
                    kind = "ads" if all(votes.values()) else "ordinary"
                    agreed[kind] += 1
                    agreed[kind + "_flagged"] += 1 if is_flagged else 0
                else:
                    disputed["videos"] += 1
                    disputed["flagged"] += 1 if is_flagged else 0
                    for rater, vote in votes.items():
                        side = disputed["by_rater"].setdefault(rater, {"rater": rater, "videos": 0, "detector_agreed": 0})
                        side["videos"] += 1
                        side["detector_agreed"] += 1 if vote == is_flagged else 0
        by_recording.append(row)

    agreed["sensitivity"] = compare.share(agreed["ads_flagged"], agreed["ads"])
    agreed["sensitivity_range"] = compare.wilson(agreed["ads_flagged"], agreed["ads"])
    agreed["specificity"] = compare.share(agreed["ordinary"] - agreed["ordinary_flagged"], agreed["ordinary"])
    agreed["specificity_range"] = compare.wilson(agreed["ordinary"] - agreed["ordinary_flagged"], agreed["ordinary"])
    for label in labels.values():
        label["sensitivity"] = compare.share(label["caught"], label["rated"])
        label["sensitivity_range"] = compare.wilson(label["caught"], label["rated"])
    for reason in flag_labels.values():
        reason["precision"] = compare.share(reason["right"], reason["flags"])
        reason["precision_range"] = compare.wilson(reason["right"], reason["flags"])

    people = []
    for person in sorted(raters.values(), key=lambda person: person["rater"]):
        lengths = person.pop("ad_seconds")
        person["watched_seconds"] = round(person["watched_seconds"], 1)
        person["ads_per_hour"] = None if not person["watched_seconds"] else 3600 * person["ads"] / person["watched_seconds"]
        person["unsure_share"] = compare.share(person["unsure"], person["ads"])
        person["median_ad_seconds"] = median(lengths)
        people.append(person)

    between = []
    for pair in sorted(pairs.values(), key=lambda pair: (pair["first"], pair["second"])):
        union = pair["first_seconds"] + pair["second_seconds"] - pair["overlap_seconds"]
        marks = pair["matched"] * 2 + pair["first_only"] + pair["second_only"]
        between.append({
            "first": pair["first"], "second": pair["second"], "recordings": pair["recordings"], "shared_seconds": round(pair["shared_seconds"], 1),
            "matched": pair["matched"], "first_only": pair["first_only"], "second_only": pair["second_only"],
            # Of all the marks the two made, the share that the other also made
            "ad_agreement": compare.share(2 * pair["matched"], marks),
            "median_start_difference_s": median(pair["start_differences"]), "median_end_difference_s": median(pair["end_differences"]),
            "labels_compared": pair["labels_compared"], "labels_same": pair["labels_same"], "label_agreement": compare.share(pair["labels_same"], pair["labels_compared"]),
            "first_seconds": round(pair["first_seconds"], 1), "second_seconds": round(pair["second_seconds"], 1), "overlap_seconds": round(pair["overlap_seconds"], 1),
            # Of the time either called an ad, the share both did
            "time_overlap": compare.share(pair["overlap_seconds"], union) if union > 0 else None,
            "videos": cohen(*pair["videos"])
        })

    return {
        "viewer": compare.clean_rater(viewer) if viewer else None,
        "log": log,
        # How many of the counted recordings have each kind of log
        "logs": logs,
        "recordings": len(included),
        "ratings": sum(len(recording["ratings"]) for recording in included),
        "held_back": held_back,
        "overlap_share": compare.OVERLAP_SHARE,
        "detector": {
            "all": finish(total),
            "by_rater": [dict(finish(by_rater[rater]), rater=rater) for rater in sorted(by_rater)],
            "by_label": sorted(labels.values(), key=lambda label: -label["rated"]),
            "flags_by_label": sorted(flag_labels.values(), key=lambda reason: -reason["flags"]),
            "agreed": agreed,
            "disputed": dict(disputed, by_rater=sorted(disputed["by_rater"].values(), key=lambda side: side["rater"]))
        },
        "raters": people,
        "pairs": between,
        "alpha": krippendorff(units),
        "by_recording": by_recording
    }


def number(value, places=2):
    return "n/a" if value is None else f"{value:.{places}f}"


def report(result):
    # The figures as text, for the terminal
    source = {"collector": "the collector's own log", "recording": "the detector run over the recordings"}[result["log"]]
    everything = result["detector"]["all"]
    lines = [f"{result['recordings']} recording(s) with a finished rating, {result['ratings']} rating(s) in all. Detector figures are against {source} ({result['logs'][result['log']]} recording(s) have it)."]
    if result["held_back"]:
        lines.append(f"Left out because {result['viewer']} has not finished rating them: {', '.join(result['held_back'])}")
    lines.append("")
    lines.append("The detector against the raters")
    for name, row in [("all ratings", everything)] + [(row["rater"], row) for row in result["detector"]["by_rater"]]:
        lines.append(f"  {name}: {row['ratings']} rating(s), {row['videos']} videos, {row['rated_ads']} rated ads")
        lines.append(f"    caught {row['caught']}, missed {row['missed']}  = {compare.percent(row['sensitivity'], row['sensitivity_range'])} of ads caught")
        lines.append(f"    flagged {row['detector_flags']}, of them false {row['false_flags']}  = {compare.percent(row['precision'], row['precision_range'])} of flags right")
        lines.append(f"    ordinary videos left alone: {compare.percent(row['specificity'], row['specificity_range'])} of {row['ordinary_videos']}")
        lines.append(f"    kappa with the rater, video by video: {number(row['agreement']['kappa'])}; ads per 100 videos: rater {number(row['ads_per_100_rater'], 1)}, detector {number(row['ads_per_100_detector'], 1)}")
    agreed = result["detector"]["agreed"]
    if agreed["videos"]:
        lines.append(f"  On the {agreed['videos']} videos every rater agreed about: {agreed['ads_flagged']} of {agreed['ads']} ads flagged, {agreed['ordinary_flagged']} of {agreed['ordinary']} ordinary videos flagged")
    disputed = result["detector"]["disputed"]
    if disputed["videos"]:
        sides = "; ".join(f"with {side['rater']} on {side['detector_agreed']} of {side['videos']}" for side in disputed["by_rater"])
        lines.append(f"  On the {disputed['videos']} videos the raters disagreed about, the detector flagged {disputed['flagged']} ({sides})")
    if result["detector"]["by_label"]:
        lines.append("  Rated ads by what marked them:")
        for label in result["detector"]["by_label"]:
            lines.append(f"    {label['label']}: {label['caught']} of {label['rated']} caught")
    lines.append("")
    lines.append("Rater against rater")
    if not result["pairs"]:
        lines.append("  No recording has been finished by two raters yet.")
    for pair in result["pairs"]:
        videos = pair["videos"]
        lines.append(f"  {pair['first']} and {pair['second']}: {pair['recordings']} recording(s), {compare.clock(pair['shared_seconds'])} both watched")
        lines.append(f"    ads both marked {pair['matched']}, only {pair['first']} {pair['first_only']}, only {pair['second']} {pair['second_only']}  = {compare.percent(pair['ad_agreement'])} agreement on ads")
        lines.append(f"    video by video ({videos['total']} videos): kappa {number(videos['kappa'])}, agreement on ads {compare.percent(videos['positive_agreement'])}, on ordinary videos {compare.percent(videos['negative_agreement'])}")
        lines.append(f"    marks differ by a median of {number(pair['median_start_difference_s'], 1)} s at the start and {number(pair['median_end_difference_s'], 1)} s at the end; same label on {pair['labels_same']} of {pair['labels_compared']}")
    if result["alpha"]["videos"]:
        lines.append(f"  Krippendorff's alpha over {result['alpha']['videos']} videos: {number(result['alpha']['alpha'])}")
    lines.append("")
    lines.append("Each rater")
    for person in result["raters"]:
        lines.append(f"  {person['rater']}: {person['recordings']} recording(s), {compare.clock(person['watched_seconds'])} watched, {person['ads']} ads ({person['unsure']} unsure), "
                     f"{number(person['ads_per_hour'], 1)} an hour, median length {number(person['median_ad_seconds'], 1)} s"
                     + (f", {person['edited_after_comparison']} rating(s) changed after seeing the answers" if person["edited_after_comparison"] else ""))
    return "\n".join(lines)


# Test code below
if __name__ == '__main__':
    pass # Replace this with function calls or test code
