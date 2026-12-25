"""fetch_upcoming_entrants: seeds / pools of the first phase are added only when its bracket and seeding are published.

start.gg event.publishing.bracket / .seeding is a bool for the whole event or {"<phase id>": bool} (2026-10-28, e.g.
新京都DSW#75 {"2408538": false}). Unpublished phases are not returned by the API at all.
"""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

from scripts.common import fetch_upcoming_entrants as fue


def _seed(num, pg, uid=None, tag=''):
    return {'seedNum': num, 'phaseGroup': {'id': pg}, 'entrant': {'participants': [{'user': {'id': uid} if uid else None, 'player': {'gamerTag': tag}}]}}


def _gql(groups, seeds):
    def f(token, query, variables, retries=4):
        if query is fue.PHASE_GROUPS_QUERY:
            return {'phase': {'phaseGroups': {'pageInfo': {'totalPages': 1}, 'nodes': groups}}}
        if query is fue.PHASE_SEEDS_QUERY:
            return {'phase': {'seeds': {'pageInfo': {'totalPages': 1}, 'nodes': seeds}}}
        raise AssertionError(query)
    return f


PHASES = [{'id': 20, 'name': 'Top 8', 'phaseOrder': 2}, {'id': 10, 'name': 'Pools', 'phaseOrder': 1},
          {'id': 5, 'name': 'Exhibition', 'phaseOrder': 0, 'isExhibition': True}]
GROUPS = [{'id': 101, 'displayIdentifier': 'A1', 'bracketUrl': 'https://www.start.gg/x/101'},
          {'id': 102, 'displayIdentifier': 'A2', 'bracketUrl': 'https://www.start.gg/x/102'}]


class UpcomingBracketTests(unittest.TestCase):
    def setUp(self):
        self.sleep = mock.patch.object(fue.time, 'sleep', lambda s: None)
        self.sleep.start()

    def tearDown(self):
        self.sleep.stop()

    def test_published_flag_forms(self):
        self.assertTrue(fue._published(True, 10))
        self.assertFalse(fue._published(False, 10))
        self.assertTrue(fue._published({'10': True}, 10))
        self.assertFalse(fue._published({'10': False, '20': True}, 10))
        self.assertFalse(fue._published(None, 10))

    def test_first_phase_skips_exhibition(self):
        self.assertEqual(fue.first_phase(PHASES)['id'], 10)
        self.assertIsNone(fue.first_phase([]))

    def test_seeds_and_pools_when_published(self):
        ents = [{'uid': 1, 'tag': 'a'}, {'uid': 2, 'tag': 'b'}, {'uid': None, 'tag': 'guest'}, {'uid': 4, 'tag': 'd'}]
        seeds = [_seed(1, 101, 1), _seed(2, 102, 2), _seed(3, 101, None, 'guest'), {'seedNum': 4, 'phaseGroup': {'id': 102}, 'entrant': None}]
        meta = {'publishing': {'bracket': {'10': True}, 'seeding': True}, 'phases': PHASES}
        with mock.patch.object(fue, 'gql', _gql(GROUPS, seeds)):
            b = fue.fetch_event_bracket('t', meta, ents)
        self.assertEqual(b, {'phase_id': 10, 'phase': 'Pools', 'pools': {
            '101': {'ident': 'A1', 'url': 'https://www.start.gg/x/101'}, '102': {'ident': 'A2', 'url': 'https://www.start.gg/x/102'}}})
        self.assertEqual([(e.get('seed'), e.get('pg')) for e in ents], [(1, 101), (2, 102), (3, 101), (None, None)])

    def test_pool_wave_and_start(self):
        g = {'id': 1, 'displayIdentifier': 'A100', 'bracketUrl': 'u', 'startAt': 50, 'wave': {'identifier': 'A', 'startAt': 100}}
        self.assertEqual(fue.pool_entry(g), {'ident': 'A100', 'url': 'u', 'wave': 'A', 'start_at': 100})
        self.assertEqual(fue.pool_entry({'id': 2, 'displayIdentifier': '1', 'bracketUrl': 'u', 'startAt': 50, 'wave': None}), {'ident': '1', 'url': 'u', 'start_at': 50})
        self.assertEqual(fue.pool_entry({'id': 3, 'displayIdentifier': '1', 'bracketUrl': 'u'}), {'ident': '1', 'url': 'u'})

    def test_advance_count(self):
        first = {'id': 10, 'name': 'Pools', 'phaseOrder': 1}
        top = {'id': 20, 'name': 'Top 8', 'phaseOrder': 2, 'numSeeds': 0}
        groups = [{'id': 101, 'progressionsOut': [{'id': 1}, {'id': 2}]}, {'id': 102, 'progressionsOut': [{'id': 3}, {'id': 4}]}]
        self.assertEqual(fue.advance_count([first, top], first, groups), 4)   # before the event: count the progressions
        self.assertEqual(fue.advance_count([first, dict(top, numSeeds=8)], first, groups), 8)   # numSeeds wins when set
        self.assertIsNone(fue.advance_count([first], first, groups))   # no next phase
        self.assertIsNone(fue.advance_count([first, top], first, GROUPS))   # no progressions
        ex = {'id': 30, 'name': 'B class', 'phaseOrder': 3, 'isExhibition': True}
        self.assertIsNone(fue.advance_count([first, top, ex], first, groups))   # progressions may feed the exhibition
        self.assertEqual(fue.advance_count([first, dict(top, numSeeds=8), ex], first, groups), 8)
        self.assertIsNone(fue.advance_count([first, ex], first, groups))   # only an exhibition after the pools
        # an exhibition before the first phase does not matter
        self.assertEqual(fue.advance_count([first, top, {'id': 5, 'phaseOrder': 0, 'isExhibition': True}], first, groups), 4)

    def test_advance_in_bracket(self):
        ents = [{'uid': 1, 'tag': 'a'}]
        groups = [dict(GROUPS[0], progressionsOut=[{'id': 1}, {'id': 2}])]
        meta = {'publishing': {'bracket': True, 'seeding': True}, 'phases': PHASES}
        with mock.patch.object(fue, 'gql', _gql(groups, [_seed(1, 101, 1)])):
            b = fue.fetch_event_bracket('t', meta, ents)
        self.assertEqual(b['advance'], 2)

    def test_nothing_when_unpublished_or_unseeded(self):
        for pub in ({'bracket': False, 'seeding': True}, {'bracket': True, 'seeding': {'10': False}}, {}):
            ents = [{'uid': 1, 'tag': 'a'}]
            with mock.patch.object(fue, 'gql', side_effect=AssertionError('no query when unpublished')):
                self.assertIsNone(fue.fetch_event_bracket('t', {'publishing': pub, 'phases': PHASES}, ents))
            self.assertEqual(ents, [{'uid': 1, 'tag': 'a'}])
        ents = [{'uid': 1, 'tag': 'a'}]
        with mock.patch.object(fue, 'gql', _gql(GROUPS, [])):
            self.assertIsNone(fue.fetch_event_bracket('t', {'publishing': {'bracket': True, 'seeding': True}, 'phases': PHASES}, ents))
        self.assertEqual(ents, [{'uid': 1, 'tag': 'a'}])


class KeepUntil(unittest.TestCase):
    def test_keep_until(self):
        keep_until = fue.keep_until
        s, h = 1_800_000_000, 3600
        self.assertEqual(keep_until(s, None), s + 24 * h)            # no end: 24h after the start
        self.assertEqual(keep_until(s, s + 5 * h), s + 24 * h)        # same-day event: still 24h
        self.assertEqual(keep_until(s, s + 36 * h), s + 36 * h)       # two-day tournament: until it ends
        self.assertEqual(keep_until(s, s + 30 * 24 * h), s + 96 * h)  # far-off end: capped


class CarryOverDeleted(unittest.TestCase):
    """An event of --prev that has not started and whose tournament is not in upcoming.json: dropped only when deleted."""

    def run_main(self, prev, gql, listed=()):
        with tempfile.TemporaryDirectory() as d:
            up, pv, out = (os.path.join(d, n) for n in ('up.json', 'prev.json', 'out.json'))
            with open(up, 'w') as f:
                json.dump({'tournaments': [{'tournament_id': t, 'events': []} for t in listed]}, f)
            with open(pv, 'w') as f:
                json.dump({'events': prev}, f)
            argv = ['x', '--upcoming', up, '--out', out, '--prev', pv, '--token', 't']
            with mock.patch('sys.argv', argv), mock.patch.object(fue, 'gql', gql):
                fue.main()
            with open(out) as f:
                return json.load(f)

    @staticmethod
    def ev(tid, start_in_hours):
        return {'tournament_id': tid, 'start_at': int(time.time() + start_in_hours * 3600), 'end_at': None,
                'entrants': [{'uid': tid * 10, 'tag': 'x'}]}

    def test_deleted_is_dropped_and_existing_is_kept(self):
        asked = []

        def gql(token, query, variables, retries=4):
            asked.append(variables['tid'])
            alive = variables['tid'] != 1
            return {'tournament': {'id': variables['tid']} if alive else None, 'event': {'id': variables['eid']} if alive else None}
        out = self.run_main({'11': self.ev(1, 5), '12': self.ev(2, 5), '13': self.ev(3, -2), '14': self.ev(4, 5)}, gql, listed=[4])
        self.assertEqual(sorted(out['events']), ['12', '13', '14'])
        self.assertEqual(sorted(out['by_uid']), ['20', '30', '40'])
        self.assertEqual(sorted(asked), [1, 2])   # started or still listed: not asked

    def test_failed_check_keeps_the_event(self):
        def gql(*a, **k):
            raise RuntimeError('429')
        self.assertEqual(list(self.run_main({'11': self.ev(1, 5)}, gql)['events']), ['11'])

    def test_only_one_missing_keeps_the_event(self):
        gql = lambda *a, **k: {'tournament': {'id': 1}, 'event': None}  # noqa: E731
        self.assertEqual(list(self.run_main({'11': self.ev(1, 5)}, gql)['events']), ['11'])


if __name__ == '__main__':
    unittest.main()
