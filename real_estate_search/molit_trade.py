# -*- coding: utf-8 -*-
"""
등기부 면적과 정확히 같은 면적의 최근 매매 실거래가 1건 조회.

국토교통부 실거래가 신고 데이터를 k-skill-proxy(`/v1/real-estate/...`)로 받는다.
API 키가 필요 없다. 자세한 설명은 같은 폴더의 README_real_estate_search.md 참고.
"""

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, Iterator, List, Optional, Tuple

import requests

logger = logging.getLogger(__name__)

DEFAULT_PROXY_BASE_URL = "https://k-skill-proxy.nomadamas.org"
MAX_MONTHS = 60
MONTHS_PER_BATCH = 12
LOOKUP_BUDGET_SEC = 4.5
CONNECT_TIMEOUT_SEC = 1.2
READ_TIMEOUT_SEC = 3.2

ASSET_BY_PROPERTY_TYPE = {
    "아파트": "apartment",
    "주상복합": "apartment",
    "오피스텔": "officetel",
    "연립/다세대": "villa",
    "연립": "villa",
    "다세대": "villa",
}


class RealEstateLookupError(RuntimeError):
    """프록시 호출 실패 또는 응답 형식 오류"""


def _proxy_base_url() -> str:
    return (os.environ.get("REAL_ESTATE_PROXY_BASE_URL") or DEFAULT_PROXY_BASE_URL).rstrip("/")


def parse_exclusive_area(area: Any) -> Optional[Decimal]:
    """등기부 면적 문자열 → Decimal. "51㎡/37.85㎡"처럼 공급/전용이면 전용(두 번째) 사용."""
    numbers = re.findall(r"\d+(?:\.\d+)?", str(area or ""))
    if not numbers:
        return None
    try:
        return Decimal(numbers[1] if "/" in str(area) and len(numbers) >= 2 else numbers[0])
    except InvalidOperation:
        return None


def _normalize_name(name: str) -> str:
    return re.sub(r"[\s()（）]|아파트$", "", name or "")


def _same_complex(item_name: str, complex_name: str) -> bool:
    a, b = _normalize_name(item_name), _normalize_name(complex_name)
    return bool(a and b) and (a == b or a in b or b in a)


def _same_area(item_area: Any, registry_area: Decimal) -> bool:
    try:
        return Decimal(str(item_area)) == registry_area
    except InvalidOperation:
        return False


def _months_back(n: int, now: Optional[datetime] = None) -> Iterator[str]:
    now = now or datetime.now()
    y, m = now.year, now.month
    for _ in range(n):
        m -= 1
        if m == 0:
            y, m = y - 1, 12
        yield f"{y}{m:02d}"


def _request_timeout(remaining: float) -> Tuple[float, float]:
    read = min(READ_TIMEOUT_SEC, max(0.2, remaining))
    connect = min(CONNECT_TIMEOUT_SEC, read)
    return (connect, read)


def _fetch_month(lawd_cd: str, asset: str, deal_ymd: str, timeout: Tuple[float, float]) -> List[Dict[str, Any]]:
    try:
        resp = requests.get(
            f"{_proxy_base_url()}/v1/real-estate/{asset}/trade",
            params={"lawd_cd": lawd_cd, "deal_ymd": deal_ymd, "num_of_rows": 1000},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json().get("items") or []
    except (requests.RequestException, ValueError) as e:
        raise RealEstateLookupError(f"{asset}/trade {lawd_cd} {deal_ymd}: {e}") from e


def _fetch_month_or_skip(
    lawd_cd: str,
    asset: str,
    deal_ymd: str,
    deadline: float,
) -> Optional[List[Dict[str, Any]]]:
    """한 달 조회. 남은 시간이 없거나 실패하면 None(그 달만 건너뜀). 재시도하지 않는다."""
    remaining = deadline - time.monotonic()
    if remaining <= 0.2:
        logger.warning("실거래가 %s 조회를 건너뜀: 제한 시간 초과", deal_ymd)
        return None
    try:
        return _fetch_month(lawd_cd, asset, deal_ymd, _request_timeout(remaining))
    except RealEstateLookupError as e:
        logger.warning("실거래가 %s 조회 실패: %s", deal_ymd, e)
        return None


def find_same_area_trade(
    lawd_cd: str,
    complex_name: str,
    registry_area: Decimal,
    asset: str = "apartment",
    max_months: int = MAX_MONTHS,
    deadline: Optional[float] = None,
) -> Tuple[Optional[Dict[str, Any]], int]:
    """같은 단지·같은 면적의 가장 최근 매매 1건. max_months 안에 없으면 None.

    최근 1년치씩 병렬 조회하고, 동일 면적이 나오면 더 과거는 조회하지 않는다.
    한 달이 실패해도 그 달만 건너뛰고 나머지를 본다.
    한 묶음(12개월)이 전부 실패하면 RealEstateLookupError.
    전체 조회는 LOOKUP_BUDGET_SEC 안에 끝낸다.
    반환값은 (거래 또는 None, 실제로 본 개월 수).
    """
    deadline = deadline if deadline is not None else time.monotonic() + LOOKUP_BUDGET_SEC
    months = list(_months_back(max_months))
    searched = 0
    saw_success = False
    with ThreadPoolExecutor(max_workers=MONTHS_PER_BATCH) as pool:
        for start in range(0, len(months), MONTHS_PER_BATCH):
            if deadline - time.monotonic() <= 0.2:
                break
            batch = months[start:start + MONTHS_PER_BATCH]
            fetched = list(pool.map(
                lambda ymd: _fetch_month_or_skip(lawd_cd, asset, ymd, deadline),
                batch,
            ))
            searched += len(batch)
            if all(items is None for items in fetched):
                if not saw_success:
                    raise RealEstateLookupError(
                        f"{asset}/trade {lawd_cd}: {batch[0]}–{batch[-1]} 전체 조회 실패"
                    )
                break
            saw_success = True
            matches = [
                item
                for items in fetched
                if items
                for item in items
                if _same_complex(item.get("name", ""), complex_name)
                and _same_area(item.get("area_m2"), registry_area)
            ]
            if matches:
                return max(matches, key=lambda item: item.get("deal_date", "")), searched
    return None, searched


def _format_price_10k(price_10k: int) -> str:
    eok, man = divmod(int(price_10k), 10000)
    if not eok:
        return f"{man:,}만"
    return f"{eok}억" + (f"{man:,}만" if man else "")


def format_trade_line(
    trade: Optional[Dict[str, Any]],
    max_months: int = MAX_MONTHS,
    searched_months: Optional[int] = None,
) -> str:
    """텔레그램 응답용 한 줄. 예: "실거래가 : 27억8,000만 26.05.04 24층 49.593㎡" """
    if not trade:
        months = searched_months if searched_months else max_months
        if months >= 12 and months % 12 == 0:
            period = f"최근 {months // 12}년"
        else:
            period = f"최근 {months}개월"
        return f"실거래가 : 동일면적 거래 없음 ({period})"
    deal_date = str(trade.get("deal_date", ""))[2:].replace("-", ".")
    return (
        f"실거래가 : {_format_price_10k(trade['price_10k'])} {deal_date} "
        f"{trade.get('floor', '')}층 {trade.get('area_m2')}㎡"
    )


def lookup_registry_trade_line(
    address: str,
    area: Any,
    complex_name: Optional[str] = None,
    property_type: Optional[str] = None,
) -> Optional[str]:
    """등기부 주소·면적으로 실거래가 한 줄을 만든다. 단지명이나 법정동코드를 못 찾으면 None."""
    deadline = time.monotonic() + LOOKUP_BUDGET_SEC
    registry_area = parse_exclusive_area(area)
    if not address or registry_area is None:
        return None

    from KB_api.kb_price_api import KBPriceAPI
    from utils.real_transaction_api import _extract_complex_name_from_address

    complex_name = complex_name or _extract_complex_name_from_address(address)
    dongcode = KBPriceAPI().find_dongcode(address)
    if not complex_name or not dongcode:
        logger.info("실거래가 조회 생략 (단지명=%s, 법정동코드=%s)", complex_name, dongcode)
        return None

    asset = ASSET_BY_PROPERTY_TYPE.get((property_type or "").strip(), "apartment")
    try:
        trade, searched = find_same_area_trade(
            dongcode[:5],
            complex_name,
            registry_area,
            asset=asset,
            deadline=deadline,
        )
    except RealEstateLookupError as e:
        logger.warning("실거래가 조회 실패: %s", e)
        return "실거래가 : 조회 실패"
    return format_trade_line(trade, searched_months=searched or MAX_MONTHS)
