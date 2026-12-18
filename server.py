"""naver-land-mcp FastMCP 서버.

도구 7개 (네이버 부동산 API 기반, 전국 지원):
- watch_complexes: 관심 단지 매물+시세(한국부동산원+KB)+실거래가 일괄 조회
- search_apartments: 동/구/군 + 가격 범위로 매물 검색 (매매/전세/월세)
- get_complex_articles: 특정 단지 전체 매물 + 동별 가격 요약 조회 (동 필터 지원)
- get_complex_info: 단지 상세 정보
- get_complex_price_info: 단지 평형별 시세(한국부동산원+KB) + 실거래가
- resolve_district: 지역명 → cortarNo 조회
- list_districts: 전국 시/도 17개 목록
"""

from __future__ import annotations

import json

from fastmcp import FastMCP

from config import DEFAULT_PRICE_MAX, DEFAULT_PRICE_MIN, TRADE_TYPES
from filter import filter_and_rank
from naver_land import (
    crawl_district,
    get_complex_articles_data,
    get_complex_detail,
    get_complex_prices,
    get_sido_list,
    resolve_region,
    search_complex_by_name,
    watch_complexes_data,
)
from report import format_report
from snapshot import compare_with_previous

mcp = FastMCP("naver-land")


@mcp.tool
def watch_complexes(
    complex_names: list[str],
    price_min: int = DEFAULT_PRICE_MIN,
    price_max: int = DEFAULT_PRICE_MAX,
) -> str:
    """관심 단지들의 매물 + 시세 + 실거래가를 한번에 조회합니다.

    각 단지별로 현재 매물, 평형별 시세, 최근 실거래가를 반환합니다.
    이전 스냅샷과 비교하여 신규/삭제/가격변동 매물도 함께 반환합니다.

    Args:
        complex_names: 관심 단지명 목록 (예: ["가천대역두산위브", "광교해모로"])
        price_min: 최소 가격 (만원). 기본 0 (무제한)
        price_max: 최대 가격 (만원). 기본 999999 (무제한)
    """
    cleaned_names = [n.strip() for n in (complex_names or []) if n and n.strip()]
    if not cleaned_names:
        return "오류: 조회할 단지명을 1개 이상 입력하세요."
    if price_min < 0 or price_min > price_max:
        return f"오류: 가격 범위가 올바르지 않습니다 ({price_min} ~ {price_max})."

    data = watch_complexes_data(cleaned_names, price_min, price_max)

    # 조회 성공 단지가 하나도 없으면 기존 스냅샷을 갱신하지 않음
    if not data.get("complex_nos"):
        diff: dict = {"no_valid_complexes": True}
    else:
        # 이전 스냅샷 대비 변동 감지 (무필터 전체 매물 기준으로 비교·저장하고 결과에만 가격 범위 적용)
        diff = compare_with_previous(
            data.get("unfiltered_articles", data["all_articles"]),
            complex_nos=data.get("complex_nos"),
            price_min=price_min,
            price_max=price_max,
        )

    # 포맷된 마크다운 리포트 생성
    return format_report(data["complexes"], diff)


@mcp.tool
def search_apartments(
    district: str,
    price_min: int = DEFAULT_PRICE_MIN,
    price_max: int = DEFAULT_PRICE_MAX,
    trade_type: str = "A1",
) -> str:
    """지역 + 가격 범위로 아파트 매물을 검색합니다. 전국 + 매매/전세/월세 모두 지원.

    지역 지정 방식 (네이버 부동산 기준 동적 조회):
    - 동 단위: "관평동", "개포동", "반포동"
    - 구/군 단위: "강남구", "유성구", "성남시 분당구"
    - 시/도 단위(예: "서울시")는 범위 과대로 거부됨

    Args:
        district: 조회할 지역명 (동/구/군). 예: "관평동", "강남구", "성남시 분당구"
        price_min: 최소 가격 (만원). 매매=매매가, 전세=보증금, 월세=보증금 기준
        price_max: 최대 가격 (만원)
        trade_type: 거래 유형.
            A1 = 매매 (기본)
            B1 = 전세
            B2 = 월세 (응답에 rentPrice 포함)

    반환 JSON의 각 매물에는 tradeType, tradeTypeName, price, rentPrice 필드가 포함됩니다.
    월세의 경우 price는 보증금, rentPrice는 월세(만원/월)입니다.
    """
    if trade_type not in TRADE_TYPES:
        return json.dumps(
            {
                "error": (
                    f"지원하지 않는 거래 유형입니다: {trade_type} "
                    f"(허용: {', '.join(TRADE_TYPES)})"
                )
            },
            ensure_ascii=False,
        )
    if price_min < 0 or price_min > price_max:
        return json.dumps(
            {"error": f"가격 범위가 올바르지 않습니다: {price_min} ~ {price_max}"},
            ensure_ascii=False,
        )
    try:
        raw = crawl_district(district, price_min, price_max, trade_type)
    except ValueError as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False)
    items = filter_and_rank(raw, price_min=price_min, price_max=price_max)
    return json.dumps(
        {"district": district, "count": len(items), "items": items},
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool
def get_complex_info(
    complex_id: str | None = None,
    complex_name: str | None = None,
) -> str:
    """아파트 단지 상세 정보를 조회합니다.

    Args:
        complex_id: 단지 번호 (complexNo)
        complex_name: 단지명 (예: "래미안강남")

    complex_id 또는 complex_name 중 하나는 필수입니다.
    """
    if not complex_id and not complex_name:
        return json.dumps(
            {"error": "complex_id 또는 complex_name을 입력하세요."},
            ensure_ascii=False,
        )
    if not complex_id and complex_name:
        complex_id = search_complex_by_name(complex_name)
        if not complex_id:
            return json.dumps(
                {"error": f"단지를 찾을 수 없습니다: {complex_name}"},
                ensure_ascii=False,
            )
    detail = get_complex_detail(complex_id)
    return json.dumps(detail, ensure_ascii=False, indent=2)


@mcp.tool
def get_complex_price_info(
    complex_id: str | None = None,
    complex_name: str | None = None,
) -> str:
    """단지 평형별 시세(네이버) + 최근 실거래가를 조회합니다.

    평형별로 매매/전세 시세, 현재 호가 범위, 최근 실거래 내역을 반환합니다.

    Args:
        complex_id: 단지 번호 (complexNo)
        complex_name: 단지명 (예: "가천대역두산위브")

    complex_id 또는 complex_name 중 하나는 필수입니다.
    """
    if not complex_id and not complex_name:
        return json.dumps(
            {"error": "complex_id 또는 complex_name을 입력하세요."},
            ensure_ascii=False,
        )
    if not complex_id and complex_name:
        complex_id = search_complex_by_name(complex_name)
        if not complex_id:
            return json.dumps(
                {"error": f"단지를 찾을 수 없습니다: {complex_name}"},
                ensure_ascii=False,
            )
    data = get_complex_prices(complex_id)
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool
def get_complex_articles(
    complex_id: str | None = None,
    complex_name: str | None = None,
    trade_type: str = "A1",
    building: str | None = None,
    price_min: int = DEFAULT_PRICE_MIN,
    price_max: int = DEFAULT_PRICE_MAX,
    deduplicate: bool = True,
) -> str:
    """특정 아파트 단지의 전체 매물과 동별 가격 요약을 조회합니다.

    `watch_complexes`의 20건 출력 제한 없이 단지 전체 매물을 반환하며,
    `buildings` 필드에 동별 호가 범위(최저/최고)와 매물 수를 요약해 제공합니다.

    Args:
        complex_id: 단지 번호 (complexNo)
        complex_name: 단지명 (예: "석수LG빌리지")
        trade_type: 거래 유형 (A1=매매, B1=전세, B2=월세)
        building: 특정 동만 필터링 (예: "110동" 또는 "110")
        price_min: 최소 가격 (만원). 기본 0
        price_max: 최대 가격 (만원). 기본 999999
        deduplicate: 동일 동/층/면적/가격의 중복 중개 매물 합치기 (기본 True)

    complex_id 또는 complex_name 중 하나는 필수입니다.
    """
    if not complex_id and not complex_name:
        return json.dumps(
            {"error": "complex_id 또는 complex_name을 입력하세요."},
            ensure_ascii=False,
        )
    if trade_type not in TRADE_TYPES:
        return json.dumps(
            {
                "error": (
                    f"지원하지 않는 거래 유형입니다: {trade_type} "
                    f"(허용: {', '.join(TRADE_TYPES)})"
                )
            },
            ensure_ascii=False,
        )
    if price_min < 0 or price_min > price_max:
        return json.dumps(
            {"error": f"가격 범위가 올바르지 않습니다: {price_min} ~ {price_max}"},
            ensure_ascii=False,
        )
    if not complex_id and complex_name:
        complex_id = search_complex_by_name(complex_name)
        if not complex_id:
            return json.dumps(
                {"error": f"단지를 찾을 수 없습니다: {complex_name}"},
                ensure_ascii=False,
            )

    data = get_complex_articles_data(
        complex_id,
        trade_type=trade_type,
        price_min=price_min,
        price_max=price_max,
        building=building,
        deduplicate=deduplicate,
    )
    return json.dumps(data, ensure_ascii=False, indent=2)


@mcp.tool
def list_districts() -> str:
    """전국 시/도 17개 목록을 반환합니다.

    더 구체적인 지역(구/동)은 `search_apartments`의 district 파라미터에
    직접 입력하면 네이버 검색 API로 자동 조회됩니다.
    예: "관평동", "강남구", "성남시 분당구"
    """
    regions = get_sido_list()
    simplified = [
        {"name": r.get("cortarName"), "cortarNo": r.get("cortarNo")}
        for r in regions
    ]
    return json.dumps(
        {"sido": simplified, "note": "구/동은 search_apartments에 직접 입력하세요."},
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool
def resolve_district(query: str) -> str:
    """지역명으로 네이버 cortarNo를 조회합니다.

    Args:
        query: 검색할 지역명 ("관평동", "강남구", "대전 유성구" 등)

    반환:
        cortarNo, cortarName, cortarType (city/dvsn/sec), 좌표
    """
    region = resolve_region(query)
    if not region:
        return json.dumps(
            {"error": f"지역을 찾을 수 없음: {query}"}, ensure_ascii=False
        )
    return json.dumps(region, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    mcp.run()
