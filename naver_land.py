"""네이버 부동산 내부 API 호출 모듈.

JWT Bearer 토큰이 필요하며, 메인 페이지 HTML에서 추출한다.
요청마다 requests.Session을 유지해 쿠키/토큰을 재사용한다.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Optional

import requests

from config import (
    API_BASE,
    BROWSER_HEADERS,
    DEFAULT_MAX_COMPLEXES,
    DEFAULT_PRICE_MAX,
    DEFAULT_PRICE_MIN,
    MAIN_PAGE_URL,
    MAX_RETRIES,
    REQUEST_DELAY_SEC,
    REQUEST_TIMEOUT_SEC,
    RETRY_DELAY_SEC,
    TRADE_TYPES,
    USER_AGENT,
)

_JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+")


class NaverLandClient:
    """네이버 부동산 API 클라이언트. 세션/토큰 생명주기 관리."""

    def __init__(self) -> None:
        self._session: Optional[requests.Session] = None
        self._jwt: Optional[str] = None
        self._last_request_ts: float = 0.0
        self._lock = threading.RLock()

    def _reset_session(self) -> None:
        """세션 및 JWT 토큰 초기화 (만료/인증 오류 시 재발급용)."""
        with self._lock:
            if self._session is not None:
                try:
                    self._session.close()
                except Exception:
                    pass
            self._session = None
            self._jwt = None

    def _throttle(self) -> None:
        """요청 간 최소 REQUEST_DELAY_SEC 간격 보장."""
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_request_ts
            if self._last_request_ts > 0 and elapsed < REQUEST_DELAY_SEC:
                time.sleep(REQUEST_DELAY_SEC - elapsed)
            self._last_request_ts = time.monotonic()

    def _ensure_session(self) -> None:
        """Session + JWT 확보. 최초 호출 시 메인 페이지에서 토큰 추출."""
        with self._lock:
            if self._session is not None and self._jwt is not None:
                return
            sess = requests.Session()
            sess.headers.update({
                "User-Agent": USER_AGENT,
                "Accept-Language": "ko-KR,ko;q=0.9",
            })
            try:
                self._throttle()
                r = sess.get(MAIN_PAGE_URL, timeout=REQUEST_TIMEOUT_SEC)
                r.raise_for_status()
                tokens = _JWT_PATTERN.findall(r.text)
                if not tokens:
                    raise RuntimeError("네이버 부동산 메인페이지에서 JWT 토큰을 찾지 못했습니다.")
            except Exception:
                try:
                    sess.close()
                except Exception:
                    pass
                raise
            self._session = sess
            self._jwt = tokens[0]

    def _headers(self) -> dict:
        assert self._jwt is not None
        return {
            **BROWSER_HEADERS,
            "Authorization": f"Bearer {self._jwt}",
        }

    def _get(self, path: str, params: Optional[dict] = None) -> dict:
        """Rate limiting + 401/403 토큰 재발급 + 429/5xx 재시도 포함 GET 요청."""
        url = f"{API_BASE}{path}"
        last_exc: Optional[Exception] = None
        token_refreshed = False
        attempt = 0

        while attempt < MAX_RETRIES:
            try:
                with self._lock:
                    self._ensure_session()
                    assert self._session is not None
                    self._throttle()
                    sess = self._session
                    headers = self._headers()

                resp = sess.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT_SEC,
                )
                if resp.status_code in (401, 403) and not token_refreshed:
                    token_refreshed = True
                    self._reset_session()
                    continue
                if resp.status_code == 429 or 500 <= resp.status_code < 600:
                    last_exc = requests.HTTPError(
                        f"HTTP {resp.status_code}", response=resp
                    )
                    attempt += 1
                    if attempt < MAX_RETRIES:
                        time.sleep(RETRY_DELAY_SEC)
                    continue
                if 400 <= resp.status_code < 500:
                    raise RuntimeError(
                        f"{path} 클라이언트 오류 HTTP {resp.status_code}"
                    )
                resp.raise_for_status()
                try:
                    data = resp.json()
                except ValueError as e:
                    raise RuntimeError(f"{path} 비정상 JSON 응답: {e}") from e
                # 네이버 API는 200이어도 error 필드를 반환할 수 있음
                if isinstance(data, dict) and data.get("error"):
                    err = data["error"]
                    raise RuntimeError(
                        f"API 오류 {err.get('code')}: {err.get('message')} (path={path})"
                    )
                return data
            except requests.RequestException as e:
                last_exc = e
                attempt += 1
                if attempt < MAX_RETRIES:
                    time.sleep(RETRY_DELAY_SEC)

        raise RuntimeError(f"{path} 요청 실패 (재시도 {MAX_RETRIES}회 소진): {last_exc}")

    # ---- 공개 API ----

    def get_sido_list(self) -> list[dict]:
        """전국 시/도 목록 조회."""
        data = self._get("/regions/list", {"cortarNo": "0000000000"})
        return data.get("regionList", [])

    def get_dong_list(self, cortar_no: str) -> list[dict]:
        """구/시 cortarNo → 하위 동 목록."""
        data = self._get("/regions/list", {"cortarNo": cortar_no})
        return data.get("regionList", [])

    def get_complexes(self, dong_code: str) -> list[dict]:
        """동 cortarNo → 아파트 단지 목록."""
        data = self._get(
            "/regions/complexes",
            {"cortarNo": dong_code, "realEstateType": "APT", "order": ""},
        )
        return data.get("complexList", [])

    def get_articles(self, complex_no: str, trade_type: str = "A1") -> list[dict]:
        """단지 번호 → 매물 목록 (페이지 전체 수집)."""
        all_articles: list[dict] = []
        page = 1
        while True:
            data = self._get(
                f"/articles/complex/{complex_no}",
                {
                    "tradeType": trade_type,
                    "order": "rank",
                    "page": str(page),
                },
            )
            batch = data.get("articleList", []) or []
            all_articles.extend(batch)
            if not data.get("isMoreData") or not batch:
                break
            page += 1
            if page > 20:  # 안전장치
                break
        return all_articles

    def get_complex_detail(self, complex_no: str) -> dict:
        """단지 상세 정보. complexDetail + 평형 목록을 병합해서 반환."""
        raw = self._get(f"/complexes/{complex_no}")
        detail = raw.get("complexDetail", {})
        detail["pyeongList"] = raw.get("complexPyeongDetailList", [])
        return detail

    def _fetch_pyeong_prices(
        self,
        complex_no: str,
        area_no: str,
        max_deals: int = 5,
    ) -> dict[str, Any]:
        """단일 평형의 한국부동산원/KB 시세 + 최근 실거래가 조회."""
        entry: dict[str, Any] = {}

        for provider, key in [("kab", "marketPrice"), ("kbstar", "kbMarketPrice")]:
            try:
                table = self._get(
                    f"/complexes/{complex_no}/prices",
                    {
                        "complexNo": complex_no,
                        "tradeType": "A1",
                        "year": "5",
                        "areaNo": area_no,
                        "type": "table",
                        "provider": provider,
                    },
                )
                prices = table.get("marketPrices", [])
                if prices:
                    p = prices[0]
                    entry[key] = {
                        "dealLow": p.get("dealLowPriceLimit"),
                        "dealHigh": p.get("dealUpperPriceLimit"),
                        "dealAvg": p.get("dealAveragePrice"),
                        "leaseLow": p.get("leaseLowPriceLimit"),
                        "leaseHigh": p.get("leaseUpperPriceLimit"),
                        "leaseAvg": p.get("leaseAveragePrice"),
                    }
                    basis = table.get("marketPriceBasisYearMonthDay", "")
                    if provider == "kab":
                        entry["marketPriceBasis"] = basis
                    else:
                        entry["kbPriceBasis"] = basis
            except RuntimeError:
                pass

        try:
            chart = self._get(
                f"/complexes/{complex_no}/prices",
                {
                    "complexNo": complex_no,
                    "tradeType": "A1",
                    "year": "5",
                    "areaNo": area_no,
                    "type": "chart",
                },
            )
            x_list = chart.get("realPriceDataXList", [])
            y_list = chart.get("realPriceDataYList", [])
            f_list = chart.get("floorList", [])
            if len(x_list) > 1:
                deals = []
                for i in range(1, min(len(x_list), len(y_list))):
                    floor = f_list[i] if i < len(f_list) else None
                    deals.append({
                        "date": x_list[i],
                        "price": y_list[i],
                        "floor": floor,
                    })
                deals.reverse()
                entry["realDeals"] = deals[:max_deals]
        except RuntimeError:
            pass

        return entry

    def get_complex_prices(self, complex_no: str) -> dict:
        """단지 평형별 시세 + 실거래가 조회.

        반환: {pyeongNo: {시세, 실거래가 리스트}} 형태.
        """
        detail = self.get_complex_detail(complex_no)
        pyeong_list = detail.get("pyeongList", [])

        result: dict[str, Any] = {
            "complexNo": complex_no,
            "complexName": detail.get("complexName", ""),
            "address": detail.get("address", ""),
            "pyeongs": [],
        }

        for py in pyeong_list:
            area_no = py.get("pyeongNo")
            if not area_no:
                continue

            entry: dict[str, Any] = {
                "pyeongName": py.get("pyeongName", ""),
                "exclusiveArea": py.get("exclusiveArea", ""),
                "supplyArea": py.get("supplyArea", ""),
                "householdCount": py.get("householdCountByPyeong", ""),
                "roomCnt": py.get("roomCnt", ""),
                "bathroomCnt": py.get("bathroomCnt", ""),
            }

            # 호가 범위 (articleStatistics)
            stats = py.get("articleStatistics", {})
            if stats:
                entry["dealCount"] = stats.get("dealCount", "0")
                entry["dealPriceRange"] = stats.get("dealPriceString", "")

            entry.update(self._fetch_pyeong_prices(complex_no, area_no, max_deals=5))
            result["pyeongs"].append(entry)

        return result

    def resolve_region(self, query: str) -> Optional[dict]:
        """지역명을 네이버 검색 API로 조회해 cortarNo/이름/타입을 반환.

        cortarType:
            - city: 시/도 (예: 서울시, 경기도)
            - dvsn: 구/군/시 (예: 강남구, 유성구, 성남시 분당구)
            - sec: 동 (예: 관평동, 개포동)

        정확한 이름 매칭이 있으면 우선 반환. 없으면 첫 결과 반환.
        """
        data = self._get("/search", {"keyword": query})
        regions = data.get("regions") or []
        if not regions:
            return None
        # 쿼리가 cortarName 끝부분과 완전 일치하는 것 우선
        q = query.strip()
        for r in regions:
            name = r.get("cortarName", "")
            last_token = name.split()[-1] if name else ""
            if last_token == q or name == q:
                return r
        return regions[0]

    def search_complex_by_name(self, name: str) -> Optional[str]:
        """단지명으로 검색해 완전 일치 우선, 없으면 첫 매칭 complexNo 반환.

        네이버 부동산에는 별도 검색 API가 있지만(`/api/search`), 응답이 비어
        있을 수 있어 여기서는 알려진 지역을 순회하지 않는다. 향후 검색 API
        직접 연동으로 확장.
        """
        data = self._get("/search", {"keyword": name})
        # 응답 구조: {"complexes": [{"complexNo": "...", "complexName": "..."}], ...}
        complexes = data.get("complexes") or []
        if not complexes:
            return None
        q = name.strip()
        for c in complexes:
            if (c.get("complexName") or "").strip() == q:
                return c.get("complexNo")
        return complexes[0].get("complexNo")


# 모듈 레벨 싱글톤 (FastMCP 도구에서 재사용)
_client = NaverLandClient()


def get_sido_list() -> list[dict]:
    return _client.get_sido_list()


def get_dong_list(cortar_no: str) -> list[dict]:
    return _client.get_dong_list(cortar_no)


def get_complexes(dong_code: str) -> list[dict]:
    return _client.get_complexes(dong_code)


def get_articles(complex_no: str, trade_type: str = "A1") -> list[dict]:
    return _client.get_articles(complex_no, trade_type)


def get_complex_detail(complex_no: str) -> dict:
    return _client.get_complex_detail(complex_no)


def search_complex_by_name(name: str) -> Optional[str]:
    return _client.search_complex_by_name(name)


def get_complex_prices(complex_no: str) -> dict:
    return _client.get_complex_prices(complex_no)


def get_complex_articles_data(
    complex_no: str,
    trade_type: str = "A1",
    price_min: int = DEFAULT_PRICE_MIN,
    price_max: int = DEFAULT_PRICE_MAX,
    building: Optional[str] = None,
    deduplicate: bool = True,
) -> dict[str, Any]:
    """특정 단지의 전체 매물 + 동별 가격 요약을 조회."""
    from filter import (
        deduplicate_articles,
        filter_and_rank,
        filter_by_building,
        summarize_by_building,
    )

    detail = _client.get_complex_detail(complex_no)
    complex_name = detail.get("complexName", "")
    address = detail.get("address", "")

    raw_articles = _client.get_articles(complex_no, trade_type)
    for a in raw_articles:
        a["_complexNo"] = complex_no
        a["_complexName"] = complex_name
        a["_cortarAddress"] = address

    filtered = filter_and_rank(raw_articles, price_min=price_min, price_max=price_max)
    b_filter = building.strip() if building and building.strip() else None
    if b_filter:
        filtered = filter_by_building(filtered, b_filter)

    unique_items = deduplicate_articles(filtered)
    buildings = summarize_by_building(filtered)
    out_items = unique_items if deduplicate else filtered

    return {
        "complexNo": complex_no,
        "complexName": complex_name,
        "address": address,
        "tradeType": trade_type,
        "tradeTypeName": TRADE_TYPES.get(trade_type, trade_type),
        "buildingFilter": b_filter,
        "rawCount": len(filtered),
        "uniqueCount": len(unique_items),
        "buildingCount": len(buildings),
        "buildings": buildings,
        "deduplicated": deduplicate,
        "count": len(out_items),
        "items": out_items,
    }


def _select_target_pyeongs(
    pyeong_list: list[dict],
    articles: list[dict],
    max_pyeongs: int = 3,
) -> list[dict]:
    """매물이 실제로 존재하는 평형을 우선 선택 (최대 max_pyeongs개)."""
    if not pyeong_list:
        return []
    article_areas: list[float] = []
    for a in articles:
        val = a.get("areaExclusive")
        try:
            if val is not None and str(val).strip():
                article_areas.append(float(val))
        except (TypeError, ValueError):
            continue

    selected: list[dict] = []
    if article_areas:
        for py in pyeong_list:
            try:
                py_area = float(py.get("exclusiveArea", ""))
            except (TypeError, ValueError):
                continue
            if any(abs(py_area - a_area) <= 1.0 for a_area in article_areas):
                selected.append(py)
                if len(selected) >= max_pyeongs:
                    break
    if not selected:
        selected = pyeong_list[:1]
    return selected


def watch_complexes_data(
    complex_names: list[str],
    price_min: int,
    price_max: int,
    trade_type: str = "A1",
) -> dict[str, Any]:
    """관심 단지 목록의 매물 + 시세 + 실거래가를 한번에 조회.

    Returns:
        {"complexes": [...], "all_articles": [...], "unfiltered_articles": [...], "complex_nos": [...]}
        - complexes: 단지별 상세 (시세, 실거래가 포함)
        - all_articles: 가격 필터링된 전체 매물 flat list
        - unfiltered_articles: 가격 필터 전 전체 매물 flat list (스냅샷 비교/저장용)
        - complex_nos: 조회 성공한 단지 번호 목록
    """
    from filter import filter_and_rank

    results: list[dict] = []
    all_articles: list[dict] = []
    all_unfiltered_articles: list[dict] = []
    complex_nos: list[str] = []

    for name in complex_names:
        complex_no = _client.search_complex_by_name(name)
        if not complex_no:
            results.append({"name": name, "error": f"단지를 찾을 수 없음: {name}"})
            continue

        complex_nos.append(complex_no)

        # 단지 기본정보 우선 조회해 공식 단지명으로 통일
        detail = _client.get_complex_detail(complex_no)
        official_name = detail.get("complexName") or name

        # 매물 조회 + 필터링
        articles = _client.get_articles(complex_no, trade_type)
        for a in articles:
            a["_complexNo"] = complex_no
            a["_complexName"] = official_name

        unfiltered = filter_and_rank(articles)
        all_unfiltered_articles.extend(unfiltered)

        filtered = filter_and_rank(articles, price_min=price_min, price_max=price_max)
        all_articles.extend(filtered)

        # 매물이 존재하는 평형 위주로 시세+실거래가 조회 (최대 3개 평형)
        pyeong_list = detail.get("pyeongList", [])
        target_pyeongs = _select_target_pyeongs(pyeong_list, filtered, max_pyeongs=3)
        pyeong_entries: list[dict] = []
        for py in target_pyeongs:
            area_no = py.get("pyeongNo")
            entry: dict[str, Any] = {
                "pyeongName": py.get("pyeongName", ""),
                "exclusiveArea": py.get("exclusiveArea", ""),
            }
            if area_no:
                entry.update(
                    _client._fetch_pyeong_prices(complex_no, area_no, max_deals=3)
                )
            pyeong_entries.append(entry)

        results.append({
            "name": official_name,
            "complexNo": complex_no,
            "address": detail.get("address", ""),
            "articleCount": len(filtered),
            "articles": filtered,
            "pyeongs": pyeong_entries,
        })

    return {
        "complexes": results,
        "all_articles": all_articles,
        "unfiltered_articles": all_unfiltered_articles,
        "complex_nos": complex_nos,
    }


def resolve_region(query: str) -> Optional[dict]:
    """지역명 → cortarNo/이름/타입 조회 (전국 지원)."""
    return _client.resolve_region(query)


def _to_int(val: Any) -> int:
    """숫자/문자열 카운트 값을 안전하게 int로 변환 (실패 시 0)."""
    try:
        return int(val)
    except (TypeError, ValueError):
        return 0


def crawl_district(
    district: str,
    price_min: int,
    price_max: int,
    trade_type: str = "A1",
) -> list[dict]:
    """지역 내 매물 수집. 동/구/시 단위 자동 감지.

    지원 형식:
    - 동 단위: "관평동", "개포동" → 해당 동 전체 단지
    - 구/군 단위: "강남구", "유성구", "성남시 분당구" → 구 하위 동 전체 순회
    - 시/도 단위: "서울시", "경기도" → 거부 (범위 너무 넓음)

    흐름:
    1. 네이버 search API로 cortarNo 조회
    2. cortarType 분기: sec(동) → 직접 단지 조회 / dvsn(구) → 동 순회
    3. 매물 수 내림차순 상위 N개 단지만 상세 수집
    """
    region = resolve_region(district)
    if not region:
        raise ValueError(f"지역을 찾을 수 없음: {district}")

    cortar_no = region["cortarNo"]
    cortar_type = region.get("cortarType")
    region_name = region.get("cortarName", district)

    if cortar_type == "city":
        raise ValueError(
            f"{region_name}은 범위가 너무 넓습니다. 구/군/동 단위로 지정해주세요."
        )

    max_total = DEFAULT_MAX_COMPLEXES
    deal_key = {"A1": "dealCount", "B1": "leaseCount", "B2": "rentCount"}.get(
        trade_type, "dealCount"
    )

    # 동 단위면 바로 단지 조회, 구 단위면 하위 동 순회
    all_complexes: list[dict] = []
    if cortar_type == "sec":
        dong_name = region_name.split()[-1]
        complexes = _client.get_complexes(cortar_no)
        for c in complexes:
            if _to_int(c.get(deal_key)) > 0:
                c["_dongName"] = dong_name
                all_complexes.append(c)
    else:
        # dvsn (구/군) — 하위 동 순회
        dongs = _client.get_dong_list(cortar_no)
        dongs = [d for d in dongs if d.get("cortarType") == "sec"]
        for dong in dongs:
            dong_code = dong.get("cortarNo")
            dong_name = dong.get("cortarName")
            if not dong_code:
                continue
            complexes = _client.get_complexes(dong_code)
            for c in complexes:
                if _to_int(c.get(deal_key)) > 0:
                    c["_dongName"] = dong_name
                    all_complexes.append(c)

    # 매물 수 내림차순 정렬 → 상위만 크롤링
    all_complexes.sort(key=lambda c: _to_int(c.get(deal_key)), reverse=True)

    results: list[dict] = []
    for cx in all_complexes[:max_total]:
        cno = cx.get("complexNo")
        if not cno:
            continue
        try:
            articles = _client.get_articles(cno, trade_type)
        except RuntimeError:
            continue
        for a in articles:
            a["_complexNo"] = cno
            a["_complexName"] = cx.get("complexName")
            a["_dongName"] = cx.get("_dongName")
            a["_cortarAddress"] = cx.get("cortarAddress")
            results.append(a)

    return results
