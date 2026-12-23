# -*- coding: utf-8 -*-
"""등기부 PDF 1차 정리문. 텔레그램 PDF 방과 같은 포맷을 만든다."""
import logging
import sys

from utils.mortgage_calculator import (
    calculate_principal,
    extract_manual_ratios,
    extract_manual_principals,
)
from utils.validators import (
    extract_bank_appraisal_price_from_special_notes,
    extract_kb_ai_price_from_special_notes,
    extract_kb_ai_lower_bound_from_special_notes,
    extract_housematch_price_from_special_notes,
    extract_realestatetech_price_from_special_notes,
    extract_korea_realestate_price_from_special_notes,
)

logger = logging.getLogger(__name__)

def parse_complex_amount(text):
    """복합 금액 파싱 (억+천만/만원 조합, 원 단위 등)
    
    예시:
    - "1억5천만원" → 15000 (만원 단위)
    - "1억2620만" → 12620 (만원 단위)
    - "10억300만원" → 100300 (만원 단위)
    - "510,000,000원" → 51000 (만원 단위, 원을 만원으로 변환)
    - "60750" → 60750 (만원 단위로 가정)
    """
    import re
    
    if not text:
        return None
    
    # 쉼표 제거
    text_clean = text.replace(',', '').replace('，', '')
    
    total_man = 0  # 만원 단위 합계
    
    # 공백 제거한 버전도 함께 확인
    text_no_space = text_clean.replace(' ', '').replace('　', '')
    
    # 패턴 1: "1억5천만원" / "1억 5천만" / "3억4천" (억 + 천만, '만' 생략 가능)
    pattern1 = r'(\d+)\s*억\s*(\d+)\s*천(?:\s*만)?\s*원?'
    match1 = re.search(pattern1, text_clean)
    if not match1:
        # 공백 없는 버전 시도
        pattern1_no_space = r'(\d+)억(\d+)천(?:만)?원?'
        match1 = re.search(pattern1_no_space, text_no_space)
    if match1:
        eok = int(match1.group(1))  # 억 단위
        cheon_man = int(match1.group(2))  # 천만 단위
        total_man = eok * 10000 + cheon_man * 1000
        return total_man
    
    # 패턴 2: "1억2620만" 또는 "1억 2620만원" (억 + 만)
    pattern2 = r'(\d+)\s*억\s*(\d+)\s*만\s*원?'
    match2 = re.search(pattern2, text_clean)
    if not match2:
        # 공백 없는 버전 시도
        pattern2_no_space = r'(\d+)억(\d+)만원?'
        match2 = re.search(pattern2_no_space, text_no_space)
    if match2:
        eok = int(match2.group(1))  # 억 단위
        man = int(match2.group(2))  # 만 단위
        total_man = eok * 10000 + man
        return total_man
    
    # 패턴 3: "1억5000원" (억 + 원, 원을 만원으로 변환)
    pattern3 = r'(\d+)\s*억\s*(\d+)\s*원'
    match3 = re.search(pattern3, text_clean)
    if match3:
        eok = int(match3.group(1))  # 억 단위
        won = int(match3.group(2))  # 원 단위
        total_man = eok * 10000 + won // 10000
        return total_man
    
    # 패턴 4: "20억" (억만)
    pattern4 = r'(\d+)\s*억\s*원?'
    match4 = re.search(pattern4, text_clean)
    if match4:
        eok = int(match4.group(1))
        total_man = eok * 10000
        return total_man
    
    # 패턴 5: "5천만원" 또는 "5천만" (천만만)
    pattern5 = r'(\d+)\s*천\s*만\s*원?'
    match5 = re.search(pattern5, text_clean)
    if match5:
        cheon_man = int(match5.group(1))
        total_man = cheon_man * 1000
        return total_man
    
    # 패턴 6: "7000만원" 또는 "7000만" (만만)
    pattern6 = r'(\d+)\s*만\s*원?'
    match6 = re.search(pattern6, text_clean)
    if match6:
        man = int(match6.group(1))
        total_man = man
        return total_man
    
    # 패턴 7: "510,000,000원" 또는 "510000000원" (원 단위를 만원으로 변환)
    pattern7 = r'(\d+)\s*원'
    match7 = re.search(pattern7, text_clean)
    if match7:
        won = int(match7.group(1))
        total_man = won // 10000
        return total_man
    
    # 패턴 8: 숫자만 있는 경우 (만원 단위로 가정, 예: "60750")
    pattern8 = r'^(\d+)$'
    match8 = re.search(pattern8, text_clean)
    if match8:
        num = int(match8.group(1))
        # 10000 이상이면 만원 단위로 가정, 아니면 그대로
        if num >= 10000:
            total_man = num
            return total_man
        else:
            # 작은 숫자는 만원 단위로 해석 (예: 60750 → 60750만원)
            total_man = num
            return total_man
    
    return None

def parse_caption_info(caption):
    """캡션에서 고객 정보 추출"""
    import re
    info = {
        'job': '',           # 직업 (사업자, 직장인 등)
        'credit_score': '',  # 신용점수 또는 신용등급
        'residence': '',     # 거주여부
        'households': '',    # 세대수
        'property_type': '', # 구분 (아파트, 빌라 등)
        'kb_price': '',      # KB시세 일반
        'kb_price_low': '',  # KB시세 하한
        'special_notes': [], # 특이사항 (리스트로 변경)
        'request': '',       # 요청사항
        'borrower_name': '', # 차주 이름
        'collateral_provider': '', # 담보제공자 이름
        'name_display': '',  # 최종 표시할 이름 형식
        'area': '',          # 면적 (캡션에서 입력한 경우)
        'total_floor': '',   # 총층수 (캡션에서 입력한 경우)
        'trust_amount': '',  # 신탁 금액 (만원 단위 문자열)
        'tenant': None,      # 세입자 정보 {deposit_man, monthly_rent_man, display_name} 또는 None
    }
    
    if not caption:
        return info
    
    # 차주/담보제공자 구분 추출
    # 형식: "윤행자(차주),최효석" 또는 "윤행자(차), 최효석(담)" 등
    borrower_match = re.search(r'([가-힣]+)\s*\(\s*(?:차주?|차)\s*\)', caption)
    if borrower_match:
        info['borrower_name'] = borrower_match.group(1)
    
    collateral_match = re.search(r'([가-힣]+)\s*\(\s*(?:담보?|담)\s*\)', caption)
    if collateral_match:
        info['collateral_provider'] = collateral_match.group(1)
    
    # 차주만 있고 담보제공자가 명시 안된 경우: "윤행자(차주),최효석" 형태
    if info['borrower_name'] and not info['collateral_provider']:
        # 차주 다음에 오는 이름을 담보제공자로 인식
        after_borrower = re.search(r'\(\s*(?:차주?|차)\s*\)\s*[,/\s]+\s*([가-힣]+)', caption)
        if after_borrower:
            info['collateral_provider'] = after_borrower.group(1)
    
    # 직업 추출 (사업자, 직장인, 프리랜서, 무직 등)
    # 가라사업자 보유 체크 (직장인 + 사업자 보유 조건)
    has_gara_business = re.search(r'가라\s*사업자', caption)
    
    # 먼저 기본 직업 추출
    job_patterns = [
        (r'직장인', '직장인'),
        (r'사업자', '사업자'),
        (r'프리랜서', '프리랜서'),
        (r'무직', '무직'),
        (r'자영업', '자영업'),
        (r'공무원', '공무원'),
        (r'전문직', '전문직'),
    ]
    for pattern, job_name in job_patterns:
        # "가라사업자"는 직업 "사업자"로 인식하지 않도록 예외 처리
        if pattern == r'사업자' and has_gara_business:
            continue
        if re.search(pattern, caption):
            info['job'] = job_name
            break
    
    # 가라사업자 보유인 경우 특이사항에 추가
    if has_gara_business:
        info['special_notes'].append('사업자 보유(즉발보유, 부가세 누락신고 조건)')
    
    # 신용등급 추출 (4등급, 5등급 등)
    grade_match = re.search(r'(\d{1,2})\s*등급', caption)
    if grade_match:
        grade = int(grade_match.group(1))
        if 1 <= grade <= 10:
            info['credit_score'] = f"{grade}등급"
    
    # 신용점수 추출 (신용점수 850, 신용 850, 850점 등) - 등급이 없는 경우만
    if not info['credit_score']:
        credit_patterns = [
            r'신용\s*[점수]*\s*[:：]?\s*(\d{3})',
            r'신용\s*(\d{3})',
            r'(\d{3})\s*점',
        ]
        for pattern in credit_patterns:
            match = re.search(pattern, caption)
            if match:
                score = int(match.group(1))
                if 300 <= score <= 1000:  # 유효한 신용점수 범위
                    info['credit_score'] = str(score)
                    break
    
    # 거주여부는 세입자 추출 이후에 확정 (세입자 없으면 기본 거주)
    
    # 세대수 추출 (세대수 700, 700세대, 271 / 5개동 등)
    households_match = (
        re.search(r'세대\s*[수]*\s*[:：]?\s*(\d+)\s*(?:/\s*(\d+)\s*개동)?', caption) or
        re.search(r'(\d+)\s*/\s*(\d+)\s*개동', caption)  # "271 / 5개동" 단독
    )
    if households_match:
        h = households_match.group(1)
        dong = households_match.group(2) if households_match.lastindex >= 2 else None
        info['households'] = f"{h}세대" + (f" / {dong}개동" if dong else "")
    else:
        for pattern in [r'(\d+)\s*세대', r'세대\s*[수]*\s*[:：]?\s*(\d+)']:
            match = re.search(pattern, caption)
            if match:
                info['households'] = match.group(1) + '세대'
                break
    
    # 구분 추출 (아파트, 빌라, 오피스텔 등)
    property_patterns = [
        (r'아파트', '아파트'),
        (r'빌라', '빌라'),
        (r'오피스텔', '오피스텔'),
        (r'다세대', '다세대'),
        (r'다가구', '다가구'),
        (r'단독주택', '단독주택'),
        (r'연립', '연립'),
    ]
    for pattern, prop_type in property_patterns:
        if re.search(pattern, caption):
            info['property_type'] = prop_type
            break
    
    # KB시세 추출 (우선순위: KB시세 > 부동산테크시세 > 하우스머치 중위시세)
    # 1. KB시세 추출
    kb_price_found = False
    
    # 패턴 1: "KB 시세 일반가 7억 6,500만", "KB 시세 24,400만원" (공백 유연)
    # KB 접두 필수 + (?!ai) 로 "KB AI시세"가 일반 KB시세로 오인되지 않게 함 (AI시세 끝의 '시세' 매칭 방지)
    kb_patterns = [
        r'kb\s*(?!ai)\s*시세\s*[\s\S]*?(?:일반\s*가?|일반가)\s*([\d,\s억천만원]+)',  # KB 시세 (줄바꿈) 일반가 7억 6,500만
        r'kb\s*(?!ai)\s*시세\s*(?:일반\s*가?|일반가)\s*([\d,\s억천만원]+)',  # 같은 줄
        r'kb\s*(?!ai)\s*시세\s*[:：]?\s*([\d,]+)\s*만원',  # "KB 시세 24,400만원" (공백 유연)
        r'kb\s*시세\s*[:：]\s*일반\s*([\d,\s억천만원]+)',  # KB시세 : 일반 87,500만원
        r'kb\s*(?!ai)\s*(?:시세|일반\s*가?)\s*[:：]?\s*([\d,\s억천만원]+)',  # 복합 단위 포함
        r'kb\s*(?!ai)\s*시세\s*[:：]?\s*([\d,]+)',  # "kb시세 60750" 또는 "KB 시세 24400"
    ]
    for pattern in kb_patterns:
        match = re.search(pattern, caption, re.IGNORECASE | re.DOTALL)
        if match:
            price_text = match.group(1).strip()
            price_man = parse_complex_amount(price_text)
            if price_man:
                info['kb_price'] = f"{price_man:,}"
                kb_price_found = True
                break
    
    # 2~4. 대체 시세는 모두 수집 (우선순위: 부동산테크 > 감정가·탁감가 > 하우스머치, KB AI시세는 별도 처리)
    # KB시세가 없으면 가장 우선인 대체 시세를 kb_price에 두고, 결과에는 수집한 대체 시세를 모두 표시
    alt_prices = {}
    
    # 부동산테크: "KBx 8400", "부동산테크 50,000만" 형식
    tech_patterns = [
        r'(?:부동산\s*테크|kb\s*x|kbx)\s*(?:시세)?\s*[:：/]?\s*([\d,\s억천만원]+)',
        r'(?:부동산\s*테크|kb\s*x|kbx)\s*(?:시세)?\s*[:：/]?\s*([\d,]+)',
    ]
    for pattern in tech_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            price_man = parse_complex_amount(match.group(1).strip())
            if price_man:
                alt_prices["부동산테크 시세"] = f"{price_man:,}"
                break
    
    # 하우스머치 중위시세: "하우스머치 40,000만", "하머중위 8400", "하우스머치 중위 8400" 형식
    hammer_patterns = [
        r'(?:하우스\s*머치|하머)\s*[:：/]?\s*([\d,\s억천만원]+)',  # 하우스머치 40,000만 (중위 없이)
        r'(?:하우스\s*머치\s*중위|하머\s*중위|하머중위)\s*[:：/]?\s*([\d,\s억천만원]+)',
        r'(?:하우스\s*머치\s*중위|하머\s*중위|하머중위)\s*[:：/]?\s*([\d,]+)',
        # "KBx / 하머중위 8400" 형식에서 하머중위 뒤의 숫자 추출
        r'(?:kb\s*x|kbx)\s*/\s*(?:하우스\s*머치\s*중위|하머\s*중위|하머중위)\s*([\d,\s억천만원]+)',
        r'(?:kb\s*x|kbx)\s*/\s*(?:하우스\s*머치\s*중위|하머\s*중위|하머중위)\s*([\d,]+)',
    ]
    for pattern in hammer_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            price_man = parse_complex_amount(match.group(1).strip())
            if price_man:
                alt_prices["하우스머치 시세"] = f"{price_man:,}"
                break
    
    # 감정가/탁감가: "은행감정가 8억", "감정가 80,000만원", "탁감가 82,000만", "탁감 80,000" 형식 처리
    appraisal_patterns = [
        r'(?:은행\s*감정가|감정가|탁감가|탁감)\s*[:：]?\s*([\d,\s억천만원]+)',  # "감정가 60,000만", "탁감가 82,000만" 등
        r'(?:은행\s*감정가|감정가|탁감가|탁감)\s*[:：]?\s*([\d,]+(?:\s*만원?)?)',  # "감정가 60,000만" 형식 명시적 처리
        r'(?:은행\s*감정가|감정가|탁감가|탁감)\s*[:：]?\s*([\d,]+)',  # 숫자만 있는 경우
    ]
    for pattern in appraisal_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            price_text = match.group(1).strip()
            price_man = parse_complex_amount(price_text)
            if price_man:
                alt_prices["감정가·탁감가"] = f"{price_man:,}"
                print(f"[WEBHOOK] parse_caption_info - 감정가/탁감가 추출: {price_text} -> {price_man}만원", file=sys.stderr, flush=True)
                logger.info(f"parse_caption_info - 감정가/탁감가 추출: {price_text} -> {price_man}만원")
                break
    
    info['alt_prices'] = [
        (label, alt_prices[label])
        for label in ("부동산테크 시세", "감정가·탁감가", "하우스머치 시세")
        if label in alt_prices
    ]
    if not kb_price_found and info['alt_prices']:
        info['price_type'], info['kb_price'] = info['alt_prices'][0]
        kb_price_found = True
    
    # KB시세 하한 추출 (복합 단위 지원, 줄바꿈 허용)
    kb_low_patterns = [
        r'kb\s*(?!ai)\s*시세\s*[\s\S]*?(?:하한\s*가?|하한가)\s*([\d,\s억천만원]+)',  # KB 시세 (줄바꿈) 하한가
        r'하위\s*평균\s*가\s*([\d,\s억천만원]+)',  # 하위평균가 7억 3,000만
        r'하위평균가\s*([\d,\s억천만원]+)',  # 하위평균가7억 3,000만 (공백 없음)
        r'kb시세\s*[:：]\s*하한\s*([\d,\s억천만원]+)',  # KB시세 : 하한 85,500만원
        r'(?:kb\s*)?하한\s*[가]?\s*[:：]?\s*([\d,\s억천만원]+)',  # KB하한 1억5천만원
        r'(?:kb\s*)?하한\s*[가]?\s*[:：]?\s*([\d,]+)',  # KB하한 6500
    ]
    for pattern in kb_low_patterns:
        match = re.search(pattern, caption, re.IGNORECASE | re.DOTALL)
        if match:
            price_text = match.group(1).strip()
            price_man = parse_complex_amount(price_text)
            if price_man:
                info['kb_price_low'] = f"{price_man:,}"
                break
    
    # 총층수 추출 (콜론·공백·띄어쓰기 유연)
    total_floor_patterns = [
        r'총\s*층\s*수\s*[:：\s]*(\d+)\s*층?',   # 총 층 수 : 20층
        r'총층수\s*[:：\s]*(\d+)\s*층?',        # 총층수 : 20층, 총층수: 20
        r'총\s*층수\s*[:：\s]*(\d+)\s*층?',    # 총 층수 20층
        r'(?:총\s*)?층수\s*[:：\s]*(\d+)\s*층?', # 층수 20층
    ]
    for pattern in total_floor_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            num = match.group(1).strip()
            if num.isdigit() and 1 <= int(num) <= 200:
                info['total_floor'] = f"{num}층"
                break
    
    # 면적 추출 (전용 83.89, 83.89㎡ 등). 등기부 면적이 있으면 그쪽을 우선한다.
    area_patterns = [
        r'전용\s*[:：]?\s*(\d+(?:\.\d+)?)',  # 전용 83.89
        r'(\d+(?:\.\d+)?)\s*㎡',             # 83.89㎡
        r'면적\s*[:：]?\s*(\d+(?:\.\d+)?)',  # 면적 83.89
    ]
    for pattern in area_patterns:
        match = re.search(pattern, caption)
        if match:
            info['area'] = f"{match.group(1)}㎡"
            break
    
    # 요청사항 추출
    requests = []
    
    # N순위 대환조건 (1순위 대환조건, 2순위 대환조건 등)
    rank_match = re.search(r'(\d)\s*순위\s*대환\s*조?건?', caption)
    if rank_match:
        requests.append(f"{rank_match.group(1)}순위 대환조건")
    
    # 금융사명 대환조건 (애큐온 대환, 카카오뱅크 대환조건 등)
    bank_patterns = [
        r'(애큐온|카카오뱅크|카카오|제주은행|신한|국민|우리|하나|기업|농협|SC|씨티|케이뱅크|토스|OK저축은행|페퍼|웰컴|SBI|JB우리|MG|BNK|키움)\s*(?:저축은행|은행|캐피탈)?\s*대환\s*조?건?',
    ]
    for pattern in bank_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            bank_name = match.group(1)
            if f"{bank_name} 대환조건" not in ' '.join(requests):
                requests.append(f"{bank_name} 대환조건")
    
    # 후순위 요청
    if re.search(r'후순위', caption):
        requests.append("후순위 추가대출")
    
    # 추가대출 요청
    if re.search(r'추가\s*대출', caption) and "후순위" not in caption:
        requests.append("추가대출")
    
    # 선순위 대환
    if re.search(r'선순위\s*대환', caption):
        requests.append("선순위 대환")
    
    # 전액 대환
    if re.search(r'전액\s*대환', caption):
        requests.append("전액 대환")
    
    info['request'] = ' / '.join(requests) if requests else ''
    
    # 신탁 금액 추출 (신탁금액, 신탁원금, 신탁대환, 신탁 뒤에 금액) - 복합 단위 지원
    trust_patterns = [
        r'신탁\s*금액\s*[:：]?\s*([\d,\s억천만원]+)',  # 신탁 금액 1억5천만원
        r'신탁\s*원금\s*[:：]?\s*([\d,\s억천만원]+)',  # 신탁원금 1억5천만원
        r'신탁\s*대환\s*[:：]?\s*([\d,\s억천만원]+)',  # 신탁대환 1억5천만원
        r'신탁\s*[:：]?\s*([\d,\s억천만원]+)',        # 신탁 1억5천만원, 신탁: 15000
    ]
    for pattern in trust_patterns:
        match = re.search(pattern, caption, re.IGNORECASE)
        if match:
            price_text = match.group(1).strip()
            price_man = parse_complex_amount(price_text)
            if price_man:
                info['trust_amount'] = f"{price_man:,}"
                break
    
    # 세입자 추출 (공통 유틸 사용)
    from utils.tenant_extractor import extract_tenant_info, has_tenant_occupancy
    tenant = extract_tenant_info(caption, parse_amount_fn=parse_complex_amount)
    if tenant:
        info['tenant'] = tenant

    # 거주여부: 세입자 관련 내용이 없으면 기본 거주.
    # 비거주 명시는 유지. '전세퇴거'의 전세만으로 비거주 처리하지 않음.
    if re.search(r'비거주', caption):
        info['residence'] = '비거주'
    elif tenant or has_tenant_occupancy(caption) or re.search(r'임대', caption):
        info['residence'] = '비거주'
    else:
        info['residence'] = '거주'
    
    # 특이사항 추출 (캡션에서 "특이사항" 키워드 뒤의 내용)
    # 패턴: "특이사항 : 내용" 또는 "특이사항: 내용" 또는 "특이사항 내용"
    # "특이사항 : 요청사항 : 내용" (한 줄에 붙은 경우) 방지: \n요청사항 또는 같은 줄 요청사항에서 중단
    special_notes_match = re.search(r'특이사항\s*[:：]?\s*(.+?)(?=\s*요청사항\s*[:：]|\n요청사항|\n\n|$)', caption, re.IGNORECASE | re.DOTALL)
    if special_notes_match:
        special_note_text = special_notes_match.group(1).strip()
        # 여러 줄일 수 있으므로 줄바꿈 제거하고 공백으로 대체
        special_note_text = re.sub(r'\s+', ' ', special_note_text).strip()
        if special_note_text:
            info['special_notes'].append(special_note_text)
    
    # 요청사항 추출 (캡션에서 "요청사항" 키워드 뒤의 내용) - 기존 로직 덮어쓰기
    # 패턴: "요청사항 : 내용" 또는 "요청사항: 내용" 또는 "요청사항 내용"
    request_match = re.search(r'요청사항\s*[:：]?\s*(.+?)(?=\n특이사항|\n\n|$)', caption, re.IGNORECASE | re.DOTALL)
    if request_match:
        request_text = request_match.group(1).strip()
        # 여러 줄일 수 있으므로 줄바꿈 제거하고 공백으로 대체
        request_text = re.sub(r'\s+', ' ', request_text).strip()
        if request_text:
            # 기존 requests에 추가하지 않고 덮어쓰기
            info['request'] = request_text
    
    return info

def extract_name_from_filename(file_name):
    """파일명에서 고객 이름 추출 (예: "최성운 260122.pdf" -> "최성운")"""
    import re
    if not file_name:
        return ""
    # 파일 확장자 제거
    name_without_ext = file_name.replace('.pdf', '').replace('.PDF', '')
    # 공백이나 숫자로 분리 (예: "최성운 260122" -> "최성운")
    match = re.match(r'^([가-힣A-Za-z]+)', name_without_ext)
    if match:
        return match.group(1).strip()
    return ""

def format_registry_result(result, caption, file_name, pdf_only=False, skip_trade=False):
    """등기부등본 분석 결과를 텔레그램 메시지 형식으로 포맷. pdf_only=True면 KB API·공공데이터·스크래핑 호출 없음.
    skip_trade=True면 실거래가 조회를 미루고 '실거래가 : 조회 중'만 넣는다."""
    import re
    
    # 캡션에서 추가 정보 추출
    caption_info = parse_caption_info(caption)
    
    lines = []
    
    # 소유자 정보 (이름, 나이)
    # 차주/담보제공자 구분이 있는 경우 처리
    borrower = caption_info.get('borrower_name', '')
    collateral_provider = caption_info.get('collateral_provider', '')
    
    # 수탁자 여부 확인 (신탁인 경우)
    is_trustee = result.수탁자여부 if hasattr(result, '수탁자여부') else False
    
    # 수탁자인 경우 파일명에서 고객 이름 추출
    if is_trustee:
        customer_name = extract_name_from_filename(file_name)
        if customer_name:
            # 수탁자인 경우 고객 이름을 성명으로 사용
            lines.append(f"성   명 : {customer_name}")
            lines.append(f"직   업 : {caption_info['job']}")
            lines.append(f"신용점수 : {caption_info['credit_score']}")
            lines.append(f"거주여부 : {caption_info['residence']}")
            lines.append(f"소유현황 : 신탁")
        else:
            # 파일명에서 이름을 못 찾은 경우
            if borrower:
                lines.append(f"성   명 : {borrower}")
            else:
                lines.append(f"성   명 : 확인불가")
            lines.append(f"직   업 : {caption_info['job']}")
            lines.append(f"신용점수 : {caption_info['credit_score']}")
            lines.append(f"거주여부 : {caption_info['residence']}")
            lines.append(f"소유현황 : 신탁")
    elif result.소유자목록:
        owners = result.소유자목록
        from parsers.registry_parser import format_owner_identity
        owner_labels = [format_owner_identity(owner) for owner in owners]
        
        # 차주/담보제공자 구분이 있는 경우. 등기 소유자는 한 사람당 한 줄.
        if borrower and collateral_provider:
            matched = next((owner for owner in owners if owner.성명 == collateral_provider), None)
            collateral_label = format_owner_identity(matched) if matched else collateral_provider
            name_lines = [f"{borrower}(차)", f"{collateral_label}(담)"]
        elif borrower:
            name_lines = [f"{borrower}(차)"] + [f"{label}(담)" for label in owner_labels]
        else:
            name_lines = owner_labels
        
        lines.append(f"성   명 : {name_lines[0]}")
        lines.extend(name_lines[1:])
        lines.append(f"직   업 : {caption_info['job']}")
        lines.append(f"신용점수 : {caption_info['credit_score']}")
        lines.append(f"거주여부 : {caption_info['residence']}")
        
        from parsers.registry_parser import format_ownership_share_note
        share_note = format_ownership_share_note(owners)
        if share_note:
            share = share_note.replace("지분 ", "", 1)
        elif len(owners) == 1:
            share = owners[0].지분 if owners[0].지분 else "단독소유"
        else:
            share = "공동소유"
        lines.append(f"소유현황 : {share}")
    else:
        # 등기부에서 소유자를 못 찾은 경우
        # 파일명에서 이름 추출 시도
        name_from_file = extract_name_from_filename(file_name)
        
        if borrower and collateral_provider:
            name_display = f"{borrower}(차), {collateral_provider}(담)"
        elif borrower:
            name_display = f"{borrower}(차)"
        elif name_from_file:
            # 파일명에서 추출한 이름 사용
            name_display = name_from_file
            print(f"[WEBHOOK] 파일명에서 이름 추출: {name_from_file}", file=sys.stderr, flush=True)
            logger.info(f"파일명에서 이름 추출: {name_from_file}")
        else:
            name_display = "확인불가"
        
        lines.append(f"성   명 : {name_display}")
        lines.append(f"직   업 : {caption_info['job']}")
        lines.append(f"신용점수 : {caption_info['credit_score']}")
        lines.append(f"거주여부 : {caption_info['residence']}")
        lines.append(f"소유현황 : ")

    ownership_transfer_date = (getattr(result, "소유권이전일", "") or "").strip()
    if ownership_transfer_date:
        lines.append(f"소유권이전일 : {ownership_transfer_date}")
    
    # 주소 (층수 포함)
    address = result.부동산_주소 or "확인불가"
    floor_info = result.층수정보 or ""
    
    # 총층수: 등기부 우선, 없을 때만 캡션
    total_floor = ""
    if floor_info:
        # "15층 중 2층 203호" 또는 "17층 1802호" 또는 "18층" 형태에서 파싱
        floor_match = re.search(r'(\d+)층\s*중', floor_info)
        if floor_match:
            total_floor = f"{floor_match.group(1)}층"
        else:
            floor_match = re.search(r'^(\d+)층', floor_info)
            if floor_match:
                total_floor = f"{floor_match.group(1)}층"
    if not total_floor:
        total_floor = caption_info.get('total_floor') or ""
    unit_info = ""
    if floor_info:
        
        # 호수 정보
        unit_match = re.search(r'(\d+)호', floor_info)
        if unit_match:
            unit_info = f"{unit_match.group(1)}호"
    
    # 주소 포맷팅 (총층수는 별도 줄에 표시하므로 주소에는 포함하지 않음)
    lines.append(f"주   소 : {address}")
    
    # 총층수
    if total_floor:
        lines.append(f"총층수 : {total_floor}")
    else:
        lines.append(f"총층수 : ")
    
    # 면적: 등기부 우선, 없을 때만 캡션
    area_from_caption = caption_info.get('area')
    area_from_pdf = result.면적 or ''
    area = area_from_pdf or area_from_caption or ''
    if area_from_pdf:
        area_source_note = "등기부 추출"
    elif area_from_caption:
        area_source_note = "캡션 입력"
    else:
        area_source_note = ""
    area_source = f" ({area_source_note})" if area_source_note else ""
    lines.append(f"면   적 : {area}{area_source}")
    # KB '동일시세 전용면적'으로 매칭된 경우 아래에서 이 줄에 표기를 덧붙인다
    area_line_index = len(lines) - 1
    
    # 세대수, 구분, KB시세 (캡션에서 추출한 정보 사용, KB API 결과로 업데이트 가능)
    households = caption_info.get('households') or ''
    property_type = getattr(result, "부동산구분", "") or ""
    if not property_type:
        property_type = caption_info.get('property_type') or ""
    
    # KB시세: 캡션에서 추출한 것이 없으면 등기부 주소/면적로 자동 조회
    kb_price = caption_info['kb_price']
    kb_price_low = caption_info['kb_price_low']
    # 캡션에서 탁감가/감정가로 추출된 경우 표시 라벨용 (동일 취급)
    caption_price_type = caption_info.get('price_type')  # '감정가·탁감가' 등
    
    # 면적에서 숫자 추출 (64.08㎡ -> 64.08, "51㎡/37.85㎡" -> 37.85 전용 사용은 get_kb_price_from_registry 내부에서)
    area_value = None
    if area:
        import re as area_re
        area_match = area_re.search(r'([\d.]+)', str(area))
        if area_match:
            try:
                area_value = float(area_match.group(1))
            except Exception:
                pass
    
    # KB API 검색 상태 추적 (실패/결과없음 구분용)
    kb_api_searched = False
    kb_api_failed = False  # 예외 발생 시 True
    kb_api_no_result = False  # 결과 없음 시 True
    kb_complex_id = None  # KB 시세 참고 링크(kbland.kr/c/{단지ID})용
    kb_source_url = None  # KB API가 만든 참고 링크 (빌라는 ctype·brif 포함)
    kb_result = None  # KB API 전체 결과 (사용승인일·재건축 정보 포함)
    kb_ai_price_num = None
    kb_ai_price_min_num = None
    # 등기부에서 주소와 면적을 추출한 경우 KB API 호출 (면적은 문자열 그대로 전달해 51/37.85 등 전용 추출)
    # pdf_only 모드에서는 KB API·공공데이터·스크래핑 호출 없음 (Vercel 수준에서 PDF 파싱만)
    has_area = bool(area and str(area).strip()) or (area_value is not None and area_value > 0)
    # 캡션에 KB AI시세만 있고 공식 KB시세(캡션 파싱값)가 없으면 자동 조회로 kb_price 채우지 않음
    kb_ai_from_caption = extract_kb_ai_price_from_special_notes(caption or "")
    kb_ai_min_from_caption = extract_kb_ai_lower_bound_from_special_notes(caption or "")
    skip_kb_api_for_ai_only_caption = (
        kb_ai_from_caption is not None and not (caption_info.get("kb_price") or "").strip()
    )
    # 캡션 AI만 있는 경우: pdf_only(스크래핑 전용)는 캡션 숫자를 바로 출력·LTV에 사용
    # banks_2(API 방)는 캡션 시세와 무관하게 KB API를 먼저 조회하고, KB시세가 없을 때만 캡션 시세 사용
    if pdf_only and skip_kb_api_for_ai_only_caption:
        kb_ai_price_num = kb_ai_from_caption
        kb_ai_price_min_num = kb_ai_min_from_caption
        print(
            f"[WEBHOOK] 캡션 KB AI시세 사용 (pdf_only): 일반 {int(kb_ai_from_caption):,}만원"
            + (f", 하한 {int(kb_ai_min_from_caption):,}만원" if kb_ai_min_from_caption else ""),
            file=sys.stderr,
            flush=True,
        )
        logger.info(
            "캡션 KB AI시세 사용 (pdf_only): 일반 %s만원%s",
            f"{int(kb_ai_from_caption):,}",
            f", 하한 {int(kb_ai_min_from_caption):,}만원" if kb_ai_min_from_caption else "",
        )
    should_call_kb_api = (
        address and address != "확인불가" and has_area and not pdf_only
    )
    
    if should_call_kb_api:
        kb_api_searched = True
        print(f"[WEBHOOK] KB API 호출 조건 충족 - KB시세: {kb_price or '없음'}, 세대수: {households or '없음'}, 구분: {property_type or '없음'}", file=sys.stderr, flush=True)
        try:
            # 면적 문자열 그대로 전달 (51㎡/37.85㎡ → API에서 전용 37.85 사용)
            area_for_kb = str(area).strip() if area else str(area_value or 0)
            print(f"[WEBHOOK] KB 시세 자동 조회 시작 - 주소: {address}, 면적: {area_for_kb}", file=sys.stderr, flush=True)
            logger.info(f"KB 시세 자동 조회 시작 - 주소: {address}, 면적: {area_for_kb}")
            
            from KB_api.kb_price_api import get_kb_price_from_registry
            kb_hint_text = "\n".join(
                part for part in (result.원본텍스트 or "", caption or "") if part
            )
            kb_result = get_kb_price_from_registry(
                address, area_for_kb, registry_text=kb_hint_text
            )
            
            if kb_result:
                kb_price_num = kb_result.get('kb_price')
                kb_price_min_num = kb_result.get('kb_price_min')
                kb_complex_id = kb_result.get('complex_id')
                kb_source_url = kb_result.get('source_url')
                kb_ai_price_num = kb_result.get('kb_ai_price')
                kb_ai_price_min_num = kb_result.get('kb_ai_price_min')

                # 구축은 등기부 전유면적에 발코니가 포함돼 KB 전용면적과 다르다(은마 94.76 ↔ 76.79).
                # KB '동일시세 전용면적' 목록으로 타입을 확정한 경우 면적 줄에 근거를 남긴다.
                if kb_result.get('same_price_area_matched'):
                    notes = [n for n in (area_source_note, "동일시세면적 적용") if n]
                    lines[area_line_index] = f"면   적 : {area} ({' / '.join(notes)})"
                    print(
                        f"[WEBHOOK] ✅ 동일시세면적 적용: 등기 {area} → KB 전용 {kb_result.get('area')}㎡",
                        file=sys.stderr, flush=True,
                    )
                    logger.info(
                        "동일시세면적 적용: 등기 %s → KB 전용 %s㎡", area, kb_result.get('area')
                    )
                
                if kb_price_num:
                    # 캡션에 적힌 KB시세·탁감가 등보다 API 공식 KB시세 우선 (하한도 API 값만 사용)
                    kb_price = f"{int(kb_price_num):,}"
                    kb_price_low = None
                    caption_price_type = None
                    print(f"[WEBHOOK] ✅ KB 시세 조회 성공: 일반 {kb_price}만원", file=sys.stderr, flush=True)
                    logger.info(f"KB 시세 조회 성공: 일반 {kb_price}만원")
                
                if kb_price_min_num:
                    kb_price_low = f"{int(kb_price_min_num):,}"
                    print(f"[WEBHOOK] ✅ KB 시세 하한 조회 성공: {kb_price_low}만원", file=sys.stderr, flush=True)
                    logger.info(f"KB 시세 하한 조회 성공: {kb_price_low}만원")

                if kb_ai_price_num:
                    print(
                        f"[WEBHOOK] ✅ KB AI시세 조회 성공: 일반 {int(kb_ai_price_num):,}만원",
                        file=sys.stderr, flush=True,
                    )
                    logger.info("KB AI시세 조회 성공: 일반 %s만원", f"{int(kb_ai_price_num):,}")
                
                # KB API 결과에서 세대수 정보 가져오기 (캡션에 없을 경우)
                kb_households = kb_result.get('households')
                if kb_households is not None:
                    if not households:
                        households = str(kb_households)
                        print(f"[WEBHOOK] ✅ KB API에서 세대수 추출: {households}세대", file=sys.stderr, flush=True)
                        logger.info(f"KB API에서 세대수 추출: {households}세대")
                    else:
                        print(f"[WEBHOOK] 세대수는 캡션에서 이미 제공됨: {households}세대", file=sys.stderr, flush=True)
                
                # KB API 결과에서 구분 정보 가져오기 (캡션에 없을 경우)
                kb_type = kb_result.get('type')
                kb_complex_name = kb_result.get('complex_name', '')
                kb_complex_type = kb_result.get('complex_type')  # 스크래핑에서 추출한 단지유형
                if not property_type:
                    # 스크래핑에서 추출한 단지유형 우선 사용 (주상복합, 아파트, 오피스텔, 연립/다세대)
                    if kb_complex_type:
                        property_type = kb_complex_type
                        print(f"[WEBHOOK] ✅ KB 스크래핑에서 구분 추출: {property_type}", file=sys.stderr, flush=True)
                        logger.info(f"KB 스크래핑에서 구분 추출: {property_type}")
                    elif kb_result.get("villa_dong_id"):
                        property_type = "연립/다세대"
                        print(f"[WEBHOOK] ✅ 빌라 AI시세 조회 → 구분: {property_type}", file=sys.stderr, flush=True)
                        logger.info("빌라 AI시세 조회 → 구분: %s", property_type)
                    # 스크래핑 실패 시 기본값 "아파트"
                    elif kb_type or kb_complex_name:
                        property_type = "아파트"
                        print(f"[WEBHOOK] ✅ KB API에서 구분 추출(기본값): {property_type}", file=sys.stderr, flush=True)
                        logger.info(f"KB API에서 구분 추출(기본값): {property_type}")
                else:
                    print(f"[WEBHOOK] 구분은 캡션에서 이미 제공됨: {property_type}", file=sys.stderr, flush=True)
            else:
                kb_api_no_result = True
                print(f"[WEBHOOK] ⚠️ KB 시세 조회 실패 (결과 없음)", file=sys.stderr, flush=True)
                logger.warning("KB 시세 조회 실패 (결과 없음)")
        except Exception as e:
            kb_api_failed = True
            print(f"[WEBHOOK] ❌ KB 시세 조회 중 오류: {str(e)}", file=sys.stderr, flush=True)
            logger.error(f"KB 시세 조회 중 오류: {str(e)}", exc_info=True)
    
    # API에서 KB AI시세를 못 가져왔으면 캡션에 적힌 KB AI시세 사용
    if (not kb_price or caption_price_type) and not kb_ai_price_num and kb_ai_from_caption is not None:
        kb_ai_price_num = kb_ai_from_caption
        kb_ai_price_min_num = kb_ai_min_from_caption
    
    # KB 시세가 없으면 캡션에서 대체 시세 추출 시도 (감정가, 탁감가, 테크시세 등)
    alternative_price_type = caption_price_type  # 캡션에서 탁감가/감정가로 추출된 경우
    if not kb_price:
        from utils.validators import (
            extract_bank_appraisal_price_from_special_notes,
            extract_realestatetech_price_from_special_notes,
            extract_korea_realestate_price_from_special_notes,
            extract_housematch_price_from_special_notes
        )
        
        # 캡션을 special_notes로 사용하여 대체 시세 추출
        caption_text = caption or ""
        
        # 우선순위: 감정가/탁감가 > 부동산테크 시세 > 한국부동산원 시세 > 하우스머치 시세
        bank_appraisal_price = extract_bank_appraisal_price_from_special_notes(caption_text)
        if bank_appraisal_price is not None:
            kb_price = f"{int(bank_appraisal_price):,}"
            alternative_price_type = "감정가·탁감가"
            print(f"[WEBHOOK] ✅ 캡션에서 {alternative_price_type} 추출: {kb_price}만원", file=sys.stderr, flush=True)
            logger.info(f"캡션에서 {alternative_price_type} 추출: {kb_price}만원")
        else:
            realestatetech_price = extract_realestatetech_price_from_special_notes(caption_text)
            if realestatetech_price is not None:
                kb_price = f"{int(realestatetech_price):,}"
                alternative_price_type = "부동산테크 시세"
                print(f"[WEBHOOK] ✅ 캡션에서 부동산테크 시세 추출: {kb_price}만원", file=sys.stderr, flush=True)
                logger.info(f"캡션에서 부동산테크 시세 추출: {kb_price}만원")
            else:
                korea_realestate_price = extract_korea_realestate_price_from_special_notes(caption_text)
                if korea_realestate_price is not None:
                    kb_price = f"{int(korea_realestate_price):,}"
                    alternative_price_type = "한국부동산원 시세"
                    print(f"[WEBHOOK] ✅ 캡션에서 한국부동산원 시세 추출: {kb_price}만원", file=sys.stderr, flush=True)
                    logger.info(f"캡션에서 한국부동산원 시세 추출: {kb_price}만원")
                else:
                    housematch_price = extract_housematch_price_from_special_notes(caption_text)
                    if housematch_price is not None:
                        kb_price = f"{int(housematch_price):,}"
                        alternative_price_type = "하우스머치 시세"
                        print(f"[WEBHOOK] ✅ 캡션에서 하우스머치 시세 추출: {kb_price}만원", file=sys.stderr, flush=True)
                        logger.info(f"캡션에서 하우스머치 시세 추출: {kb_price}만원")
    
    # KB 시세 없을 때도 로그만 남기고 계속 진행 (고객 정보 전부 출력 후 맨 끝에 멘트 추가)
    if not kb_price:
        if kb_api_searched:
            if kb_api_failed:
                print(f"[WEBHOOK] KB API 검색 실패 (예외 발생)", file=sys.stderr, flush=True)
                logger.warning("KB API 검색 실패 (예외 발생)")
            elif kb_api_no_result:
                print(f"[WEBHOOK] KB API 검색 결과 없음", file=sys.stderr, flush=True)
                logger.warning("KB API 검색 결과 없음")
    
    # 세대수 / 동수, 구분 표시 (KB API 결과로 업데이트된 값 사용)
    buildings = ""
    if kb_result and kb_result.get('buildings') is not None and '개동' not in (households or ''):
        buildings = f" / {kb_result.get('buildings')}개동"
    lines.append(f"세대수 : {households}{buildings}")
    from parsers.registry_parser import apply_no_land_registry_property_type, should_note_no_land_registry
    property_type = apply_no_land_registry_property_type(
        property_type, getattr(result, '대지권미등기', False)
    )
    lines.append(f"구   분 : {property_type}")
    if kb_result and kb_result.get("complex_name"):
        lines.append(f"단지명 : {kb_result.get('complex_name')}")
    # 사용승인일 (KB 기본정보에서 추출한 경우)
    if kb_result and (kb_result.get('approval_date') or kb_result.get('years_since_completion') is not None):
        approval_str = kb_result.get('approval_date') or ''
        years_str = f"({kb_result.get('years_since_completion')}년차)" if kb_result.get('years_since_completion') is not None else ''
        lines.append(f"사용승인일 : {approval_str} {years_str}".strip())
    # 재건축 정보 (날짜 있는 단계 중 가장 최근 날짜 1개만 출력)
    if kb_result and kb_result.get('redevelop_yn') and kb_result.get('redevelop_stages'):
        stages_with_date = [
            s for s in kb_result.get('redevelop_stages', [])
            if s.get('step') and s.get('name') and s.get('date')
        ]
        if stages_with_date:
            def _parse_redevelop_date(d):
                try:
                    parts = (d or '').split('.')
                    if len(parts) == 3:
                        return (int(parts[0]), int(parts[1]), int(parts[2]))
                except (ValueError, AttributeError):
                    pass
                return (0, 0, 0)
            latest = max(stages_with_date, key=lambda s: _parse_redevelop_date(s.get('date', '')))
            step = latest.get('step')
            name = latest.get('name', '')
            date_val = latest.get('date', '')
            lines.append(f"재건축 : {step}단계{name}'{date_val}")
    
    # 시세 표시 (KB 시세인지 대체 시세인지, 없음인지에 따라 다르게 표시)
    if alternative_price_type:
        # 대체 시세 사용 시: "감정가 : 60,000만원" 형식
        # 캡션의 대체 시세와 KB AI시세를 모두 우선순위(부동산테크 > KB AI > 감정가·탁감가 > 한국부동산원 > 하우스머치) 순으로 표시
        alt_price_map = dict(caption_info.get('alt_prices') or [])
        alt_price_map.setdefault(alternative_price_type, kb_price)
        if "부동산테크 시세" in alt_price_map:
            lines.append(f"부동산테크 시세 : {alt_price_map.pop('부동산테크 시세')}만원")
        if kb_ai_price_num:
            lines.append(f"KB AI시세 : 일반 {int(kb_ai_price_num):,}만원")
            if kb_ai_price_min_num:
                lines.append(f"KB AI시세 : 하한 {int(kb_ai_price_min_num):,}만원")
        for label in ("감정가·탁감가", "한국부동산원 시세", "하우스머치 시세"):
            if label in alt_price_map:
                lines.append(f"{label} : {alt_price_map.pop(label)}만원")
        for label, value in alt_price_map.items():
            lines.append(f"{label} : {value}만원")
        if kb_complex_id:
            kb_price_url = kb_source_url or f"https://kbland.kr/c/{kb_complex_id}"
            lines.append(f"KB단지 참고 : {kb_price_url}")
    elif kb_price:
        # KB 시세 사용 시: 기존 형식 유지
        lines.append(f"KB시세 : 일반 {kb_price}만원")
        lines.append(f"KB시세 : 하한 {kb_price_low}만원" if kb_price_low else f"KB시세 : 하한      만원")
        # KB 시세 참고 링크 (kbland.kr/c/{단지ID})
        if kb_complex_id:
            kb_price_url = kb_source_url or f"https://kbland.kr/c/{kb_complex_id}"
            lines.append(f"KB시세 참고 : {kb_price_url}")
    elif kb_ai_price_num:
        lines.append(f"KB AI시세 : 일반 {int(kb_ai_price_num):,}만원")
        if kb_ai_price_min_num:
            lines.append(f"KB AI시세 : 하한 {int(kb_ai_price_min_num):,}만원")
        if kb_complex_id:
            kb_price_url = kb_source_url or f"https://kbland.kr/c/{kb_complex_id}"
            lines.append(f"KB AI시세 참고 : {kb_price_url}")
    else:
        # KB 시세가 없어도 단지 식별 ID가 있으면 단지 페이지는 안내
        lines.append("KB시세 : 없음")
        lines.append("KB시세 : 하한      만원")
        if kb_complex_id:
            kb_price_url = kb_source_url or f"https://kbland.kr/c/{kb_complex_id}"
            lines.append(f"KB단지 참고 : {kb_price_url}")

    # 국토부 실거래가: 등기부 면적과 정확히 같은 면적의 최근 매매 1건 (KB시세 유무와 무관)
    if should_call_kb_api:
        if skip_trade:
            lines.append("실거래가 : 조회 중")
        else:
            try:
                from real_estate_search import lookup_registry_trade_line
                trade_line = lookup_registry_trade_line(
                    address,
                    area,
                    complex_name=(kb_result or {}).get("complex_name"),
                    property_type=property_type,
                )
                if trade_line:
                    lines.append(trade_line)
                    print(f"[WEBHOOK] {trade_line}", file=sys.stderr, flush=True)
            except Exception as rt_e:
                logger.warning("실거래가 조회 실패: %s", rt_e)
    
    # 근저당권 설정 내역
    lines.append(f"=========설정내역=========")
    
    # 신탁 금액 처리 (수탁자인 경우)
    trust_amount = caption_info.get('trust_amount', '')
    trust_amount_man = None
    if is_trustee and trust_amount:
        try:
            trust_amount_man = int(trust_amount.replace(',', ''))
            # 신탁 금액을 1순위로 추가
            lines.append(f"1순위 : 신탁")
            lines.append(f"           {trust_amount_man:,}만원")
        except (ValueError, TypeError):
            pass
    
    # 세입자 처리 (캡션에 전세/월세 세입자 키워드 있을 때)
    tenant = caption_info.get('tenant')
    tenant_rank = 2 if (is_trustee and trust_amount_man) else 1  # 신탁 있으면 2순위
    if tenant:
        dep = tenant['deposit_man']
        mon = tenant.get('monthly_rent_man')
        name = tenant['display_name']
        if mon:
            lines.append(f"{tenant_rank}순위 : {name}")
            lines.append(f"           {dep:,}만원(100%) / 월세 {mon:,}만원")
        else:
            lines.append(f"{tenant_rank}순위 : {name}")
            lines.append(f"           {dep:,}만원(100%)")
    
    # 캡션에서 수동 지정된 비율 및 감액등기 원금 추출
    manual_ratios = extract_manual_ratios(caption or "")
    manual_principals = extract_manual_principals(caption or "")
    needs_principal_check = False  # 깔끔하지 않은 금액이 있는지 체크
    gamak_excluded_creditors = []  # 1천만원 미만 차이로 감액등기 미적용된 금융사
    
    # 기존 근저당권 목록 처리
    ltv_price_man = None
    if kb_price:
        try:
            ltv_price_man = int(str(kb_price).replace(",", ""))
        except (ValueError, TypeError):
            ltv_price_man = None
    elif kb_ai_price_num:
        try:
            ltv_price_man = int(kb_ai_price_num)
        except (TypeError, ValueError):
            ltv_price_man = None

    if result.근저당권목록:
        total_amount = 0
        mortgage_amounts = []  # 각 근저당권의 채권최고액 만원 단위 저장
        principal_amounts = []  # 각 근저당권의 원금 만원 단위 저장
        
        # 신탁·세입자가 있으면 기존 근저당권 순위를 밀어냄
        start_rank = 1 + (1 if (is_trustee and trust_amount_man) else 0) + (1 if tenant else 0)
        
        rank_offset = (1 if (is_trustee and trust_amount_man) else 0) + (1 if tenant else 0)
        for i, m in enumerate(result.근저당권목록, start=start_rank):
            gamak_applied = False
            # 금액을 만원 단위로 변환
            amount_match = re.search(r'금?\s*([\d,]+)\s*원', m.채권최고액)
            if amount_match:
                amount_won = int(amount_match.group(1).replace(',', ''))
                amount_man = amount_won // 10000  # 만원 단위
                total_amount += amount_won
                mortgage_amounts.append(amount_man)
                
                # 원금 계산 (신탁·세입자로 순위 밀림 반영)
                manual_ratio = manual_ratios.get(str(i - rank_offset))
                principal_won, used_ratio, is_clean = calculate_principal(
                    amount_won, 
                    m.근저당권자,
                    manual_ratio
                )
                principal_man = principal_won // 10000
                principal_amounts.append(principal_man)
                
                # 깔끔하지 않으면 플래그 설정
                if not is_clean and not manual_ratio:
                    needs_principal_check = True
                
                # 근저당권자 이름 간소화 (감액등기 매칭용)
                creditor_raw = m.근저당권자
                creditor = re.sub(r'주식회사', '', creditor_raw)
                creditor = re.sub(r'유한회사', '', creditor)
                creditor = re.sub(r'사단법인', '', creditor)
                creditor = creditor.strip()
                
                # 감액등기: 고객이 원금을 보냈을 때 채권최고액 역산 (차이 1000만원 이상일 때만)
                manual_principal_man = manual_principals.get(str(i - rank_offset))
                if manual_principal_man is None:
                    for key, val in manual_principals.items():
                        if key.isdigit():
                            continue
                        if key in creditor or creditor in key:
                            manual_principal_man = val
                            break
                
                # 수동 원금 지정 시 항상 반영 (감액등기 여부와 무관, 직접 기재한 원금 사용)
                if manual_principal_man is not None and getattr(m, '권리종류', '근저당권') != "전세권":
                    principal_man = manual_principal_man
                    principal_amounts[-1] = principal_man
                    new_max_claim_man = int(manual_principal_man * used_ratio / 100)
                    diff_man = abs(amount_man - new_max_claim_man)
                    if diff_man >= 1000:
                        # 감액등기: 채권최고액도 역산하여 표시
                        amount_man = new_max_claim_man
                        mortgage_amounts[-1] = amount_man
                        amount_str = f"{amount_man:,}만({principal_man:,})만원({used_ratio}%)"
                        gamak_applied = True
                    else:
                        # 원금만 수동 지정 (채권최고액은 등기부 그대로)
                        amount_str = f"{amount_man:,} ({principal_man:,})만원({used_ratio}%)"
                
                if not gamak_applied:
                    if getattr(m, '권리종류', '근저당권') == "전세권":
                        amount_str = f"{amount_man:,} ({amount_man:,})만원(100%)"
                    else:
                        amount_str = f"{amount_man:,} ({principal_man:,})만원({used_ratio}%)"
            else:
                amount_str = m.채권최고액
                # 만원 단위 추출 시도
                man_match = re.search(r'([\d,]+)\s*만', amount_str)
                if man_match:
                    extracted_man = int(man_match.group(1).replace(',', ''))
                    mortgage_amounts.append(extracted_man)
                    principal_amounts.append(extracted_man)  # 원금도 동일하게 추가
                
                creditor_raw = m.근저당권자
                creditor = re.sub(r'주식회사', '', creditor_raw)
                creditor = re.sub(r'유한회사', '', creditor)
                creditor = re.sub(r'사단법인', '', creditor)
                creditor = creditor.strip()
            
            # 채무자 정보 + 감액등기 표시
            debtor = m.채무자 if m.채무자 else ""
            creditor_line = f"{i}순위 : {creditor}"
            setup_date = (getattr(m, "설정일", "") or "").strip()
            meta_parts = []
            if setup_date:
                meta_parts.append(setup_date)
            if debtor:
                meta_parts.append(debtor)
            if meta_parts:
                creditor_line += f"({' / '.join(meta_parts)})"
            if gamak_applied:
                creditor_line += " 감액등기"
            lines.append(creditor_line)
            lines.append(f"           {amount_str}")
        
        # 신탁·세입자 금액을 mortgage_amounts, principal_amounts에 추가 (LTV 계산용)
        insert_idx = 0
        if is_trustee and trust_amount_man:
            mortgage_amounts.insert(insert_idx, trust_amount_man)
            principal_amounts.insert(insert_idx, trust_amount_man)
            insert_idx += 1
        if tenant:
            dep = tenant['deposit_man']
            mortgage_amounts.insert(insert_idx, dep)
            principal_amounts.insert(insert_idx, dep)  # 세입자도 채권최고액=원금
        
        # KB시세/KB AI시세 대비 LTV 계산 (채권최고액 기준 / 원금 기준)
        if ltv_price_man and mortgage_amounts:
            try:
                total_mortgage_man = sum(mortgage_amounts)
                total_principal_man = sum(principal_amounts)
                if ltv_price_man > 0:
                    ratio_mortgage = (total_mortgage_man / ltv_price_man) * 100
                    ratio_principal = (total_principal_man / ltv_price_man) * 100
                    lines.append(f"{ratio_mortgage:.2f}% / {ratio_principal:.2f}%")
            except (ValueError, ZeroDivisionError):
                pass
    elif is_trustee and trust_amount_man:
        # 신탁만 있고 다른 근저당권이 없는 경우
        mortgage_amounts = [trust_amount_man]
        principal_amounts = [trust_amount_man]  # 신탁은 채권최고액=원금
        if tenant:
            dep = tenant['deposit_man']
            mortgage_amounts.append(dep)
            principal_amounts.append(dep)
        # KB시세/KB AI시세 대비 비율 계산 (LTV)
        if ltv_price_man and mortgage_amounts:
            try:
                if ltv_price_man > 0:
                    total_man = sum(mortgage_amounts)
                    ratio = (total_man / ltv_price_man) * 100
                    lines.append(f"{ratio:.2f}% / {ratio:.2f}%")
            except (ValueError, ZeroDivisionError):
                pass
    elif tenant:
        # 세입자만 있고 근저당권이 없는 경우
        dep = tenant['deposit_man']
        mortgage_amounts = [dep]
        principal_amounts = [dep]
        if ltv_price_man:
            try:
                if ltv_price_man > 0:
                    ratio = (dep / ltv_price_man) * 100
                    lines.append(f"{ratio:.2f}% / {ratio:.2f}%")
            except (ValueError, ZeroDivisionError):
                pass
    else:
        lines.append("설정된 근저당권 없음")
    
    lines.append(f"========================")
    
    # 압류/가압류 및 경매 정보 (특이사항에 포함)
    special_notes = []
    
    # 캡션에서 추출한 특이사항 추가 (즉발보유 등)
    if caption_info.get('special_notes'):
        special_notes.extend(caption_info['special_notes'])
    # 감액등기 미적용 (보낸 원금 < 계산 원금, 채권최고액 차이 1천만원 미만)
    for cred in gamak_excluded_creditors:
        special_notes.append(f"{cred} 감액등기 미적용")
    
    # 요약본 갑구 유효분: 압류·가압류 / 경매개시결정 / 가등기·가처분 (채권자·접수일까지만 기재)
    def _gapgu_label(kind: str, holder: str, date: str) -> str:
        detail = ", ".join(x for x in (holder, date) if x)
        return f"{kind}({detail})" if detail else kind

    if result.압류목록:
        special_notes.append("압류: " + ", ".join(
            _gapgu_label(s.종류, s.권리자, s.접수일) for s in result.압류목록
        ))
    
    if result.경매목록:
        special_notes.append("경매: " + ", ".join(
            _gapgu_label(f"{a.종류}개시결정", a.채권자, a.접수일) for a in result.경매목록
        ))

    if getattr(result, '가등기목록', None):
        special_notes.append("가등기: " + ", ".join(
            _gapgu_label(g.종류, g.권리자, g.접수일) for g in result.가등기목록
        ))
    
    # 환매특약/전매제한 정보 추가
    if hasattr(result, '환매특약') and result.환매특약:
        special_notes.append(result.환매특약)
    
    # 별도등기 정보 추가 (말소되지 않은 경우만)
    if hasattr(result, '별도등기') and result.별도등기:
        special_notes.append("별도등기 있음")

    if should_note_no_land_registry(property_type, getattr(result, '대지권미등기', False)):
        if "대지권미등기" not in " / ".join(special_notes):
            special_notes.append("대지권미등기")

    from parsers.registry_parser import format_ownership_share_note
    share_note = format_ownership_share_note(getattr(result, "소유자목록", None) or [])
    if share_note and share_note not in special_notes:
        special_notes.append(share_note)
    land_category = getattr(result, "지목", "") or ""
    if land_category == "임야" and "지목 임야" not in special_notes:
        special_notes.append("지목 임야")
    
    # 특이사항 (캡션에 이전 응답의 "특이사항 : A / B"가 그대로 오면 등기부 항목과 겹치므로 항목 단위 중복 제거)
    unique_notes = []
    for note in special_notes:
        for part in str(note).split(" / "):
            part = part.strip()
            if part and part not in unique_notes:
                unique_notes.append(part)
    lines.append(f"특이사항 : {' / '.join(unique_notes)}")
    
    # 요청사항
    request_text = caption_info.get('request', '')
    lines.append(f"요청사항 : {request_text}")
    
    # KB 시세 없을 때 맨 끝에 멘트 추가 (pdf_only 모드에서는 조회 자체를 안 하므로 생략)
    # 빌라 KB AI시세가 있으면 공식 KB 대신 안내했으므로 추가 시세 요청은 생략
    if not kb_price and not pdf_only and not kb_ai_price_num:
        lines.append("KB시세 없음. 다른 시세 첨부 바랍니다.")
    
    # 근저당권 원금 설정이 깔끔하지 않을 때 확인 필요 멘트 추가
    if needs_principal_check:
        lines.append("*근저당권 원금설정 확인 필요*")
    
    # 수탁자인데 신탁 금액 미기재 시 맨 아래 안내
    if is_trustee and not trust_amount:
        lines.append("신탁 금액 기재 바랍니다.")
    
    return "\n".join(lines)


def analyze_registry_pdf(pdf_path, caption="", file_name="", pdf_only=False):
    """PDF 경로를 분석해 텔레그램 PDF 방과 같은 1차 정리문을 반환한다."""
    from parsers.registry_parser import analyze_pdf
    result = analyze_pdf(pdf_path)
    return format_registry_result(result, caption or "", file_name or "", pdf_only=pdf_only)
