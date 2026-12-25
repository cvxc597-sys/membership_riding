"""글래스모피즘 테마 CSS, 단색 라인 SVG 아이콘, 홈 2x2 벤토 HTML/SVG 렌더링 모듈.

- 새로운 생체 데이터(HRV, 수면 등)나 DB 스키마 추가 없이 기존 CTL/ATL/TSB, FTP, W/kg, TSS,
  최근 라이딩 로그, 남산·북악 업힐 시뮬레이터 결과만으로 모든 UI 슬롯을 매핑한다.
- 코드 및 화면 내 이모지를 일절 사용하지 않으며 모든 아이콘과 인디케이터는 단색 라인 SVG 및 CSS로 구현한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import inspect
import math
from typing import Any
from urllib.parse import quote

import pandas as pd
import streamlit as st

_METRIC_SUPPORTS_DELTA_ARROW: bool = (
    "delta_arrow" in inspect.signature(st.metric).parameters
)

UI_THEME_VERSION = "glassmorphism_v7"
KST_TZ = timezone(timedelta(hours=9))
WEEKDAY_KR = ("월", "화", "수", "목", "금", "토", "일")

INDOOR_SPORT_HINTS = (
    "virtual",
    "indoor",
    "trainer",
    "mywhoosh",
    "zwift",
    "rouvy",
    "trainerroad",
    "실내",
    "가상",
    "즈위프트",
    "마이우쉬",
    "로라",
    "스마트로라",
)

# ---------------------------------------------------------------------------
# 1. 단색 라인 SVG 아이콘 정의 (이모지 전면 대체)
# ---------------------------------------------------------------------------

SVG_RAW_MAP: dict[str, str] = {
    "home": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="4.2"/>'
        '<path d="M12 2.5v2.3M12 19.2v2.3M4.9 4.9l1.6 1.6M17.5 17.5l1.6 1.6'
        'M2.5 12h2.3M19.2 12h2.3M4.9 19.1l1.6-1.6M17.5 6.5l1.6-1.6"/>'
        "</svg>"
    ),
    "logs": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="5.5" cy="17.5" r="3.5"/>'
        '<circle cx="18.5" cy="17.5" r="3.5"/>'
        '<path d="M15 6a1 1 0 1 0 0-2 1 1 0 0 0 0 2zm-3 11.5V14l-3-3 4-3 2 3h2"/>'
        "</svg>"
    ),
    "analysis": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M2.5 12h4.2l2.6-6.5 5.2 13 2.8-6.5h4.2"/>'
        "</svg>"
    ),
    "zones": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M19.5 12.6 12 20.2l-7.5-7.6a5 5 0 0 1 7.1-7.1l.4.4.4-.4a5 5 0 0 1 7.1 7.1z"/>'
        "</svg>"
    ),
    "sim": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M5 21V4"/>'
        '<path d="M5 4h11.5l-2.4 4.2 2.4 4.3H5"/>'
        "</svg>"
    ),
    "sync": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="3.5" y="4" width="17" height="16" rx="3"/>'
        '<path d="M3.5 13h4.5l1.6 2.3h4.8L16 13h4.5"/>'
        '<path d="M12 7.2v4.3M9.8 9.2 12 7l2.2 2.2"/>'
        "</svg>"
    ),
    "admin": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M12 2.8 4.5 6v5.6c0 5 3.2 8.9 7.5 10.1 4.3-1.2 7.5-5.1 7.5-10.1V6L12 2.8z"/>'
        '<path d="m9.2 12.2 2 2 3.8-4"/>'
        "</svg>"
    ),
    "refresh": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M21 12a9 9 0 1 1-2.64-6.36"/>'
        '<path d="M21 3v5.5h-5.5"/>'
        "</svg>"
    ),
    "chevron_down": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="m6 9 6 6 6-6"/>'
        "</svg>"
    ),
    "chevron_right": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="m9 6 6 6-6 6"/>'
        "</svg>"
    ),
    "mountain": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<path d="m3 19 6.5-11 4.2 6.8 2.8-4.3L21 19H3z"/>'
        "</svg>"
    ),
    "shield_lock": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<rect x="5" y="11" width="14" height="10" rx="2.5"/>'
        '<path d="M8 11V7.5a4 4 0 0 1 8 0V11"/>'
        "</svg>"
    ),
    "target": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="9"/>'
        '<circle cx="12" cy="12" r="5"/>'
        '<circle cx="12" cy="12" r="1.6"/>'
        "</svg>"
    ),
    "check_circle": (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" '
        'stroke="currentColor" stroke-width="1.95" stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="9"/>'
        '<path d="m8.5 12.3 2.3 2.4 4.8-5"/>'
        "</svg>"
    ),
}


def get_svg_inline(name: str, size: int = 18, color: str = "currentColor", extra_class: str = "") -> str:
    """지정한 이름의 단색 라인 SVG를 인라인 HTML 문자열로 반환한다."""
    raw = SVG_RAW_MAP.get(name, SVG_RAW_MAP["home"])
    cls_attr = f' class="{html.escape(extra_class)}"' if extra_class else ""
    styled = raw.replace(
        "<svg ",
        f'<svg width="{int(size)}" height="{int(size)}" style="color:{color};flex-shrink:0;"{cls_attr} ',
        1,
    )
    return styled


def get_svg_mask_data_uri(name: str) -> str:
    """CSS mask-image에 사용할 수 있도록 단색 라인 SVG를 URL 인코딩 Data URI로 변환한다."""
    raw = SVG_RAW_MAP.get(name, SVG_RAW_MAP["home"]).replace("currentColor", "#000000")
    return f'url("data:image/svg+xml,{quote(raw)}")'


def _compact_html(raw_html: str) -> str:
    """Streamlit Markdown의 4칸 들여쓰기 코드블록 오인을 방지하기 위해 줄별 앞뒤 공백을 제거한다."""
    return "\n".join(line.strip() for line in raw_html.splitlines() if line.strip())


def _build_alpine_dawn_bg_data_uri() -> str:
    """새벽녘 어두운 산악 능선과 여명 빛이 비치는 설산 배경 SVG Data URI를 생성한다."""
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1600 1000" preserveAspectRatio="xMidYMid slice">'
        "<defs>"
        '<linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#223D58"/>'
        '<stop offset="34%" stop-color="#172A3E"/>'
        '<stop offset="68%" stop-color="#0E1A28"/>'
        '<stop offset="100%" stop-color="#070C13"/>'
        "</linearGradient>"
        '<radialGradient id="dawnGlow" cx="38%" cy="54%" r="52%">'
        '<stop offset="0%" stop-color="#E29356" stop-opacity="0.28"/>'
        '<stop offset="45%" stop-color="#B06B3E" stop-opacity="0.12"/>'
        '<stop offset="100%" stop-color="#0E1A28" stop-opacity="0"/>'
        "</radialGradient>"
        '<linearGradient id="sunSlope" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#E49A5E" stop-opacity="0.62"/>'
        '<stop offset="48%" stop-color="#9A5D3B" stop-opacity="0.44"/>'
        '<stop offset="100%" stop-color="#1B283A" stop-opacity="0.18"/>'
        "</linearGradient>"
        '<linearGradient id="shadowSlope" x1="0" y1="0" x2="0.8" y2="1">'
        '<stop offset="0%" stop-color="#284360"/>'
        '<stop offset="45%" stop-color="#152538"/>'
        '<stop offset="100%" stop-color="#09101A"/>'
        "</linearGradient>"
        '<linearGradient id="snowVein" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#8FB1D2" stop-opacity="0.42"/>'
        '<stop offset="65%" stop-color="#486889" stop-opacity="0.18"/>'
        '<stop offset="100%" stop-color="#152538" stop-opacity="0"/>'
        "</linearGradient>"
        '<linearGradient id="bottomMist" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#070C13" stop-opacity="0"/>'
        '<stop offset="65%" stop-color="#070C13" stop-opacity="0.66"/>'
        '<stop offset="100%" stop-color="#060A10" stop-opacity="0.94"/>'
        "</linearGradient>"
        "</defs>"
        '<rect width="1600" height="1000" fill="url(#sky)"/>'
        '<rect width="1600" height="1000" fill="url(#dawnGlow)"/>'
        '<polygon points="0,710 210,605 430,665 690,540 940,630 1240,565 1600,660 1600,1000 0,1000" '
        'fill="#101D2D" opacity="0.65"/>'
        '<polygon points="-60,920 490,465 775,335 905,332 1320,565 1660,760 1660,1000 -60,1000" '
        'fill="url(#shadowSlope)"/>'
        '<polygon points="-40,910 490,465 775,335 820,350 640,520 380,710 90,925" '
        'fill="url(#sunSlope)"/>'
        '<polygon points="775,335 838,334 742,475 618,592 515,642 662,482" '
        'fill="#DF9962" opacity="0.24"/>'
        '<polygon points="838,334 905,332 1060,445 965,495 885,418 820,492 768,455" '
        'fill="url(#snowVein)"/>'
        '<polygon points="915,350 1165,505 1335,635 1185,610 1030,495 945,425" '
        'fill="url(#snowVein)" opacity="0.72"/>'
        '<polygon points="0,840 310,735 595,805 920,715 1290,785 1600,725 1600,1000 0,1000" '
        'fill="#09111B" opacity="0.82"/>'
        '<rect y="560" width="1600" height="440" fill="url(#bottomMist)"/>'
        "</svg>"
    )
    return f'url("data:image/svg+xml,{quote(svg)}")'


# ---------------------------------------------------------------------------
# 2. 전역 글래스모피즘 CSS 및 좌측 아이콘 레일 스타일 주입
# ---------------------------------------------------------------------------


def inject_global_glass_css(
    active_nav_key: str = "home",
    active_unit_mode: str = "km",
    active_env_mode: str = "indoor",
    show_rail: bool = True,
    nav_labels: dict[str, str] | None = None,
) -> None:
    """레퍼런스 대시보드 기준 다크 마운틴 배경, 글래스모피즘 표면, Pretendard, 좌측 레일 CSS를 주입한다."""
    bg_uri = _build_alpine_dawn_bg_data_uri()
    labels = nav_labels or {
        "home": "홈 대시보드",
        "analysis": "파워·부하 분석",
        "zones": "훈련 처방",
        "sim": "W·kg 업힐 시뮬레이터",
        "logs": "라이딩 로그",
        "sync": "데이터 업로드·연동",
        "admin": "관리자",
    }

    rail_icon_rules: list[str] = []
    for nav_key in ("home", "analysis", "zones", "sim", "logs", "sync", "admin"):
        mask_uri = get_svg_mask_data_uri(nav_key)
        safe_lbl = labels.get(nav_key, nav_key).replace('"', "'")
        rail_icon_rules.append(
            f'.st-key-rail_btn_{nav_key} button {{ --rail-label: "{safe_lbl}"; }}\n'
            f".st-key-rail_btn_{nav_key} button::before {{ -webkit-mask-image: {mask_uri} !important; mask-image: {mask_uri} !important; }}"
        )

    refresh_mask = get_svg_mask_data_uri("refresh")
    container_max_width = "1320px" if show_rail else "540px"
    top_pad = "72px" if show_rail else "3.2rem"

    css = f"""
<style>
@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css');

:root {{
    --glass-bg: rgba(24, 34, 48, 0.72);
    --glass-bg-hover: rgba(30, 42, 58, 0.80);
    --glass-border: rgba(255, 255, 255, 0.10);
    --glass-border-strong: rgba(255, 255, 255, 0.18);
    --text-primary: #F8FAFC;
    --text-secondary: #94A3B8;
    --text-caption: #64748B;
    --accent-green: #4ADE80;
    --accent-donut: #5CE65C;
    --accent-emerald: #34D399;
    --accent-coral: #FB7185;
    --accent-indigo: #818CF8;
    --accent-amber: #FBBF24;
}}

*, *::before, *::after {{
    box-sizing: border-box;
}}

html, body {{
    background-color: #09101A !important;
    color-scheme: dark !important;
    max-width: 100% !important;
    overflow-x: clip !important;
}}

html, body, .stApp, [data-testid="stApp"], [class*="css"] {{
    font-family: 'Pretendard Variable', 'Pretendard', -apple-system, BlinkMacSystemFont, 'Malgun Gothic', sans-serif !important;
    color: var(--text-primary) !important;
}}

/* 한글 세로 쪼개짐(한 글자 단위 줄바꿈) 전역 방지 */
.stApp p,
.stApp span,
.stApp div,
.stApp label,
.stApp h1,
.stApp h2,
.stApp h3,
.stApp h4,
.stApp h5,
.stApp h6,
.stApp li,
.stApp summary,
.stApp button {{
    word-break: keep-all;
    overflow-wrap: break-word;
}}

/* 스타일 전용 stHtml 컨테이너 여백 제거 */
div[data-testid="stElementContainer"]:has(> div[data-testid="stHtml"] > style) {{
    display: none !important;
    margin: 0 !important;
    padding: 0 !important;
}}

/* 모든 숫자 요소에 고정폭 숫자 정렬 적용 */
.tabular-nums,
[data-testid="stMetricValue"],
[data-testid="stMetricDelta"],
[data-testid="stDataFrame"],
table, td, th, input[type="number"] {{
    font-variant-numeric: tabular-nums !important;
}}

/* Streamlit 1.67 기본 상단 헤더 투명화·최소화 및 불필요 크롬 제거 */
header[data-testid="stHeader"],
header[data-testid="stAppHeader"],
div[data-testid="stAppHeader"] {{
    background: transparent !important;
    background-color: transparent !important;
    height: 0 !important;
    min-height: 0 !important;
    max-height: 0 !important;
    padding: 0 !important;
    margin: 0 !important;
    border: none !important;
    pointer-events: none !important;
    display: none !important;
    visibility: hidden !important;
}}

div[data-testid="stToolbar"],
div[data-testid="stAppToolbar"],
div[data-testid="stAppDeployButton"],
.stDeployButton,
button[data-testid="manage-app-button"],
div[data-testid="manage-app-button"],
a[class*="viewerBadge"],
div[class*="viewerBadge"],
span[class*="viewerBadge"],
div[class*="_profileContainer"],
div[class*="_profilePreview"],
div[data-testid="stDecoration"],
div[data-testid="stStatusWidget"],
div[data-testid="stMainMenu"],
#MainMenu,
footer,
section[data-testid="stSidebar"],
div[data-testid="stExpandSidebarButton"],
div[data-testid="stSidebarCollapseButton"],
div[data-testid="collapsedControl"],
div[data-testid="stSidebarCollapsedControl"] {{
    display: none !important;
    visibility: hidden !important;
}}

/* 다크 산악 여명 배경 고정 레이어 + 루트/메인 래퍼 가로 넘침 원천 차단 */
.stApp,
div[data-testid="stApp"] {{
    background-color: #09101A !important;
    background-image:
        linear-gradient(180deg, rgba(10, 18, 29, 0.36) 0%, rgba(9, 15, 24, 0.50) 55%, rgba(7, 11, 18, 0.80) 100%),
        {bg_uri} !important;
    background-attachment: fixed !important;
    background-size: cover !important;
    background-position: center center !important;
    background-repeat: no-repeat !important;
    color: var(--text-primary) !important;
    max-width: 100% !important;
    overflow-x: clip !important;
}}

div[data-testid="stAppViewContainer"],
section[data-testid="stMain"],
div[data-testid="stMain"],
div[data-testid="stBottomBlockContainer"],
.main {{
    background: transparent !important;
    background-color: transparent !important;
    max-width: 100% !important;
    overflow-x: clip !important;
}}

div[data-testid="stHorizontalBlock"],
div[data-testid="stColumn"],
div[data-testid="stVerticalBlock"],
div[data-testid="stElementContainer"],
div[data-testid="stLayoutWrapper"],
div[data-testid="stMarkdownContainer"],
div[data-testid="stHtml"] {{
    min-width: 0 !important;
    max-width: 100% !important;
    box-sizing: border-box !important;
}}

div[data-testid="stPlotlyChart"],
div[data-testid="stVegaLiteChart"],
div[data-testid="stDataFrame"],
div[data-testid="stCode"],
pre {{
    max-width: 100% !important;
    min-width: 0 !important;
    overflow-x: auto !important;
}}

/* Plotly 우측 상단 툴바 및 Vega 액션 메뉴가 차트 제목과 겹치지 않도록 숨김 + vega-embed 우측 38px 여백 제거 */
.js-plotly-plot .plotly .modebar,
.modebar-container,
div[data-testid="stVegaLiteChart"] details {{
    display: none !important;
}}
div[data-testid="stVegaLiteChart"] .vega-embed,
div[data-testid="stVegaLiteChart"] .vega-embed.has-actions {{
    padding-left: 0 !important;
    padding-right: 0 !important;
    width: 100% !important;
}}

/* 데스크톱 수평 폼 버튼 정렬 보조 스페이서 */
.desktop-align-spacer {{
    height: 28px;
}}

/* 메인 콘텐츠 영역: 좌측 레일 여백 완전 제거(전체 가로폭 사용) + 상단 바(72px) & 하단 Manage app(64px) 여백 확보 */
div[data-testid="stMainBlockContainer"],
.block-container {{
    width: 100% !important;
    max-width: {container_max_width} !important;
    margin: 0 auto !important;
    padding-top: {top_pad} !important;
    padding-bottom: calc(64px + env(safe-area-inset-bottom, 0px)) !important;
    padding-left: 1.8rem !important;
    padding-right: 1.8rem !important;
    overflow-x: clip !important;
    box-sizing: border-box !important;
}}

/* 고정 상단 네비게이션 바가 빠져나간 문서 플로우 빈 래퍼 높이 제거 */
div[data-testid="stLayoutWrapper"]:has(> .st-key-rail_nav_shell) {{
    height: 0 !important;
    min-height: 0 !important;
    margin: -1rem 0 0 0 !important;
    padding: 0 !important;
    overflow: visible !important;
}}

/* -----------------------------------------------------------------------
   최상단 고정 가로형 캡슐 네비게이션 바 (Top Fixed Capsule Navigation Bar)
   ----------------------------------------------------------------------- */
.st-key-rail_nav_shell {{
    position: fixed !important;
    top: 8px !important;
    left: 12px !important;
    right: 12px !important;
    bottom: auto !important;
    width: auto !important;
    min-width: 0 !important;
    max-width: 1280px !important;
    margin: 0 auto !important;
    height: 52px !important;
    min-height: 52px !important;
    max-height: 52px !important;
    z-index: 1000 !important;
    border-radius: 26px !important;
    background: rgba(14, 22, 34, 0.82) !important;
    backdrop-filter: blur(20px) !important;
    -webkit-backdrop-filter: blur(20px) !important;
    border: 1px solid rgba(255, 255, 255, 0.13) !important;
    box-shadow: 0 10px 28px rgba(4, 9, 18, 0.44), inset 0 1px 0 rgba(255, 255, 255, 0.06) !important;
    padding: 0 12px !important;
    display: flex !important;
    flex-direction: row !important;
    align-items: center !important;
    justify-content: space-between !important;
    gap: 4px !important;
    flex-wrap: nowrap !important;
    overflow-x: auto !important;
    overflow-y: hidden !important;
    scrollbar-width: none !important;
    -ms-overflow-style: none !important;
}}
.st-key-rail_nav_shell::-webkit-scrollbar {{
    display: none !important;
    width: 0 !important;
    height: 0 !important;
}}

.st-key-rail_nav_shell > div,
.st-key-rail_nav_shell [data-testid="stElementContainer"],
.st-key-rail_nav_shell [data-testid="stMarkdownContainer"],
.st-key-rail_nav_shell [data-testid="stButton"],
.st-key-rail_nav_shell .stButton {{
    width: auto !important;
    min-width: 0 !important;
    max-width: none !important;
    flex: 0 0 auto !important;
    margin: 0 !important;
    padding: 0 !important;
    display: flex !important;
    flex-direction: row !important;
    justify-content: center !important;
    align-items: center !important;
}}

/* 좌측 오늘 일자 배지 (36x36 균형 크기) */
.rail-day-badge {{
    width: 36px;
    height: 36px;
    border-radius: 12px;
    background: #F8FAFC;
    color: #0F172A;
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    box-shadow: 0 4px 12px rgba(0, 0, 0, 0.28);
    margin: 0;
    flex-shrink: 0;
    user-select: none;
}}
.rail-day-slot {{
    width: 13px;
    height: 2.5px;
    border-radius: 99px;
    background: #64748B;
    margin-bottom: 2px;
}}
.rail-day-num {{
    font-size: 13px;
    font-weight: 800;
    line-height: 1.05;
    letter-spacing: -0.03em;
    color: #0F172A;
    font-variant-numeric: tabular-nums;
}}

/* 상단 바 아이콘 버튼 공통 (38x38 · 인접 아이콘과 절대 겹치지 않는 원형 하이라이트) */
.st-key-rail_nav_shell button {{
    width: 38px !important;
    height: 38px !important;
    min-width: 38px !important;
    min-height: 38px !important;
    max-width: 38px !important;
    max-height: 38px !important;
    padding: 0 !important;
    margin: 0 !important;
    border-radius: 999px !important;
    background: transparent !important;
    border: 1px solid transparent !important;
    box-shadow: none !important;
    display: flex !important;
    align-items: center !important;
    justify-content: center !important;
    position: relative !important;
    flex-shrink: 0 !important;
    transition: background 0.16s ease, transform 0.14s ease, box-shadow 0.16s ease !important;
}}
.st-key-rail_nav_shell button > * {{
    display: none !important;
}}
.st-key-rail_nav_shell button::before {{
    content: "" !important;
    display: block !important;
    width: 20px !important;
    height: 20px !important;
    background-color: #94A3B8 !important;
    -webkit-mask-repeat: no-repeat !important;
    mask-repeat: no-repeat !important;
    -webkit-mask-position: center !important;
    mask-position: center !important;
    -webkit-mask-size: 20px 20px !important;
    mask-size: 20px 20px !important;
    transition: background-color 0.16s ease !important;
}}
.st-key-rail_nav_shell button:hover {{
    background: rgba(255, 255, 255, 0.09) !important;
}}
.st-key-rail_nav_shell button:hover::before {{
    background-color: #F8FAFC !important;
}}

{chr(10).join(rail_icon_rules)}

/* 현재 활성 메뉴: 흰색 원형 솔리드 배경 + 다크 아이콘 */
.st-key-rail_btn_{active_nav_key} button,
.st-key-rail_btn_{active_nav_key} button:hover,
.st-key-rail_btn_{active_nav_key} button:focus {{
    background: #FFFFFF !important;
    border-color: #FFFFFF !important;
    box-shadow: 0 4px 16px rgba(0, 0, 0, 0.36) !important;
}}
.st-key-rail_btn_{active_nav_key} button::before,
.st-key-rail_btn_{active_nav_key} button:hover::before {{
    background-color: #0F172A !important;
}}

/* -----------------------------------------------------------------------
   글래스모피즘 카드 표면 & 2x2 벤토 그리드 컨테이너
   ----------------------------------------------------------------------- */
.st-key-bento_card_1,
.st-key-bento_card_2,
.st-key-bento_card_3,
.st-key-bento_card_4,
.glass-card,
div[data-testid="stVerticalBlockBorderWrapper"] {{
    background: var(--glass-bg) !important;
    backdrop-filter: blur(18px) !important;
    -webkit-backdrop-filter: blur(18px) !important;
    border: 1px solid var(--glass-border) !important;
    border-radius: 18px !important;
    padding: 22px 24px !important;
    box-shadow: 0 14px 36px rgba(4, 9, 18, 0.34), inset 0 1px 0 rgba(255, 255, 255, 0.05) !important;
    width: 100% !important;
    max-width: 100% !important;
    min-width: 0 !important;
    overflow: hidden !important;
    box-sizing: border-box !important;
}}

div[data-testid="stHorizontalBlock"]:has(.st-key-bento_card_1),
div[data-testid="stHorizontalBlock"]:has(.st-key-bento_card_3) {{
    align-items: stretch !important;
    gap: 18px !important;
}}

div[data-testid="stColumn"]:has(.st-key-bento_card_1),
div[data-testid="stColumn"]:has(.st-key-bento_card_2),
div[data-testid="stColumn"]:has(.st-key-bento_card_3),
div[data-testid="stColumn"]:has(.st-key-bento_card_4) {{
    display: flex !important;
    flex-direction: column !important;
}}

.st-key-bento_card_1,
.st-key-bento_card_2,
.st-key-bento_card_3,
.st-key-bento_card_4 {{
    flex: 1 1 auto !important;
    height: 100% !important;
    display: flex !important;
    flex-direction: column !important;
    justify-content: space-between !important;
}}

.st-key-bento_card_2 > div {{
    gap: 10px !important;
}}

/* 일반 Streamlit 버튼 글래스 스타일 (레일 및 알약 토글 외 기본 버튼) */
div[data-testid="stButton"] > button {{
    border-radius: 12px !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
    border: 1px solid rgba(255, 255, 255, 0.14) !important;
    background: rgba(24, 34, 48, 0.78) !important;
    color: #E2E8F0 !important;
    transition: all 0.16s ease !important;
}}
div[data-testid="stButton"] > button div,
div[data-testid="stButton"] > button p,
div[data-testid="stButton"] > button span {{
    color: #E2E8F0 !important;
}}
div[data-testid="stButton"] > button:hover {{
    background: rgba(38, 52, 72, 0.90) !important;
    border-color: rgba(255, 255, 255, 0.26) !important;
    color: #FFFFFF !important;
}}
div[data-testid="stButton"] > button:hover div,
div[data-testid="stButton"] > button:hover p,
div[data-testid="stButton"] > button:hover span {{
    color: #FFFFFF !important;
}}
div[data-testid="stButton"] > button[kind="primary"],
div[data-testid="stButton"] > button[data-testid="stBaseButton-primary"],
div[data-testid="stFormSubmitButton"] > button[kind="primary"],
div[data-testid="stFormSubmitButton"] > button {{
    background: linear-gradient(135deg, rgba(74, 222, 128, 0.22) 0%, rgba(52, 211, 153, 0.14) 100%) !important;
    border: 1px solid rgba(74, 222, 128, 0.48) !important;
    color: #F8FAFC !important;
    font-weight: 700 !important;
    border-radius: 12px !important;
}}
div[data-testid="stButton"] > button[kind="primary"]:hover,
div[data-testid="stFormSubmitButton"] > button:hover {{
    background: linear-gradient(135deg, rgba(74, 222, 128, 0.34) 0%, rgba(52, 211, 153, 0.22) 100%) !important;
    border-color: rgba(74, 222, 128, 0.72) !important;
}}
div[data-testid="stLinkButton"] > a {{
    background: rgba(24, 34, 48, 0.80) !important;
    border: 1px solid rgba(251, 113, 133, 0.45) !important;
    color: #F8FAFC !important;
    border-radius: 12px !important;
    font-weight: 700 !important;
}}

/* 상단 히어로 메타 바: 알약형 새로고침 버튼 & 뷰/단위 토글 바 */
.hero-meta-date {{
    font-size: 0.83rem;
    font-weight: 500;
    color: #94A3B8;
    letter-spacing: -0.01em;
    font-variant-numeric: tabular-nums;
    padding: 4px 0;
}}

.st-key-btn_hero_refresh button {{
    border-radius: 999px !important;
    height: 35px !important;
    min-height: 35px !important;
    padding: 0 15px !important;
    background: rgba(24, 34, 48, 0.78) !important;
    backdrop-filter: blur(14px) !important;
    border: 1px solid rgba(255, 255, 255, 0.16) !important;
    color: #F1F5F9 !important;
    font-size: 0.80rem !important;
    font-weight: 600 !important;
    display: inline-flex !important;
    align-items: center !important;
    justify-content: center !important;
    gap: 7px !important;
    white-space: nowrap !important;
}}
.st-key-btn_hero_refresh button div,
.st-key-btn_hero_refresh button p,
.st-key-btn_hero_refresh button span {{
    color: #F1F5F9 !important;
}}
.st-key-btn_hero_refresh button::before {{
    content: "" !important;
    display: inline-block !important;
    width: 13px !important;
    height: 13px !important;
    background-color: #E2E8F0 !important;
    -webkit-mask: {refresh_mask} no-repeat center / contain !important;
    mask: {refresh_mask} no-repeat center / contain !important;
    flex-shrink: 0 !important;
}}
.st-key-btn_hero_refresh button:hover {{
    background: rgba(36, 50, 68, 0.90) !important;
    border-color: rgba(255, 255, 255, 0.28) !important;
}}

.st-key-hero_unit_toggle {{
    width: 100% !important;
    max-width: 100% !important;
    background: rgba(18, 28, 42, 0.82) !important;
    backdrop-filter: blur(14px) !important;
    border: 1px solid rgba(255, 255, 255, 0.16) !important;
    border-radius: 999px !important;
    padding: 3px !important;
    overflow: hidden !important;
}}
.st-key-hero_unit_toggle div[data-testid="stHorizontalBlock"] {{
    display: grid !important;
    grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
    gap: 3px !important;
    align-items: center !important;
    width: 100% !important;
}}
.st-key-hero_unit_toggle div[data-testid="stColumn"] {{
    width: 100% !important;
    min-width: 0 !important;
    max-width: 100% !important;
    flex: unset !important;
}}
.st-key-hero_unit_toggle button {{
    width: 100% !important;
    min-width: 0 !important;
    border-radius: 999px !important;
    height: 30px !important;
    min-height: 30px !important;
    padding: 0 6px !important;
    font-size: 0.77rem !important;
    font-weight: 600 !important;
    background: transparent !important;
    border: none !important;
    color: #E2E8F0 !important;
    box-shadow: none !important;
    white-space: nowrap !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
}}
.st-key-hero_unit_toggle button div,
.st-key-hero_unit_toggle button p,
.st-key-hero_unit_toggle button span {{
    font-size: 0.77rem !important;
    font-weight: 600 !important;
    color: #E2E8F0 !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
    white-space: nowrap !important;
}}
.st-key-hero_unit_toggle button:hover {{
    background: rgba(255, 255, 255, 0.08) !important;
}}
.st-key-hero_unit_toggle button:hover div,
.st-key-hero_unit_toggle button:hover p,
.st-key-hero_unit_toggle button:hover span {{
    color: #FFFFFF !important;
}}
.st-key-unit_btn_{active_unit_mode} button,
.st-key-unit_btn_{active_unit_mode} button:hover {{
    background: #FFFFFF !important;
    color: #0F172A !important;
    font-weight: 700 !important;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.24) !important;
}}
.st-key-unit_btn_{active_unit_mode} button div,
.st-key-unit_btn_{active_unit_mode} button p,
.st-key-unit_btn_{active_unit_mode} button span,
.st-key-unit_btn_{active_unit_mode} button:hover div,
.st-key-unit_btn_{active_unit_mode} button:hover p,
.st-key-unit_btn_{active_unit_mode} button:hover span {{
    color: #0F172A !important;
    font-weight: 700 !important;
}}

/* 우상단 추천 훈련 카드 내 실내 / 야외 2열 균등 알약 토글 및 분석 서브탭 토글 */
.st-key-workout_env_toggle {{
    width: 100% !important;
    max-width: 216px !important;
}}
.st-key-analysis_sub_toggle {{
    width: 100% !important;
    max-width: 360px !important;
}}
.st-key-workout_env_toggle div[data-testid="stHorizontalBlock"],
.st-key-analysis_sub_toggle div[data-testid="stHorizontalBlock"] {{
    display: grid !important;
    grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
    gap: 8px !important;
    align-items: center !important;
    width: 100% !important;
}}
.st-key-workout_env_toggle div[data-testid="stColumn"],
.st-key-analysis_sub_toggle div[data-testid="stColumn"] {{
    width: 100% !important;
    min-width: 0 !important;
    max-width: 100% !important;
    flex: unset !important;
}}
.st-key-workout_env_toggle button {{
    width: 100% !important;
    min-width: 0 !important;
    border-radius: 999px !important;
    height: 33px !important;
    min-height: 33px !important;
    padding: 0 10px !important;
    font-size: 0.82rem !important;
    font-weight: 600 !important;
    background: rgba(255, 255, 255, 0.07) !important;
    border: 1px solid rgba(255, 255, 255, 0.14) !important;
    color: #E2E8F0 !important;
    box-shadow: none !important;
    white-space: nowrap !important;
    overflow: hidden !important;
    text-overflow: ellipsis !important;
}}
.st-key-workout_env_toggle button div,
.st-key-workout_env_toggle button p,
.st-key-workout_env_toggle button span {{
    font-size: 0.82rem !important;
    font-weight: 600 !important;
    color: #E2E8F0 !important;
}}
.st-key-workout_env_toggle button:hover {{
    background: rgba(255, 255, 255, 0.13) !important;
}}
.st-key-workout_env_toggle button:hover div,
.st-key-workout_env_toggle button:hover p,
.st-key-workout_env_toggle button:hover span {{
    color: #FFFFFF !important;
}}
.st-key-env_btn_{active_env_mode} button,
.st-key-env_btn_{active_env_mode} button:hover {{
    background: #FFFFFF !important;
    border-color: #FFFFFF !important;
    color: #0F172A !important;
    font-weight: 700 !important;
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.24) !important;
}}
.st-key-env_btn_{active_env_mode} button div,
.st-key-env_btn_{active_env_mode} button p,
.st-key-env_btn_{active_env_mode} button span,
.st-key-env_btn_{active_env_mode} button:hover div,
.st-key-env_btn_{active_env_mode} button:hover p,
.st-key-env_btn_{active_env_mode} button:hover span {{
    color: #0F172A !important;
    font-weight: 700 !important;
}}

/* 히어로 코칭 헤드라인 & 인라인 요약 줄 */
.hero-header-wrap {{
    margin: 4px 0 18px 0;
}}
div[data-testid="stMarkdownContainer"] h1.hero-headline,
.hero-headline {{
    margin: 0 0 9px 0 !important;
    padding: 0 !important;
    font-size: clamp(1.36rem, 2.3vw, 1.82rem) !important;
    line-height: 1.34 !important;
    letter-spacing: -0.025em !important;
    word-break: keep-all !important;
}}
.hero-hl-strong {{
    color: #FFFFFF;
    font-weight: 700;
}}
.hero-hl-muted {{
    color: #94A3B8;
    font-weight: 500;
}}
.hero-inline-summary {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px 10px;
    font-size: 0.85rem;
    color: #94A3B8;
    font-variant-numeric: tabular-nums;
}}
.hero-inline-summary b {{
    color: #E2E8F0;
    font-weight: 600;
}}
.hero-sep {{
    color: rgba(148, 163, 184, 0.42);
}}

/* 벤토 카드 내부 타이포그래피 & 배지 */
.bc-header {{
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 6px 8px;
    margin-bottom: 14px;
    min-width: 0;
}}
.bc-title {{
    font-size: 0.90rem;
    font-weight: 700;
    color: #E2E8F0;
    letter-spacing: -0.01em;
    min-width: 110px;
    flex: 1 1 auto;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.bc-pill {{
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.74rem;
    font-weight: 600;
    line-height: 1.35;
    white-space: nowrap;
    max-width: 100%;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.bc-pill-green {{
    background: rgba(74, 222, 128, 0.14);
    border: 1px solid rgba(74, 222, 128, 0.36);
    color: #4ADE80;
}}
.bc-pill-amber {{
    background: rgba(251, 191, 36, 0.14);
    border: 1px solid rgba(251, 191, 36, 0.36);
    color: #FBBF24;
}}
.bc-pill-coral {{
    background: rgba(251, 113, 133, 0.14);
    border: 1px solid rgba(251, 113, 133, 0.36);
    color: #FB7185;
}}
.bc-pill-slate {{
    background: rgba(148, 163, 184, 0.13);
    border: 1px solid rgba(255, 255, 255, 0.14);
    color: #CBD5E1;
}}
.bc-pill-indigo {{
    background: rgba(129, 140, 248, 0.15);
    border: 1px solid rgba(129, 140, 248, 0.38);
    color: #A5B4FC;
}}

/* 좌상단 카드: 도넛 게이지 & 구간 범례 */
.readiness-gauge-row {{
    display: grid;
    grid-template-columns: minmax(0, 0.95fr) minmax(0, 1.05fr);
    align-items: center;
    gap: 12px;
    margin: 6px 0 20px 0;
    min-width: 0;
}}
.readiness-legend {{
    display: flex;
    flex-direction: column;
    gap: 6px;
    min-width: 0;
}}
.legend-tier {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 4px 10px;
    border-radius: 999px;
    font-size: 0.78rem;
    color: #94A3B8;
    border: 1px solid transparent;
    font-variant-numeric: tabular-nums;
    min-width: 0;
}}
.legend-tier-active {{
    color: #F8FAFC;
    font-weight: 700;
    background: rgba(92, 230, 92, 0.10);
    border: 1px solid rgba(92, 230, 92, 0.55);
}}
.legend-note {{
    font-size: 0.73rem;
    color: #64748B;
    padding-left: 10px;
    margin-top: 3px;
}}
.donut-wrap {{
    display: flex;
    align-items: center;
    justify-content: center;
    min-width: 0;
    width: 100%;
}}
.donut-svg {{
    width: 100%;
    max-width: 162px;
    height: auto;
    display: block;
}}

/* 좌상단 카드: 4행 양방향 기준선 수평 레인지 바 */
.range-bars-stack {{
    display: flex;
    flex-direction: column;
    gap: 15px;
    margin: 8px 0 18px 0;
}}
.range-bar-item {{
    display: flex;
    flex-direction: column;
    gap: 6px;
}}
.range-bar-head {{
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    font-size: 0.80rem;
}}
.range-bar-label {{
    color: #CBD5E1;
    font-weight: 500;
}}
.range-bar-val {{
    color: #F8FAFC;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
}}
.range-track {{
    position: relative;
    height: 6px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.09);
    overflow: visible;
}}
.range-center-tick {{
    position: absolute;
    left: 50%;
    top: -3px;
    width: 1.5px;
    height: 12px;
    background: rgba(255, 255, 255, 0.34);
    transform: translateX(-50%);
    z-index: 2;
}}
.range-fill {{
    position: absolute;
    top: 0;
    height: 6px;
    border-radius: 999px;
    z-index: 1;
}}

/* 우상단 카드: 코칭 기준 박스, 워크아웃 SVG 블록, 스펙 & 판정표 */
.rx-basis-box {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 9px 14px;
    border-radius: 11px;
    background: rgba(255, 255, 255, 0.045);
    border: 1px solid rgba(255, 255, 255, 0.11);
    color: #E2E8F0;
    font-size: 0.82rem;
    font-weight: 600;
    margin-bottom: 2px;
}}
.rx-workout-title {{
    font-size: 1.24rem;
    font-weight: 700;
    color: #F8FAFC;
    letter-spacing: -0.02em;
    margin: 4px 0 2px 0;
}}
.rx-workout-sub {{
    font-size: 0.78rem;
    color: #94A3B8;
    margin-bottom: 10px;
}}
.rx-ftp-caption {{
    font-size: 0.73rem;
    color: #94A3B8;
    font-variant-numeric: tabular-nums;
    margin-bottom: 3px;
}}
.rx-svg-wrap {{
    width: 100%;
    max-width: 100%;
    overflow: hidden;
    margin-bottom: 12px;
}}
.workout-blocks-svg {{
    width: 100%;
    max-width: 100%;
    height: auto;
    display: block;
}}
.rx-spec-grid {{
    display: flex;
    flex-direction: column;
    gap: 6px;
    padding-bottom: 12px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.08);
    margin-bottom: 11px;
    min-width: 0;
}}
.rx-spec-row {{
    display: grid;
    grid-template-columns: 78px minmax(0, 1fr);
    align-items: baseline;
    gap: 8px;
    font-size: 0.81rem;
    min-width: 0;
}}
.rx-spec-key {{
    color: #94A3B8;
    min-width: 72px;
    white-space: nowrap;
    word-break: keep-all;
}}
.rx-spec-val {{
    color: #F8FAFC;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    min-width: 0;
    word-break: keep-all;
    overflow-wrap: break-word;
}}

.rx-judge-list {{
    display: flex;
    flex-direction: column;
    gap: 8px;
    margin-bottom: 12px;
    min-width: 0;
}}
.rx-judge-row {{
    display: grid;
    grid-template-columns: minmax(108px, 1.2fr) minmax(0, 1fr) auto;
    align-items: center;
    gap: 6px 8px;
    font-size: 0.79rem;
    padding-bottom: 6px;
    border-bottom: 1px solid rgba(255, 255, 255, 0.045);
    min-width: 0;
}}
.rx-judge-name {{
    color: #CBD5E1;
    min-width: 100px;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.rx-judge-metric {{
    color: #F8FAFC;
    text-align: right;
    font-variant-numeric: tabular-nums;
    min-width: 0;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.rx-judge-range {{
    color: #64748B;
    font-size: 0.72rem;
    margin-left: 5px;
}}
.rx-judge-ok {{
    color: #4ADE80;
    font-weight: 700;
    font-size: 0.76rem;
    text-align: right;
    white-space: nowrap;
    flex-shrink: 0;
}}
.rx-judge-warn {{
    color: #FBBF24;
    font-weight: 700;
    font-size: 0.76rem;
    text-align: right;
    white-space: nowrap;
    flex-shrink: 0;
}}
.rx-note-text {{
    font-size: 0.78rem;
    line-height: 1.5;
    color: #94A3B8;
    margin-bottom: 8px;
}}
details.rx-details {{
    margin: 6px 0 10px 0;
}}
details.rx-details > summary {{
    list-style: none;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-size: 0.79rem;
    font-weight: 600;
    color: #CBD5E1;
    user-select: none;
}}
details.rx-details > summary::-webkit-details-marker {{
    display: none;
}}
details.rx-details > summary svg {{
    transition: transform 0.16s ease;
}}
details.rx-details[open] > summary svg {{
    transform: rotate(90deg);
}}
.rx-details-body {{
    margin-top: 7px;
    padding: 9px 12px;
    border-radius: 10px;
    background: rgba(15, 23, 36, 0.55);
    border: 1px solid rgba(255, 255, 255, 0.07);
    font-size: 0.76rem;
    line-height: 1.55;
    color: #94A3B8;
}}

/* 하단 2개 카드: 대형 히어로 숫자 & 요약 리스트 / 3열 지표 */
.bc-hero-metric {{
    display: flex;
    align-items: baseline;
    gap: 6px;
    margin: 2px 0 3px 0;
}}
.bc-hero-num {{
    font-size: 2.55rem;
    font-weight: 500;
    line-height: 1.08;
    letter-spacing: -0.03em;
    color: #F8FAFC;
    font-variant-numeric: tabular-nums;
}}
.bc-hero-unit {{
    font-size: 1.0rem;
    font-weight: 500;
    color: #94A3B8;
}}
.bc-hero-sub {{
    font-size: 0.80rem;
    color: #94A3B8;
    margin-bottom: 16px;
    font-variant-numeric: tabular-nums;
}}
.bc-kv-list {{
    display: flex;
    flex-direction: column;
    gap: 9px;
    margin-bottom: 14px;
    min-width: 0;
}}
.bc-kv-row {{
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    justify-content: space-between;
    gap: 4px 10px;
    font-size: 0.81rem;
    min-width: 0;
}}
.bc-kv-key {{
    color: #94A3B8;
    flex: 1 1 145px;
    min-width: 130px;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.bc-kv-val {{
    color: #E2E8F0;
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    flex: 0 0 auto;
    margin-left: auto;
    text-align: right;
    white-space: nowrap;
}}

.recent-3col {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 8px;
    margin: 8px 0 16px 0;
    min-width: 0;
}}
.recent-3col > div {{
    min-width: 0;
}}
.recent-col-label {{
    font-size: 0.74rem;
    color: #94A3B8;
    margin-bottom: 4px;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.recent-col-val {{
    font-size: clamp(1.02rem, 3.2vw, 1.36rem);
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.2;
    font-variant-numeric: tabular-nums;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}}
.recent-col-coral {{
    color: #FB7185 !important;
}}

/* 공통 카드 푸터 (초록 점 + 데이터 출처 캡션 말줄임) */
.bc-footer {{
    border-top: 1px solid rgba(255, 255, 255, 0.07);
    padding-top: 10px;
    margin-top: auto;
    min-width: 0;
    width: 100%;
}}
.bc-footer-hint {{
    font-size: 0.77rem;
    color: #94A3B8;
    margin-bottom: 6px;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.bc-source-line {{
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 0.73rem;
    color: #64748B;
    line-height: 1.4;
    min-width: 0;
    width: 100%;
}}
.bc-source-line > span:last-child {{
    min-width: 0;
    flex: 1 1 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
}}
.ui-status-dot {{
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: #4ADE80;
    box-shadow: 0 0 8px rgba(74, 222, 128, 0.65);
    flex-shrink: 0;
}}

/* 서브페이지 공통 글래스 헤더 및 Streamlit 기본 위젯 글래스 톤 통일 */
.subpage-glass-header {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 12px;
    padding: 18px 22px;
    margin-bottom: 16px;
    border-radius: 18px;
    background: var(--glass-bg);
    backdrop-filter: blur(18px);
    -webkit-backdrop-filter: blur(18px);
    border: 1px solid var(--glass-border);
}}
.subpage-title-wrap {{
    display: flex;
    align-items: flex-start;
    gap: 12px;
    min-width: 0;
    flex: 1 1 220px;
}}
.subpage-title-wrap > div:last-child {{
    min-width: 0;
    flex: 1 1 auto;
}}
.subpage-icon-box {{
    width: 38px;
    height: 38px;
    border-radius: 11px;
    background: rgba(255, 255, 255, 0.07);
    border: 1px solid rgba(255, 255, 255, 0.12);
    display: flex;
    align-items: center;
    justify-content: center;
    color: #F8FAFC;
    flex-shrink: 0;
    margin-top: 1px;
}}
div[data-testid="stMarkdownContainer"] h2.subpage-title,
.subpage-title {{
    font-size: 1.15rem !important;
    font-weight: 700 !important;
    line-height: 1.32 !important;
    color: #F8FAFC !important;
    margin: 0 !important;
    padding: 0 !important;
    letter-spacing: -0.02em !important;
    word-break: keep-all !important;
    overflow-wrap: break-word !important;
}}
div[data-testid="stMarkdownContainer"] p.subpage-sub,
.subpage-sub {{
    font-size: 0.80rem !important;
    line-height: 1.42 !important;
    color: #94A3B8 !important;
    margin: 3px 0 0 0 !important;
    padding: 0 !important;
    word-break: keep-all !important;
    overflow-wrap: break-word !important;
}}

/* 4열 미니 요약 KPI 카드 그리드 & stMetric 숫자 잘림('3.', '2.', '6.', '2.') 원천 차단 */
.bento-kpi-4grid {{
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    gap: 12px;
    margin: 8px 0 16px 0;
    width: 100%;
    max-width: 100%;
    box-sizing: border-box;
}}

.st-key-sim_kpi_4col div[data-testid="stHorizontalBlock"],
.st-key-load_kpi_4col div[data-testid="stHorizontalBlock"],
.st-key-logs_kpi_4col div[data-testid="stHorizontalBlock"],
.st-key-csv_kpi_4col div[data-testid="stHorizontalBlock"],
.st-key-power_peaks_4col div[data-testid="stHorizontalBlock"] {{
    display: grid !important;
    grid-template-columns: repeat(4, minmax(0, 1fr)) !important;
    gap: 12px !important;
    align-items: stretch !important;
    width: 100% !important;
}}
.st-key-sim_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
.st-key-load_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
.st-key-logs_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
.st-key-csv_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
.st-key-power_peaks_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
    width: 100% !important;
    min-width: 0 !important;
    max-width: 100% !important;
    flex: unset !important;
}}

div[data-testid="stMetric"] {{
    background: rgba(24, 34, 48, 0.68) !important;
    backdrop-filter: blur(16px) !important;
    -webkit-backdrop-filter: blur(16px) !important;
    border: 1px solid rgba(255, 255, 255, 0.10) !important;
    border-radius: 16px !important;
    padding: 14px 16px !important;
    height: 100% !important;
    min-width: 0 !important;
}}
div[data-testid="stMetricLabel"],
div[data-testid="stMetricLabel"] > div,
div[data-testid="stMetricLabel"] p {{
    color: #94A3B8 !important;
    font-size: 0.80rem !important;
    line-height: 1.35 !important;
    white-space: normal !important;
    overflow: visible !important;
    text-overflow: clip !important;
    word-break: keep-all !important;
    overflow-wrap: break-word !important;
}}
div[data-testid="stMetricValue"],
div[data-testid="stMetricValue"] > div {{
    color: #F8FAFC !important;
    font-size: clamp(1.18rem, 2.0vw, 1.58rem) !important;
    font-weight: 700 !important;
    line-height: 1.25 !important;
    white-space: normal !important;
    overflow: visible !important;
    text-overflow: clip !important;
    word-break: keep-all !important;
    overflow-wrap: break-word !important;
}}
div[data-testid="stMetricDelta"],
div[data-testid="stMetricDelta"] > div {{
    font-size: 0.75rem !important;
    line-height: 1.3 !important;
    white-space: normal !important;
    overflow: visible !important;
    text-overflow: clip !important;
    word-break: keep-all !important;
    overflow-wrap: break-word !important;
}}

/* 남산·북악 클라이밍 타임 예측기 내부 3칸 서브 박스 (빈 기둥 현상 원천 방지) */
.climb-course-header {{
    margin-bottom: 14px;
}}
div[data-testid="stMarkdownContainer"] h4.climb-course-title,
.climb-course-title {{
    margin: 0 0 4px 0 !important;
    padding: 0 !important;
    font-size: 1.08rem !important;
    line-height: 1.3 !important;
    font-weight: 700 !important;
    color: #F8FAFC !important;
    letter-spacing: -0.02em !important;
    word-break: keep-all !important;
}}
.climb-course-sub {{
    font-size: 0.78rem;
    color: #94A3B8;
    font-variant-numeric: tabular-nums;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.climb-sub-grid {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 10px;
    width: 100%;
    min-width: 0;
}}
.climb-sub-box {{
    background: rgba(15, 23, 36, 0.62);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 14px;
    padding: 12px 13px;
    min-width: 0;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 4px;
}}
.climb-sub-label {{
    font-size: 0.76rem;
    font-weight: 600;
    color: #94A3B8;
    line-height: 1.3;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.climb-sub-value {{
    font-size: 1.18rem;
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.25;
    font-variant-numeric: tabular-nums;
    word-break: keep-all;
}}
.climb-sub-value.is-saved {{
    color: #4ADE80;
}}
.climb-sub-value.is-slower {{
    color: #FB7185;
}}
.climb-sub-delta {{
    font-size: 0.74rem;
    color: #CBD5E1;
    line-height: 1.3;
    font-variant-numeric: tabular-nums;
    word-break: keep-all;
    overflow-wrap: break-word;
}}
.climb-sub-delta.is-saved {{
    color: #4ADE80;
}}
.climb-sub-delta.is-slower {{
    color: #FB7185;
}}

/* 메인 대시보드 목표 현황 글래스 카드 & 진행률 바 */
.goal-glass-card {{
    margin: 4px 0 12px 0;
    padding: 18px 20px;
}}
.goal-glass-card-done {{
    border-color: rgba(74, 222, 128, 0.48) !important;
    box-shadow: 0 0 0 1px rgba(74, 222, 128, 0.20), 0 10px 28px rgba(15, 23, 42, 0.36) !important;
}}
.goal-title-row {{
    display: inline-flex;
    align-items: center;
    gap: 8px;
}}
.goal-kpi-3grid {{
    display: grid;
    grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px;
    margin-top: 12px;
    width: 100%;
    min-width: 0;
}}
.goal-kpi-box {{
    background: rgba(15, 23, 36, 0.58);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 14px;
    padding: 13px 14px;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 4px;
}}
.goal-kpi-box-done {{
    background: rgba(20, 83, 45, 0.20);
    border-color: rgba(74, 222, 128, 0.42);
}}
.goal-kpi-head {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 6px;
}}
.goal-kpi-label {{
    font-size: 0.77rem;
    font-weight: 600;
    color: #94A3B8;
    word-break: keep-all;
}}
.goal-kpi-pct {{
    display: inline-flex;
    align-items: center;
    gap: 4px;
    font-size: 0.75rem;
    font-weight: 700;
    color: #818CF8;
    font-variant-numeric: tabular-nums;
}}
.goal-kpi-pct-done {{
    color: #4ADE80;
}}
.goal-kpi-target {{
    font-size: 1.24rem;
    font-weight: 700;
    color: #F8FAFC;
    line-height: 1.25;
    font-variant-numeric: tabular-nums;
}}
.goal-kpi-current {{
    font-size: 0.75rem;
    color: #94A3B8;
    margin-bottom: 4px;
    font-variant-numeric: tabular-nums;
}}
.goal-progress-track {{
    width: 100%;
    height: 7px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.09);
    overflow: hidden;
    margin-bottom: 4px;
}}
.goal-progress-fill {{
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #6366F1 0%, #38BDF8 100%);
    transition: width 0.25s ease;
}}
.goal-progress-fill-done {{
    background: linear-gradient(90deg, #22C55E 0%, #5CE65C 100%);
}}
.goal-kpi-rem {{
    font-size: 0.76rem;
    font-weight: 600;
    color: #E2E8F0;
    font-variant-numeric: tabular-nums;
    word-break: keep-all;
}}
.goal-kpi-rem-done {{
    color: #4ADE80;
}}
.goal-empty-wrap {{
    margin-top: 8px;
    display: flex;
    flex-direction: column;
    gap: 5px;
}}
.goal-empty-headline {{
    font-size: 0.96rem;
    font-weight: 700;
    color: #F8FAFC;
    word-break: keep-all;
}}
.goal-empty-sub {{
    font-size: 0.80rem;
    color: #94A3B8;
    line-height: 1.45;
    word-break: keep-all;
}}

div[data-testid="stExpander"] {{
    background: rgba(24, 34, 48, 0.66) !important;
    backdrop-filter: blur(16px) !important;
    -webkit-backdrop-filter: blur(16px) !important;
    border: 1px solid rgba(255, 255, 255, 0.10) !important;
    border-radius: 16px !important;
    overflow: hidden !important;
}}
div[data-testid="stForm"] {{
    background: rgba(24, 34, 48, 0.72) !important;
    backdrop-filter: blur(18px) !important;
    -webkit-backdrop-filter: blur(18px) !important;
    border: 1px solid rgba(255, 255, 255, 0.10) !important;
    border-radius: 18px !important;
    padding: 20px 22px !important;
}}
section[data-testid="stFileUploaderDropzone"] {{
    background: rgba(15, 23, 36, 0.65) !important;
    border: 1px dashed rgba(255, 255, 255, 0.18) !important;
    border-radius: 14px !important;
}}

/* 브라우저 로컬스토리지에 라이트 테마가 캐시된 경우에도 다크 글래스 입력/탭/테두리 컨테이너 유지 */
div[data-baseweb="input"],
div[data-baseweb="base-input"],
div[data-baseweb="select"] > div,
textarea {{
    background-color: rgba(15, 23, 36, 0.78) !important;
    border-color: rgba(255, 255, 255, 0.14) !important;
    color: #F8FAFC !important;
}}
div[data-baseweb="input"] input,
div[data-baseweb="select"] span,
label[data-testid="stWidgetLabel"] p,
div[data-testid="stCaptionContainer"] p,
h1, h2, h3, h4, h5, h6 {{
    color: #F8FAFC !important;
}}
div[data-testid="stCaptionContainer"] p {{
    color: #94A3B8 !important;
}}
div[data-baseweb="tab-list"] {{
    background: rgba(15, 23, 36, 0.62) !important;
    border-radius: 12px !important;
    padding: 4px !important;
    gap: 4px !important;
}}
button[data-baseweb="tab"] {{
    color: #94A3B8 !important;
    border-radius: 9px !important;
}}
button[data-baseweb="tab"][aria-selected="true"] {{
    background: rgba(255, 255, 255, 0.10) !important;
    color: #F8FAFC !important;
}}

/* 관리자 활성 세션 행별 테이블 공통(데스크톱 포함) 간격 및 텍스트 넘침 방지 */
.st-key-admin_session_table hr {{
    margin: 8px 0 !important;
    border-color: rgba(255, 255, 255, 0.09) !important;
}}
.st-key-admin_session_table p,
.st-key-admin_session_table code {{
    overflow-wrap: anywhere !important;
    word-break: break-word !important;
    margin-bottom: 0 !important;
}}

/* -----------------------------------------------------------------------
   모바일·태블릿 레이아웃 일괄 전환 (@media (max-width: 768px))
   - 다단(2열/3열) 본문 카드 -> 1열 세로 스택 전환
   - 4열 미니 요약 카드 -> 2열 x 2행 그리드 전환
   - 세그먼트 알약 토글 -> 2열/3열 가로 유지
   ----------------------------------------------------------------------- */
@media (max-width: 768px) {{
    div[data-testid="stMainBlockContainer"],
    .block-container {{
        padding-top: {top_pad} !important;
        padding-left: 14px !important;
        padding-right: 14px !important;
        padding-bottom: calc(64px + env(safe-area-inset-bottom, 0px)) !important;
    }}
    .desktop-align-spacer {{
        display: none !important;
    }}
    .readiness-gauge-row {{
        grid-template-columns: minmax(0, 1fr);
    }}
    .goal-kpi-3grid {{
        grid-template-columns: minmax(0, 1fr);
        gap: 10px;
    }}

    /* 기본 다단 컬럼(2열 벤토, 남산·북악 2열, 필터·폼 등) -> 단일 컬럼 1열 스택 전환 */
    div[data-testid="stHorizontalBlock"] {{
        display: flex !important;
        flex-direction: column !important;
        flex-wrap: nowrap !important;
        gap: 12px !important;
        width: 100% !important;
    }}
    div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
        width: 100% !important;
        min-width: 100% !important;
        max-width: 100% !important;
        flex: 1 1 100% !important;
    }}

    /* 상단 4열 미니 요약 카드 -> 모바일 2열 x 2행 그리드 전환 */
    .bento-kpi-4grid {{
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 10px;
    }}
    .st-key-sim_kpi_4col div[data-testid="stHorizontalBlock"],
    .st-key-load_kpi_4col div[data-testid="stHorizontalBlock"],
    .st-key-logs_kpi_4col div[data-testid="stHorizontalBlock"],
    .st-key-csv_kpi_4col div[data-testid="stHorizontalBlock"],
    .st-key-power_peaks_4col div[data-testid="stHorizontalBlock"] {{
        display: grid !important;
        grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
        gap: 10px !important;
    }}
    .st-key-sim_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-load_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-logs_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-csv_kpi_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-power_peaks_4col div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
        width: 100% !important;
        min-width: 0 !important;
        max-width: 100% !important;
        flex: unset !important;
    }}

    /* 시뮬레이터 W/kg 5개 프리셋 버튼 -> 모바일 2열 그리드 + 5번째 리셋 버튼 전체 폭 */
    .st-key-sim_preset_grid div[data-testid="stHorizontalBlock"] {{
        display: grid !important;
        grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
        gap: 8px !important;
    }}
    .st-key-sim_preset_grid div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
        width: 100% !important;
        min-width: 0 !important;
        max-width: 100% !important;
        flex: unset !important;
    }}
    .st-key-sim_preset_grid div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"]:nth-child(5) {{
        grid-column: 1 / -1 !important;
    }}

    /* 알약형 세그먼트 토글(단위 3열 / 실내·야외 2열 / 분석 서브탭 2열) 가로 그리드 유지 */
    .st-key-hero_unit_toggle div[data-testid="stHorizontalBlock"] {{
        display: grid !important;
        grid-template-columns: repeat(3, minmax(0, 1fr)) !important;
        gap: 3px !important;
    }}
    .st-key-workout_env_toggle div[data-testid="stHorizontalBlock"],
    .st-key-analysis_sub_toggle div[data-testid="stHorizontalBlock"] {{
        display: grid !important;
        grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
        gap: 8px !important;
    }}
    .st-key-hero_unit_toggle div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-workout_env_toggle div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"],
    .st-key-analysis_sub_toggle div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
        width: 100% !important;
        min-width: 0 !important;
        max-width: 100% !important;
        flex: unset !important;
    }}

    /* 관리자 활성 세션 행별 테이블: 모바일에서도 4열 비율 유지 및 넘침 방지 */
    .st-key-admin_session_table div[data-testid="stHorizontalBlock"] {{
        display: grid !important;
        grid-template-columns: minmax(0, 2.2fr) minmax(0, 1.3fr) minmax(0, 1.3fr) minmax(0, 1.8fr) !important;
        align-items: center !important;
        gap: 8px !important;
        width: 100% !important;
    }}
    .st-key-admin_session_table div[data-testid="stHorizontalBlock"] > div[data-testid="stColumn"] {{
        width: 100% !important;
        min-width: 0 !important;
        max-width: 100% !important;
        flex: unset !important;
    }}
    .st-key-admin_session_table p,
    .st-key-admin_session_table code {{
        font-size: 0.82rem !important;
        overflow-wrap: anywhere !important;
        word-break: break-word !important;
        margin-bottom: 0 !important;
    }}
    .st-key-admin_session_table button {{
        min-height: 34px !important;
        padding: 4px 8px !important;
        font-size: 0.78rem !important;
    }}
    .st-key-admin_session_table hr {{
        margin: 8px 0 !important;
    }}

    div[data-testid="stMetric"] {{
        padding: 12px 13px !important;
    }}
    div[data-testid="stMetricValue"],
    div[data-testid="stMetricValue"] > div {{
        font-size: clamp(1.06rem, 4.1vw, 1.32rem) !important;
    }}
}}

/* 소형 모바일(520px 이하): 상단 캡슐 바 아이템(36px) 및 남산·북악 3칸 서브 박스(2+1단) 최적화 */
@media (max-width: 520px) {{
    .climb-sub-grid {{
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 8px;
    }}
    .climb-sub-box:nth-child(3) {{
        grid-column: 1 / -1;
    }}
}}

@media (max-width: 480px) {{
    div[data-testid="stMainBlockContainer"],
    .block-container {{
        padding-top: {top_pad} !important;
        padding-left: 12px !important;
        padding-right: 12px !important;
        padding-bottom: calc(64px + env(safe-area-inset-bottom, 0px)) !important;
    }}
    .st-key-rail_nav_shell {{
        top: 8px !important;
        left: 10px !important;
        right: 10px !important;
        padding: 0 8px !important;
        gap: 3px !important;
    }}
    .rail-day-badge {{
        width: 35px;
        height: 35px;
        border-radius: 11px;
    }}
    .rail-day-num {{
        font-size: 12.5px;
    }}
    .st-key-rail_nav_shell button {{
        width: 36px !important;
        height: 36px !important;
        min-width: 36px !important;
        min-height: 36px !important;
        max-width: 36px !important;
        max-height: 36px !important;
    }}
    .st-key-workout_env_toggle,
    .st-key-analysis_sub_toggle {{
        max-width: 100% !important;
    }}
    .st-key-hero_unit_toggle button,
    .st-key-hero_unit_toggle button div,
    .st-key-hero_unit_toggle button p,
    .st-key-hero_unit_toggle button span {{
        font-size: 0.75rem !important;
        padding: 0 4px !important;
    }}
    .st-key-admin_session_table div[data-testid="stHorizontalBlock"] {{
        grid-template-columns: minmax(0, 1.8fr) minmax(0, 1.0fr) minmax(0, 1.0fr) minmax(0, 1.9fr) !important;
        gap: 6px !important;
    }}
    .st-key-admin_session_table p,
    .st-key-admin_session_table code {{
        font-size: 0.75rem !important;
    }}
    .st-key-admin_session_table button,
    .st-key-admin_session_table button p {{
        font-size: 0.72rem !important;
        padding: 3px 5px !important;
        line-height: 1.2 !important;
    }}
    .hero-meta-date {{
        font-size: 0.77rem;
    }}
    div[data-testid="stMarkdownContainer"] h1.hero-headline,
    .hero-headline {{
        font-size: 1.20rem !important;
        line-height: 1.36 !important;
    }}
    .hero-inline-summary {{
        font-size: 0.78rem;
        gap: 4px 7px;
    }}
    .st-key-bento_card_1,
    .st-key-bento_card_2,
    .st-key-bento_card_3,
    .st-key-bento_card_4,
    .glass-card,
    div[data-testid="stForm"],
    div[data-testid="stVerticalBlockBorderWrapper"] {{
        padding: 16px 15px !important;
        border-radius: 16px !important;
    }}
    div[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stVegaLiteChart"]),
    div[data-testid="stVerticalBlockBorderWrapper"]:has([data-testid="stPlotlyChart"]) {{
        padding-left: 10px !important;
        padding-right: 10px !important;
    }}
    .donut-svg {{
        max-width: 148px;
    }}
    .bc-hero-num {{
        font-size: 2.05rem;
    }}
    .rx-workout-title {{
        font-size: 1.08rem;
    }}
    .recent-col-val {{
        font-size: 1.06rem;
    }}
    .rx-judge-row {{
        grid-template-columns: minmax(102px, 1.15fr) minmax(0, 1fr) auto;
        font-size: 0.76rem;
        gap: 4px 6px;
    }}
    .rx-judge-range {{
        display: block;
        margin-left: 0;
        font-size: 0.68rem;
        line-height: 1.25;
    }}
    .bc-kv-row {{
        font-size: 0.78rem;
        gap: 4px 8px;
    }}
    .subpage-glass-header {{
        padding: 14px 15px;
    }}
    div[data-testid="stMarkdownContainer"] h2.subpage-title,
    .subpage-title {{
        font-size: 1.02rem !important;
    }}
    div[data-testid="stMarkdownContainer"] p.subpage-sub,
    .subpage-sub {{
        font-size: 0.76rem !important;
    }}
}}
</style>
    """
    if hasattr(st, "html"):
        st.html(css.strip(), unsafe_allow_javascript=True)
    else:
        st.markdown(css, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 3. 한국어 조사 및 포맷 유틸리티
# ---------------------------------------------------------------------------


def _pick_object_particle(word: str) -> str:
    """단어 끝 글자의 받침 유무(한글 음절 및 아라비아 숫자 발음 포함)에 따라 '을' 또는 '를'을 반환한다."""
    clean = str(word or "").strip().rstrip(")").strip()
    if not clean:
        return "를"
    last_ch = clean[-1]
    code = ord(last_ch)
    if 0xAC00 <= code <= 0xD7A3:
        return "을" if ((code - 0xAC00) % 28) != 0 else "를"
    if last_ch in {"0", "1", "3", "6", "7", "8"}:
        return "을"
    if last_ch in {"2", "4", "5", "9"}:
        return "를"
    if last_ch.lower() in {"l", "m", "n", "r", "t", "p", "k", "g", "b"}:
        return "을"
    return "를"


def format_korean_date_meta(dt_kst: datetime | None = None, refreshed_str: str = "") -> str:
    """상단 히어로 메타 바 좌측 날짜 문자열('MM월 DD일 (요일) · 데이터 기준 YYYY-MM-DD HH:MM')을 반환한다."""
    now_dt = dt_kst or datetime.now(KST_TZ)
    wk = WEEKDAY_KR[now_dt.weekday()]
    ref_text = refreshed_str.strip() if refreshed_str else now_dt.strftime("%Y-%m-%d %H:%M")
    return f"{now_dt.month}월 {now_dt.day}일 ({wk}) · 데이터 기준 {ref_text}"


def format_ride_duration_kr(moving_time_s: float | int) -> str:
    """초 단위 주행 시간을 'X시간 Y분' 또는 'Y분' 형식으로 변환한다."""
    total_min = max(1, int(round(float(moving_time_s or 0) / 60.0)))
    hours, mins = divmod(total_min, 60)
    if hours > 0 and mins > 0:
        return f"{hours}시간 {mins}분"
    if hours > 0:
        return f"{hours}시간"
    return f"{mins}분"


def _compute_diverging_bar_geometry(position_pct: float) -> tuple[float, float]:
    """중앙 50% 기준선에서 좌/우로 뻗는 수평 레인지 바의 (left_pct, width_pct)를 계산한다."""
    clamped = max(4.0, min(96.0, float(position_pct)))
    if clamped >= 50.0:
        width = max(3.5, clamped - 50.0)
        return 50.0, min(width, 46.5)
    width = max(3.5, 50.0 - clamped)
    left = max(3.5, 50.0 - width)
    return left, width


# ---------------------------------------------------------------------------
# 3-B. st.metric 증감 화살표(↑/↓/-) 안전 분기 유틸리티
# ---------------------------------------------------------------------------


def _with_delta_arrow_kw(base_kwargs: dict[str, Any], arrow: str) -> dict[str, Any]:
    """현재 Streamlit 버전이 delta_arrow 인자를 지원하면 안전하게 포함해 반환한다."""
    result = dict(base_kwargs)
    if _METRIC_SUPPORTS_DELTA_ARROW:
        result["delta_arrow"] = arrow
    return result


def build_metric_delta_kwargs(
    delta_value: float | int | None,
    *,
    precision: int = 1,
    unit: str = "",
    context: str = "",
    inverse: bool = False,
    zero_text: str = "- (변동 없음)",
    na_text: str | None = None,
) -> dict[str, Any]:
    """수치 증감(delta_value) 부호에 맞춰 st.metric의 delta·화살표 방향·색상을 정확히 분기한다.

    - 양수(> 0): '+' 접두사 문자열 + 위쪽 화살표(up, ↑)
    - 음수(< 0): '-' 접두사 문자열 + 아래쪽 화살표(down, ↓)
      (Streamlit 내부 색상 판정이 첫 문자 '-' 기준이므로 context 설명은 수치 뒤에 배치)
    - 변동 없음(== 0): 화살표 생략(off) + 중립 회색(off) + '-' 표시
    - 결측(None/NaN): na_text 지정 시 화살표 없이 회색 표시, 미지정 시 delta 생략
    """
    if delta_value is None:
        if na_text:
            return _with_delta_arrow_kw({"delta": str(na_text), "delta_color": "off"}, "off")
        return {"delta": None}

    try:
        numeric_val = float(delta_value)
    except (TypeError, ValueError):
        if na_text:
            return _with_delta_arrow_kw({"delta": str(na_text), "delta_color": "off"}, "off")
        return {"delta": None}

    if not math.isfinite(numeric_val):
        if na_text:
            return _with_delta_arrow_kw({"delta": str(na_text), "delta_color": "off"}, "off")
        return {"delta": None}

    rounded_val = round(numeric_val, max(0, int(precision)))
    if abs(rounded_val) == 0.0:
        return _with_delta_arrow_kw({"delta": str(zero_text), "delta_color": "off"}, "off")

    ctx_suffix = f" ({context})" if context else ""
    color_mode = "inverse" if inverse else "normal"
    num_str = f"{int(round(rounded_val)):+d}" if precision <= 0 else f"{rounded_val:+.{precision}f}"
    delta_str = f"{num_str}{unit}{ctx_suffix}"
    arrow_dir = "up" if rounded_val > 0.0 else "down"
    return _with_delta_arrow_kw({"delta": delta_str, "delta_color": color_mode}, arrow_dir)


def build_static_metric_sub_kwargs(text: str | None) -> dict[str, Any]:
    """증감이 아닌 단순 부가 정보를 st.metric 하단에 표시할 때 고정 화살표(↑)를 제거한다."""
    clean = str(text or "").strip()
    if not clean:
        return {"delta": None}
    return _with_delta_arrow_kw({"delta": clean, "delta_color": "off"}, "off")


def build_plotly_bottom_legend_layout(
    *,
    top_margin: int = 64,
    bottom_margin: int = 78,
    side_margin: int = 8,
) -> dict[str, Any]:
    """모바일 좁은 폭에서도 잘리지 않는 컨테이너 전체 폭 기준 Plotly 하단 범례·여백 공통 레이아웃을 반환한다."""
    return {
        "legend": {
            "orientation": "h",
            "xref": "container",
            "yref": "container",
            "x": 0.0,
            "xanchor": "left",
            "y": 0.0,
            "yanchor": "bottom",
            "title": {"text": ""},
            "indentation": -2,
            "itemwidth": 30,
            "tracegroupgap": 4,
            "font": {"color": "#CBD5E1", "size": 11},
        },
        "margin": {
            "l": int(side_margin),
            "r": int(side_margin),
            "t": int(top_margin),
            "b": int(bottom_margin),
            "autoexpand": True,
        },
    }


def format_delta_arrow_text(
    delta_value: float | int | None,
    *,
    precision: int = 2,
    unit: str = "",
) -> str:
    """커스텀 HTML 카드용 증감 문자열(>0: '↑ +x', <0: '↓ -x', 0: '-')을 반환한다."""
    if delta_value is None:
        return "-"
    try:
        numeric_val = float(delta_value)
    except (TypeError, ValueError):
        return "-"
    if not math.isfinite(numeric_val):
        return "-"

    rounded_val = round(numeric_val, max(0, int(precision)))
    if abs(rounded_val) == 0.0:
        return "-"

    num_str = f"{int(round(rounded_val)):+d}" if precision <= 0 else f"{rounded_val:+.{precision}f}"
    arrow = "↑" if rounded_val > 0.0 else "↓"
    return f"{arrow} {num_str}{unit}"


# ---------------------------------------------------------------------------
# 4. TSB + ACWR 기반 준비도(0~100점) 및 오늘 추천 훈련 매핑 계산
# ---------------------------------------------------------------------------


def compute_readiness_coaching_state(
    pmc: dict[str, Any],
    ftp_w: float,
    weight_kg: float,
    weekly_km: float,
    weekly_tss: float,
    prev_4w_km: float = 0.0,
    prev_4w_tss: float = 0.0,
    weak_domains: list[str] | None = None,
    workout_env: str = "indoor",
) -> dict[str, Any]:
    """기존 PMC(CTL/ATL/TSB)와 부하비(ACWR), 주간 볼륨으로 준비도 점수와 추천 워크아웃을 계산한다."""
    has_data = bool(pmc.get("has_data", False))
    ctl = float(pmc.get("current_ctl", 0.0) or 0.0)
    atl = float(pmc.get("current_atl", 0.0) or 0.0)
    tsb = float(pmc.get("current_form", 0.0) or 0.0)
    acwr = atl / max(ctl, 1.0)
    safe_ftp = max(float(ftp_w or 225.0), 50.0)
    safe_weight = max(float(weight_kg or 70.0), 30.0)
    w_kg = safe_ftp / safe_weight
    is_indoor = str(workout_env).lower() != "outdoor"

    # 1) TSB + ACWR 조합 0~100점 준비도 환산 (4단계 구간 엄격 매핑)
    if not has_data:
        score = 54
        tier_key = "normal"
    elif tsb < -25.0:
        # 0~20점 (휴식: TSB -25 미만 과부하)
        raw_score = 20.0 * max(0.0, (tsb + 45.0) / 20.0)
        if acwr > 1.5:
            raw_score -= min(5.0, (acwr - 1.5) * 8.0)
        score = int(round(max(0.0, min(20.0, raw_score))))
        tier_key = "rest"
    elif tsb < -10.0:
        # 21~40점 (가볍게: TSB -25 ~ -10 피로 누적)
        raw_score = 21.0 + ((tsb + 25.0) / 15.0) * 18.0
        if 0.8 <= acwr <= 1.3:
            raw_score += 1.5
        elif acwr > 1.45:
            raw_score -= 2.5
        score = int(round(max(21.0, min(40.0, raw_score))))
        tier_key = "light"
    elif tsb <= 5.0:
        # 41~74점 (평소 수준: TSB -10 ~ +5 또는 일상 훈련 상태)
        raw_score = 44.0 + ((tsb + 10.0) / 15.0) * 26.0
        if 0.8 <= acwr <= 1.25:
            raw_score += 2.5
        elif acwr > 1.35:
            raw_score -= 4.0
        score = int(round(max(41.0, min(74.0, raw_score))))
        tier_key = "normal"
    elif tsb <= 20.0:
        # 75~100점 (강하게: TSB +5 ~ +20 및 적정 부하, 과도한 부하비 이탈 시 평소 수준 보정)
        if acwr > 1.38 or acwr < 0.45:
            raw_score = 68.0 + min(6.0, max(0.0, (tsb - 5.0) * 0.4))
            score = int(round(max(41.0, min(74.0, raw_score))))
            tier_key = "normal"
        else:
            peak_proximity = 1.0 - min(1.0, abs(tsb - 12.0) / 10.0)
            raw_score = 77.0 + peak_proximity * 17.0
            if 0.8 <= acwr <= 1.2:
                raw_score += 4.0
            score = int(round(max(75.0, min(100.0, raw_score))))
            tier_key = "strong"
    else:
        # TSB +20 초과 장기 휴식(디트레이닝 주의): 부하비가 유지되면 강하게, 낮으면 평소 수준 복귀 권장
        if acwr >= 0.65:
            score = 78
            tier_key = "strong"
        else:
            score = 66
            tier_key = "normal"

    # 2) 구간별 상태명·배지·추천 워크아웃 구성
    weak_set = set(weak_domains or [])
    z1_hi = round(safe_ftp * 0.55)
    z2_lo = round(safe_ftp * 0.56)
    z2_hi = round(safe_ftp * 0.75)
    ss_lo = round(safe_ftp * 0.88)
    ss_hi = round(safe_ftp * 0.94)
    thr_lo = round(safe_ftp * 0.95)
    thr_hi = round(safe_ftp * 1.05)
    vo2_lo = round(safe_ftp * 1.15)
    vo2_hi = round(safe_ftp * 1.24)

    if tier_key == "strong":
        status_name = "최상 컨디션"
        pill_class = "bc-pill-green"
        rx_badge = "고강도 가능"
        rx_badge_class = "bc-pill-green"
        if "vo2max" in weak_set:
            rec_zone_short = "VO2max 인터벌"
            if is_indoor:
                workout_title = "VO2max 30/30 인터벌 60분"
                duration_sub = "1시간 · 스마트 트레이너 ERG 권장"
                total_min = 60
                segments = [(12, 0.55), (14, 1.18), (6, 0.50), (16, 1.20), (12, 0.50)]
                rec_tss = "72~88 TSS"
            else:
                workout_title = "업힐 VO2max 반복 인터벌 75~90분"
                duration_sub = "1시간 15분 ~ 1시간 30분 · 4~6분 경사 구간"
                total_min = 90
                segments = [(18, 0.60), (20, 1.16), (12, 0.55), (22, 1.18), (18, 0.55)]
                rec_tss = "85~105 TSS"
            power_range = f"{vo2_lo}~{vo2_hi}W"
            zone_desc = "Z5 VO2max (115~124% FTP)"
        else:
            rec_zone_short = "역치(Z4) 인터벌"
            if is_indoor:
                workout_title = "젖산 역치 2x20분 인터벌 65분"
                duration_sub = "1시간 5분 · 세트 간 8분 회복"
                total_min = 65
                segments = [(10, 0.55), (20, 0.99), (8, 0.50), (20, 0.99), (7, 0.50)]
                rec_tss = "75~90 TSS"
            else:
                workout_title = "지속 업힐 역치 2x20분 · 90분"
                duration_sub = "1시간 30분 · 남산·북악 PR 페이스"
                total_min = 90
                segments = [(20, 0.62), (20, 0.98), (12, 0.55), (20, 1.00), (18, 0.58)]
                rec_tss = "90~110 TSS"
            power_range = f"{thr_lo}~{thr_hi}W"
            zone_desc = "Z4 젖산 역치 (95~105% FTP)"
    elif tier_key == "normal":
        status_name = "평소 수준"
        pill_class = "bc-pill-green"
        if score >= 62 and has_data and 0.8 <= acwr <= 1.25:
            rx_badge = "중강도 가능"
            rx_badge_class = "bc-pill-green"
            rec_zone_short = "스위트스팟(SST)"
            if is_indoor:
                workout_title = "스위트스팟 2x15분 지속주 60분"
                duration_sub = "1시간 · 과부하 없는 CTL 축적"
                total_min = 60
                segments = [(12, 0.56), (15, 0.91), (6, 0.52), (15, 0.91), (12, 0.52)]
                rec_tss = "62~76 TSS"
            else:
                workout_title = "스위트스팟 템포 지구력 75~90분"
                duration_sub = "1시간 15분 ~ 1시간 30분 · 평지·완경사"
                total_min = 90
                segments = [(18, 0.62), (24, 0.90), (10, 0.56), (22, 0.91), (16, 0.58)]
                rec_tss = "78~95 TSS"
            power_range = f"{ss_lo}~{ss_hi}W"
            zone_desc = "Sweet Spot (88~94% FTP)"
        else:
            rx_badge = "고강도 보류"
            rx_badge_class = "bc-pill-slate"
            rec_zone_short = "존2"
            if is_indoor:
                workout_title = "존2 지구력 60~90분"
                duration_sub = "1시간 ~ 1시간 30분 · 일정 케이던스 유지"
                total_min = 90
                segments = [(12, 0.53), (66, 0.67), (12, 0.50)]
                rec_tss = "48~65 TSS"
            else:
                workout_title = "존2 지구력 90~120분"
                duration_sub = "1시간 30분 ~ 2시간 · 유산소 베이스 지속주"
                total_min = 120
                segments = [(15, 0.54), (90, 0.68), (15, 0.50)]
                rec_tss = "65~88 TSS"
            power_range = f"{z2_lo}~{z2_hi}W"
            zone_desc = "Z2 유산소 지구력 (56~75% FTP)"
    elif tier_key == "light":
        status_name = "가볍게"
        pill_class = "bc-pill-amber"
        rx_badge = "고강도 보류"
        rx_badge_class = "bc-pill-amber"
        rec_zone_short = "존1~존2 회복주"
        if is_indoor:
            workout_title = "존1~존2 유산소 리커버리 45~60분"
            duration_sub = "45분 ~ 1시간 · 가벼운 페달링 회전"
            total_min = 60
            segments = [(10, 0.48), (40, 0.58), (10, 0.46)]
            rec_tss = "28~40 TSS"
        else:
            workout_title = "평지 존1~존2 회복 라이딩 60분"
            duration_sub = "1시간 · 업힐 어택 제한 및 고케이던스"
            total_min = 60
            segments = [(10, 0.50), (40, 0.60), (10, 0.48)]
            rec_tss = "30~45 TSS"
        power_range = f"{round(safe_ftp * 0.48)}~{round(safe_ftp * 0.65)}W"
        zone_desc = "Z1~Z2 회복·유산소 (48~65% FTP)"
    else:
        status_name = "휴식 권장"
        pill_class = "bc-pill-coral"
        rx_badge = "회복 권장"
        rx_badge_class = "bc-pill-coral"
        rec_zone_short = "완전 휴식 또는 존1 리커버리"
        workout_title = "완전 휴식 또는 존1 리커버리 30분"
        duration_sub = "30분 이내 · 심부 피로 해소 우선"
        total_min = 30
        segments = [(6, 0.42), (18, 0.50), (6, 0.40)]
        power_range = f"~{z1_hi}W 이하"
        zone_desc = "Z1 액티브 리커버리 (<55% FTP)"
        rec_tss = "0~20 TSS"

    particle = _pick_object_particle(rec_zone_short)
    headline_front = f"준비도는 {score}점, {status_name}입니다."
    headline_back = f"오늘은 {rec_zone_short}{particle} 권합니다."

    # 3) 좌상단 카드 하단 4행 수평 레인지 바 위치(0~100%, 중앙 50% 기준선) 계산
    pmc_90d = pmc.get("pmc_90d")
    if isinstance(pmc_90d, pd.DataFrame) and not pmc_90d.empty and "ctl" in pmc_90d.columns:
        ctl_baseline = max(float(pmc_90d["ctl"].mean()), 25.0)
    else:
        ctl_baseline = 40.0

    tsb_pos = 50.0 + (tsb / 30.0) * 44.0
    ctl_pos = 50.0 + ((ctl - ctl_baseline) / max(ctl_baseline, 15.0)) * 38.0
    # ATL은 CTL 대비 과도하지 않을수록(ACWR <= 1.05) 우측 밸런스 양호로 매핑
    atl_balance_pos = 50.0 + ((1.02 - acwr) / 0.65) * 34.0 if has_data else 50.0

    km_baseline = prev_4w_km if prev_4w_km > 5.0 else 60.0
    tss_baseline = prev_4w_tss if prev_4w_tss > 15.0 else max(150.0, ctl * 5.0)
    vol_km_pos = 50.0 + ((weekly_km - km_baseline) / max(km_baseline, 20.0)) * 38.0
    vol_tss_pos = 50.0 + ((weekly_tss - tss_baseline) / max(tss_baseline, 40.0)) * 38.0

    # 4) 우상단 카드 4항목 부하 상태 판정표
    tsb_ok = has_data and (-10.0 <= tsb <= 15.0)
    acwr_ok = has_data and (0.80 <= acwr <= 1.30)
    weekly_tss_min = round(max(100.0, ctl * 4.2))
    weekly_tss_max = round(max(240.0, ctl * 7.5))
    weekly_tss_ok = has_data and (weekly_tss_min <= weekly_tss <= weekly_tss_max)

    judgments = [
        {
            "name": "훈련 폼 (TSB)",
            "value": f"{tsb:+.1f}",
            "range": "적정 -10~+15",
            "status": "충족" if tsb_ok else "미충족",
            "ok": tsb_ok,
        },
        {
            "name": "부하 비율 (ATL/CTL)",
            "value": f"{acwr:.2f}" if has_data else "-",
            "range": "적정 0.8~1.3",
            "status": "충족" if acwr_ok else "미충족",
            "ok": acwr_ok,
        },
        {
            "name": "주간 누적 TSS",
            "value": f"{weekly_tss:.0f}",
            "range": f"권장 {weekly_tss_min}~{weekly_tss_max}",
            "status": "충족" if weekly_tss_ok else "미충족",
            "ok": weekly_tss_ok,
        },
        {
            "name": "현재 FTP / W·kg",
            "value": f"{safe_ftp:.0f}W · {w_kg:.2f}",
            "range": f"{safe_weight:.1f}kg",
            "status": "기준 적용",
            "ok": True,
        },
    ]

    note_summary = str(pmc.get("recovery_prescription") or "").strip()
    criteria_detail = (
        f"현재 만성 체력(CTL {ctl:.1f}) 대비 급성 피로(ATL {atl:.1f})의 부하 비율(ACWR)은 "
        f"{acwr:.2f}이며, 당일 훈련 폼(TSB)은 {tsb:+.1f}입니다. "
        f"TSB -10~+15 및 ACWR 0.8~1.3 충족 여부와 라이더 FTP({safe_ftp:.0f}W, {w_kg:.2f}W/kg)를 종합해 "
        f"{'실내 스마트 트레이너' if is_indoor else '야외 도로 주행'} 환경에 맞춘 파워 블록을 산출했습니다."
    )

    return {
        "has_data": has_data,
        "score": score,
        "tier_key": tier_key,
        "status_name": status_name,
        "pill_class": pill_class,
        "rx_badge": rx_badge,
        "rx_badge_class": rx_badge_class,
        "rec_zone_short": rec_zone_short,
        "headline_front": headline_front,
        "headline_back": headline_back,
        "ctl": ctl,
        "atl": atl,
        "tsb": tsb,
        "acwr": acwr,
        "weekly_km": weekly_km,
        "weekly_tss": weekly_tss,
        "bar_positions": {
            "tsb": _compute_diverging_bar_geometry(tsb_pos),
            "ctl": _compute_diverging_bar_geometry(ctl_pos),
            "atl": _compute_diverging_bar_geometry(atl_balance_pos),
            "vol_km": _compute_diverging_bar_geometry(vol_km_pos),
            "vol_tss": _compute_diverging_bar_geometry(vol_tss_pos),
        },
        "workout_title": workout_title,
        "duration_sub": duration_sub,
        "total_min": total_min,
        "segments": segments,
        "power_range": power_range,
        "zone_desc": zone_desc,
        "rec_tss": rec_tss,
        "judgments": judgments,
        "note_summary": note_summary,
        "criteria_detail": criteria_detail,
    }


# ---------------------------------------------------------------------------
# 5. 홈 대시보드 히어로 헤더 및 2x2 벤토 카드 HTML/SVG 렌더러
# ---------------------------------------------------------------------------


def render_hero_coaching_banner(
    coaching_state: dict[str, Any],
    unit_mode: str = "km",
) -> None:
    """상단 투톤 한 줄 코칭 헤드라인과 하단 인라인 요약 줄을 렌더링한다."""
    hl_front = html.escape(coaching_state["headline_front"])
    hl_back = html.escape(coaching_state["headline_back"])
    tsb = coaching_state["tsb"]
    ctl = coaching_state["ctl"]
    atl = coaching_state["atl"]
    weekly_km = coaching_state["weekly_km"]
    weekly_tss = coaching_state["weekly_tss"]

    vol_part = (
        f"이번 주 <b class='tabular-nums'>{weekly_tss:.0f} TSS</b>"
        if unit_mode == "tss"
        else f"이번 주 <b class='tabular-nums'>{weekly_km:.1f}km</b>"
    )

    banner_html = f"""
    <div class="hero-header-wrap">
        <h1 class="hero-headline">
            <span class="hero-hl-strong">{hl_front}</span>
            <span class="hero-hl-muted">{hl_back}</span>
        </h1>
        <div class="hero-inline-summary">
            <span>훈련 폼(TSB) <b class="tabular-nums">{tsb:+.1f}</b></span>
            <span class="hero-sep">/</span>
            <span>체력(CTL) <b class="tabular-nums">{ctl:.1f}</b></span>
            <span class="hero-sep">/</span>
            <span>피로(ATL) <b class="tabular-nums">{atl:.1f}</b></span>
            <span class="hero-sep">/</span>
            <span>{vol_part}</span>
        </div>
    </div>
    """
    st.markdown(_compact_html(banner_html), unsafe_allow_html=True)


def build_readiness_donut_svg(score: int, arc_color: str = "#5CE65C") -> str:
    """우측 원형 도넛 게이지 SVG(다크 트랙 + #5CE65C 프로그레스 아크 + 중앙 대형 점수)를 생성한다."""
    clamped = max(0, min(100, int(score)))
    radius = 66.0
    circumference = 2.0 * math.pi * radius
    dash_offset = circumference * (1.0 - (clamped / 100.0))
    return (
        '<svg class="donut-svg" viewBox="0 0 176 176" xmlns="http://www.w3.org/2000/svg">'
        "<defs>"
        '<filter id="donutGlow" x="-20%" y="-20%" width="140%" height="140%">'
        '<feDropShadow dx="0" dy="0" stdDeviation="3.5" flood-color="#5CE65C" flood-opacity="0.35"/>'
        "</filter>"
        "</defs>"
        f'<circle cx="88" cy="88" r="{radius}" fill="none" stroke="rgba(255,255,255,0.09)" stroke-width="12.5"/>'
        f'<circle cx="88" cy="88" r="{radius}" fill="none" stroke="{arc_color}" stroke-width="12.5" '
        f'stroke-linecap="round" stroke-dasharray="{circumference:.2f}" stroke-dashoffset="{dash_offset:.2f}" '
        'transform="rotate(-90 88 88)" filter="url(#donutGlow)"/>'
        f'<text x="88" y="90" text-anchor="middle" dominant-baseline="central" '
        'fill="#F8FAFC" font-size="42" font-weight="500" '
        'style="font-variant-numeric:tabular-nums;letter-spacing:-0.03em;">'
        f"{clamped}</text>"
        "</svg>"
    )


def render_readiness_bento_card(
    coaching_state: dict[str, Any],
    ftp_w: float,
    unit_mode: str = "km",
) -> None:
    """(1) 좌상단 벤토 카드: 훈련 준비도 도넛 게이지 & 4행 부하 밸런스 수평 바를 렌더링한다."""
    score = int(coaching_state["score"])
    tier_key = coaching_state["tier_key"]
    status_name = html.escape(coaching_state["status_name"])
    pill_class = coaching_state["pill_class"]
    donut_svg = build_readiness_donut_svg(score, arc_color="#5CE65C")

    tiers = [
        ("strong", "강하게", "75–100"),
        ("normal", "평소대로", "41–74"),
        ("light", "가볍게", "21–40"),
        ("rest", "휴식", "0–20"),
    ]
    legend_rows: list[str] = []
    for t_code, t_label, t_range in tiers:
        active_cls = " legend-tier-active" if t_code == tier_key else ""
        legend_rows.append(
            f'<div class="legend-tier{active_cls}"><span>{t_label}</span><span>{t_range}</span></div>'
        )

    pos = coaching_state["bar_positions"]
    vol_key = "vol_tss" if unit_mode == "tss" else "vol_km"
    vol_label = "주간 훈련 부하" if unit_mode == "tss" else "주간 주행량"
    vol_val_str = (
        f"{coaching_state['weekly_tss']:.0f} TSS"
        if unit_mode == "tss"
        else f"{coaching_state['weekly_km']:.1f}km"
    )

    bars_spec = [
        ("훈련 폼 (TSB)", f"{coaching_state['tsb']:+.1f}", pos["tsb"], "#FBBF24"),
        ("체력 (CTL)", f"{coaching_state['ctl']:.1f}", pos["ctl"], "#34D399"),
        ("피로도 (ATL)", f"{coaching_state['atl']:.1f}", pos["atl"], "#FB7185"),
        (vol_label, vol_val_str, pos[vol_key], "#818CF8"),
    ]

    bar_rows_html: list[str] = []
    for b_label, b_val, (b_left, b_width), b_color in bars_spec:
        bar_rows_html.append(
            f'<div class="range-bar-item">'
            f'<div class="range-bar-head"><span class="range-bar-label">{html.escape(b_label)}</span>'
            f'<span class="range-bar-val">{html.escape(b_val)}</span></div>'
            f'<div class="range-track">'
            f'<span class="range-center-tick"></span>'
            f'<span class="range-fill" style="left:{b_left:.1f}%;width:{b_width:.1f}%;background:{b_color};"></span>'
            f"</div></div>"
        )

    source_caption = (
        f"로컬 PMC 지수이동평균 계산 (CTL 42일 · ATL 7일 · FTP {float(ftp_w):.0f}W 기준)"
    )

    card_html = f"""
    <div>
        <div class="bc-header">
            <span class="bc-title">훈련 준비도</span>
            <span class="bc-pill {pill_class}">{status_name}</span>
        </div>
        <div class="readiness-gauge-row">
            <div class="readiness-legend">
                {''.join(legend_rows)}
                <div class="legend-note">50점이 내 평소 균형</div>
            </div>
            <div class="donut-wrap">{donut_svg}</div>
        </div>
        <div class="range-bars-stack">
            {''.join(bar_rows_html)}
        </div>
    </div>
    <div class="bc-footer">
        <div class="bc-footer-hint">가운데 기준선 우측일수록 컨디션과 체력 밸런스가 양호합니다.</div>
        <div class="bc-source-line">
            <span class="ui-status-dot"></span>
            <span>{html.escape(source_caption)}</span>
        </div>
    </div>
    """
    st.markdown(_compact_html(card_html), unsafe_allow_html=True)


def build_workout_blocks_svg(segments: list[tuple[int, float]], total_min: int, ftp_w: float) -> str:
    """0분부터 종료 시간까지 워크아웃 파워 존 블록과 FTP 기준 점선을 라운드 그레이 SVG로 시각화한다."""
    width = 440.0
    chart_top = 8.0
    chart_bottom = 76.0
    max_h = chart_bottom - chart_top
    ftp_line_y = chart_bottom - (max_h * (1.0 / 1.32))

    total_dur = max(1, sum(int(d) for d, _ in segments))
    gap = 3.0
    usable_w = width - gap * max(0, len(segments) - 1)

    rects: list[str] = []
    cursor_x = 0.0
    for idx, (dur_m, ratio) in enumerate(segments):
        seg_w = max(8.0, usable_w * (float(dur_m) / float(total_dur)))
        if idx == len(segments) - 1:
            seg_w = max(8.0, width - cursor_x)
        norm_r = min(1.30, max(0.28, float(ratio))) / 1.32
        seg_h = max(12.0, max_h * norm_r)
        seg_y = chart_bottom - seg_h
        fill_alpha = "0.46" if ratio >= 0.88 else ("0.36" if ratio >= 0.62 else "0.24")
        rects.append(
            f'<rect x="{cursor_x:.1f}" y="{seg_y:.1f}" width="{seg_w:.1f}" height="{seg_h:.1f}" '
            f'rx="3.5" fill="rgba(226, 232, 240, {fill_alpha})"/>'
        )
        cursor_x += seg_w + gap

    return (
        f'<svg class="workout-blocks-svg" viewBox="0 0 {width:.0f} 96" xmlns="http://www.w3.org/2000/svg">'
        f'<line x1="0" y1="{ftp_line_y:.1f}" x2="{width:.0f}" y2="{ftp_line_y:.1f}" '
        'stroke="rgba(148, 163, 184, 0.35)" stroke-width="1" stroke-dasharray="3 3"/>'
        f"{''.join(rects)}"
        f'<text x="0" y="91" fill="#64748B" font-size="11" style="font-variant-numeric:tabular-nums;">0분</text>'
        f'<text x="{width:.0f}" y="91" text-anchor="end" fill="#64748B" font-size="11" '
        f'style="font-variant-numeric:tabular-nums;">{int(total_min)}분</text>'
        "</svg>"
    )


def render_workout_card_top(coaching_state: dict[str, Any]) -> None:
    """(2) 우상단 벤토 카드 상단 헤더 및 '훈련 폼(TSB) 코칭 기준' 박스를 렌더링한다."""
    rx_badge = html.escape(coaching_state["rx_badge"])
    rx_badge_cls = coaching_state["rx_badge_class"]
    chev_down = get_svg_inline("chevron_down", size=16, color="#94A3B8")

    top_html = f"""
    <div class="bc-header">
        <span class="bc-title">오늘의 추천 훈련</span>
        <span class="bc-pill {rx_badge_cls}">{rx_badge}</span>
    </div>
    <div class="rx-basis-box">
        <span>훈련 폼(TSB) 코칭 기준</span>
        {chev_down}
    </div>
    """
    st.markdown(_compact_html(top_html), unsafe_allow_html=True)


def render_workout_card_bottom(
    coaching_state: dict[str, Any],
    ftp_w: float,
    weight_kg: float,
    source_caption: str,
) -> None:
    """(2) 우상단 벤토 카드 하단: 워크아웃 타이틀, SVG 블록 차트, 스펙, 4항목 판정표, 접이식 설명을 렌더링한다."""
    safe_ftp = float(ftp_w or 225.0)
    blocks_svg = build_workout_blocks_svg(
        segments=coaching_state["segments"],
        total_min=int(coaching_state["total_min"]),
        ftp_w=safe_ftp,
    )

    judge_rows_html: list[str] = []
    for j in coaching_state["judgments"]:
        status_cls = "rx-judge-ok" if j["ok"] else "rx-judge-warn"
        judge_rows_html.append(
            f'<div class="rx-judge-row">'
            f'<span class="rx-judge-name">{html.escape(j["name"])}</span>'
            f'<span class="rx-judge-metric">{html.escape(j["value"])}'
            f'<span class="rx-judge-range">{html.escape(j["range"])}</span></span>'
            f'<span class="{status_cls}">{html.escape(j["status"])}</span>'
            f"</div>"
        )

    chev_right = get_svg_inline("chevron_right", size=13, color="#CBD5E1")
    note_text = html.escape(coaching_state["note_summary"])
    criteria_detail = html.escape(coaching_state["criteria_detail"])

    bottom_html = f"""
    <div>
        <div class="rx-workout-title">{html.escape(coaching_state["workout_title"])}</div>
        <div class="rx-workout-sub">{html.escape(coaching_state["duration_sub"])}</div>
        <div class="rx-ftp-caption">FTP {safe_ftp:.0f}W</div>
        <div class="rx-svg-wrap">{blocks_svg}</div>
        <div class="rx-spec-grid">
            <div class="rx-spec-row">
                <span class="rx-spec-key">목표 파워</span>
                <span class="rx-spec-val">{html.escape(coaching_state["power_range"])}</span>
            </div>
            <div class="rx-spec-row">
                <span class="rx-spec-key">훈련 존</span>
                <span class="rx-spec-val">{html.escape(coaching_state["zone_desc"])}</span>
            </div>
            <div class="rx-spec-row">
                <span class="rx-spec-key">권장 TSS</span>
                <span class="rx-spec-val">{html.escape(coaching_state["rec_tss"])}</span>
            </div>
        </div>
        <div class="rx-judge-list">
            {''.join(judge_rows_html)}
        </div>
        <div class="rx-note-text">{note_text}</div>
        <details class="rx-details">
            <summary>{chev_right}<span>판단 기준 보기</span></summary>
            <div class="rx-details-body">{criteria_detail}</div>
        </details>
    </div>
    <div class="bc-footer">
        <div class="bc-source-line">
            <span class="ui-status-dot"></span>
            <span>{html.escape(source_caption)}</span>
        </div>
    </div>
    """
    st.markdown(_compact_html(bottom_html), unsafe_allow_html=True)


def render_power_uphill_bento_card(
    ftp_w: float,
    weight_kg: float,
    bike_weight_kg: float,
    category_label: str,
    namsan_res: dict[str, Any],
    bukak_res: dict[str, Any],
    target_wpk: float,
    required_ftp_w: float,
) -> None:
    """(3) 좌하단 벤토 카드: 파워 프로파일(W/kg) 히어로 수치 & 남산·북악 업힐 예상 기록 3행 요약을 렌더링한다."""
    safe_ftp = max(float(ftp_w or 225.0), 50.0)
    safe_wt = max(float(weight_kg or 70.0), 30.0)
    cur_wpk = safe_ftp / safe_wt
    delta_w = required_ftp_w - safe_ftp
    if round(delta_w) > 0:
        delta_str = f" (↑ +{delta_w:.0f}W 필요)"
    elif round(delta_w) < 0:
        delta_str = f" (↓ {delta_w:.0f}W 여유 · 달성)"
    else:
        delta_str = " (달성)"

    namsan_val = f"{namsan_res['current_time_str']} · {namsan_res['current_speed_kmh']:.1f}km/h"
    bukak_val = f"{bukak_res['current_time_str']} · {bukak_res['current_speed_kmh']:.1f}km/h"
    req_val = f"{required_ftp_w:.0f}W{delta_str}"

    card_html = f"""
    <div>
        <div class="bc-header">
            <span class="bc-title">파워 프로파일 &amp; 업힐 예상</span>
            <span class="bc-pill bc-pill-indigo">{html.escape(category_label)}</span>
        </div>
        <div class="bc-hero-metric">
            <span class="bc-hero-num">{cur_wpk:.2f}</span>
            <span class="bc-hero-unit">W/kg</span>
        </div>
        <div class="bc-hero-sub">FTP {safe_ftp:.0f}W · 체중 {safe_wt:.1f}kg 기준</div>
        <div class="bc-kv-list">
            <div class="bc-kv-row">
                <span class="bc-kv-key">남산 업힐 예상 (1.43km · 6.4%)</span>
                <span class="bc-kv-val">{html.escape(namsan_val)}</span>
            </div>
            <div class="bc-kv-row">
                <span class="bc-kv-key">북악 업힐 예상 (2.43km · 5.7%)</span>
                <span class="bc-kv-val">{html.escape(bukak_val)}</span>
            </div>
            <div class="bc-kv-row">
                <span class="bc-kv-key">목표 {target_wpk:.2f}W/kg 달성 필요 파워</span>
                <span class="bc-kv-val">{html.escape(req_val)}</span>
            </div>
        </div>
    </div>
    <div class="bc-footer">
        <div class="bc-source-line">
            <span class="ui-status-dot"></span>
            <span>뉴턴-랩슨 등판 물리 시뮬레이터 (자전거 {float(bike_weight_kg):.1f}kg · CdA 0.32)</span>
        </div>
    </div>
    """
    st.markdown(_compact_html(card_html), unsafe_allow_html=True)


def render_recent_activity_bento_card(
    latest_row: pd.Series | dict[str, Any] | None,
    has_strava_token: bool = False,
) -> None:
    """(4) 우하단 벤토 카드: 최근 운동 거리 히어로 수치 및 심박(또는 속도)·NP·TSS 3열 지표를 렌더링한다."""
    if latest_row is None:
        empty_source = "Strava 연동됨 · 활동 동기화 대기" if has_strava_token else "데이터 업로드·연동 메뉴에서 기록을 추가해 주세요"
        empty_html = f"""
        <div>
            <div class="bc-header">
                <span class="bc-title">최근 운동</span>
                <span class="bc-pill bc-pill-slate">기록 대기</span>
            </div>
            <div class="bc-hero-metric">
                <span class="bc-hero-num">0.0</span>
                <span class="bc-hero-unit">km</span>
            </div>
            <div class="bc-hero-sub">동기화된 최근 라이딩 기록이 아직 없습니다</div>
            <div class="recent-3col">
                <div>
                    <div class="recent-col-label">평균 속도</div>
                    <div class="recent-col-val recent-col-coral">-</div>
                </div>
                <div>
                    <div class="recent-col-label">NP / 평균 파워</div>
                    <div class="recent-col-val">-</div>
                </div>
                <div>
                    <div class="recent-col-label">훈련 부하 (TSS)</div>
                    <div class="recent-col-val">-</div>
                </div>
            </div>
        </div>
        <div class="bc-footer">
            <div class="bc-source-line">
                <span class="ui-status-dot"></span>
                <span>{html.escape(empty_source)}</span>
            </div>
        </div>
        """
        st.markdown(_compact_html(empty_html), unsafe_allow_html=True)
        return

    row_dict = latest_row.to_dict() if hasattr(latest_row, "to_dict") else dict(latest_row)
    sport_raw = str(row_dict.get("sport_type", "") or "").lower()
    name_raw = str(row_dict.get("name", "") or "라이딩").strip()
    act_id = str(row_dict.get("activity_id", "") or "").strip().lower()

    is_indoor = any(k in sport_raw or k in name_raw.lower() for k in INDOOR_SPORT_HINTS)
    env_badge = "실내" if is_indoor else "야외"
    env_pill_cls = "bc-pill-slate" if is_indoor else "bc-pill-green"

    dist_km = float(row_dict.get("distance_km", 0.0) or 0.0)
    moving_s = float(row_dict.get("moving_time_s", 0.0) or 0.0)
    duration_kr = format_ride_duration_kr(moving_s)

    dt_val = row_dict.get("start_dt")
    if dt_val is not None and pd.notna(dt_val):
        ts = pd.Timestamp(dt_val)
        date_kr = f"{ts.month}월 {ts.day}일 ({WEEKDAY_KR[ts.weekday()]})"
    else:
        raw_d = str(row_dict.get("start_date_local", ""))[:10]
        date_kr = raw_d if raw_d else "날짜 미상"

    avg_hr = float(row_dict.get("average_heartrate", 0.0) or 0.0)
    avg_spd = float(row_dict.get("avg_speed_kmh", 0.0) or 0.0)
    eff_w = float(row_dict.get("effective_watts", 0.0) or 0.0)
    est_tss = float(row_dict.get("est_tss", 0.0) or 0.0)

    if avg_hr > 0.0:
        col1_label = "평균 심박"
        col1_val = f"{avg_hr:.0f}"
    else:
        col1_label = "평균 속도"
        col1_val = f"{avg_spd:.1f}km/h"

    col2_val = f"{eff_w:.0f}W" if eff_w > 0.0 else "-"
    col3_val = f"{est_tss:.0f}"

    if act_id.startswith("csv_mywhoosh"):
        src_prefix = "MyWhoosh CSV"
    elif act_id.startswith("csv_zwift"):
        src_prefix = "Zwift CSV"
    elif act_id.startswith("csv_garmin"):
        src_prefix = "Garmin CSV"
    elif act_id.startswith("csv_"):
        src_prefix = "CSV 업로드"
    else:
        src_prefix = "Strava 동기화"

    short_title = name_raw if len(name_raw) <= 28 else (name_raw[:27] + "…")
    source_text = f"{src_prefix} · {short_title}"

    card_html = f"""
    <div>
        <div class="bc-header">
            <span class="bc-title">최근 운동</span>
            <span class="bc-pill {env_pill_cls}">{env_badge}</span>
        </div>
        <div class="bc-hero-metric">
            <span class="bc-hero-num">{dist_km:.1f}</span>
            <span class="bc-hero-unit">km</span>
        </div>
        <div class="bc-hero-sub">{html.escape(date_kr)} · {html.escape(duration_kr)}</div>
        <div class="recent-3col">
            <div>
                <div class="recent-col-label">{html.escape(col1_label)}</div>
                <div class="recent-col-val recent-col-coral">{html.escape(col1_val)}</div>
            </div>
            <div>
                <div class="recent-col-label">NP / 평균 파워</div>
                <div class="recent-col-val">{html.escape(col2_val)}</div>
            </div>
            <div>
                <div class="recent-col-label">훈련 부하 (TSS)</div>
                <div class="recent-col-val">{html.escape(col3_val)}</div>
            </div>
        </div>
    </div>
    <div class="bc-footer">
        <div class="bc-source-line">
            <span class="ui-status-dot"></span>
            <span>{html.escape(source_text)}</span>
        </div>
    </div>
    """
    st.markdown(_compact_html(card_html), unsafe_allow_html=True)


def render_subpage_glass_header(
    title: str,
    subtitle: str,
    badge_text: str = "",
    icon_name: str = "analysis",
) -> None:
    """서브 페이지 상단 공통 글래스 헤더 카드를 단색 라인 SVG 아이콘과 함께 렌더링한다."""
    svg_icon = get_svg_inline(icon_name, size=20, color="#F8FAFC")
    badge_html = (
        f'<span class="bc-pill bc-pill-slate">{html.escape(badge_text)}</span>'
        if badge_text
        else ""
    )
    header_html = f"""
    <div class="subpage-glass-header">
        <div class="subpage-title-wrap">
            <div class="subpage-icon-box">{svg_icon}</div>
            <div>
                <h2 class="subpage-title">{html.escape(title)}</h2>
                <p class="subpage-sub">{html.escape(subtitle)}</p>
            </div>
        </div>
        {badge_html}
    </div>
    """
    st.markdown(_compact_html(header_html), unsafe_allow_html=True)


def render_goal_status_bento_card(goal_summary: dict[str, Any]) -> None:
    """메인 대시보드 상단에 목표 체중·목표 FTP·목표 W/kg 및 달성 진행률(Progress Bar) 글래스 카드를 렌더링한다."""
    has_goals = bool(goal_summary.get("has_goals", False))
    cur_w = float(goal_summary.get("current_weight_kg") or 0.0)
    cur_f = float(goal_summary.get("current_ftp_w") or 0.0)
    cur_wpk = float(goal_summary.get("current_wpk") or 0.0)
    target_svg = get_svg_inline("target", size=18, color="#818CF8")
    check_svg = get_svg_inline("check_circle", size=15, color="#4ADE80")

    if not has_goals:
        msg = html.escape(str(goal_summary.get("message") or "목표 체중과 FTP를 설정해보세요"))
        partial_note = ""
        raw_tw = goal_summary.get("target_weight_kg")
        raw_tf = goal_summary.get("target_ftp_w")
        if raw_tw is not None and raw_tf is None:
            partial_note = f" (현재 목표 체중 {float(raw_tw):.1f}kg만 설정됨 · 목표 FTP를 함께 저장해 주세요)"
        elif raw_tf is not None and raw_tw is None:
            partial_note = f" (현재 목표 FTP {float(raw_tf):.0f}W만 설정됨 · 목표 체중을 함께 저장해 주세요)"

        empty_html = f"""
        <div class="glass-card goal-glass-card">
            <div class="bc-header">
                <span class="bc-title goal-title-row">{target_svg}<span>나의 목표 현황</span></span>
                <span class="bc-pill bc-pill-slate">목표 미설정</span>
            </div>
            <div class="goal-empty-wrap">
                <div class="goal-empty-headline">{msg}</div>
                <div class="goal-empty-sub">
                    현재 기준 프로필: 체중 <b class="tabular-nums">{cur_w:.1f}kg</b> · FTP <b class="tabular-nums">{cur_f:.0f}W</b>
                    (<b class="tabular-nums">{cur_wpk:.2f} W/kg</b>){html.escape(partial_note)} —
                    아래 <b>목표 체중 · FTP 설정</b>에서 목표를 저장하면 실시간 달성 진행률과 남은 수치가 자동으로 계산됩니다.
                </div>
            </div>
        </div>
        """
        st.markdown(_compact_html(empty_html), unsafe_allow_html=True)
        return

    tgt_w = float(goal_summary["target_weight_kg"])
    tgt_f = float(goal_summary["target_ftp_w"])
    tgt_wpk = float(goal_summary["target_wpk"])

    w_pct = max(0.0, min(100.0, float(goal_summary.get("weight_progress_pct", 0.0))))
    f_pct = max(0.0, min(100.0, float(goal_summary.get("ftp_progress_pct", 0.0))))
    wpk_pct = max(0.0, min(100.0, float(goal_summary.get("wpk_progress_pct", 0.0))))

    w_done = bool(goal_summary.get("weight_achieved", False))
    f_done = bool(goal_summary.get("ftp_achieved", False))
    wpk_done = bool(goal_summary.get("wpk_achieved", False))
    all_done = bool(goal_summary.get("all_achieved", False))

    w_dir = str(goal_summary.get("weight_direction", "loss"))
    w_dir_label = "감량" if w_dir == "loss" else ("증량" if w_dir == "gain" else "유지")

    w_rem = html.escape(str(goal_summary.get("weight_remaining_text", "-")))
    f_rem = html.escape(str(goal_summary.get("ftp_remaining_text", "-")))
    wpk_rem = html.escape(str(goal_summary.get("wpk_remaining_text", "-")))

    card_cls = "glass-card goal-glass-card goal-glass-card-done" if all_done else "glass-card goal-glass-card"
    title_icon = get_svg_inline("check_circle", size=18, color="#4ADE80") if all_done else target_svg
    header_pill = (
        '<span class="bc-pill bc-pill-green">모든 목표 달성 완료!</span>'
        if all_done
        else f'<span class="bc-pill bc-pill-indigo">목표 {tgt_wpk:.2f} W/kg 도전 중</span>'
    )

    def _build_box(
        label: str,
        target_str: str,
        current_str: str,
        pct: float,
        rem_str: str,
        is_done: bool,
    ) -> str:
        box_cls = "goal-kpi-box goal-kpi-box-done" if is_done else "goal-kpi-box"
        pct_cls = "goal-kpi-pct goal-kpi-pct-done" if is_done else "goal-kpi-pct"
        fill_cls = "goal-progress-fill goal-progress-fill-done" if is_done else "goal-progress-fill"
        rem_cls = "goal-kpi-rem goal-kpi-rem-done" if is_done else "goal-kpi-rem"
        done_svg = check_svg if is_done else ""
        pct_text = f"달성 {pct:.0f}%" if is_done else f"{pct:.0f}%"
        return (
            f'<div class="{box_cls}">'
            f'<div class="goal-kpi-head">'
            f'<span class="goal-kpi-label">{html.escape(label)}</span>'
            f'<span class="{pct_cls}">{done_svg}<span>{pct_text}</span></span>'
            f"</div>"
            f'<div class="goal-kpi-target">{html.escape(target_str)}</div>'
            f'<div class="goal-kpi-current">{html.escape(current_str)}</div>'
            f'<div class="goal-progress-track">'
            f'<div class="{fill_cls}" style="width:{pct:.1f}%;"></div>'
            f"</div>"
            f'<div class="{rem_cls}">{rem_str}</div>'
            f"</div>"
        )

    boxes_html = "".join(
        [
            _build_box(
                label=f"목표 체중 ({w_dir_label})",
                target_str=f"{tgt_w:.1f} kg",
                current_str=f"현재 {cur_w:.1f} kg",
                pct=w_pct,
                rem_str=w_rem,
                is_done=w_done,
            ),
            _build_box(
                label="목표 FTP",
                target_str=f"{tgt_f:.0f} W",
                current_str=f"현재 {cur_f:.0f} W",
                pct=f_pct,
                rem_str=f_rem,
                is_done=f_done,
            ),
            _build_box(
                label="목표 파워비 (W/kg)",
                target_str=f"{tgt_wpk:.2f} W/kg",
                current_str=f"현재 {cur_wpk:.2f} W/kg",
                pct=wpk_pct,
                rem_str=wpk_rem,
                is_done=wpk_done,
            ),
        ]
    )

    card_html = f"""
    <div class="{card_cls}">
        <div class="bc-header">
            <span class="bc-title goal-title-row">{title_icon}<span>나의 목표 현황 · 실시간 달성률</span></span>
            {header_pill}
        </div>
        <div class="goal-kpi-3grid">{boxes_html}</div>
    </div>
    """
    st.markdown(_compact_html(card_html), unsafe_allow_html=True)
