#!/usr/bin/env python3
"""Find finished tournaments that the start.gg listing never returned (read-only).

`tournaments(query)` omits some published tournaments, so download.py cannot see them. They do show up in the
players' own results, so this walks the recent standings of everybody who played in our data lately and reports
tournaments of the region that are not in tournaments.jsonl. Nothing is downloaded into data/.

The organizer may have kept such a tournament out of the search on purpose. Names, URLs and ids therefore go
only to --out / --state; stdout carries counts. Keep both files, and the --exclude list, out of this public repository.

Limits: a tournament nobody in the walked players entered is not found, nor one older than each player's
latest STANDINGS results.

Meant to run daily with --max-users: each run checks the next slice of the players, and --state remembers who is done.
Slices are taken in a hashed order, so the entrants of one tournament are spread over them and a tournament
usually shows up within a day or two, long before the round is over. A run that died continues where it stopped.

Usage (from the repository root, on a data branch or with --data-root):
  STARTGG_TOKEN=... python3 scripts/common/find_unlisted.py --region Japan --country JP \
      --state /private/state.json --out /private/found.json [--exclude /private/exclude.txt]
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from scripts.common import jsonl_table  # noqa: E402
from scripts.common._cli import add_api_args, setup_api  # noqa: E402
from scripts.common.utils import FetchError, NoPhaseError, fetch_data_with_retries  # noqa: E402

DAY = 86400
SSBU_VIDEOGAME_ID = 1386
SINGLES_EVENT_TYPE = 1
BATCH = 8            # players per request (11 went over the API's complexity limit)
STANDINGS = 20       # latest results per player
STATE_MAX_AGE = 14 * DAY   # a round not finished by then starts over
MAX_FAILED_RATIO = 0.05


def recent_players(events_root: Path, now: float, days: int) -> list[int]:
    """user_id of everybody in standings.json of events of the last `days` days, in the order to check (path = <year>/<month>/<day>/...)."""
    out: set[int] = set()
    first = dt.datetime.fromtimestamp(now - days * DAY, dt.timezone.utc).date()
    last = dt.datetime.fromtimestamp(now + DAY, dt.timezone.utc).date()
    d = first
    while d <= last:
        for path in (events_root / f"{d:%Y/%m/%d}").glob("*/*/standings.json"):
            for row in json.loads(path.read_text(encoding="utf-8")).get("data") or []:
                if row.get("user_id"):
                    out.add(int(row["user_id"]))
        d += dt.timedelta(days=1)
    return sorted(out, key=lambda u: hashlib.sha256(str(u).encode()).hexdigest())   # see the module docstring


def known_tournaments(path: Path) -> set[int]:
    return {int(json.loads(line)["tournament_id"]) for line in jsonl_table.iter_lines(path) if line.strip()}


def read_exclude(path) -> set[int]:
    """One tournament id per line; '#' starts a comment."""
    if not path or not os.path.exists(path):
        return set()
    lines = (line.split("#", 1)[0].strip() for line in Path(path).read_text(encoding="utf-8").splitlines())
    return {int(x) for x in lines if x}


def batch_query(users: list[int]) -> str:
    fields = ("entrant { event { id name type state numEntrants isOnline "
              "tournament { id name slug startAt endAt countryCode } } }")
    parts = (f"u{u}: user(id: {u}) {{ player {{ recentStandings(videogameId: {SSBU_VIDEOGAME_ID}, "
             f"limit: {STANDINGS}) {{ {fields} }} }} }}" for u in users)
    return "query RecentStandings { " + " ".join(parts) + " }"


def candidate(event: dict | None, *, country: str, known: set[int], since: float, until: float) -> dict | None:
    """The tournament of `event` if it is one download.py should have had, else None.

    Judged by startAt: an endAt left in the far future (which also hides a tournament from the download window) must not hide it here.
    """
    t = (event or {}).get("tournament")
    if not t or not t.get("startAt") or t.get("countryCode") != country or int(t["id"]) in known:
        return None
    if event.get("type") != SINGLES_EVENT_TYPE or event.get("state") != "COMPLETED" or event.get("isOnline"):
        return None
    return t if since <= t["startAt"] <= until else None


def collect(data: dict, found: dict, **rule) -> None:
    """Add the candidates in one response to `found` ({tournament id: record})."""
    for key, user in (data or {}).items():
        for row in ((user or {}).get("player") or {}).get("recentStandings") or []:
            event = ((row or {}).get("entrant") or {}).get("event")
            t = candidate(event, **rule)
            if not t:
                continue
            rec = found.setdefault(str(t["id"]), {
                "tournament_id": int(t["id"]), "name": t.get("name"), "slug": t.get("slug"),
                "start_at": t["startAt"], "end_at": t.get("endAt"), "events": {}, "players": []})
            rec["events"][str(event["id"])] = {"name": event.get("name"), "num_entrants": event.get("numEntrants")}
            if key not in rec["players"]:      # "u<user_id>"; the next round meets the same players again
                rec["players"].append(key)


def write_json(path, obj) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def load_state(path, now: float) -> dict:
    """The unfinished round to continue, or a new one. What was found is carried over (main() prunes it)."""
    found = {}
    try:
        s = json.loads(Path(path).read_text(encoding="utf-8"))
        found = s["found"]
        if not s["complete"] and now - s["started"] < STATE_MAX_AGE:
            return s
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {"started": now, "complete": False, "done": [], "found": found}


def walk(users: list[int], state: dict, *, fetch, save, rule: dict, interval: float, sleep=time.sleep,
         clock=time.monotonic) -> int:
    """Check `users` batch by batch, saving after each one. Returns how many players failed (they stay unchecked)."""
    failed = 0
    for i in range(0, len(users), BATCH):
        batch, began = users[i:i + BATCH], clock()
        try:
            data = fetch(batch_query(batch), {})["data"]
            if data is None:          # a GraphQL error comes back as HTTP 200
                raise FetchError("no data")
            collect(data, state["found"], **rule)
        except (FetchError, NoPhaseError, KeyError, TypeError, AttributeError):
            failed += len(batch)      # the message may quote the response: do not print it
        else:
            state["done"].extend(batch)
        save(state)
        if i + BATCH < len(users):
            sleep(max(0.0, interval - (clock() - began)))
    return failed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--region", required=True)
    ap.add_argument("--country", required=True, help="country code, e.g. JP")
    ap.add_argument("--data-root", default="data/startgg")
    ap.add_argument("--state", required=True, help="progress file (private)")
    ap.add_argument("--out", required=True, help="report file (private)")
    ap.add_argument("--exclude", help="ids already decided not to import, one per line (private)")
    ap.add_argument("--days", type=int, default=75, help="look for tournaments started in the last N days")
    ap.add_argument("--grace-days", type=int, default=2, help="ignore newer ones: the normal download may still get them")
    ap.add_argument("--player-days", type=int, default=90, help="walk players seen in our events of the last N days")
    ap.add_argument("--max-users", type=int, default=0, help="players per run (0 = all)")
    ap.add_argument("--interval", type=float, default=5.0,
                    help="seconds between requests (default 5 = 12/min; the regular downloads share the 80/min limit)")
    add_api_args(ap, max_retries=5, retry_delay=20)
    args = ap.parse_args(argv)
    setup_api(args)

    now = time.time()
    root = Path(args.data_root) / args.region.replace(" ", "_")
    known, exclude = known_tournaments(root / "tournaments.jsonl"), read_exclude(args.exclude)
    if not known:
        raise SystemExit("ERROR: tournaments.jsonl is empty")
    everyone = recent_players(root / "events", now, args.player_days)
    if not everyone:
        raise SystemExit("ERROR: no players in the period")
    state = load_state(args.state, now)
    done = set(state["done"])
    todo = [u for u in everyone if u not in done]
    if args.max_users > 0:
        todo = todo[:args.max_users]
    rule = dict(country=args.country, known=known, since=now - args.days * DAY, until=now - args.grace_days * DAY)
    # carried over from earlier runs: drop what was imported, excluded or is too old by now
    state["found"] = {k: v for k, v in state["found"].items()
                      if int(k) not in known | exclude and v["start_at"] >= rule["since"]}
    failed = walk(todo, state, fetch=fetch_data_with_retries, save=lambda s: write_json(args.state, s),
                  rule=rule, interval=args.interval)

    checked = len(set(state["done"]) & set(everyone))
    state["complete"] = checked == len(everyone)
    write_json(args.state, state)
    found = [r for r in state["found"].values() if r["tournament_id"] not in exclude]
    write_json(args.out, {"complete": state["complete"], "checked": checked, "players": len(everyone),
                          "tournaments": sorted(found, key=lambda r: r["start_at"])})
    print(f"players checked {checked}/{len(everyone)} (this run {len(todo) - failed}, failed {failed}), "
          f"tournaments {len(found)}")
    return 1 if failed > MAX_FAILED_RATIO * max(1, len(todo)) else 0


if __name__ == "__main__":
    sys.exit(main())
