"""모바일 퍼스트 단일 뷰(Single-View) 네비게이션 및 벤토 KPI 셸 모듈.

- st.tabs() 없이 3x2 세그먼트 버튼 그리드와 st.session_state["active_app_view"]로
  선택된 단일 뷰 함수 1개만 렌더링한다.
- 모바일과 PC 모두에서 2x2 벤토 KPI 카드 그리드(.bento-grid-2x2)를 유지한다.
"""

from __future__ import annotations

import html
from typing import Any, Callable

import streamlit as st

# ---------------------------------------------------------------------------
# 네비게이션 메뉴 정의 (3열 x 2행 = 6개 뷰)
# ---------------------------------------------------------------------------

NAV_ITEMS: list[dict[str, str]] = [
    {"key": "home", "label": "🏠 홈 요약"},
    {"key": "power", "label": "⚡ 파워 프로파일"},
    {"key": "load", "label": "📈 체력 & 폼"},
    {"key": "sim", "label": "🎯 W/kg 시뮬레이터"},
    {"key": "zones", "label": "🔥 훈련 처방 & 존"},
    {"key": "logs", "label": "🚴 라이딩 로그"},
]

ADMIN_NAV_ITEM: dict[str, str] = {"key": "admin", "label": "🛡️ 회원 관리 (관리자)"}
CSV_UPLOAD_NAV_ITEM: dict[str, str] = {"key": "csv_upload", "label": "📂 CSV 파일 업로드"}

TONE_STYLES: dict[str, tuple[str, str]] = {
    "good": ("#22C55E", "rgba(34, 197, 94, 0.14)"),
    "warn": ("#F59E0B", "rgba(245, 158, 11, 0.14)"),
    "danger": ("#EF4444", "rgba(239, 68, 68, 0.16)"),
    "info": ("#38BDF8", "rgba(56, 189, 248, 0.14)"),
    "neutral": ("#94A3B8", "rgba(148, 163, 184, 0.12)"),
}


# ---------------------------------------------------------------------------
# 1. 전역 앱 셸 CSS 주입
# ---------------------------------------------------------------------------


def inject_app_shell_css() -> None:
    """컴팩트 레이아웃, 세그먼트 버튼(primary/secondary), 2x2 벤토 그리드 CSS를 주입한다."""
    st.markdown(
        """
<style>
/* 컴팩트 메인 컨테이너 여백 (Streamlit 상단 툴바와 겹치지 않도록 2.5rem 이상 확보) */
.block-container {
    padding-top: 3.25rem !important;
    padding-bottom: 1.8rem !important;
    padding-left: 1rem !important;
    padding-right: 1rem !important;
    max-width: 1120px !important;
}

/* 상단 컴팩트 라이더 프로필 헤더 바 (고정 높이·overflow 잘림 방지 + 자연스러운 줄바꿈) */
.app-shell-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px 14px;
    height: auto !important;
    min-height: auto !important;
    overflow: visible !important;
    padding: 14px 16px;
    margin-top: 4px;
    margin-bottom: 12px;
    border-radius: 14px;
    background: linear-gradient(135deg, #0F172A 0%, #1E293B 100%);
    border: 1px solid #334155;
    color: #F8FAFC;
    box-shadow: 0 4px 14px rgba(15, 23, 42, 0.22);
}
.app-shell-title {
    font-size: 1.05rem;
    font-weight: 800;
    line-height: 1.35;
    letter-spacing: -0.02em;
    color: #F8FAFC;
    min-width: 0;
    max-width: 100%;
    word-break: keep-all;
    overflow-wrap: anywhere;
}
.app-shell-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 8px;
    align-items: center;
    min-width: 0;
    max-width: 100%;
    overflow: visible !important;
}
.app-shell-pill {
    display: inline-flex;
    align-items: center;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.78rem;
    font-weight: 600;
    line-height: 1.35;
    white-space: nowrap;
    background: rgba(56, 189, 248, 0.14);
    border: 1px solid rgba(56, 189, 248, 0.35);
    color: #E0F2FE;
}
.app-shell-pill-admin {
    background: rgba(245, 158, 11, 0.18);
    border: 1px solid rgba(251, 191, 36, 0.55);
    color: #FEF3C7;
}

/* 세그먼트 네비게이션 버튼 (Primary: 활성 / Secondary: 비활성) */
div[data-testid="stButton"] > button[kind="primary"],
div[data-testid="stButton"] > button[data-testid="stBaseButton-primary"] {
    background: linear-gradient(135deg, #2563EB 0%, #0EA5E9 100%) !important;
    color: #FFFFFF !important;
    border: 1px solid rgba(125, 211, 252, 0.85) !important;
    border-radius: 12px !important;
    font-weight: 700 !important;
    font-size: 0.88rem !important;
    padding: 0.55rem 0.5rem !important;
    min-height: 2.7rem !important;
    box-shadow: 0 0 0 1px rgba(56, 189, 248, 0.5), 0 4px 14px rgba(14, 165, 233, 0.38) !important;
    transition: all 0.16s ease !important;
}
div[data-testid="stButton"] > button[kind="secondary"],
div[data-testid="stButton"] > button[data-testid="stBaseButton-secondary"] {
    background: #1E293B !important;
    color: #E2E8F0 !important;
    border: 1px solid #334155 !important;
    border-radius: 12px !important;
    font-weight: 600 !important;
    font-size: 0.86rem !important;
    padding: 0.55rem 0.5rem !important;
    min-height: 2.7rem !important;
    box-shadow: none !important;
    transition: all 0.16s ease !important;
}
div[data-testid="stButton"] > button[kind="secondary"]:hover,
div[data-testid="stButton"] > button[data-testid="stBaseButton-secondary"]:hover {
    background: #273449 !important;
    border-color: #38BDF8 !important;
    color: #FFFFFF !important;
}

/* CSV 파일 업로더(st.file_uploader) 드롭존 및 내부 버튼을 메뉴 버튼 UI와 통일 */
section[data-testid="stFileUploaderDropzone"] {
    background: #0F172A !important;
    border: 1px dashed #334155 !important;
    border-radius: 12px !important;
    padding: 0.75rem 0.9rem !important;
    color: #E2E8F0 !important;
}
section[data-testid="stFileUploaderDropzone"]:hover {
    border-color: #38BDF8 !important;
}
section[data-testid="stFileUploaderDropzone"] small,
section[data-testid="stFileUploaderDropzone"] span {
    color: #94A3B8 !important;
}
section[data-testid="stFileUploaderDropzone"] button {
    background: #1E293B !important;
    color: #E2E8F0 !important;
    border: 1px solid #334155 !important;
    border-radius: 10px !important;
    font-weight: 600 !important;
    font-size: 0.84rem !important;
    padding: 0.42rem 0.85rem !important;
    transition: all 0.16s ease !important;
}
section[data-testid="stFileUploaderDropzone"] button:hover {
    background: #273449 !important;
    border-color: #38BDF8 !important;
    color: #FFFFFF !important;
}

/* 2x2 바둑판 벤토 KPI 카드 그리드 (모바일·PC 공통 2열 유지) */
.bento-grid-2x2 {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 10px;
    margin: 8px 0 14px 0;
}
.bento-card {
    position: relative;
    padding: 14px 14px 12px 14px;
    border-radius: 14px;
    background: linear-gradient(180deg, #1E293B 0%, #0F172A 100%);
    border: 1px solid #334155;
    box-shadow: 0 4px 12px rgba(15, 23, 42, 0.18);
    overflow: hidden;
}
.bento-card-accent {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    height: 3px;
}
.bento-label {
    font-size: 0.78rem;
    font-weight: 600;
    color: #94A3B8;
    margin-bottom: 4px;
    letter-spacing: -0.01em;
}
.bento-value {
    font-size: 1.45rem;
    font-weight: 800;
    color: #F8FAFC;
    line-height: 1.2;
    margin-bottom: 6px;
    word-break: keep-all;
}
.bento-sub {
    display: inline-block;
    font-size: 0.74rem;
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
    line-height: 1.35;
}

/* 모바일(좁은 화면)에서도 상단 여백 2.5rem 이상 유지 및 자연스러운 줄바꿈 */
@media (max-width: 640px) {
    .block-container {
        padding-top: 3.0rem !important;
        padding-left: 0.65rem !important;
        padding-right: 0.65rem !important;
    }
    .app-shell-header {
        padding: 12px 13px;
        gap: 8px 10px;
    }
    .bento-value {
        font-size: 1.22rem;
    }
    .bento-card {
        padding: 11px 11px 10px 11px;
    }
}
</style>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 2. 3x2 세그먼트 네비게이션 버튼 그리드
# ---------------------------------------------------------------------------


def _render_single_nav_button(item: dict[str, str], current_view: str) -> None:
    """단일 네비게이션 메뉴 버튼을 렌더링하고 클릭 시 활성 뷰를 전환한다."""
    key = item["key"]
    is_active = current_view == key
    if st.button(
        item["label"],
        key=f"nav_btn_{key}",
        type="primary" if is_active else "secondary",
        width="stretch",
    ):
        st.session_state["csv_panel_open"] = False
        if not is_active:
            st.session_state["active_app_view"] = key
        st.rerun()


def render_segmented_nav(
    is_admin: bool = False,
    between_sim_and_zones_renderer: Callable[[], None] | None = None,
) -> str:
    """메뉴 버튼들과 동일한 디자인의 CSV 업로드 토글 버튼 및 슬롯을 렌더링하고 활성 뷰 키를 반환한다."""
    valid_keys = {item["key"] for item in NAV_ITEMS}
    if is_admin:
        valid_keys.add(ADMIN_NAV_ITEM["key"])
    if "active_app_view" not in st.session_state or str(st.session_state["active_app_view"]) not in valid_keys:
        st.session_state["active_app_view"] = "home"
    current_view = str(st.session_state["active_app_view"])
    csv_panel_open = bool(st.session_state.get("csv_panel_open", False))

    item_by_key = {item["key"]: item for item in NAV_ITEMS}

    # 1행: 홈 요약 / 파워 프로파일 / 체력 & 폼
    top_cols = st.columns(3, gap="small")
    for idx, nav_key in enumerate(("home", "power", "load")):
        with top_cols[idx]:
            _render_single_nav_button(item_by_key[nav_key], current_view)

    # 2행: '🎯 W/kg 시뮬레이터' + 다른 메뉴 버튼과 100% 동일한 UI의 '📂 CSV 파일 업로드' 토글 버튼
    # (모바일에서는 세로 스택되어 '🎯 W/kg 시뮬레이터' 바로 아래에 '📂 CSV 파일 업로드' 버튼이 위치함)
    mid_cols = st.columns(2, gap="small")
    with mid_cols[0]:
        _render_single_nav_button(item_by_key["sim"], current_view)
    with mid_cols[1]:
        if callable(between_sim_and_zones_renderer):
            if st.button(
                CSV_UPLOAD_NAV_ITEM["label"],
                key=f"nav_btn_{CSV_UPLOAD_NAV_ITEM['key']}",
                type="primary" if csv_panel_open else "secondary",
                width="stretch",
            ):
                st.session_state["csv_panel_open"] = not csv_panel_open
                st.rerun()

    # 토글이 열려 있을 때만 '📂 CSV 파일 업로드' 바로 아래, '🔥 훈련 처방 & 존' 바로 위에 패널 표시
    if csv_panel_open and callable(between_sim_and_zones_renderer):
        between_sim_and_zones_renderer()

    # 3행: '🔥 훈련 처방 & 존' / '🚴 라이딩 로그'
    bottom_cols = st.columns(2, gap="small")
    for idx, nav_key in enumerate(("zones", "logs")):
        with bottom_cols[idx]:
            _render_single_nav_button(item_by_key[nav_key], current_view)

    # 관리자 전용 회원 관리 메뉴 버튼 (일반 회원에게는 미노출)
    if is_admin:
        _render_single_nav_button(ADMIN_NAV_ITEM, current_view)

    return str(st.session_state.get("active_app_view", "home"))


# ---------------------------------------------------------------------------
# 3. 2x2 벤토 KPI 카드 그리드
# ---------------------------------------------------------------------------


def render_bento_kpi_2x2(cards: list[dict[str, Any]]) -> None:
    """4개의 KPI 딕셔너리(label, value, sub, tone, accent)를 2x2 바둑판 그리드로 렌더링한다."""
    if not cards:
        return

    card_html_parts: list[str] = []
    for card in cards[:4]:
        label = html.escape(str(card.get("label", "")))
        value = html.escape(str(card.get("value", "-")))
        sub = html.escape(str(card.get("sub", "")))
        tone = str(card.get("tone", "neutral")).lower()
        tone_fg, tone_bg = TONE_STYLES.get(tone, TONE_STYLES["neutral"])
        accent = html.escape(str(card.get("accent") or tone_fg))

        sub_html = (
            f"<div class='bento-sub' style='color:{tone_fg}; background:{tone_bg};'>{sub}</div>"
            if sub
            else ""
        )
        card_html_parts.append(
            f"<div class='bento-card'>"
            f"<div class='bento-card-accent' style='background:{accent};'></div>"
            f"<div class='bento-label'>{label}</div>"
            f"<div class='bento-value'>{value}</div>"
            f"{sub_html}"
            f"</div>"
        )

    grid_html = f"<div class='bento-grid-2x2'>{''.join(card_html_parts)}</div>"
    st.markdown(grid_html, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# 4. 단일 뷰 앱 셸 오케스트레이터
# ---------------------------------------------------------------------------


def render_app_shell(
    view_handlers: dict[str, Callable[[], None]],
    rider_name: str,
    ftp: float,
    weight_kg: float,
    target_weight_kg: float | None = None,
    bike_weight_kg: float = 7.4,
    is_admin: bool = False,
    between_sim_and_zones_renderer: Callable[[], None] | None = None,
) -> str:
    """상단 프로필 헤더 + 메뉴 버튼(중간 CSV 업로더 슬롯 포함)을 렌더링하고 선택된 단일 뷰 핸들러만 실행한다."""
    inject_app_shell_css()

    safe_ftp = float(ftp) if ftp and float(ftp) > 0 else 225.0
    safe_weight = float(weight_kg) if weight_kg and float(weight_kg) > 0 else 77.9
    wpk = safe_ftp / safe_weight
    safe_name = html.escape(str(rider_name or "라이더"))

    pills: list[str] = []
    if is_admin:
        pills.append("<span class='app-shell-pill app-shell-pill-admin'>👑 관리자</span>")
    pills.append(f"<span class='app-shell-pill'>FTP {safe_ftp:.0f}W</span>")
    pills.append(f"<span class='app-shell-pill'>{safe_weight:.1f}kg · {wpk:.2f} W/kg</span>")
    if target_weight_kg and float(target_weight_kg) > 0:
        pills.append(f"<span class='app-shell-pill'>목표 {float(target_weight_kg):.1f}kg</span>")
    pills.append(f"<span class='app-shell-pill'>자전거 {float(bike_weight_kg):.1f}kg</span>")

    # 공백 들여쓰기 및 빈 줄에 의한 Markdown 코드 블록 오인 방지를 위해 단일 라인 HTML로 구성
    header_html = (
        "<div class='app-shell-header'>"
        f"<div class='app-shell-title'>🚴 {safe_name}의 라이딩 분석 앱</div>"
        f"<div class='app-shell-meta'>{''.join(pills)}</div>"
        "</div>"
    )
    st.markdown(header_html, unsafe_allow_html=True)

    active_key = render_segmented_nav(
        is_admin=is_admin,
        between_sim_and_zones_renderer=between_sim_and_zones_renderer,
    )
    if active_key == ADMIN_NAV_ITEM["key"] and not is_admin:
        active_key = "home"
        st.session_state["active_app_view"] = "home"

    st.markdown("<div style='height:6px;'></div>", unsafe_allow_html=True)

    handler = view_handlers.get(active_key) or view_handlers.get("home")
    if callable(handler):
        handler()

    return active_key
