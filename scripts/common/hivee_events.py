#!/usr/bin/env python3
"""Tournaments run on Hivee (https://hivee.jp) → the same event files as start.gg events.

Hivee lists, for a partner key, the public Ultimate events whose organiser left "provide the results to SPSP" on
(GET /api/v1/events; docs: https://hivee.jp/api/v1/docs.md). A Hivee event holds programs (a pool stage, a final bracket,
a B bracket, ...). This script turns the provided programs into

  a main event    data/startgg/<Region>/events/YYYY/MM/DD/<event>/<program>/{attr,standings,seeds,matches}.json
                  one per final bracket. Programs that feed it (pools) become earlier phases of the same event, and the
                  standings are Hivee's combined ones. The organiser does not provide a rating battle (matchmaking), so its
                  sets are not here; its players are still in the combined standings
  a class bracket <main event>/class_phases/<letter>_virtual/, the shape challonge_classes.py writes. Either the lower
                  bracket of a main event above, or a bracket whose entrants were taken from a start.gg event
                  (startgg_event_slug), which goes under that start.gg event

Players are tied to start.gg by the id they linked on Hivee through start.gg's OAuth (startgg_user_id). Everyone else is
written the way an entrant without a start.gg account is (user_id null) and without a name: this repository is public and
keeps its history, so names of people who did not link an account stay on Hivee. An event with fewer than MIN_LINKED linked
players in its standings is left out (the ranking build could not use it).

Ids: Hivee ids are uuids, the files need integers. hivee.jsonl (next to tournaments.jsonl) gives every ingested program an
id once and for all, counting up from ID_BASE (far above start.gg's, small enough for the id shards and the virtual class
ids). An id is never reused, also after the organiser withdrew the event.

Every run re-reads the events of the last --days days and writes only what changed, so corrections made on Hivee are picked
up and a run with no news touches no file. A scheduled run never goes back before FIRST_DAY, whatever --days says. To take
older events (or to re-read more than --days), run it once by hand with --since YYYY-MM-DD (JST): the window then starts on
that day, also before FIRST_DAY. What is no longer provided within the window (switched off, made private, deleted,
cancelled) is removed again when it is still missing MISSING_GRACE after the first run that missed it (an event reopened on
Hivee is kept), but never many at once: when the listing comes back empty, or MAX_WITHDRAW or more events would go in one
run, nothing is removed and the run warns (a run by hand with --allow-withdraw removes them). Only directories this script
still owns are removed (Store.owns): what start.gg or Challonge wrote there since stays.

--quick is the light run of the download workflow (every 15 minutes, as download.py --quick): only events that ended in the
last QUICK_HOURS hours and of which nothing is written yet. It reads nothing else and removes nothing; the regular run does the rest.

  HIVEE_PARTNER_KEY=... STARTGG_TOKEN=... python -m scripts.common.hivee_events --region Japan [--days 14 | --since 2026-11-01 | --quick] [--dry-run]

Without HIVEE_PARTNER_KEY the script does nothing. STARTGG_TOKEN is used to look up players who are not in users.jsonl yet
and the start.gg event behind startgg_event_slug. Run from the repository root.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.common import _cli, clock, jsonl_table, tournament_images, utils  # noqa: E402
from scripts.common.challonge_classes import (  # noqa: E402
    CLASS_MATCHES_FILE, event_paths, main_event_uids, startgg_class_progress, virtual_attr)
from scripts.common.queries import get_event_id_by_slug_query, get_user_with_player_query  # noqa: E402
from scripts.common.redownload_matches_v2 import build_matches_v2  # noqa: E402

API_URL = "https://hivee.jp/api/v1"
HIVEE_URL = "https://hivee.jp/"     # event pages: the only links written
CONTENT = "smash_sp"              # the content the partner key is for
SOURCE = "hivee"
SOURCE_FILE = "hivee.json"        # in a class directory: which Hivee program it came from (as challonge.json)
REGISTRY_FILE = "hivee.jsonl"
ID_BASE = 100_000_000
# The scheduled runs take events from this day on (JST), the day the ingestion begins. Older ones only with --since
JST = dt.timezone(dt.timedelta(hours=9))
FIRST_DAY = dt.datetime(2026, 12, 9, tzinfo=dt.timezone(dt.timedelta(hours=9)))
MAX_WITHDRAW = 3                  # this many events disappearing in one run is held as a likely outage
MISSING_GRACE = 2 * 3600          # removed only when still missing this long after the first run that missed it
PARENT_DAYS = 2                   # a start.gg event a class goes under starts within this many days of the Hivee event
CLOSE_AFTER_HOURS = 6             # a bracket not finished this long after its event ended is taken as it stands (as Challonge)
WAIT_WARN_HOURS = 6               # a bracket still waiting this long after its event ended is reported as a warning
MANUAL_PARENTS = "manual/hivee_parents.json"   # {hivee program or event id: start.gg event id}, set by hand
MIN_SLUG_OVERLAP = 0.5            # the same for a class whose start.gg event is set on Hivee (a wrong or old slug)
MIN_PARENT_OVERLAP = 0.8          # a class found by name: of its linked players, the share who entered that start.gg event
QUICK_HOURS = 24                  # --quick: events that ended within this many hours
MIN_LINKED = 2                    # the ranking build skips events with fewer players
TIMEOUT = 60
MAX_TRIES = 4
PAGE = 100
# Hivee is a service for Japan: an event whose country could not be told from its venue is in Japan
DEFAULT_COUNTRY = "JP"

BRACKET_TYPE = {"single_elim": "SINGLE_ELIMINATION", "double_elim": "DOUBLE_ELIMINATION",
                "round_robin": "ROUND_ROBIN", "swiss": "SWISS"}
_BRACKET_ORDER = {"main": 0, "winners": 0, "losers": 1, "third_place": 2, "grand_final": 3}
# "Bトーナメント" / "Bトナメ" / "トーナメントB": how organisers name a lower bracket on Hivee (the region module knows "Bクラス")
_LETTER_RE = re.compile(r"(?<![A-Za-z])([B-J])\s*(?:トーナメント|トナメ|ブラケット|tournament|bracket)"
                        r"|(?:トーナメント|トナメ|ブラケット|tournament|bracket)\s*([B-J])(?![A-Za-z0-9\-])", re.IGNORECASE)
_FULLWIDTH = str.maketrans("ＢＣＤＥＦＧＨＩＪ", "BCDEFGHIJ")
# "Bクラス" / "B class" (not "High Class" or "World Class": the letter must stand on its own)
_CLASS_RE = re.compile(r"(?<![A-Za-z])([B-J])\s*クラス|(?<![A-Za-z])([B-J])[\s_\-]*class(?![A-Za-z])", re.IGNORECASE)


# ── pure parts (tested without the network) ──

@dataclass
class Unit:
    """One event to write: a main event, or a class bracket under a main event / a start.gg event."""
    program: dict
    phases: list[dict]                       # provided programs in playing order, ending with `program`
    letter: str | None = None                # class letter; None = a main event
    parent_program_id: str | None = None     # class: the main event of the same Hivee event
    startgg_slug: str | None = None          # class: the start.gg event its entrants came from
    by_name: bool = False                    # class: of a start.gg event found by the date and name (match_parent)


@dataclass
class Plan:
    units: list[Unit] = field(default_factory=list)
    skipped: list[tuple[dict, str]] = field(default_factory=list)


def title_letter(title: str | None) -> str | None:
    """Class letter in a program or event title, or None."""
    t = (title or "").translate(_FULLWIDTH)
    m = _CLASS_RE.search(t) or _LETTER_RE.search(t)
    return (m.group(1) or m.group(2)).upper() if m else None


def plan_units(programs: list[dict], provided: set[str], standings: dict[str, dict], class_letters,
               event_title: str | None = None) -> Plan:
    """Which provided programs become which events. programs: GET /events/{id} programs; standings: by program id.
    event_title: a Hivee event named as a class ("GGSMASH93 Bクラス") holds the class of a tournament run elsewhere."""
    plan = Plan()
    event_letter = title_letter(event_title)
    by_id = {p["id"]: p for p in programs}
    provided = {pid for pid in provided if pid in standings and by_id.get(pid, {}).get("format") in BRACKET_TYPE}
    # a program whose result is already part of a later one's combined standings is a phase of that one
    absorbed = {ph["program_id"] for pid in provided if standings[pid].get("combined")
                for ph in standings[pid]["phases"] if ph["program_id"] != pid}

    def phases_of(p):
        if standings[p["id"]].get("combined"):
            ids = [ph["program_id"] for ph in standings[p["id"]]["phases"]]
        else:       # standings of this program alone: the stages before it still are its earlier phases
            ids, q = [p["id"]], p
            while q.get("feeder") and q["feeder"]["rank_from"] == 1 and q["feeder"]["program_id"] in by_id \
                    and q["feeder"]["program_id"] not in ids:
                q = by_id[q["feeder"]["program_id"]]
                ids.insert(0, q["id"])
        return [by_id[i] for i in ids if i in provided]

    # a stage whose top players went on to another program (pools → final) is never a tournament of its own
    stages = {p["feeder"]["program_id"]: p for p in programs if p.get("feeder") and p["feeder"]["rank_from"] == 1}
    mains, lowers = [], []
    for p in programs:
        if p["id"] not in provided or p["id"] in absorbed:
            continue
        if p["id"] in stages and not p.get("startgg_event_slug"):
            nxt = stages[p["id"]]
            if nxt["id"] not in provided:
                plan.skipped.append((p, f"a stage before {one_line(nxt.get('title'))!r}, which is not provided"))
            continue        # (else a phase of that one)
        letter = title_letter(p.get("title"))
        if p.get("startgg_event_slug"):
            if letter:
                plan.units.append(Unit(p, [p], letter, startgg_slug=p["startgg_event_slug"]))
            else:
                plan.skipped.append((p, "entrants from start.gg but no class letter in the title"))
        elif (p.get("feeder") and p["feeder"]["rank_from"] > 1) or letter:
            lowers.append((p, letter))
        else:
            mains.append(Unit(p, phases_of(p)))
    if event_letter and mains and not lowers and not plan.units:
        # nothing in the event is a class of these brackets, yet the event is named as a class ("GGSMASH93 Bクラス"): the
        # class of a start.gg tournament whose organiser did not set startgg_event_slug. Never a tournament of its own
        if len(mains) == 1 and event_letter in class_letters:
            plan.units.append(Unit(mains[0].program, [mains[0].program], event_letter, by_name=True))
        else:
            plan.skipped += [(u.program, f"the event is named as class {event_letter} but has no startgg_event_slug")
                             for u in mains]
        mains = []
    # a class goes after the main event it belongs to
    plan.units = mains + plan.units

    taken: set[tuple[str, str]] = set()
    lowers.sort(key=lambda x: (x[1] is None, (x[0].get("feeder") or {}).get("rank_from") or 0))
    for p, letter in lowers:
        feeder = (p.get("feeder") or {}).get("program_id")
        if feeder:
            # drawn from the stage the main bracket was drawn from, or (named as a class) from the main bracket itself.
            # Anything else fed by a lower rank, such as a separate third-place match, is not a class
            parents = [u for u in mains if (u.program.get("feeder") or {}).get("program_id") == feeder
                       or (letter and u.program["id"] == feeder)]
        else:
            parents = mains
        if not feeder and not mains and (letter or event_letter) in class_letters:
            # a class on its own ("上野スマコミ#611（Bクラス）" / "Bクラストーナメント"): of a start.gg tournament, as above
            letter = letter or event_letter
            if ("", letter) not in taken:
                taken.add(("", letter))
                plan.units.append(Unit(p, [p], letter, by_name=True))
                continue
        if len(parents) != 1:
            plan.skipped.append((p, "a lower bracket without one main bracket to go under"))
            continue
        parent = parents[0].program["id"]
        if letter is None:
            letter = next((c for c in class_letters if (parent, c) not in taken), None)
        if letter not in class_letters or (parent, letter) in taken:
            plan.skipped.append((p, f"class letter {letter!r} is not available"))
            continue
        taken.add((parent, letter))
        plan.units.append(Unit(p, [p], letter, parent_program_id=parent))
    return plan


_CLASS_WORDS_RE = re.compile(r"[(\[（【]?\s*(?<![A-Za-z])[B-J]\s*(?:クラス|トーナメント|トナメ|ブラケット|class|tournament|bracket)"
                             r"\s*[)\]）】]?", re.IGNORECASE)


def _name_key(name: str) -> tuple[str, set[str]]:
    """(letters, numbers) of a tournament name: letters lowercased without spaces and signs, numbers as digit runs."""
    t = unicodedata.normalize("NFKC", name or "")
    t = _CLASS_WORDS_RE.sub(" ", t).lower()
    return "".join(ch for ch in t if ch.isalpha()), set(re.findall(r"\d+(?:\.\d+)?", t))     # "#611.5" is one number


def match_parent(title: str, days: list[str], tournaments: dict) -> tuple[str | None, str]:
    """The start.gg event a class run on Hivee belongs to, found by the days (YYYY/MM/DD directories: the day it started and
    the days around it, as start.gg's start time can differ) and the name: every number in the
    Hivee title ("GGSMASH93 Bクラス" → 93) is in the tournament name and its letters ("ggsmash") are part of the name's
    ("Shibuya G.G.Smash Weekly 93" → "shibuyaggsmashweekly"). One tournament must match, and in it one event (the only
    one, or the only singles one). Returns (event path or None, why)."""
    letters, numbers = _name_key(title)
    if len(letters) < 3 or not numbers:
        return None, "the name is too short to match"
    hits = []
    for t in tournaments.values():
        evs = [e for e in t.get("events") or [] if any(f"/events/{d}/" in e["path"] for d in days)]
        if not evs:
            continue
        tl, tn = _name_key(t.get("name", ""))
        if numbers <= tn and letters in tl:
            hits.append(evs)
    if len(hits) != 1:
        return None, f"{len(hits)} start.gg tournaments of that day match the name"
    # the singles event: never one named as doubles / teams, and of several the one named singles
    evs = [e for e in hits[0] if not _NOT_SINGLES_RE.search(e.get("event_name") or "")]
    if len(evs) > 1:
        evs = [e for e in evs if re.search(r"singles|シングル|1\s*on\s*1", e.get("event_name") or "", re.IGNORECASE)]
    if len(evs) != 1:
        return None, "the matching start.gg tournament has no single singles event"
    return evs[0]["path"], "matched by name"


_NOT_SINGLES_RE = re.compile(r"2\s*on\s*2|2\s*v\s*2|3\s*on\s*3|doubles|ダブルス|チーム|team|crew|クルー|タッグ", re.IGNORECASE)


def to_unix(value: str | None) -> int | None:
    return int(dt.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()) if value else None


def round_info(match: dict, last: dict[str, int]) -> tuple[int, str]:
    """(round, fullRoundText) the way start.gg numbers and names them. last: the highest round of each bracket side.
    start.gg: winners 1.., the grand final and its reset one above the winners final, losers negative with the losers final
    the largest; single elimination 1.., the third-place match one above the final."""
    side, r = match["bracket"], match["round"]

    def named(prefix):
        tail = {0: "Final", 1: "Semi-Final", 2: "Quarter-Final"}.get(last[side] - r)
        return f"{prefix}{tail}" if tail else f"{prefix}Round {r}"

    if side == "winners":
        return r, named("Winners ")
    if side == "losers":
        return -r, named("Losers ")
    if side == "grand_final":
        return last.get("winners", 0) + 1, "Grand Final" if r == 1 else "Grand Final Reset"
    if side == "third_place":
        return last.get("main", 0) + 1, "3rd Place Tiebreak"
    return r, named("")


INVALID_SCORE_IDS: set[int] = set()      # set ids written as a DQ for an invalid score (marked on the rows by mark_invalid)


def mark_invalid(rows: list[dict]) -> list[dict]:
    """Rows of sets with an invalid score get invalid_score: true (they are DQs already: dq true, loser score -1)."""
    return [{**r, "invalid_score": True} if r.get("match_id") in INVALID_SCORE_IDS else r for r in rows]


def set_nodes(unit: Unit, id_base: int, matches: list[dict], entrants: list[dict], links: dict[str, int],
              phase_name: str | None = None) -> list[tuple[dict, dict, dict]]:
    """Finished sets in the shape of start.gg set nodes, for build_matches_v2. id_base: the event id of the unit.
    Set ids are positions in the bracket, so they stay the same when an event is read again."""
    out, n = [], 0
    for order, program in enumerate(unit.phases, 1):
        pid = program["id"]
        ms = sorted((m for m in matches if m["program_id"] == pid),
                    key=lambda m: (m["pool"], _BRACKET_ORDER.get(m["bracket"], 9), m["round"], m["match_number"]))
        last: dict[str, int] = {}
        for m in ms:
            last[m["bracket"]] = max(last.get(m["bracket"], 0), m["round"])
        elimination = program["format"] in ("single_elim", "double_elim")
        needed = wins_needed(ms)
        phase = {"id": id_base * 100 + order, "name": phase_name or program["title"], "phaseOrder": order,
                 "numSeeds": sum(1 for e in entrants if any(q["program_id"] == pid for q in e["programs"])),
                 "bracketType": BRACKET_TYPE[program["format"]]}
        for m in ms:
            n += 1
            ids = [s["participant_id"] for s in m["slots"]]
            if m["state"] != "completed" or None in ids or m["winner_id"] not in ids or m["dq"]["both"]:
                continue      # not played, a bye, a draw or a double DQ: nobody won
            if elimination:
                round_n, text = round_info(m, last)
            else:
                round_n, text = m["round"], f"Round {m['round']}"
            dq = m["dq"]["participant_id"]
            invalid = dq is None and score_dq(m, needed) is not None
            if invalid:
                dq = score_dq(m, needed)       # an invalid score: written as a DQ, with invalid_score: true
            slots = []
            for s in m["slots"]:
                p = s["participant_id"]
                score = s["score"] if dq is None else (-1 if p == dq else 0)      # start.gg marks a DQ by score -1
                slots.append({"entrant": {"id": p, "participants": [{"user": {"id": links[p]}}] if p in links else []},
                              "standing": {"stats": {"score": {"value": score}}}})
            if invalid:
                INVALID_SCORE_IDS.add(id_base * 10000 + n)
            node = {"id": id_base * 10000 + n, "round": round_n, "fullRoundText": text, "winnerId": m["winner_id"],
                    "state": 3, "startedAt": to_unix(m["started_at"]), "completedAt": to_unix(m["ended_at"]), "slots": slots}
            out.append((node, phase, {"id": phase["id"] * 1000 + m["pool"], "displayIdentifier": str(m["pool"])}))
    return out


MAX_GAME_WINS = 5      # a set's winner wins at most this many games (first to 5); more is not a played score


def _winner_score(m: dict):
    return next((s.get("score") for s in m["slots"] if s["participant_id"] == m["winner_id"]), None)


def _played_score(m: dict) -> bool:
    vals = [s.get("score") for s in m["slots"] if s.get("score") is not None]
    return bool(vals) and min(vals) >= 0 and max(vals) <= MAX_GAME_WINS


def wins_needed(ms: list[dict]) -> dict[tuple, int]:
    """(bracket, round) → the most games a winner took in that round's played sets."""
    out: dict[tuple, int] = {}
    for m in ms:
        if m["state"] == "completed" and not m["dq"]["participant_id"] and not m["dq"]["both"] and _played_score(m):
            w = _winner_score(m)
            if w is not None:
                k = (m["bracket"], m["round"])
                out[k] = max(out.get(k, 0), w)
    return out


def score_dq(m: dict, needed: dict[tuple, int] | None = None) -> str | None:
    """The loser of a set with an invalid score, taken as a DQ (2026-12-22 user decision): before Hivee had DQs,
    organisers entered a no-show as a negative score, a huge margin, or a one-game win (1-0) in a round where another set
    was played to 2 or more (only a win of one game counts as short: a 2-0 next to a 3-2 may be a typo of either).
    None when the score looks played; a set without scores (a win entered alone) is played."""
    scores = {s["participant_id"]: s.get("score") for s in m["slots"]}
    loser = next((p for p in scores if p != m["winner_id"]), None)
    vals = [v for v in scores.values() if v is not None]
    if not vals:
        return None
    if not _played_score(m):
        return loser
    w = _winner_score(m)
    need = (needed or {}).get((m["bracket"], m["round"]))
    if w == 1 and need is not None and need >= 2:
        return loser
    return None


def placed_rows(standings: dict) -> list[dict]:
    """Standings rows with a placement (a disqualified entrant has one too, with disqualified: true, as on start.gg)."""
    return [r for r in standings["rows"] if r["placement"] is not None]


def standings_from(rows: list[dict], links: dict[str, int]) -> list[dict]:
    out = [{"placement": r["placement"], "user_id": links.get(r["participant_id"])} for r in rows]
    return sorted(out, key=lambda r: (r["placement"], r["user_id"] is None, r["user_id"] or 0))


def seeds_from(unit: Unit, entrants: list[dict], links: dict[str, int]) -> list[dict]:
    """Seeds of the first phase that has any."""
    for program in unit.phases:
        rows = [{"seed_num": q["seed"], "user_id": links.get(e["id"])} for e in entrants for q in e["programs"]
                if q["program_id"] == program["id"] and q["seed"] is not None]
        if rows:
            return sorted(rows, key=lambda r: (r["seed_num"], r["user_id"] is None, r["user_id"] or 0))
    return []


def main_attr(event: dict, unit: Unit, event_id: int, region: str, num_entrants: int) -> dict:
    """attr.json of a main event. The venue is kept to its name and prefecture (no street address)."""
    start = to_unix(event["starts_at"])
    return {
        "event_id": event_id,
        "tournament_name": one_line(event["title"]),
        "event_name": one_line(unit.program["title"]),
        "region": region,
        "place": {"country_code": (event.get("country") or DEFAULT_COUNTRY).upper(), "city": event.get("prefecture_name"),
                  "lat": None, "lng": None, "venue_name": one_line(event.get("venue")) or None, "timezone": "Asia/Tokyo", "postal_code": None,
                  "venue_address": None, "maps_place_id": None},
        "num_entrants": num_entrants,
        "offline": True,
        "url": event["url"],                 # absolute (start.gg events have the path on www.start.gg)
        "status": "completed",
        "timestamp": start,
        "end_timestamp": max(start, to_unix(event.get("ends_at")) or start),
        "source": SOURCE,
        # the organiser's own "open / restricted"; derive.py turns true into names.restricted_ename
        "restricted": {"restricted": True, "open": False}.get(event.get("eligibility")),
        "version": utils.JSON_VERSION,
    }


def one_line(text: str | None) -> str:
    """Titles are free text typed by organisers: no control characters or line breaks (files, and the Actions log)."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", text or "")).strip()


def safe_name(text: str | None) -> str:
    """One path component from a title, valid on every filesystem and never '.', '..' or empty."""
    name = re.sub(r'[/\\:*?"<>|]', "-", one_line(text)).replace(" ", "_")
    while len(name.encode("utf-8")) > 180:
        name = name[:-1]
    return re.sub(r"^\.|\.$", "_", name) or "_"


# ── I/O ──

class HiveeApi:
    def __init__(self, url: str, key: str):
        self.url = url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}", "Accept": "application/json",
                        "User-Agent": "spsp-ranking (https://spsp.games)"}

    def get(self, path: str, **params) -> dict:
        for attempt in range(1, MAX_TRIES + 1):
            try:
                # the key must not follow a redirect to somewhere else
                r = requests.get(self.url + path, params=params, headers=self.headers, timeout=TIMEOUT, allow_redirects=False)
            except (requests.ConnectionError, requests.Timeout):
                if attempt == MAX_TRIES:
                    raise
                time.sleep(5 * attempt)
                continue
            if (r.status_code == 429 or r.status_code >= 500) and attempt < MAX_TRIES:
                wait = r.headers.get("Retry-After", "")
                time.sleep(min(int(wait), 120) + 1 if wait.isdigit() else 5 * attempt)
                continue
            r.raise_for_status()
            if r.status_code != 200:
                raise requests.HTTPError(f"unexpected status {r.status_code}", response=r)
            return r.json()
        raise AssertionError("unreachable")

    def events(self, starts_after: str) -> list[dict]:
        out, cursor = {}, None
        while True:
            page = self.get("/events", limit=PAGE, starts_after=starts_after, **({"cursor": cursor} if cursor else {}))
            if page.get("content") != CONTENT:       # a key for something else: its list says nothing about our events
                raise RuntimeError("the partner key is not for " + CONTENT)
            out.update({e["id"]: e for e in page["data"]})       # a page can repeat an event added meanwhile
            cursor = page.get("next_cursor")
            if not cursor:
                return sorted(out.values(), key=lambda e: (e["starts_at"] or "", e["id"]))


class Store:
    """The region's index files and event directories. Nothing is written with dry_run."""

    def __init__(self, region: str, dry_run: bool = False):
        self.region = region
        self.dry_run = dry_run
        self.dir = Path("data/startgg") / region.replace(" ", "_")
        self.registry_path = self.dir / REGISTRY_FILE
        self.tournaments_path = str(self.dir / "tournaments.jsonl")
        self.users_path = str(self.dir / "users.jsonl")
        self.images_path = str(self.dir / tournament_images.FILE_NAME)
        self.registry: dict[str, dict] = {}
        if self.registry_path.exists():
            self.registry = {r["hivee_program_id"]: r for r in utils.read_jsonl(str(self.registry_path))}
        self.tournaments = utils.read_tournaments_jsonl(self.tournaments_path)
        self.images = tournament_images.load(self.images_path)
        self._users: dict | None = None
        self._dirty: set[str] = set()
        self.changed = 0

    # ids
    def row(self, event: dict, program: dict, main: bool) -> dict:
        """The registry row of a program, created on first use. Only a main event needs an id of its own."""
        row = self.registry.get(program["id"])
        if row is None:
            row = {"hivee_program_id": program["id"], "hivee_event_id": event["id"], "tournament_id": None, "event_id": None,
                   "starts_at": event["starts_at"], "path": None}
            self.registry[program["id"]] = row
            self._dirty.add("registry")
        if main and row["event_id"] is None:
            row["event_id"] = max([ID_BASE, *(r["event_id"] for r in self.registry.values() if r["event_id"])]) + 1
            same = [r["tournament_id"] for r in self.registry.values()
                    if r["hivee_event_id"] == event["id"] and r["tournament_id"]]
            row["tournament_id"] = same[0] if same else \
                max([ID_BASE, *(r["tournament_id"] for r in self.registry.values() if r["tournament_id"])]) + 1
            self._dirty.add("registry")
        return row

    def place(self, row: dict, event: dict, path: str | None) -> None:
        if row["path"] != path or row["starts_at"] != event["starts_at"]:
            row.update(path=path, starts_at=event["starts_at"])
            self._dirty.add("registry")

    # paths
    def event_dir(self, row: dict, event: dict, program: dict) -> str:
        """The directory of a main event. A name another tournament of that day already uses gets the id appended."""
        year, month, day = utils.get_date_parts(to_unix(event["starts_at"]))
        base = (self.dir / "events" / year / month / day).as_posix()
        others = {}
        for t in self.tournaments.values():
            for e in t.get("events") or []:
                others[e["path"].casefold()] = (t["tournament_id"], e["event_id"])
        parents = {p.rsplit("/", 1)[0]: tid for p, (tid, _) in others.items()}
        tdir = f"{base}/{safe_name(event['title'])}"
        if parents.get(tdir.casefold(), row["tournament_id"]) != row["tournament_id"]:
            tdir += f"_{row['tournament_id']}"
        path = f"{tdir}/{safe_name(program['title'])}"
        if others.get(path.casefold(), (None, row["event_id"]))[1] != row["event_id"]:
            path += f"_{row['event_id']}"
        return path

    # files
    def put(self, path: Path, text: str) -> None:
        if path.exists() and path.read_text(encoding="utf-8") == text:
            return
        self.changed += 1
        if self.dry_run:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def owns(self, row: dict, path: str) -> bool:
        """Whether `path` holds what this script wrote for `row`: a class directory with its hivee.json, or a main event
        with its own attr.json. Anything else (start.gg or Challonge wrote there since) is never removed."""
        p = Path(path)
        try:
            if row["event_id"] is None:
                return json.loads((p / SOURCE_FILE).read_text(encoding="utf-8")).get("hivee_program_id") == row["hivee_program_id"]
            attr = json.loads((p / "attr.json").read_text(encoding="utf-8"))
            return attr.get("source") == SOURCE and attr.get("event_id") == row["event_id"]
        except (OSError, ValueError, AttributeError):
            return False

    def let_go(self, row: dict, path: str) -> None:
        """Remove `path` if it is still row's, else only forget it."""
        if self.owns(row, path):
            self.remove_dir(path)
        elif Path(path).exists():
            print(f"  keep {path}: written by something else since, left as it is")

    def remove_dir(self, path: str) -> None:
        """Remove an event directory, and the directories above it that became empty."""
        p = Path(path)
        root = (self.dir / "events").resolve()
        if not p.resolve().is_relative_to(root) or p.resolve() == root:
            raise ValueError(f"not an event directory: {path}")
        if not p.exists():
            return
        self.changed += 1
        if self.dry_run:
            return
        shutil.rmtree(p)
        up = p.parent
        while up.resolve() != root and not any(up.iterdir()):
            up.rmdir()
            up = up.parent

    # indexes
    def index_event(self, row: dict, event: dict, program: dict, path: str) -> None:
        tid = row["tournament_id"]
        t = self.tournaments.get(tid) or {"tournament_id": tid, "name": "", "events": []}
        events = [e for e in t["events"] if e["event_id"] != row["event_id"]]
        events.append({"event_id": row["event_id"], "event_name": one_line(program["title"]), "path": path})
        new = {"tournament_id": tid, "name": one_line(event["title"]), "events": sorted(events, key=lambda e: e["event_id"])}
        if new != self.tournaments.get(tid):
            self.tournaments[tid] = new
            self._dirty.add("tournaments")
        # a tournament without an image record would be asked for at start.gg on every run (backfill_tournament_images)
        icon = (event.get("community") or {}).get("icon_url") or event.get("cover_image_url")
        if not (isinstance(icon, str) and icon.startswith("https://")):
            icon = None
        if tournament_images.update(self.images, tid, [{"url": icon}] if icon else []):
            self._dirty.add("images")

    def unindex_event(self, row: dict) -> None:
        tid = row["tournament_id"]
        t = self.tournaments.get(tid)
        if not t:
            return
        t["events"] = [e for e in t["events"] if e["event_id"] != row["event_id"]]
        if not t["events"]:
            del self.tournaments[tid]
            if self.images.pop(tid, None) is not None:
                self._dirty.add("images")
        self._dirty.add("tournaments")

    def withdraw(self, row: dict) -> None:
        row.pop("missing_since", None)
        if row["path"]:
            self.let_go(row, row["path"])
        if row["event_id"]:
            self.unindex_event(row)
        row["path"] = None
        self._dirty.add("registry")

    def save(self) -> None:
        if self.dry_run:
            return
        if "tournaments" in self._dirty:
            utils.write_jsonl(list(self.tournaments.values()), self.tournaments_path, with_version=True)
        if "images" in self._dirty:
            tournament_images.save(self.images, self.images_path)
        if "registry" in self._dirty:
            utils.write_jsonl(list(self.registry.values()), str(self.registry_path), with_version=False)
        self._dirty.clear()

    def manual_parent(self, program_id: str, event_id: str) -> int | None:
        """The start.gg event set by hand for a Hivee program (or its whole event), in manual/hivee_parents.json."""
        if not hasattr(self, "_manual_parents"):
            p = self.dir / MANUAL_PARENTS
            self._manual_parents = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
        v = self._manual_parents.get(program_id, self._manual_parents.get(event_id))
        return int(v) if v is not None else None

    # players
    def users(self) -> dict:
        if self._users is None:
            self._users = utils.read_users_jsonl(self.users_path) if jsonl_table.exists(self.users_path) else {}
        return self._users

    def known_users(self, uids: set[int], lookup) -> set[int]:
        """The ids of `uids` that are in users.jsonl, after adding the ones start.gg knows (lookup: uid → user node or None)."""
        if self._users is None:
            self._users = utils.read_users_jsonl(self.users_path) if jsonl_table.exists(self.users_path) else {}
        from scripts.common.download import extend_user_info
        for uid in sorted(uids - self._users.keys()):
            user = lookup(uid)
            if not user or not user.get("player"):
                continue        # the account is gone: the player counts as not linked
            if self.dry_run:
                self._users[uid] = {}
            else:
                extend_user_info([user], [user["player"]], self._users, self.users_path)
        return uids & self._users.keys()


def _pretty(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def _compact(obj) -> str:
    return json.dumps(obj, ensure_ascii=False)


class StartggLookup:
    """The two things asked at start.gg. Needs STARTGG_TOKEN only when something has to be asked."""

    def __init__(self, args):
        self.args = args
        self.ready = False
        self._slugs: dict[str, int | None] = {}

    def _ask(self, query: str, variables: dict, key: str):
        if not self.ready:
            if not self.args.token:
                raise utils.FetchError("STARTGG_TOKEN is not set")
            _cli.setup_api(self.args)
            self.ready = True
        data = (utils.fetch_data_with_retries(query, variables) or {}).get("data")
        if data is None:
            raise utils.FetchError(f"no data in the start.gg response for {key}")
        return data.get(key)

    def user(self, uid: int) -> dict | None:
        return self._ask(get_user_with_player_query(), {"userId": uid}, "user")

    def event_id(self, slug: str) -> int | None:
        if slug not in self._slugs:
            self._slugs[slug] = (self._ask(get_event_id_by_slug_query(), {"slug": slug}, "event") or {}).get("id")
        return self._slugs[slug]


class Gone(Exception):
    """The event itself is not there any more (404 on GET /events/{id})."""


class Wait(Exception):
    def __init__(self, msg="", quiet=False):
        super().__init__(msg)
        self.quiet = quiet      # waiting is expected (not finished on Hivee): never a warning

    """Not ready in this run: keep what is there and try again next time."""


class Skip(Exception):
    """Not something to ingest (what was ingested before is removed)."""


def check_linked(n_linked: int, n_placed: int) -> None:
    if n_linked < MIN_LINKED:
        raise Skip(f"fewer than {MIN_LINKED} players linked to start.gg ({n_linked} of {n_placed})")


def write_main(store: Store, event: dict, unit: Unit, standings: dict, matches, entrants, links, unfinished=False) -> str:
    if not str(event.get("url") or "").startswith(HIVEE_URL):
        raise Skip("the event URL is not on Hivee")
    rows = placed_rows(standings)
    table = standings_from(rows, links)
    check_linked(sum(1 for r in table if r["user_id"] is not None), len(rows))
    row = store.row(event, unit.program, main=True)
    path = store.event_dir(row, event, unit.program)
    d = Path(path)
    placements = {r["user_id"]: r["placement"] for r in table if r["user_id"] is not None}
    sets = build_matches_v2(set_nodes(unit, row["event_id"], matches, entrants, links), placements)
    sets["data"] = mark_invalid(sets["data"])
    # everything is computed before the first file is written: a failure leaves no half-written event behind
    attr = main_attr(event, unit, row["event_id"], store.region, len(rows))
    if unfinished:
        attr["closed_unfinished"] = True
    files = {"attr.json": _pretty(attr),
             "standings.json": _pretty({"data": table, "version": utils.JSON_VERSION}),
             "seeds.json": _pretty({"data": seeds_from(unit, entrants, links), "version": utils.JSON_VERSION}),
             "matches.json": _compact(sets)}
    if row["path"] and row["path"] != path:
        store.let_go(row, row["path"])         # renamed or moved to another day
    store.place(row, event, path)
    for name in ("standings.json", "seeds.json", "matches.json", "attr.json"):     # attr.json (the owner mark) last
        store.put(d / name, files[name])
    store.index_event(row, event, unit.program, path)
    return f"{path} ({len(placements)} of {len(rows)} players linked, {len(sets['data'])} sets)"


def write_class(store: Store, event: dict, unit: Unit, standings: dict, matches, entrants, links, startgg, cls,
                unfinished=False) -> str:
    if not str(event.get("url") or "").startswith(HIVEE_URL):
        raise Skip("the event URL is not on Hivee")
    manual = store.manual_parent(unit.program["id"], event["id"])
    if manual is not None:
        parent = event_paths(store.dir).get(manual)
        if not parent:
            raise Wait(f"the start.gg event {manual} set in {MANUAL_PARENTS} is not downloaded yet")
    elif unit.startgg_slug:
        eid = startgg.event_id(unit.startgg_slug)
        parent = event_paths(store.dir).get(int(eid)) if eid else None
        if not parent:
            raise Wait(f"the start.gg event {one_line(unit.startgg_slug)} is not downloaded yet")
    elif unit.by_name:
        row = store.registry.get(unit.program["id"])
        if row and row["path"] and store.owns(row, row["path"]):
            parent = Path(row["path"]).parent.parent.as_posix()        # found before: stays there (no second guess)
        else:
            start = to_unix(event["starts_at"])
            days = ["/".join(utils.get_date_parts(start + k * 86400)) for k in (-1, 0, 1)]
            parent, why = match_parent(event["title"], days, store.tournaments)
            if not parent:
                raise Wait(f"no start.gg event to go under ({why})")     # it may not be downloaded yet
    else:
        parent = (store.registry.get(unit.parent_program_id) or {}).get("path")
        if not parent:
            raise Skip("its main bracket is not ingested")
    pdir = Path(parent)
    if not (pdir / "attr.json").exists():
        raise Wait(f"{parent} has no attr.json yet")
    parent_attr = json.loads((pdir / "attr.json").read_text(encoding="utf-8"))
    checked = manual is None and (unit.startgg_slug or unit.by_name)    # set by hand: trusted as it is
    if checked and abs((parent_attr.get("timestamp") or 0) - (to_unix(event["starts_at"]) or 0)) > PARENT_DAYS * 86400:
        raise Skip(f"{parent} is not held within {PARENT_DAYS} days of the event")
    vdir = pdir / "class_phases" / f"{unit.letter}_virtual"
    sgg_sets, sgg_groups = startgg_class_progress(pdir, unit.letter, cls.class_letter)
    if sgg_sets or ((vdir / "attr.json").exists() and not (vdir / SOURCE_FILE).exists()):
        raise Skip(f"{vdir.as_posix()} already comes from start.gg or Challonge")
    if (vdir / SOURCE_FILE).exists():
        owner = json.loads((vdir / SOURCE_FILE).read_text(encoding="utf-8")).get("hivee_program_id")
        if owner != unit.program["id"] and (store.registry.get(owner) or {}).get("path") == vdir.as_posix():
            raise Skip(f"{vdir.as_posix()} is another Hivee bracket")
    # a class is drawn from its main event: a player who did not enter that one is left out (as in challonge_classes)
    entered = main_event_uids(pdir)
    placed = {r["participant_id"] for r in placed_rows(standings)}
    strangers = {p for p, uid in links.items() if uid not in entered and p in placed}
    need = MIN_PARENT_OVERLAP if unit.by_name else MIN_SLUG_OVERLAP      # a slug set on Hivee is trusted more than a name
    if checked and strangers and len(strangers) > (1 - need) * sum(1 for p in links if p in placed):
        raise Skip(f"{len(strangers)} of its linked players did not enter {parent}: not the class of that event")
    links = {p: uid for p, uid in links.items() if p not in strangers}
    # players who did not link start.gg on Hivee: found among the entrants of the main event (a class is drawn from it)
    ids = {ph["id"] for ph in unit.phases}
    before = {}
    if (vdir / SOURCE_FILE).exists():
        try:
            before = json.loads((vdir / SOURCE_FILE).read_text(encoding="utf-8")).get("auto_links") or {}
        except ValueError:
            before = {}
    auto = match_in_main([e for e in entrants if any(q["program_id"] in ids for q in e["programs"])],
                         links, entered, store.users(), before)
    links = {**links, **auto}
    rows = [r for r in placed_rows(standings) if r["participant_id"] not in strangers]
    table = [r for r in standings_from(rows, links) if r["user_id"] is not None]
    check_linked(len(table), len(rows))
    attr = virtual_attr(parent_attr, unit.letter, cls.CLASS_LETTERS, cls.class_virtual_event_name, len(rows))
    attr["url"] = event["url"]      # the class page links to Hivee, where it was run (2026-12-20 user decision)
    nodes = set_nodes(unit, -attr["event_id"], matches, entrants, links, phase_name=f"{unit.letter}クラス")
    # learned as sets of the parent event by the ranking build, which needs both players
    sets = [{**m, "source": SOURCE} for m in mark_invalid(build_matches_v2(nodes, {})["data"])
            if m["winner_id"] is not None and m["loser_id"] is not None]
    row = store.row(event, unit.program, main=False)
    if row["path"] and row["path"] != vdir.as_posix():
        store.let_go(row, row["path"])
    store.place(row, event, vdir.as_posix())
    # hivee.json (the owner mark) first: a run cut short leaves a directory this script still knows as its own
    store.put(vdir / SOURCE_FILE, _pretty({"hivee_event_id": event["id"], "hivee_program_id": unit.program["id"],
                                           "url": event["url"], "parent_event_id": parent_attr.get("event_id"),
                                           # entrants tied by match_in_main (Hivee participant id → start.gg user id, no
                                           # names): kept so that a later change of a tag does not move them
                                           "auto_links": dict(sorted(auto.items())),
                                           **({"closed_unfinished": True} if unfinished else {})}))
    store.put(vdir / "attr.json", _pretty(attr))
    store.put(vdir / "standings.json", _compact(table))
    store.put(vdir / "matches.json", _compact([]))
    store.put(vdir / CLASS_MATCHES_FILE, _compact({"data": sets, "replaces_phase_group_ids": sgg_groups}))
    left = (f", {len(auto)} found in the main event by Discord / name / X" if auto else "") + \
        (f", {len(strangers)} not in the main event left out" if strangers else "")
    return f"{vdir.as_posix()} ({len(table)} of {len(rows)} players linked{left}, {len(sets)} sets)"


def _tag_key(name) -> str:
    """A player name to compare: the part after a sponsor prefix ("ABC | Name"), letters and digits only, case folded."""
    t = unicodedata.normalize("NFKC", str(name or "")).rsplit("|", 1)[-1].casefold()
    return "".join(ch for ch in t if ch.isalnum())


def match_in_main(entrants: list[dict], links: dict[str, int], main_uids: set[int], users: dict,
                  before: dict | None = None) -> dict[str, int]:
    """Entrants of a class who did not link start.gg on Hivee, tied to a player of its main event: by the same Discord
    account (verified by OAuth on Hivee), else the same name (the gamer tag without the sponsor prefix), else the same X account
    (entered by the player, not verified). A key that fits more than
    one player of the main event, or a player two entrants fit, ties nobody. Only entrants without any start.gg link on Hivee
    (a link of their own is never replaced, also when it was left out) and players of the main event nobody linked.
    before: what an earlier run tied ({participant id: uid}); it stays while it still holds."""
    claimed = {int(e["startgg_user_id"]) for e in entrants if e.get("startgg_user_id") is not None} | set(links.values())
    candidates = [e for e in entrants if e.get("startgg_user_id") is None and e["id"] not in links and not e.get("is_team")]
    kept = {p: int(u) for p, u in (before or {}).items()
            if int(u) in main_uids and int(u) not in claimed and any(e["id"] == p for e in candidates)}
    claimed |= set(kept.values())
    candidates = [e for e in candidates if e["id"] not in kept]
    free = [u for u in sorted(main_uids - claimed) if u in users]
    keys = (
        (lambda e: str(e.get("discord_user_id") or ""), lambda u: str(u.get("discord_id") or "")),
        (lambda e: _tag_key(e.get("display_name")), lambda u: _tag_key(u.get("gamer_tag"))),
        # X last: entered on Hivee by the player, not verified (Discord is, by OAuth)
        (lambda e: str(e.get("x_handle") or "").lstrip("@").casefold(), lambda u: str(u.get("x_name") or "").lstrip("@").casefold()),
    )
    index = []
    for _, ukey in keys:
        m: dict[str, set[int]] = {}
        for uid in free:
            k = ukey(users[uid])
            if k:
                m.setdefault(k, set()).add(uid)
        index.append(m)
    found: dict[str, int] = {}
    for e in candidates:
        for (ekey, _), m in zip(keys, index):
            k = ekey(e)
            if k and k in m:
                if len(m[k]) == 1:
                    found[e["id"]] = next(iter(m[k]))
                break       # the first kind of key that fits decides (several players fit → nobody)
    taken: dict[int, int] = {}
    for uid in found.values():
        taken[uid] = taken.get(uid, 0) + 1
    return {**kept, **{p: uid for p, uid in found.items() if taken[uid] == 1}}


def one_account_once(unit: Unit, entrants: list[dict], links: dict[str, int], name: str) -> dict[str, int]:
    """links without the start.gg accounts that two entrants of the unit linked: neither is taken as that player
    (two placements for one player, sets against oneself)."""
    ids = {p["id"] for p in unit.phases}
    count: dict[int, int] = {}
    for e in entrants:
        if e["id"] in links and any(q["program_id"] in ids for q in e["programs"]):
            count[links[e["id"]]] = count.get(links[e["id"]], 0) + 1
    doubled = {uid for uid, n in count.items() if n > 1}
    if doubled:
        print(f"  WARN {name}: {len(doubled)} start.gg account(s) linked by more than one entrant, taken as not linked")
    return {p: uid for p, uid in links.items() if uid not in doubled}


def taken_unfinished(path: str) -> bool:
    """Whether what is at path was taken as it stood, never finished (closed_unfinished): it is taken again each run."""
    for name in (SOURCE_FILE, "attr.json"):
        p = Path(path) / name
        if p.exists():
            try:
                if json.loads(p.read_text(encoding="utf-8")).get("closed_unfinished"):
                    return True
            except ValueError:
                pass
    return False


def ingest_event(api: HiveeApi, store: Store, listed: dict, startgg, cls) -> tuple[set[str], int]:
    """Write one listed Hivee event. Returns the program ids whose files stay, and the number of warnings."""
    label = f"{one_line(listed['title'])} ({listed['url']})"
    keep_waiting: set[str] = set()
    if listed["status"] != "published" or listed["venue_type"] == "online" or not listed["starts_at"]:
        print(f"  skip {label}: {listed['status']}, {listed['venue_type']}")
        return set(), 0
    region = utils.country_code2region((listed.get("country") or DEFAULT_COUNTRY).upper())
    if region != store.region.replace("_", " "):
        print(f"  skip {label}: held in {region}")
        return set(), 0
    over = (to_unix(listed.get("ends_at")) or to_unix(listed["starts_at"]) or 0) <= clock.now_ts()
    if listed["progress"] != "ended" and not over:
        # not over yet: what was ingested (if anything) stays
        return {pid for pid, r in store.registry.items() if r["hivee_event_id"] == listed["id"]}, 0
    # past its end time but "ended" not pressed on Hivee, or reopened: a bracket whose standings are complete is taken all
    # the same, the rest as below (2026-12-20 user decision)
    provided = {p["id"] for p in listed["programs"]}
    try:
        event = api.get(f"/events/{listed['id']}")["data"]
    except requests.HTTPError as e:
        if getattr(e.response, "status_code", None) == 404:
            raise Gone() from None       # withdrawn between the listing and now (only this 404 means that)
        raise
    entrants = api.get(f"/events/{listed['id']}/entrants")["data"]
    matches = api.get(f"/events/{listed['id']}/matches")["data"]
    standings = {}
    for p in event["programs"]:
        if p["id"] in provided and p["format"] in BRACKET_TYPE:
            try:
                standings[p["id"]] = api.get(f"/programs/{p['id']}/standings")["data"]
            except requests.HTTPError as e:
                if getattr(e.response, "status_code", None) != 404:
                    raise
                print(f"  wait {label} / {one_line(p.get('title'))}: no standings yet")
                keep_waiting.add(p["id"])         # a program without standings (yet): what it had stays
    plan = plan_units(event["programs"], provided, standings, cls.CLASS_LETTERS, event.get("title"))
    for p, why in plan.skipped:
        print(f"  skip {label} / {one_line(p['title'])}: {why}")
    linked = {e["id"]: int(e["startgg_user_id"]) for e in entrants if e["startgg_user_id"] is not None}
    # ask start.gg only about players of the brackets to write (A-7)
    in_units = {q for u in plan.units for q in {ph["id"] for ph in u.phases}}
    wanted = {uid for e in entrants if e["id"] in linked and any(q["program_id"] in in_units for q in e["programs"])
              for uid in [linked[e["id"]]]}
    known = store.known_users(wanted, startgg.user)
    links = {p: uid for p, uid in linked.items() if uid in known}
    teams = {q["program_id"] for e in entrants if e["is_team"] for q in e["programs"]}
    keep: set[str] = set(keep_waiting)
    warns = 0
    ended_ago = clock.now_ts() - (to_unix(event.get("ends_at")) or to_unix(event["starts_at"]) or 0)
    for unit in plan.units:
        name = f"{label} / {one_line(unit.program['title'])}"
        st = standings[unit.program["id"]]
        unit_links = one_account_once(unit, entrants, links, name)
        try:
            if any(p["id"] in teams for p in unit.phases):
                raise Skip("a team bracket")
            unfinished = not st["complete"]
            if unfinished:
                row = store.registry.get(unit.program["id"])
                if row and row["path"] and store.owns(row, row["path"]) and not taken_unfinished(row["path"]):
                    raise Wait("not finished (reopened?): what was ingested stays", quiet=True)
                if ended_ago < CLOSE_AFTER_HOURS * 3600:
                    raise Wait("not finished", quiet=True)
                # never finished on Hivee: taken as it stands, the placed players and the reported sets (as the Challonge
                # classes; 2026-12-20 user decision). Re-read while in the window, so a later finish replaces it
                if not placed_rows(st):
                    raise Skip(f"not finished {CLOSE_AFTER_HOURS}h after the event and nobody placed")
            if unit.letter is None:
                done = write_main(store, event, unit, st, matches, entrants, unit_links, unfinished)
            else:
                done = write_class(store, event, unit, st, matches, entrants, unit_links, startgg, cls, unfinished)
            if unfinished:
                done += f", taken as it stands: not finished {CLOSE_AFTER_HOURS}h after the event"
            keep.add(unit.program["id"])
            print(f"  ok   {name}: {done}")
        except Wait as e:
            keep.add(unit.program["id"])
            if ended_ago > WAIT_WARN_HOURS * 3600 and not e.quiet:
                print(f"  WARN {name}: still waiting {ended_ago // 3600}h after the event ended: {e}")
                warns += 1
            else:
                print(f"  wait {name}: {e}")
        except Skip as e:
            print(f"  skip {name}: {e}")
    return keep, warns


def window_start(days: int, since: dt.date | None = None) -> dt.datetime:
    """Where the events to read begin (UTC). since (a JST day, given by hand) wins over days and FIRST_DAY."""
    if since is not None:
        return dt.datetime(since.year, since.month, since.day, tzinfo=JST).astimezone(dt.timezone.utc)
    return max(dt.datetime.fromtimestamp(clock.now_ts() - days * 86400, tz=dt.timezone.utc), FIRST_DAY.astimezone(dt.timezone.utc))


def quick_targets(events: list[dict], store: Store) -> list[dict]:
    """--quick: ended in the last QUICK_HOURS hours, and nothing of it is ingested yet."""
    cutoff = clock.now_ts() - QUICK_HOURS * 3600
    out = []
    for e in events:
        end = to_unix(e.get("ends_at")) or to_unix(e["starts_at"]) or 0
        if e.get("progress") != "ended" or end < cutoff:
            continue
        # once anything of the event is written, the regular runs take care of the rest
        if not any(r["path"] for r in store.registry.values() if r["hivee_event_id"] == e["id"]):
            out.append(e)
    return out


def run(api: HiveeApi, store: Store, startgg, cls, days: int, since_day: dt.date | None = None,
        quick: bool = False, allow_withdraw: bool = False) -> int:
    since = window_start(2 if quick else days, since_day)
    events = [e for e in api.events(since.strftime("%Y-%m-%dT%H:%M:%SZ")) if (to_unix(e["starts_at"]) or 0) >= since.timestamp()]
    print(f"[hivee] {len(events)} events provided since {since:%Y-%m-%d %H:%M} UTC")
    if quick:
        events = quick_targets(events, store)
        print(f"[hivee] quick: {len(events)} ended in the last {QUICK_HOURS}h and not ingested yet")
    keep: set[str] = set()
    warnings = 0
    for listed in events:
        try:
            got, warns = ingest_event(api, store, listed, startgg, cls)
            keep |= got
            warnings += warns
        except Gone:
            continue
        except Exception as e:      # one event must not stop the others: keep what it had and retry next run
            # never print the exception text: keep anything credential-related out of the (public) Actions log
            status = getattr(getattr(e, "response", None), "status_code", None)
            print(f"  WARN {one_line(listed.get('title'))} ({listed.get('id')}): {type(e).__name__}"
                  f"{f' HTTP {status}' if status else ''} — next run retries")
            warnings += 1
            keep |= {pid for pid, r in store.registry.items() if r["hivee_event_id"] == listed.get("id")}
    now = clock.now_ts()
    gone = []
    if not quick:
        for pid, r in store.registry.items():
            if not r["path"]:
                continue
            if pid in keep or to_unix(r["starts_at"]) < since.timestamp():
                if r.pop("missing_since", None) is not None:
                    store._dirty.add("registry")
                continue
            if "missing_since" not in r:
                # missing once may be a passing state on Hivee: removed only if still missing later
                r["missing_since"] = now
                store._dirty.add("registry")
                print(f"  miss {r['path']}: not provided in this run (removed if still missing after {MISSING_GRACE // 3600}h)")
            elif now - r["missing_since"] >= MISSING_GRACE:
                gone.append(r)
    gone_events = {r["hivee_event_id"] for r in gone}
    if gone and not allow_withdraw and (not events or len(gone_events) >= MAX_WITHDRAW):
        # an empty listing or many events gone at once is more likely a fault on Hivee's side than organisers' decisions
        print(f"  WARN {len(gone_events)} events are no longer listed{' (the listing is empty)' if not events else ''}: "
              f"nothing removed. If that is right, run by hand with --allow-withdraw")
        warnings += 1
        gone = []
    for r in sorted(gone, key=lambda r: r["event_id"] is not None):     # classes before the main event they are in
        print(f"  gone {r['path']}: no longer provided on Hivee")
        store.withdraw(r)
    store.save()
    print(f"[hivee] files changed {store.changed}, warnings {warnings}{' (dry-run)' if store.dry_run else ''}")
    if warnings and os.environ.get("GITHUB_ACTIONS") == "true":
        print(f"::warning::Hivee の大会: 警告 {warnings} 件 (ログを見る)")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True, help="data region, e.g. Japan")
    ap.add_argument("--days", type=int, default=14, help="re-read the events that started in the last N days")
    ap.add_argument("--since", type=dt.date.fromisoformat, default=None, metavar="YYYY-MM-DD",
                    help="read the events that started on this day (JST) or later instead, also before FIRST_DAY (by hand)")
    ap.add_argument("--quick", action="store_true", help=f"only events that ended in the last {QUICK_HOURS}h and are not ingested yet")
    ap.add_argument("--allow-withdraw", action="store_true",
                    help=f"remove what is no longer provided even if the listing is empty or {MAX_WITHDRAW}+ events went at once")
    ap.add_argument("--api-url", default=API_URL)
    ap.add_argument("--dry-run", action="store_true", help="read everything, write nothing")
    _cli.add_api_args(ap, max_retries=5, retry_delay=10)
    args = ap.parse_args(argv)
    if args.quick and args.since:
        ap.error("--quick and --since do not go together")
    key = os.environ.get("HIVEE_PARTNER_KEY")
    if not key:
        print("HIVEE_PARTNER_KEY is not set — skipping Hivee events")
        return 0
    from scripts.common.region import class_support, load_region_classifier
    cls = class_support(load_region_classifier(args.region))
    if cls is None:
        raise SystemExit(f"region {args.region} does not handle class brackets")
    return run(HiveeApi(args.api_url, key), Store(args.region, args.dry_run), StartggLookup(args), cls, args.days, args.since,
               quick=args.quick, allow_withdraw=args.allow_withdraw)


if __name__ == "__main__":
    sys.exit(main())
