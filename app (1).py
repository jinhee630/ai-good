# -*- coding: utf-8 -*-
"""
서논술형 문항(1~3번) 자동 채점 웹앱 — 단일 파일본 (Streamlit Cloud 배포용)
- 세트 1/2/3 (동일 유형, 제재만 다름) 지원
- 문항1: 표 빈칸 채우기(ㄱ/ㄴ/ㄷ, 표 열 이름 기준) / 문항2: 설명 방법 문장 쓰기 / 문항3: 영상 기획안
실행: streamlit run app.py
"""

import re
from dataclasses import dataclass, field
from typing import List, Dict, Optional

import streamlit as st


# =============================================================================
# 1. 채점 로직 (원 grading_rules.py)
# =============================================================================


# ---------------------------------------------------------------------------
# 공통 유틸
# ---------------------------------------------------------------------------

def _norm(text: str) -> str:
    """공백 정리만 수행 (형태소 분석기 없이 substring 매칭을 쓰므로 과도한 정규화는 피함)"""
    return re.sub(r"\s+", " ", text or "").strip()


def has_any(text: str, synonyms: List[str]) -> bool:
    """synonyms 중 하나라도 text에 포함되면 True (의미 매칭 허용 문항에 사용)"""
    t = _norm(text)
    return any(s in t for s in synonyms)


def count_groups_matched(text: str, groups: List[List[str]]) -> int:
    """여러 concept 그룹 중 text에 매칭된 그룹의 개수를 셈"""
    return sum(1 for g in groups if has_any(text, g))


NEGATION_MARKERS = ["없이", "없는", "없다", "않고", "않는", "않다", "아니", "배제", "금지"]


def _is_negated_nearby(text: str, idx: int, keyword_len: int, window: int = 6) -> bool:
    """keyword가 발견된 위치 주변(전/후 window자)에 부정 표현이 있으면 True.
    예: '배경음악 없이' -> '배경음악' 매칭 위치 직후에 '없이'가 있으므로 부정으로 처리."""
    before = text[max(0, idx - window): idx]
    after = text[idx + keyword_len: idx + keyword_len + window]
    return any(m in before for m in NEGATION_MARKERS) or any(m in after for m in NEGATION_MARKERS)


def has_any_not_negated(text: str, synonyms: List[str]) -> bool:
    """synonyms 중 하나라도 '부정되지 않은 채로' text에 포함되면 True.
    forbidden(금지/반대개념) 판정에 사용 — '~없이' 같은 부정문 안의 우연한 단어 매칭을 걸러냄."""
    t = _norm(text)
    for s in synonyms:
        start = 0
        while True:
            idx = t.find(s, start)
            if idx == -1:
                break
            if not _is_negated_nearby(t, idx, len(s)):
                return True
            start = idx + len(s)
    return False


def count_groups_matched_not_negated(text: str, groups: List[List[str]]) -> int:
    return sum(1 for g in groups if has_any_not_negated(text, g))


# ---------------------------------------------------------------------------
# 설명 방법 6종 — 판별 키워드 마스터 (공통 참고표)
# ---------------------------------------------------------------------------

METHOD_PATTERNS: Dict[str, List[str]] = {
    # 주의: '은/는' 같은 일반 조사는 거의 모든 문장에 등장해 변별력이 없으므로 제외하고,
    # '~을 말한다/~이란/~라고 한다' 등 정의문에 특징적인 서술 패턴만 사용
    "정의": ["이란", "라고 한다", "을 말한다", "를 말한다", "개념이다", "뜻이다", "정의된다"],
    "예시": ["예로는", "예를 들어", "가령", "구체적인 예", "예컨대"],
    "인과": ["때문에", "그 결과", "원인", "결과로", "해서 ", "때문이다"],
    "분석": ["로 이루어져", "로 구성", "부분으로", "요소로"],
    "비교와 대조": ["공통점", "차이점", "와 달리", "과 달리", "인 반면", "지만", "반면", "구별", "다른 점"],
    "분류와 구분": ["기준에 따라", "로 나뉘", "로 묶이", "종류로"],
}

# 방법 판별 시 우선순위(더 구체적인 패턴을 가진 방법을 먼저 검사) — 정의/예시/비교/분류는
# 패턴이 비교적 뚜렷하므로 먼저 검사하고, 인과/분석처럼 일반적인 조사 패턴은 나중에 검사
METHOD_PRIORITY = ["비교와 대조", "분류와 구분", "예시", "정의", "인과", "분석"]

# 방법명 표기 시 흔한 축약형 허용 (허용 범위: 명칭 일부 축약도 인정)
METHOD_LABEL_ALIASES: Dict[str, List[str]] = {
    "정의": ["정의"],
    "예시": ["예시", "예"],
    "인과": ["인과"],
    "분석": ["분석"],
    "비교와 대조": ["비교와 대조", "비교", "대조", "비교/대조"],
    "분류와 구분": ["분류와 구분", "분류", "구분", "분류/구분"],
}


def normalize_method_label(label: str) -> Optional[str]:
    """학생이 괄호에 쓴 방법 명칭(축약형 포함)을 표준 6종 중 하나로 매핑"""
    lb = _norm(label).strip("()( )")
    for canon, aliases in METHOD_LABEL_ALIASES.items():
        if lb in aliases:
            return canon
    return None


def classify_methods(text: str) -> List[str]:
    """문장에서 실제로 드러나는 설명 방법 후보를 우선순위에 따라 반환 (복수 가능)"""
    matched = []
    for m in METHOD_PRIORITY:
        if has_any(text, METHOD_PATTERNS[m]):
            matched.append(m)
    return matched


# ---------------------------------------------------------------------------
# 지문 밖 지식 혼입 감지용 공통 위험 어휘 (1차 필터 — 최종판단은 교사 확인 권장)
# ---------------------------------------------------------------------------

EXTERNAL_KNOWLEDGE_FLAGS = [
    "심리학자", "연구에 따르면", "연구에 의하면", "이론에 따르면", "논문",
    "사전적 정의", "가설", "실험 결과", "통계에 따르면", "%",
]


def flag_external_knowledge(text: str) -> List[str]:
    t = _norm(text)
    return [w for w in EXTERNAL_KNOWLEDGE_FLAGS if w in t]


# ---------------------------------------------------------------------------
# 문항1 (표 빈칸) 규칙 — 세트별
# concept 그룹: List[List[str]] (동의어 묶음), min_required: 몇 개 그룹 이상 매칭돼야 인정
# ---------------------------------------------------------------------------

@dataclass
class BlankRule:
    label: str
    term_only: bool = False              # True면 exact_terms만 인정 (의미 매칭 불허)
    exact_terms: List[str] = field(default_factory=list)
    required_groups: List[List[str]] = field(default_factory=list)
    min_required: int = 1                # required_groups 중 최소 매칭 그룹 수
    forbidden_groups: List[List[str]] = field(default_factory=list)  # 반대/혼동 개념 (스왑 오류 탐지)


Q1_RULES: Dict[str, List[BlankRule]] = {
    "세트1": [
        BlankRule(
            label="ㄱ. 과제의 특성",
            required_groups=[["쉬운", "쉽", "간단", "부담이 적", "부담 적", "노력을 들일 필요가 없", "가벼운"]],
            forbidden_groups=[["혼자", "연습", "익숙", "집중"]],
        ),
        BlankRule(
            label="ㄴ. 효율적인 환경 및 방법",
            required_groups=[["혼자", "단독"], ["연습", "반복", "익숙", "집중"]],
            min_required=2,
            forbidden_groups=[["커피숍", "도서관", "모임", "함께"]],
        ),
        BlankRule(
            label="ㄷ. 관련된 심리 현상",
            term_only=True,
            exact_terms=["사회적 억제"],
        ),
    ],
    "세트2": [
        BlankRule(
            label="ㄱ. 물의 상태에 비유",
            required_groups=[["고여", "고인", "정지", "멈춰", "머물러"]],
            forbidden_groups=[["흐르는", "흐름"]],
        ),
        BlankRule(
            label="ㄴ. 전하의 상태",
            required_groups=[["이동하지 않", "머물러 있", "정지 상태", "흐르지 않"]],
            forbidden_groups=[["이동함", "이동한다"]],
        ),
        BlankRule(
            label="ㄷ. 위험성",
            required_groups=[["위험하지 않", "위험이 없", "위험은 없", "위험 없", "안전"]],
            forbidden_groups=[["위험이 있", "위험은 있", "위험함", "감전"]],
        ),
    ],
    "세트3": [
        BlankRule(
            label="ㄱ. 올림픽 경기에 비유",
            # 지문: "로봇이 한 번의 실수 없이 완벽하게 피겨 스케이팅을 해내더라도
            #        우리의 마음을 울리지는 못하지요" — AI 예술판 올림픽 비유
            required_groups=[
                ["로봇", "완벽하게", "실수 없이"],                      # 기술적 완벽함
                ["울리지 못", "울리지는 못", "울리지", "감동을 주지 못", "울림이 없", "움직이지 못"],  # 감동 없음
            ],
            min_required=2,
        ),
        BlankRule(
            label="ㄴ. 예술로 볼 수 있는가(근거 포함)",
            required_groups=[
                ["예술로 보기 어렵", "예술이 아니"],       # 판단
                ["감정", "느끼지 못"],                      # 근거1
                ["철학", "이야기 없", "독자적인 철학"],      # 근거2
            ],
            min_required=2,  # 판단 포함 최소 2요소 이상 (부분점수는 UI에서 그룹별 표시)
        ),
        BlankRule(
            label="ㄷ. 예술로서의 가치",
            required_groups=[["미술계", "변화", "가져왔"], ["범주", "확장", "상징적"]],
            min_required=1,
            forbidden_groups=[["감상자에게", "남다른 감동"]],  # 인간 예술 행 복붙 방지
        ),
    ],
}


def grade_q1_blank(rule: BlankRule, answer: str) -> dict:
    answer = _norm(answer)
    if not answer:
        return {"label": rule.label, "pass": False, "reason": "미응답", "score_ratio": 0.0}

    if rule.term_only:
        ok = any(t in answer for t in rule.exact_terms)
        return {
            "label": rule.label,
            "pass": ok,
            "reason": "정확한 명칭 일치" if ok else f"용어형 빈칸 — 다음 중 정확한 명칭 필요: {', '.join(rule.exact_terms)}",
            "score_ratio": 1.0 if ok else 0.0,
        }

    # 반대/혼동 개념 우선 검사 (스왑 오류) — 부정문 안의 우연한 단어 매칭은 제외
    if rule.forbidden_groups and count_groups_matched_not_negated(answer, rule.forbidden_groups) > 0 \
            and count_groups_matched(answer, rule.required_groups) == 0:
        return {
            "label": rule.label,
            "pass": False,
            "reason": "다른 항목(반대/혼동 개념)의 내용으로 보임 — 표 다른 칸과 뒤바뀌었는지 확인 필요",
            "score_ratio": 0.0,
        }

    matched = count_groups_matched(answer, rule.required_groups)
    total = len(rule.required_groups)
    ok = matched >= rule.min_required
    ratio = matched / total if total else 0.0
    return {
        "label": rule.label,
        "pass": ok,
        "reason": f"필수 의미 요소 {matched}/{total} 매칭 (기준: {rule.min_required} 이상)",
        "score_ratio": round(ratio, 2),
    }


def grade_q1(set_id: str, answers: Dict[str, str]) -> List[dict]:
    """answers: {'㉠': '...', '㉡': '...', '㉢': '...'} 순서로 전달"""
    rules = Q1_RULES[set_id]
    keys = list(answers.keys())
    results = []
    for rule, key in zip(rules, keys):
        results.append(grade_q1_blank(rule, answers[key]))
    return results


# ---------------------------------------------------------------------------
# 문항2 (설명 방법 활용 문장 쓰기) 규칙 — 세트별
# ---------------------------------------------------------------------------

@dataclass
class Q2Rule:
    min_required_methods: int          # 세트1=2가지 반드시 다름 / 세트2·3=1가지 이상(=사실상 2문장 다르면 됨)
    check_logical_flow_note: bool      # 논리적 흐름 조건 존재 여부 (정성판단 필요 — 경고만 표시)
    analogy_warning: bool = False      # '비유'를 방법으로 오인하는 함정 존재 (세트2)
    argument_vs_causal_warning: bool = False  # 인과 vs 논증(주장+근거) 혼동 함정 (세트3)


Q2_RULES: Dict[str, Q2Rule] = {
    "세트1": Q2Rule(min_required_methods=2, check_logical_flow_note=False),
    "세트2": Q2Rule(min_required_methods=1, check_logical_flow_note=True, analogy_warning=True),
    "세트3": Q2Rule(min_required_methods=1, check_logical_flow_note=True, argument_vs_causal_warning=True),
}

ANALOGY_HINT_WORDS = ["비유", "물에 비유", "이라면", "비유하면"]
ARGUMENT_VALUE_JUDGMENT_WORDS = ["예술이 아니", "예술로 보기 어렵", "예술로 인정받기 어렵"]


def grade_q2(set_id: str, s1: str, label1: str, s2: str, label2: str) -> dict:
    rule = Q2_RULES[set_id]
    s1, s2 = _norm(s1), _norm(s2)
    warnings = []

    # 1) 명칭 -> 표준화
    norm_label1 = normalize_method_label(label1)
    norm_label2 = normalize_method_label(label2)

    # 2) 실제 방법 판별 (문장 내용 기반)
    actual1 = classify_methods(s1)
    actual2 = classify_methods(s2)

    # 3) 명칭-내용 일치 확인 (오개념 방지: 괄호 명칭만 보고 통과시키지 않음)
    match1 = norm_label1 is not None and norm_label1 in actual1
    match2 = norm_label2 is not None and norm_label2 in actual2

    # 3-1) 세트3: 인과로 표기했는데 실제로는 가치판단(논증)에 가까운 경우 경고
    if rule.argument_vs_causal_warning:
        for idx, (lbl, txt) in enumerate([(norm_label1, s1), (norm_label2, s2)], start=1):
            if lbl == "인과" and has_any(txt, ARGUMENT_VALUE_JUDGMENT_WORDS):
                warnings.append(
                    f"문장{idx}: '인과'로 표기했으나 가치판단(주장) 성격이 강해 논증에 가까울 수 있음 — 교사 확인 필요"
                )

    # 3-2) 세트2: 비유를 설명방법으로 오인한 경우 경고
    if rule.analogy_warning:
        for idx, txt in enumerate([s1, s2], start=1):
            if has_any(txt, ANALOGY_HINT_WORDS):
                warnings.append(f"문장{idx}: '비유' 표현 포함 — 비유는 6가지 설명 방법에 속하지 않으므로 방법 인정 여부 재확인 필요")

    # 4) 중복 사용 금지 (실제 판별된 방법 기준으로 비교 — 명칭이 아니라 내용 기준)
    final1 = norm_label1 if match1 else (actual1[0] if actual1 else None)
    final2 = norm_label2 if match2 else (actual2[0] if actual2 else None)
    duplicate = (final1 is not None) and (final1 == final2)

    # 5) 지문 밖 지식 혼입 1차 필터
    ext1, ext2 = flag_external_knowledge(s1), flag_external_knowledge(s2)
    if ext1:
        warnings.append(f"문장1: 지문 외 지식으로 의심되는 표현 포함 — {', '.join(ext1)}")
    if ext2:
        warnings.append(f"문장2: 지문 외 지식으로 의심되는 표현 포함 — {', '.join(ext2)}")

    # 6) 논리적 흐름 (정성 판단 — 자동판정 불가, 안내만)
    if rule.check_logical_flow_note:
        warnings.append("'논리적 흐름' 조건은 정성 판단이 필요합니다 — (1)(2)가 같은 소재로 이어지는지 교사가 직접 확인하세요.")

    overall_pass = match1 and match2 and (not duplicate)

    return {
        "문장1_판별방법": actual1,
        "문장1_표기명칭": norm_label1,
        "문장1_명칭일치": match1,
        "문장2_판별방법": actual2,
        "문장2_표기명칭": norm_label2,
        "문장2_명칭일치": match2,
        "중복사용": duplicate,
        "최종통과": overall_pass,
        "경고": warnings,
    }


# ---------------------------------------------------------------------------
# 문항3 (영상 기획안) 규칙 — 세트별
# ---------------------------------------------------------------------------

@dataclass
class Q3Rule:
    a_required: List[List[str]]     # 시각 요소가 반드시 담아야 할 concept 그룹 (택1 이상)
    a_forbidden: List[List[str]]    # 장면1과 유사(반대 특성) — 있으면 감점
    b_required: List[List[str]]
    b_forbidden: List[List[str]]
    grounding_required: bool        # '반드시 윗글 근거' 조건이 명문화됐는지 (세트2·3=True, 세트1=권장)
    grounding_keywords: List[str]   # 효과 서술에서 근거로 인정할 지문 표현/개념 키워드
    total_points: int


Q3_RULES: Dict[str, Q3Rule] = {
    "세트1": Q3Rule(
        a_required=[["혼자", "개인", "단독"], ["집중", "몰입"]],
        a_forbidden=[["여러 명", "친구들과", "함께", "풀샷"]],
        b_required=[["조용", "정적", "고요", "무음"]],
        b_forbidden=[["경쾌", "리듬감", "배경음악"]],
        grounding_required=False,
        grounding_keywords=["혼자", "차분", "집중", "연습", "익숙"],
        total_points=4,
    ),
    "세트2": Q3Rule(
        a_required=[["정지", "고인", "고여", "멈춰"]],
        a_forbidden=[["폭포", "역동적", "쏟아"]],
        b_required=[["고요", "정적", "잔잔"]],
        b_forbidden=[["웅장", "거세게", "부딪히는"]],
        grounding_required=True,
        grounding_keywords=["전하", "이동하지", "머물러", "위험하지", "전압"],
        total_points=4,
    ),
    "세트3": Q3Rule(
        a_required=[["고민", "시행착오", "불완전", "감정"]],
        a_forbidden=[["완벽하게", "실수 없이", "로봇"]],
        b_required=[["숨소리", "현악기", "자연스러운", "인간적", "따뜻"]],
        b_forbidden=[["기계음", "메트로놈", "차갑고", "정형화"]],
        grounding_required=True,
        grounding_keywords=["고유한 감정", "철학", "경험", "관점", "환경"],
        total_points=6,
    ),
}


def _check_element(text: str, required: List[List[str]], forbidden: List[List[str]]) -> dict:
    text = _norm(text)
    req_ok = count_groups_matched(text, required) >= 1
    # forbidden은 부정문('~없이','~않고' 등) 안의 우연한 단어 매칭을 걸러내고 판정
    forb_hit = count_groups_matched_not_negated(text, forbidden) >= 1
    return {
        "필수특성반영": req_ok,
        "장면1특성재사용(감점요인)": forb_hit,
        "pass": req_ok and not forb_hit,
    }


_PARTICLE_SUFFIXES = ["이다", "이는", "이가", "이의", "이에", "은", "는", "이", "가", "을", "를",
                      "의", "에", "와", "과", "도", "만", "으로", "로"]


def _core_forms(token: str) -> List[str]:
    """토큰에서 흔한 조사를 제거한 축약형도 함께 반환 (한국어 조사 변형 대응)"""
    forms = {token}
    for suf in _PARTICLE_SUFFIXES:
        if token.endswith(suf) and len(token) > len(suf) + 1:
            forms.add(token[: -len(suf)])
    return list(forms)


def _check_effect(effect_text: str, element_text: str, grounding_keywords: List[str], grounding_required: bool) -> dict:
    effect_text = _norm(effect_text)
    element_text = _norm(element_text)

    # 연결성: 효과 서술이 요소 서술의 핵심어를 (조사 변형 포함) substring으로 참조하는가
    raw_tokens = [t for t in re.split(r"[\s,.()]+", element_text) if len(t) >= 2]
    connected = False
    for tok in raw_tokens:
        for core in _core_forms(tok):
            if len(core) >= 2 and core in effect_text:
                connected = True
                break
        if connected:
            break

    # 근거성: 지문 근거 키워드가 효과 서술에 포함되는가
    grounded = has_any(effect_text, grounding_keywords)

    passed = connected and (grounded if grounding_required else True)
    return {
        "연결성(요소내용참조)": connected,
        "근거성(지문근거포함)": grounded,
        "pass": passed,
    }


def grade_q3(set_id: str, a_text: str, a_effect: str, b_text: str, b_effect: str) -> dict:
    rule = Q3_RULES[set_id]
    a_elem = _check_element(a_text, rule.a_required, rule.a_forbidden)
    b_elem = _check_element(b_text, rule.b_required, rule.b_forbidden)
    a_eff = _check_effect(a_effect, a_text, rule.grounding_keywords, rule.grounding_required)
    b_eff = _check_effect(b_effect, b_text, rule.grounding_keywords, rule.grounding_required)

    per_item_point = rule.total_points / 4  # 요소2 + 효과2 = 4항목 균등 배분(필요시 UI에서 조정)
    earned = per_item_point * sum([a_elem["pass"], a_eff["pass"], b_elem["pass"], b_eff["pass"]])

    return {
        "시각요소(Ⓐ)": a_elem,
        "시각요소_효과": a_eff,
        "청각요소(Ⓑ)": b_elem,
        "청각요소_효과": b_eff,
        "배점": rule.total_points,
        "획득점수(추정)": round(earned, 1),
        "근거명시필수여부": rule.grounding_required,
    }


# =============================================================================
# 2. 모범답안 데이터 (원 model_answers.py)
# =============================================================================

MODEL_ANSWERS = {
    "세트1": {
        "제목": "실전 적용-1 (사회적 촉진/억제)",
        "문항1": {
            "ㄱ. 과제의 특성": "비교적 쉬운 취미 생활이나 큰 노력을 들일 필요가 없는 과제",
            "ㄴ. 효율적인 환경 및 방법": "충분히 연습하며 익숙해질 때까지 차분하게 혼자 집중하는 시간을 가짐",
            "ㄷ. 관련된 심리 현상": "사회적 억제",
        },
        "문항2_선택지": [
            {
                "방법조합": "예시 + 비교와 대조",
                "(1)": "가령 비교적 쉬운 과제를 할 때는 커피숍이나 도서관에서 다른 사람들과 함께 공부하는 것이 효율적이다.(예시)",
                "(2)": "이와 달리 지나치게 어렵거나 도전이 필요한 과제를 할 때는 혼자 차분히 집중하는 시간을 갖는 것이 효율적이다.(비교와 대조)",
            },
            {
                "방법조합": "인과 + 비교와 대조",
                "(1)": "과제가 쉬울수록 다른 사람과 함께하는 환경이 집중에 도움이 되기 때문에 사회적 촉진이 효율을 높인다.(인과)",
                "(2)": "반면 과제가 어려울수록 혼자 집중하는 환경이 필요하다는 점에서 쉬운 과제와는 정반대의 전략이 요구된다.(비교와 대조)",
            },
            {
                "방법조합": "정의 + 예시",
                "(1)": "사회적 촉진이란 타인과 함께함으로써 과제 수행이 촉진되는 현상을 말한다.(정의)",
                "(2)": "예를 들어 커피숍이나 도서관에서 여럿이 함께 공부하면 쉬운 과제의 효율이 높아진다.(예시)",
            },
        ],
        "문항3": {
            "Ⓐ": "조용한 개인 학습 공간(도서관 개인석 또는 자기 방 책상)에서 한 학생이 문제를 여러 번 반복해 풀며 몰입하는 모습을 클로즈업으로 보여줌.",
            "Ⓐ효과": "여러 사람이 함께 나오는 장면 1의 풀샷과 달리 한 사람에게 초점을 맞춘 클로즈업 구도를 사용해, 어려운 과제일수록 혼자 집중해야 한다는 내용을 시각적으로 강조하는 효과가 있다.",
            "Ⓑ": "배경음악 없이 정적 속에서 시계 초침 소리와 연필로 문제를 푸는 소리만 은은하게 들리게 함.",
            "Ⓑ효과": "경쾌한 배경음악이 깔린 장면 1과 달리 소음을 최소화한 조용한 소리 환경을 배치함으로써, 반복 연습을 통해 차분히 몰입해야 하는 어려운 과제의 특성을 청각적으로 전달하는 효과가 있다.",
        },
    },
    "세트2": {
        "제목": "실전 적용-2 (정전기)",
        "문항1": {
            "ㄱ. 물의 상태에 비유": "높은 곳에 고여 있는 물",
            "ㄴ. 전하의 상태": "전하가 이동하지 않고 머물러 있음",
            "ㄷ. 위험성": "(전압은 높지만) 감전 등의 위험은 없음",
        },
        "문항2_선택지": [
            {
                "방법조합": "정의 + 비교와 대조",
                "(1)": "정전기란 전하가 정지 상태로 있어 그 분포가 변화하지 않는 전기를 말한다.(정의)",
                "(2)": "실생활 전기는 전하가 이동해 감전 위험이 있는 반면, 정전기는 전하가 머물러 있어 위험하지 않다.(비교와 대조)",
            },
            {
                "방법조합": "비교와 대조 + 인과",
                "(1)": "실생활 전기와 달리 정전기는 전하가 이동하지 않고 머물러 있다는 특징이 있다.(비교와 대조)",
                "(2)": "전하가 이동하지 않기 때문에 전압은 높아도 감전 등의 위험으로 이어지지 않는다.(인과)",
            },
        ],
        "문항3": {
            "Ⓐ": "높은 절벽 위 저수지에 물이 가득 고인 채 표면이 잔잔하게 멈춰 있는 모습을, 흔들림 없는 정지된 화면으로 보여줌.",
            "Ⓐ효과": "물이 힘차게 쏟아지는 장면 1의 역동적인 그래픽과 달리 움직임이 없는 고요한 정지 화면을 사용해, 윗글에서 정전기는 '전하가 이동하지 않고 머물러 있다'고 설명한 특성을 시각적으로 드러내는 효과가 있다.",
            "Ⓑ": "폭포수 소리 없이 고요한 정적만 흐르게 하거나, 아주 잔잔한 물결 소리 정도만 은은하게 들리게 함.",
            "Ⓑ효과": "물이 거세게 부딪히는 웅장한 소리를 배경음으로 쓴 장면 1과 대비되게 조용한 소리 환경을 배치함으로써, 윗글에서 '전압은 매우 높지만... 위험하지는 않다'고 한 것처럼 정전기가 강한 힘을 지녔음에도 안전하다는 특성을 청각적으로 전달하는 효과가 있다.",
        },
    },
    "세트3": {
        "제목": "실전 적용-3 (AI 그림/예술) [총 6점]",
        "문항1": {
            "ㄱ. 올림픽 경기에 비유": "로봇이 한 번의 실수 없이 완벽하게 피겨 스케이팅을 해내더라도 우리의 마음을 울리지는 못하는 것처럼, 인공 지능의 그림도 기술적으로는 완벽할 수 있지만 감상자의 마음을 움직이지는 못한다",
            "ㄴ. 예술로 볼 수 있는가(근거 포함)": "인공 지능은 감정도 느끼지 못하고 독자적인 철학이나 이야기가 없기 때문에 예술로 보기 어렵다",
            "ㄷ. 예술로서의 가치": "기존 미술계에 큰 변화를 가져왔고, 앞으로 예술의 범주를 확장할 수 있다는 점에서 상징적인 가치를 지님",
        },
        "문항2_선택지": [
            {
                "방법조합": "정의 + 비교와 대조",
                "(1)": "인간의 예술이란 작가의 경험과 관점, 감정이 작품에 종합적으로 담겨 있는 것을 말한다.(정의)",
                "(2)": "이와 달리 인공 지능의 그림은 감정이나 철학 없이 데이터로만 만들어진다는 점에서 구별된다.(비교와 대조)",
            },
            {
                "방법조합": "비교와 대조 + 인과",
                "(1)": "인간의 예술과 인공 지능의 그림은 작가의 감정과 철학이 담겼는지에 따라 구별된다.(비교와 대조)",
                "(2)": "인공 지능은 감정을 느끼지 못하기 때문에 그 결과물은 예술로 인정받기 어렵다.(인과)",
            },
        ],
        "문항3": {
            "Ⓐ": "화가가 작업실에서 붓을 든 채 여러 번 멈추고 고민하다 다시 그리기를 반복하며, 완성된 그림 앞에서 옅게 미소 짓는 모습을 보여줌.",
            "Ⓐ효과": "로봇의 완벽하고 실수 없는 동작을 보여준 장면 1과 달리, 고민하고 시행착오를 겪는 인간의 모습을 담아 윗글에서 언급한 '작가가 살아온 삶의 경험, 세상을 바라보는 관점' 같은 인간 고유의 내적 요소가 작품에 담기는 과정을 시각적으로 드러내는 효과가 있다.",
            "Ⓑ": "기계음 없이, 붓이 캔버스에 스치는 소리와 화가의 옅은 숨소리, 잔잔한 현악기 선율을 함께 들리게 함.",
            "Ⓑ효과": "차갑고 정형화된 메트로놈 소리를 쓴 장면 1과 대비되게 인간적인 숨결이 느껴지는 소리를 배치함으로써, 윗글에서 인간의 예술에는 '작가의 고유한 감정이나 철학'이 담겨 '감상자에게 남다른 감동을 줌'이라고 한 부분을 청각적으로 전달하는 효과가 있다.",
        },
    },
}


# =============================================================================
# 3. Streamlit UI (원 app.py)
# =============================================================================
# -*- coding: utf-8 -*-
"""
서논술형 문항(1~3번) 자동 채점 웹앱
- 세트 1/2/3 (동일 유형, 제재만 다름) 지원
- 문항1: 표 빈칸 채우기 / 문항2: 설명 방법 문장 쓰기 / 문항3: 영상 기획안
실행: streamlit run app.py
"""

st.set_page_config(page_title="서논술형 자동 채점", layout="wide")

st.title("서논술형 문항 자동 채점")
st.caption("2회고사 대비 실전 적용 세트 1~3 · 문항1(표완성) · 문항2(설명방법) · 문항3(영상기획안)")

with st.sidebar:
    st.header("문항 선택")
    set_id = st.selectbox("세트", ["세트1", "세트2", "세트3"],
                           format_func=lambda x: f"{x} — {MODEL_ANSWERS[x]['제목']}")
    q_id = st.radio("문항", ["문항1", "문항2", "문항3"])
    st.divider()
    show_model = st.checkbox("모범답안(선택지 포함) 보기", value=False)

if show_model:
    st.subheader(f"📘 {set_id} 모범답안")
    ma = MODEL_ANSWERS[set_id]
    if q_id == "문항1":
        for k, v in ma["문항1"].items():
            st.markdown(f"- **{k}**: {v}")
    elif q_id == "문항2":
        for opt in ma["문항2_선택지"]:
            with st.expander(f"방법 조합: {opt['방법조합']}"):
                st.write(f"(1) {opt['(1)']}")
                st.write(f"(2) {opt['(2)']}")
    else:
        m3 = ma["문항3"]
        st.markdown(f"**시각 요소(Ⓐ)**: {m3['Ⓐ']}")
        st.markdown(f"**Ⓐ의 효과**: {m3['Ⓐ효과']}")
        st.markdown(f"**청각 요소(Ⓑ)**: {m3['Ⓑ']}")
        st.markdown(f"**Ⓑ의 효과**: {m3['Ⓑ효과']}")
    st.divider()

st.subheader(f"✏️ {set_id} · {q_id} 채점하기")

# ---------------------------------------------------------------------------
# 문항1
# ---------------------------------------------------------------------------
if q_id == "문항1":
    rules = Q1_RULES[set_id]
    answers = {}
    cols = st.columns(len(rules))
    for i, (rule, col) in enumerate(zip(rules, cols)):
        with col:
            answers[rule.label] = st.text_area(rule.label, height=100, key=f"q1_{set_id}_{i}")

    if st.button("채점하기", type="primary", key="grade_q1_btn"):
        results = grade_q1(set_id, answers)
        total = len(results)
        passed = sum(1 for r in results if r["pass"])
        st.metric("통과 항목", f"{passed} / {total}")
        for r in results:
            icon = "✅" if r["pass"] else "❌"
            st.markdown(f"{icon} **{r['label']}** — {r['reason']} (매칭 비율: {r['score_ratio']:.0%})")

# ---------------------------------------------------------------------------
# 문항2
# ---------------------------------------------------------------------------
elif q_id == "문항2":
    c1, c2 = st.columns(2)
    with c1:
        s1 = st.text_area("문장 (1)", height=100, key=f"q2_s1_{set_id}")
        label1 = st.text_input("문장 (1) 괄호 안 방법 명칭", key=f"q2_l1_{set_id}",
                                placeholder="예: 정의 / 예시 / 인과 / 분석 / 비교와 대조 / 분류와 구분")
    with c2:
        s2 = st.text_area("문장 (2)", height=100, key=f"q2_s2_{set_id}")
        label2 = st.text_input("문장 (2) 괄호 안 방법 명칭", key=f"q2_l2_{set_id}")

    if st.button("채점하기", type="primary", key="grade_q2_btn"):
        r = grade_q2(set_id, s1, label1, s2, label2)

        overall_icon = "✅" if r["최종통과"] else "❌"
        st.markdown(f"### {overall_icon} 최종 판정: {'통과' if r['최종통과'] else '미통과'}")

        colA, colB = st.columns(2)
        with colA:
            st.markdown("**문장 (1)**")
            st.write(f"표기 명칭(표준화): {r['문장1_표기명칭'] or '인식 불가'}")
            st.write(f"실제 판별된 방법: {r['문장1_판별방법'] or '판별 안 됨'}")
            st.write("명칭-내용 일치: " + ("✅" if r["문장1_명칭일치"] else "❌ (괄호 명칭과 실제 서술 방식이 다름)"))
        with colB:
            st.markdown("**문장 (2)**")
            st.write(f"표기 명칭(표준화): {r['문장2_표기명칭'] or '인식 불가'}")
            st.write(f"실제 판별된 방법: {r['문장2_판별방법'] or '판별 안 됨'}")
            st.write("명칭-내용 일치: " + ("✅" if r["문장2_명칭일치"] else "❌ (괄호 명칭과 실제 서술 방식이 다름)"))

        st.write("중복 사용(오답 사유): " + ("❌ 예 — 두 문장이 실질적으로 같은 방법" if r["중복사용"] else "✅ 아니오"))

        if r["경고"]:
            st.warning("교사 확인 필요 항목:\n\n" + "\n".join(f"- {w}" for w in r["경고"]))

# ---------------------------------------------------------------------------
# 문항3
# ---------------------------------------------------------------------------
else:
    c1, c2 = st.columns(2)
    with c1:
        a_text = st.text_area("시각 요소 (Ⓐ)", height=100, key=f"q3_a_{set_id}")
        a_eff = st.text_area("시각 요소(Ⓐ)의 효과", height=100, key=f"q3_aeff_{set_id}")
    with c2:
        b_text = st.text_area("청각 요소 (Ⓑ)", height=100, key=f"q3_b_{set_id}")
        b_eff = st.text_area("청각 요소(Ⓑ)의 효과", height=100, key=f"q3_beff_{set_id}")

    if st.button("채점하기", type="primary", key="grade_q3_btn"):
        r = grade_q3(set_id, a_text, a_eff, b_text, b_eff)

        st.metric("추정 획득 점수", f"{r['획득점수(추정)']} / {r['배점']}점")
        if r["근거명시필수여부"]:
            st.info("이 세트는 '반드시 윗글의 내용을 근거로 포함할 것' 조건이 명문화되어 있어 근거성 기준을 엄격 적용합니다.")

        colA, colB = st.columns(2)
        with colA:
            st.markdown("**시각 요소(Ⓐ) 판정**")
            ae = r["시각요소(Ⓐ)"]
            st.write(("✅" if ae["필수특성반영"] else "❌") + " 필수 특성 반영")
            st.write(("⚠️ 장면1 특성 재사용(감점)" if ae["장면1특성재사용(감점요인)"] else "✅ 장면1과 차별화됨"))
            st.markdown("**Ⓐ 효과 판정**")
            aeff = r["시각요소_효과"]
            st.write(("✅" if aeff["연결성(요소내용참조)"] else "❌") + " 연결성(Ⓐ 내용 재참조)")
            st.write(("✅" if aeff["근거성(지문근거포함)"] else "❌") + " 근거성(지문 근거 포함)")
        with colB:
            st.markdown("**청각 요소(Ⓑ) 판정**")
            be = r["청각요소(Ⓑ)"]
            st.write(("✅" if be["필수특성반영"] else "❌") + " 필수 특성 반영")
            st.write(("⚠️ 장면1 특성 재사용(감점)" if be["장면1특성재사용(감점요인)"] else "✅ 장면1과 차별화됨"))
            st.markdown("**Ⓑ 효과 판정**")
            beff = r["청각요소_효과"]
            st.write(("✅" if beff["연결성(요소내용참조)"] else "❌") + " 연결성(Ⓑ 내용 재참조)")
            st.write(("✅" if beff["근거성(지문근거포함)"] else "❌") + " 근거성(지문 근거 포함)")

st.divider()
with st.expander("ℹ️ 채점 로직 설계 원칙 (교사용 참고)"):
    st.markdown("""
- **의미 매칭 허용**: 문항1·문항3은 정답 용어를 그대로 쓰지 않아도, 지정된 의미 요소(동의어군)가 담겨 있으면 인정합니다. 단, 문항1의 용어형 빈칸(예: 세트1 ㉢ '사회적 억제')은 정확한 명칭만 인정합니다.
- **방법 실제 판별 우선**: 문항2는 학생이 괄호에 적은 명칭이 아니라, 문장에 실제로 나타난 서술 패턴을 먼저 판별한 뒤 명칭과 대조합니다. 두 문장의 중복 여부도 '실제 판별된 방법' 기준으로 비교합니다.
- **오개념 방지**: 문항1은 반대/혼동 개념(다른 칸 내용)이 담겼는지 별도로 검사해 스왑 오류를 잡아냅니다. 문항3은 장면1의 특성(정반대 이미지)이 재사용되면 감점 요인으로 표시합니다.
- **결론 방향 확인**: 문항1의 위험성·판단 방향 등은 반대 방향 표현이 들어오면 자동으로 오답 처리합니다.
- **정성 판단 항목은 경고로 표시**: '논리적 흐름', '비유-설명방법 혼동', '인과-논증 혼동'처럼 자동판정이 어려운 항목은 통과/불통과를 강제하지 않고 경고 메시지로 교사 확인을 유도합니다.
- **지문 외 지식 혼입**: 완전 자동판정 대신, 위험 어휘 1차 필터로 걸러 교사가 최종 확인하도록 설계했습니다(과탐지·누락 가능성이 있어 최종판단 도구로는 권장하지 않습니다).
""")
