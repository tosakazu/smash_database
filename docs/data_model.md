# Data model

Everything lives under `data/startgg/` on a data branch (`data-<Region>`); `main` has no
data. Paths below are relative to the repository root; `<Region>` is `Japan`, `North_America`, ... as
returned by `country_code2region()` in `scripts/common/utils.py` (spaces replaced by `_`).

```
data/startgg/<Region>/              one directory per region
├── done.csv                        region index (four files, rewritten by the downloader)
├── done_events.csv
├── tournaments.jsonl               or tournaments/<n>.jsonl once split (see "Shards" below)
├── tournament_images.jsonl         tournament icon URLs (the image files are not in this repository); or tournament_images/<n>.jsonl once split
├── upcoming_entrants.json          Japan: entrants of upcoming tournaments (fetch_upcoming_entrants + annotate_upcoming, by the download workflow)
├── hivee.jsonl                     Japan: ids given to tournaments run on Hivee (see "Tournaments run on Hivee" below)
├── region_rules.json               the region's rules evaluated as data for the ranking build (derive.py)
├── users.jsonl                     or users/<n>.jsonl once split (see "Shards" below)
├── users_derived.jsonl             generated: prefecture per player (scripts/common/derive.py)
├── manual/                       hand-maintained tables (see below)
│   ├── user_merges.json
│   ├── overseas_manual.json
│   └── awaiting_resume.json
└── events/YYYY/MM/DD/<Tournament>/<Event>/
    ├── attr.json
    ├── standings.json
    ├── seeds.json
    ├── matches.json
    ├── phases.json                 (Japan class separation, optional)
    ├── derived.json                (judgements derived from the files above; scripts/common/derive.py)
    └── class_phases/               (Japan class separation, optional)
        ├── <phase_id>.json
        └── <Letter>_virtual/{attr.json,standings.json,matches.json}
```

The date in the path is the tournament start date in UTC; `<Tournament>` and `<Event>`
are the start.gg names with spaces replaced by `_` (and `/` removed). If start.gg later
changes a tournament's date, the downloader moves the directory and updates
`tournaments.jsonl` (see [pipeline.md](pipeline.md), "date changes").

All JSON is UTF-8 with `ensure_ascii=False`, indent 2 unless noted, and carries a
`"version": "1.0"` field. Key order is fixed by the writers in `scripts/common/utils.py`.
Do not rewrite files with a different serializer.

## Region index

### Shards: `users/`, `tournaments/` and `tournament_images/`

GitHub refuses any file over 100 MiB, and North America's `users.jsonl` reached 97.9 MiB in
2026-11 (issue #106). So `users.jsonl`, `tournaments.jsonl` and `tournament_images.jsonl` can each be split by id range:

| Single file | Split into | Shard of a record |
|---|---|---|
| `users.jsonl` | `users/<n>.jsonl` | `n = user_id // 500000` |
| `tournaments.jsonl` | `tournaments/<n>.jsonl` | `n = tournament_id // 100000` |
| `tournament_images.jsonl` | `tournament_images/<n>.jsonl` | `n = tournament_id // 100000` |

A region has one layout or the other for each table, never both. The lines are exactly
those of the single file (same keys, same serializer); only the file they live in changes.
Ids only grow, so a record stays in its shard, new records go to the newest shard, and a
table gains a file every `width` ids (about 20 MiB per shard for North America's users)
instead of ever needing a re-split.

To read a table: if the directory exists, read every `<n>.jsonl` in it in ascending `n`
(numeric, not text order), otherwise read the single file. Inside this repository go through
`scripts/common/jsonl_table.py` (`iter_lines`, `read_text`, `files`) or the readers in
`utils.py`, which do this already. Line order across shards is not the single file's order;
key records by id.

A region is split once, by hand: `python3 scripts/common/manual/shard_jsonl.py --region <Region>`
(`--join` undoes it; `--table <name>` limits it to one table). Everyone who writes that region's
data must run scripts that know the table is split (users / tournaments: main from 2026-11-03;
tournament_images: main from the change that added it to `jsonl_table.SHARDS`); older ones would
create the single file next to the directory, which readers refuse.
`fix/validate_data.py` warns about any index file over 80 MiB.

### `done.csv`

One start.gg tournament id per line. A tournament is appended once every event of it
has been downloaded and either has a champion or has passed the retry window
(see pipeline.md). The downloader skips listed tournaments unless a re-download rule
applies.

### `done_events.csv`

One event id per line. Written by `download_specific_event.py` (manual single-event
downloads); the nightly downloader does not read it.

### `tournaments.jsonl`

One JSON object per line, one per tournament:

```json
{"tournament_id": 729207, "name": "渋谷BeeSmash 35",
 "events": [{"event_id": 1255738, "event_name": "Singles",
             "path": "data/startgg/Japan/events/2024/11/17/渋谷BeeSmash_35/Singles"}],
 "version": "1.0"}
```

`path` is the event directory relative to the repository root. This file is the index
consumers use to enumerate events; the directory tree alone is not authoritative.
There is no timestamp field yet (open issue #13).

### `tournament_images.jsonl`

The tournament icon (start.gg `images(type: "profile")`), one line per tournament, sorted by id:

```json
{"tournament_id": 949713, "url": "https://images.start.gg/images/tournament/949713/image-2d49....png", "width": 400, "height": 400}
```

`url` is `null` when the tournament has no icon. Only the URL is kept; the files are
original-resolution images on start.gg's CDN (typically 300–3000 px square, tens of KB to
over 1 MB), so a consumer that wants them downloads them itself. The URL is stored exactly
as start.gg returns it: older images carry an `?ehk=...` suffix, and the file served is the
same with or without it.

`download.py` updates the record of every tournament in its listing window (so a changed
icon is picked up while the tournament is in the window); tournaments from before this file
existed are filled in by `scripts/common/manual/backfill_tournament_images.py --region <Region>`.

### `users.jsonl`

One JSON object per line, one per start.gg user seen in any standings or seeds:

| Key | Meaning |
|---|---|
| `user_id` | start.gg user id. The identifier used everywhere else (`standings`, `seeds`, `matches`) |
| `player_id` | start.gg player id |
| `gamer_tag`, `prefix` | tag and team prefix at the time of the last download |
| `gender_pronoun` | as set on start.gg, or `"unknown"` |
| `startgg_discriminator` | the short code shown after the tag on start.gg (`tag#code`) |
| `country`, `addr_state`, `city` | location as registered on start.gg (free text, may be `null`) |
| `x_id`, `x_name`, `discord_id`, `discord_name` | linked accounts, or `null` |
| `version` | `"1.0"` |

Rows are updated in place when a user reappears with new information. A player who
enters tournaments in two regions has a row in both regions' files; merge by `user_id`.

## Event files

### `attr.json`

```json
{
  "event_id": 1628310,
  "tournament_name": "Victoire #1",
  "event_name": "singles tournament",
  "region": "Japan",
  "place": {"country_code": "JP", "city": "北名古屋市", "lat": 35.24, "lng": 136.86,
            "venue_name": null, "timezone": "Asia/Tokyo", "postal_code": "481-0033",
            "venue_address": "...", "maps_place_id": "..."},
  "num_entrants": 48,
  "offline": true,
  "url": "/tournament/victoire-1",
  "status": "completed",
  "timestamp": 1786240800,
  "end_timestamp": 1786273200,
  "version": "1.0"
}
```

* `timestamp` / `end_timestamp` are the tournament `startAt` / `endAt` (Unix seconds).
  When `startAt` is more than 3 days away from the real set times (organisers sometimes
  enter the announcement date or a placeholder), the downloader replaces the pair by
  the first and last set time (`corrected_event_window` in `download.py`).
* `url` is the tournament path on start.gg (prefix `https://www.start.gg`). For a tournament run elsewhere it is the
  absolute URL, so use it as it is when it starts with `http`.
* `source` and `restricted` exist only on tournaments run on Hivee: `source` is `"hivee"`, `restricted` is the organiser's
  own entry condition (`true` / `false`, `null` when not stated).
* There is no `labels` field any more (removed 2026-09-09). It used to hold `game_rule`,
  `event_type` and `registration_type` from an LLM classifier that no longer runs, plus
  `is_class_virtual` / `class_letter` on virtual class events. Nothing read the first three,
  and the last two are now derived from the directory name and recorded in `derived.json`.
  `attr.json` holds only what start.gg returned.
* `status` is `"completed"` for every downloaded event.

### `standings.json`

```json
{"data": [{"placement": 1, "user_id": 1787719}, {"placement": 2, "user_id": 12345}], "version": "1.0"}
```

Sorted by placement. `user_id` is `null` for entrants without a start.gg user (teams,
guests). Ties share a placement value.

### `seeds.json`

```json
{"data": [{"seed_num": 1, "user_id": 1787719}], "version": "1.0"}
```

Seeds of the event's first phase, sorted by `seed_num`. May be empty for events run
without seeding.

### `matches.json`

Compact (single-line) JSON:

```json
{"data": [ ...sets... ], "bracket_capacity": 32, "dup_set_id": 0, "dup_match_key": 0}
```

* `bracket_capacity` is the size of the main bracket (number of slots) when known.
* `dup_set_id` / `dup_match_key` count duplicates removed when the sets were merged
  from several phase groups; non-zero values are diagnostics, not errors.

Each element of `data` is one set:

| Key | Meaning |
|---|---|
| `match_id` | start.gg set id |
| `winner_id`, `loser_id` | start.gg user ids (`null` when the entrant has no user) |
| `winner_score`, `loser_score` | game counts. A negative score on either side marks a DQ (and sets `dq`) |
| `round`, `round_text` | start.gg round number (negative = losers side) and label such as `"Winners Round 1"` |
| `phase`, `phase_id`, `phase_name`, `phase_order`, `phase_num_seeds`, `phase_bracket_type`, `phase_top_n` | the phase the set belongs to. `phase` is the phase group display identifier. `phase_bracket_type` is `DOUBLE_ELIMINATION`, `SINGLE_ELIMINATION`, `ROUND_ROBIN`, `SWISS`, ... |
| `bracket_label`, `winners_top`, `losers_top`, `global_round`, `global_top_x`, `global_bracket_label` | derived labels for "which stage of the tournament" (e.g. `"総当たり"`, `"Top 8"`). `null` when not derivable |
| `phase_group_id`, `phase_group_start_at`, `wave_id`, `wave`, `wave_start_at` | pool identification: the phase group (pool) and, for pooled events, the wave it was played in |
| `dq`, `cancel` | flags for DQ sets and cancelled sets. Consumers should ignore both |
| `state` | start.gg set state (`3` = completed) |
| `started_at`, `completed_at` | Unix seconds, may be `null` |
| `details` | per-game records (below). Empty when the organiser did not report games |

Per-game record inside `details`:

```json
{"game_id": 39867329, "order_num": 1, "winner_id": 2568072,
 "entrant1_score": null, "entrant2_score": 0, "stage": null,
 "selections": [{"user_id": 2568072, "selection_id": 59643563,
                 "character_id": 1405, "character_name": "Mr. Game & Watch"}]}
```

`selections` carry character picks per user; this is the source of character-usage
statistics.

## Class separation (Japan)

Many Japanese tournaments run "B class" / "C class" brackets for players eliminated
from the main bracket, as extra phases of the same start.gg event. Their sets are
therefore mixed into `matches.json`, and their placements do not appear in
`standings.json`. `scripts/Japan/update_class_data.py` separates them:

### `phases.json`

```json
{"event_id": 1628310, "event_name": "singles tournament", "has_class_phases": true,
 "phases": [{"id": 2291959, "name": "予選", "order": 1, "bracket_type": "ROUND_ROBIN",
             "num_seeds": 48, "is_class": false,
             "phase_groups": [{"id": 3318428, "display": "1"}]}, ...]}
```

`is_class` is set when the phase name matches the class pattern
(`[BCDE]クラス`, `B class`, ...).

### `class_phases/<phase_id>.json`

Raw standings of one class phase, per phase group, plus `played_user_ids` (users who
played at least one set in that group, used to exclude no-shows):

```json
{"event_id": 1628310, "phase_id": 2361991, "phase_name": "Bクラス", "phase_order": 3,
 "bracket_type": "DOUBLE_ELIMINATION", "num_seeds": 24,
 "phase_groups": [{"phase_group_id": 3410328, "display": "1",
                   "standings": [{"placement": 1, "entrant_id": 23967900,
                                  "entrant_name": "BJ999", "user_id": 1847578}, ...],
                   "played_user_ids": [1847578, ...]}]}
```

### `class_phases/<Letter>_virtual/`

One class letter materialised as an event of its own so that consumers can treat it
like any other tournament:

* `attr.json` — copy of the parent event's attributes with `event_name` suffixed
  (`"Singles Tournament / Bクラス"`) and a negative
  `event_id` = `-(parent_event_id * 10 + n)` where `n` is the letter's position in the region's
  `CLASS_LETTERS` plus one (B = 1, C = 2, ...), which cannot collide with real ids; `timestamp` is the
  parent's plus `n` seconds so the class sorts right after its main bracket.
* `standings.json` — a plain list `[{"placement", "user_id"}]` (no `data` wrapper),
  derived from the class phases: each player's deepest class phase and placement there.
* `matches.json` — always an empty list. The class sets are already in the parent's
  `matches.json`, and consumers learn them there; repeating them here would count them twice.

The spsp loader reads these virtual directories as regular tournaments (placement scoring only).
An existing directory is not overwritten (`build_class_virtual_tournaments.py --force` does).

#### Class brackets run on Challonge

The Challonge API allows each app only a small number of requests per month. SPSP therefore has several Challonge apps
and uses one per main tournament; a waitlist item says which app created its bracket (`challonge_app`, 0 when absent), and
the script reads it with that app's client credentials (`CHALLONGE_CLIENT_ID` / `CHALLONGE_CLIENT_SECRET` for app 0,
`CHALLONGE_CLIENT_ID_<n>` / `CHALLONGE_CLIENT_SECRET_<n>` for app n). A bracket whose app has no credentials here stays on
the list with a warning. An HTTP 429 stops the asking for that app only.

The script also asks as little as it can:
a waiting bracket costs one request (the tournament, for its state) and the participants and the matches are read only once
the state is `complete` / `awaiting_review`; and after an HTTP 429 the rest of the run asks nothing (the rate-limit headers
of the 429 are printed).

A bracket is waited for only until 6 hours after its main event ended (`CLOSE_AFTER_HOURS`, counted from start.gg's end
time). The first run after that reads it in full whatever its Challonge state and closes it: it is taken as it stands and
leaves the waitlist, so it is never asked about again (results entered on Challonge later are not picked up). Taken as it
stands = the reported sets, and placements for the players already out (single elimination: lost once; double
elimination: lost twice) as 1 + the players still in + the players out at a later stage — the final placement when only
the last rounds are missing, never a better one. Players still in get no placement. `challonge.json` then carries
`closed_unfinished: true`. A bracket with no set reported, or of a type that cannot be ranked this way (round robin,
swiss), is marked done without being ingested.

If that closing read does not get through (HTTP 429 once the app is out of requests, or errors), it is tried again once
a day (`CLOSE_RETRY_EVERY_HOURS`: about 30 and 54 hours after the main event ended; the runs in between ask nothing), and
only until 72 hours after the main event ended (`DROP_AFTER_HOURS`). From then on it is marked done without a
request and without being ingested, so a bracket that cannot be read does not keep spending the app's requests. Its
results are not in the data; a main event with no date known is never dropped.

A TO can also run a class bracket on Challonge from the SPSP site; the counted ones are listed by
the SPSP Worker (`GET https://spsp.games/api/class_waitlist`). `scripts/common/challonge_classes.py`
writes each one whose Challonge state is `complete` (or `awaiting_review` with every set reported: all
sets are in but the TO has not finalized, so Challonge has no `final_rank` yet; the placements are then computed
from the bracket the way Challonge ranks — checked against Challonge's own final ranks on single elimination with
byes, with a third-place match and double elimination with a grand-final reset — and `challonge.json` carries
`placements_computed: true`; a bracket that cannot be ranked is skipped with a warning) into the same `class_phases/<Letter>_virtual/`
shape (same `event_id` / `timestamp` numbering), plus `challonge.json`: the Challonge source
(`spsp_class_id`, `parent_event_id`, `id`, `url`, `state`, `participants[{challonge_id, name, misc,
user_id, final_rank, seed}]`, `matches[{challonge_id, round, scores, winner_user_id,
loser_user_id}]`). Participants are tied to start.gg players by `misc = "startgg:<user id>"`, set by
the SPSP page; a participant without it is left out of `standings.json` (a start.gg id on two participants
is kept once, with the better placement). A participant marked `startgg:<user id>:nocount` (a player the TO
added who did not play the main event) is always left out of SPSP: not in `standings.json`, not counted in
`num_entrants`, and no set involving them is written to `class_matches.json` (for either side); the other
players keep the placements Challonge gives them. Their ids are recorded in `challonge.json` `nocount_uids`. A participant tied to a start.gg player who did not enter the main event (not in its
`standings.json` / `seeds.json`) and is not marked `:nocount` is left out the same way, with a warning, and recorded
in `not_in_main_uids`: a class bracket is drawn from its main event, so anyone else cannot be verified. A DQ or forfeit is written like a start.gg DQ (`dq: true`, the
loser being the DQ'd player; the build does not learn the set and records the DQ): Challonge has no forfeit flag,
so a set counts as DQ when a score is negative ("0 - -1"), when it is 0-0, when it has no score at all (the set a
participant removed after the start forfeits) or when the loser is marked `states.active: false`. Unlike a start.gg class, the Challonge sets are not in the
parent's `matches.json`; they are written to `class_matches.json` in the virtual directory
(`{"data": [...], "replaces_phase_group_ids": [...]}`), as rows of the same shape as `matches.json` (`source: "challonge"`, start.gg-only fields null, `global_bracket_label` such as
`"B-Winners TOP 8"` / `"B-Losers TOP 6"` and `round_text` `"Grand Final"` / `"Grand Final Reset"`), and the
ranking build reads them as class sets of the parent event, exactly like start.gg class sets. `matches.json`
stays empty, so nothing is counted twice. Known limit: if start.gg later moves the parent event to another
date, the downloader re-creates the event under the new date and drops the old directory, and with it the
Challonge class (it is not re-listed once done).
One class bracket per main event and class: when the same class exists more than once (a start.gg class
phase and a Challonge bracket, or several Challonge brackets), the one that progressed is taken — the most
completed sets (start.gg: the parent's sets in the phase groups of that class; an empty class phase counts 0),
then the most ranked participants; a tie keeps what is already there. The others are marked done without being
ingested, so they leave the waitlist. When a Challonge bracket is taken over a start.gg class, the virtual
directory is replaced and `class_matches.json` lists that class's phase groups in `replaces_phase_group_ids`
(always, even while empty), and the ranking build then leaves those sets of the parent's `matches.json` out.
The decision is made once: a bracket leaves the waitlist when marked done, and `build_class_virtual_tournaments.py`
does not overwrite an existing virtual directory (unless run with `--force`). A bracket deleted on Challonge
(HTTP 404) is also marked done without ingesting. Read with the SPSP Challonge app (OAuth client credentials with the `application:manage` scope, API v2.1
`/application/tournaments/...`): it sees every bracket created through the app (TOs authorise the app with
"Log in with Challonge" on the SPSP site), not brackets created elsewhere. Run by the Japan download workflow (Environment secrets
`CHALLONGE_CLIENT_ID` / `CHALLONGE_CLIENT_SECRET`);
after the data is pushed, it tells the Worker (`class_done`, secret `SPSP_CLASS_DONE_KEY`). If the TO deleted
the class while it was being ingested, the Worker answers `status: "deleted"`; the directory is removed again
and the removal is pushed.

## Tournaments run on Hivee

`scripts/common/hivee_events.py` reads the tournaments run on [Hivee](https://hivee.jp) from its public API
(https://hivee.jp/api/v1/docs.md) with a partner key, and writes them in the formats above. Run by the Japan download
workflow (Environment secret `HIVEE_PARTNER_KEY`, nothing happens without it), on the same cycle as start.gg: the quick run
(every 15 minutes, `--quick`) takes events that ended in the last 24 hours and of which nothing is written yet; the regular
run (every 3 hours) reads the events of the last 14 days again.

**Which tournaments.** Public, offline singles events that have ended and whose organiser left "provide the results to SPSP"
on. The setting is per program (a Hivee event holds programs: a pool stage, a final bracket, a B bracket, ...).
Rating battles are never provided. The scheduled runs take only events that start on `FIRST_DAY` (2026-12-09, JST) or
later; older events only a run by hand with `--since YYYY-MM-DD` (workflow input `hivee_since`). A bracket is left out
when fewer than two of its placed players are tied to start.gg. A pool stage whose final is not provided is not a tournament of its own.

**What is written.**

* Each final bracket is one event. The pools that feed it are earlier phases of the same event, and the standings are the
  combined ones. `attr.json` has `source: "hivee"`, an absolute `url` (always on `https://hivee.jp/`) and `restricted`
  (`true` makes `derive.py` set `names.restricted_ename`). The venue is its name and prefecture only.
* A lower bracket is a class bracket of its main event: `class_phases/<Letter>_virtual/` in the shape described under
  "Class brackets run on Challonge" (`class_matches.json`, rows with `source: "hivee"`), with `hivee.json`
  (`hivee_event_id`, `hivee_program_id`, `url`, `parent_event_id`, `auto_links`) in place of `challonge.json`. Its `attr.json`
  has the Hivee event's `url` (the class page links to Hivee). The main event can also be a
  start.gg event, when the entrants on Hivee were taken from it (`startgg_event_slug`); that event must start within 2 days
  of the Hivee event and at least half of the class's linked players must have entered it. Players who did not enter the
  main event are left out, and a class that start.gg or Challonge already provides is kept. A class entrant with no start.gg
  link on Hivee at all is tied to a player of the main event nobody linked, by the same Discord account (verified by OAuth on
  Hivee), else the same name (the gamer tag without the sponsor prefix, letters and digits, case folded), else the same X
  account (entered by the player, not verified); a key that fits
  two players, or a player two entrants fit, ties nobody. A link of the entrant's own is never replaced, also when it was
  left out. What was tied is kept in `auto_links` (Hivee participant id → start.gg user id, no names) and stays on later runs
  while that player is still free.
* A Hivee event that is only a class (named "… Bクラス", or holding nothing but a class bracket) without
  `startgg_event_slug` goes under the start.gg event found by its date (± 1 day) and name: every number of the Hivee title
  ("#611.5" is one number) is in the start.gg tournament name and its letters are part of it; exactly one tournament, and
  in it one event that is not doubles or teams (the singles one if there are several), must match, and at least 80 % of
  its linked players must have entered that event. Once written it stays under that event. It is never a tournament of
  its own; until a start.gg event matches, it waits.
* `manual/hivee_parents.json` (`{"<Hivee program id or event id>": <start.gg event_id>}`, set by hand) puts a class under
  that start.gg event, before `startgg_event_slug` and the name; nothing more is checked.
* A bracket whose standings are complete is taken even when "ended" was not pressed on Hivee (the event is past its end
  time). One not finished 6 hours after its event ended is taken as it stands, as the Challonge classes: the placed players
  and the reported sets, with `closed_unfinished: true` (in `attr.json` of a main event, in `hivee.json` of a class); it is
  taken again on every run while in the 14-day window, so more results or a later finish replace it. One ingested finished and
reopened keeps what it had.
* A bracket still waiting for an event to go under 6 hours after its event ended counts as a warning. A program whose
  standings answer 404 waits too; only a 404 on the event itself means it is gone.

**Ranking.** Being written here does not put an event in the ranking: the build (spsp-build `HIVEE_RATED_SINCE`) reads
Hivee events and classes only from the time set there, by the start of the event (a class: of its main event).

**Sets.** A DQ on Hivee is written as on start.gg (`dq: true`, loser score -1), and so is a set with an invalid score, with
`invalid_score: true`: a negative score, a winner's score above 5 (`MAX_GAME_WINS`), or a one-game win (1-0) in a round
where another set was won with 2 games or more, as organisers entered for a no-show before Hivee had DQs.

**Players.** A player has a `user_id` only when they linked their start.gg account on Hivee themselves (OAuth). Everyone else
is `null` in `standings.json`, `seeds.json` and `matches.json`, and their name is not written: this repository is public
and keeps its history. `validate_data.py` therefore does not treat missing ids as an error on these events. A start.gg
account linked by two entrants of one bracket counts as not linked. Character picks are not written (Hivee records them
per set, not per game).

**Ids.** `hivee.jsonl` has one line per ingested program:
`{"hivee_program_id", "hivee_event_id", "tournament_id", "event_id", "starts_at", "path"}` (and `missing_since`, below).
`tournament_id` and `event_id` count up from 100000001, far above start.gg's, and are never reused. A class bracket has
`null` there (its id comes from the main event, as for every class). `path` is `null` once the event was removed. Do not
edit or delete lines. The scripts that ask start.gg about what is on disk (`backfill_tournament_images.py`,
`update_class_data.py`) leave these events alone.

**Corrections and removal.** The regular run writes only files whose content changed, so corrections on Hivee within 14 days
are picked up (later ones only by a run by hand with `--since`). A program no longer provided (switched off, made private,
cancelled) gets `missing_since` and is removed only if still missing two hours later; an event reopened on Hivee (not
`ended`) is kept as it is. Nothing is removed when the listing is empty or three or more events would go in one run (a run by
hand with `--allow-withdraw` does it). A directory is removed only while it is still this script's (`hivee.json` of that
program, or `attr.json` with `source: "hivee"` and that `event_id`): what start.gg or Challonge wrote there since is left.

## `derived.json`

Written by `scripts/common/derive.py` for every event directory (virtual class events
included). It holds the judgements that consumers used to re-derive from the raw files;
the rules are in the region module (`scripts/Japan/classify.py` on the `data-Japan` branch; region modules are not on `main`) and `classifier_version` records which rule
set produced the file. The file is a sidecar: raw files are never rewritten, and it is
rewritten only when its content changes (so its mtime is stable). When `classify.py`
changes, bump `CLASSIFIER_VERSION` and run `derive.py --region Japan --all`.

```json
{
  "classifier_version": 1,
  "event_id": 1628310, "tournament_name": "Victoire #1", "event_name": "singles tournament", "num_entrants": 48,
  "is_class_virtual": false, "parent_event_id": null, "class_letter": null,
  "results": {"n_standings": 48, "min_placement": 1, "has_de_phase": true, "has_gf_recorded": null},
  "is_1on1": true, "not_1on1_reason": null,
  "names": {"special_rules": false, "uchi": false, "non_serious": false, "restricted_tname": false,
            "restricted_ename": false, "lower_class": false, "pre": false, "smapa": false,
            "force_weekday": false, "smacomi": false},
  "calendar": {"date": "2026-08-09", "end_date": "2026-08-09", "is_weekend_real": true, "is_force_weekend_period": false},
  "class_bracket": {"all_phases_class": false, "phase_group_ids": [3410328]},
  "place": {"prefecture": "愛知県"},
  "naming": {"series": "Victoire", "series_number": 1, "award_label": "Victoire",
             "individual_label": "Victoire#1", "cancelled": false, "test_page": false}
}
```

| Key | Meaning |
|---|---|
| `is_1on1`, `not_1on1_reason` | whether the event is a singles 1-on-1 event (doubles, crews, squad strike, character-limited, casual, online and test events are excluded; an allow-list rescues known false positives). The reason names the rule that excluded it |
| `names.*` | tournament/event-name patterns: `special_rules` (random-character, crew, doubles, ...), `uchi` (private / invitational), `non_serious` (= either), `restricted_tname` / `restricted_ename` (entry-restricted series, matched on the tournament name and the event name separately so consumers can apply the "restriction belongs to the restricted sibling event" rule), `lower_class` (B/C class naming), `pre` (preliminary), `smapa`, `force_weekday` (series treated as weekday events even on weekends), `smacomi` (上野スマコミ; consumers apply the entrant-count threshold) |
| `calendar` | dates in JST; `is_weekend_real` = any day of the event is a weekend or Japanese holiday; `is_force_weekend_period` = the event overlaps Obon (8/13-15) or the year-end break (12/26-1/5) |
| `results` | facts from `standings.json` / `matches.json`: number of standings rows with a user, best placement present, whether any completed set belongs to a double-elimination phase, and the `has_gf_recorded` backfill flag |
| `class_bracket` | phase-group ids of the class brackets inside the event (empty when the whole event is a class bracket) |
| `is_offline` | copy of `attr.offline` (start.gg's `isOnline`). The ranking build skips events where this is `false`; the name-based `is_1on1` does not look at it |
| `naming` | labels derived from the tournament name: `series` (series name with numbering and subtitles stripped), `series_number` (the Nth edition), `award_label` (key that groups a series into one achievement badge), `individual_label` (same normalisation but keeping the number, for large events), `cancelled` (the name says cancelled or postponed), `test_page` (a test/verification page). Rules in `scripts/Japan/naming.py`, which also holds `community_series()` (merging sibling series of one community) and, in `scripts/Japan/country.py`, the country name table used for display and for the overseas tag |
| `place.prefecture` | prefecture (kanji) of the venue, from the address, the city, or the free-text address via the resolver in `scripts/Japan/prefecture.py`; `null` outside Japan or when unresolvable |

These are facts about the data. How they are combined (weekday handling for small
events, minimum entrant counts, level filters) is up to the consumer.

## `users_derived.jsonl`

Generated by `derive.py` from `users.jsonl` (never edited by hand). One line per player
whose start.gg country is Japan and who filled in a city:

```json
{"user_id": 1787719, "prefecture": "兵庫県", "prefecture_reason": "pref_kanji"}
```

`prefecture` is `null` when the free text cannot be resolved to exactly one prefecture;
`prefecture_reason` names the rule that matched (or why it failed: `ambig_muni`,
`unmatched`, ...). The resolver and its municipality master (総務省 codes, kanji / kana /
romaji) live in `scripts/Japan/prefecture.py` and `scripts/Japan/resources/`.

## `manual/` (hand-maintained)

Tables that people maintain. They are region data, so they live on the data branch and
are committed like any other data change. Nothing regenerates them.

| File | Contents | Consumers |
|---|---|---|
| `user_merges.json` | `{"merges": [{"old": <uid>, "new": <uid>, "note": "..."}]}` — duplicate start.gg accounts folded into the canonical account. Chains (A→B, B→C) are allowed; readers resolve them | spsp build (standings and sets are rewritten before learning); seed tool via `site/data/user_merges.json` |
| `overseas_manual.json` | `uids`: overseas players who have no country on start.gg; `jp_uids`: players registered abroad who are treated as Japanese (joke countries, foreigners living in Japan) | spsp `build_overseas_json.py` (overseas tag = country ≠ Japan among ranked players ∪ `uids` without country − `jp_uids` − long-term residents) |
| `awaiting_resume.json` | `{"events": [{"event_id", "name", "added", "note"}]}` — events interrupted (weather, venue) and resuming later. `download.py --awaiting-file` re-fetches them every run until a winner exists; the build uses partial results meanwhile | download.py, spsp build (`spsp/cli/awaiting_resume.py --list/--add/--prune` edits it) |

## Other outputs

* `upcoming.json` (from `fetch_upcoming.py`) is not stored in this repository. Shape:
  `{"generated_at", "country_code", "lookahead_days", "count", "tournaments": [{tournament_id, tournament_slug, tournament_name, start_at, end_at, is_online, city, venue_name, country_code, num_attendees, url, events: [{event_id, event_slug, event_name, num_entrants, type, start_at}]}]}`.
* `failed_events.log` (cwd of the downloader) lists events that failed after all
  retries, one per line, for the operator to re-run.
