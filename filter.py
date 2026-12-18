"""매물 가격 파싱, 표준 포맷 변환, 필터링/정렬."""

from __future__ import annotations

import re
from typing import Any, Optional

def parse_price(price_str: str) -> Optional[int]:
    """한글 가격 문자열을 만원 단위 int로 변환.

    예시:
      "32억"          -> 320000
      "6억 5,000"     -> 65000
      "6억 5천"       -> 65000
      "9,500"         -> 9500   (억 없음 = 그대로 만원)
      ""              -> None
    """
    if not price_str:
        return None
    s = price_str.strip()
    if not s:
        return None

    total = 0
    # "N억" 부분
    m_eok = re.search(r"(\d+)\s*억", s)
    if m_eok:
        total += int(m_eok.group(1)) * 10000
        s = s[m_eok.end():].strip()

    # 남은 숫자 (천 단위 또는 만원 단위)
    s = s.replace(",", "").strip()
    if s:
        m_cheon = re.match(r"(\d+)\s*천", s)
        if m_cheon:
            total += int(m_cheon.group(1)) * 1000
        else:
            m_num = re.match(r"\d+", s)
            if m_num:
                total += int(m_num.group(0))

    return total if total > 0 else None


def format_article(article: dict) -> dict:
    """원본 매물 dict → 표준 포맷.

    거래유형별 의미:
    - 매매(A1): price = 매매가 (만원), rentPrice = None
    - 전세(B1): price = 전세보증금 (만원), rentPrice = None
    - 월세(B2): price = 보증금 (만원), rentPrice = 월세 (만원/월)
    """
    price_str = article.get("dealOrWarrantPrc", "")
    price = parse_price(price_str)
    # 월세 (만원 단위 int)
    rent_prc = article.get("rentPrc")
    rent_price: Optional[int] = None
    if isinstance(rent_prc, int):
        rent_price = rent_prc
    elif isinstance(rent_prc, str) and rent_prc.strip():
        rent_price = parse_price(rent_prc)

    trade_type_code = article.get("tradeTypeCode", "")  # A1/B1/B2
    trade_type_name = article.get("tradeTypeName", "")  # 매매/전세/월세

    area_supply = article.get("area1")   # 공급 (㎡)
    area_excl = article.get("area2")     # 전용 (㎡)

    # 평당가 (매매만 의미있음)
    price_per_pyeong: Optional[int] = None
    if trade_type_code == "A1" and price and area_supply is not None:
        try:
            supply_f = float(area_supply)
        except (TypeError, ValueError):
            supply_f = 0.0
        if supply_f > 0:
            pyeong = supply_f / 3.3058
            price_per_pyeong = int(price / pyeong)

    article_no = article.get("articleNo", "")
    link = (
        article.get("cpPcArticleBridgeUrl")
        or (f"https://new.land.naver.com/complexes?articleNo={article_no}" if article_no else "")
    )

    return {
        "articleNo": article_no,
        "complexNo": article.get("_complexNo"),
        "name": article.get("_complexName") or article.get("articleName", ""),
        "dong": article.get("_dongName"),
        "address": article.get("_cortarAddress"),
        "building": article.get("buildingName"),
        "floor": article.get("floorInfo"),
        "areaSupply": area_supply,   # ㎡
        "areaExclusive": area_excl,  # ㎡
        "direction": article.get("direction"),
        "tradeType": trade_type_code,
        "tradeTypeName": trade_type_name,
        "priceStr": price_str,
        "price": price,              # 만원 (매매가/전세보증금/월세보증금)
        "rentPrice": rent_price,     # 만원 (월세에만 있음)
        "pricePerPyeong": price_per_pyeong,
        "tags": article.get("tagList", []),
        "feature": article.get("articleFeatureDesc", ""),
        "confirmYmd": article.get("articleConfirmYmd"),
        "link": link,
    }


def filter_and_rank(
    articles: list[dict],
    price_min: Optional[int] = None,
    price_max: Optional[int] = None,
) -> list[dict]:
    """포맷 + 가격 범위 필터 + 정렬.

    가격 필터 기준:
    - 매매(A1): 매매가
    - 전세(B1): 전세보증금
    - 월세(B2): 보증금 (월세는 rentPrice에 별도 저장)

    정렬: 매매는 평당가 오름차순, 전세/월세는 가격 오름차순.
    """
    formatted = [format_article(a) for a in articles]
    filtered: list[dict] = []
    for item in formatted:
        p = item.get("price")
        if p is None:
            continue
        if price_min is not None and p < price_min:
            continue
        if price_max is not None and p > price_max:
            continue
        filtered.append(item)

    # 매매면 평당가, 그 외는 가격 기준 오름차순
    has_pyeong_price = any(x.get("pricePerPyeong") for x in filtered)
    if has_pyeong_price:
        filtered.sort(
            key=lambda x: (x.get("pricePerPyeong") is None, x.get("pricePerPyeong") or 0)
        )
    else:
        filtered.sort(key=lambda x: x.get("price") or 0)
    return filtered


def _normalize_building(val: Optional[str]) -> str:
    """동 이름을 비교용 정규 문자열로 변환 (' 110동 ' -> '110')."""
    if not val:
        return ""
    s = re.sub(r"\s+", "", str(val)).lower()
    if s.endswith("동") and len(s) > 1:
        s = s[:-1]
    return s


def filter_by_building(items: list[dict], building: str) -> list[dict]:
    """특정 동(예: '110동' 또는 '110') 매물만 필터링."""
    target = _normalize_building(building)
    if not target:
        return items
    return [item for item in items if _normalize_building(item.get("building")) == target]


def deduplicate_articles(items: list[dict]) -> list[dict]:
    """동+층+전용면적+가격+월세가 동일한 중복 중개 매물을 1건으로 합침."""
    seen: set[tuple] = set()
    unique: list[dict] = []
    for item in items:
        key = (
            item.get("building") or "",
            item.get("floor") or "",
            item.get("areaExclusive"),
            item.get("price"),
            item.get("rentPrice"),
        )
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique


def _building_sort_key(b: str) -> tuple[int, int, str]:
    """동 이름 자연 정렬 키 (숫자 동 오름차순 → 문자 동 → 미상)."""
    if b == "미상":
        return (2, 0, b)
    m = re.match(r"(\d+)", b)
    if m:
        return (0, int(m.group(1)), b)
    return (1, 0, b)


def summarize_by_building(items: list[dict]) -> list[dict]:
    """매물 목록을 동별로 묶어 건수·면적·호가 범위를 요약."""
    grouped: dict[str, list[dict]] = {}
    for item in items:
        b = item.get("building") or "미상"
        grouped.setdefault(b, []).append(item)

    summaries: list[dict] = []
    for b in sorted(grouped.keys(), key=_building_sort_key):
        group = grouped[b]
        unique_group = deduplicate_articles(group)
        priced = [x for x in unique_group if x.get("price") is not None]
        min_item = min(priced, key=lambda x: x["price"]) if priced else None
        max_item = max(priced, key=lambda x: x["price"]) if priced else None
        rent_prices = [
            x["rentPrice"] for x in unique_group if x.get("rentPrice") is not None
        ]
        raw_areas = {
            x.get("areaExclusive")
            for x in unique_group
            if x.get("areaExclusive") not in (None, "")
        }

        def _area_key(v: Any) -> tuple[int, float, str]:
            try:
                return (0, float(v), str(v))
            except (TypeError, ValueError):
                return (1, 0.0, str(v))

        areas = sorted(raw_areas, key=_area_key)
        summaries.append({
            "building": b,
            "rawCount": len(group),
            "uniqueCount": len(unique_group),
            "areas": areas,
            "minPrice": min_item["price"] if min_item else None,
            "maxPrice": max_item["price"] if max_item else None,
            "minPriceStr": min_item["priceStr"] if min_item else None,
            "maxPriceStr": max_item["priceStr"] if max_item else None,
            "minRentPrice": min(rent_prices) if rent_prices else None,
            "maxRentPrice": max(rent_prices) if rent_prices else None,
        })
    return summaries
