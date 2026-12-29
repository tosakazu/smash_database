"""判定ルール (scripts/Japan/*.py) の代表例テスト。

derive.py が書く derived.json / users_derived.jsonl の中身はここのルールで決まり、
ランキング (spsp) はそれを読むだけなので、ルールを直したときに意図しない判定変化が
起きていないかをここで押さえる。網羅ではなく「この挙動は仕様」と言える例だけを置く。
実データ全件の突き合わせは spsp 側の golden ビルド比較が担当。
"""

import datetime as dt
import os
import pathlib
import time
import unittest
from zoneinfo import ZoneInfo

os.environ.setdefault("TZ", "Asia/Tokyo")
time.tzset()

from scripts.Japan import classify, country, geo, naming, prefecture
from scripts.common.geo import validate_catalog
from scripts.common import event_contract


def jst(text: str) -> int:
    """'2026-09-05 12:00' (JST) → epoch 秒。"""
    return int(dt.datetime.strptime(text, "%Y-%m-%d %H:%M").timestamp())


def attr(tname: str, ename: str = "シングルス") -> dict:
    return {"tournament_name": tname, "event_name": ename}


class Is1on1Tests(unittest.TestCase):
    """1on1 として集計するイベントか (名前だけで判定する)。"""

    def test_singles_is_1on1(self):
        for tname in ("篝火#10", "ウメブラSP8", "スマバト SP #50"):
            with self.subTest(tname=tname):
                self.assertEqual(classify.is_1on1_event(attr(tname)), (True, None))

    def test_doubles_and_team_are_excluded(self):
        for tname, reason in (
            ("第1回 2on2 チーム大会", "keyword:チーム"),
            ("スマッシュサバイバル", "keyword:スマッシュサバイバル"),
            ("amiibo大会", "keyword:amiibo"),
        ):
            with self.subTest(tname=tname):
                self.assertEqual(classify.is_1on1_event(attr(tname)), (False, reason))

    def test_nvn_regex_excludes_doubles_notation(self):
        ok, why = classify.is_1on1_event(attr("スマブラ大会", "3vs3"))
        self.assertFalse(ok)
        self.assertEqual(why, "regex:NvN")

    def test_allow_pattern_wins_over_exclude(self):
        # 除外語を含んでいても ALLOW_PATTERNS に載っていれば 1on1 として扱う
        self.assertTrue(classify.ALLOW_PATTERNS, "ALLOW_PATTERNS が空になっている")
        allow = classify.ALLOW_PATTERNS[0]
        self.assertEqual(classify.is_1on1_event(attr(f"{allow} チーム")), (True, None))


class NameFlagTests(unittest.TestCase):
    """大会名から決まるフラグ。restricted は「参加条件で母集団が絞られる大会」。"""

    def test_restricted_by_rate_limit(self):
        for tname in ("風雲 #1 1700未満制限大会", "R1700以下限定大会", "レート1500以上限定"):
            with self.subTest(tname=tname):
                self.assertTrue(classify.name_flags(tname, "シングルス")["restricted_tname"])

    def test_restricted_by_name_but_not_unrestricted(self):
        # 「〈制限大会〉」が名前にある大会は制限大会。「無制限大会」は違う (2026-11-02)
        self.assertTrue(classify.name_flags("Victoire #2〈制限大会〉", "singles tournament")["restricted_tname"])
        self.assertTrue(classify.name_flags("【Bクラス】Victoire #2〈制限大会〉", "singles tournament")["restricted_tname"])
        self.assertFalse(classify.name_flags("上野スマコミ#02（無制限大会）", "シングルス")["restricted_tname"])
        self.assertTrue(classify.name_flags("Victoire #1", "singles tournament")["restricted_tname"])   # シリーズごと制限 (v18)

    def test_name_class_letter(self):
        self.assertEqual(classify.name_class_letter("【Bクラス】Victoire #2〈制限大会〉"), "B")
        self.assertEqual(classify.name_class_letter("C class トーナメント マエスマ'TOP#1"), "C")
        self.assertEqual(classify.name_class_letter("Keiou shura Bclass"), "B")
        self.assertEqual(classify.name_class_letter("b class"), "B")
        self.assertEqual(classify.name_class_letter("Ｄクラス"), "D")
        self.assertIsNone(classify.name_class_letter("Web class"))
        self.assertIsNone(classify.name_class_letter("Victoire #2"))

    def test_sumabato_nexus_is_restricted_but_sumabato_is_not(self):
        self.assertTrue(classify.name_flags("スマバトNEXUS１/SUMABATO NEXUS 1", "1on1")["restricted_tname"])
        self.assertFalse(classify.name_flags("スマバトSP68", "シングルス")["restricted_tname"])

    def test_qualifier_rate_format_is_not_restricted(self):
        # 「予選レート形式」は進行方式の話で、参加できる層は絞られない
        self.assertFalse(classify.name_flags("予選レート形式 スマブラ大会", "シングルス")["restricted_tname"])

    def test_lower_class_and_pre(self):
        self.assertTrue(classify.name_flags("Bクラス限定", "シングルス")["lower_class"])
        self.assertTrue(classify.name_flags("プレ大会 スマバト", "シングルス")["pre"])

    def test_event_name_is_checked_separately_for_restricted(self):
        flags = classify.name_flags("スマブラ大会", "1700未満制限")
        self.assertFalse(flags["restricted_tname"])
        self.assertTrue(flags["restricted_ename"])

    def test_smacomi_is_weekday_only_for_small_editions(self):
        # 上野スマコミは規模で決まるので、名前だけの force_weekday には入れない。
        # derived.json には smacomi フラグを書き、参加者数との合成は読む側 (spsp) が行う。
        flags = classify.name_flags("上野スマコミ #48", "シングルス")
        self.assertTrue(flags["smacomi"])
        self.assertFalse(flags["force_weekday"])
        limit = classify.SMACOMI_FORCE_WEEKDAY_MAX_NENT
        self.assertTrue(classify.is_force_weekday_tournament("上野スマコミ #48", "シングルス", limit - 1))
        self.assertFalse(classify.is_force_weekday_tournament("上野スマコミ #48", "シングルス", limit))
        # 名前で決まるシリーズは参加者数によらず平日扱い
        self.assertTrue(classify.is_force_weekday_tournament("大菊月 #7", "シングルス", 500))

    def test_smacomi_weekday_ends_on_2026_10_30(self):
        # 2026-10-30 以降に始まった上野スマコミは平日扱いの候補にしない (休日開催なら通常の休日大会、2026-10-25 ユーザー指定)
        before, after = dt.date(2026, 10, 29), dt.date(2026, 10, 30)
        self.assertTrue(classify.is_force_weekday_tournament("上野スマコミ #48", "シングルス", 10, before))
        self.assertFalse(classify.is_force_weekday_tournament("上野スマコミ #48", "シングルス", 10, after))
        self.assertTrue(classify.is_force_weekday_tournament("大菊月 #7", "シングルス", 10, after))

        class Ctx:
            def __init__(self, ts):
                self.attr = {"timestamp": ts, "videogame_id": 1386, "is_online": False}
                self.tname, self.ename, self.phases, self.class_phase_files = "上野スマコミ #60", "シングルス", None, {}
        for d, want in ((before, True), (after, False)):
            ts = int(dt.datetime(d.year, d.month, d.day, 0, 30).timestamp())   # JST の日付の境目のすぐ後
            self.assertEqual(classify.classify_event({}, Ctx(ts))["names"]["smacomi"], want, d)
        sun = int(dt.datetime(2026, 11, 1, 13).timestamp())   # 日曜
        self.assertTrue(classify.upcoming_flags("上野スマコミ #61", "シングルス", 20, sun)["is_weekend"])
        sun_old = int(dt.datetime(2026, 10, 25, 13).timestamp())
        self.assertFalse(classify.upcoming_flags("上野スマコミ #59", "シングルス", 20, sun_old)["is_weekend"])

    def test_force_weekday_series(self):
        self.assertTrue(classify.name_flags("大菊月 #7", "シングルス")["force_weekday"])
        self.assertTrue(classify.name_flags("渋谷BeeSmash #12", "シングルス")["force_weekday"])
        # BIG 回と上野開催は通常の週末大会として扱う
        self.assertFalse(classify.name_flags("渋谷BeeSmash BIG #3", "シングルス")["force_weekday"])
        # 渋谷"達" は表記ゆれも含めて平日扱い、優勝者杯だけ通常 (2026-11-01 ユーザー指定)
        for name in ('渋谷"達" #142 shibuya -tatsu-', "渋谷”達” #92 shibuya -tatsu-", '渋谷 "達"#11 shibuya-tatsu-',
                     "渋谷-達 #3", '渋谷 "達"#40【for Cafeteria Cup】'):
            self.assertTrue(classify.name_flags(name, "Singles")["force_weekday"], name)
        self.assertFalse(classify.name_flags('渋谷"達" 優勝者杯#1', "Singles")["force_weekday"])
        self.assertFalse(classify.name_flags("渋谷大乱 #5", "Singles")["force_weekday"])


class CalendarTests(unittest.TestCase):
    def test_weekend_and_weekday(self):
        self.assertTrue(classify.calendar_flags(jst("2026-09-05 12:00"), None)["is_weekend_real"])
        self.assertFalse(classify.calendar_flags(jst("2026-09-07 19:00"), None)["is_weekend_real"])

    def test_new_year_is_force_weekend(self):
        flags = classify.calendar_flags(jst("2026-01-02 12:00"), None)
        self.assertFalse(flags["is_weekend_real"])
        self.assertTrue(flags["is_force_weekend_period"])

    def test_range_counts_as_weekend_if_it_covers_one(self):
        flags = classify.calendar_flags(jst("2026-09-04 20:00"), jst("2026-09-06 20:00"))
        self.assertEqual((flags["date"], flags["end_date"]), ("2026-09-04", "2026-09-06"))
        self.assertTrue(flags["is_weekend_real"])


class PlaceTests(unittest.TestCase):
    def test_address_wins_over_city(self):
        pref = classify.place_prefecture(
            {"country_code": "JP", "city": "北名古屋市", "venue_address": "愛知県北名古屋市徳重..."}
        )
        self.assertEqual(pref, "愛知県")

    def test_city_only(self):
        self.assertEqual(
            classify.place_prefecture({"country_code": "JP", "city": "Shibuya", "venue_address": None}),
            "東京都",
        )

    def test_outside_japan_is_none(self):
        self.assertIsNone(classify.place_prefecture({"country_code": "US", "city": "Los Angeles"}))
        self.assertIsNone(classify.place_prefecture(None))

    def test_resolver_sources(self):
        self.assertEqual(prefecture.resolve("大阪市北区")[0], "大阪府")
        self.assertEqual(prefecture.resolve("横浜市")[0], "神奈川県")
        self.assertEqual(prefecture.resolve("Sapporo")[0], "北海道")
        self.assertEqual(prefecture.resolve("???"), (None, "unmatched"))


class NamingTests(unittest.TestCase):
    def test_series_and_number(self):
        for tname, series, number in (
            ("篝火#10", "篝火", 10),
            ("スマパ！#123", "スマパ", 123),
            ("ウメブラSP8", "ウメブラ", 8),
            ("第3回 マエスマTOP", "マエスマTOP", 3),
            ("スマバトNEXUS１/SUMABATO NEXUS 1", "スマバトNEXUS", 1),
            ("スマバトSP68", "スマバト", 68),
            ("渋谷”達”36 shibuya -tatsu-", '渋谷"達"', 36),          # # の付け忘れ
            ('渋谷"達" FINAL shibuya -tatsu-', '渋谷"達"', 156),       # 最終回 = #155 の次
            ('渋谷"達" #155 shibuya -tatsu-', '渋谷"達"', 155),
            ('渋谷"達" 優勝者杯#1', '渋谷"達"', 1),
        ):
            with self.subTest(tname=tname):
                self.assertEqual(naming.tournament_series(tname), series)
                self.assertEqual(naming.tournament_series_number(tname), number)

    def test_award_label_drops_the_number_individual_keeps_it(self):
        self.assertEqual(naming.tournament_award_label("篝火#10"), "篝火")
        self.assertEqual(naming.tournament_award_label("渋谷”達”36 shibuya -tatsu-"), '渋谷"達"')
        self.assertEqual(naming.tournament_award_label('渋谷"達" FINAL shibuya -tatsu-'), '渋谷"達"')
        self.assertEqual(naming.tournament_individual_label("篝火#10"), "篝火#10")
        self.assertEqual(naming.tournament_individual_label("渋谷”達”36 shibuya -tatsu-"), '渋谷"達"#36')
        self.assertEqual(naming.tournament_individual_label('渋谷"達" FINAL shibuya -tatsu-'), '渋谷"達"#156')

    def test_cancelled_and_test_page(self):
        self.assertTrue(naming.is_cancelled("【中止】スマバト SP #50"))
        self.assertFalse(naming.is_cancelled("スマバト SP #50"))
        self.assertTrue(naming.is_test_page("テスト大会"))

    def test_naming_labels_shape(self):
        labels = naming.naming_labels("篝火#10", "シングルス")
        self.assertEqual(
            labels,
            {
                "series": "篝火",
                "series_number": 10,
                "award_label": "篝火",
                "individual_label": "篝火#10",
                "cancelled": False,
                "test_page": False,
                "series_event": "篝火",
            },
        )

    def test_event_series_splits_smapa_casual(self):
        self.assertEqual(naming.event_series("Weekly Smash Party ～スマパ～#240", "SPECIAL 1on1"), "スマパ")
        self.assertEqual(naming.event_series("Weekly Smash Party ～スマパ～#240", "カジュアル 1on1"), "スマパカジュアル")
        self.assertEqual(naming.event_series("篝火#10", "カジュアル"), "篝火")     # only スマパ is split

    def test_community_series_merges_sibling_series(self):
        self.assertEqual(naming.community_series("スマパ 拡大版"), "スマパ")
        self.assertEqual(naming.community_series("彩Trial"), "彩")
        # 集約対象でないシリーズはそのまま
        self.assertEqual(naming.community_series("篝火"), "篝火")


class CountryTests(unittest.TestCase):
    def test_country_ja(self):
        self.assertEqual(country.country_ja("Japan"), "日本")
        self.assertEqual(country.country_ja("United States"), "アメリカ")
        self.assertIsNone(country.country_ja(None))

    def test_unknown_country_falls_back_to_the_english_name(self):
        self.assertEqual(country.country_ja("Neverland"), "Neverland")

    def test_is_overseas_country(self):
        self.assertFalse(country.is_overseas_country("Japan"))
        self.assertTrue(country.is_overseas_country("Korea, Republic of"))
        # 未登録は「海外と判断しない」(手動表 overseas_manual.json が拾う)
        self.assertFalse(country.is_overseas_country(None))
        self.assertFalse(country.is_overseas_country(""))


class ClassifyUserTests(unittest.TestCase):
    def test_japanese_user_with_city(self):
        got = classify.classify_user({"user_id": 1, "country": "Japan", "city": "横浜市"})
        self.assertEqual(got["geo"], "神奈川県")
        self.assertIn("geo_reason", got)

    def test_user_without_city_or_outside_japan_is_skipped(self):
        self.assertIsNone(classify.classify_user({"user_id": 1, "country": "Japan", "city": None}))
        self.assertIsNone(classify.classify_user({"user_id": 2, "country": "France", "city": "Paris"}))


class RegionModuleContractTests(unittest.TestCase):
    """derive.py が地域モジュールに求めるもの。地域を足したらここが落ちて気づける。"""

    def _region_modules(self):
        import importlib
        root = pathlib.Path(__file__).resolve().parents[1]
        for d in sorted(root.iterdir()):
            if d.is_dir() and (d / "classify.py").exists() and d.name not in ("common", "test"):
                yield d.name, importlib.import_module(f"scripts.{d.name}.classify")

    def test_class_hooks_are_all_or_nothing(self):
        from scripts.common.region import class_support
        for name, mod in self._region_modules():
            with self.subTest(region=name):
                cls = class_support(mod)      # 中途半端な宣言なら SystemExit
                if cls is not None:
                    self.assertTrue(cls.CLASS_LETTERS, f"{name}: CLASS_LETTERS が空")
                    for letter in cls.CLASS_LETTERS:
                        self.assertIsInstance(cls.class_virtual_event_name("Singles", letter), str)

    def test_every_region_declares_the_contract(self):
        found = 0
        for name, mod in self._region_modules():
            found += 1
            with self.subTest(region=name):
                self.assertIsInstance(mod.CLASSIFIER_VERSION, int)
                # 暦を決めるタイムゾーン。日本の暦で他地域を判定しないための必須項目
                self.assertTrue(getattr(mod, "TIMEZONE", None), f"{name}: TIMEZONE が要る")
                ZoneInfo(mod.TIMEZONE)      # 実在するタイムゾーン名か
                self.assertTrue(callable(mod.classify_event))
                self.assertTrue(callable(mod.classify_user))
        self.assertGreaterEqual(found, 1, "少なくとも Japan は見えるはず (他地域の規則はその地域のブランチにあってよい)")


class UpcomingTests(unittest.TestCase):
    """開催予定 (まだイベントのディレクトリが無い大会) に付ける判定。地域ごと。"""

    def test_japan_upcoming_matches_the_event_rules(self):
        sat = int(dt.datetime(2026, 9, 5, 12).timestamp())      # 土曜
        flags = classify.upcoming_flags("篝火#10", "シングルス", 200, sat)
        self.assertTrue(flags["is_weekend"])
        self.assertTrue(flags["is_weekend_real"])
        self.assertFalse(flags["is_restricted"])
        # 大会名の判定は derived.json と同じ定義元を使う
        self.assertTrue(classify.upcoming_flags("風雲 #1 1700未満制限大会", "シングルス", 30, sat)["is_restricted"])
        self.assertTrue(classify.upcoming_flags("プレ大会 スマバト", "シングルス", 30, sat)["is_pre"])
        # プレ大会は週末でもポイント対象外なので is_weekend を落とす (build と同じ規約)
        self.assertFalse(classify.upcoming_flags("プレ大会 スマバト", "シングルス", 30, sat)["is_weekend"])

    def test_japan_force_weekend_needs_the_size(self):
        newyear = int(dt.datetime(2026, 1, 2, 12).timestamp())   # 金曜だが年末年始
        self.assertTrue(classify.upcoming_flags("大会", "シングルス", 200, newyear)["is_weekend"])
        self.assertFalse(classify.upcoming_flags("大会", "シングルス", 20, newyear)["is_weekend"])
        self.assertFalse(classify.upcoming_flags("大会", "シングルス", 200, newyear)["is_weekend_real"])


class ClassBracketTests(unittest.TestCase):
    """大会の中の下位クラス別ブラケット。呼び名は地域ごと (日本 = B/C/D/E クラス)。他地域のテストはその地域のモジュールの隣にある。"""

    def test_japan_letters_and_naming(self):
        self.assertTrue(classify.is_class_phase("Bクラス"))
        self.assertTrue(classify.is_class_phase("B Class"))
        self.assertTrue(classify.is_class_phase("Ｃクラス"))       # 全角
        self.assertFalse(classify.is_class_phase("Winners Bracket"))
        self.assertEqual(classify.class_letter("Ｄクラス"), "D")
        self.assertEqual(classify.class_virtual_event_name("Singles", "B"), "Singles / Bクラス")
        # 仮想イベント ID の採番はこの並び順に依存する (変えると過去の ID がずれる)。B〜E は前のまま、F〜J は後ろに (2026-11-06)
        self.assertEqual(classify.CLASS_LETTERS[:4], ("B", "C", "D", "E"))
        self.assertEqual(classify.CLASS_LETTERS, tuple("BCDEFGHIJ"))
        # マエスマ GRAND WARS の F/G/H class も下位クラス。A クラス (岡スマの上位ブラケット) は本戦
        self.assertTrue(classify.is_class_phase("H class (TOP384)"))
        self.assertEqual(classify.class_letter("F class (TOP192)"), "F")
        self.assertFalse(classify.is_class_phase("Aクラストーナメント(BO5)"))
        self.assertTrue(classify.name_flags("x", "Gクラス")["lower_class"])

    def test_japan_match_phase_pattern_has_word_boundaries(self):
        # matches.json 用のパターンは英字側に語境界がある (subclass などを拾わない)
        self.assertTrue(classify.is_unseparated_class_phase("B class"))
        self.assertFalse(classify.is_unseparated_class_phase("subclass"))

    def test_group_ids_are_region_independent(self):
        from scripts.common.region import class_phase_group_ids
        phases = {"phases": [{"is_class": False}, {"is_class": True}]}
        files = [{"phase_groups": [{"phase_group_id": 7}, {"phase_group_id": 3}]}]
        self.assertEqual(class_phase_group_ids(phases, files), (False, [3, 7]))
        # 全 phase がクラス = イベント自体がクラス大会なので、その試合は本戦扱い
        self.assertEqual(class_phase_group_ids({"phases": [{"is_class": True}]}, files), (True, []))


class DownloadSpecificEventSpecTests(unittest.TestCase):
    """download_specific_event --event が受ける書き方 (URL のどのタブでもよい)。"""

    def test_accepted_forms(self):
        from scripts.common.manual.download_specific_event import parse_event_spec as P
        for spec, want in (
            ("genesis-x2/ultimate-singles", ("genesis-x2", "ultimate-singles")),
            ("tournament/genesis-x2/event/ultimate-singles", ("genesis-x2", "ultimate-singles")),
            ("https://www.start.gg/tournament/genesis-x2/event/ultimate-singles/standings?page=2", ("genesis-x2", "ultimate-singles")),
            ("https://www.start.gg/tournament/3-1700/event/sp-1on1/brackets/1234/5678", ("3-1700", "sp-1on1")),
            ("https://www.start.gg/tournament/genesis-x2/events", ("genesis-x2", None)),
            ("start.gg/tournament/genesis-x2/details", ("genesis-x2", None)),
            ("genesis-x2", ("genesis-x2", None)),
        ):
            with self.subTest(spec=spec):
                self.assertEqual(P(spec), want)

    def test_rejected_forms(self):
        from scripts.common.manual.download_specific_event import parse_event_spec as P
        for spec in ("", "https://www.start.gg/", "https://www.start.gg/tournament//event/x"):
            with self.subTest(spec=spec):
                with self.assertRaises(ValueError):
                    P(spec)


class UpcomingMergeTests(unittest.TestCase):
    """fetch_upcoming: 1 地域 = 複数国。国ごとの一覧を 1 ファイルにまとめる。"""

    def test_merge_dedupes_and_orders(self):
        from scripts.common.fetch_upcoming import merge_upcoming
        us = [{"tournament_id": 2, "start_at": 200}, {"tournament_id": 1, "start_at": 100}]
        ca = [{"tournament_id": 3, "start_at": 150}, {"tournament_id": 2, "start_at": 200}]   # 2 は両国に出る
        merged = merge_upcoming([us, ca])
        self.assertEqual([t["tournament_id"] for t in merged], [1, 3, 2])
        # 国の順を変えても同じ結果 (ファイルが安定する)
        self.assertEqual(merge_upcoming([ca, us]), merged)

    def test_single_country_is_unchanged(self):
        from scripts.common.fetch_upcoming import merge_upcoming
        jp = [{"tournament_id": 5, "start_at": 10}, {"tournament_id": 6, "start_at": 20}]
        self.assertEqual(merge_upcoming([jp]), jp)


class GeoCatalogTests(unittest.TestCase):
    """geo.json (scripts/Japan/geo.py): the single list of units the build and the site read."""

    def test_catalog_meets_the_contract(self):
        cat = geo.catalog()
        self.assertEqual(validate_catalog(cat), [])
        self.assertEqual((cat["region"], cat["unit"], cat["provisional"]), ("Japan", "prefecture", False))
        self.assertEqual(len(cat["units"]), 47)
        self.assertEqual([u["id"] for u in cat["units"]][:3], ["北海道", "青森県", "岩手県"])
        self.assertEqual(cat["units"][12], {"id": "東京都", "order": 13, "name": {"ja": "東京都", "en": "Tokyo"}, "group": "kanto"})
        self.assertEqual(len(cat["groups"]), 8)
        self.assertEqual({sg["id"] for sg in cat["seed_groups"]}, {"minamiKanto", "keihanshin"})

    def test_unit_ids_are_what_classify_writes(self):
        # place.geo / users_derived geo carry the unit id, so the ids must be the names the resolver returns.
        self.assertEqual(classify.PREFECTURES, [u["id"] for u in geo.catalog()["units"]])
        self.assertIn(prefecture.resolve("横浜市")[0], classify.PREFECTURES)
        self.assertEqual(classify.classify_event.__doc__ is not None, True)

    def test_validator_rejects_broken_catalogs(self):
        cat = geo.catalog()
        cat["units"][0]["id"] = cat["units"][1]["id"]
        self.assertTrue(any("not unique" in e for e in validate_catalog(cat)))
        cat = geo.catalog(); cat["groups"][0]["units"] = []
        self.assertTrue(any("cover" in e for e in validate_catalog(cat)))
        cat = geo.catalog(); cat["seed_groups"][0]["units"].append("火星")
        self.assertTrue(any("unknown unit" in e for e in validate_catalog(cat)))


class RegionContractTests(unittest.TestCase):
    """The build reads these keys and attributes without defaults; Japan must provide all of them."""

    def test_japan_modules_meet_the_contract(self):
        self.assertEqual(event_contract.check_region_modules("Japan"), [])
        self.assertEqual(country.COUNTRY_CODES, frozenset({"JP"}))

    def test_japan_event_output_meets_the_contract(self):
        from types import SimpleNamespace
        base = {"classifier_version": classify.CLASSIFIER_VERSION, "event_id": 1, "tournament_name": "篝火#18",
                "event_name": "Singles", "num_entrants": 100, "is_class_virtual": False, "parent_event_id": None,
                "class_letter": None, "is_offline": True, "results": {}}
        ctx = SimpleNamespace(attr={"timestamp": 1_750_000_000, "end_timestamp": None, "num_entrants": 100,
                                    "place": {"country_code": "JP", "city": "横浜市", "venue_address": ""}},
                              tname="篝火#18", ename="Singles", phases=None, class_phase_files=[])
        cur = classify.classify_event(base, ctx)
        self.assertEqual(event_contract.check_event(cur), [])
        self.assertEqual(cur["place"]["geo"], "神奈川県")

    def test_check_event_reports_missing_keys(self):
        cur = {"names": {"pre": False}, "calendar": None, "naming": {}, "place": {}}
        errs = event_contract.check_event(cur)
        self.assertTrue(any(e.startswith("names: missing") for e in errs))
        self.assertTrue(any(e.startswith("naming: missing") for e in errs))
        self.assertTrue(any(e.startswith("place: missing") for e in errs))


class SpecialRulesSquadStrikeTests(unittest.TestCase):
    """2026-09-25 追加: Squad Strike / ビンゴ / 九龍#15 の TO トーナメントは特殊ルール。"""

    def test_new_patterns(self):
        for tname, ename in [("Tokyo Nights #35", "Ultimate: Squad Strike!"),
                             ("WINNER! -SQUAD STRIKE- LFS", "SQUAD STRIKE"),
                             ("渋谷BeeSmash BIG 3", "Team Bingo Cup(3x3 Bingo)"),
                             ("九龍#15withスマバト15th anniversary", "TO トーナメント")]:
            self.assertTrue(classify.name_flags(tname, ename)["special_rules"], (tname, ename))

    def test_to_is_exact_only(self):
        self.assertFalse(classify.name_flags("TOKYO大会", "TOKYO トーナメント")["special_rules"])
        self.assertFalse(classify.name_flags("九龍#16", "1on1 トーナメント")["special_rules"])
        self.assertFalse(classify.name_flags("篝火#15", "シングルス / Singles")["special_rules"])



class NumberingLabelTests(unittest.TestCase):
    """2026-10-19: 番号が二重 (渋谷大乱第二陣2 / 桜梅桃李第弐幕 2) や崩れ (スマえもん第) にならない。"""

    def test_labels(self):
        cases = [
            # (大会名, award_label, individual_label)
            ("渋谷大乱 第二陣/SHIBUYA DAIRAN -Second Strike-", "渋谷大乱", "渋谷大乱第二陣"),
            ("桜梅桃李 第弐幕/OH-BAI-TOH-RI 2", "桜梅桃李", "桜梅桃李第弐幕"),
            ("スマわんこ 11杯目", "スマわんこ", "スマわんこ11杯目"),
            ("並木路2nd", "並木路", "並木路2nd"),
            ("るゆぶらっ！其の弐", None, "るゆぶらっ！其の弐"),
            ("スマえもん第22話", "スマえもん", "スマえもん22"),
            ("第76.5回 美らブラSP ビギナーズ杯", "美らブラSPビギナーズ杯", "美らブラSPビギナーズ杯76.5"),
            ("【お昼食えます】第３回ACDオフスマ", "ACDオフスマ", "ACDオフスマ3"),
            ("カリスマSP17_", None, "カリスマ17"),
            # 漢字の地名・ブランド (九龍・四日市) は番号として数えない
            ("九龍#9withスマバト", None, "九龍#9"),
            ("ベルスマin四日市#4", None, "ベルスマin四日市#4"),
            ("growup_3", None, "growup_3"),
            ("第27回兵庫県対戦会", "兵庫県対戦会", "兵庫県対戦会27"),
        ]
        for name, award, indiv in cases:
            if award is not None:
                self.assertEqual(naming.tournament_award_label(name), award, name)
            self.assertEqual(naming.tournament_individual_label(name), indiv, name)
