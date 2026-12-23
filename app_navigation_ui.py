"""최상단 고정 캡슐형 슬림 가로 네비게이션 바(Top Fixed Navigation Bar) 및 단일 뷰 앱 셸 모듈.

- 데스크톱과 모바일 모든 해상도에서 화면 최상단 캡슐형 고정 글래스 네비게이션 바(height 52px)로 동작한다.
- 좌측에 오늘 일자 숫자 배지를 표시하고, 7개 메뉴 전환 아이콘을 가로 1줄 단색 라인 SVG로 균등 배치한다.
- 현재 활성 메뉴는 흰색 원형 솔리드 배경(#FFFFFF) + 다크 아이콘(#0F172A)으로 강조한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import html
import logging
from typing import Any, Callable

import streamlit as st

import ui_components as uic

UI_THEME_VERSION = "glassmorphism_v7"
logger = logging.getLogger(__name__)

KST_TZ = timezone(timedelta(hours=9))

# ---------------------------------------------------------------------------
# 네비게이션 메뉴 정의 (이모지 사용 전면 금지 · 단색 라인 SVG 매핑)
# ---------------------------------------------------------------------------

NAV_ITEMS: list[dict[str, str]] = [
    {"key": "home", "label": "홈 대시보드"},
    {"key": "analysis", "label": "파워·부하 분석"},
    {"key": "zones", "label": "훈련 처방"},
    {"key": "sim", "label": "W·kg 업힐 시뮬레이터"},
    {"key": "logs", "label": "라이딩 로그"},
    {"key": "sync", "label": "데이터 업로드·연동"},
]

ADMIN_NAV_ITEM: dict[str, str] = {"key": "admin", "label": "관리자"}
CSV_UPLOAD_NAV_ITEM: dict[str, str] = {"key": "csv_upload", "label": "데이터 업로드·연동"}

# 구버전 세션 키('power', 'load', 'csv_upload') 자동 마이그레이션 매핑
LEGACY_VIEW_KEY_MAP: dict[str, str] = {
    "power": "analysis",
    "load": "analysis",
    "csv_upload": "sync",
}

TONE_STYLES: dict[str, tuple[str, str]] = {
    "good": ("#4ADE80", "rgba(74, 222, 128, 0.14)"),
    "warn": ("#FBBF24", "rgba(251, 191, 36, 0.14)"),
    "danger": ("#FB7185", "rgba(251, 113, 133, 0.16)"),
    "info": ("#818CF8", "rgba(129, 140, 248, 0.15)"),
    "neutral": ("#94A3B8", "rgba(148, 163, 184, 0.12)"),
}


def resolve_active_view_key(is_admin: bool = False) -> str:
    """세션에 저장된 현재 뷰 키를 검증하고 구버전 키는 새 아이콘 레일 키로 안전 매핑한다."""
    raw_key = str(st.session_state.get("active_app_view", "home") or "home").strip()
    if raw_key in {"power", "load"}:
        st.session_state["analysis_sub_tab"] = raw_key
    mapped_key = LEGACY_VIEW_KEY_MAP.get(raw_key, raw_key)

    valid_keys = {item["key"] for item in NAV_ITEMS}
    if is_admin:
        valid_keys.add(ADMIN_NAV_ITEM["key"])

    if mapped_key not in valid_keys:
        mapped_key = "home"
    st.session_state["active_app_view"] = mapped_key
    return mapped_key


def render_icon_rail_nav(is_admin: bool = False) -> str:
    """상단 고정 캡슐형 가로 네비게이션 바(좌측 오늘 일자 배지 + 단색 라인 SVG 메뉴 버튼)를 렌더링한다."""
    current_view = resolve_active_view_key(is_admin=is_admin)
    now_kst = datetime.now(KST_TZ)
    today_num = now_kst.day
    today_title = now_kst.strftime("%Y-%m-%d")

    items_to_render = list(NAV_ITEMS)
    if is_admin:
        items_to_render.append(ADMIN_NAV_ITEM)

    with st.container(key="rail_nav_shell"):
        st.markdown(
            f'<div class="rail-day-badge" title="{html.escape(today_title)}">'
            '<span class="rail-day-slot"></span>'
            f'<span class="rail-day-num">{today_num}</span>'
            "</div>",
            unsafe_allow_html=True,
        )
        for item in items_to_render:
            key = item["key"]
            is_active = current_view == key
            if st.button(
                item["label"],
                key=f"rail_btn_{key}",
                type="primary" if is_active else "secondary",
                help=item["label"],
            ):
                if not is_active:
                    st.session_state["active_app_view"] = key
                    st.rerun()

    return str(st.session_state.get("active_app_view", "home"))


def render_bento_kpi_2x2(cards: list[dict[str, Any]]) -> None:
    """서브 뷰 등에서 재사용 가능한 2x2 글래스 KPI 카드 그리드를 렌더링한다."""
    if not cards:
        return

    card_html_parts: list[str] = []
    for card in cards[:4]:
        label = html.escape(str(card.get("label", "")))
        value = html.escape(str(card.get("value", "-")))
        sub = html.escape(str(card.get("sub", "")))
        tone = str(card.get("tone", "neutral")).lower()
        tone_fg, tone_bg = TONE_STYLES.get(tone, TONE_STYLES["neutral"])

        sub_html = (
            f"<span class='bc-pill' style='color:{tone_fg};background:{tone_bg};border:1px solid {tone_fg}44;'>{sub}</span>"
            if sub
            else ""
        )
        card_html_parts.append(
            "<div class='glass-card' style='padding:18px 20px;'>"
            f"<div style='font-size:0.80rem;color:#94A3B8;margin-bottom:6px;'>{label}</div>"
            f"<div class='tabular-nums' style='font-size:1.55rem;font-weight:700;color:#F8FAFC;margin-bottom:8px;'>{value}</div>"
            f"{sub_html}"
            "</div>"
        )

    grid_html = (
        "<div class='bento-kpi-4grid'>"
        f"{''.join(card_html_parts)}"
        "</div>"
    )
    st.markdown(grid_html, unsafe_allow_html=True)


build_metric_delta_kwargs = uic.build_metric_delta_kwargs
build_static_metric_sub_kwargs = uic.build_static_metric_sub_kwargs
format_delta_arrow_text = uic.format_delta_arrow_text
render_goal_status_card = uic.render_goal_status_bento_card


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
    """글로벌 글래스모피즘 CSS와 좌측 슬림 아이콘 레일을 주입하고 선택된 단일 뷰를 실행한다."""
    _ = (rider_name, ftp, weight_kg, target_weight_kg, bike_weight_kg, between_sim_and_zones_renderer)

    active_key = resolve_active_view_key(is_admin=is_admin)
    active_unit = str(st.session_state.get("home_unit_mode", "km") or "km")
    active_env = str(st.session_state.get("home_workout_env", "indoor") or "indoor")

    nav_labels = {item["key"]: item["label"] for item in NAV_ITEMS}
    nav_labels[ADMIN_NAV_ITEM["key"]] = ADMIN_NAV_ITEM["label"]

    uic.inject_global_glass_css(
        active_nav_key=active_key,
        active_unit_mode=active_unit,
        active_env_mode=active_env,
        show_rail=True,
        nav_labels=nav_labels,
    )

    active_key = render_icon_rail_nav(is_admin=is_admin)
    if active_key == ADMIN_NAV_ITEM["key"] and not is_admin:
        active_key = "home"
        st.session_state["active_app_view"] = "home"

    handler = view_handlers.get(active_key) or view_handlers.get("home")
    if callable(handler):
        try:
            handler()
        except Exception as exc:
            logger.warning("View render failed (%s): %s", active_key, exc)
            st.warning("화면을 불러오는 중 일시적인 오류가 발생했습니다. 잠시 후 새로고침해 주세요.")

    return active_key
