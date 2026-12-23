# -*- coding: utf-8 -*-
"""전산 HTTP 호출용 분석·산출. 텔레그램 PDF 방·금융사 방과 같은 엔진을 쓴다."""
import os
import re
import sys
import tempfile
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from parsers.message_parser import MessageParser
from parsers.registry_parser import RegistryTextNotFoundError, analyze_pdf
from calculator.base_calculator import BaseCalculator
from utils.formatter import format_all_results
from utils.validators import (
    extract_bank_appraisal_price_from_special_notes,
    extract_kb_ai_price_from_special_notes,
    extract_housematch_price_from_special_notes,
    extract_realestatetech_price_from_special_notes,
    extract_korea_realestate_price_from_special_notes,
    parse_price_manwon,
)
from services.registry_report import format_registry_result


MAX_PDF_BYTES = 10 * 1024 * 1024


class CalcHttpError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def require_calc_secret(headers):
    expected = (os.getenv("CALC_API_SECRET") or "").strip()
    if not expected:
        raise CalcHttpError("계산기 호출 비밀키가 설정되지 않았습니다.", 503)
    auth = ""
    if headers:
        auth = headers.get("Authorization") or headers.get("authorization") or ""
        key = headers.get("X-Arena-Calc-Key") or headers.get("x-arena-calc-key") or ""
    else:
        key = ""
    token = ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    elif key:
        token = str(key).strip()
    if token != expected:
        raise CalcHttpError("계산기 호출 권한이 없습니다.", 401)


def _download_pdf(url):
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise CalcHttpError("PDF 주소가 올바르지 않습니다.")
    req = Request(url, headers={"User-Agent": "arena-calc-http"})
    with urlopen(req, timeout=30) as resp:
        data = resp.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise CalcHttpError("10MB 이하 PDF만 분석할 수 있습니다.")
    if not data:
        raise CalcHttpError("PDF를 읽지 못했습니다.")
    return data


def _pdf_bytes_from_payload(payload):
    import base64

    raw_b64 = payload.get("pdf_base64") or payload.get("pdfBase64") or ""
    pdf_url = (payload.get("pdf_url") or payload.get("pdfUrl") or "").strip()
    if raw_b64:
        try:
            data = base64.b64decode(raw_b64, validate=False)
        except Exception:
            raise CalcHttpError("PDF 내용을 읽지 못했습니다.")
        if len(data) > MAX_PDF_BYTES:
            raise CalcHttpError("10MB 이하 PDF만 분석할 수 있습니다.")
        if not data:
            raise CalcHttpError("PDF를 읽지 못했습니다.")
        return data
    if pdf_url:
        return _download_pdf(pdf_url)
    raise CalcHttpError("등기부 PDF가 필요합니다.")


def analyze_payload(payload):
    file_name = str(payload.get("file_name") or payload.get("fileName") or "registry.pdf")
    if not file_name.lower().endswith(".pdf"):
        raise CalcHttpError("PDF 파일만 분석할 수 있습니다.")
    caption = str(payload.get("caption") or payload.get("customerText") or "")
    pdf_bytes = _pdf_bytes_from_payload(payload)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as tmp_file:
            tmp_file.write(pdf_bytes)
            tmp_path = tmp_file.name
        try:
            result = analyze_pdf(tmp_path)
        except RegistryTextNotFoundError as exc:
            raise CalcHttpError(getattr(exc, "USER_MESSAGE", None) or RegistryTextNotFoundError.USER_MESSAGE)
        skip_trade = bool(payload.get("skip_trade") or payload.get("skipTrade"))
        summary = format_registry_result(
            result, caption, file_name, pdf_only=False, skip_trade=skip_trade
        )
        if summary and "KB 시세가 검색되지 않으므로" in summary:
            raise CalcHttpError(summary)
        return {"ok": True, "summary": summary, "fileName": file_name, "tradePending": skip_trade}
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def merge_request(summary, request_text):
    text = str(summary or "").rstrip()
    request_text = str(request_text or "").strip()
    if not request_text:
        return text
    if re.search(r"^요청사항\s*:", text, re.M):
        return re.sub(r"^요청사항\s*:.*$", "요청사항 : " + request_text, text, count=1, flags=re.M)
    return text + "\n요청사항 : " + request_text


def _has_area(area):
    if area is None:
        return False
    if isinstance(area, str) and area.strip():
        return True
    try:
        return float(area) > 0
    except (ValueError, TypeError):
        return False


def calculate_from_text(message_text, kind="banks"):
    parser = MessageParser()
    property_data = parser.parse(message_text)
    has_meaningful_data = any([
        property_data.get("kb_price") is not None,
        property_data.get("kb_ai_price") is not None,
        property_data.get("housematch_price") is not None,
        property_data.get("address"),
        property_data.get("property_type"),
        bool(property_data.get("mortgages")),
    ])
    if not has_meaningful_data:
        raise CalcHttpError("한도 산출에 필요한 정리문이 없습니다.")

    missing_required = []
    missing_optional = []
    kb_api_searched = False
    kb_api_failed = False
    kb_api_no_result = False

    address = property_data.get("address", "")
    area = property_data.get("area")
    # 저축·캐피탈은 금융사 방처럼 KB를 다시 조회하고, 대부는 대부 방처럼 정리문 시세만 쓴다.
    if kind != "loan" and address and address != "확인불가" and _has_area(area):
        kb_api_searched = True
        try:
            area_for_kb = str(area).strip() if area else "0"
            from KB_api.kb_price_api import get_kb_price_from_registry
            kb_result = get_kb_price_from_registry(address, area_for_kb, registry_text=message_text)
            if kb_result:
                kb_price_num = kb_result.get("kb_price")
                if kb_price_num:
                    kb_price_min_num = kb_result.get("kb_price_min")
                    kb_raw = f"KB시세: 일반 {int(kb_price_num):,}만원"
                    if kb_price_min_num:
                        kb_raw += f" 하한 {int(kb_price_min_num):,}만원"
                    property_data["kb_price"] = kb_price_num
                    property_data["kb_price_raw"] = kb_raw
                    property_data["price_type"] = "kb"
                    for alt_key in ("kb_ai_price", "housematch_price", "realestatetech_price"):
                        property_data[alt_key] = None
                kb_ai_from_api = kb_result.get("kb_ai_price")
                kb_field_raw = str(property_data.get("kb_price_raw") or "")
                kb_field_is_appraisal = any(k in kb_field_raw for k in ("탁감", "감정가"))
                if kb_ai_from_api and (not property_data.get("kb_price") or kb_field_is_appraisal):
                    kb_ai_min_from_api = kb_result.get("kb_ai_price_min")
                    ai_raw = f"KB AI시세: 일반 {int(kb_ai_from_api):,}만원"
                    if kb_ai_min_from_api:
                        ai_raw += f" 하한 {int(kb_ai_min_from_api):,}만원"
                    property_data["kb_ai_price"] = kb_ai_from_api
                    property_data["kb_ai_price_raw"] = ai_raw
                    if not property_data.get("kb_price"):
                        property_data["kb_price_raw"] = ai_raw
                    property_data["price_type"] = "kb_ai"
                if kb_result.get("approval_date") is not None:
                    property_data["approval_date"] = kb_result["approval_date"]
                if kb_result.get("years_since_completion") is not None:
                    property_data["years_since_completion"] = kb_result["years_since_completion"]
                if kb_result.get("households") is not None:
                    property_data["household_count"] = kb_result["households"]
                if kb_result.get("complex_type") and not property_data.get("property_type"):
                    property_data["property_type"] = kb_result["complex_type"]
                if not kb_price_num and not kb_ai_from_api:
                    kb_api_no_result = True
            else:
                kb_api_no_result = True
        except Exception as exc:
            kb_api_failed = True
            print(f"[CALC] KB 시세 조회 중 오류: {exc}", file=sys.stderr, flush=True)

    if not property_data.get("kb_price"):
        special_notes = property_data.get("special_notes", "") or ""
        bank_appraisal_price = extract_bank_appraisal_price_from_special_notes(special_notes)
        kb_ai_price = property_data.get("kb_ai_price") or extract_kb_ai_price_from_special_notes(
            special_notes
        ) or extract_kb_ai_price_from_special_notes(message_text)
        housematch_price = property_data.get("housematch_price") or extract_housematch_price_from_special_notes(special_notes)
        realestatetech_price = property_data.get("realestatetech_price") or extract_realestatetech_price_from_special_notes(special_notes)
        korea_realestate_price = extract_korea_realestate_price_from_special_notes(special_notes)
        real_transaction_price = property_data.get("real_transaction_price")
        if real_transaction_price is None:
            tx_match = re.search(r"실거래가\s*[:：]?\s*([^\n]+)", special_notes)
            if tx_match:
                real_transaction_price = parse_price_manwon(tx_match.group(1))
        has_alternative_price = any([
            bank_appraisal_price is not None,
            kb_ai_price is not None,
            housematch_price is not None,
            realestatetech_price is not None,
            korea_realestate_price is not None,
            real_transaction_price is not None,
        ])
        if has_alternative_price:
            if kb_ai_price is not None and not property_data.get("kb_ai_price"):
                property_data["kb_ai_price"] = kb_ai_price
                property_data["price_type"] = "kb_ai"
            if housematch_price is not None and not property_data.get("housematch_price"):
                property_data["housematch_price"] = housematch_price
                property_data["price_type"] = "housematch"
        else:
            missing_required.append("KB시세")

    if not property_data.get("address") or not property_data.get("region"):
        missing_required.append("주소(시/구 포함)")
    if not property_data.get("property_type"):
        missing_optional.append("물건 유형(아파트/빌라/오피스텔 등)")

    if missing_required:
        if "KB시세" in missing_required and kb_api_searched:
            raise CalcHttpError("KB 시세가 검색되지 않으므로 다른 시세 첨부 부탁드립니다")
        lines = ["한도 산출을 위해 아래 정보가 필요합니다."]
        for item in missing_required:
            lines.append(f"- {item}")
        if missing_optional:
            lines.append("")
            lines.append("추가로 있으면 함께 보내주세요:")
            lines.append("- " + ", ".join(missing_optional))
        raise CalcHttpError("\n".join(lines))

    if kind == "loan":
        results = BaseCalculator.calculate_all_loans(property_data)
    else:
        results = BaseCalculator.calculate_all_banks(property_data)
    formatted = format_all_results(results, property_data)
    if missing_optional:
        formatted += "\n\n추가 정보가 있으면 반영해 드릴게요:\n- " + ", ".join(missing_optional)
    return formatted


def calculate_banks_from_text(message_text):
    return calculate_from_text(message_text, "banks")


def calculate_payload(payload):
    summary = str(payload.get("summary") or payload.get("limitSummary") or "")
    request_text = str(payload.get("request") or payload.get("limitRequest") or "")
    kind = str(payload.get("kind") or payload.get("calculator") or "banks").strip().lower()
    if kind in ("loan", "loans", "daebu"):
        kind = "loan"
    else:
        kind = "banks"
    if not summary.strip():
        raise CalcHttpError("1차 정리문이 필요합니다.")
    message_text = merge_request(summary, request_text)
    result = calculate_from_text(message_text, kind)
    return {"ok": True, "result": result, "message": message_text, "kind": kind}


def _summary_field(summary, label):
    match = re.search(rf"^{label}\s*:\s*(.+)$", str(summary or ""), re.M)
    return match.group(1).strip() if match else ""


def _replace_trade_line(summary, trade_line):
    text = str(summary or "")
    if re.search(r"^실거래가\s*:", text, re.M):
        if trade_line:
            return re.sub(r"^실거래가\s*:.*$", trade_line, text, count=1, flags=re.M)
        return re.sub(r"^실거래가\s*:.*\n?", "", text, count=1, flags=re.M)
    if not trade_line:
        return text
    marker = "=========설정내역========="
    if marker in text:
        return text.replace(marker, trade_line + "\n" + marker, 1)
    return text.rstrip() + "\n" + trade_line


def fill_trade_payload(payload):
    summary = str(payload.get("summary") or payload.get("limitSummary") or "")
    if not summary.strip():
        raise CalcHttpError("1차 정리문이 필요합니다.")
    if re.search(r"^실거래가\s*:", summary, re.M) and "조회 중" not in summary:
        return {"ok": True, "summary": summary, "tradePending": False}

    from real_estate_search import lookup_registry_trade_line

    address = _summary_field(summary, r"주\s*소")
    area = _summary_field(summary, r"면\s*적")
    property_type = _summary_field(summary, r"구\s*분")
    complex_name = _summary_field(summary, r"단지명") or None
    trade_line = lookup_registry_trade_line(
        address,
        area,
        complex_name=complex_name,
        property_type=property_type,
    )
    filled = _replace_trade_line(summary, trade_line)
    return {"ok": True, "summary": filled, "tradePending": False, "tradeLine": trade_line or ""}
