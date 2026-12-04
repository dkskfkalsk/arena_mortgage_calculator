# -*- coding: utf-8 -*-
"""
등기부등본 PDF 파싱 모듈
- 9가지 핵심 정보 자동 추출
- 일반 등기부등본 및 경매 물건지 등기부등본 지원
- PyMuPDF(fitz) 사용으로 빠른 텍스트 추출
"""

import fitz  # PyMuPDF
import re
import os
import json
import sys
import logging
from math import gcd
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, asdict

# 로깅 설정 - Vercel 환경에서 stderr로 출력
is_vercel = os.getenv('VERCEL') == '1' or os.getenv('VERCEL_ENV') is not None
handlers = [logging.StreamHandler(sys.stderr)]

if not is_vercel:
    try:
        handlers.append(logging.FileHandler('registry_parser_debug.log', encoding='utf-8'))
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO if is_vercel else logging.DEBUG,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=handlers
)
logger = logging.getLogger(__name__)
if is_vercel:
    logger.setLevel(logging.INFO)


@dataclass
class MortgageInfo:
    """근저당권/전세권 설정 정보"""
    순위번호: str
    근저당권자: str
    채무자: str
    채권최고액: str
    설정일: str
    권리종류: str = "근저당권"  # "근저당권" 또는 "전세권"


@dataclass
class OwnerInfo:
    """소유자 정보"""
    성명: str
    주민번호: str
    생년월일: str
    주소: str
    지분: str = "단독소유"
    성별코드: str = ""  # 주민번호 뒷자리 첫 숫자. 마스킹이면 빈 문자열


@dataclass
class SeizureInfo:
    """압류/가압류 정보"""
    종류: str  # 압류, 가압류
    권리자: str
    접수일: str
    원인: str = ""


@dataclass
class AuctionInfo:
    """경매 정보"""
    종류: str  # 임의경매, 강제경매
    채권자: str
    접수일: str
    사건번호: str = ""


@dataclass
class ProvisionalRegistrationInfo:
    """가등기 정보 (소유권이전청구권가등기 등)"""
    종류: str  # 가등기
    권리자: str
    접수일: str


class RegistryTextNotFoundError(ValueError):
    """텍스트 레이어가 없는 PDF(스캔본 등). 정규식 파싱 불가."""

    USER_MESSAGE = "텍스트를 읽을 수 없는 PDF입니다. 등기소 발급본(요약본 포함)을 다시 올려 주세요."

    def __init__(self, message: str = None):
        super().__init__(message or self.USER_MESSAGE)


@dataclass
class RegistryDocument:
    """등기부등본 파싱 결과"""
    # 기본 정보
    고유번호: str = ""
    부동산_주소: str = ""
    면적: str = ""
    층수정보: str = ""  # 예: "15층 중 2층"
    
    # 소유자 정보
    소유자목록: List[OwnerInfo] = None
    소유권이전일: str = ""
    
    # 근저당권 정보
    근저당권목록: List[MortgageInfo] = None
    
    # 압류/가압류 정보
    압류목록: List[SeizureInfo] = None
    
    # 경매 정보
    경매목록: List[AuctionInfo] = None

    # 가등기 정보 (요약본 갑구에 남아 있는 것만)
    가등기목록: List[ProvisionalRegistrationInfo] = None
    
    # 환매특약/전매제한 정보
    환매특약: str = ""
    
    # 별도등기 정보
    별도등기: bool = False  # True면 별도등기 있음, False면 없거나 말소됨
    
    # 대지권 미등기 (집합건물 표제부에 대지권 항목 없음)
    대지권미등기: bool = False

    # 토지 지목 (임야·대·전 등). 토지 등기가 아니면 빈 문자열
    지목: str = ""

    # 캡션에 구분이 없을 때 쓰는 물건 종류 (토지·임야·단독주택 등)
    부동산구분: str = ""
    
    # 수탁자 여부 (신탁인 경우)
    수탁자여부: bool = False  # True면 수탁자가 있음 (신탁)
    
    # 원본 텍스트
    원본텍스트: str = ""
    
    def __post_init__(self):
        if self.소유자목록 is None:
            self.소유자목록 = []
        if self.근저당권목록 is None:
            self.근저당권목록 = []
        if self.압류목록 is None:
            self.압류목록 = []
        if self.경매목록 is None:
            self.경매목록 = []
        if self.가등기목록 is None:
            self.가등기목록 = []
    
    def to_dict(self) -> Dict:
        """딕셔너리로 변환"""
        return {
            "고유번호": self.고유번호,
            "부동산_주소": self.부동산_주소,
            "면적": self.면적,
            "층수정보": self.층수정보,
            "소유권이전일": self.소유권이전일,
            "소유자목록": [asdict(o) for o in self.소유자목록],
            "근저당권목록": [asdict(m) for m in self.근저당권목록],
            "압류목록": [asdict(s) for s in self.압류목록],
            "경매목록": [asdict(a) for a in self.경매목록],
            "가등기목록": [asdict(g) for g in self.가등기목록],
            "환매특약": self.환매특약,
        }
    
    def summary(self) -> str:
        """요약 정보 출력"""
        lines = []
        lines.append("=" * 60)
        lines.append("【 등기부등본 분석 결과 】")
        lines.append("=" * 60)
        
        lines.append(f"\n▶ 고유번호: {self.고유번호}")
        lines.append(f"▶ 부동산 주소: {self.부동산_주소}")
        lines.append(f"▶ 면적: {self.면적}")
        lines.append(f"▶ 층수: {self.층수정보}")
        lines.append(f"▶ 소유권이전일: {self.소유권이전일}")
        
        lines.append(f"\n【 소유자 정보 】 ({len(self.소유자목록)}명)")
        for i, owner in enumerate(self.소유자목록, 1):
            lines.append(f"  {i}. {owner.성명} ({owner.생년월일}) - {owner.지분}")
            lines.append(f"     주소: {owner.주소}")
        
        lines.append(f"\n【 근저당권 설정 내역 】 ({len(self.근저당권목록)}건)")
        for i, m in enumerate(self.근저당권목록, 1):
            lines.append(f"  {i}. [{m.순위번호}] 채권최고액: {m.채권최고액}")
            lines.append(f"     근저당권자: {m.근저당권자}")
            lines.append(f"     채무자: {m.채무자}")
            lines.append(f"     설정일: {m.설정일}")
        
        if self.압류목록:
            lines.append(f"\n【 압류/가압류 】 ({len(self.압류목록)}건)")
            for i, s in enumerate(self.압류목록, 1):
                lines.append(f"  {i}. [{s.종류}] 권리자: {s.권리자}")
                lines.append(f"     접수일: {s.접수일}")
        else:
            lines.append(f"\n【 압류/가압류 】 없음")
        
        if self.경매목록:
            lines.append(f"\n【 경매 정보 】 ({len(self.경매목록)}건)")
            for i, a in enumerate(self.경매목록, 1):
                lines.append(f"  {i}. [{a.종류}] 채권자: {a.채권자}")
                lines.append(f"     접수일: {a.접수일}")
                if a.사건번호:
                    lines.append(f"     사건번호: {a.사건번호}")
        else:
            lines.append(f"\n【 경매 정보 】 없음")

        if self.가등기목록:
            lines.append(f"\n【 가등기 】 ({len(self.가등기목록)}건)")
            for i, g in enumerate(self.가등기목록, 1):
                lines.append(f"  {i}. [{g.종류}] 권리자: {g.권리자}")
                lines.append(f"     접수일: {g.접수일}")
        else:
            lines.append(f"\n【 가등기 】 없음")
        
        lines.append("\n" + "=" * 60)
        return "\n".join(lines)


# 두류1,2동새마을금고처럼 동번호 사이 쉼표·중점이 있는 기관명
_CREDITOR_NAME_TOKEN = r"[가-힣a-zA-Z][가-힣a-zA-Z0-9,·.&-]*"

# 전유부분 대지권 표시 ('대지권의 목적인 토지의 표시'는 1동 건물 토지라 제외)
_LAND_RIGHT_DISPLAY_RE = re.compile(
    r"\(\s*대지권의\s*표시\s*\)|대지권\s*종류|대지권\s*비율"
)


def _normalize_creditor_name(raw: str) -> str:
    name = re.split(r"[\n\r]", raw or "")[0]
    name = re.split(r"\n\s*\d+|\n\s*[가-힣]+\s*근저당권", name)[0]
    name = re.split(r"\d{6}-\d+", name)[0]
    name = re.sub(r"\s+", "", name).strip(" ,·.&-")
    # 등기부 국세 근저당은 권리자가 '국' 한 글자로 찍힌다.
    if name == "국":
        return "국세"
    if len(name) < 2 or name.isdigit():
        return ""
    return name


class RegistryParser:
    """등기부등본 PDF 파서"""
    
    def __init__(self):
        self.text = ""
        self.pages_text = []
    
    def extract_text_from_pdf(self, pdf_path: str) -> str:
        """PDF에서 텍스트 추출 (PyMuPDF 사용 - 고속)"""
        all_text = []
        self.pages_text = []
        
        doc = fitz.open(pdf_path)
        try:
            for page in doc:
                text = page.get_text() or ""
                all_text.append(text)
                self.pages_text.append(text)
        finally:
            doc.close()
        
        self.text = "\n".join(all_text)
        return self.text
    
    def parse(self, pdf_path: str) -> RegistryDocument:
        """PDF 파싱하여 RegistryDocument 반환. 텍스트 레이어가 없으면 RegistryTextNotFoundError."""
        self.extract_text_from_pdf(pdf_path)
        if not self.text.strip():
            logger.warning("텍스트 레이어 없는 PDF(스캔본 추정): %s", os.path.basename(pdf_path))
            raise RegistryTextNotFoundError()
        
        doc = RegistryDocument()
        doc.원본텍스트 = self.text
        
        # 각 항목 추출
        doc.고유번호 = self._extract_document_number()
        doc.부동산_주소 = self._extract_address()
        doc.면적 = self._extract_area()
        doc.층수정보 = self._extract_floor_info()
        doc.소유자목록 = self._extract_owners()
        doc.소유권이전일 = self._extract_ownership_transfer_date()
        doc.근저당권목록 = self._extract_mortgages()
        doc.압류목록 = self._extract_seizures()
        doc.경매목록 = self._extract_auctions()
        doc.가등기목록 = self._extract_provisional_registrations()
        doc.환매특약 = self._extract_special_conditions()
        doc.별도등기 = self._extract_separate_registry()
        doc.대지권미등기 = self._extract_no_land_registry()
        doc.지목 = self._extract_land_category()
        doc.부동산구분 = self._extract_property_kind(doc.지목)
        
        # 수탁자 여부 확인 (갑구에 수탁자 키워드가 있는지 확인)
        doc.수탁자여부 = self._check_trustee()
        
        return doc
    
    def _extract_document_number(self) -> str:
        """고유번호 추출"""
        # 패턴: 고유번호 1234-1234-123456
        pattern = r'고유번호\s*(\d{4}-\d{4}-\d+)'
        match = re.search(pattern, self.text)
        if match:
            return match.group(1)
        return ""
    
    def _is_truncated_address(self, addr: str) -> bool:
        """1페이지 요약 등에서 '...'로 잘린 주소인지 확인"""
        return bool(re.search(r'(?:\.{2,}|…)\s*$', addr.strip()))

    _ADDRESS_HEADER_COMPACT = {
        "건물내역", "등기원인및기타사항", "등기원인", "기타사항",
        "소재지번건물명칭및번호", "건물명칭및번호", "표시번호",
        "권리자및기타사항", "기록사항없음",
    }

    def _looks_like_registry_address(self, addr: str) -> bool:
        """표제 헤더('건 물 내 역')가 아니라 실제 주소인지."""
        compact = re.sub(r"\s+", "", addr or "")
        if not compact or compact in self._ADDRESS_HEADER_COMPACT:
            return False
        return bool(re.search(
            r"(?:특별시|광역시|특별자치시|특별자치도|도|시|군|구|읍|면|동|리|로|길)",
            compact,
        ))

    def _append_unit_to_address(self, base_addr: str, unit_line: str) -> str:
        """제N동 제N층 제N호 등 전유부분 표시를 주소에 붙임"""
        unit = re.sub(r'\s+', ' ', unit_line.strip())
        if not unit or unit in base_addr:
            return base_addr
        return f"{base_addr} {unit}"

    def _extract_tagged_registry_address(self, tag: str) -> str:
        """[집합건물] / [건물] 주소 추출. 1페이지 생략(...)이면 표제부 전체 주소 우선."""
        candidates = []
        pattern = rf'\[\s*{re.escape(tag)}\s*\]\s*(.+?)(?:\n|$)'
        for match in re.finditer(pattern, self.text):
            addr = re.sub(r'\s+', ' ', match.group(1).strip())
            if len(addr) > 5 and self._looks_like_registry_address(addr):
                candidates.append((match.start(), addr))

        if not candidates:
            return ""

        full_candidates = [
            (pos, addr) for pos, addr in candidates if not self._is_truncated_address(addr)
        ]
        if full_candidates:
            best_pos, best_addr = max(full_candidates, key=lambda x: len(x[1]))
        else:
            best_pos, best_addr = candidates[0]
            best_addr = re.sub(r'(?:\.{2,}|…)\s*$', '', best_addr).strip()

        if tag == "집합건물":
            remainder = self.text[best_pos:]
            unit_match = re.search(
                r'\[집합건물\]\s*[^\n]+\n\s*(제\s*\d+동\s*제\s*\d+층\s*제\s*\d+호)',
                remainder
            )
            if unit_match:
                best_addr = self._append_unit_to_address(best_addr, unit_match.group(1))

        return best_addr

    def _extract_collective_building_address(self) -> str:
        """[집합건물] 주소 추출 - 1페이지 생략(...) 시 표제부 등 후속 페이지 전체 주소 우선"""
        return self._extract_tagged_registry_address("집합건물")

    def _extract_address(self) -> str:
        """부동산 주소 추출"""
        collective_addr = self._extract_collective_building_address()
        if collective_addr:
            return collective_addr

        building_addr = self._extract_tagged_registry_address("건물")
        if building_addr:
            return building_addr
        
        # 소재지 / 소재지번 다음 줄 (컬럼 헤더 '건 물 내 역'은 제외)
        pattern = r'소재지번[^\n]*\n\s*(.+?)(?:\n|$)'
        match = re.search(pattern, self.text)
        if match:
            addr = re.sub(r'\s+', ' ', match.group(1).strip())
            if len(addr) > 5 and self._looks_like_registry_address(addr):
                return addr
        
        # 소재지 : 주소 (한 줄)
        pattern = r'소재지\s*[:：]\s*(.+?)(?:\n|$)'
        match = re.search(pattern, self.text)
        if match:
            addr = re.sub(r'\s+', ' ', match.group(1).strip())
            if len(addr) > 5 and self._looks_like_registry_address(addr):
                return addr
        
        return ""
    
    @staticmethod
    def _normalize_split_decimals(text: str) -> str:
        """PDF에서 '84\\n.8799㎡'처럼 정수부와 소수부가 줄바꿈으로 끊긴 숫자를 이어 붙임"""
        return re.sub(r'(\d+)\s*[\r\n]+\s*(\.\d+)', r'\1\2', text)

    # 전유부분 호수: 일반 '제702호' 및 복합호수 '제605-1804호'
    _UNIT_HO_RE = r'제\s*\d+(?:-\d+)?호'
    # (전 1) 같은 이기 표시는 섹션이 아님. 대지권/갑구에서만 전유부분 블록을 끊는다.
    _EXCLUSIVE_BUILDING_SECTION_RE = re.compile(
        r'\(\s*전유부분의\s*건물의\s*표시\s*\)\s*([\s\S]*?)'
        r'(?=\(\s*대지권의\s*표시\s*\)|【\s*갑|【\s*을|【|$)'
    )

    def _exclusive_building_section(self, text: str) -> str:
        match = self._EXCLUSIVE_BUILDING_SECTION_RE.search(text)
        return match.group(1) if match else ""

    def _bare_exclusive_area(self, section: str) -> str:
        """전유부분 칸에 ㎡ 없이 면적 숫자만 있는 경우. 예: 도면편철장 다음 줄 '128.118'."""
        if not section:
            return ""

        def as_area(num: str) -> str:
            try:
                value = float(num)
            except ValueError:
                return ""
            if 10 <= value <= 300:
                return f"{num}㎡"
            return ""

        after_sheet = re.search(
            r'도면편철장[^\n]*\n\s*(\d+\.?\d*)\s*(?:\n|$)',
            section,
        )
        if after_sheet:
            found = as_area(after_sheet.group(1))
            if found:
                return found

        after_unit = re.search(
            rf'{self._UNIT_HO_RE}[\s\S]{{0,200}}?(?:^|\n)\s*(\d+\.?\d*)\s*(?:\n|$)',
            section,
        )
        if after_unit:
            return as_area(after_unit.group(1))
        return ""

    def _extract_building_floor_area_sum(self) -> str:
        """
        일반건물(단독주택 등) 표제부 층별 면적 합산(연면적).
        전유부분이 없는 건물 등기는 '1층 84.78㎡ / 2층 55.32㎡'만 있다.
        행정구역변경으로 같은 층이 반복되면 층당 첫 값만 쓰고, 지하는 제외한다.
        """
        if self._extract_primary_registry_kind() != "건물":
            return ""
        table = ""
        m = re.search(
            r'【\s*표\s*제\s*부\s*】[\s\S]*?(?=【\s*갑\s*구\s*】|【|$)',
            self.text,
            re.IGNORECASE,
        )
        search_text = m.group(0) if m else self.text[:4000]
        floor_areas: Dict[str, float] = {}
        for fm in re.finditer(r'(\d+)\s*층\s+(\d+\.?\d*)\s*㎡', search_text):
            start = max(0, fm.start() - 3)
            prefix = search_text[start:fm.start()]
            if "지하" in prefix or (fm.start() > 0 and search_text[fm.start() - 1] == "지"):
                continue
            floor = fm.group(1)
            try:
                area = float(fm.group(2))
            except ValueError:
                continue
            if floor in floor_areas or not (5 <= area <= 1000):
                continue
            floor_areas[floor] = area
        if not floor_areas:
            return ""
        total = sum(floor_areas.values())
        if total < 10:
            return ""
        formatted = f"{total:.2f}".rstrip("0").rstrip(".")
        return f"{formatted}㎡"

    def _extract_area(self) -> str:
        """면적 추출 (전용면적) - 표제부 '전유부분의 건물의 표시'에 기재된 면적 사용"""
        # 줄바꿈으로 쪼개진 소수(예: 84\\n.8799㎡)를 먼저 복원
        text = self._normalize_split_decimals(self.text)

        # 일반건물 등기: 전유부분이 없어 층별 면적 합산이 연면적이다
        building_area = self._extract_building_floor_area_sum()
        if building_area:
            return building_area

        # 1순위: ( 전유부분의 건물의 표시 ) 블록에서 추출 (층별 면적 240㎡ 등과 구분)
        building_section = self._exclusive_building_section(text)
        if building_section:
            for row_pattern in [
                rf'제\s*\d+층[\s\S]{{0,120}}?{self._UNIT_HO_RE}[\s\S]{{0,80}}?(\d+\.?\d*)\s*㎡',
                rf'제\s*\d+동[\s\S]{{0,120}}?{self._UNIT_HO_RE}[\s\S]{{0,80}}?(\d+\.?\d*)\s*㎡',
            ]:
                match_row = re.search(row_pattern, building_section)
                if match_row:
                    area = match_row.group(1)
                    try:
                        area_float = float(area)
                        if 10 <= area_float <= 300:
                            return f"{area}㎡"
                    except ValueError:
                        pass
            area_matches = list(re.finditer(r'(\d+\.?\d*)\s*㎡', building_section))
            non_floor_areas = []
            for ma in area_matches:
                try:
                    area_float = float(ma.group(1))
                except ValueError:
                    continue
                if not (10 <= area_float <= 300):
                    continue
                start = max(0, ma.start() - 12)
                prefix = building_section[start:ma.start()]
                if re.search(r'\d+층\s*$', prefix):
                    continue
                non_floor_areas.append((area_float, ma.group(1)))
            if non_floor_areas:
                non_floor_areas.sort(key=lambda x: x[0], reverse=True)
                return f"{non_floor_areas[0][1]}㎡"
            bare_area = self._bare_exclusive_area(building_section)
            if bare_area:
                return bare_area

        # 2순위: "제N층 제N호" 직후 150자 이내 첫 XX㎡ (층별 면적 "N층 XX㎡" 제외)
        for m in re.finditer(rf'제\s*\d+층[\s\S]{{0,80}}?{self._UNIT_HO_RE}', text):
            snippet = text[m.end():m.end() + 150]
            area_m = re.search(r'(\d+\.?\d*)\s*㎡', snippet)
            if area_m:
                start = max(0, area_m.start() - 15)
                prefix = snippet[start:area_m.start()]
                if re.search(r'\d+층\s*$', prefix):
                    continue
                try:
                    a = float(area_m.group(1))
                    if 10 <= a <= 300:
                        return f"{area_m.group(1)}㎡"
                except ValueError:
                    pass

        # 공급/전용 형태: "51㎡/37.85㎡" 또는 "51/37.85" → 두 번째(전용면적) 사용
        slash_patterns = [
            r'(\d+\.?\d*)\s*㎡\s*/\s*(\d+\.?\d*)\s*㎡',
            r'(\d+\.?\d*)\s*m²\s*/\s*(\d+\.?\d*)\s*m²',
            r'(\d+\.?\d*)\s*/\s*(\d+\.?\d*)\s*㎡',
            r'(\d+\.?\d*)\s*/\s*(\d+\.?\d*)\s*(?:㎡|m²)',
        ]
        for pattern in slash_patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                area_second = match.group(2)
                try:
                    area_float = float(area_second)
                    if 10 <= area_float <= 300:
                        return f"{area_second}㎡"
                except ValueError:
                    pass

        # 공급 37.85 형태: "51㎡ 37.85㎡" 또는 "51 37.85 ㎡" (같은 줄 공백 구분) → 두 번째(전용) 사용
        # 줄바꿈은 허용하지 않음. 표제부에서 '정자일로 248' 다음 줄의 층별면적(3516㎡)과 붙는 오탐 방지
        space_pair_patterns = [
            r'(\d+\.?\d*)\s*㎡[ \t]+(\d+\.?\d*)\s*㎡',
            r'(\d+\.?\d*)[ \t]+(\d+\.?\d*)\s*㎡',
            r'(\d+\.?\d*)[ \t]+(\d+\.?\d*)\s*[㎡m²]',
        ]
        for pattern in space_pair_patterns:
            match = re.search(pattern, text)
            if match:
                first_num = float(match.group(1))
                second_num = float(match.group(2))
                # 전용이 보통 더 작음: 두 번째가 10~300이면 사용
                if 10 <= second_num <= 300:
                    return f"{match.group(2)}㎡"
                if 10 <= first_num <= 300:
                    return f"{match.group(1)}㎡"

        # "전용면적 37.85" / "전용 37.85㎡" 등 명시적 전용 키워드
        dedicated_patterns = [
            r'전용\s*면적\s*[:\s]*(\d+\.?\d*)\s*[㎡m²]?',
            r'전용\s*[:\s]*(\d+\.?\d*)\s*[㎡m²]',
            r'\(?\s*전용\s*\)?\s*(\d+\.?\d*)\s*[㎡m²]',
        ]
        for pattern in dedicated_patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                try:
                    area_float = float(match.group(1))
                    if 10 <= area_float <= 300:
                        return f"{match.group(1)}㎡"
                except ValueError:
                    pass

        # 표제부 구간: 【 표 제 부 】와 【 갑 구 】 사이 텍스트만 사용. 그 구간에 있는 "㎡" 앞 숫자로 면적 후보 확인
        table_section_for_building = ""
        m_table = re.search(
            r'【\s*표\s*제\s*부\s*】[\s\S]*?(?=【\s*갑\s*구\s*】|【|$)',
            text, re.IGNORECASE
        )
        if m_table:
            table_section_for_building = m_table.group(0)
        search_for_building = table_section_for_building if table_section_for_building else text

        building_section = self._exclusive_building_section(search_for_building)
        # PDF 추출 순서상 ( 전유부분의 건물의 표시 )가 표제부~갑구 구간 밖(다른 페이지)에 있을 수 있음 → 전체 텍스트에서 재탐색
        if not building_section:
            building_section = self._exclusive_building_section(text)
        if building_section:
            # 표제부 표에서 해당 호실 행의 면적 우선: "제N층 제N호" 또는 "제N동 제N호" + 건물내역(철근콘크리트/목조/철골 등) + XX㎡
            # 건물내역 문구는 다양하므로 구조 종류에 의존하지 않고, 호실 직후 ~80자 이내 첫 면적 사용
            for row_pattern in [
                rf'제\s*\d+층[\s\S]{{0,120}}?{self._UNIT_HO_RE}[\s\S]{{0,80}}?(\d+\.?\d*)\s*㎡',
                rf'제\s*\d+동[\s\S]{{0,120}}?{self._UNIT_HO_RE}[\s\S]{{0,80}}?(\d+\.?\d*)\s*㎡',
            ]:
                match_row = re.search(row_pattern, building_section)
                if match_row:
                    area = match_row.group(1)
                    try:
                        area_float = float(area)
                        if 10 <= area_float <= 300:
                            return f"{area}㎡"
                    except ValueError:
                        pass
            # 도면편철장 제N책 제N호 뒤에 오는 면적 (같은 줄 또는 다음 줄)
            match_doyoung = re.search(r'도면편철장\s*제\d+책\s*제\d+호[\s\S]*?(\d+\.?\d*)\s*㎡', building_section)
            if match_doyoung:
                area = match_doyoung.group(1)
                area_float = float(area)
                if 10 <= area_float <= 300:
                    return f"{area}㎡"
            # 전유부분 블록 내 'N층 XX㎡'가 아닌 면적만 수집 (층별 면적 제외)
            area_matches = list(re.finditer(r'(\d+\.?\d*)\s*㎡', building_section))
            non_floor_areas = []
            for ma in area_matches:
                area_float = None
                try:
                    area_float = float(ma.group(1))
                except ValueError:
                    continue
                if not (10 <= area_float <= 300):
                    continue
                # 직전 10자 안에 'N층 '이 있으면 층별 면적으로 간주하고 제외
                start = max(0, ma.start() - 12)
                prefix = building_section[start:ma.start()]
                if re.search(r'\d+층\s*$', prefix):
                    continue
                non_floor_areas.append((area_float, ma.group(1)))
            if non_floor_areas:
                # 전유부분 블록에서는 전용면적 1개가 보통이므로 가장 큰 값 사용 (층별 제외 후)
                non_floor_areas.sort(key=lambda x: x[0], reverse=True)
                return f"{non_floor_areas[0][1]}㎡"
            bare_area = self._bare_exclusive_area(building_section)
            if bare_area:
                return bare_area

        # 1. (전 1) 63.81㎡ 형태: 전유 1호기 전용면적 명시 (동문아파트 등)
        # 이기 등기에서는 '(전 1)' 다음 줄에 호수, 그 다음 줄에 면적이 오는 경우가 있다.
        match = re.search(r'\(전\s*\d+\)[\s\S]{0,80}?(\d+\.?\d*)\s*㎡', text)
        if match:
            area = match.group(1)
            area_float = float(area)
            if 10 <= area_float <= 300:
                return f"{area}㎡"

        # 2. 전유부분 표시 섹션에서 찾기 (제X동 제X호 근처의 면적)
        patterns = [
            r'제?\d+호\s+\S*\s+(\d+\.?\d*)\s*㎡\s*철근',
            r'제?\d+호.*?(\d{2,3}\.?\d*)\s*㎡',
            r'전용면적[:\s]*(\d+\.?\d*)\s*㎡',
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.DOTALL)
            if match:
                area = match.group(1)
                area_float = float(area)
                if 10 <= area_float <= 300:
                    return f"{area}㎡"

        # 3. 표제부 전체: 【 표 제 부 】 ~ 【 갑 구 】 사이에서만 "㎡" 앞 숫자 사용, 'N층 XX㎡' 제외
        # 10~300 범위. 공급/전용 둘 다 있으면 작은 값(전용) 우선, 아니면 가장 큰 값
        table_section = ""
        m = re.search(
            r'【\s*표\s*제\s*부\s*】[\s\S]*?(?=【\s*갑\s*구\s*】|【|$)',
            text, re.IGNORECASE
        )
        if m:
            table_section = m.group(0)
        search_text = table_section if table_section else text

        # ㎡ 외 m², m2 등도 매칭
        area_matches = list(re.finditer(r'(\d+\.?\d*)\s*(?:㎡|m²|m2)', search_text, re.IGNORECASE))
        valid_areas = []
        for ma in area_matches:
            try:
                area_float = float(ma.group(1))
                if not (10 <= area_float <= 300):
                    continue
                start = max(0, ma.start() - 12)
                prefix = search_text[max(0, ma.start() - 20):ma.start()]
                if re.search(r'\d+층\s*$', prefix):
                    continue
                valid_areas.append((area_float, ma.group(1)))
            except ValueError:
                continue

        if valid_areas:
            # 공급/전용 쌍(비율 약 1.2~1.5)이 있으면 작은 값(전용) 사용
            sorted_areas = sorted(valid_areas, key=lambda x: x[0])
            for i, (a_val, a_str) in enumerate(sorted_areas):
                for b_val, b_str in sorted_areas[i + 1:]:
                    ratio = b_val / a_val if a_val > 0 else 0
                    if 1.2 <= ratio <= 1.5 and 10 <= a_val <= 80:
                        return f"{a_str}㎡"
            # 쌍 없으면 기존처럼 가장 큰 값 (단일 면적인 경우)
            valid_areas.sort(key=lambda x: x[0], reverse=True)
            return f"{valid_areas[0][1]}㎡"

        return ""
    
    def _extract_floor_info(self) -> str:
        """층수 정보 추출 (표제부 섹션에서 마지막 층수 추출)"""
        # JavaScript 로직 참고: 【 표 제 부 】 섹션에서 층수+면적 패턴 찾기
        # JavaScript: text.match(/【\s*표\s*제\s*부\s*】[\s\S]*?(\d+)층\s+\d+(\.\d+)?㎡/g)
        # 마지막 매치에서 층수 추출
        
        # 표제부 섹션 찾기 (다음 【 섹션 전까지)
        table_section_pattern = r'【\s*표\s*제\s*부\s*】[\s\S]*?(?=【|$)'
        table_match = re.search(table_section_pattern, self.text, re.IGNORECASE)
        
        if table_match:
            table_text = table_match.group(0)
            # 표제부 안에서 층수+면적 패턴: "15층 3518.21㎡"
            # 주의:
            # - 옥탑1층/옥탑2층은 총층수 후보에서 제외
            # - 지하1층/지1층 등 지하층도 총층수 후보에서 제외
            floor_area_pattern = r'(\d+)층\s+\d+(?:\.\d+)?\s*㎡'
            matches = list(re.finditer(floor_area_pattern, table_text))
            non_basement = []
            for m in matches:
                # 매치된 "N층"이 속한 라인 기준으로 옥탑/다락/펜트층 여부 확인
                line_start = table_text.rfind('\n', 0, m.start()) + 1
                line_prefix = table_text[line_start:m.start()]
                if any(keyword in line_prefix for keyword in ("옥탑", "다락", "펜트")):
                    continue

                # "지하N층", "지1층", "지2층" 등 지하층 제외
                start = max(0, m.start() - 3)
                prefix = table_text[start:m.start()]
                # "지하" 또는 "지" + 숫자 (지1층, 지2층 축약형) 제외
                is_basement = '지하' in prefix or (m.start() > 0 and table_text[m.start() - 1] == '지')
                if not is_basement:
                    non_basement.append(m)
            use_matches = non_basement if non_basement else matches
            
            if use_matches:
                last_match = use_matches[-1]
                total_floor = last_match.group(1)
                
                # 해당 호수의 층 정보 찾기
                unit_floor_pattern = r'제?(\d+)층.*?제?(\d+)호'
                unit_match = re.search(unit_floor_pattern, self.text)
                
                if unit_match:
                    floor = unit_match.group(1)
                    unit = unit_match.group(2)
                    return f"{total_floor}층 중 {floor}층 {unit}호"
                else:
                    return f"{total_floor}층"
        
        # 표제부에서 못 찾은 경우 기존 로직 사용
        total_floor_patterns = [
            r'지상\s*(\d+)층',  # 지상 18층
            r'(\d+)층\s*(?:아파트|연립|다세대|오피스텔|빌라|공동주택)',  # 18층 아파트
            r'총\s*(\d+)층',  # 총 18층
            r'(\d+)층\s*건물',  # 18층 건물
            r'지하\s*\d+층\s*지상\s*(\d+)층',  # 지하 3층 지상 18층
        ]
        
        total_match = None
        for pattern in total_floor_patterns:
            total_match = re.search(pattern, self.text, re.IGNORECASE)
            if total_match:
                break
        
        # 해당 호수의 층
        unit_floor_pattern = r'제?(\d+)층.*?제?(\d+)호'
        unit_match = re.search(unit_floor_pattern, self.text)
        
        if total_match and unit_match:
            total = total_match.group(1)
            floor = unit_match.group(1)
            unit = unit_match.group(2)
            return f"{total}층 중 {floor}층 {unit}호"
        elif unit_match:
            floor = unit_match.group(1)
            unit = unit_match.group(2)
            return f"{floor}층 {unit}호"
        elif total_match:
            # 총층수만 있는 경우
            total = total_match.group(1)
            return f"{total}층"
        
        return ""
    
    def _get_summary_section(self) -> str:
        """요약본(주요 등기사항 요약) 섹션 추출 - 소유지분현황(갑구) 포함"""
        summary_text = ""
        for page_text in reversed(self.pages_text):
            if '소유지분현황' in page_text or '등기명의인' in page_text:
                summary_text = page_text + ("\n" + summary_text if summary_text else "")
        if not summary_text:
            summary_text = self.text
        # 소유지분현황 ( 갑구 ) 블록만 추출
        m = re.search(
            r'소유지분현황\s*\(\s*갑\s*구\s*\)[\s\S]*?(?=소유지분을\s*제외|\(근\)저당권|\[\s*참\s*고|출력일시|$)',
            summary_text, re.IGNORECASE
        )
        if m:
            return m.group(0)
        return summary_text
    
    def _fraction_after_owner(self, text: str, start: int):
        """소유자 표기 직후 최종지분. '14분의 7' → (7, 14), 단독소유 → (1, 1)."""
        rest = text[start:]
        nxt = re.search(r'[가-힣]{2,5}\s*\(\s*(?:소유자|공유자)\s*\)', rest)
        chunk = rest[: nxt.start() if nxt else 240]
        frac = re.search(r'(\d+)\s*분의\s*(\d+)', chunk)
        if frac:
            return int(frac.group(2)), int(frac.group(1))
        if "단독소유" in chunk:
            return 1, 1
        return None, None

    @staticmethod
    def _add_fraction(n1, d1, n2, d2):
        if n1 is None or d1 is None:
            return n2, d2
        if n2 is None or d2 is None:
            return n1, d1
        den = d1 // gcd(d1, d2) * d2
        return n1 * (den // d1) + n2 * (den // d2), den

    @staticmethod
    def _format_share(num, den) -> Optional[str]:
        if num is None or den is None or den == 0:
            return None
        g = gcd(int(num), int(den))
        num = int(num) // g
        den = int(den) // g
        if num == den:
            return "1/1"
        return f"{num}/{den}"

    def _extract_land_category(self) -> str:
        """토지 등기 표제·요약의 지목. 임야·대·전·답 등."""
        # 집합건물·건물 등기의 대지권/공동담보목록에도 토지와 지목이 나온다.
        # 본 등기가 토지일 때만 지목을 추출해야 해당 참조 토지를 현재 물건으로 오인하지 않는다.
        if self._extract_primary_registry_kind() != "토지":
            return ""

        categories = (
            "공장용지", "창고용지", "학교용지", "주유소용지", "목장용지", "종교용지",
            "체육용지", "수도용지", "철도용지", "과수원", "잡종지", "주차장", "유원지",
            "광천지", "사적지", "양어장", "임야", "도로", "구거", "하천", "유지",
            "염전", "제방", "묘지", "공원", "전", "답", "대",
        )
        found = ""
        for blob in re.findall(r'\[토지\][^\n]+', self.text):
            for cat in categories:
                if re.search(rf'{cat}\s*[\d,]+', blob):
                    found = cat
                    break
        if found:
            return found
        block_match = re.search(r'토지의\s*표시[\s\S]{0,900}?갑\s*구', self.text)
        if not block_match:
            return ""
        last = ""
        cat_set = set(categories)
        for line in block_match.group(0).splitlines():
            token = re.sub(r'\s+', '', line)
            if token in cat_set:
                last = token
        return last

    def _extract_primary_registry_kind(self) -> str:
        """
        본 등기의 표제 유형(집합건물·토지·건물).

        공동담보목록에는 현재 물건과 무관한 ``[토지]``·``[건물]``이 반복되므로
        문서에서 가장 먼저 나타나는 등기 표제만 본 물건 유형으로 사용한다.
        """
        candidates = []
        for kind in ("집합건물", "토지", "건물"):
            patterns = (
                rf"-\s*{kind}\s*-",
                rf"\[\s*{kind}\s*\]",
            )
            positions = [
                match.start()
                for pattern in patterns
                for match in [re.search(pattern, self.text)]
                if match
            ]
            if positions:
                candidates.append((min(positions), kind))
        if not candidates:
            return ""
        return min(candidates, key=lambda item: item[0])[1]

    def _extract_property_kind(self, land_category: str) -> str:
        """캡션에 구분이 없을 때 등기 표제에서 토지·임야·단독주택을 추정."""
        primary_kind = self._extract_primary_registry_kind()
        # 물건 용도는 표제부에서만 읽는다. 갑·을구와 공동담보목록에 적힌
        # 다른 물건의 용도가 현재 물건 구분에 섞이지 않도록 첫 권리 섹션 전에 자른다.
        property_header = re.split(
            r'【\s*(?:갑\s*구|을\s*구|공동담보목록)',
            self.text,
            maxsplit=1,
        )[0][:5000]

        if primary_kind == "집합건물":
            # 집합건물은 표제부의 실제 건물 용도를 우선한다. 판별되지 않으면
            # 빈 값으로 두어 KB 조회 결과의 단지 유형을 사용한다.
            if "다세대" in property_header or "연립주택" in property_header:
                return "연립/다세대"
            if "오피스텔" in property_header:
                return "오피스텔"
            if "주상복합" in property_header:
                return "주상복합"
            if "아파트" in property_header:
                return "아파트"
            return ""

        if primary_kind == "토지":
            if land_category == "임야":
                return "임야"
            return "토지"
        if primary_kind == "건물":
            if "다가구" in property_header:
                return "다가구주택"
            if "다중주택" in property_header:
                return "다중주택"
            if "단독주택" in property_header or re.search(r'주택', property_header):
                return "단독주택"
        return ""

    def _extract_owners(self) -> List[OwnerInfo]:
        """소유자 정보 추출 - 요약본 우선, 요약본에서 (수탁자)인 경우만 건너뜀"""
        logger.debug("🔍 소유자 정보 추출 시작")
        
        summary_section = self._get_summary_section()
        
        # 요약본에서 현재 등기명의인이 (수탁자)인 경우만 건너뜀 (말소된 과거 신탁 기록은 무시)
        if re.search(r'[가-힣]{2,4}\s*\(\s*수탁자\s*\)', summary_section):
            logger.debug("⚠️ 요약본에서 수탁자(현재 신탁) 감지 - 빈 리스트 반환")
            return []
        
        owner_matches = []
        
        # 제외할 키워드
        exclude_keywords = ['최종지분', '순위번호', '근저당권', '채권최고액', '설정일', 
                           '소유권', '이전', '등기', '접수', '말소', '갑구', '을구',
                           '출력일시', '고유번호', '소재지', '면적', '층수', '호수']
        
        def is_valid_name(name):
            """이름 유효성 검사"""
            if not name or len(name) < 2 or len(name) > 4:
                return False
            if not re.match(r'^[가-힣]+$', name):
                return False
            for keyword in exclude_keywords:
                if keyword in name:
                    return False
            return True
        
        # 패턴: "이름 (소유자)" 또는 "이름 (공유자)"
        owner_patterns = [
            r'([가-힣]{2,4})\s*\(\s*소유자\s*\)',  # "김지은 (소유자)"
            r'([가-힣]{2,4})\s*\(\s*공유자\s*\)',  # "이름 (공유자)"
        ]
        
        # 1순위: 요약본에서 추출 (나이/주민번호 인식용)
        search_text = summary_section
        for pattern in owner_patterns:
            matches = re.finditer(pattern, search_text)
            for match in matches:
                name = match.group(1).strip()
                logger.debug(f"🔍 패턴 매칭 발견: '{name}' (패턴: {pattern})")
                
                if is_valid_name(name):
                    # 이름 근처에서 주민번호 찾기 (매치 위치 기준 앞뒤 200자)
                    start = max(0, match.start() - 200)
                    end = min(len(search_text), match.end() + 200)
                    context = search_text[start:end]
                    
                    resident = self._resident_parts(context)
                    if resident:
                        resident_num, gender = resident
                        try:
                            num, den = self._fraction_after_owner(search_text, match.end())
                            owner_matches.append((name, resident_num, gender, num, den))
                            logger.info(
                                f"✅ 소유자 추출 성공: {name} (주민번호: {resident_num}-*******) "
                                f"지분={self._format_share(num, den)}"
                            )
                        except Exception as e:
                            logger.debug(f"⚠️ 주민번호 검증 실패: {e}")
                    else:
                        logger.debug(f"⚠️ '{name}' 근처에서 주민번호를 찾을 수 없음")
                else:
                    logger.debug(f"⚠️ '{name}' 이름 유효성 검사 실패")
        
        # 2순위: 요약본에서 못 찾으면 전체 텍스트에서 검색 (수탁자 과거 기록만 있는 경우 대비)
        if not owner_matches and search_text != self.text:
            search_text = self.text
            for pattern in owner_patterns:
                matches = re.finditer(pattern, search_text)
                for match in matches:
                    name = match.group(1).strip()
                    if is_valid_name(name):
                        start = max(0, match.start() - 200)
                        end = min(len(search_text), match.end() + 200)
                        context = search_text[start:end]
                        resident = self._resident_parts(context)
                        if resident:
                            resident_num, gender = resident
                            try:
                                num, den = self._fraction_after_owner(search_text, match.end())
                                owner_matches.append((name, resident_num, gender, num, den))
                                logger.info(
                                    f"✅ 소유자 추출 성공(전체): {name} (주민번호: {resident_num}-*******) "
                                    f"지분={self._format_share(num, den)}"
                                )
                            except Exception:
                                pass
                    if owner_matches:
                        break
                if owner_matches:
                    break
        
        # 같은 사람(이름+주민번호)이 순위번호별로 나뉘면 지분을 합산
        owners = []
        buckets = {}
        order = []
        for name, resident_num, gender, num, den in owner_matches:
            key = (name, resident_num, gender)
            if key not in buckets:
                buckets[key] = [num, den]
                order.append(key)
            else:
                buckets[key][0], buckets[key][1] = self._add_fraction(
                    buckets[key][0], buckets[key][1], num, den
                )
        for name, resident_num, gender in order:
            num, den = buckets[(name, resident_num, gender)]
            birth = self._convert_birth_date(resident_num, gender)
            share = self._format_share(num, den)
            if share == "1/1" and len(order) == 1:
                share = "단독소유"
            elif share is None:
                share = "단독소유" if len(order) == 1 else "확인불가"
            owners.append(OwnerInfo(
                성명=name,
                주민번호=f"{resident_num}-*******",
                생년월일=birth,
                주소="",
                지분=share,
                성별코드=gender,
            ))
        unique_owners = owners
        
        if unique_owners:
            logger.info(f"✅ 총 {len(unique_owners)}명의 소유자 추출 완료: {[o.성명 for o in unique_owners]}")
        else:
            logger.warning("⚠️ 소유자를 찾을 수 없음")
        
        return unique_owners
    
    def _check_trustee(self) -> bool:
        """수탁자 여부 확인 (갑구에 수탁자 키워드가 있는지 확인)"""
        # 마지막 페이지 또는 마지막에서 2번째 페이지의 요약본 확인
        pages_to_check = []
        if len(self.pages_text) >= 1:
            pages_to_check.append(self.pages_text[-1])  # 마지막 페이지
        if len(self.pages_text) >= 2:
            pages_to_check.append(self.pages_text[-2])  # 마지막에서 2번째 페이지
        
        for page_text in pages_to_check:
            # 갑구 섹션 찾기
            gapgu_pattern = r'갑\s*구[\s\S]*?(?=을\s*구|출력일시|$)'
            gapgu_match = re.search(gapgu_pattern, page_text, re.DOTALL | re.IGNORECASE)
            
            if gapgu_match:
                gapgu_text = gapgu_match.group(0)
                # 수탁자 키워드 확인
                if '수탁자' in gapgu_text:
                    return True
        
        return False
    
    def _resident_parts(self, context: str):
        """주민번호 앞 6자리와, 마스킹되지 않은 뒷자리 첫 숫자."""
        match = re.search(r"(\d{6})-(\d|\*)", context)
        if not match:
            return None
        yymmdd, tail = match.group(1), match.group(2)
        try:
            mm, dd = int(yymmdd[2:4]), int(yymmdd[4:6])
        except ValueError:
            return None
        if not (1 <= mm <= 12 and 1 <= dd <= 31):
            return None
        gender = tail if tail.isdigit() else ""
        if not gender:
            digit = re.search(rf"{re.escape(yymmdd)}-(\d)", self.text)
            if digit:
                gender = digit.group(1)
        return yymmdd, gender

    def _convert_birth_date(self, yymmdd: str, gender: str = "") -> str:
        """주민번호 앞자리를 생년월일로 변환. 성별코드가 있으면 세기를 그 숫자로 정한다."""
        if len(yymmdd) != 6:
            return yymmdd

        yy = int(yymmdd[:2])
        mm = yymmdd[2:4]
        dd = yymmdd[4:6]
        if gender in ("1", "2", "5", "6"):
            year = 1900 + yy
        elif gender in ("3", "4", "7", "8"):
            year = 2000 + yy
        elif gender in ("9", "0"):
            year = 1800 + yy
        elif 0 <= yy <= 26:
            year = 2000 + yy
        else:
            year = 1900 + yy

        return f"{year}.{mm}.{dd}"
    
    def _extract_ownership_transfer_date(self) -> str:
        """소유권이전일 추출"""
        # 가장 최근 소유권이전 날짜 찾기
        # 패턴: 소유권이전 YYYY년MM월DD일
        pattern = r'소유권이전\s+(\d{4})년(\d{1,2})월(\d{1,2})일'
        matches = list(re.finditer(pattern, self.text))
        
        if matches:
            # 마지막(가장 최근) 매치 사용
            last_match = matches[-1]
            year = last_match.group(1)
            month = last_match.group(2).zfill(2)
            day = last_match.group(3).zfill(2)
            return f"{year}.{month}.{day}"
        
        return ""
    
    def _extract_mortgages(self) -> List[MortgageInfo]:
        """근저당권 설정 내역 추출"""
        mortgages = []
        sub_ranks: Dict[int, str] = {}
        
        # 을구 섹션 찾기 (근저당권 변경 확인용)
        eulgu_pattern = r'을\s*구[\s\S]*?(?=출력일시|$)'
        eulgu_match = re.search(eulgu_pattern, self.text, re.DOTALL | re.IGNORECASE)
        eulgu_text = eulgu_match.group(0) if eulgu_match else ""
        
        # 방법 1: 주요 등기사항 요약에서 추출 (가장 정확)
        # "3. (근)저당권 및 전세권 등 ( 을구 )" 섹션 찾기
        # [ 참 고 사 항 ] 전까지 포함. 요약이 2페이지 이상이면 중간에
        # "1/2\n출력일시"가 끼어 있으므로 출력일시로 끊으면 뒤쪽 순위가 누락된다.
        summary_section_pattern = r'\(근\)저당권\s*및\s*전세권\s*등[\s\S]*?(?=\[\s*참\s*고|$)'
        summary_match = re.search(summary_section_pattern, self.text, re.DOTALL | re.IGNORECASE)
        
        if summary_match:
            summary_text = summary_match.group(0)
            # 방법: 모든 "N 근저당권설정" 패턴을 먼저 찾고, 각 순위별로 블록 추출
            # 순위 패턴: "14 근저당권설정" 또는 "14\n근저당권설정" (줄바꿈 허용)
            # 추가설정계약은 한 순위번호 아래 "1\n(1)근저당권설정", "1\n(2)근저당권설정"으로 나뉜다.
            rank_pattern = r'(\d+)\s+(?:\((\d+)\)\s*)?근저당권설정'
            rank_matches = list(re.finditer(rank_pattern, summary_text))
            
            # 디버깅: 찾은 순위 개수 확인
            # print(f"DEBUG: Found {len(rank_matches)} rank matches")
            
            for i, rank_match in enumerate(rank_matches):
                rank = rank_match.group(1)
                sub_rank = rank_match.group(2) or ""
                start_pos = rank_match.start()
                
                # 다음 순위 또는 [ 참 고 전까지의 블록 추출
                # 다음 rank_match가 있으면 그 전까지, 없으면 [ 참 고 또는 끝까지
                if i + 1 < len(rank_matches):
                    # 다음 순위까지
                    end_pos = rank_matches[i + 1].start()
                else:
                    # 마지막 순위: [ 참 고 또는 끝까지
                    remaining_text = summary_text[start_pos:]
                    next_ref_match = re.search(r'\[\s*참\s*고', remaining_text)
                    if next_ref_match:
                        end_pos = start_pos + next_ref_match.start()
                    else:
                        end_pos = len(summary_text)
                
                rank_block = summary_text[start_pos:end_pos]
                
                # 해당 블록에서 채권최고액 추출 (초기 설정 금액)
                amount_pattern = r'채권최고액[\s\S]*?금?\s*([\d,]+)\s*원'
                amount_match = re.search(amount_pattern, rank_block)
                if not amount_match:
                    continue  # 채권최고액 못 찾으면 건너뛰기
                initial_amount = amount_match.group(1)
                
                # 같은 순위의 근저당권 변경 사항 확인 (요약 블록 내 + 을구)
                # 요약: "5-4 근저당권변경" / 을구 본문: "5-4 5번근저당권변경"
                # (?<!\d) 없으면 "15-2"가 5번의 "5-2"로 잡혀 뒤 순위 채권최고액이 덮어쓴다.
                rank_boundary = r'(?<!\d)' if str(rank).isdigit() else ''
                change_pattern = (
                    rf'{rank_boundary}{re.escape(str(rank))}\s*-\s*(\d+)\s*'
                    rf'(?:\d+\s*번\s*)?근저당권\s*(?:변경|증액|감액)'
                )
                # 부기번호가 가장 큰 변경이 현재 채권최고액. 같은 부기가 요약·본문에 반복되면 나중 값을 쓴다.
                change_by_sub = {}

                def _collect_changes(source: str, window: int) -> None:
                    for change_match in re.finditer(change_pattern, source, re.IGNORECASE):
                        sub_no = int(change_match.group(1))
                        change_block = source[change_match.start():change_match.start() + window]
                        change_amount_match = re.search(
                            r'채권최고액[\s\S]*?금?\s*([\d,]+)\s*원',
                            change_block,
                        )
                        if change_amount_match:
                            change_by_sub[sub_no] = change_amount_match.group(1)

                _collect_changes(rank_block, 300)
                _collect_changes(eulgu_text, 500)
                amount = change_by_sub[max(change_by_sub)] if change_by_sub else initial_amount
                
                # 날짜 추출
                date_pattern = r'(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일'
                date_match = re.search(date_pattern, rank_block)
                if date_match:
                    year = date_match.group(1)
                    month = date_match.group(2).zfill(2)
                    day = date_match.group(3).zfill(2)
                else:
                    year = ""
                    month = ""
                    day = ""
                
                # 근저당권자 찾기 (순위 블록에서 직접 추출)
                # rank_block은 이미 다음 순위 전까지만 포함하므로, "근저당권자" 뒤의 텍스트 추출
                # 패턴: "근저당권자 주식회사XXX" (줄바꿈이나 숫자로 시작하는 줄 전까지)
                creditor_match = re.search(
                    rf'근저당권자\s*[:：]?\s*({_CREDITOR_NAME_TOKEN}(?:[ \t]+{_CREDITOR_NAME_TOKEN})*)',
                    rank_block,
                )
                if creditor_match:
                    creditor = _normalize_creditor_name(creditor_match.group(1))
                else:
                    creditor = ""
                
                if not creditor:
                    # Fallback: 전체 텍스트에서 찾기
                    creditor = self._find_creditor_for_mortgage(rank)
                
                if not creditor or len(creditor) < 2:
                    continue  # 근저당권자 못 찾으면 해당 순위 제외
                
                # 채무자: 순위별 을구 본문을 1순위로 채택
                # 을구 추출 실패 시에만 기존 fallback(전체 본문/요약본)을 사용
                debtor = ""
                if eulgu_text:
                    # 을구에서 해당 순위의 블록 찾기
                    if sub_rank:
                        eulgu_rank_match = re.search(
                            rf'^{rank}\s+\({sub_rank}\)\s*근저당권설정', eulgu_text, re.MULTILINE
                        )
                        next_rank_pattern = r'^\d+(?:\s*-\s*\d+)?\s+(?:\(\d+\)\s*)?근저당권'
                    else:
                        eulgu_rank_match = re.search(rf'^{rank}\s+근저당권설정', eulgu_text, re.MULTILINE)
                        next_rank_pattern = rf'^{int(rank)+1}\s+근저당권설정|^{rank}\s*-\s*\d+\s*근저당권'
                    if eulgu_rank_match:
                        eulgu_start = eulgu_rank_match.start()
                        next_rank_match = re.search(next_rank_pattern, eulgu_text[eulgu_start+1:], re.MULTILINE)
                        if next_rank_match:
                            eulgu_end = eulgu_start + 1 + next_rank_match.start()
                        else:
                            eulgu_end = min(eulgu_start + 1000, len(eulgu_text))
                        eulgu_rank_block = eulgu_text[eulgu_start:eulgu_end]
                        debtor_pattern = r'채무자\s+(.+?)(?=\s*(?:근저당권자|채권최고액|목적|존속기간|전세금|$|\n\s*\d+\s+근저당권설정|\n\s*제\d+호))'
                        debtor_match = re.search(debtor_pattern, eulgu_rank_block, re.DOTALL)
                        if debtor_match:
                            debtor = debtor_match.group(1).strip().splitlines()[0]
                            debtor = re.sub(r'\s+', ' ', debtor)
                
                # 을구에서 실패하면 전체 본문 기반 fallback
                if not debtor:
                    debtor = self._find_debtor_for_mortgage(rank)
                
                # 그래도 실패하면 요약본 대상소유자 fallback
                if not debtor:
                    debtor = self._find_target_owner_in_section(summary_text, rank)
                if not debtor and sub_rank:
                    owner_match = re.search(
                        r'채권최고액\s*금?\s*[\d,]+\s*원[\s\n]*([가-힣]{2,4}(?:\s*등)?)(?=\s*\n|제\d+호|근저당권자|$)',
                        rank_block,
                    )
                    if owner_match:
                        debtor = re.sub(r'\s+', ' ', owner_match.group(1).strip())
                
                # 마지막으로 rank block 간단 패턴 시도
                if not debtor:
                    debtor_pattern = r'채무자\s+([가-힣a-zA-Z0-9]+)'
                    debtor_match = re.search(debtor_pattern, rank_block, re.DOTALL)
                    if debtor_match:
                        debtor = debtor_match.group(1).strip()
                
                # 설정일 처리
                if year and month and day:
                    설정일 = f"{year}.{month}.{day}"
                else:
                    설정일 = ""
                
                mortgage = MortgageInfo(
                    순위번호=rank,
                    근저당권자=creditor,
                    채무자=debtor,
                    채권최고액=f"금 {amount}원",
                    설정일=설정일
                )
                mortgages.append(mortgage)
                if sub_rank:
                    sub_ranks[id(mortgage)] = sub_rank
        
        # 방법 1-2: 전체 텍스트에서도 추출 시도 (요약 섹션이 없는 경우)
        # 단, 요약에 "기록사항 없음"이 있으면 근저당권이 모두 말소된 것이므로 추출 생략
        has_no_records = summary_match and "기록사항 없음" in summary_match.group(0)
        if not mortgages and not has_no_records:
            summary_pattern = r'(\d+)\s+근저당권설정\s+(\d{4})년(\d{1,2})월(\d{1,2})일[\s\S]*?채권최고액\s*금?\s*([\d,]+)\s*원'
            
            matches = re.finditer(summary_pattern, self.text)
            for match in matches:
                rank = match.group(1)
                year = match.group(2)
                month = match.group(3).zfill(2)
                day = match.group(4).zfill(2)
                amount = match.group(5)
                
                creditor = self._find_creditor_for_mortgage(rank)
                if not creditor:
                    continue  # 근저당권자 못 찾으면 해당 순위 제외
                debtor = self._find_debtor_for_mortgage(rank)
                
                mortgage = MortgageInfo(
                    순위번호=rank,
                    근저당권자=creditor,
                    채무자=debtor,
                    채권최고액=f"금 {amount}원",
                    설정일=f"{year}.{month}.{day}"
                )
                mortgages.append(mortgage)
        
        # 방법 2: 을구 본문에서 추출 (주요 등기사항 요약이 없는 경우)
        if not mortgages and not has_no_records:
            # 을구에서 근저당권설정 블록 찾기
            # 패턴: 순위번호 근저당권설정 날짜 날짜 채권최고액 금XXX원
            mortgage_block_pattern = r'(\d+)\s+(?:\(\d+\)\s*)?근저당권설정\s+(\d{4})년(\d{1,2})월(\d{1,2})일.*?채권최고액\s*금?\s*([\d,]+)\s*원.*?채무자\s+(\S+).*?근저당권자\s+(\S+)'
            
            matches = re.finditer(mortgage_block_pattern, self.text, re.DOTALL)
            for match in matches:
                rank = match.group(1)
                year = match.group(2)
                month = match.group(3).zfill(2)
                day = match.group(4).zfill(2)
                amount = match.group(5)
                debtor = match.group(6)
                creditor = match.group(7)
                
                mortgage = MortgageInfo(
                    순위번호=rank,
                    근저당권자=creditor,
                    채무자=debtor,
                    채권최고액=f"금 {amount}원",
                    설정일=f"{year}.{month}.{day}"
                )
                mortgages.append(mortgage)
        
        # 말소된 근저당권 제외
        # 별도등기(다른 토지) 문맥 제외: "1토지(을구 3번 근저당권 설정등기" 등은 현재 건물의 을구가 아님
        # → 【 을 구 】 섹션 + (근)저당권 요약에서만 검색하여 오매칭 방지
        eulgu_section_pattern = r'【\s*을\s*구\s*】[\s\S]*?(?=출력일시|$)'
        eulgu_section_match = re.search(eulgu_section_pattern, self.text, re.DOTALL | re.IGNORECASE)
        eulgu_for_cancel = eulgu_section_match.group(0) if eulgu_section_match else eulgu_text
        if not eulgu_for_cancel:
            eulgu_for_cancel = self.text
        summary_for_cancel = summary_match.group(0) if summary_match else ""
        cancel_search_text = (eulgu_for_cancel + "\n" + summary_for_cancel) if summary_for_cancel else eulgu_for_cancel

        active_mortgages = []
        for m in mortgages:
            # 해당 순위번호의 근저당권말소 여부 확인
            # PDF 텍스트 예시: 
            # - "1번근저당권설정등 2011년9월19일 2011년9월19일\n기말소 제60200호 해지"
            # - "1번근저당권설정, 2번근저당권설정등기말소"
            # - "1번근저당권설정등기말소"
            # - "1번근저당권설정\n등기말소"
            rank_num = m.순위번호
            # (?<!\d)로 앞자리 숫자 제외: "4번"이 "14번"에 오매칭되는 것 방지
            # (?<!을구\s): "1토지(을구 3번 근저당권 설정등기" 등 별도등기 문맥 제외 (다른 토지 참조)
            rank_boundary = r'(?<!\d)' if rank_num.isdigit() else ''
            exclude_other_land = r'(?<!을구\s)'  # "을구 3번" = 다른 토지의 을구 3번
            cancel_patterns = [
                # 기본 패턴들 (정확한 매칭)
                rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*근저당권\s*설정\s*등\s*기\s*말\s*소',  # "16번근저당권설정등기말소"
                rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*근저당권\s*설정\s*등.*?\n\s*기\s*말\s*소',  # 줄바꿈으로 분리된 경우
                rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*근저당권\s*설정\s*등\s*기.*?말\s*소',  # 설정등기 뒤 말소
                # 여러 순위가 함께 말소되는 경우: "1번근저당권설정, 2번근저당권설정등기말소"
                rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*근저당권\s*설정[,\s]*.*?등\s*기\s*말\s*소',
                # 순위번호가 나열된 후 말소: "1번, 2번근저당권설정등기말소"
                # .*? 대신 [,\s\d번]* 사용: 주소 "9번 30" 등과의 오매칭 방지
                rf'{exclude_other_land}{rank_boundary}{rank_num}번[,\s]*(?:[,\s]|\d+번)*근저당권\s*설정\s*등\s*기\s*말\s*소',
                # "16번근저당권말소" (설정 없이 직접 말소)
                rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*근저당권\s*말\s*소(?!\s*[가-힣a-zA-Z])',  # 말소 뒤에 다른 텍스트가 오지 않는 경우
            ]
            sub_rank = sub_ranks.get(id(m))
            if sub_rank:
                cancel_patterns.append(
                    rf'{exclude_other_land}{rank_boundary}{rank_num}번\s*\(\s*{sub_rank}\s*\)\s*근저당권\s*(?:설정\s*)?등?\s*기?\s*말\s*소'
                )

            is_cancelled = False
            for pattern in cancel_patterns:
                if re.search(pattern, cancel_search_text, re.DOTALL | re.IGNORECASE):
                    is_cancelled = True
                    break

            if not is_cancelled:
                active_mortgages.append(m)
        
        # 중복 제거 (순위번호와 채권최고액 기준)
        seen = set()
        unique = []
        for m in active_mortgages:
            key = (m.순위번호, sub_ranks.get(id(m), ""), m.채권최고액)
            if key not in seen:
                seen.add(key)
                unique.append(m)
        
        # 전세권 추출 및 통합 (500만원 초과만 포함, 500만원 이하는 표시 안 함)
        jeonse_list = self._extract_jeonse()
        for j in jeonse_list:
            amount_str = re.sub(r'[^\d]', '', j.채권최고액)
            try:
                amount = int(amount_str) if amount_str else 0
                if amount > 5_000_000:  # 500만원 초과 전세권만 표시
                    unique.append(j)
            except ValueError:
                pass
        
        # 순위번호로 정렬
        unique.sort(key=lambda x: int(x.순위번호) if x.순위번호.isdigit() else 999)
        
        return unique
    
    def _extract_jeonse(self) -> List[MortgageInfo]:
        """전세권 추출 (근저당권과 동일한 형식으로 반환)"""
        jeonse_list = []
        
        # 방법 1: 주요 등기사항 요약 섹션에서 전세권 추출
        summary_pattern = r'\(근\)저당권\s*및\s*전세권\s*등[\s\S]*?(?=\[\s*참\s*고|출력일시|$)'
        summary_match = re.search(summary_pattern, self.text, re.DOTALL | re.IGNORECASE)
        
        if summary_match:
            summary_section = summary_match.group(0)
            # 패턴: 순위번호 전세권설정 날짜 전세금 금XXX원 전세권자 XXX
            jeonse_pattern = r'(\d+)\s+전세권설정\s+(\d{4})년(\d{1,2})월(\d{1,2})일[\s\S]*?전세금\s*금?\s*([\d,]+)\s*원[\s\S]*?전세권자\s+(\S+)'
            
            matches = re.finditer(jeonse_pattern, summary_section)
            for match in matches:
                rank = match.group(1)
                year = match.group(2)
                month = match.group(3).zfill(2)
                day = match.group(4).zfill(2)
                amount = match.group(5)
                jeonse_holder = match.group(6).strip()
                
                # 대상소유자 찾기 (채무자 역할)
                debtor = self._find_jeonse_target_owner(summary_section, rank)
                
                jeonse = MortgageInfo(
                    순위번호=rank,
                    근저당권자=jeonse_holder,
                    채무자=debtor,
                    채권최고액=f"금 {amount}원",
                    설정일=f"{year}.{month}.{day}",
                    권리종류="전세권"
                )
                jeonse_list.append(jeonse)
        
        # 방법 2: 을구 본문에서 추출 (요약이 없는 경우)
        if not jeonse_list:
            jeonse_pattern = r'(\d+)\s+전세권설정\s+(\d{4})년(\d{1,2})월(\d{1,2})일.*?전세금\s*금?\s*([\d,]+)\s*원.*?전세권자\s+(\S+)'
            
            matches = re.finditer(jeonse_pattern, self.text, re.DOTALL)
            for match in matches:
                rank = match.group(1)
                year = match.group(2)
                month = match.group(3).zfill(2)
                day = match.group(4).zfill(2)
                amount = match.group(5)
                jeonse_holder = match.group(6).strip()
                
                # 대상소유자 추출 시도 (등기사항증명서에 명시된 경우)
                debtor = self._find_jeonse_debtor(rank)
                
                jeonse = MortgageInfo(
                    순위번호=rank,
                    근저당권자=jeonse_holder,
                    채무자=debtor,
                    채권최고액=f"금 {amount}원",
                    설정일=f"{year}.{month}.{day}",
                    권리종류="전세권"
                )
                jeonse_list.append(jeonse)
        
        # 말소된 전세권 제외
        active_jeonse = []
        for j in jeonse_list:
            # 말소 패턴 확인
            cancel_patterns = [
                rf'{j.순위번호}\s+전세권설정등기말소',
                rf'{j.순위번호}번\s*전세권.*?말소',
                rf'순위번호\s*{j.순위번호}[\s\S]{{0,100}}말소'
            ]
            
            is_cancelled = False
            for pattern in cancel_patterns:
                if re.search(pattern, self.text, re.DOTALL | re.IGNORECASE):
                    is_cancelled = True
                    break
            
            if not is_cancelled:
                active_jeonse.append(j)
        
        return active_jeonse
    
    def _find_jeonse_target_owner(self, section_text: str, rank: str) -> str:
        """요약 섹션에서 전세권의 대상소유자 찾기"""
        pattern = rf'{rank}\s+전세권설정[\s\S]*?전세금\s*금?\s*[\d,]+\s*원[\s\n]*([가-힣]{{2,4}}(?:\s*등)?)(?=\s*\n|제\d+호|전세권자|$)'
        match = re.search(pattern, section_text, re.DOTALL)
        if match:
            name = match.group(1).strip()
            name = re.sub(r'\s+', ' ', name)
            if name and len(name) >= 2:
                return name
        return ""
    
    def _find_jeonse_debtor(self, rank: str) -> str:
        """을구 본문에서 전세권의 대상소유자(임대인) 찾기"""
        # 전세권은 대상소유자 명시가 없는 경우가 많음
        pattern = rf'{rank}\s+전세권설정[\s\S]*?대상소유자\s+([가-힣a-zA-Z0-9\s]+?)(?=\n|$|전세권자|\d+\s+전세권)'
        match = re.search(pattern, self.text, re.DOTALL)
        if match:
            debtor = match.group(1).strip()
            debtor = re.sub(r'\s+', '', debtor)
            if debtor:
                return debtor
        return ""
    
    def _find_target_owner_in_section(self, section_text: str, rank: str) -> str:
        """요약 섹션에서 해당 순위의 대상소유자(채무자 표시용) 찾기"""
        # "N 근저당권설정 ... 채권최고액 금 X원" 뒤 "주수현 등" / "김지은" (줄바꿈 가능)
        pattern = rf'{rank}\s+근저당권설정[\s\S]*?채권최고액\s*금?\s*[\d,]+\s*원[\s\n]*([가-힣]{{2,4}}(?:\s*등)?)(?=\s*\n|제\d+호|근저당권자|$)'
        match = re.search(pattern, section_text, re.DOTALL)
        if match:
            name = match.group(1).strip()
            name = re.sub(r'\s+', ' ', name)
            if name and len(name) >= 2:
                return name
        return ""
    
    def _find_creditor_in_section(self, section_text: str, rank: str) -> str:
        """특정 섹션 내에서 순위번호의 근저당권자 찾기"""
        # 패턴: "N 근저당권설정 ... 근저당권자 XXX" (다음 순위 또는 [ 참 고 전까지)
        # 더 포괄적인 패턴: rank부터 근저당권자까지, 다음 rank나 [ 참 전까지
        pattern = rf'{rank}\s+근저당권설정[\s\S]*?근저당권자\s+({_CREDITOR_NAME_TOKEN})(?=\s|$|\d{{6}}|\[\s*참)'
        match = re.search(pattern, section_text, re.DOTALL)
        if match:
            creditor = _normalize_creditor_name(match.group(1))
            if creditor:
                return creditor
        return ""
    
    def _find_debtor_in_section(self, section_text: str, rank: str) -> str:
        """특정 섹션 내에서 순위번호의 채무자 찾기"""
        # 패턴: "1 근저당권설정 ... 채무자 주수현"
        pattern = rf'{rank}\s+근저당권설정[\s\S]*?채무자\s+([가-힣a-zA-Z0-9\s]+?)(?=\n|$|근저당권자|다음|\d+\s+근저당권)'
        match = re.search(pattern, section_text, re.DOTALL)
        if match:
            debtor = match.group(1).strip()
            debtor = re.sub(r'\s+', '', debtor)
            if debtor:
                return debtor
        return ""
    
    def _find_creditor_for_mortgage(self, rank: str) -> str:
        """특정 순위번호의 근저당권자 찾기 (전체 텍스트)"""
        # 을구 본문에서 찾기: "2 근저당권설정 ... 근저당권자 에이피엘대부"
        pattern = rf'{rank}\s+근저당권설정[\s\S]*?근저당권자\s+({_CREDITOR_NAME_TOKEN})(?=\s|$|\d{{6}}|채무자|대상소유자|\[)'
        match = re.search(pattern, self.text, re.DOTALL)
        if match:
            creditor = _normalize_creditor_name(match.group(1))
            if creditor:
                return creditor
        return ""
    
    def _find_debtor_for_mortgage(self, rank: str) -> str:
        """특정 순위번호의 근저당권 채무자 찾기"""
        # 주요 등기사항 요약에서 찾기
        pattern = rf'{rank}\s+근저당권설정[\s\S]*?채무자\s+([가-힣a-zA-Z0-9\s]+?)(?=\n|$|근저당권자|다음)'
        match = re.search(pattern, self.text, re.DOTALL)
        if match:
            debtor = match.group(1).strip()
            debtor = re.sub(r'\s+', '', debtor)
            if debtor:
                return debtor
        
        # 을구 본문에서 찾기
        pattern2 = rf'{rank}\s+근저당권설정[\s\S]*?채무자\s+([가-힣a-zA-Z0-9\s]+?)(?=\n|$|근저당권자|다음)'
        match2 = re.search(pattern2, self.text, re.DOTALL)
        if match2:
            debtor = match2.group(1).strip()
            debtor = re.sub(r'\s+', '', debtor)
            if debtor:
                return debtor
        
        return ""
    
    # ------------------------------------------------------------------
    # 갑구 제한사항 (압류·가압류·가등기·임의경매·강제경매 개시결정)
    # 요약본 "2. 소유지분을 제외한 소유권에 관한 사항 ( 갑구 )"는
    # 말소되지 않은 항목만 있으므로 이 섹션을 1순위로 읽는다.
    # 요약본이 없는 PDF만 갑구 본문에서 읽고 말소분을 제외한다.
    # ------------------------------------------------------------------

    _GAPGU_HOLDER_LABEL_RE = re.compile(r'(채권자|권리자|신청인|가등기권자)[ \t]*([^\n]*)')
    _GAPGU_DATE_RE = re.compile(r'(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일')

    @staticmethod
    def _classify_gapgu_purpose(purpose_compact: str) -> str:
        """등기목적 문구 → 종류. 표 칸에서 잘린 '소유권이전청구권가등'도 가등기로 본다."""
        if '경매개시' in purpose_compact or '경매개시' in purpose_compact.replace('결정', ''):
            return '임의경매' if '임의' in purpose_compact else '강제경매'
        if '가압류' in purpose_compact:
            return '가압류'
        if '압류' in purpose_compact:
            return '압류'
        if '가등' in purpose_compact:
            return '가등기'
        # 가처분 등 그 외 갑구 사항은 특이사항 대상 아님
        return ''

    @staticmethod
    def _normalize_right_holder(raw: str) -> str:
        """권리자·채권자 이름. 국세 압류의 '권리자 국'은 '국세'로 표기."""
        name = re.split(r"[\n\r]", raw or "")[0]
        name = re.split(r"\d{6}-[\d*]+", name)[0]
        name = re.sub(r"\s+", "", name).strip(" ,·.&-")
        if not name or name.isdigit():
            return ""
        if name == '국':
            return '국세'
        return name

    def _summary_owner_names(self) -> set:
        """요약본 소유지분현황의 소유자·공유자 이름. 채권자 줄바꿈 시 대상소유자와 구분."""
        names = set()
        for match in re.finditer(r'([가-힣]{2,10})\s*\(\s*(?:소유자|공유자)\s*\)', self.text):
            names.add(match.group(1))
        return names

    def _get_ownership_restriction_section(self) -> str:
        """요약본 '소유지분을 제외한 소유권에 관한 사항(갑구)'. 없으면 빈 문자열."""
        chunks = []
        for page_text in self.pages_text:
            compact = re.sub(r'\s+', '', page_text)
            if '소유지분을제외한' in compact or '주요등기사항요약' in compact:
                chunks.append(page_text)
        if not chunks:
            return ""
        summary_text = "\n".join(chunks)
        match = re.search(
            r'소유지분을\s*제외한\s*소유권에\s*관한\s*사항[\s\S]*?(?=\(근\)\s*저당권|\[\s*참\s*고|출력일시|$)',
            summary_text,
        )
        return match.group(0) if match else ""

    def _has_summary_section(self) -> bool:
        return any(
            re.search(r'주요\s*등기사항\s*요약', page_text) for page_text in self.pages_text
        )

    def _get_gapgu_body_section(self) -> str:
        """본문 【 갑 구 】 ~ 【 을 구 】 (요약본 없을 때 폴백용)."""
        match = re.search(
            r'【\s*갑\s*구\s*】[\s\S]*?(?=【\s*을\s*구\s*】|주요\s*등기사항\s*요약|$)',
            self.text,
        )
        return match.group(0) if match else ""

    def _holder_from_gapgu_block(self, block: str, owner_names: set) -> str:
        """
        권리자/채권자/가등기권자 이름.
        요약본은 칸이 어긋나 '날짜채권자' 다음 줄에 대상소유자가 오고,
        실제 이름은 그 아래 줄로 나뉘는 경우가 있다.
        """
        label = self._GAPGU_HOLDER_LABEL_RE.search(block)
        if not label:
            return ""
        same_line = self._normalize_right_holder(label.group(2))
        if same_line:
            return same_line

        parts = []
        for line in block[label.end():].splitlines():
            compact = re.sub(r'\s+', '', line.strip())
            if not compact:
                continue
            if re.fullmatch(r'\d+(?:-\d+)?\.?', compact):
                break
            if compact.startswith('(근)저당권') or '참고사항' in compact:
                break
            if re.fullmatch(r'제\d+호', compact) or re.fullmatch(r'\(전\d+\)', compact):
                continue
            if self._GAPGU_DATE_RE.fullmatch(compact):
                continue
            if re.fullmatch(r'\d{6}-[\d*]+', compact):
                continue
            if compact in owner_names:
                continue
            parts.append(compact)

        if not parts:
            return ""
        name = parts[0]
        for extra in parts[1:]:
            # '유한회' + '사' 처럼 표 칸에서 잘린 끝부분만 이어 붙인다.
            if len(extra) <= 4:
                name += extra
                continue
            break
        return self._normalize_right_holder(name)

    def _parse_gapgu_blocks(self, text: str, owner_names: set) -> List[dict]:
        """
        갑구 텍스트를 순위번호 단위로 잘라 {rank, kind, holder, date} 목록으로.
        순위번호 줄은 들여쓰기 없이 숫자만 있는 줄(주소 속 '609' 같은 들여쓴 숫자는 제외).
        """
        lines = text.split('\n')
        rank_idx = [
            i for i, line in enumerate(lines)
            if re.fullmatch(r'\d+(?:-\d+)?', line.rstrip())
        ]
        results = []
        for n, i in enumerate(rank_idx):
            rank = lines[i].strip()
            end = rank_idx[n + 1] if n + 1 < len(rank_idx) else len(lines)
            block_lines = lines[i + 1:end]
            block = "\n".join(block_lines)

            # 등기목적: 첫 날짜 전까지의 문구
            date_match = self._GAPGU_DATE_RE.search(block)
            if not date_match:
                continue
            purpose_compact = re.sub(r'\s+', '', block[:date_match.start()])
            kind = self._classify_gapgu_purpose(purpose_compact)
            if not kind:
                continue
            # '4번압류등기말소' 같은 말소·변경 항목은 제한사항이 아님
            if '말소' in purpose_compact or '변경' in purpose_compact or '경정' in purpose_compact:
                continue

            results.append({
                'rank': rank,
                'kind': kind,
                'holder': self._holder_from_gapgu_block(block, owner_names),
                'date': (
                    f"{date_match.group(1)}."
                    f"{date_match.group(2).zfill(2)}."
                    f"{date_match.group(3).zfill(2)}"
                ),
            })
        return results

    def _is_gapgu_entry_cancelled(self, rank: str, kind: str, body: str) -> bool:
        """본문 폴백: 'N번압류등기말소', 'N번임의경매개시결정등기말소' 등이 뒤에 있으면 말소."""
        keyword = {
            '압류': r'압\s*류',
            '가압류': r'가\s*압\s*류',
            '가등기': r'가\s*등\s*기',
            '임의경매': r'임의\s*경매\s*개시\s*결\s*정',
            '강제경매': r'강제\s*경매\s*개시\s*결\s*정',
        }[kind]
        pattern = rf'{re.escape(rank)}\s*번\s*{keyword}[\s\S]{{0,40}}?말\s*소'
        return re.search(pattern, body) is not None

    def _gapgu_entries(self) -> List[dict]:
        """유효한(말소되지 않은) 갑구 제한사항. 요약본 우선, 없으면 본문 폴백."""
        if hasattr(self, '_gapgu_cache'):
            return self._gapgu_cache
        owner_names = self._summary_owner_names()
        entries: List[dict] = []
        if self._has_summary_section():
            section = self._get_ownership_restriction_section()
            if section:
                entries = self._parse_gapgu_blocks(section, owner_names)
        else:
            body = self._get_gapgu_body_section()
            if body:
                for entry in self._parse_gapgu_blocks(body, owner_names):
                    if self._is_gapgu_entry_cancelled(entry['rank'], entry['kind'], body):
                        continue
                    entries.append(entry)

        seen = set()
        unique = []
        for entry in entries:
            key = (entry['kind'], entry['holder'], entry['date'])
            if key in seen:
                continue
            seen.add(key)
            unique.append(entry)
        self._gapgu_cache = unique
        return unique

    def _extract_seizures(self) -> List[SeizureInfo]:
        """압류/가압류 (유효분만)"""
        return [
            SeizureInfo(종류=e['kind'], 권리자=e['holder'], 접수일=e['date'])
            for e in self._gapgu_entries()
            if e['kind'] in ('압류', '가압류')
        ]

    def _extract_auctions(self) -> List[AuctionInfo]:
        """임의경매·강제경매 개시결정 (유효분만)"""
        return [
            AuctionInfo(종류=e['kind'], 채권자=e['holder'], 접수일=e['date'])
            for e in self._gapgu_entries()
            if e['kind'] in ('임의경매', '강제경매')
        ]

    def _extract_provisional_registrations(self) -> List[ProvisionalRegistrationInfo]:
        """가등기 (유효분만). 종류 구분 없이 '가등기'로 통일."""
        return [
            ProvisionalRegistrationInfo(종류=e['kind'], 권리자=e['holder'], 접수일=e['date'])
            for e in self._gapgu_entries()
            if e['kind'] == '가등기'
        ]
    
    def _extract_special_conditions(self) -> str:
        """환매특약/전매제한 정보 추출 (요약본 기준 - 말소된 사항 제외, 유효한 사항만)"""
        special_conditions = []
        
        # 요약본에서 환매특약/전매제한 확인
        summary_pattern = r'주요\s*등기사항\s*요약[\s\S]*?(?=\[\s*참\s*고|출력일시|$)'
        summary_match = re.search(summary_pattern, self.text, re.DOTALL | re.IGNORECASE)
        if summary_match:
            summary_text = summary_match.group(0)
            # 환매특약 (줄바꿈 허용: "환매특\n약")
            if re.search(r'환매\s*특\s*약', summary_text, re.DOTALL):
                special_conditions.append("환매특약")
            # 전매제한
            if re.search(r'전매\s*제한|전매제한', summary_text):
                special_conditions.append("전매제한")
        else:
            # 요약본이 없으면 전체 텍스트에서 환매특약 확인 (폴백)
            if re.search(r'환매\s*특\s*약', self.text, re.DOTALL):
                special_conditions.append("환매특약")
        
        # 금지사항 (소유권 제한) - 줄바꿈 허용
        # 단, 신탁등기가 말소된 경우 또는 소유권 이전이 있으면 제외 (소유권 제한이 해소된 경우)
        if re.search(r'금지\s*사항.*?소유권.*?제한', self.text, re.DOTALL):
            # 신탁등기 말소 여부 확인 (갑구에서 확인)
            trust_cancelled = re.search(
                r'신탁\s*등\s*기\s*말\s*소|신탁\s*등기\s*의?\s*말소',
                self.text, re.DOTALL | re.IGNORECASE
            )
            # 소유권 이전이 있으면 해소된 것으로 봄 (신탁등기 말소 후 소유권 이전이 있는 경우가 많음)
            ownership_transfer_exists = re.search(r'소유권\s*이전', self.text, re.DOTALL)
            # 신탁등기 말소 또는 소유권 이전이 있으면 소유권 제한으로 표시하지 않음
            if not trust_cancelled and not ownership_transfer_exists:
                special_conditions.append("소유권제한")
        
        return ", ".join(special_conditions) if special_conditions else ""
    
    def _extract_separate_registry(self) -> bool:
        """별도등기 추출 (말소되지 않은 경우만 True)"""
        # 별도등기/별지등기 패턴 (줄바꿈 허용)
        separate_patterns = [
            r'별\s*도\s*등\s*기',
            r'별\s*지\s*등\s*기',
            r'별\s*지',
        ]
        
        has_separate = False
        for pattern in separate_patterns:
            if re.search(pattern, self.text, re.DOTALL):
                has_separate = True
                break
        
        if not has_separate:
            return False
        
        # 말소 패턴 확인
        cancel_patterns = [
            r'별\s*도\s*등\s*기\s*말\s*소',
            r'별\s*지\s*등\s*기\s*말\s*소',
            r'별\s*지\s*말\s*소',
            r'별\s*도\s*등\s*기\s*등\s*기\s*말\s*소',
            r'별\s*지\s*등\s*기\s*등\s*기\s*말\s*소',
        ]
        
        is_cancelled = False
        for pattern in cancel_patterns:
            if re.search(pattern, self.text, re.DOTALL):
                is_cancelled = True
                break
        
        # 별도등기가 있고 말소되지 않았으면 True
        return has_separate and not is_cancelled

    def _extract_no_land_registry(self) -> bool:
        """
        전유부분에 대지권 표시가 없으면 대지권 미등기.
        아파트·주상복합·빌라·오피스텔 등 집합건물 공통.

        '대지권의 목적인 토지의 표시'는 1동 건물의 토지를 적은 항목이라
        대지권 미등기 건에도 있어 판정 기준이 되지 못한다. 전유부분 대지권은
        '( 대지권의 표시 )'와 대지권종류·대지권비율로 기재된다.
        """
        if not re.search(r'\[집합건물\]', self.text):
            return False
        if not re.search(r'전유부분의\s*건물', self.text):
            return False
        return not _LAND_RIGHT_DISPLAY_RE.search(self.text)


# 긴 표기를 먼저 둬야 '연립/다세대'가 '연립'으로 잘리지 않는다
_NO_LAND_REGISTRY_PROPERTY_TYPES = (
    "주상복합", "아파트", "오피스텔", "연립/다세대", "다세대", "연립", "빌라",
)


def format_owner_identity(owner: OwnerInfo) -> str:
    """성명 줄 표기. 예: 김태영 831207-1 / 만 42세. 성별코드가 없으면 대시를 생략한다."""
    resident = owner.주민번호 or ""
    match = re.match(r"(\d{6})", resident)
    yymmdd = match.group(1) if match else ""
    gender = (getattr(owner, "성별코드", "") or "").strip()
    id_part = f"{yymmdd}-{gender}" if yymmdd and gender else yymmdd
    age = _man_age_from_birth(owner.생년월일)
    if id_part and age is not None:
        return f"{owner.성명} {id_part} / 만 {age}세"
    if id_part:
        return f"{owner.성명} {id_part}"
    if age is not None:
        return f"{owner.성명} ({age})"
    return owner.성명


def _man_age_from_birth(birth: str):
    """YYYY.MM.DD 기준 한국 날짜의 만 나이."""
    parts = (birth or "").split(".")
    if len(parts) < 3 or not all(part.isdigit() for part in parts[:3]):
        return None
    try:
        from datetime import datetime, timedelta, timezone
        birth_date = datetime(int(parts[0]), int(parts[1]), int(parts[2])).date()
        today = datetime.now(timezone(timedelta(hours=9))).date()
    except (TypeError, ValueError):
        return None
    age = today.year - birth_date.year
    if (today.month, today.day) < (birth_date.month, birth_date.day):
        age -= 1
    return age


def format_ownership_share_note(owners: List[OwnerInfo]) -> str:
    """특이사항에 넣을 지분 문구. 단독 1인이면 빈 문자열."""
    if not owners:
        return ""
    fractional = [
        o for o in owners
        if o.지분 and o.지분 not in ("단독소유", "1/1")
    ]
    if len(owners) < 2 and not fractional:
        return ""
    parts = []
    for owner in owners:
        share = owner.지분 if owner.지분 and owner.지분 != "단독소유" else "1/1"
        parts.append(f"{owner.성명} {share}")
    return "지분 " + ", ".join(parts)


def apply_no_land_registry_property_type(property_type: str, no_land_registry: bool) -> str:
    """집합건물 대지권 미등기 시 구분 표기 (예: 아파트(대지권미등기))"""
    if not no_land_registry or "대지권미등기" in (property_type or ""):
        return property_type or ""
    if not property_type:
        return "아파트(대지권미등기)"
    for label in _NO_LAND_REGISTRY_PROPERTY_TYPES:
        if label in property_type:
            return f"{label}(대지권미등기)"
    return property_type


def should_note_no_land_registry(property_type: str, no_land_registry: bool) -> bool:
    """집합건물 유형(아파트·주상복합·빌라·오피스텔)에 특이사항 '대지권미등기' 반영"""
    if not no_land_registry:
        return False
    if not property_type:
        return True
    return any(k in property_type for k in _NO_LAND_REGISTRY_PROPERTY_TYPES)


def analyze_pdf(pdf_path: str) -> RegistryDocument:
    """PDF 파일 분석 (메인 함수)"""
    parser = RegistryParser()
    return parser.parse(pdf_path)


def analyze_all_pdfs_in_folder(folder_path: str) -> Dict[str, RegistryDocument]:
    """폴더 내 모든 PDF 분석"""
    results = {}
    
    if not os.path.exists(folder_path):
        logger.error(f"폴더를 찾을 수 없음: {folder_path}")
        return results
    
    pdf_files = [f for f in os.listdir(folder_path) if f.lower().endswith('.pdf')]
    
    for pdf_file in pdf_files:
        pdf_path = os.path.join(folder_path, pdf_file)
        logger.info(f"분석 중: {pdf_file}")
        try:
            doc = analyze_pdf(pdf_path)
            results[pdf_file] = doc
            logger.info(f"파싱 결과:\n{doc.summary()}")
        except Exception as e:
            logger.error(f"에러: {e}", exc_info=True)
    
    return results


# 테스트 실행
if __name__ == "__main__":
    base_dir = os.path.dirname(os.path.abspath(__file__))
    # parsers 폴더에서 상위 폴더로 이동
    project_dir = os.path.dirname(base_dir)
    pdf_dir = os.path.join(project_dir, "pdf_Parsing_example")
    output_file = os.path.join(project_dir, "pdf_analysis_result.txt")
    
    # 결과를 파일로 저장
    with open(output_file, 'w', encoding='utf-8') as f:
        f.write("=" * 60 + "\n")
        f.write("등기부등본 PDF 파싱 테스트\n")
        f.write("=" * 60 + "\n")
        
        if not os.path.exists(pdf_dir):
            f.write(f"폴더를 찾을 수 없음: {pdf_dir}\n")
        else:
            pdf_files = [file for file in os.listdir(pdf_dir) if file.lower().endswith('.pdf')]
            f.write(f"발견된 PDF 파일: {len(pdf_files)}개\n\n")
            
            for pdf_file in pdf_files:
                pdf_path = os.path.join(pdf_dir, pdf_file)
                f.write(f"\n분석 중: {pdf_file}\n")
                try:
                    doc = analyze_pdf(pdf_path)
                    f.write(doc.summary() + "\n")
                except Exception as e:
                    f.write(f"  에러: {e}\n")
    
    logger.info(f"분석 결과가 저장되었습니다: {output_file}")
