"""매물 스냅샷 저장/비교 모듈.

이전 스냅샷과 현재 매물을 비교하여 신규/삭제/가격변동을 감지한다.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
from datetime import datetime
from typing import Any, Iterable, Optional

from config import SNAPSHOT_DIR, SNAPSHOT_PATH

_SNAPSHOT_LOCK = threading.RLock()


def _ensure_dir() -> None:
    os.makedirs(SNAPSHOT_DIR, exist_ok=True)


def load_snapshot() -> dict[str, Any]:
    """이전 스냅샷 로드. 없거나 손상된 경우 빈 dict 반환."""
    with _SNAPSHOT_LOCK:
        if not os.path.exists(SNAPSHOT_PATH):
            return {}
        try:
            with open(SNAPSHOT_PATH, encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}


def _serialize_article(a: dict) -> dict[str, Any]:
    return {
        "complexNo": a.get("complexNo") or a.get("_complexNo", ""),
        "complexName": a.get("name") or a.get("complexName") or a.get("_complexName", ""),
        "price": a.get("price"),
        "priceStr": a.get("priceStr") or a.get("dealOrWarrantPrc", ""),
        "floor": a.get("floor") or a.get("floorInfo", ""),
        "areaExclusive": a.get("areaExclusive") or a.get("area2", ""),
        "direction": a.get("direction", ""),
        "building": a.get("building") or a.get("buildingName", ""),
    }


def _atomic_write_json(path: str, data: dict[str, Any]) -> None:
    """임시 파일에 쓴 뒤 원자적으로 교체해 손상을 방지."""
    _ensure_dir()
    fd, tmp_path = tempfile.mkstemp(dir=SNAPSHOT_DIR, prefix=".snapshot_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        raise


def _in_price_range(
    price: Any,
    price_min: Optional[int],
    price_max: Optional[int],
) -> bool:
    """가격이 지정 범위(price_min ~ price_max) 내에 있는지 확인."""
    if price_min is None and price_max is None:
        return True
    if price is None:
        return False
    try:
        val = int(price)
    except (TypeError, ValueError):
        return False
    if price_min is not None and val < price_min:
        return False
    if price_max is not None and val > price_max:
        return False
    return True


def save_snapshot(
    articles: list[dict],
    complex_nos: Optional[Iterable[str]] = None,
) -> None:
    """현재 매물 목록을 스냅샷으로 저장.

    complex_nos가 지정되면 해당 단지의 기존 항목과 타임스탬프만 갱신하고
    다른 단지 스냅샷은 유지한다.
    """
    with _SNAPSHOT_LOCK:
        now_iso = datetime.now().isoformat(timespec="seconds")
        target_nos = set(complex_nos) if complex_nos is not None else None
        merged: dict[str, Any] = {}
        complex_timestamps: dict[str, str] = {}

        if target_nos is not None:
            prev = load_snapshot()
            for k, v in prev.get("articles", {}).items():
                cno = v.get("complexNo", "")
                if cno and cno not in target_nos:
                    merged[k] = v
            prev_ts_map = prev.get("complexTimestamps", {})
            if isinstance(prev_ts_map, dict):
                complex_timestamps = {
                    str(k): str(v) for k, v in prev_ts_map.items() if k and v
                }
            for cno in target_nos:
                complex_timestamps[cno] = now_iso

        for a in articles:
            key = a.get("articleNo", "")
            if not key:
                continue
            serialized = _serialize_article(a)
            merged[key] = serialized
            cno = serialized.get("complexNo", "")
            if cno:
                complex_timestamps[cno] = now_iso

        data = {
            "timestamp": now_iso,
            "complexTimestamps": complex_timestamps,
            "articles": merged,
        }
        _atomic_write_json(SNAPSHOT_PATH, data)


def compare_with_previous(
    current_articles: list[dict],
    complex_nos: Optional[Iterable[str]] = None,
    price_min: Optional[int] = None,
    price_max: Optional[int] = None,
) -> dict[str, Any]:
    """현재 매물과 이전 스냅샷을 비교하여 변동분 반환 후, 새 스냅샷 저장.

    complex_nos가 지정되면 해당 단지들에 속한 이전 매물 및 타임스탬프만 비교 대상으로
    삼아 다른 단지 조회 시 오탐(전체 삭제/신규) 및 덮어쓰기를 방지한다.
    스냅샷 저장은 가격 필터 전 전체 매물(current_articles) 기준으로 수행하고,
    price_min/price_max가 주어지면 반환하는 diff 결과에만 가격 범위를 적용한다.

    반환:
        new: 새로 올라온 매물 리스트
        removed: 사라진 매물 리스트
        price_changed: 가격이 변동된 매물 리스트
        unchanged_count: 변동 없는 매물 수
        previous_timestamp: 이전 스냅샷 시각
        is_first_run: 이전 스냅샷이 없었는지
    """
    with _SNAPSHOT_LOCK:
        prev = load_snapshot()
        raw_prev_articles = prev.get("articles", {})
        raw_prev_ts = prev.get("complexTimestamps", {})
        prev_complex_ts = raw_prev_ts if isinstance(raw_prev_ts, dict) else {}
        target_nos = set(complex_nos) if complex_nos is not None else None

        if target_nos is not None:
            prev_articles = {
                k: v
                for k, v in raw_prev_articles.items()
                if v.get("complexNo", "") in target_nos
            }
            matched_ts = [prev_complex_ts[c] for c in target_nos if c in prev_complex_ts]
            prev_timestamp = (
                max(matched_ts)
                if matched_ts
                else (prev.get("timestamp", "") if prev_articles else "")
            )
            is_first = (len(matched_ts) == 0) and (len(prev_articles) == 0)
        else:
            prev_articles = raw_prev_articles
            prev_timestamp = prev.get("timestamp", "")
            is_first = len(prev_articles) == 0

        # 현재 매물을 articleNo 기준으로 매핑
        current_map: dict[str, dict] = {}
        for a in current_articles:
            key = a.get("articleNo", "")
            if not key:
                continue
            current_map[key] = a

        current_keys = set(current_map.keys())
        prev_keys = set(prev_articles.keys())

        # 신규
        new_keys = current_keys - prev_keys
        new_articles = [current_map[k] for k in new_keys]

        # 삭제
        removed_keys = prev_keys - current_keys
        removed_articles = [
            {**prev_articles[k], "articleNo": k} for k in removed_keys
        ]

        # 가격 변동
        price_changed = []
        unchanged_keys = []
        for k in current_keys & prev_keys:
            cur_price = current_map[k].get("price") or current_map[k].get("dealOrWarrantPrc", "")
            prev_price = prev_articles[k].get("price") or prev_articles[k].get("priceStr", "")
            # 문자열/숫자 모두 비교
            if str(cur_price) != str(prev_price):
                price_changed.append({
                    **current_map[k],
                    "prevPrice": prev_articles[k].get("priceStr", str(prev_price)),
                })
            else:
                unchanged_keys.append(k)

        # 새 스냅샷 저장 (대상 단지만 병합 갱신, 필터 전 전체 매물 기준)
        save_snapshot(current_articles, complex_nos=target_nos)

        # 반환 diff에는 요청된 가격 범위 필터 적용
        if price_min is not None or price_max is not None:
            new_articles = [
                a for a in new_articles if _in_price_range(a.get("price"), price_min, price_max)
            ]
            removed_articles = [
                a for a in removed_articles if _in_price_range(a.get("price"), price_min, price_max)
            ]
            price_changed = [
                a
                for a in price_changed
                if _in_price_range(a.get("price"), price_min, price_max)
                or _in_price_range(prev_articles[a["articleNo"]].get("price"), price_min, price_max)
            ]
            unchanged = sum(
                1
                for k in unchanged_keys
                if _in_price_range(current_map[k].get("price"), price_min, price_max)
            )
            total_current = sum(
                1
                for a in current_map.values()
                if _in_price_range(a.get("price"), price_min, price_max)
            )
        else:
            unchanged = len(unchanged_keys)
            total_current = len(current_map)

        return {
            "is_first_run": is_first,
            "previous_timestamp": prev_timestamp,
            "new": new_articles,
            "new_count": len(new_articles),
            "removed": removed_articles,
            "removed_count": len(removed_articles),
            "price_changed": price_changed,
            "price_changed_count": len(price_changed),
            "unchanged_count": unchanged,
            "total_current": total_current,
        }
