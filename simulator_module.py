"""가상 W/kg & 남산·북악 업힐 클라이밍 타임 물리 시뮬레이터 모듈.

- 외부 AI/LLM 호출 없이 순수 Python/NumPy/Pandas 물리 방정식과 Plotly로 동작한다.
- 불완전한 사용자 프로필(None, 빈 문자열, 결측치, 0 이하)이 전달되어도
  안전한 기본값(FTP=225.0W, 체중=77.9kg, 자전거=7.4kg, 목표체중=67.0kg)으로 폴백한다.
"""

from __future__ import annotations

import html
import math
from typing import Any

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ui_components as uic

UI_THEME_VERSION = "glassmorphism_v7"
PLOTLY_RESPONSIVE_LEGEND_V1 = True

# ---------------------------------------------------------------------------
# 기본 폴백 및 사이클링 물리 상수
# ---------------------------------------------------------------------------

DEFAULT_CURRENT_FTP = 225.0
DEFAULT_CURRENT_WEIGHT = 77.9
DEFAULT_BIKE_WEIGHT = 7.4
DEFAULT_GOAL_WEIGHT = 67.0

GRAVITY_MS2 = 9.80665
AIR_DENSITY_KGM3 = 1.225
DEFAULT_CRR = 0.004
DEFAULT_CDA = 0.32
DRIVETRAIN_EFFICIENCY = 0.975  # 페달/크랭크 파워미터 기준 구동계 효율

CLIMB_COURSES: dict[str, dict[str, Any]] = {
    "namsan": {
        "name": "남산 업힐",
        "distance_km": 1.43,
        "grade_pct": 6.4,
        "elevation_gain_m": 92.0,
        "ftp_factor": 1.08,
        "subtitle": "1.43 km · 평균 경사 6.4% · +92 m · FTP 108% 기준",
    },
    "bukak": {
        "name": "북악 업힐",
        "distance_km": 2.43,
        "grade_pct": 5.7,
        "elevation_gain_m": 138.0,
        "ftp_factor": 1.03,
        "subtitle": "2.43 km · 평균 경사 5.7% · +138 m · FTP 103% 기준",
    },
}

POWER_CURVE_POINTS: list[tuple[str, float]] = [
    ("15초", 2.90),
    ("1분", 1.85),
    ("5분", 1.23),
    ("20분", 1.055),
    ("60분", 0.97),
]

WPK_PRESETS = [3.0, 3.5, 4.0, 4.5]


# ---------------------------------------------------------------------------
# 안전 변환 및 스포츠 사이언스 순수 계산 함수
# ---------------------------------------------------------------------------


def safe_positive_float(
    value: Any,
    default: float,
    min_val: float | None = None,
    max_val: float | None = None,
) -> float:
    """결측치/문자열/0 이하 값을 안전한 기본값으로 폴백하고 선택적으로 범위를 보정한다."""
    parsed = float(default)
    try:
        if value is not None and str(value).strip() != "":
            candidate = float(value)
            if math.isfinite(candidate) and candidate > 0.0:
                parsed = candidate
    except (TypeError, ValueError):
        parsed = float(default)

    if min_val is not None:
        parsed = max(float(min_val), parsed)
    if max_val is not None:
        parsed = min(float(max_val), parsed)
    return parsed


def get_coggan_category(w_per_kg: float) -> str:
    """FTP 기준 W/kg 수치로 Coggan 라이더 등급(입문 ~ Cat 1 / Elite)을 판정한다."""
    wpk = float(w_per_kg) if math.isfinite(w_per_kg) else 0.0
    if wpk < 2.00:
        return "입문 (Untrained)"
    if wpk < 2.50:
        return "초급 (Cat 5)"
    if wpk < 3.00:
        return "중하급 (Cat 4)"
    if wpk < 3.50:
        return "중급 (Cat 3)"
    if wpk < 4.10:
        return "중상급 (Cat 2)"
    if wpk < 4.70:
        return "상급 (Cat 1)"
    return "엘리트 (Elite)"


def solve_climbing_speed_ms(
    power_w: float,
    rider_weight_kg: float,
    bike_weight_kg: float = DEFAULT_BIKE_WEIGHT,
    grade_pct: float = 6.0,
    crr: float = DEFAULT_CRR,
    cda: float = DEFAULT_CDA,
    air_density: float = AIR_DENSITY_KGM3,
    drivetrain_efficiency: float = DRIVETRAIN_EFFICIENCY,
    max_iter: int = 50,
    tol: float = 1e-9,
) -> float:
    """사이클링 물리 방정식을 뉴턴-랩슨 법으로 풀어 평형 등판 속도(m/s)를 계산한다.

    f(v) = (m * g * sin(theta) + m * g * Crr * cos(theta)) * v + 0.5 * rho * CdA * v^3 - P_eff = 0
    """
    p_eff = max(float(power_w), 1.0) * float(drivetrain_efficiency)
    total_mass = max(float(rider_weight_kg) + float(bike_weight_kg), 20.0)
    grade = float(grade_pct) / 100.0
    theta = math.atan(grade)

    resist_linear = total_mass * GRAVITY_MS2 * (math.sin(theta) + float(crr) * math.cos(theta))
    aero_coeff = 0.5 * float(air_density) * float(cda)

    # 초기 속도 추정 (m/s)
    v = max(p_eff / max(resist_linear, 1.0), 0.5)
    for _ in range(max_iter):
        f_val = resist_linear * v + aero_coeff * (v ** 3) - p_eff
        f_prime = resist_linear + 3.0 * aero_coeff * (v ** 2)
        if f_prime <= 1e-12:
            break
        step = f_val / f_prime
        v_next = max(v - step, 0.1)
        if abs(v_next - v) < tol:
            v = v_next
            break
        v = v_next

    return float(v)


def format_time_mmss(seconds: float) -> str:
    """초 단위 시간을 'M분 SS초' 형식으로 포맷팅한다."""
    total_sec = max(int(round(seconds)), 0)
    minutes, rem_sec = divmod(total_sec, 60)
    return f"{minutes}분 {rem_sec:02d}초"


def predict_climb_comparison(
    course_key: str,
    current_ftp: float,
    current_weight: float,
    target_ftp: float,
    target_weight: float,
    bike_weight: float = DEFAULT_BIKE_WEIGHT,
) -> dict[str, Any]:
    """특정 업힐 코스(남산/북악)의 현재 vs 목표 예상 기록, 단축 시간(초), 평균속도를 계산한다."""
    course = CLIMB_COURSES[course_key]
    distance_m = float(course["distance_km"]) * 1000.0
    grade_pct = float(course["grade_pct"])
    ftp_factor = float(course["ftp_factor"])

    cur_power = float(current_ftp) * ftp_factor
    tgt_power = float(target_ftp) * ftp_factor

    cur_speed_ms = solve_climbing_speed_ms(
        power_w=cur_power,
        rider_weight_kg=current_weight,
        bike_weight_kg=bike_weight,
        grade_pct=grade_pct,
    )
    tgt_speed_ms = solve_climbing_speed_ms(
        power_w=tgt_power,
        rider_weight_kg=target_weight,
        bike_weight_kg=bike_weight,
        grade_pct=grade_pct,
    )

    cur_time_s = distance_m / cur_speed_ms
    tgt_time_s = distance_m / tgt_speed_ms
    saved_seconds = cur_time_s - tgt_time_s

    return {
        "course_name": course["name"],
        "subtitle": course["subtitle"],
        "distance_km": course["distance_km"],
        "grade_pct": grade_pct,
        "elevation_gain_m": course["elevation_gain_m"],
        "ftp_factor_pct": int(round(ftp_factor * 100)),
        "current_power_w": round(cur_power, 1),
        "target_power_w": round(tgt_power, 1),
        "current_speed_kmh": round(cur_speed_ms * 3.6, 2),
        "target_speed_kmh": round(tgt_speed_ms * 3.6, 2),
        "current_time_s": round(cur_time_s, 1),
        "target_time_s": round(tgt_time_s, 1),
        "current_time_str": format_time_mmss(cur_time_s),
        "target_time_str": format_time_mmss(tgt_time_s),
        "saved_seconds": round(saved_seconds, 1),
    }


def build_power_curve_figure(
    current_ftp: float,
    current_weight: float,
    target_ftp: float,
    target_weight: float,
) -> go.Figure:
    """15초·1분·5분·20분·60분 현재 vs 목표 파워 지속 곡선 비교 Plotly 차트를 생성한다."""
    durations = [label for label, _ in POWER_CURVE_POINTS]
    cur_watts = [round(current_ftp * mult, 1) for _, mult in POWER_CURVE_POINTS]
    tgt_watts = [round(target_ftp * mult, 1) for _, mult in POWER_CURVE_POINTS]

    cur_wpk = [round(w / current_weight, 2) for w in cur_watts]
    tgt_wpk = [round(w / target_weight, 2) for w in tgt_watts]
    delta_watts = [round(t - c, 1) for c, t in zip(cur_watts, tgt_watts)]
    delta_wpk = [round(t - c, 2) for c, t in zip(cur_wpk, tgt_wpk)]

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=durations,
            y=cur_watts,
            mode="lines+markers+text",
            name=f"현재 커브 ({current_ftp:.0f}W · {current_weight:.1f}kg)",
            text=[f"{w:.0f}W" for w in cur_watts],
            textposition="bottom center",
            line={"color": "#94A3B8", "width": 2.4, "dash": "dash"},
            marker={"size": 7, "color": "#94A3B8"},
            textfont={"color": "#94A3B8"},
            customdata=np.column_stack([cur_wpk]),
            hovertemplate="<b>%{x}</b><br>현재 파워: %{y:.1f} W<br>현재 W/kg: %{customdata[0]:.2f} W/kg<extra></extra>",
        )
    )
    fig.add_trace(
        go.Scatter(
            x=durations,
            y=tgt_watts,
            mode="lines+markers+text",
            name=f"목표 커브 ({target_ftp:.0f}W · {target_weight:.1f}kg)",
            text=[f"{w:.0f}W" for w in tgt_watts],
            textposition="top center",
            line={"color": "#4ADE80", "width": 3},
            marker={"size": 8, "color": "#4ADE80"},
            textfont={"color": "#F8FAFC"},
            customdata=np.column_stack([tgt_wpk, delta_watts, delta_wpk]),
            hovertemplate=(
                "<b>%{x}</b><br>목표 파워: %{y:.1f} W (%{customdata[1]:+.1f} W)"
                "<br>목표 W/kg: %{customdata[0]:.2f} W/kg (%{customdata[2]:+.2f})<extra></extra>"
            ),
        )
    )

    max_watts = max(max(cur_watts, default=100.0), max(tgt_watts, default=100.0), 100.0)

    common_legend_layout = uic.build_plotly_bottom_legend_layout(
        top_margin=64,
        bottom_margin=78,
        side_margin=8,
    )

    fig.update_layout(
        title={
            "text": "파워 지속 곡선 비교 (15초 · 1분 · 5분 · 20분 · 60분)",
            "x": 0.0,
            "xanchor": "left",
            "xref": "container",
            "y": 0.95,
            "yanchor": "top",
            "font": {"color": "#E2E8F0", "size": 14},
        },
        xaxis_title="지속 구간",
        yaxis_title="예상 최고 파워 (W)",
        hovermode="x unified",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(15, 23, 36, 0.35)",
        font={"family": "Pretendard Variable, Pretendard, sans-serif", "color": "#CBD5E1"},
        xaxis={
            "gridcolor": "rgba(255,255,255,0.07)",
            "zerolinecolor": "rgba(255,255,255,0.10)",
            "automargin": True,
            "title_standoff": 8,
        },
        yaxis={
            "gridcolor": "rgba(255,255,255,0.07)",
            "zerolinecolor": "rgba(255,255,255,0.10)",
            "range": [0, round(max_watts * 1.18, 1)],
            "automargin": True,
            "title_standoff": 6,
        },
        legend=common_legend_layout["legend"],
        margin=common_legend_layout["margin"],
        height=380,
    )
    return fig


def build_coggan_zone_comparison_df(
    current_ftp: float,
    current_weight: float,
    target_ftp: float,
    target_weight: float,
) -> pd.DataFrame:
    """현재 FTP vs 목표 시뮬레이션 FTP의 Coggan 7존 + Sweet Spot 비교 DataFrame을 반환한다."""
    specs: list[tuple[str, float | None, float | None, str, str]] = [
        ("Z1 액티브 리커버리", None, 0.55, "< 55%", "혈류 촉진 및 피로 해소"),
        ("Z2 유산소 지구력", 0.56, 0.75, "56 ~ 75%", "지방 연소·감량·유산소 베이스 구축"),
        ("Z3 템포", 0.76, 0.90, "76 ~ 90%", "근지구력 및 지속 페이스 강화"),
        ("Sweet Spot (SST)", 0.88, 0.94, "88 ~ 94%", "최고 효율 FTP 향상 및 CTL 축적"),
        ("Z4 젖산 역치 (FTP)", 0.91, 1.05, "91 ~ 105%", "역치 파워 직접 상승 및 업힐 지속력"),
        ("Z5 VO2max", 1.06, 1.20, "106 ~ 120%", "최대 산소 섭취량 및 3~8분 출력 강화"),
        ("Z6 무산소 용량", 1.21, 1.50, "121 ~ 150%", "급경사 어택·무산소 젖산 내성"),
        ("Z7 신경근 파워", 1.50, None, "> 150%", "최대 순간 폭발력 및 스프린트"),
    ]

    def _fmt_range(ftp: float, weight: float, lo: float | None, hi: float | None) -> tuple[str, str]:
        if lo is None and hi is not None:
            return f"~ {round(ftp * hi)} W", f"~ {(ftp * hi) / weight:.2f}"
        if lo is not None and hi is None:
            return f"{round(ftp * lo)} W +", f"{(ftp * lo) / weight:.2f} +"
        assert lo is not None and hi is not None
        return (
            f"{round(ftp * lo)} ~ {round(ftp * hi)} W",
            f"{(ftp * lo) / weight:.2f} ~ {(ftp * hi) / weight:.2f}",
        )

    rows: list[dict[str, str]] = []
    for zone_name, lo, hi, pct_str, effect in specs:
        cur_w_str, cur_wpk_str = _fmt_range(current_ftp, current_weight, lo, hi)
        tgt_w_str, tgt_wpk_str = _fmt_range(target_ftp, target_weight, lo, hi)
        rows.append(
            {
                "훈련 영역 (Zone)": zone_name,
                "FTP 비율": pct_str,
                "현재 파워 (W)": cur_w_str,
                "현재 W/kg": cur_wpk_str,
                "목표 파워 (W)": tgt_w_str,
                "목표 W/kg": tgt_wpk_str,
                "핵심 훈련 효과": effect,
            }
        )
    return pd.DataFrame(rows)


def build_dynamic_training_prescriptions(target_ftp: float) -> list[dict[str, str]]:
    """시뮬레이션 목표 FTP에 맞춰 동적으로 계산된 핵심 훈련 처방 3종을 반환한다."""
    z2_lo = round(target_ftp * 0.56)
    z2_hi = round(target_ftp * 0.75)
    ss_lo = round(target_ftp * 0.88)
    ss_hi = round(target_ftp * 0.94)
    thr_lo = round(target_ftp * 0.95)
    thr_hi = round(target_ftp * 1.02)
    vo2_lo = round(target_ftp * 1.18)
    vo2_hi = round(target_ftp * 1.25)
    rec_w = round(target_ftp * 0.50)

    return [
        {
            "title": "[Z2] 유산소 & 상한 가이드 (56~75% FTP)",
            "range": f"{z2_lo} ~ {z2_hi} W (상한선 {z2_hi} W)",
            "protocol": f"주 2~3회 60~90분 + 격주 2.5~3시간 롱라이드 ({z2_hi}W 이하 철저 유지)",
            "note": "체중 감량과 유산소 미토콘드리아 발달을 동시에 노리는 핵심 베이스 훈련입니다.",
        },
        {
            "title": "[SST/Z4] 2x20분 역치 & 스위트스팟 (88~94% / 95~102% FTP)",
            "range": f"스위트스팟 {ss_lo}~{ss_hi} W · 역치 {thr_lo}~{thr_hi} W",
            "protocol": f"스위트스팟 3x15분({ss_lo}~{ss_hi}W) 또는 역치 2x20분({thr_lo}~{thr_hi}W, 휴식 8분)",
            "note": "남산·북악 등 지속 업힐에서 목표 파워를 끝까지 밀어붙이는 역치 지구력을 키웁니다.",
        },
        {
            "title": "[Z5] 30/30 고강도 VO2max 인터벌 (118~125% FTP)",
            "range": f"온 {vo2_lo}~{vo2_hi} W / 오프 {rec_w} W",
            "protocol": f"30초 {vo2_lo}~{vo2_hi}W / 30초 {rec_w}W x 12회 (2~3세트, 세트 간 5분 회복)",
            "note": "최대 산소 섭취량을 자극해 목표 FTP로 올라가는 상단 출력 천장을 확장합니다.",
        },
    ]


# ---------------------------------------------------------------------------
# Streamlit UI 진입점
# ---------------------------------------------------------------------------


def _escape_markdown_tilde(text: Any) -> str:
    """마크다운 텍스트의 물결표(~)가 취소선으로 오인되지 않도록 이스케이프한다."""
    return str(text).replace(r"\~", "~").replace("~", r"\~")


def _apply_wpk_preset(preset_wpk: float) -> None:
    """목표 W/kg 프리셋 버튼 클릭 시 현재 목표 체중 기준으로 필요 FTP(W)를 역산 반영한다."""
    target_weight = safe_positive_float(
        st.session_state.get("sim_target_weight"),
        DEFAULT_GOAL_WEIGHT,
        min_val=40.0,
        max_val=120.0,
    )
    required_ftp = int(round(float(preset_wpk) * target_weight))
    st.session_state["sim_target_ftp"] = max(80, min(450, required_ftp))


def _reset_simulator_to_profile(default_weight: float, default_ftp: float) -> None:
    """시뮬레이터 슬라이더를 초기 권장값(목표 체중·현재 FTP)으로 복원한다."""
    st.session_state["sim_target_weight"] = round(
        safe_positive_float(default_weight, DEFAULT_GOAL_WEIGHT, min_val=40.0, max_val=120.0), 1
    )
    st.session_state["sim_target_ftp"] = int(
        round(safe_positive_float(default_ftp, DEFAULT_CURRENT_FTP, min_val=80.0, max_val=450.0))
    )


def render_wkg_simulator(
    current_ftp: Any,
    current_weight: Any,
    bike_weight: float = DEFAULT_BIKE_WEIGHT,
    default_goal_weight: float = DEFAULT_GOAL_WEIGHT,
    default_goal_ftp: float | None = None,
) -> None:
    """가상 W/kg & 남산·북악 업힐 클라이밍 시뮬레이터 UI를 렌더링한다."""
    safe_cur_ftp = safe_positive_float(current_ftp, DEFAULT_CURRENT_FTP, min_val=50.0, max_val=600.0)
    safe_cur_weight = safe_positive_float(current_weight, DEFAULT_CURRENT_WEIGHT, min_val=35.0, max_val=180.0)
    safe_bike_weight = safe_positive_float(bike_weight, DEFAULT_BIKE_WEIGHT, min_val=4.0, max_val=25.0)
    safe_default_goal_weight = safe_positive_float(
        default_goal_weight, DEFAULT_GOAL_WEIGHT, min_val=40.0, max_val=120.0
    )
    safe_default_goal_ftp = safe_positive_float(
        default_goal_ftp if default_goal_ftp is not None else safe_cur_ftp,
        safe_cur_ftp,
        min_val=80.0,
        max_val=450.0,
    )

    # 세션 상태 안전 초기화 (최초 1회)
    if "sim_target_weight" not in st.session_state:
        st.session_state["sim_target_weight"] = round(safe_default_goal_weight, 1)
    if "sim_target_ftp" not in st.session_state:
        st.session_state["sim_target_ftp"] = int(round(safe_default_goal_ftp))

    uic.render_subpage_glass_header(
        title="가상 W/kg & 남산·북악 업힐 시뮬레이터",
        subtitle=(
            f"기준 프로필 FTP {safe_cur_ftp:.0f}W · 체중 {safe_cur_weight:.1f}kg "
            f"({safe_cur_ftp / safe_cur_weight:.2f} W/kg) · 자전거 {safe_bike_weight:.1f}kg "
            "· 뉴턴-랩슨 물리 방정식(Crr 0.004, CdA 0.32)"
        ),
        badge_text=get_coggan_category(safe_cur_ftp / safe_cur_weight),
        icon_name="sim",
    )

    # -----------------------------------------------------------------------
    # 1. 목표 W/kg 원클릭 프리셋 버튼 & 인터랙티브 슬라이더
    # -----------------------------------------------------------------------
    with st.container(border=True):
        st.markdown("##### 목표 W/kg 원클릭 프리셋 (현재 선택된 목표 체중 기준 필요 FTP 자동 역산)")
        with st.container(key="sim_preset_grid"):
            preset_cols = st.columns([1, 1, 1, 1, 1.1])
            for idx, preset_val in enumerate(WPK_PRESETS):
                with preset_cols[idx]:
                    st.button(
                        f"목표 {preset_val:.1f} W/kg",
                        key=f"btn_preset_wpk_{preset_val:.1f}",
                        width="stretch",
                        on_click=_apply_wpk_preset,
                        args=(preset_val,),
                    )
            with preset_cols[4]:
                st.button(
                    "기본값 복원",
                    key="btn_reset_wkg_simulator",
                    width="stretch",
                    on_click=_reset_simulator_to_profile,
                    args=(safe_default_goal_weight, safe_default_goal_ftp),
                )

        slider_col1, slider_col2 = st.columns(2)
        with slider_col1:
            target_weight = float(
                st.slider(
                    "목표 체중 (kg)",
                    min_value=40.0,
                    max_value=120.0,
                    step=0.1,
                    format="%.1f kg",
                    key="sim_target_weight",
                )
            )
        with slider_col2:
            target_ftp = float(
                st.slider(
                    "목표 FTP (W)",
                    min_value=80,
                    max_value=450,
                    step=1,
                    format="%d W",
                    key="sim_target_ftp",
                )
            )

    # -----------------------------------------------------------------------
    # 2. 실시간 KPI 델타 카드 (4열 st.metric) & Coggan 라이더 등급 변화
    # -----------------------------------------------------------------------
    cur_wpk = safe_cur_ftp / safe_cur_weight
    tgt_wpk = target_ftp / target_weight
    delta_wpk = tgt_wpk - cur_wpk
    delta_ftp = target_ftp - safe_cur_ftp
    delta_weight = target_weight - safe_cur_weight

    # 현재 체중 미감량 시 동일 목표 W/kg 달성에 필요한 FTP 및 감량 절약 와트
    needed_ftp_no_loss = tgt_wpk * safe_cur_weight
    saved_watts_by_weight_loss = needed_ftp_no_loss - target_ftp

    cur_category = get_coggan_category(cur_wpk)
    tgt_category = get_coggan_category(tgt_wpk)

    with st.container(key="sim_kpi_4col"):
        kpi_cols = st.columns(4)
        kpi_cols[0].metric(
            "시뮬레이션 W/kg",
            f"{tgt_wpk:.2f} W/kg",
            **uic.build_metric_delta_kwargs(
                delta_wpk,
                precision=2,
                unit=" W/kg",
                context=f"현재 {cur_wpk:.2f}",
                zero_text=f"- (현재 {cur_wpk:.2f} 유지)",
            ),
        )
        kpi_cols[1].metric(
            "목표 FTP 변화량",
            f"{target_ftp:.0f} W",
            **uic.build_metric_delta_kwargs(
                delta_ftp,
                precision=0,
                unit=" W",
                context=f"현재 {safe_cur_ftp:.0f}W",
                zero_text=f"- (현재 {safe_cur_ftp:.0f}W 유지)",
            ),
        )
        kpi_cols[2].metric(
            "목표 체중 변화량",
            f"{target_weight:.1f} kg",
            **uic.build_metric_delta_kwargs(
                delta_weight,
                precision=1,
                unit=" kg",
                context=f"현재 {safe_cur_weight:.1f}kg",
                inverse=True,
                zero_text=f"- (현재 {safe_cur_weight:.1f}kg 유지)",
            ),
        )
        saved_w_round = round(saved_watts_by_weight_loss)
        kpi_cols[3].metric(
            "미감량 시 필요 FTP",
            f"{needed_ftp_no_loss:.0f} W",
            **uic.build_metric_delta_kwargs(
                saved_watts_by_weight_loss,
                precision=0,
                unit=" W",
                context="감량 절약" if saved_w_round > 0 else "증량 추가 부담",
                zero_text="- (체중 변동 없음)",
            ),
        )

    if cur_category != tgt_category:
        st.success(f"**Coggan 라이더 등급 변화**: `{cur_category}` → **`{tgt_category}`** (목표 달성 시 등급 상승)")
    else:
        st.info(f"**Coggan 라이더 등급**: 현재 `{cur_category}` → 시뮬레이션 `{tgt_category}`")

    # -----------------------------------------------------------------------
    # 3. 남산 & 북악 클라이밍 타임 예측기 (뉴턴-랩슨 물리 방정식)
    # -----------------------------------------------------------------------
    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)
    st.markdown("#### 남산 · 북악 클라이밍 타임 예측기 (물리 시뮬레이션)")

    namsan = predict_climb_comparison(
        course_key="namsan",
        current_ftp=safe_cur_ftp,
        current_weight=safe_cur_weight,
        target_ftp=target_ftp,
        target_weight=target_weight,
        bike_weight=safe_bike_weight,
    )
    bukak = predict_climb_comparison(
        course_key="bukak",
        current_ftp=safe_cur_ftp,
        current_weight=safe_cur_weight,
        target_ftp=target_ftp,
        target_weight=target_weight,
        bike_weight=safe_bike_weight,
    )

    climb_cols = st.columns(2)
    for col_ctx, res in zip(climb_cols, [namsan, bukak]):
        with col_ctx:
            saved = float(res["saved_seconds"])
            speed_diff = float(res["target_speed_kmh"]) - float(res["current_speed_kmh"])
            if saved > 0.05:
                saved_label = f"-{saved:.1f}초 단축"
                tone_cls = " is-saved"
            elif saved < -0.05:
                saved_label = f"+{abs(saved):.1f}초 증가"
                tone_cls = " is-slower"
            else:
                saved_label = "변화 없음 (0.0초)"
                tone_cls = ""

            speed_arrow_str = uic.format_delta_arrow_text(speed_diff, precision=1, unit=" km/h")
            speed_delta_text = f"평속 {speed_arrow_str}" if speed_arrow_str != "-" else "평속 - (변동 없음)"

            climb_card_html = (
                "<div class='glass-card'>"
                "<div class='climb-course-header'>"
                f"<h4 class='climb-course-title'>{html.escape(str(res['course_name']))}</h4>"
                f"<div class='climb-course-sub'>{html.escape(str(res['subtitle']))}</div>"
                "</div>"
                "<div class='climb-sub-grid'>"
                "<div class='climb-sub-box'>"
                "<div class='climb-sub-label'>현재 예상 기록</div>"
                f"<div class='climb-sub-value tabular-nums'>{html.escape(str(res['current_time_str']))}</div>"
                f"<div class='climb-sub-delta tabular-nums'>{res['current_speed_kmh']:.1f} km/h ({res['current_power_w']:.0f}W)</div>"
                "</div>"
                "<div class='climb-sub-box'>"
                "<div class='climb-sub-label'>목표 예상 기록</div>"
                f"<div class='climb-sub-value tabular-nums'>{html.escape(str(res['target_time_str']))}</div>"
                f"<div class='climb-sub-delta tabular-nums'>{res['target_speed_kmh']:.1f} km/h ({res['target_power_w']:.0f}W)</div>"
                "</div>"
                "<div class='climb-sub-box'>"
                "<div class='climb-sub-label'>예상 시간 변화</div>"
                f"<div class='climb-sub-value{tone_cls} tabular-nums'>{html.escape(saved_label)}</div>"
                f"<div class='climb-sub-delta{tone_cls} tabular-nums'>{html.escape(speed_delta_text)}</div>"
                "</div>"
                "</div>"
                "</div>"
            )
            st.markdown(climb_card_html, unsafe_allow_html=True)

    # -----------------------------------------------------------------------
    # 4. Plotly 파워 지속 곡선 비교 차트
    # -----------------------------------------------------------------------
    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        power_curve_fig = build_power_curve_figure(
            current_ftp=safe_cur_ftp,
            current_weight=safe_cur_weight,
            target_ftp=target_ftp,
            target_weight=target_weight,
        )
        st.plotly_chart(
            power_curve_fig,
            width="stretch",
            config={"displayModeBar": False, "responsive": True},
        )

    # -----------------------------------------------------------------------
    # 5. 동적 훈련 처방 카드 & Coggan 7존 + Sweet Spot 비교표
    # -----------------------------------------------------------------------
    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)
    st.markdown(f"#### 목표 FTP ({target_ftp:.0f}W) 기준 동적 훈련 처방")
    prescriptions = build_dynamic_training_prescriptions(target_ftp)
    rx_cols = st.columns(3)
    for col_ctx, item in zip(rx_cols, prescriptions):
        with col_ctx:
            with st.container(border=True):
                st.markdown(f"**{_escape_markdown_tilde(item['title'])}**")
                st.markdown(f"목표 출력: **`{item['range']}`**")
                st.markdown(f"- {_escape_markdown_tilde(item['protocol'])}")
                st.caption(_escape_markdown_tilde(item["note"]))

    st.markdown(f"#### Coggan 7존 + Sweet Spot 비교표 (현재 {safe_cur_ftp:.0f}W vs 목표 {target_ftp:.0f}W)")
    zone_compare_df = build_coggan_zone_comparison_df(
        current_ftp=safe_cur_ftp,
        current_weight=safe_cur_weight,
        target_ftp=target_ftp,
        target_weight=target_weight,
    )
    st.dataframe(zone_compare_df, width="stretch", hide_index=True)
