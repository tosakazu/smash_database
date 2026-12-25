"""find_unlisted.py: which tournaments are reported, resuming, and that stdout never names one. No network."""
import contextlib
import io
import json
import os
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from scripts.common import find_unlisted as F
from scripts.common.utils import FetchError

DAY = 86400
NOW = 1_800_000_000
RULE = dict(country="JP", known={1}, since=NOW - 75 * DAY, until=NOW - 2 * DAY)


def event(tid=100, *, start=NOW - 10 * DAY, name="Example Cup", **kw):
    t = {"id": tid, "name": name, "slug": f"tournament/example-{tid}", "startAt": start, "endAt": start and start + 3600,
         "countryCode": "JP"}
    t.update({k[2:]: v for k, v in kw.items() if k.startswith("t_")})
    e = {"id": tid * 10, "name": "Singles", "type": 1, "state": "COMPLETED", "numEntrants": 20, "isOnline": False,
         "tournament": t}
    e.update({k: v for k, v in kw.items() if not k.startswith("t_")})
    return e


def user(*events):
    return {"player": {"recentStandings": [{"entrant": {"event": e}} for e in events]}}


class CandidateTests(unittest.TestCase):
    def ok(self, e):
        return F.candidate(e, **RULE) is not None

    def test_unknown_finished_offline_singles_is_reported(self):
        self.assertTrue(self.ok(event()))

    def test_not_reported(self):
        for e in (event(1), event(t_countryCode="US"), event(t_countryCode=None), event(type=5),
                  event(state="ACTIVE"), event(isOnline=True), event(start=NOW - 76 * DAY), event(start=NOW - DAY),
                  event(start=None, t_endAt=None), {"tournament": None}, None):
            self.assertFalse(self.ok(e), e)

    def test_end_date_in_the_far_future_does_not_hide_it(self):
        self.assertTrue(self.ok(event(t_endAt=NOW + 1000 * DAY)))


class CollectTests(unittest.TestCase):
    def test_counts_players_not_rows_and_survives_nulls(self):
        found = {}
        F.collect({"u1": user(event(), event()), "u2": user(event()), "u3": None, "u4": {"player": None},
                   "u5": {"player": {"recentStandings": [None, {"entrant": None}]}}}, found, **RULE)
        self.assertEqual(list(found), ["100"])
        self.assertEqual(found["100"]["players"], ["u1", "u2"])


class WalkTests(unittest.TestCase):
    def walk(self, users, fetch, state=None):
        state = state or {"done": [], "found": {}}
        sleeps, saves = [], []
        failed = F.walk(users, state, fetch=fetch, save=lambda s: saves.append(len(s["done"])), rule=RULE, interval=5,
                        sleep=sleeps.append, clock=lambda: 0.0)
        return failed, state, sleeps, saves

    def test_saves_and_waits_between_batches(self):
        failed, state, sleeps, saves = self.walk(list(range(1, 18)), lambda q, v: {"data": {"u1": user(event())}})
        self.assertEqual((failed, len(state["done"]), sleeps, saves), (0, 17, [5.0, 5.0], [8, 16, 17]))

    def test_failed_batch_stays_unchecked(self):
        calls = []

        def fetch(q, v):
            calls.append(q)
            if len(calls) == 1:
                raise FetchError("x")
            return {"data": None, "errors": [{}]} if len(calls) == 2 else {"data": {}}
        failed, state, _, _ = self.walk(list(range(1, 19)), fetch)
        self.assertEqual((failed, state["done"]), (16, [17, 18]))


class StateTests(unittest.TestCase):
    def test_resume_only_an_unfinished_recent_state(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.json")
            for s, resumed in (({"started": NOW - DAY, "complete": False, "done": [5], "found": {}}, True),
                               ({"started": NOW - DAY, "complete": True, "done": [5], "found": {}}, False),
                               ({"started": NOW - 15 * DAY, "complete": False, "done": [5], "found": {}}, False)):
                s["found"] = {"9": {}}
                Path(p).write_text(json.dumps(s))
                self.assertEqual(F.load_state(p, NOW)["found"], {"9": {}})
                self.assertEqual(F.load_state(p, NOW)["done"], [5] if resumed else [])
            Path(p).write_text("{broken")
            self.assertEqual(F.load_state(p, NOW)["done"], [])


class MainTests(unittest.TestCase):
    def test_split_run_exclude_and_counts_only_output(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "Japan"
            day = time.strftime("%Y/%m/%d", time.gmtime(now - 5 * DAY))
            ev = root / "events" / day / "T" / "E"
            ev.mkdir(parents=True)
            (ev / "standings.json").write_text(json.dumps({"data": [{"user_id": u} for u in range(1, 11)]
                                                           + [{"user_id": None}]}))
            (root / "tournaments.jsonl").write_text('{"tournament_id": 1}\n')
            (Path(d) / "ex.txt").write_text("200  # decided\n\n")
            data = {"u1": user(event(100, start=now - 10 * DAY, name="SecretName"),
                               event(200, start=now - 10 * DAY, name="OtherSecret"))}
            argv = ["--region", "Japan", "--country", "JP", "--data-root", d, "--state", f"{d}/s.json", "--out",
                    f"{d}/o.json", "--exclude", f"{d}/ex.txt", "--token", "x", "--interval", "0", "--max-users", "8"]
            seen, out = [], io.StringIO()
            with mock.patch.object(F, "fetch_data_with_retries", lambda q, v: seen.append(q) or {"data": data}), \
                    contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                self.assertEqual(F.main(argv), 0)
                self.assertFalse(json.loads(Path(d, "o.json").read_text())["complete"])
                self.assertEqual(F.main(argv), 0)
            rep = json.loads(Path(d, "o.json").read_text())
            self.assertTrue(rep["complete"])
            self.assertEqual([t["tournament_id"] for t in rep["tournaments"]], [100])
            self.assertEqual(len(seen), 2)
            asked = [set(re.findall(r"user\(id: (\d+)\)", q)) for q in seen]
            self.assertEqual((len(asked[0]), len(asked[1]), asked[0] & asked[1]), (8, 2, set()))   # continued
            # the next round starts over, and drops what has been imported meanwhile
            (root / "tournaments.jsonl").write_text('{"tournament_id": 1}\n{"tournament_id": 100}\n')
            with mock.patch.object(F, "fetch_data_with_retries", lambda q, v: {"data": {}}), \
                    contextlib.redirect_stdout(out):
                self.assertEqual(F.main(argv), 0)
            rep = json.loads(Path(d, "o.json").read_text())
            self.assertEqual((rep["complete"], rep["checked"], rep["tournaments"]), (False, 8, []))
            for word in ("Secret", "tournament/", "100"):
                self.assertNotIn(word, out.getvalue())


if __name__ == "__main__":
    unittest.main()
