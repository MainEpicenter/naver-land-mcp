"""naver-land-mcp 단위 테스트.

표준 라이브러리 unittest 기반 (외부 패키지 미설치 환경에서도 실행 가능, pytest 호환).
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

# 프로젝트 루트를 import 경로에 추가
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# requests / fastmcp 미설치 환경에서도 로직 단위 테스트가 가능하도록 최소 스텁 주입
if "requests" not in sys.modules:
    _req_mod = types.ModuleType("requests")

    class _RequestException(Exception):
        pass

    class _HTTPError(_RequestException):
        def __init__(self, *args, response=None, **kwargs):
            super().__init__(*args)
            self.response = response

    class _Session:
        def __init__(self):
            self.headers = {}

        def get(self, *args, **kwargs):
            raise NotImplementedError

        def close(self):
            pass

    _req_mod.RequestException = _RequestException
    _req_mod.HTTPError = _HTTPError
    _req_mod.Session = _Session
    sys.modules["requests"] = _req_mod

if "fastmcp" not in sys.modules:
    _fm_mod = types.ModuleType("fastmcp")

    class _FastMCP:
        def __init__(self, name):
            self.name = name

        def tool(self, fn):
            return fn

        def run(self):
            pass

    _fm_mod.FastMCP = _FastMCP
    sys.modules["fastmcp"] = _fm_mod

import filter as filter_mod
import naver_land
import report as report_mod
import server as server_mod
import snapshot as snapshot_mod


class TestFilter(unittest.TestCase):
    def test_parse_price_variants(self):
        self.assertEqual(filter_mod.parse_price("32억"), 320000)
        self.assertEqual(filter_mod.parse_price("6억 5,000"), 65000)
        self.assertEqual(filter_mod.parse_price("6억 5천"), 65000)
        self.assertEqual(filter_mod.parse_price("5천"), 5000)
        self.assertEqual(filter_mod.parse_price("9,500"), 9500)
        self.assertIsNone(filter_mod.parse_price(""))
        self.assertIsNone(filter_mod.parse_price("   "))

    def test_filter_and_rank_sale_and_rent(self):
        raw_sale = [
            {
                "articleNo": "1",
                "_complexNo": "100",
                "_complexName": "테스트단지",
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "10억",
                "area1": 100.0,
                "area2": 84.0,
            },
            {
                "articleNo": "2",
                "_complexNo": "100",
                "_complexName": "테스트단지",
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "8억 5,000",
                "area1": 100.0,
                "area2": 84.0,
            },
            {
                "articleNo": "3",
                "_complexNo": "100",
                "_complexName": "테스트단지",
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "5억",
                "area1": 80.0,
                "area2": 59.0,
            },
        ]
        items = filter_mod.filter_and_rank(raw_sale, price_min=60000, price_max=110000)
        self.assertEqual([i["articleNo"] for i in items], ["2", "1"])

        raw_rent = [
            {
                "articleNo": "10",
                "tradeTypeCode": "B2",
                "tradeTypeName": "월세",
                "dealOrWarrantPrc": "5,000",
                "rentPrc": "120",
            },
            {
                "articleNo": "11",
                "tradeTypeCode": "B2",
                "tradeTypeName": "월세",
                "dealOrWarrantPrc": "3,000",
                "rentPrc": 150,
            },
        ]
        rent_items = filter_mod.filter_and_rank(raw_rent, price_min=0, price_max=10000)
        self.assertEqual([i["articleNo"] for i in rent_items], ["11", "10"])
        self.assertEqual(rent_items[0]["rentPrice"], 150)
        self.assertEqual(rent_items[1]["rentPrice"], 120)

    def test_string_and_invalid_area_supply(self):
        str_area = filter_mod.format_article({
            "articleNo": "20",
            "tradeTypeCode": "A1",
            "dealOrWarrantPrc": "10억",
            "area1": "100.0",
        })
        self.assertEqual(str_area["pricePerPyeong"], 3305)

        bad_area = filter_mod.format_article({
            "articleNo": "21",
            "tradeTypeCode": "A1",
            "dealOrWarrantPrc": "10억",
            "area1": "-",
        })
        self.assertIsNone(bad_area["pricePerPyeong"])

    def test_building_filter_dedup_and_summary(self):
        items = [
            {
                "articleNo": "1",
                "building": "110동",
                "floor": "2/10",
                "areaExclusive": 79,
                "price": 82000,
                "priceStr": "8억 2,000",
                "rentPrice": None,
            },
            {
                # 동일 호실 중복 중개 매물
                "articleNo": "2",
                "building": "110동",
                "floor": "2/10",
                "areaExclusive": 79,
                "price": 82000,
                "priceStr": "8억 2,000",
                "rentPrice": None,
            },
            {
                "articleNo": "3",
                "building": "110동",
                "floor": "8/10",
                "areaExclusive": 79,
                "price": 90000,
                "priceStr": "9억",
                "rentPrice": None,
            },
            {
                "articleNo": "4",
                "building": "10동",
                "floor": "3/10",
                "areaExclusive": 55,
                "price": 68000,
                "priceStr": "6억 8,000",
                "rentPrice": None,
            },
            {
                "articleNo": "5",
                "building": "2동",
                "floor": "1/10",
                "areaExclusive": 55,
                "price": 65000,
                "priceStr": "6억 5,000",
                "rentPrice": None,
            },
            {
                "articleNo": "6",
                "building": "1101동",
                "floor": "5/15",
                "areaExclusive": 84,
                "price": 95000,
                "priceStr": "9억 5,000",
                "rentPrice": None,
            },
            {
                "articleNo": "7",
                "building": "A동",
                "floor": "4/10",
                "areaExclusive": 59,
                "price": 71000,
                "priceStr": "7억 1,000",
                "rentPrice": None,
            },
            {
                "articleNo": "8",
                "building": None,
                "floor": "1/5",
                "areaExclusive": 59,
                "price": 70000,
                "priceStr": "7억",
                "rentPrice": None,
            },
        ]

        # 동 필터: "110"과 "110동" 모두 "110동"만 매칭 ("10동", "1101동" 제외)
        only_110 = filter_mod.filter_by_building(items, "110")
        self.assertEqual([x["articleNo"] for x in only_110], ["1", "2", "3"])
        self.assertEqual(
            [x["articleNo"] for x in filter_mod.filter_by_building(items, " 110동 ")],
            ["1", "2", "3"],
        )

        # 중복 제거
        deduped = filter_mod.deduplicate_articles(only_110)
        self.assertEqual([x["articleNo"] for x in deduped], ["1", "3"])

        # 동별 요약 및 자연 정렬 순서 검증
        summary = filter_mod.summarize_by_building(items)
        self.assertEqual(
            [s["building"] for s in summary],
            ["2동", "10동", "110동", "1101동", "A동", "미상"],
        )
        s110 = next(s for s in summary if s["building"] == "110동")
        self.assertEqual(s110["rawCount"], 3)
        self.assertEqual(s110["uniqueCount"], 2)
        self.assertEqual(s110["areas"], [79])
        self.assertEqual(s110["minPrice"], 82000)
        self.assertEqual(s110["maxPrice"], 90000)
        self.assertEqual(s110["minPriceStr"], "8억 2,000")
        self.assertEqual(s110["maxPriceStr"], "9억")


class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.snap_dir = self.tmpdir.name
        self.snap_path = os.path.join(self.snap_dir, "snapshot.json")
        self.p_dir = patch.object(snapshot_mod, "SNAPSHOT_DIR", self.snap_dir)
        self.p_path = patch.object(snapshot_mod, "SNAPSHOT_PATH", self.snap_path)
        self.p_dir.start()
        self.p_path.start()

    def tearDown(self):
        self.p_dir.stop()
        self.p_path.stop()
        self.tmpdir.cleanup()

    def test_saves_complex_name_from_formatted_article(self):
        articles = [
            {
                "articleNo": "A1",
                "complexNo": "100",
                "name": "가천대역두산위브",
                "price": 70000,
                "priceStr": "7억",
                "building": "101동",
                "floor": "5/15",
                "areaExclusive": 84.9,
            }
        ]
        diff1 = snapshot_mod.compare_with_previous(articles, complex_nos=["100"])
        self.assertTrue(diff1["is_first_run"])

        # 매물이 삭제된 경우 complexName이 비어있지 않아야 함
        diff2 = snapshot_mod.compare_with_previous([], complex_nos=["100"])
        self.assertFalse(diff2["is_first_run"])
        self.assertEqual(diff2["removed_count"], 1)
        self.assertEqual(diff2["removed"][0]["complexName"], "가천대역두산위브")

    def test_per_complex_merge_does_not_overwrite_other_complexes(self):
        a_articles = [
            {"articleNo": "A1", "complexNo": "100", "name": "A단지", "price": 70000, "priceStr": "7억"}
        ]
        b_articles = [
            {"articleNo": "B1", "complexNo": "200", "name": "B단지", "price": 90000, "priceStr": "9억"}
        ]

        snapshot_mod.compare_with_previous(a_articles, complex_nos=["100"])
        diff_b = snapshot_mod.compare_with_previous(b_articles, complex_nos=["200"])

        # B단지 첫 조회 시 A단지가 삭제된 것으로 오탐되지 않아야 함
        self.assertTrue(diff_b["is_first_run"])
        self.assertEqual(diff_b["removed_count"], 0)

        # 다시 A단지 조회(가격 변동) 시 이전 A단지 스냅샷이 유지돼 있어야 함
        a_updated = [
            {"articleNo": "A1", "complexNo": "100", "name": "A단지", "price": 68000, "priceStr": "6억 8,000"}
        ]
        diff_a2 = snapshot_mod.compare_with_previous(a_updated, complex_nos=["100"])
        self.assertFalse(diff_a2["is_first_run"])
        self.assertEqual(diff_a2["price_changed_count"], 1)
        self.assertEqual(diff_a2["price_changed"][0]["prevPrice"], "7억")

    def test_corrupted_snapshot_is_handled_safely(self):
        with open(self.snap_path, "w", encoding="utf-8") as f:
            f.write("{broken json")
        self.assertEqual(snapshot_mod.load_snapshot(), {})

    def test_per_complex_timestamps_isolated(self):
        a_articles = [
            {"articleNo": "A1", "complexNo": "100", "name": "A단지", "price": 70000, "priceStr": "7억"}
        ]
        b_articles = [
            {"articleNo": "B1", "complexNo": "200", "name": "B단지", "price": 90000, "priceStr": "9억"}
        ]

        class _FakeDT:
            def __init__(self, iso_val):
                self._iso = iso_val

            def isoformat(self, timespec="seconds"):
                return self._iso

        with patch.object(snapshot_mod, "datetime") as mock_dt:
            mock_dt.now.side_effect = [
                _FakeDT("2026-12-18T10:00:00"),
                _FakeDT("2026-12-18T14:00:00"),
                _FakeDT("2026-12-18T15:00:00"),
            ]
            snapshot_mod.compare_with_previous(a_articles, complex_nos=["100"])
            snapshot_mod.compare_with_previous(b_articles, complex_nos=["200"])
            diff_a2 = snapshot_mod.compare_with_previous(a_articles, complex_nos=["100"])

        self.assertEqual(diff_a2["previous_timestamp"], "2026-12-18T10:00:00")

    def test_price_filter_change_does_not_corrupt_snapshot(self):
        all_articles = [
            {"articleNo": "A1", "complexNo": "100", "name": "A단지", "price": 50000, "priceStr": "5억"},
            {"articleNo": "A2", "complexNo": "100", "name": "A단지", "price": 80000, "priceStr": "8억"},
        ]
        snapshot_mod.compare_with_previous(all_articles, complex_nos=["100"])

        # 가격 범위를 7억~9억으로 좁혀 조회해도 5억 매물이 삭제 오탐되거나 스냅샷에서 유실되지 않아야 함
        diff_filtered = snapshot_mod.compare_with_previous(
            all_articles,
            complex_nos=["100"],
            price_min=70000,
            price_max=90000,
        )
        self.assertEqual(diff_filtered["removed_count"], 0)
        self.assertEqual(diff_filtered["new_count"], 0)
        self.assertEqual(diff_filtered["unchanged_count"], 1)
        self.assertEqual(diff_filtered["total_current"], 1)

        # 스냅샷 파일에는 5억 매물도 그대로 유지되어 있어야 함
        saved = snapshot_mod.load_snapshot()
        self.assertIn("A1", saved["articles"])
        self.assertIn("A2", saved["articles"])


class TestReport(unittest.TestCase):
    def test_pyeong_matched_market_low_badge(self):
        complexes = [
            {
                "name": "테스트단지",
                "address": "서울시 강남구",
                "articleCount": 2,
                "pyeongs": [
                    {
                        "pyeongName": "59A",
                        "exclusiveArea": "59.9",
                        "kbMarketPrice": {"dealLow": 80000, "dealHigh": 85000},
                    },
                    {
                        "pyeongName": "84A",
                        "exclusiveArea": "84.9",
                        "kbMarketPrice": {"dealLow": 120000, "dealHigh": 130000},
                    },
                ],
                "articles": [
                    # 59㎡ 매물 8.2억 -> 59㎡ 시세하한(8억) 초과이므로 ⭐ 없어야 함 (84㎡ 하한 12억과 비교되면 안 됨)
                    {
                        "building": "101동",
                        "floor": "5/20",
                        "priceStr": "8억 2,000",
                        "price": 82000,
                        "areaExclusive": 59.9,
                        "direction": "남향",
                    },
                    # 84㎡ 매물 11.8억 -> 84㎡ 시세하한(12억) 이하이므로 ⭐ 붙어야 함
                    {
                        "building": "102동",
                        "floor": "10/20",
                        "priceStr": "11억 8,000",
                        "price": 118000,
                        "areaExclusive": 84.9,
                        "direction": "남향",
                    },
                ],
            }
        ]
        changes = {"is_first_run": True, "total_current": 2}
        md = report_mod.format_report(complexes, changes)
        self.assertIn("1. 101동 5/20 | **8억 2,000**", md)
        self.assertNotIn("⭐1. 101동", md)
        self.assertIn("⭐2. 102동 10/20 | **11억 8,000**", md)

    def test_real_deal_shown_without_kab_market_price(self):
        # 1) KB시세만 있고 한국부동산원 시세가 없는 경우
        cx_kb_only = [
            {
                "name": "KB단지",
                "articleCount": 0,
                "articles": [],
                "pyeongs": [
                    {
                        "pyeongName": "84A",
                        "exclusiveArea": "84.9",
                        "kbMarketPrice": {"dealLow": 90000, "dealHigh": 100000},
                        "realDeals": [{"date": "2026-11-01", "price": 95000, "floor": 12}],
                    }
                ],
            }
        ]
        md_kb = report_mod.format_report(cx_kb_only, {"is_first_run": True, "total_current": 0})
        self.assertIn("[KB부동산] 9억 ~ 10억 | 실거래: 9억 5,000(12층, 2026-11-01)", md_kb)

        # 2) 양쪽 시세 모두 없고 실거래가만 있는 경우
        cx_deal_only = [
            {
                "name": "신축단지",
                "articleCount": 0,
                "articles": [],
                "pyeongs": [
                    {
                        "pyeongName": "84A",
                        "exclusiveArea": "84.9",
                        "realDeals": [{"date": "2026-12-01", "price": 88000, "floor": 8}],
                    }
                ],
            }
        ]
        md_deal = report_mod.format_report(cx_deal_only, {"is_first_run": True, "total_current": 0})
        self.assertIn("[실거래] 8억 8,000(8층, 2026-12-01)", md_deal)

    def test_none_fields_do_not_render_literal_none(self):
        complexes = [
            {
                "name": "널테스트단지",
                "articleCount": 1,
                "pyeongs": [],
                "articles": [
                    {
                        "building": None,
                        "floor": None,
                        "priceStr": "7억",
                        "price": 70000,
                        "areaExclusive": None,
                        "direction": None,
                        "tags": None,
                    }
                ],
            }
        ]
        changes = {
            "is_first_run": False,
            "previous_timestamp": "2026-12-18T10:00:00",
            "new_count": 1,
            "removed_count": 1,
            "price_changed_count": 0,
            "unchanged_count": 0,
            "new": [
                {
                    "name": "널테스트단지",
                    "building": None,
                    "floor": None,
                    "priceStr": "7억",
                    "areaExclusive": None,
                }
            ],
            "removed": [
                {
                    "complexName": "널테스트단지",
                    "building": None,
                    "floor": None,
                    "priceStr": "6억 5,000",
                }
            ],
            "price_changed": [],
        }
        md = report_mod.format_report(complexes, changes)
        self.assertNotIn("None", md)
        self.assertIn("?㎡", md)


class TestNaverLandClient(unittest.TestCase):
    def _make_resp(self, status_code=200, payload=None):
        resp = MagicMock()
        resp.status_code = status_code
        resp.json.return_value = payload if payload is not None else {}
        resp.raise_for_status.return_value = None
        return resp

    @patch.object(naver_land.time, "sleep")
    def test_401_refreshes_jwt_and_succeeds(self, _mock_sleep):
        client = naver_land.NaverLandClient()
        sess = MagicMock()
        sess.get.side_effect = [
            self._make_resp(401),
            self._make_resp(200, {"regionList": [{"cortarName": "서울시"}]}),
        ]

        ensure_calls = 0

        def fake_ensure():
            nonlocal ensure_calls
            if client._session is None or client._jwt is None:
                ensure_calls += 1
                client._session = sess
                client._jwt = f"token-{ensure_calls}"

        client._ensure_session = fake_ensure
        data = client._get("/regions/list")
        self.assertEqual(ensure_calls, 2)
        self.assertEqual(data["regionList"][0]["cortarName"], "서울시")

    @patch.object(naver_land.time, "sleep")
    def test_404_does_not_retry(self, mock_sleep):
        client = naver_land.NaverLandClient()
        sess = MagicMock()
        sess.get.return_value = self._make_resp(404)
        client._session = sess
        client._jwt = "tok"

        with self.assertRaises(RuntimeError) as ctx:
            client._get("/complexes/999999999")
        self.assertIn("HTTP 404", str(ctx.exception))
        self.assertEqual(sess.get.call_count, 1)
        mock_sleep.assert_not_called()

    @patch.object(naver_land.time, "sleep")
    def test_429_retries_then_succeeds(self, mock_sleep):
        client = naver_land.NaverLandClient()
        sess = MagicMock()
        sess.get.side_effect = [
            self._make_resp(429),
            self._make_resp(200, {"ok": True}),
        ]
        client._session = sess
        client._jwt = "tok"

        data = client._get("/search")
        self.assertEqual(data, {"ok": True})
        self.assertEqual(sess.get.call_count, 2)
        self.assertGreaterEqual(mock_sleep.call_count, 1)

    def test_select_target_pyeongs_matches_article_areas(self):
        pyeongs = [
            {"pyeongNo": "1", "exclusiveArea": "59.9"},
            {"pyeongNo": "2", "exclusiveArea": "84.9"},
            {"pyeongNo": "3", "exclusiveArea": "114.5"},
        ]
        articles = [{"areaExclusive": 84.95}]
        selected = naver_land._select_target_pyeongs(pyeongs, articles, max_pyeongs=3)
        self.assertEqual([p["pyeongNo"] for p in selected], ["2"])

    @patch.object(naver_land.time, "sleep")
    def test_ensure_session_network_error_retries_and_closes_on_reset(self, _mock_sleep):
        client = naver_land.NaverLandClient()
        old_sess = MagicMock()
        client._session = old_sess
        client._jwt = "old-jwt"
        client._reset_session()
        old_sess.close.assert_called_once()
        self.assertIsNone(client._session)
        self.assertIsNone(client._jwt)

        good_sess = MagicMock()
        good_sess.get.return_value = self._make_resp(200, {"ok": True})
        calls = 0

        def flaky_ensure():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise naver_land.requests.RequestException("temporary timeout")
            client._session = good_sess
            client._jwt = "fresh-jwt"

        client._ensure_session = flaky_ensure
        data = client._get("/regions/list")
        self.assertEqual(calls, 2)
        self.assertEqual(data, {"ok": True})

    @patch.object(naver_land.time, "sleep")
    def test_401_does_not_consume_retry_budget_and_bad_json_fails_fast(self, mock_sleep):
        client = naver_land.NaverLandClient()
        sess = MagicMock()
        sess.get.side_effect = [
            self._make_resp(401),
            self._make_resp(200, {"ok": "recovered"}),
        ]

        def fake_ensure():
            if client._session is None or client._jwt is None:
                client._session = sess
                client._jwt = "jwt-new"

        client._ensure_session = fake_ensure
        with patch.object(naver_land, "MAX_RETRIES", 1):
            data = client._get("/search")
        self.assertEqual(data, {"ok": "recovered"})

        # 비-JSON 응답(ValueError)은 재시도 없이 즉시 RuntimeError 발생
        bad_resp = self._make_resp(200)
        bad_resp.json.side_effect = ValueError("Expecting value")
        sess2 = MagicMock()
        sess2.get.return_value = bad_resp
        client2 = naver_land.NaverLandClient()
        client2._session = sess2
        client2._jwt = "tok"
        mock_sleep.reset_mock()

        with self.assertRaises(RuntimeError) as ctx:
            client2._get("/search")
        self.assertIn("비정상 JSON", str(ctx.exception))
        self.assertEqual(sess2.get.call_count, 1)
        mock_sleep.assert_not_called()

    def test_search_complex_by_name_prefers_exact_match(self):
        client = naver_land.NaverLandClient()
        with patch.object(
            client,
            "_get",
            return_value={
                "complexes": [
                    {"complexNo": "111", "complexName": "래미안강남포레스트"},
                    {"complexNo": "222", "complexName": "래미안강남"},
                ]
            },
        ):
            self.assertEqual(client.search_complex_by_name("래미안강남"), "222")

    @patch.object(naver_land.time, "sleep")
    def test_ensure_session_closes_temp_session_on_failure(self, _mock_sleep):
        client = naver_land.NaverLandClient()
        temp_sess = MagicMock()
        temp_sess.headers = {}
        bad_main_resp = MagicMock()
        bad_main_resp.text = "<html>no jwt here</html>"
        bad_main_resp.raise_for_status.return_value = None
        temp_sess.get.return_value = bad_main_resp

        with patch.object(naver_land.requests, "Session", return_value=temp_sess):
            with self.assertRaises(RuntimeError) as ctx:
                client._ensure_session()

        self.assertIn("JWT 토큰을 찾지 못했습니다", str(ctx.exception))
        temp_sess.close.assert_called_once()
        self.assertIsNone(client._session)
        self.assertIsNone(client._jwt)


class TestServerTools(unittest.TestCase):
    def test_get_complex_info_distinguishes_missing_input_vs_not_found(self):
        res_empty = json.loads(server_mod.get_complex_info())
        self.assertIn("입력하세요", res_empty["error"])

        with patch.object(server_mod, "search_complex_by_name", return_value=None):
            res_not_found = json.loads(server_mod.get_complex_info(complex_name="없는단지"))
            self.assertIn("찾을 수 없습니다", res_not_found["error"])

    def test_list_districts_uses_public_get_sido_list(self):
        with patch.object(
            server_mod,
            "get_sido_list",
            return_value=[{"cortarName": "서울시", "cortarNo": "1100000000"}],
        ) as mock_fn:
            res = json.loads(server_mod.list_districts())
            mock_fn.assert_called_once()
            self.assertEqual(res["sido"][0]["name"], "서울시")

    def test_search_apartments_validation_and_error_json(self):
        res_trade = json.loads(server_mod.search_apartments("강남구", trade_type="Z9"))
        self.assertIn("거래 유형", res_trade["error"])

        res_range = json.loads(
            server_mod.search_apartments("강남구", price_min=90000, price_max=50000)
        )
        self.assertIn("가격 범위", res_range["error"])

        with patch.object(
            server_mod,
            "crawl_district",
            side_effect=ValueError("서울시은 범위가 너무 넓습니다."),
        ):
            res_city = json.loads(server_mod.search_apartments("서울시"))
            self.assertIn("범위가 너무 넓습니다", res_city["error"])

    def test_watch_complexes_empty_and_all_not_found_skips_snapshot(self):
        empty_res = server_mod.watch_complexes(["  ", ""])
        self.assertIn("1개 이상 입력", empty_res)

        with patch.object(
            server_mod,
            "watch_complexes_data",
            return_value={
                "complexes": [{"name": "없는단지", "error": "단지를 찾을 수 없음: 없는단지"}],
                "all_articles": [],
                "unfiltered_articles": [],
                "complex_nos": [],
            },
        ), patch.object(server_mod, "compare_with_previous") as mock_cmp:
            report = server_mod.watch_complexes(["없는단지"])

        mock_cmp.assert_not_called()
        self.assertNotIn("첫 실행", report)
        self.assertIn("단지를 찾을 수 없음: 없는단지", report)

    def test_get_complex_articles_flow_and_validation(self):
        # 입력 검증
        res_empty = json.loads(server_mod.get_complex_articles())
        self.assertIn("입력하세요", res_empty["error"])

        res_trade = json.loads(
            server_mod.get_complex_articles(complex_id="3089", trade_type="X1")
        )
        self.assertIn("거래 유형", res_trade["error"])

        res_range = json.loads(
            server_mod.get_complex_articles(
                complex_id="3089", price_min=90000, price_max=50000
            )
        )
        self.assertIn("가격 범위", res_range["error"])

        with patch.object(server_mod, "search_complex_by_name", return_value=None):
            res_not_found = json.loads(
                server_mod.get_complex_articles(complex_name="없는단지")
            )
            self.assertIn("찾을 수 없습니다", res_not_found["error"])

        # 정상 조회 (전체 + 동별 요약 + 중복 제거 + 특정 동 필터)
        fake_detail = {"complexName": "석수LG빌리지", "address": "경기도 안양시 만안구 석수동"}
        fake_articles = [
            {
                "articleNo": "1",
                "buildingName": "110동",
                "floorInfo": "2/10",
                "area1": 106.0,
                "area2": 79,
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "8억 2,000",
            },
            {
                "articleNo": "2",
                "buildingName": "110동",
                "floorInfo": "2/10",
                "area1": 106.0,
                "area2": 79,
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "8억 2,000",
            },
            {
                "articleNo": "3",
                "buildingName": "404동",
                "floorInfo": "1/10",
                "area1": 78.0,
                "area2": 55,
                "tradeTypeCode": "A1",
                "tradeTypeName": "매매",
                "dealOrWarrantPrc": "6억 8,000",
            },
        ]

        with patch.object(
            naver_land._client, "get_complex_detail", return_value=fake_detail
        ), patch.object(
            naver_land._client, "get_articles", return_value=fake_articles
        ), patch.object(
            server_mod, "search_complex_by_name", return_value="3089"
        ):
            res = json.loads(server_mod.get_complex_articles(complex_name="석수LG빌리지"))
            self.assertEqual(res["complexName"], "석수LG빌리지")
            self.assertEqual(res["rawCount"], 3)
            self.assertEqual(res["uniqueCount"], 2)
            self.assertEqual(res["count"], 2)
            self.assertEqual(res["buildingCount"], 2)
            self.assertEqual(
                [b["building"] for b in res["buildings"]], ["110동", "404동"]
            )

            res_raw = json.loads(
                server_mod.get_complex_articles(
                    complex_name="석수LG빌리지", building="110", deduplicate=False
                )
            )
            self.assertEqual(res_raw["buildingFilter"], "110")
            self.assertEqual(res_raw["count"], 2)
            self.assertEqual(res_raw["buildingCount"], 1)
            self.assertEqual(res_raw["buildings"][0]["building"], "110동")


if __name__ == "__main__":
    unittest.main()
