"""hivee_events: Hivee tournaments → event files (no network)."""
import contextlib
import copy
import datetime as dt
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import requests

from scripts.common import clock, derive, hivee_events as hv
from scripts.common.fix import validate_data

CLS = SimpleNamespace(CLASS_LETTERS=("B", "C", "D", "E"),
                      class_virtual_event_name=lambda name, letter: f"{name} / {letter}クラス",
                      class_letter=lambda name: name[0] if name[1:].startswith("クラス") else None)
NOW = 1796688000          # 2026-12-08T00:00:00Z
EVENT = "data/startgg/Japan/events/2026/12/05/Weekly_#1"


def program(pid, title, fmt, feeder=None, rank=(1, None), slug=None):
    return {"id": pid, "title": title, "content": "smash_sp", "format": fmt,
            "entry_mode": "startgg" if slug else "progression" if feeder else "auto",
            "feeder": {"program_id": feeder, "rank_from": rank[0], "rank_to": rank[1]} if feeder else None,
            "startgg_event_slug": slug, "pool_count": 1, "state": "ended",
            "starts_at": None, "ends_at": None, "started_at": None, "ended_at": None}


def match(pid, bracket, round_, number, a, b, score=(2, 0), pool=1, **over):
    winner = a if score[0] > score[1] else b
    return {"id": f"{pid}-{bracket}-{round_}-{number}", "program_id": pid, "bracket": bracket, "round": round_,
            "round_label": "準決勝", "match_number": number, "pool": pool, "state": "completed", "winner_id": winner,
            "slots": [{"participant_id": a, "display_name": f"name-{a}", "score": score[0]},
                      {"participant_id": b, "display_name": f"name-{b}", "score": score[1]}],
            "is_draw": False, "dq": {"participant_id": None, "both": False},
            "started_at": "2026-12-05T05:00:00+00:00", "ended_at": "2026-12-05T05:10:00Z", **over}


def standings(pid, places, phases=None, complete=True):
    """places: {participant: placement}."""
    phases = phases or [pid]
    return {"program_id": pid, "complete": complete, "combined": len(phases) > 1,
            "phases": [{"program_id": p, "title": p} for p in phases],
            "rows": [{"placement": n, "participant_id": p, "display_name": f"name-{p}"} for p, n in places.items()]}


def entrant(p, uid, seeds, team=False):
    return {"id": p, "display_name": f"name-{p}", "is_team": team, "startgg_user_id": uid,
            "programs": [{"program_id": pid, "seed": seed, "disqualified": False} for pid, seed in seeds.items()]}


def double_elim_4(pid, p1, p2, p3, p4):
    return [match(pid, "winners", 1, 1, p1, p4), match(pid, "winners", 1, 2, p2, p3), match(pid, "winners", 2, 1, p1, p2),
            match(pid, "losers", 1, 1, p3, p4), match(pid, "losers", 2, 1, p2, p3),
            match(pid, "grand_final", 1, 1, p1, p2, (1, 3)), match(pid, "grand_final", 2, 1, p1, p2, (3, 1))]


class FakeApi:
    """GET responses built from a list of events (see weekly())."""

    def __init__(self, *events):
        self.data = {e["event"]["id"]: e for e in events}
        self.broken: set[str] = set()

    def events(self, starts_after):
        self.starts_after = starts_after
        return [{**{k: v for k, v in d["event"].items() if k != "programs"},
                 "programs": [{"id": p["id"], "title": p["title"]} for p in d["event"]["programs"] if p["id"] in d["provided"]]}
                for d in self.data.values()]

    def get(self, path, **params):
        kind, eid, *rest = path.strip("/").split("/")
        if kind == "programs":
            return {"data": next(d["standings"][eid] for d in self.data.values() if eid in d["standings"])}
        if eid in self.broken:
            raise requests.ConnectionError("secret text")
        return {"data": self.data[eid][rest[0] if rest else "event"]}


def weekly():
    """Pools (provided) → a 4-player final and a B bracket for the rest. p6 and p8 did not link start.gg."""
    uid = {f"p{i}": 1000 + i for i in range(1, 9) if i not in (6, 8)}
    programs = [program("rr", "予選", "round_robin"),
                program("final", "決勝トーナメント", "double_elim", "rr", (1, 4)),
                program("b", "Bトーナメント", "single_elim", "rr", (5, None))]
    entrants = [entrant(f"p{i}", uid.get(f"p{i}"), {"rr": i, ("final" if i <= 4 else "b"): (i - 1) % 4 + 1}) for i in range(1, 9)]
    matches = ([match("rr", "main", 1, 1, "p1", "p5"), match("rr", "main", 1, 2, "p2", "p6"),
                match("rr", "main", 1, 1, "p3", "p7", pool=2), match("rr", "main", 1, 2, "p4", "p8", pool=2)]
               + double_elim_4("final", "p1", "p2", "p3", "p4")
               + [match("b", "main", 1, 1, "p5", "p8"), match("b", "main", 1, 2, "p6", "p7", (0, 2)),
                  match("b", "main", 2, 1, "p5", "p7", (2, 1))])
    return {
        "event": {"id": "ev1", "url": "https://hivee.jp/events/weekly-1", "title": "Weekly #1", "status": "published",
                  "progress": "ended", "starts_at": "2026-12-05T04:00:00+00:00", "ends_at": "2026-12-05T10:00:00+00:00",
                  "venue_type": "offline", "venue": "HIVE Square", "venue_address": "東京都渋谷区宇田川町1-1", "country": "jp",
                  "prefecture": "tokyo", "prefecture_name": "東京都", "cover_image_url": None, "eligibility": "open",
                  "community": {"id": "c1", "handle": "weekly", "name": "Weekly", "icon_url": "https://img.example/icon.png"},
                  "programs": programs},
        "provided": {"rr", "final", "b"},
        "entrants": entrants, "matches": matches,
        "standings": {"rr": standings("rr", {f"p{i}": i for i in range(1, 9)}),
                      "final": standings("final", {f"p{i}": i for i in range(1, 9)}, ["rr", "final"]),
                      "b": standings("b", {"p5": 1, "p7": 2, "p6": 3, "p8": 3})}}


def user_node(uid):
    return {"id": uid, "genderPronoun": None, "discriminator": f"d{uid}", "location": None, "authorizations": None,
            "player": {"id": uid + 1, "gamerTag": f"tag{uid}", "prefix": None}}


class PlanTests(unittest.TestCase):
    def plan(self, programs, st, provided=None, event_title=None):
        return hv.plan_units(programs, provided or {p["id"] for p in programs}, st, CLS.CLASS_LETTERS, event_title)

    def units(self, plan):
        return [(u.program["id"], [p["id"] for p in u.phases], u.letter, u.parent_program_id) for u in plan.units]

    def test_pools_final_and_lower_bracket(self):
        d = weekly()
        plan = self.plan(d["event"]["programs"], d["standings"])
        self.assertEqual(self.units(plan), [("final", ["rr", "final"], None, None), ("b", ["b"], "B", "final")])

    def test_class_event_without_a_startgg_event_is_not_a_tournament(self):
        # "GGSMASH93 Bクラス" with one program "トーナメント" (2026-12-17): the B class of a start.gg tournament
        programs = [program("t", "トーナメント", "double_elim")]
        st = {"t": standings("t", {"p1": 1, "p2": 2})}
        plan = self.plan(programs, st, event_title="GGSMASH93 Bクラス")
        self.assertEqual([(u.letter, u.by_name) for u in plan.units], [("B", True)])
        self.assertEqual([(u.letter, u.by_name) for u in self.plan(programs, st, event_title="GGSMASH93").units], [(None, False)])
        # "上野スマコミ#611（Bクラス）" / "Bクラストーナメント": a class bracket and nothing else
        programs = [program("b", "Bクラス", "single_elim")]
        st = {"b": standings("b", {"p1": 1, "p2": 2})}
        self.assertEqual([(u.letter, u.by_name) for u in self.plan(programs, st).units], [("B", True)])
        # an event of its own that also runs a B bracket keeps its main bracket
        d = weekly()
        plan = self.plan(d["event"]["programs"], d["standings"], event_title="Weekly #1 (Bトーナメントあり)")
        self.assertEqual([u.letter for u in plan.units], [None, "B"])

    def test_pools_alone_are_not_a_tournament(self):
        # pools and a B bracket provided, the final switched off: the pools are not a tournament (and B has no main)
        d = weekly()
        plan = self.plan(d["event"]["programs"], d["standings"], {"rr", "b"})
        self.assertEqual(plan.units, [])
        self.assertIn("not provided", dict((p["id"], w) for p, w in plan.skipped)["rr"])

    def test_pools_are_a_phase_also_without_combined_standings(self):
        d = weekly()
        d["standings"]["final"] = standings("final", {f"p{i}": i for i in range(1, 5)})       # combined: false
        plan = self.plan(d["event"]["programs"], d["standings"])
        self.assertEqual(self.units(plan), [("final", ["rr", "final"], None, None), ("b", ["b"], "B", "final")])

    def test_a_stage_that_is_not_provided_is_not_a_phase(self):
        d = weekly()
        plan = self.plan(d["event"]["programs"], d["standings"], {"final"})
        self.assertEqual(self.units(plan), [("final", ["final"], None, None)])

    def test_rating_battle_is_never_taken(self):
        programs = [program("mm", "レート戦", "matchmaking"), program("final", "決勝", "double_elim", "mm", (1, 4))]
        st = {"mm": standings("mm", {"p1": 1}), "final": standings("final", {"p1": 1}, ["mm", "final"])}
        self.assertEqual(self.units(self.plan(programs, st)), [("final", ["final"], None, None)])

    def test_lower_bracket_without_a_letter_gets_the_next_free_one(self):
        programs = [program("pool", "予選", "round_robin"), program("final", "決勝", "double_elim", "pool", (1, 4)),
                    program("low", "下位トーナメント", "single_elim", "pool", (9, None)),
                    program("b", "Bトナメ", "single_elim", "pool", (5, 8))]
        st = {p["id"]: standings(p["id"], {"p1": 1}) for p in programs}
        st["final"] = standings("final", {"p1": 1}, ["pool", "final"])
        self.assertEqual([(u.program["id"], u.letter) for u in self.plan(programs, st).units],
                         [("final", None), ("b", "B"), ("low", "C")])

    def test_third_place_program_is_not_a_class(self):
        programs = [program("final", "決勝", "single_elim"), program("third", "3位決定戦", "single_elim", "final", (3, 4))]
        plan = self.plan(programs, {p["id"]: standings(p["id"], {"p1": 1}) for p in programs})
        self.assertEqual([u.program["id"] for u in plan.units], ["final"])
        self.assertEqual([p["id"] for p, _ in plan.skipped], ["third"])

    def test_class_drawn_from_the_main_bracket_itself(self):
        programs = [program("main", "本戦", "double_elim"), program("b", "Bトーナメント", "single_elim", "main", (9, None))]
        plan = self.plan(programs, {p["id"]: standings(p["id"], {"p1": 1}) for p in programs})
        self.assertEqual(self.units(plan), [("main", ["main"], None, None), ("b", ["b"], "B", "main")])

    def test_bracket_from_start_gg_needs_a_letter(self):
        programs = [program("b", "Bトーナメント", "single_elim", slug="tournament/x/event/y"),
                    program("top", "決勝", "single_elim", slug="tournament/x/event/y")]
        plan = self.plan(programs, {p["id"]: standings(p["id"], {"p1": 1}) for p in programs})
        self.assertEqual([(u.program["id"], u.letter, u.startgg_slug) for u in plan.units], [("b", "B", "tournament/x/event/y")])
        self.assertEqual([p["id"] for p, _ in plan.skipped], ["top"])

    def test_title_letter(self):
        for title, want in (("Bトーナメント", "B"), ("Ｃトナメ", "C"), ("トーナメントD", "D"), ("Bクラス", "B"), ("e bracket", "E"),
                            ("決勝トーナメント", None), ("Sub tournament", None), ("決勝トーナメントA", None), ("本戦", None),
                            ("トーナメントby運営", None), (None, None), ("GGSMASH93 Bクラス", "B"), ("（Ｂクラス）", "B"),
                            ("High Class Tournament", None), ("World Class", None), ("Big Class", None),
                            ("スマブラトーナメント E-sports cup", None), ("C class", "C")):
            self.assertEqual(hv.title_letter(title), want, title)


class SetTests(unittest.TestCase):
    def rows(self, matches, fmt="double_elim", n=4, links=None):
        p = program("x", "本戦", fmt)
        entrants = [entrant(f"p{i}", None, {"x": i}) for i in range(1, n + 1)]
        links = links if links is not None else {f"p{i}": 1000 + i for i in range(1, n + 1)}
        return hv.mark_invalid(hv.build_matches_v2(hv.set_nodes(hv.Unit(p, [p]), 7, matches, entrants, links), {})["data"])

    def test_double_elimination_rounds_are_start_gg_ones(self):
        rows = self.rows(double_elim_4("x", "p1", "p2", "p3", "p4"))
        self.assertEqual([(m["round"], m["round_text"], m["global_bracket_label"]) for m in rows], [
            (1, "Winners Semi-Final", "Winners TOP 4"), (1, "Winners Semi-Final", "Winners TOP 4"),
            (2, "Winners Final", "Winners TOP 2"),
            (-1, "Losers Semi-Final", "Losers TOP 4"), (-2, "Losers Final", "Losers TOP 3"),
            (3, "Grand Final", "Winners TOP 2"), (3, "Grand Final Reset", "Winners TOP 2")])
        self.assertEqual((rows[5]["winner_id"], rows[5]["winner_score"], rows[5]["loser_score"]), (1002, 3, 1))
        self.assertTrue(all(m["phase_bracket_type"] == "DOUBLE_ELIMINATION" and m["state"] == 3 for m in rows))
        self.assertEqual(rows[0]["completed_at"] - rows[0]["started_at"], 600)

    def test_single_elimination_with_third_place(self):
        rows = self.rows([match("x", "main", 1, 1, "p1", "p4"), match("x", "main", 1, 2, "p2", "p3"),
                          match("x", "main", 2, 1, "p1", "p2"), match("x", "third_place", 1, 1, "p3", "p4")], "single_elim")
        self.assertEqual([(m["round"], m["round_text"]) for m in rows],
                         [(1, "Semi-Final"), (1, "Semi-Final"), (2, "Final"), (3, "3rd Place Tiebreak")])

    def test_round_robin(self):
        rows = self.rows([match("x", "main", 3, 1, "p1", "p2", pool=2)], "round_robin")
        self.assertEqual((rows[0]["round_text"], rows[0]["phase"], rows[0]["global_bracket_label"]), ("Round 3", "2", "総当たり"))

    def test_an_invalid_score_is_a_dq(self):
        # before Hivee had DQs: a negative score, a huge margin, or a short score entered for a player who did not show
        rows = self.rows([match("x", "winners", 1, 1, "p1", "p8", (0, -1)), match("x", "winners", 1, 2, "p2", "p7", (2, 0)),
                          match("x", "winners", 1, 3, "p3", "p6", (2, 1)), match("x", "winners", 1, 4, "p4", "p5", (1, 0)),
                          match("x", "winners", 2, 1, "p1", "p2", (99, 0)), match("x", "winners", 2, 2, "p3", "p4", (2, 0))],
                         fmt="single_elim", n=8)
        self.assertEqual([(r["dq"], r["winner_score"], r["loser_score"], r.get("invalid_score", False)) for r in rows],
                         [(True, 0, -1, True), (False, 2, 0, False), (False, 2, 1, False), (True, 0, -1, True),
                          (True, 0, -1, True), (False, 2, 0, False)])
        # a 2-0 next to a 3-2 is not short (only a one-game win is)
        rows = self.rows([match("x", "winners", 1, 1, "p1", "p4", (3, 2)), match("x", "winners", 1, 2, "p2", "p3", (2, 0))])
        self.assertFalse(any(r["dq"] for r in rows))
        # a 1-0 where every set of the round is 1-0 (first to 1) is played
        rows = self.rows([match("x", "winners", 1, 1, "p1", "p4", (1, 0)), match("x", "winners", 1, 2, "p2", "p3", (1, 0))])
        self.assertFalse(any(r["dq"] for r in rows))

    def test_dq_is_marked_like_start_gg(self):
        rows = self.rows([match("x", "winners", 1, 1, "p1", "p4", (1, 0), dq={"participant_id": "p4", "both": False})])
        self.assertEqual((rows[0]["dq"], rows[0]["winner_id"], rows[0]["winner_score"], rows[0]["loser_score"]), (True, 1001, 0, -1))

    def test_sets_nobody_won_are_left_out_and_ids_do_not_move(self):
        ms = [match("x", "winners", 1, 1, "p1", "p4", winner_id=None, is_draw=True),
              match("x", "winners", 1, 2, "p2", None),
              match("x", "winners", 1, 3, "p1", "p3", state="ready", winner_id=None),
              match("x", "winners", 1, 4, "p1", "p3", winner_id=None, dq={"participant_id": None, "both": True}),
              match("x", "winners", 1, 5, "p2", "p3")]
        self.assertEqual([m["match_id"] for m in self.rows(ms)], [70005])
        self.assertEqual([m["match_id"] for m in self.rows(list(reversed(ms)))], [70005])

    def test_players_without_a_link_have_no_id_and_no_name(self):
        rows = self.rows([match("x", "winners", 1, 1, "p1", "p4")], links={"p1": 1001})
        self.assertEqual((rows[0]["winner_id"], rows[0]["loser_id"]), (1001, None))
        self.assertNotIn("name-", json.dumps(rows))


class NameTests(unittest.TestCase):
    def test_safe_name(self):
        for title, want in (("渋谷\"達\" #150 B/C", "渋谷-達-_#150_B-C"), ("..", "_" + "_"), (".", "_"), ("", "_"), ("a\n::error::b", "a_--error--b"),
                            ("Last Chance.", "Last_Chance_")):
            self.assertEqual(hv.safe_name(title), want, repr(title))
        self.assertLessEqual(len(hv.safe_name("あ" * 300).encode()), 180)


class RunTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(tmp.name)
        self.now = NOW
        clock.set_now(NOW)
        self.addCleanup(clock.set_now, None)
        first_day = mock.patch.object(hv, "FIRST_DAY", dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc))
        first_day.start()
        self.addCleanup(first_day.stop)
        self.dir = Path("data/startgg/Japan")
        self.dir.mkdir(parents=True)
        (self.dir / "tournaments.jsonl").write_text("", encoding="utf-8")
        (self.dir / "users.jsonl").write_text("", encoding="utf-8")
        self.startgg = mock.Mock()
        self.startgg.user.side_effect = user_node

    def run_once(self, api, dry_run=False, **kw):
        out = io.StringIO()
        self.store = hv.Store("Japan", dry_run)
        with contextlib.redirect_stdout(out):
            self.assertEqual(hv.run(api, self.store, self.startgg, CLS, 14, **kw), 0)
        return out.getvalue()

    def run_gone(self, api, **kw):
        """Two regular runs MISSING_GRACE apart: what is missing in both is removed."""
        first = self.run_once(api, **kw)
        self.now += hv.MISSING_GRACE
        clock.set_now(self.now)
        return first + self.run_once(api, **kw)

    def load(self, path):
        return json.loads(Path(path).read_text(encoding="utf-8"))

    def lines(self, name):
        return [json.loads(x) for x in (self.dir / name).read_text(encoding="utf-8").splitlines()]

    def files(self):
        return sorted(p.as_posix() for p in (self.dir / "events").rglob("*") if p.is_file()) if (self.dir / "events").exists() else []

    def test_main_event_and_its_class(self):
        api = FakeApi(weekly())
        self.run_once(api)
        self.assertEqual(api.starts_after, "2026-11-24T00:00:00Z")
        main = f"{EVENT}/決勝トーナメント"
        attr = self.load(f"{main}/attr.json")
        self.assertEqual((attr["event_id"], attr["tournament_name"], attr["event_name"], attr["num_entrants"], attr["url"]),
                         (100000001, "Weekly #1", "決勝トーナメント", 8, "https://hivee.jp/events/weekly-1"))
        self.assertEqual((attr["source"], attr["restricted"], attr["place"]["city"], attr["place"]["venue_address"]),
                         ("hivee", False, "東京都", None))
        st = self.load(f"{main}/standings.json")["data"]
        self.assertEqual([(r["placement"], r["user_id"]) for r in st],
                         [(1, 1001), (2, 1002), (3, 1003), (4, 1004), (5, 1005), (6, None), (7, 1007), (8, None)])
        self.assertEqual(self.load(f"{main}/seeds.json")["data"][0], {"seed_num": 1, "user_id": 1001})
        sets = self.load(f"{main}/matches.json")["data"]
        self.assertEqual([m["phase_name"] for m in sets], ["予選"] * 4 + ["決勝トーナメント"] * 7)
        self.assertEqual(self.lines("tournaments.jsonl"), [
            {"tournament_id": 100000001, "name": "Weekly #1",
             "events": [{"event_id": 100000001, "event_name": "決勝トーナメント", "path": main}], "version": "1.0"}])
        self.assertEqual(self.lines("tournament_images.jsonl")[0]["url"], "https://img.example/icon.png")
        self.assertEqual({u["user_id"] for u in self.lines("users.jsonl")}, {1001, 1002, 1003, 1004, 1005, 1007})

        vdir = f"{main}/class_phases/B_virtual"
        self.assertEqual(self.load(f"{vdir}/attr.json")["event_id"], -1000000011)
        self.assertEqual(self.load(f"{vdir}/standings.json"), [{"placement": 1, "user_id": 1005}, {"placement": 2, "user_id": 1007}])
        self.assertEqual(self.load(f"{vdir}/matches.json"), [])
        cm = self.load(f"{vdir}/class_matches.json")
        self.assertEqual([(m["winner_id"], m["loser_id"], m["global_bracket_label"], m["source"]) for m in cm["data"]],
                         [(1005, 1007, "B-Winners TOP 2", "hivee")])
        everything = "".join(Path(f).read_text(encoding="utf-8") for f in self.files())
        self.assertNotIn("name-", everything)         # no display name from Hivee anywhere
        self.assertNotIn("宇田川町", everything)

    def test_output_passes_the_data_checks(self):
        self.run_once(FakeApi(weekly()))
        errors, _ = validate_data.validate_event_dir(Path(f"{EVENT}/決勝トーナメント"))
        self.assertEqual(errors, [])

    def test_second_run_changes_nothing(self):
        self.run_once(FakeApi(weekly()))
        before = {f: (Path(f).stat().st_mtime_ns, Path(f).read_bytes()) for f in self.files()}
        index = {n: (self.dir / n).read_bytes() for n in ("tournaments.jsonl", "users.jsonl", "hivee.jsonl", "tournament_images.jsonl")}
        self.startgg.user.reset_mock()
        self.assertIn("files changed 0,", self.run_once(FakeApi(weekly())))
        self.assertEqual(before, {f: (Path(f).stat().st_mtime_ns, Path(f).read_bytes()) for f in self.files()})
        self.assertEqual(index, {n: (self.dir / n).read_bytes() for n in index})
        self.startgg.user.assert_not_called()

    def test_dry_run_writes_nothing(self):
        before = {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()}
        self.run_once(FakeApi(weekly()), dry_run=True)
        self.assertEqual(before, {p: p.read_bytes() for p in self.dir.rglob("*") if p.is_file()})

    def test_a_correction_is_picked_up(self):
        self.run_once(FakeApi(weekly()))
        d = weekly()
        d["standings"]["final"]["rows"][0]["placement"], d["standings"]["final"]["rows"][1]["placement"] = 2, 1
        self.run_once(FakeApi(d))
        self.assertEqual(self.load(f"{EVENT}/決勝トーナメント/standings.json")["data"][0], {"placement": 1, "user_id": 1002})

    def test_switched_off_program_is_removed_and_its_id_is_not_reused(self):
        other = weekly()
        self.rename(other, "ev2", "Other")
        self.run_once(FakeApi(weekly(), other))
        self.assertEqual([t["tournament_id"] for t in self.lines("tournaments.jsonl")], [100000001, 100000002])
        self.assertIn("miss ", self.run_once(FakeApi(weekly())))        # Other is no longer provided: kept once…
        self.assertTrue(any("/Other/" in f for f in self.files()))
        self.run_gone(FakeApi(weekly()))                                 # …and removed when still missing
        self.assertFalse(any("/Other/" in f for f in self.files()))
        self.assertEqual([t["name"] for t in self.lines("tournaments.jsonl")], ["Weekly #1"])
        self.assertEqual([i["tournament_id"] for i in self.lines("tournament_images.jsonl")], [100000001])
        third = weekly()
        self.rename(third, "ev3", "Third")
        self.run_once(FakeApi(weekly(), third))
        self.assertEqual([t["tournament_id"] for t in self.lines("tournaments.jsonl")], [100000001, 100000003])
        self.run_once(FakeApi(weekly(), third, other))     # provided again: the same id as before
        self.assertEqual({t["name"]: t["tournament_id"] for t in self.lines("tournaments.jsonl")},
                         {"Weekly #1": 100000001, "Other": 100000002, "Third": 100000003})

    def test_class_only_switched_off(self):
        self.run_once(FakeApi(weekly()))
        d = weekly()
        d["provided"] = {"rr", "final"}
        self.run_gone(FakeApi(d))
        self.assertFalse(any("class_phases" in f for f in self.files()))
        self.assertTrue(Path(f"{EVENT}/決勝トーナメント/attr.json").exists())

    def test_the_only_provided_event_switched_off(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        # an empty listing removes nothing (more likely an outage on Hivee's side)…
        self.assertIn("nothing removed", self.run_gone(FakeApi()))
        self.assertEqual(self.files(), before)
        # …unless it is confirmed by hand
        self.run_once(FakeApi(), allow_withdraw=True)
        self.assertEqual((self.files(), self.lines("tournaments.jsonl")), ([], []))
        self.assertEqual({r["path"] for r in self.lines("hivee.jsonl")}, {None})

    def test_many_events_gone_at_once_are_held(self):
        evs = [weekly()]
        for i in range(2, 6):
            e = weekly()
            self.rename(e, f"ev{i}", f"T{i}")
            evs.append(e)
        self.run_once(FakeApi(*evs))
        before = self.files()
        out = self.run_gone(FakeApi(evs[0], evs[1]))          # 3 of 5 gone at once
        self.assertIn("3 events are no longer listed", out)
        self.assertEqual(self.files(), before)
        self.run_gone(FakeApi(*evs[:4]))                       # 1 gone: removed as usual
        self.assertFalse(any("/T5/" in f for f in self.files()))
        self.assertTrue(any("/T4/" in f for f in self.files()))

    def test_quick_takes_only_new_events_that_just_ended(self):
        clock.set_now(1796551200)       # 2026-12-06T10:00:00Z, 24 h after weekly() ended
        api = FakeApi(weekly())
        self.run_once(api, quick=True)
        self.assertEqual(api.starts_after, "2026-12-04T10:00:00Z")
        self.assertTrue(Path(f"{EVENT}/決勝トーナメント/attr.json").exists())
        # ingested: the next quick run reads only the listing
        api = FakeApi(weekly())
        api.get = mock.Mock(side_effect=AssertionError("read"))
        self.assertIn("warnings 0", self.run_once(api, quick=True))
        api.get.assert_not_called()
        # removes nothing, and leaves events that ended earlier to the regular run
        before = self.files()
        self.run_once(FakeApi(), quick=True)
        self.assertEqual(self.files(), before)
        clock.set_now(1796551200 + 3600)
        other = weekly()
        self.rename(other, "ev2", "Other")
        self.run_once(FakeApi(weekly(), other), quick=True)
        self.assertFalse(any("/Other/" in f for f in self.files()))

    def test_quick_and_since_do_not_go_together(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            hv.main(["--region", "Japan", "--quick", "--since", "2026-12-01"])

    def test_reopened_event_stays(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        d = weekly()
        d["event"]["progress"] = "live"        # the organiser reopened it to correct a result
        self.run_gone(FakeApi(d))
        self.assertEqual(self.files(), before)

    def test_a_directory_written_by_something_else_is_never_removed(self):
        self.run_once(FakeApi(weekly()))
        vdir = Path(f"{EVENT}/決勝トーナメント/class_phases/B_virtual")
        # Challonge took the class over (challonge_classes removes the directory and writes its own)
        for f in vdir.iterdir():
            f.unlink()
        (vdir / "attr.json").write_text("{}", encoding="utf-8")
        (vdir / "challonge.json").write_text("{}", encoding="utf-8")
        out = self.run_gone(FakeApi(weekly()))
        self.assertIn("already comes from", out)
        self.assertEqual(sorted(p.name for p in vdir.iterdir()), ["attr.json", "challonge.json"])
        self.assertTrue(Path(f"{EVENT}/決勝トーナメント/attr.json").exists())

    def test_community_may_be_missing(self):
        d = weekly()
        d["event"]["community"] = None
        self.assertIn("warnings 0", self.run_once(FakeApi(d)))
        self.assertEqual(self.lines("tournament_images.jsonl")[0]["url"], None)

    def test_one_account_linked_twice(self):
        d = weekly()
        d["entrants"][1]["startgg_user_id"] = 1001        # p2 linked the account p1 linked
        out = self.run_once(FakeApi(d))
        self.assertIn("linked by more than one entrant", out)
        st = self.load(f"{EVENT}/決勝トーナメント/standings.json")["data"]
        self.assertEqual([r["user_id"] for r in st][:2], [None, None])

    def test_class_found_by_name(self):
        parent = "data/startgg/Japan/events/2026/12/05/GG93/Singles"
        Path(parent).mkdir(parents=True)
        Path(parent, "attr.json").write_text(json.dumps(
            {"event_id": 77, "tournament_name": "Shibuya G.G.Smash Weekly 93", "event_name": "Singles", "region": "Japan",
             "place": {}, "offline": True, "timestamp": 1796443200, "end_timestamp": 1796464800, "url": "/tournament/gg93"}), encoding="utf-8")
        Path(parent, "standings.json").write_text(json.dumps({"data": [{"placement": i, "user_id": 1000 + i} for i in range(1, 9)]}),
                                                  encoding="utf-8")
        d = weekly()
        d["event"]["title"] = "GGSMASH93 Bクラス"
        d["provided"] = {"b"}
        d["event"]["programs"] = [program("b", "トーナメント", "single_elim")]
        self.assertIn("no start.gg event to go under", self.run_once(FakeApi(d)))     # not downloaded yet: waits
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 7, "name": "Shibuya G.G.Smash Weekly 93", "events": [{"event_id": 77, "event_name": "Singles",
                                                                                     "path": parent}], "version": "1.0"}) + "\n",
            encoding="utf-8")
        self.run_once(FakeApi(d))
        vdir = f"{parent}/class_phases/B_virtual"
        self.assertEqual(self.load(f"{vdir}/standings.json"), [{"placement": 1, "user_id": 1005}, {"placement": 2, "user_id": 1007}])
        # found once, it stays there even if the name matches two tournaments later
        with open(self.dir / "tournaments.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"tournament_id": 8, "name": "GGSMASH 93 side", "events": [
                {"event_id": 88, "event_name": "Singles", "path": "data/startgg/Japan/events/2026/12/05/X/Singles"}],
                "version": "1.0"}) + "\n")
        self.assertIn("files changed 0,", self.run_once(FakeApi(d)))
        self.assertTrue(Path(vdir, "hivee.json").exists())

    def test_class_players_found_in_the_main_event(self):
        parent = "data/startgg/Japan/events/2026/12/05/Big/Singles"
        Path(parent).mkdir(parents=True)
        Path(parent, "attr.json").write_text(json.dumps({"event_id": 55, "tournament_name": "Big", "event_name": "Singles",
                                                         "timestamp": 1796443200, "url": "/t"}), encoding="utf-8")
        Path(parent, "standings.json").write_text(json.dumps({"data": [{"placement": i, "user_id": u} for i, u in
                                                                       enumerate((1005, 1007, 2006), 1)]}), encoding="utf-8")
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 5, "name": "Big", "events": [{"event_id": 55, "event_name": "Singles", "path": parent}],
             "version": "1.0"}) + "\n", encoding="utf-8")
        (self.dir / "users.jsonl").write_text(json.dumps({"user_id": 2006, "gamer_tag": "name-p6"}) + "\n", encoding="utf-8")
        d = weekly()
        d["provided"] = {"b"}
        d["event"]["programs"] = [program("b", "Bトーナメント", "single_elim", slug="tournament/big/event/singles")]
        self.startgg.event_id.return_value = 55
        out = self.run_once(FakeApi(d))
        self.assertIn("1 found in the main event", out)       # p6 (not linked on Hivee) is 2006 of the main event
        vdir = f"{parent}/class_phases/B_virtual"
        self.assertEqual(self.load(f"{vdir}/standings.json"),
                         [{"placement": 1, "user_id": 1005}, {"placement": 2, "user_id": 1007}, {"placement": 3, "user_id": 2006}])
        self.assertNotIn("name-p6", "".join(Path(f).read_text(encoding="utf-8") for f in self.files()))

    def test_class_found_by_name_needs_its_players_in_that_event(self):
        parent = "data/startgg/Japan/events/2026/12/05/GG93/Singles"
        Path(parent).mkdir(parents=True)
        Path(parent, "attr.json").write_text(json.dumps({"event_id": 77, "tournament_name": "GG 93", "event_name": "Singles",
                                                         "timestamp": 1796443200, "url": "/t"}), encoding="utf-8")
        Path(parent, "standings.json").write_text(json.dumps({"data": [{"placement": 1, "user_id": 1005}]}), encoding="utf-8")
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 7, "name": "Shibuya G.G.Smash Weekly 93", "events": [{"event_id": 77, "event_name": "Singles",
                                                                                     "path": parent}], "version": "1.0"}) + "\n",
            encoding="utf-8")
        d = weekly()
        d["event"]["title"] = "GGSMASH93 Bクラス"
        d["provided"] = {"b"}
        d["event"]["programs"] = [program("b", "トーナメント", "single_elim")]
        self.assertIn("not the class of that event", self.run_once(FakeApi(d)))      # 1007 never entered it
        self.assertFalse(Path(parent, "class_phases").exists())

    def _big(self, ts=1796443200):
        parent = "data/startgg/Japan/events/2026/12/05/Big/Singles"
        Path(parent).mkdir(parents=True)
        Path(parent, "attr.json").write_text(json.dumps({"event_id": 55, "tournament_name": "Big", "event_name": "Singles",
                                                         "timestamp": ts, "url": "/t"}), encoding="utf-8")
        Path(parent, "standings.json").write_text(json.dumps({"data": [{"placement": i, "user_id": 1000 + i}
                                                                       for i in range(1, 8)]}), encoding="utf-8")
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 5, "name": "Big", "events": [{"event_id": 55, "event_name": "Singles", "path": parent}],
             "version": "1.0"}) + "\n", encoding="utf-8")
        d = weekly()
        d["provided"] = {"b"}
        return parent, d

    def test_a_slug_to_an_event_on_another_day_is_left_out(self):
        parent, d = self._big(ts=1796443200 - 7 * 86400)
        d["event"]["programs"] = [program("b", "Bトーナメント", "single_elim", slug="tournament/big/event/singles")]
        self.startgg.event_id.return_value = 55
        self.assertIn("not held within", self.run_once(FakeApi(d)))
        self.assertFalse(Path(parent, "class_phases").exists())

    def test_a_parent_set_by_hand(self):
        parent, d = self._big()
        d["event"]["title"] = "名前では見つからない Bクラス"
        d["event"]["programs"] = [program("b", "トーナメント", "single_elim")]
        out = self.run_once(FakeApi(d))
        self.assertFalse(Path(parent, "class_phases").exists())
        self.assertIn("WARN", out)                    # still waiting long after the event ended
        (self.dir / "manual").mkdir(exist_ok=True)
        (self.dir / hv.MANUAL_PARENTS).write_text(json.dumps({"ev1": 55}), encoding="utf-8")
        self.assertIn("warnings 0", self.run_once(FakeApi(d)))
        self.assertTrue(Path(parent, "class_phases/B_virtual/class_matches.json").exists())

    def test_standings_not_there_keeps_the_rest(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        api = FakeApi(weekly())
        get = api.get

        def no_standings(path, **params):
            if path.startswith("/programs/"):
                raise requests.HTTPError(response=mock.Mock(status_code=404))
            return get(path, **params)
        api.get = no_standings
        self.run_gone(api)
        self.assertEqual(self.files(), before)

    def test_failed_listing_removes_nothing(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        api = FakeApi()
        api.events = mock.Mock(side_effect=requests.ConnectionError)
        with self.assertRaises(requests.ConnectionError):
            self.run_once(api)
        self.assertEqual(self.files(), before)

    def test_events_before_the_first_day_are_never_taken(self):
        # weekly() starts on 12-05 13:00 JST, inside the 14 days. The fake API does not filter by date
        jst = dt.timezone(dt.timedelta(hours=9))
        with mock.patch.object(hv, "FIRST_DAY", dt.datetime(2026, 12, 6, tzinfo=jst)):
            api = FakeApi(weekly())
            self.run_once(api)
            self.assertEqual(api.starts_after, "2026-12-05T15:00:00Z")
            self.assertEqual(self.files(), [])
        with mock.patch.object(hv, "FIRST_DAY", dt.datetime(2026, 12, 5, tzinfo=jst)):
            self.run_once(FakeApi(weekly()))
            self.assertNotEqual(self.files(), [])

    def test_since_goes_back_before_the_first_day(self):
        # a run by hand with --since takes what a scheduled run leaves out (weekly() starts on 12-05 13:00 JST)
        jst = dt.timezone(dt.timedelta(hours=9))
        with mock.patch.object(hv, "FIRST_DAY", dt.datetime(2026, 12, 9, tzinfo=jst)):
            out = io.StringIO()
            self.store = hv.Store("Japan")
            api = FakeApi(weekly())
            with contextlib.redirect_stdout(out):
                self.assertEqual(hv.run(api, self.store, self.startgg, CLS, 14, dt.date(2026, 12, 1)), 0)
            self.assertEqual(api.starts_after, "2026-11-30T15:00:00Z")
            self.assertNotEqual(self.files(), [])
            # the next scheduled run does not remove it (it is before that run's window)
            before = self.files()
            self.run_once(FakeApi())
            self.assertEqual(self.files(), before)

    def test_since_is_a_day(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            hv.main(["--region", "Japan", "--since", "12/01"])

    def test_older_events_are_not_touched(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        clock.set_now(NOW + 30 * 86400)
        new = weekly()
        self.rename(new, "ev2", "Other")
        new["event"].update(starts_at="2027-01-05T04:00:00+00:00", ends_at="2027-01-05T10:00:00+00:00")
        self.run_once(FakeApi(new))
        self.assertTrue(set(before) < set(self.files()))

    def test_failing_event_keeps_its_files_and_the_others_go_on(self):
        self.run_once(FakeApi(weekly()))
        before = self.files()
        other = weekly()
        self.rename(other, "ev2", "Other")
        api = FakeApi(weekly(), other)
        api.broken = {"ev1"}
        out = self.run_once(api)
        self.assertIn("WARN Weekly #1", out)
        self.assertNotIn("secret text", out)
        self.assertTrue(set(before) < set(self.files()))

    def test_renamed_event_moves(self):
        self.run_once(FakeApi(weekly()))
        d = weekly()
        d["event"]["title"] = "Weekly #2"
        self.run_once(FakeApi(d))
        self.assertTrue(self.files() and all("/Weekly_#2/" in f for f in self.files()))
        self.assertEqual([(t["tournament_id"], t["name"]) for t in self.lines("tournaments.jsonl")], [(100000001, "Weekly #2")])

    def test_same_title_on_the_same_day(self):
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 5, "name": "Weekly #1", "events": [{"event_id": 6, "event_name": "S", "path": f"{EVENT}/S"}]}) + "\n",
            encoding="utf-8")
        self.run_once(FakeApi(weekly()))
        self.assertTrue(self.files() and all(f.startswith(f"{EVENT}_100000001/") for f in self.files()))
        self.assertIn("files changed 0,", self.run_once(FakeApi(weekly())))

    def test_titles_cannot_leave_the_directory(self):
        d = weekly()
        d["event"]["title"] = "../../../../../x"
        d["event"]["programs"][1]["title"] = ".."
        self.run_once(FakeApi(d))
        self.assertTrue(self.files() and all(f.startswith("data/startgg/Japan/events/2026/12/05/") for f in self.files()))
        self.assertEqual({p.name for p in Path(".").iterdir()}, {"data"})

    def test_not_ingested(self):
        def changed(**event):
            d = weekly()
            d["event"].update(event)
            return d
        team = weekly()
        for e in team["entrants"]:
            e["is_team"] = True
        unlinked = weekly()
        for e in unlinked["entrants"][1:]:
            e["startgg_user_id"] = None
        for d in (changed(status="canceled"), changed(progress="live", ends_at="2026-12-09T10:00:00+00:00"),
                  changed(venue_type="online"), changed(country="us"), team, unlinked):
            self.run_once(FakeApi(d))
            self.assertEqual(self.files(), [])
            self.assertEqual(self.lines("tournaments.jsonl"), [])

    def test_ended_not_pressed_but_complete(self):
        d = weekly()
        d["event"]["progress"] = "live"           # past its end time, "ended" not pressed on Hivee
        for p in d["event"]["programs"]:
            p["state"] = "live"
        self.assertIn("warnings 0", self.run_once(FakeApi(d)))
        self.assertTrue(Path(f"{EVENT}/決勝トーナメント/standings.json").exists())

    def test_never_finished_is_taken_as_it_stands(self):
        d = weekly()
        st = d["standings"]["final"]
        st["complete"] = False
        st["rows"][0]["placement"] = st["rows"][1]["placement"] = None      # the last two still in
        clock.set_now(1796443200 + 6 * 3600 + 3600)     # 1 h after the event ended: waits, quietly
        out = self.run_once(FakeApi(d))
        self.assertIn("warnings 0", out)
        self.assertFalse(Path(f"{EVENT}/決勝トーナメント").exists())
        clock.set_now(NOW)                               # days later: taken as it stands
        out = self.run_once(FakeApi(d))
        self.assertIn("taken as it stands", out)
        self.assertIn("warnings 0", out)
        self.assertTrue(self.load(f"{EVENT}/決勝トーナメント/attr.json")["closed_unfinished"])
        placed = [r["placement"] for r in self.load(f"{EVENT}/決勝トーナメント/standings.json")["data"]]
        self.assertNotIn(1, placed)                      # the two still in have no placement
        st["rows"][0]["placement"] = 1                   # one more placed, still not finished: taken again
        self.run_once(FakeApi(d))
        self.assertIn(1, [r["placement"] for r in self.load(f"{EVENT}/決勝トーナメント/standings.json")["data"]])
        st["complete"] = True; st["rows"][0]["placement"], st["rows"][1]["placement"] = 1, 2   # finished later
        self.run_once(FakeApi(d))
        self.assertNotIn("closed_unfinished", self.load(f"{EVENT}/決勝トーナメント/attr.json"))

    def test_account_start_gg_does_not_know_counts_as_not_linked(self):
        self.startgg.user.side_effect = lambda uid: None if uid == 1002 else user_node(uid)
        self.run_once(FakeApi(weekly()))
        self.assertEqual(self.load(f"{EVENT}/決勝トーナメント/standings.json")["data"][1], {"placement": 2, "user_id": None})

    def test_bracket_under_a_start_gg_event(self):
        parent = "data/startgg/Japan/events/2026/12/05/Big/Singles"
        Path(parent).mkdir(parents=True)
        Path(parent, "attr.json").write_text(json.dumps(
            {"event_id": 55, "tournament_name": "Big", "event_name": "Singles", "region": "Japan", "place": {}, "offline": True,
             "timestamp": 1796443200, "end_timestamp": 1796464800, "url": "/tournament/big"}), encoding="utf-8")
        # 1007 did not enter the start.gg event
        Path(parent, "standings.json").write_text(json.dumps({"data": [{"placement": i, "user_id": 1000 + i} for i in range(1, 6)]}),
                                                  encoding="utf-8")
        d = weekly()
        d["provided"] = {"b"}
        d["event"]["programs"] = [program("b", "Bトーナメント", "single_elim", slug="tournament/big/event/singles")]
        d["entrants"][5]["startgg_user_id"] = 1004
        self.startgg.event_id.return_value = 55
        self.assertIn("not downloaded yet", self.run_once(FakeApi(d)))
        (self.dir / "tournaments.jsonl").write_text(json.dumps(
            {"tournament_id": 5, "name": "Big", "events": [{"event_id": 55, "event_name": "Singles", "path": parent}],
             "version": "1.0"}) + "\n", encoding="utf-8")
        index = (self.dir / "tournaments.jsonl").read_bytes()
        self.run_once(FakeApi(d))
        vdir = f"{parent}/class_phases/B_virtual"
        self.assertEqual((self.load(f"{vdir}/attr.json")["event_id"], self.load(f"{vdir}/attr.json")["num_entrants"]), (-551, 3))
        self.assertEqual(self.load(f"{vdir}/standings.json"), [{"placement": 1, "user_id": 1005}, {"placement": 3, "user_id": 1004}])
        self.assertEqual((self.dir / "tournaments.jsonl").read_bytes(), index)      # a class has no index entry
        self.assertIn("files changed 0,", self.run_once(FakeApi(d)))
        # a class bracket from Challonge there stays
        for f in Path(vdir).iterdir():
            f.unlink()
        Path(vdir, "attr.json").write_text("{}", encoding="utf-8")
        self.assertIn("already comes from", self.run_once(FakeApi(d)))

    def rename(self, d, eid, title):
        """Turn weekly() into another event: new ids everywhere."""
        swap = {p: f"{eid}-{p}" for p in ("rr", "final", "b")}
        text = json.dumps({k: v for k, v in d.items() if k != "provided"})
        for old, new in swap.items():
            text = text.replace(f'"{old}"', f'"{new}"')
        new = json.loads(text)
        new["event"].update(id=eid, title=title, url=f"https://hivee.jp/events/{eid}")
        new["provided"] = set(swap.values())
        d.clear()
        d.update(copy.deepcopy(new))


class ApiTests(unittest.TestCase):
    def response(self, status, body=None, headers=None):
        r = requests.Response()
        r.status_code = status
        r._content = json.dumps(body or {}).encode()
        r.headers.update(headers or {})
        return r

    def test_pages_and_rate_limit(self):
        ev = lambda i: {"id": f"e{i}", "starts_at": f"2026-12-0{i}T00:00:00Z"}
        answers = [self.response(429, headers={"Retry-After": "3"}), self.response(200, {"content": "smash_sp", "data": [ev(3), ev(2)], "next_cursor": "c"}),
                   self.response(200, {"content": "smash_sp", "data": [ev(2), ev(1)], "next_cursor": None})]
        with mock.patch.object(hv.requests, "get", side_effect=answers) as get, mock.patch.object(hv.time, "sleep") as sleep:
            events = hv.HiveeApi("https://hivee.test/api/v1/", "KEY").events("2026-11-24T00:00:00Z")
        self.assertEqual([e["id"] for e in events], ["e1", "e2", "e3"])
        sleep.assert_called_once_with(4)
        self.assertEqual(get.call_args.kwargs["params"]["cursor"], "c")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer KEY")

    def test_a_key_for_another_game_is_an_error(self):
        # its empty list must not look like "everything was switched off"
        with mock.patch.object(hv.requests, "get", return_value=self.response(200, {"content": "other", "data": [], "next_cursor": None})):
            with self.assertRaises(RuntimeError):
                hv.HiveeApi("https://hivee.test", "KEY").events("2026-11-24T00:00:00Z")

    def test_a_redirect_is_an_error(self):
        with mock.patch.object(hv.requests, "get", return_value=self.response(302, headers={"Location": "https://elsewhere"})) as get:
            with self.assertRaises(requests.HTTPError):
                hv.HiveeApi("https://hivee.test", "KEY").get("/events")
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_without_a_key_nothing_happens(self):
        with mock.patch.dict(os.environ, clear=False) as env, contextlib.redirect_stdout(io.StringIO()) as out:
            env.pop("HIVEE_PARTNER_KEY", None)
            os.environ.pop("HIVEE_PARTNER_KEY", None)
            self.assertEqual(hv.main(["--region", "Japan"]), 0)
        self.assertIn("skipping", out.getvalue())


class MatchParentTests(unittest.TestCase):
    T = {1: {"name": "Shibuya G.G.Smash Weekly 93", "events": [{"event_name": "Singles", "path": "e/events/2026/12/17/S93/Singles"}]},
         2: {"name": "17(木)上野スマコミ#618(オープン)", "events": [{"event_name": "Singles", "path": "e/events/2026/12/17/U618/Singles"}]},
         3: {"name": "Shibuya G.G.Smash Weekly 92", "events": [{"event_name": "Singles", "path": "e/events/2026/12/10/S92/Singles"}]},
         4: {"name": "6(日)上野スマコミ#611(オープン)",
             "events": [{"event_name": "シングルス", "path": "e/events/2026/12/06/U611/シングルス"},
                        {"event_name": "2on2", "path": "e/events/2026/12/06/U611/2on2"}]}}

    def test_found_by_day_and_name(self):
        self.assertEqual(hv.match_parent("GGSMASH93 Bクラス", ["2026/12/17"], self.T)[0], "e/events/2026/12/17/S93/Singles")
        self.assertEqual(hv.match_parent("6(日)上野スマコミ#611（Bクラス）", ["2026/12/06"], self.T)[0],
                         "e/events/2026/12/06/U611/シングルス")

    def test_point_five_is_another_number(self):
        # 上野スマコミ runs #519 and #519.5 on following days
        t = {6: {"name": "7(月)上野スマコミ#611.5(オープン)", "events": [{"event_name": "Singles", "path": "e/events/2026/12/07/U6115/Singles"}]}}
        self.assertIsNone(hv.match_parent("上野スマコミ#611（Bクラス）", ["2026/12/06", "2026/12/07"], t)[0])
        self.assertEqual(hv.match_parent("上野スマコミ#611.5 Bクラス", ["2026/12/07"], t)[0], "e/events/2026/12/07/U6115/Singles")

    def test_never_a_doubles_event(self):
        t = {7: {"name": "りぷぶらSP15 サブイベント 【2on2】", "events": [{"event_name": "2on2", "path": "e/events/2026/12/12/R/2on2"}]}}
        self.assertIsNone(hv.match_parent("りぷぶらSP15 Bクラス", ["2026/12/12"], t)[0])

    def test_not_found(self):
        self.assertIsNone(hv.match_parent("GGSMASH93 Bクラス", ["2026/12/10"], self.T)[0])      # another day: Weekly 92
        self.assertIsNone(hv.match_parent("GGSMASH94 Bクラス", ["2026/12/17"], self.T)[0])
        self.assertIsNone(hv.match_parent("Bクラス", ["2026/12/17"], self.T)[0])                 # nothing to match by
        two = {**self.T, 5: {"name": "GGSMASH 93 side", "events": [{"event_name": "Singles", "path": "e/events/2026/12/17/X/Singles"}]}}
        self.assertIsNone(hv.match_parent("GGSMASH93 Bクラス", ["2026/12/17"], two)[0])            # two tournaments match


class MatchInMainTests(unittest.TestCase):
    USERS = {1: {"gamer_tag": "Alice", "discord_id": "d1", "x_name": "alice_x"},
             2: {"gamer_tag": "Bob", "discord_id": None, "x_name": "BobX"},
             3: {"gamer_tag": "ボブ", "discord_id": None, "x_name": None},
             4: {"gamer_tag": "Same", "discord_id": None, "x_name": None},
             5: {"gamer_tag": "same", "discord_id": None, "x_name": None},
             6: {"gamer_tag": "Carol", "discord_id": None, "x_name": None}}

    def e(self, p, name, discord=None, x=None):
        return {"id": p, "display_name": name, "is_team": False, "discord_user_id": discord, "x_handle": x}

    def test_by_discord_then_x_then_name(self):
        ents = [self.e("a", "全然違う名前", discord="d1"), self.e("b", "?", x="@bobx"), self.e("c", "TEAM | ボブ"),
                self.e("d", "same"), self.e("z", "Nobody")]
        got = hv.match_in_main(ents, {}, {1, 2, 3, 4, 5}, self.USERS)
        self.assertEqual(got, {"a": 1, "b": 2, "c": 3})          # "same" fits two players: nobody

    def test_only_free_players_of_the_main_event(self):
        ents = [self.e("a", "Carol"), self.e("b", "Alice"), self.e("c", "Bob"), self.e("d", "Bob")]
        # Carol did not enter the main event, Alice is linked already, Bob is fitted by two entrants
        self.assertEqual(hv.match_in_main(ents, {"x": 1}, {1, 2}, self.USERS), {})

    def test_a_link_of_their_own_is_never_replaced(self):
        # "a" linked 9 on Hivee (left out: not in the main event), "b" and "c" linked the same account (both dropped)
        ents = [{**self.e("a", "Alice"), "startgg_user_id": "9"}, {**self.e("b", "Bob"), "startgg_user_id": "8"},
                {**self.e("c", "x"), "startgg_user_id": "8"}, self.e("d", "Carol")]
        self.assertEqual(hv.match_in_main(ents, {}, {1, 2, 6}, self.USERS), {"d": 6})

    def test_an_earlier_tie_stays(self):
        ents = [self.e("a", "Renamed"), self.e("b", "Bob")]
        got = hv.match_in_main(ents, {}, {1, 2}, self.USERS, before={"a": 1, "b": 99})   # 99 left the main event
        self.assertEqual(got, {"a": 1, "b": 2})
        self.assertEqual(hv.match_in_main(ents, {"x": 1}, {1, 2}, self.USERS, before={"a": 1}), {"b": 2})  # 1 linked now


class StartggSideTests(unittest.TestCase):
    """The scripts that ask start.gg about what is on disk leave the Hivee events alone."""

    def test_icon_backfill_knows_the_id_range(self):
        from scripts.common.manual import backfill_tournament_images
        self.assertEqual(backfill_tournament_images.HIVEE_ID_BASE, hv.ID_BASE)

    def test_class_update_skips_hivee_events(self):
        from scripts.common import update_class_data
        with tempfile.TemporaryDirectory() as d:
            today = clock.today()
            for name, source in (("sgg", None), ("hv", "hivee")):
                ed = Path(d, f"{today:%Y}", f"{today:%m}", f"{today:%d}", name, "Singles")
                ed.mkdir(parents=True)
                (ed / "attr.json").write_text(json.dumps({"event_id": 1, **({"source": source} if source else {})}), encoding="utf-8")
                (ed / "matches.json").write_text(json.dumps({"data": [{"phase_name": "Bクラス"}]}), encoding="utf-8")
            got = update_class_data.detect_unseparated(30, Path(d), lambda n: n == "Bクラス")
            self.assertEqual([Path(p).parent.name for p in got], ["sgg"])


class DeriveTests(unittest.TestCase):
    def test_restricted_declared_at_the_source(self):
        clf = SimpleNamespace(CLASSIFIER_VERSION=1, classify_event=lambda base, ctx: {**base, "names": {"restricted_ename": False}})
        for declared, want in ((True, True), (False, False), (None, False)):
            with tempfile.TemporaryDirectory() as d:
                Path(d, "attr.json").write_text(json.dumps({"event_id": 1, "restricted": declared}), encoding="utf-8")
                self.assertEqual(derive.derive_event(Path(d), clf)["names"]["restricted_ename"], want)


if __name__ == "__main__":
    unittest.main()
