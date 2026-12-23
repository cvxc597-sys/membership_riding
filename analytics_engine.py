"""순수 Python/Pandas/NumPy 기반 스포츠 사이언스 퍼포먼스 정밀 분석 엔진.

- 외부 AI/LLM API 호출 없이 로컬 수치 연산만으로 동작한다.
- Google Sheets의 users/activities 시트에 신규 컬럼이 없거나 활동이 비어 있어도
  안전한 기본값(FTP=225W, weight_kg=77.9, goal_weight_kg=67.0, goal_w_per_kg=3.50)과
  .get() 폴백으로 크래시 없이 동작한다.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any

import numpy as np
import pandas as pd

UI_THEME_VERSION = "glassmorphism_v7"

# ---------------------------------------------------------------------------
# 기본 폴백 상수 및 표준 스포츠 사이언스 기준표
# ---------------------------------------------------------------------------

DEFAULT_FTP_W = 225.0
DEFAULT_WEIGHT_KG = 77.9
DEFAULT_GOAL_WEIGHT_KG = 67.0
DEFAULT_GOAL_W_PER_KG = 3.50

DURATION_ORDER = ["15s", "1m", "2m", "5m", "10m", "20m", "60m"]

DURATION_LABELS: dict[str, str] = {
    "15s": "15초 (스프린트)",
    "1m": "1분 (무산소)",
    "2m": "2분 (무산소/VO2)",
    "5m": "5분 (VO2max)",
    "10m": "10분 (상위 역치)",
    "20m": "20분 (역치/FTP)",
    "60m": "60분 (지속력)",
}

# 표준 FTP 대비 비율 밴드 (%) — (하한%, 상한%, 영역 코드, 영역 한글명)
STANDARD_FTP_BANDS: dict[str, tuple[float, float, str, str]] = {
    "15s": (250.0, 330.0, "sprint", "스프린트"),
    "1m": (165.0, 205.0, "anaerobic", "무산소"),
    "2m": (138.0, 162.0, "anaerobic", "무산소"),
    "5m": (116.0, 130.0, "vo2max", "VO2max"),
    "10m": (107.0, 116.0, "vo2max", "VO2max"),
    "20m": (103.0, 108.0, "threshold", "역치"),
    "60m": (93.0, 100.0, "threshold", "역치"),
}

DOMAIN_LABELS: dict[str, str] = {
    "sprint": "스프린트 (신경근 파워)",
    "anaerobic": "무산소 용량 (1~2분)",
    "vo2max": "VO2max (5~10분)",
    "threshold": "역치 지속력 (20~60분)",
}

PEAK_COLUMN_CANDIDATES: dict[str, list[str]] = {
    "15s": ["peak_15s", "max_watts_15s", "best_15s_w"],
    "1m": ["peak_1m", "peak_60s", "max_watts_1m", "best_1m_w"],
    "2m": ["peak_2m", "peak_120s", "max_watts_2m", "best_2m_w"],
    "5m": ["peak_5m", "peak_300s", "max_watts_5m", "best_5m_w"],
    "10m": ["peak_10m", "peak_600s", "max_watts_10m", "best_10m_w"],
    "20m": ["peak_20m", "peak_1200s", "max_watts_20m", "best_20m_w"],
    "60m": ["peak_60m", "peak_3600s", "max_watts_60m", "best_60m_w"],
}


# ---------------------------------------------------------------------------
# 내부 안전 변환 유틸리티
# ---------------------------------------------------------------------------


def _safe_positive_float(value: Any, default: float) -> float:
    """양수 float으로 안전 변환하며, 결측/0 이하/파싱 실패 시 기본값을 반환한다."""
    try:
        if value is None:
            return float(default)
        text = str(value).strip()
        if not text or text.lower() in {"nan", "none", "null", "nat", "-"}:
            return float(default)
        parsed = float(text)
        return parsed if np.isfinite(parsed) and parsed > 0.0 else float(default)
    except (TypeError, ValueError):
        return float(default)


def _safe_optional_positive_float(value: Any) -> float | None:
    """유효한 양수(>0)면 float을 반환하고, 결측치(None, NaN, 빈 값, 0 이하)면 None을 반환한다."""
    try:
        if value is None:
            return None
        text = str(value).strip()
        if not text or text.lower() in {"nan", "none", "null", "nat", "-"}:
            return None
        parsed = float(text)
        return parsed if np.isfinite(parsed) and parsed > 0.0 else None
    except (TypeError, ValueError):
        return None


def _normalize_single_local_datetime_text(val: Any) -> Any:
    """개별 날짜 셀 문자열에서 한국어 오전/오후 및 로컬 타임존 접미사를 제거해 naive 문자열로 정제한다."""
    if val is None or (isinstance(val, float) and np.isnan(val)):
        return pd.NaT
    if isinstance(val, (pd.Timestamp, datetime)):
        ts = pd.Timestamp(val)
        return ts.tz_localize(None) if ts.tzinfo is not None else ts

    raw = str(val).strip()
    if not raw or raw.lower() in {"nan", "nat", "none", "null", "--", "-"}:
        return pd.NaT

    is_pm = "오후" in raw
    is_am = "오전" in raw
    if is_pm or is_am:
        kor = raw.replace("오전", " ").replace("오후", " ")
        kor = re.sub(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", r"\1-\2-\3", kor)
        kor = re.sub(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?", r"\1-\2-\3", kor)
        kor = re.sub(r"\s+", " ", kor).strip()
        ts_kor = pd.to_datetime(kor, errors="coerce")
        if pd.isna(ts_kor):
            return pd.NaT
        if ts_kor.tzinfo is not None:
            ts_kor = ts_kor.tz_localize(None)
        if is_pm and ts_kor.hour < 12:
            ts_kor = ts_kor + timedelta(hours=12)
        elif is_am and ts_kor.hour == 12:
            ts_kor = ts_kor - timedelta(hours=12)
        return ts_kor

    # 로컬 시각 문자열 끝에 붙은 'Z' 또는 '+09:00'/'-05:00' 오프셋을 제거해 혼합 타임존 충돌 방지
    stripped = re.sub(r"(?:Z|[+-]\d{2}:?\d{2})$", "", raw).strip()
    stripped = re.sub(r"^(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?", r"\1-\2-\3", stripped)
    return stripped


def _parse_local_datetime(series: pd.Series) -> pd.Series:
    """혼합 포맷·타임존·결측치가 섞인 날짜 Series를 항상 datetime64 naive Series로 안전 변환한다."""
    if series is None or len(series) == 0:
        idx = series.index if isinstance(series, pd.Series) else None
        return pd.Series(dtype="datetime64[ns]", index=idx)

    normalized = series.map(_normalize_single_local_datetime_text)
    try:
        parsed = pd.to_datetime(normalized, errors="coerce", format="mixed")
    except TypeError:
        parsed = pd.to_datetime(normalized, errors="coerce")
    except ValueError:
        parsed = pd.to_datetime(normalized, errors="coerce", utc=True)

    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        return parsed.dt.tz_localize(None)

    if not pd.api.types.is_datetime64_any_dtype(parsed):
        # object dtype 폴백 시 .dt 접근자를 호출하지 않고 원소별로 naive Timestamp 변환
        def _to_naive_ts(x: Any) -> Any:
            if x is None or pd.isna(x):
                return pd.NaT
            ts = pd.to_datetime(x, errors="coerce")
            if pd.isna(ts):
                return pd.NaT
            return ts.tz_localize(None) if getattr(ts, "tzinfo", None) is not None else ts

        parsed = pd.to_datetime(parsed.map(_to_naive_ts), errors="coerce")
        if isinstance(parsed.dtype, pd.DatetimeTZDtype):
            parsed = parsed.dt.tz_localize(None)

    return parsed


def _is_scalar_like(value: Any) -> bool:
    """스칼라(숫자·문자열·0차원 ndarray) 입력 여부를 판별한다."""
    if isinstance(value, np.ndarray):
        return value.ndim == 0
    return np.isscalar(value)


def _to_clean_float_ndarray(values: Any, target_len: int | None = None, non_negative: bool = True) -> np.ndarray:
    """빈 DataFrame/Series/0 길이/스칼라/결측치 입력을 안전한 1차원 float64 배열로 정규화한다."""
    if values is None:
        return np.zeros(target_len or 0, dtype=float)
    if isinstance(values, pd.DataFrame):
        if values.empty or values.shape[1] == 0:
            return np.zeros(0, dtype=float)
        values = values.iloc[:, 0]

    if _is_scalar_like(values):
        num = pd.to_numeric(pd.Series([values]), errors="coerce").to_numpy(dtype=float)
        val = float(np.nan_to_num(num[0], nan=0.0, posinf=0.0, neginf=0.0))
        if non_negative and val < 0.0:
            val = 0.0
        size = target_len if target_len is not None else 1
        return np.full(size, val, dtype=float)

    if hasattr(values, "__len__") and len(values) == 0:
        return np.zeros(0, dtype=float)

    ser = values if isinstance(values, pd.Series) else pd.Series(list(np.asarray(values).ravel()))
    arr = pd.to_numeric(ser, errors="coerce").to_numpy(dtype=float)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    if non_negative:
        arr = np.maximum(arr, 0.0)
    if target_len is not None and len(arr) != target_len:
        if len(arr) == 1:
            return np.full(target_len, float(arr[0]), dtype=float)
        if len(arr) == 0:
            return np.zeros(target_len, dtype=float)
    return arr


def compute_elev_per_km(elevation_m: Any, distance_km: Any) -> float | np.ndarray:
    """거리(km) 대비 획득고도(m/km)를 단일 위치에서 0 나눗셈 없이 안전하게 계산한다.

    - None, 빈 DataFrame, 0 길이 배열/Series 입력 시 빈 float 배열(또는 0.0) 반환
    - 스칼라 입력 시 float 0.0 또는 안전한 나눗셈 스칼라 반환
    - 배열 입력 시 np.divide(..., out=np.zeros_like(...), where=dist > 0) 반환
    """
    if elevation_m is None or distance_km is None:
        if _is_scalar_like(elevation_m) and _is_scalar_like(distance_km):
            return 0.0
        return np.zeros(0, dtype=float)

    if isinstance(elevation_m, pd.DataFrame) or isinstance(distance_km, pd.DataFrame):
        if (isinstance(elevation_m, pd.DataFrame) and elevation_m.empty) or (
            isinstance(distance_km, pd.DataFrame) and distance_km.empty
        ):
            return np.zeros(0, dtype=float)

    if _is_scalar_like(elevation_m) and _is_scalar_like(distance_km):
        e_num = pd.to_numeric(pd.Series([elevation_m]), errors="coerce").to_numpy(dtype=float)[0]
        d_num = pd.to_numeric(pd.Series([distance_km]), errors="coerce").to_numpy(dtype=float)[0]
        if not np.isfinite(e_num) or not np.isfinite(d_num) or d_num <= 0.0:
            return 0.0
        e_arr = np.asarray(max(float(e_num), 0.0), dtype=float)
        d_arr = np.asarray(float(d_num), dtype=float)
        out_scalar = np.zeros_like(d_arr, dtype=float)
        np.divide(e_arr, d_arr, out=out_scalar, where=(d_arr > 0.0))
        return float(out_scalar)

    if (hasattr(elevation_m, "__len__") and not _is_scalar_like(elevation_m) and len(elevation_m) == 0) or (
        hasattr(distance_km, "__len__") and not _is_scalar_like(distance_km) and len(distance_km) == 0
    ):
        return np.zeros(0, dtype=float)

    target_len: int | None = None
    if hasattr(distance_km, "__len__") and not _is_scalar_like(distance_km):
        target_len = len(distance_km)
    elif hasattr(elevation_m, "__len__") and not _is_scalar_like(elevation_m):
        target_len = len(elevation_m)

    dist_arr = _to_clean_float_ndarray(distance_km, target_len=target_len, non_negative=True)
    elev_arr = _to_clean_float_ndarray(elevation_m, target_len=len(dist_arr), non_negative=True)
    if dist_arr.size == 0 or elev_arr.size == 0:
        return np.zeros(0, dtype=float)

    elev_b, dist_b = np.broadcast_arrays(elev_arr, dist_arr)
    out = np.zeros_like(dist_b, dtype=float)
    valid_mask = np.isfinite(dist_b) & (dist_b > 0.0) & np.isfinite(elev_b)
    np.divide(elev_b, dist_b, out=out, where=valid_mask)
    return out


def estimate_if_and_tss_arrays(
    moving_time_s: np.ndarray | pd.Series,
    effective_watts: np.ndarray | pd.Series,
    ftp_w: float,
    average_heartrate: np.ndarray | pd.Series | None = None,
    max_heartrate: np.ndarray | pd.Series | None = None,
    distance_m: np.ndarray | pd.Series | None = None,
    elevation_gain_m: np.ndarray | pd.Series | None = None,
    existing_if: np.ndarray | pd.Series | None = None,
    existing_tss: np.ndarray | pd.Series | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """유효파워/FTP 기반 IF·추정 TSS를 계산하고, 파워 미보유 행은 심박·속도 기반 폴백으로 채운다.

    우선순위:
    1. existing_tss > 0 이면 해당 TSS 유지 (IF는 파워 기반 또는 TSS 역산)
    2. effective_watts > 0 & ftp_w > 0 이면 표준 공식: moving_time_h * (eff_w / ftp_w)^2 * 100
    3. 파워 미보유 & average_heartrate > 0 이면 역치심박(LTHR≈0.88*HRmax) 대비 심박 비율 폴백
    4. 파워·심박 모두 미보유 & moving_time_s > 0 이면 평균속도+경사도(또는 실내 기본 강도 0.65) 폴백
    """
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    if moving_time_s is None or (isinstance(moving_time_s, pd.DataFrame) and moving_time_s.empty):
        return np.zeros(0, dtype=float), np.zeros(0, dtype=float)
    if hasattr(moving_time_s, "__len__") and not _is_scalar_like(moving_time_s) and len(moving_time_s) == 0:
        return np.zeros(0, dtype=float), np.zeros(0, dtype=float)

    sec_arr = _to_clean_float_ndarray(moving_time_s, non_negative=True)
    n_rows = len(sec_arr)
    if n_rows == 0:
        return np.zeros(0, dtype=float), np.zeros(0, dtype=float)

    moving_h = sec_arr / 3600.0
    eff_w = _to_clean_float_ndarray(effective_watts, target_len=n_rows, non_negative=True)
    avg_hr = (
        _to_clean_float_ndarray(average_heartrate, target_len=n_rows, non_negative=True)
        if average_heartrate is not None
        else np.zeros(n_rows, dtype=float)
    )
    max_hr = (
        _to_clean_float_ndarray(max_heartrate, target_len=n_rows, non_negative=True)
        if max_heartrate is not None
        else np.zeros(n_rows, dtype=float)
    )
    dist_km = (
        _to_clean_float_ndarray(distance_m, target_len=n_rows, non_negative=True) / 1000.0
        if distance_m is not None
        else np.zeros(n_rows, dtype=float)
    )
    elev_m = (
        _to_clean_float_ndarray(elevation_gain_m, target_len=n_rows, non_negative=True)
        if elevation_gain_m is not None
        else np.zeros(n_rows, dtype=float)
    )

    # 1) 파워 기반 표준 IF (0 나눗셈 방지 np.divide 사용)
    power_if = np.zeros_like(eff_w, dtype=float)
    if safe_ftp > 0.0:
        np.divide(eff_w, safe_ftp, out=power_if, where=(eff_w > 0.0))

    # 2) 심박 기반 폴백 IF (LTHR ≈ 0.88 * 유효 최대심박)
    est_hr_max = np.where(
        max_hr >= np.maximum(avg_hr, 140.0),
        max_hr,
        np.maximum(185.0, avg_hr * 1.12),
    )
    lthr = np.maximum(est_hr_max * 0.88, 120.0)
    hr_ratio = np.zeros_like(avg_hr, dtype=float)
    hr_valid = (avg_hr > 0.0) & (lthr > 0.0)
    np.divide(avg_hr, lthr, out=hr_ratio, where=hr_valid)
    hr_if = np.where(hr_valid, np.clip(hr_ratio, 0.45, 1.15), 0.0)

    # 3) 이동시간 + 평균속도/경사도 기반 폴백 IF (단일 통합 compute_elev_per_km 호출)
    speed_kmh = np.zeros_like(dist_km, dtype=float)
    np.divide(dist_km, moving_h, out=speed_kmh, where=(moving_h > 0.0))
    elev_per_km = np.asarray(compute_elev_per_km(elev_m, dist_km), dtype=float)
    eq_flat_speed = speed_kmh + elev_per_km * 0.45
    speed_if = np.where(
        (moving_h > 0.0) & (dist_km > 0.0),
        np.clip(0.75 * (eq_flat_speed / 27.0), 0.45, 1.10),
        np.where(moving_h > 0.0, 0.65, 0.0),
    )

    fallback_if = np.where(power_if > 0.0, power_if, np.where(hr_if > 0.0, hr_if, speed_if))

    if existing_if is not None:
        ex_if = _to_clean_float_ndarray(existing_if, target_len=n_rows, non_negative=True)
        if_arr = np.where(ex_if > 0.0, ex_if, fallback_if)
    else:
        if_arr = fallback_if

    computed_tss = np.where((if_arr > 0.0) & (moving_h > 0.0), moving_h * (if_arr**2) * 100.0, 0.0)

    if existing_tss is not None:
        ex_tss = _to_clean_float_ndarray(existing_tss, target_len=n_rows, non_negative=True)
        tss_arr = np.where(ex_tss > 0.0, ex_tss, computed_tss)
        # 명시적 TSS만 있고 IF가 0인 경우 시간으로부터 IF 역산 보완
        denom_tss = moving_h * 100.0
        tss_ratio = np.zeros_like(moving_h, dtype=float)
        inferred_mask = (ex_tss > 0.0) & (denom_tss > 0.0)
        np.divide(ex_tss, denom_tss, out=tss_ratio, where=inferred_mask)
        inferred_if = np.where(
            inferred_mask,
            np.clip(np.sqrt(tss_ratio), 0.35, 1.50),
            0.0,
        )
        if_arr = np.where(if_arr > 0.0, if_arr, inferred_if)
    else:
        tss_arr = computed_tss

    return if_arr, tss_arr


def estimate_single_activity_tss(
    moving_time_s: float,
    average_watts: float,
    weighted_average_watts: float,
    ftp_w: float,
    average_heartrate: float = 0.0,
    max_heartrate: float = 0.0,
    distance_m: float = 0.0,
    elevation_gain_m: float = 0.0,
    explicit_tss: float = 0.0,
) -> float:
    """단일 활동의 추정 TSS(파워 미보유 시 심박·속도 폴백 포함)를 계산해 반환한다."""
    eff_w = float(weighted_average_watts) if float(weighted_average_watts or 0.0) > 0.0 else float(average_watts or 0.0)
    _, tss_arr = estimate_if_and_tss_arrays(
        moving_time_s=np.array([float(moving_time_s or 0.0)]),
        effective_watts=np.array([max(eff_w, 0.0)]),
        ftp_w=ftp_w,
        average_heartrate=np.array([float(average_heartrate or 0.0)]),
        max_heartrate=np.array([float(max_heartrate or 0.0)]),
        distance_m=np.array([float(distance_m or 0.0)]),
        elevation_gain_m=np.array([float(elevation_gain_m or 0.0)]),
        existing_tss=np.array([float(explicit_tss or 0.0)]),
    )
    return round(float(tss_arr[0]), 1)


def _prepare_activities_frame(
    activities_df: pd.DataFrame | None,
    ftp_w: float,
) -> pd.DataFrame:
    """activities DataFrame에서 필수 수치·날짜·IF·TSS 컬럼을 안전하게 보강한다."""
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    if activities_df is None or not isinstance(activities_df, pd.DataFrame) or activities_df.empty:
        return pd.DataFrame(
            columns=[
                "start_dt",
                "distance_km",
                "moving_time_s",
                "moving_time_h",
                "elevation_gain_m",
                "effective_watts",
                "intensity_factor",
                "est_tss",
            ]
        )

    df = activities_df.copy()

    # 날짜 컬럼 안전 파싱
    if "start_dt" in df.columns:
        df["start_dt"] = pd.to_datetime(df["start_dt"], errors="coerce")
        if getattr(df["start_dt"].dt, "tz", None) is not None:
            df["start_dt"] = df["start_dt"].dt.tz_localize(None)
    elif "start_date_local" in df.columns:
        df["start_dt"] = _parse_local_datetime(df["start_date_local"])
    else:
        df["start_dt"] = pd.NaT

    # 거리(km)
    if "distance_km" in df.columns:
        df["distance_km"] = pd.to_numeric(df["distance_km"], errors="coerce").fillna(0.0)
    elif "distance_m" in df.columns:
        df["distance_km"] = pd.to_numeric(df["distance_m"], errors="coerce").fillna(0.0) / 1000.0
    else:
        df["distance_km"] = 0.0

    # 주행시간(s, h)
    if "moving_time_s" in df.columns:
        df["moving_time_s"] = pd.to_numeric(df["moving_time_s"], errors="coerce").fillna(0.0)
    elif "moving_time_h" in df.columns:
        df["moving_time_s"] = pd.to_numeric(df["moving_time_h"], errors="coerce").fillna(0.0) * 3600.0
    else:
        df["moving_time_s"] = 0.0
    df["moving_time_h"] = df["moving_time_s"] / 3600.0

    # 획득고도(m)
    if "elevation_gain_m" in df.columns:
        df["elevation_gain_m"] = pd.to_numeric(df["elevation_gain_m"], errors="coerce").fillna(0.0)
    elif "total_elevation_gain_m" in df.columns:
        df["elevation_gain_m"] = pd.to_numeric(df["total_elevation_gain_m"], errors="coerce").fillna(0.0)
    else:
        df["elevation_gain_m"] = 0.0

    # 유효파워 (NP/weighted_average_watts 우선, 없으면 average_watts)
    avg_w = (
        pd.to_numeric(df["average_watts"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "average_watts" in df.columns
        else np.zeros(len(df), dtype=float)
    )
    weighted_w = (
        pd.to_numeric(df["weighted_average_watts"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "weighted_average_watts" in df.columns
        else np.zeros(len(df), dtype=float)
    )
    if "effective_watts" in df.columns:
        eff_w = pd.to_numeric(df["effective_watts"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        eff_w = np.where(eff_w > 0.0, eff_w, np.where(weighted_w > 0.0, weighted_w, avg_w))
    else:
        eff_w = np.where(weighted_w > 0.0, weighted_w, avg_w)
    df["effective_watts"] = eff_w

    avg_hr_arr = (
        pd.to_numeric(df["average_heartrate"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "average_heartrate" in df.columns
        else np.zeros(len(df), dtype=float)
    )
    max_hr_arr = (
        pd.to_numeric(df["max_heartrate"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "max_heartrate" in df.columns
        else np.zeros(len(df), dtype=float)
    )
    existing_if_arr = (
        pd.to_numeric(df["intensity_factor"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "intensity_factor" in df.columns
        else None
    )
    existing_tss_arr = (
        pd.to_numeric(df["est_tss"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "est_tss" in df.columns
        else None
    )

    if_arr, tss_arr = estimate_if_and_tss_arrays(
        moving_time_s=df["moving_time_s"].to_numpy(dtype=float),
        effective_watts=eff_w,
        ftp_w=safe_ftp,
        average_heartrate=avg_hr_arr,
        max_heartrate=max_hr_arr,
        distance_m=(df["distance_km"].to_numpy(dtype=float) * 1000.0),
        elevation_gain_m=df["elevation_gain_m"].to_numpy(dtype=float),
        existing_if=existing_if_arr,
        existing_tss=existing_tss_arr,
    )
    df["intensity_factor"] = if_arr
    df["est_tss"] = tss_arr

    return df


def extract_safe_user_profile(user: dict[str, Any] | None) -> dict[str, float]:
    """users 세션 딕셔너리에서 누락 컬럼에도 안전한 기본값으로 프로필 수치를 추출한다."""
    u = user if isinstance(user, dict) else {}
    ftp_w = _safe_positive_float(u.get("ftp_w"), DEFAULT_FTP_W)
    weight_kg = _safe_positive_float(u.get("weight_kg"), DEFAULT_WEIGHT_KG)

    # target_weight -> goal_weight_kg -> target_weight_kg -> 기본 67.0kg
    explicit_tw = _safe_optional_positive_float(u.get("target_weight"))
    explicit_tf = _safe_optional_positive_float(u.get("target_ftp"))

    raw_goal_wt: Any = explicit_tw
    if raw_goal_wt is None:
        raw_goal_wt = u.get("goal_weight_kg")
    if raw_goal_wt is None or str(raw_goal_wt).strip() == "":
        raw_goal_wt = u.get("target_weight_kg")
    goal_weight_kg = _safe_positive_float(raw_goal_wt, DEFAULT_GOAL_WEIGHT_KG)

    target_ftp_w = explicit_tf if explicit_tf is not None else _safe_positive_float(u.get("goal_ftp_w"), ftp_w)

    explicit_goal_wpk = _safe_optional_positive_float(u.get("goal_w_per_kg"))
    if explicit_goal_wpk is not None:
        goal_w_per_kg = explicit_goal_wpk
    elif explicit_tw is not None and explicit_tf is not None and explicit_tw > 0.0:
        goal_w_per_kg = explicit_tf / explicit_tw
    else:
        goal_w_per_kg = DEFAULT_GOAL_W_PER_KG

    return {
        "ftp_w": round(ftp_w, 1),
        "weight_kg": round(weight_kg, 1),
        "goal_weight_kg": round(goal_weight_kg, 1),
        "target_ftp_w": round(target_ftp_w, 1),
        "goal_w_per_kg": round(goal_w_per_kg, 2),
    }


def calculate_goal_progress_summary(
    current_weight: Any,
    current_ftp: Any,
    target_weight: Any = None,
    target_ftp: Any = None,
    start_weight: Any = None,
    start_ftp: Any = None,
) -> dict[str, Any]:
    """현재 체중·FTP 대비 목표 체중·목표 FTP·목표 W/kg 달성률(%)과 남은 수치를 계산한다.

    - 감량(start > target)과 증량(start < target) 방향을 모두 고려해 목표에 가까워질수록 진행률이 상승한다.
    - 목표 미설정(None/NaN/빈 값/0 이하) 시 에러 없이 안내 메시지 상태를 반환한다.
    """
    cur_w = _safe_positive_float(current_weight, DEFAULT_WEIGHT_KG)
    cur_f = _safe_positive_float(current_ftp, DEFAULT_FTP_W)
    tgt_w = _safe_optional_positive_float(target_weight)
    tgt_f = _safe_optional_positive_float(target_ftp)
    st_w = _safe_optional_positive_float(start_weight)
    st_f = _safe_optional_positive_float(start_ftp)

    cur_wpk = cur_f / cur_w if cur_w > 0.0 else 0.0

    if tgt_w is None or tgt_f is None:
        return {
            "has_goals": False,
            "has_partial_goal": (tgt_w is not None) or (tgt_f is not None),
            "message": "목표 체중과 FTP를 설정해보세요",
            "current_weight_kg": round(cur_w, 1),
            "current_ftp_w": round(cur_f, 1),
            "current_wpk": round(cur_wpk, 2),
            "target_weight_kg": round(tgt_w, 1) if tgt_w is not None else None,
            "target_ftp_w": round(tgt_f, 1) if tgt_f is not None else None,
            "target_wpk": None,
            "weight_progress_pct": 0.0,
            "ftp_progress_pct": 0.0,
            "wpk_progress_pct": 0.0,
            "weight_remaining_kg": None,
            "ftp_remaining_w": None,
            "wpk_remaining": None,
            "weight_remaining_text": "-",
            "ftp_remaining_text": "-",
            "wpk_remaining_text": "-",
            "weight_direction": "unset",
            "weight_achieved": False,
            "ftp_achieved": False,
            "wpk_achieved": False,
            "all_achieved": False,
        }

    tgt_wpk = tgt_f / tgt_w

    # 1) 체중 목표 방향(감량 / 증량 / 유지) 및 진행률
    if st_w is not None:
        if st_w > tgt_w + 0.04:
            w_dir = "loss"
        elif st_w < tgt_w - 0.04:
            w_dir = "gain"
        else:
            w_dir = "maintain"
    else:
        if cur_w > tgt_w + 0.04:
            w_dir = "loss"
        elif cur_w < tgt_w - 0.04:
            w_dir = "gain"
        else:
            w_dir = "maintain"

    if w_dir == "loss":
        weight_achieved = cur_w <= tgt_w + 0.04
        if weight_achieved:
            w_pct = 100.0
        elif st_w is not None and st_w > tgt_w + 0.04:
            w_pct = float(np.clip(((st_w - cur_w) / (st_w - tgt_w)) * 100.0, 0.0, 100.0))
        else:
            w_pct = float(np.clip((tgt_w / cur_w) * 100.0, 0.0, 99.9))
    elif w_dir == "gain":
        weight_achieved = cur_w >= tgt_w - 0.04
        if weight_achieved:
            w_pct = 100.0
        elif st_w is not None and st_w < tgt_w - 0.04:
            w_pct = float(np.clip(((cur_w - st_w) / (tgt_w - st_w)) * 100.0, 0.0, 100.0))
        else:
            w_pct = float(np.clip((cur_w / tgt_w) * 100.0, 0.0, 99.9))
    else:
        weight_achieved = abs(cur_w - tgt_w) <= 0.04
        if weight_achieved:
            w_pct = 100.0
        else:
            w_pct = float(np.clip((min(cur_w, tgt_w) / max(cur_w, tgt_w)) * 100.0, 0.0, 99.9))

    w_diff = round(tgt_w - cur_w, 1)
    if weight_achieved:
        if w_dir == "loss" and cur_w < tgt_w - 0.05:
            w_rem_text = f"목표 달성 완료! ({cur_w - tgt_w:.1f}kg 초과 감량)"
        elif w_dir == "gain" and cur_w > tgt_w + 0.05:
            w_rem_text = f"목표 달성 완료! (+{cur_w - tgt_w:.1f}kg 초과 달성)"
        else:
            w_rem_text = "목표 달성 완료!"
    else:
        w_rem_text = f"목표까지 {w_diff:+.1f}kg"

    # 2) FTP 목표 진행률
    ftp_achieved = cur_f >= tgt_f - 0.05
    if ftp_achieved:
        f_pct = 100.0
    elif st_f is not None and st_f < tgt_f - 0.05:
        f_pct = float(np.clip(((cur_f - st_f) / (tgt_f - st_f)) * 100.0, 0.0, 100.0))
    else:
        f_pct = float(np.clip((cur_f / tgt_f) * 100.0, 0.0, 99.9))

    f_diff = round(tgt_f - cur_f, 1)
    if ftp_achieved:
        over_w = round(cur_f - tgt_f, 1)
        if over_w >= 0.5:
            over_str = f"+{int(round(over_w))}W" if abs(over_w - round(over_w)) < 0.05 else f"+{over_w:.1f}W"
            f_rem_text = f"목표 달성 완료! ({over_str} 초과 달성)"
        else:
            f_rem_text = "목표 달성 완료!"
    else:
        diff_str = f"{int(round(f_diff)):+d}W" if abs(f_diff - round(f_diff)) < 0.05 else f"{f_diff:+.1f}W"
        f_rem_text = f"목표까지 {diff_str}"

    # 3) 종합 W/kg 진행률
    all_achieved = bool(weight_achieved and ftp_achieved)
    wpk_achieved = bool(all_achieved or (cur_wpk >= tgt_wpk - 0.005))
    st_wpk = (st_f / st_w) if (st_f is not None and st_w is not None and st_w > 0.0) else None
    if wpk_achieved:
        wpk_pct = 100.0
    elif st_wpk is not None and st_wpk < tgt_wpk - 0.005:
        wpk_pct = float(np.clip(((cur_wpk - st_wpk) / (tgt_wpk - st_wpk)) * 100.0, 0.0, 100.0))
    else:
        wpk_pct = float(np.clip((cur_wpk / tgt_wpk) * 100.0, 0.0, 99.9)) if tgt_wpk > 0.0 else 0.0

    wpk_diff = round(tgt_wpk - cur_wpk, 2)
    if wpk_achieved:
        over_wpk = round(cur_wpk - tgt_wpk, 2)
        if over_wpk >= 0.01:
            wpk_rem_text = f"목표 달성 완료! (+{over_wpk:.2f} W/kg 초과 달성)"
        else:
            wpk_rem_text = "목표 달성 완료!"
    else:
        wpk_rem_text = f"목표까지 {wpk_diff:+.2f} W/kg"

    return {
        "has_goals": True,
        "has_partial_goal": False,
        "message": "모든 목표를 달성했습니다!" if all_achieved else "목표를 향해 진행 중입니다.",
        "current_weight_kg": round(cur_w, 1),
        "current_ftp_w": round(cur_f, 1),
        "current_wpk": round(cur_wpk, 2),
        "target_weight_kg": round(tgt_w, 1),
        "target_ftp_w": round(tgt_f, 1),
        "target_wpk": round(tgt_wpk, 2),
        "weight_progress_pct": round(w_pct, 1),
        "ftp_progress_pct": round(f_pct, 1),
        "wpk_progress_pct": round(wpk_pct, 1),
        "weight_remaining_kg": w_diff,
        "ftp_remaining_w": f_diff,
        "wpk_remaining": wpk_diff,
        "weight_remaining_text": w_rem_text,
        "ftp_remaining_text": f_rem_text,
        "wpk_remaining_text": wpk_rem_text,
        "weight_direction": w_dir,
        "weight_achieved": weight_achieved,
        "ftp_achieved": ftp_achieved,
        "wpk_achieved": wpk_achieved,
        "all_achieved": all_achieved,
    }


def estimate_peaks_from_activities(
    activities_df: pd.DataFrame | None,
    ftp_w: float = DEFAULT_FTP_W,
) -> tuple[dict[str, float], bool]:
    """활동 기록의 피크 컬럼 또는 평균/가중/최대 파워를 기반으로 15s~60m 피크 파워를 추정한다.

    반환값: (peaks_dict, is_estimated)
    """
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    peaks: dict[str, float] = {}
    has_direct_peak_cols = False

    # 1) 시트에 명시적 시간대별 피크 컬럼(peak_15s 등)이 있으면 최우선 사용
    if activities_df is not None and isinstance(activities_df, pd.DataFrame) and not activities_df.empty:
        for dur in DURATION_ORDER:
            for col in PEAK_COLUMN_CANDIDATES[dur]:
                if col in activities_df.columns:
                    col_vals = pd.to_numeric(activities_df[col], errors="coerce").dropna()
                    pos_vals = col_vals[col_vals > 0.0]
                    if not pos_vals.empty:
                        peaks[dur] = round(float(pos_vals.max()), 1)
                        has_direct_peak_cols = True
                        break

    if len(peaks) == len(DURATION_ORDER):
        return peaks, False

    # 2) 피크 컬럼이 부족한 경우 활동 기록의 파워 통계 + 표준 FTP 커브로 합리적 추정
    base_df = _prepare_activities_frame(activities_df, safe_ftp)
    obs_max_power = 0.0
    obs_20m_best = 0.0
    obs_60m_best = 0.0

    if not base_df.empty:
        valid_eff = base_df[base_df["effective_watts"] > 0.0]
        if not valid_eff.empty:
            obs_max_power = float(valid_eff["effective_watts"].max())
            rides_20m = valid_eff[valid_eff["moving_time_s"] >= 1200.0]
            if not rides_20m.empty:
                obs_20m_best = float(rides_20m["effective_watts"].max())
            rides_60m = valid_eff[valid_eff["moving_time_s"] >= 3600.0]
            if not rides_60m.empty:
                obs_60m_best = float(rides_60m["effective_watts"].max())

        # max_watts 컬럼이 존재하는 경우 15s 추정의 상한 참고값으로 반영
        if "max_watts" in base_df.columns:
            max_w_series = pd.to_numeric(base_df["max_watts"], errors="coerce").dropna()
            if not max_w_series.empty and float(max_w_series.max()) > 0.0:
                peaks.setdefault("15s", round(float(max_w_series.max()) * 0.85, 1))

    # 누락된 구간은 표준 밴드 중앙값 및 관측 활동 최대 파워를 조합해 추정
    for dur in DURATION_ORDER:
        if dur in peaks:
            continue
        low_pct, high_pct, _, _ = STANDARD_FTP_BANDS[dur]
        mid_ratio = ((low_pct + high_pct) / 2.0) / 100.0
        estimated_w = safe_ftp * mid_ratio

        if dur == "20m" and obs_20m_best > 0.0:
            estimated_w = max(obs_20m_best, safe_ftp * 1.03)
        elif dur == "60m" and obs_60m_best > 0.0:
            estimated_w = max(obs_60m_best, safe_ftp * 0.93)
        elif dur in {"5m", "10m"} and obs_max_power > estimated_w:
            estimated_w = obs_max_power

        peaks[dur] = round(float(estimated_w), 1)

    return peaks, (not has_direct_peak_cols)


# ---------------------------------------------------------------------------
# 1. 파워 프로파일 & FTP 대비 비율 강점/약점 진단
# ---------------------------------------------------------------------------


def analyze_power_profile(
    peaks_w: dict[str, float] | None = None,
    ftp_w: float = DEFAULT_FTP_W,
    weight_kg: float = DEFAULT_WEIGHT_KG,
    activities_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """15s~60m 피크 파워를 표준 FTP 비율 밴드와 비교해 강점·약점 및 라이더 성향을 판정한다."""
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    safe_weight = _safe_positive_float(weight_kg, DEFAULT_WEIGHT_KG)

    estimated_peaks, is_estimated = estimate_peaks_from_activities(activities_df, safe_ftp)
    used_peaks: dict[str, float] = {}
    user_supplied_any = False

    for dur in DURATION_ORDER:
        raw_val = peaks_w.get(dur) if isinstance(peaks_w, dict) else None
        if raw_val is not None and _safe_positive_float(raw_val, 0.0) > 0.0:
            used_peaks[dur] = round(float(raw_val), 1)
            user_supplied_any = True
        else:
            used_peaks[dur] = estimated_peaks[dur]

    if user_supplied_any and isinstance(peaks_w, dict) and all(
        _safe_positive_float(peaks_w.get(d), 0.0) > 0.0 for d in DURATION_ORDER
    ):
        is_estimated = False

    rows: list[dict[str, Any]] = []
    domain_scores: dict[str, list[float]] = {k: [] for k in DOMAIN_LABELS}
    domain_status_flags: dict[str, list[str]] = {k: [] for k in DOMAIN_LABELS}

    for dur in DURATION_ORDER:
        low_pct, high_pct, domain_code, domain_kr = STANDARD_FTP_BANDS[dur]
        mid_pct = (low_pct + high_pct) / 2.0
        half_span = max((high_pct - low_pct) / 2.0, 1.0)

        actual_w = used_peaks[dur]
        actual_wpk = actual_w / safe_weight
        ftp_ratio_pct = (actual_w / safe_ftp) * 100.0

        target_w = safe_ftp * (mid_pct / 100.0)
        target_wpk = target_w / safe_weight

        # 밴드 중앙 대비 정규화 편차 (+1 초과: 강점, -1 미만: 약점)
        norm_score = (ftp_ratio_pct - mid_pct) / half_span
        domain_scores[domain_code].append(norm_score)

        if ftp_ratio_pct > high_pct:
            grade = "강점 (상회)"
            domain_status_flags[domain_code].append("strong")
        elif ftp_ratio_pct < low_pct:
            grade = "약점 (보강 필요)"
            domain_status_flags[domain_code].append("weak")
        else:
            grade = "균형 (표준)"
            domain_status_flags[domain_code].append("balanced")

        rows.append(
            {
                "duration": dur,
                "구간": DURATION_LABELS[dur],
                "영역": domain_kr,
                "현재 파워 (W)": round(actual_w, 1),
                "현재 W/kg": round(actual_wpk, 2),
                "Coggan 목표 (W)": round(target_w, 1),
                "Coggan 목표 W/kg": round(target_wpk, 2),
                "FTP 대비 (%)": round(ftp_ratio_pct, 1),
                "표준 밴드 (%)": f"{low_pct:.0f}~{high_pct:.0f}%",
                "진단": grade,
                "norm_score": round(norm_score, 2),
            }
        )

    profile_df = pd.DataFrame(rows)

    domain_avg_score: dict[str, float] = {
        dom: float(np.mean(scores)) if scores else 0.0
        for dom, scores in domain_scores.items()
    }

    strong_domains = [
        dom for dom, flags in domain_status_flags.items()
        if "strong" in flags or domain_avg_score[dom] >= 0.75
    ]
    weak_domains = [
        dom for dom, flags in domain_status_flags.items()
        if "weak" in flags or domain_avg_score[dom] <= -0.75
    ]

    # 밴드 밖 이탈이 없을 때도 상대적 최강·최약 영역을 1개씩 보조 제시
    sorted_domains = sorted(domain_avg_score.items(), key=lambda x: x[1], reverse=True)
    if not strong_domains and sorted_domains:
        strong_domains = [sorted_domains[0][0]]
    if not weak_domains and sorted_domains:
        if sorted_domains[-1][1] < -0.25:
            weak_domains = [sorted_domains[-1][0]]

    # 라이더 성향 판정
    top_domain, top_score = sorted_domains[0]
    bottom_domain, bottom_score = sorted_domains[-1]
    spread = top_score - bottom_score
    ftp_wpk = safe_ftp / safe_weight

    if spread < 0.8:
        rider_type = "올라운더 (All-Rounder)"
        rider_summary = "전 구간이 표준 FTP 비율 밴드 안에서 고르게 발달된 균형형 라이더입니다."
    elif top_domain == "sprint":
        rider_type = "스프린터 (Sprinter)"
        rider_summary = "15초 순간 폭발력이 강점입니다. 장시간 업힐·역치 지속력을 보완하면 종합 퍼포먼스가 크게 올라갑니다."
    elif top_domain == "anaerobic":
        rider_type = "펀처 (Puncheur)"
        rider_summary = "1~2분 짧고 강한 어택과 낙타등 코스 돌파에 강점이 있습니다."
    elif top_domain == "vo2max":
        rider_type = "어태커 / VO2max형 (Pursuiter)"
        rider_summary = "5~10분 중거리 업힐과 고강도 페이스 유지 능력이 뛰어납니다."
    else:
        if ftp_wpk >= 3.5 or safe_weight <= 68.0:
            rider_type = "클라이머 / 템포리스트 (Climber)"
            rider_summary = "20~60분 역치 지속력이 강점이며 장거리 업힐에서 꾸준한 페이스를 유지합니다."
        else:
            rider_type = "타임트라이얼 / 디젤형 (TT / Diesel)"
            rider_summary = "장시간 일정 파워 유지 능력이 우수합니다. 체중 감량과 상단 VO2max 자극 시 업힐 기록이 급상승합니다."

    return {
        "profile_df": profile_df,
        "used_peaks": used_peaks,
        "is_estimated": is_estimated,
        "domain_scores": {k: round(v, 2) for k, v in domain_avg_score.items()},
        "strong_domains": strong_domains,
        "weak_domains": weak_domains,
        "strengths": [DOMAIN_LABELS[d] for d in strong_domains],
        "weaknesses": [DOMAIN_LABELS[d] for d in weak_domains],
        "rider_type": rider_type,
        "rider_summary": rider_summary,
    }


# ---------------------------------------------------------------------------
# 2. 목표 W/kg 역산 & 맞춤형 훈련 블록 / 테이퍼링 처방
# ---------------------------------------------------------------------------


def plan_target_training(
    ftp_w: float = DEFAULT_FTP_W,
    weight_kg: float = DEFAULT_WEIGHT_KG,
    goal_weight_kg: float = DEFAULT_GOAL_WEIGHT_KG,
    goal_w_per_kg: float = DEFAULT_GOAL_W_PER_KG,
    weak_domains: list[str] | None = None,
) -> dict[str, Any]:
    """목표 W/kg 역산 결과, Z2 상한선, 약점 맞춤형 인터벌 블록 및 2주 테이퍼링 가이드를 반환한다."""
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    safe_weight = _safe_positive_float(weight_kg, DEFAULT_WEIGHT_KG)
    safe_goal_weight = _safe_positive_float(goal_weight_kg, DEFAULT_GOAL_WEIGHT_KG)
    safe_goal_wpk = _safe_positive_float(goal_w_per_kg, DEFAULT_GOAL_W_PER_KG)

    current_wpk = safe_ftp / safe_weight
    wpk_by_weight_loss_only = safe_ftp / safe_goal_weight

    req_ftp_current_wt = safe_goal_wpk * safe_weight
    delta_w_current_wt = req_ftp_current_wt - safe_ftp

    req_ftp_goal_wt = safe_goal_wpk * safe_goal_weight
    delta_w_goal_wt = req_ftp_goal_wt - safe_ftp

    z2_lower_w = round(safe_ftp * 0.56)
    z2_upper_w = round(safe_ftp * 0.75)

    weak_set = set(weak_domains or [])
    blocks: list[dict[str, str]] = []

    # VO2max 약점 또는 추가 와트 확보 필요 시 30/30 인터벌 처방
    if "vo2max" in weak_set or delta_w_goal_wt >= 15.0:
        vo2_low = round(safe_ftp * 1.18)
        vo2_high = round(safe_ftp * 1.25)
        rec_w = round(safe_ftp * 0.50)
        blocks.append(
            {
                "title": "30/30 VO2max 인터벌",
                "target_domain": "VO2max 상한 끌어올리기",
                "protocol": f"30초 {vo2_low}~{vo2_high}W / 30초 {rec_w}W × 12회 (2~3세트, 세트 간 5분 회복)",
                "frequency": "주 1회",
                "purpose": "심폐 최대 산소 섭취량을 자극해 FTP 천장을 높입니다.",
            }
        )

    # 무산소/스프린트 약점 시 1분 고강도 반복 처방
    if "anaerobic" in weak_set or "sprint" in weak_set:
        ana_low = round(safe_ftp * 1.30)
        ana_high = round(safe_ftp * 1.50)
        blocks.append(
            {
                "title": "1분 고강도 무산소 반복",
                "target_domain": "무산소 용량 / 급경사 어택 보강",
                "protocol": f"1분 {ana_low}~{ana_high}W 전력 + 4분 완전 회복 × 5~6회",
                "frequency": "주 1회",
                "purpose": "남산·북악 급경사 램프와 낙타등 펀치력을 강화합니다.",
            }
        )

    # 역치 약점 또는 목표 FTP 격차가 양수인 경우 2×20분 역치 & 스위트스팟 처방
    if "threshold" in weak_set or delta_w_goal_wt > 0.0:
        thr_low = round(safe_ftp * 0.95)
        thr_high = round(safe_ftp * 1.02)
        ss_low = round(safe_ftp * 0.88)
        ss_high = round(safe_ftp * 0.94)
        blocks.append(
            {
                "title": "2×20분 역치(FTP) 블록",
                "target_domain": "젖산 역치(FTP) 직접 향상",
                "protocol": f"20분 {thr_low}~{thr_high}W × 2세트 (세트 간 8~10분 Z1 회복)",
                "frequency": "주 1회",
                "purpose": "목표 FTP 달성을 위해 역치 지속 시간과 젖산 처리 능력을 직접 끌어올립니다.",
            }
        )
        blocks.append(
            {
                "title": "스위트스팟 (Sweet Spot) 지속주",
                "target_domain": "시간 대비 최고 효율 유산소·역치 강화",
                "protocol": f"15~20분 {ss_low}~{ss_high}W × 2~3세트 (세트 간 5분 회복)",
                "frequency": "주 1~2회",
                "purpose": "과도한 피로(ATL) 누적 없이 체력(CTL)과 FTP를 안정적으로 상승시킵니다.",
            }
        )

    # 공통 기반: Z2 지방 대사 및 격주 롱라이드 보강
    blocks.append(
        {
            "title": "Z2 베이스 & 격주 롱라이드 보강",
            "target_domain": "체중 감량 · 모세혈관/미토콘드리아 발달",
            "protocol": f"Z2 상한선 {z2_upper_w}W 이하 ({z2_lower_w}~{z2_upper_w}W) 유지 — 평일 60~90분 + 격주 2.5~3시간 롱라이드",
            "frequency": "주 2~3회 + 격주 1회 롱라이드",
            "purpose": "감량과 유산소 지구력을 동시에 확보하며 고강도 세션의 회복 기반을 만듭니다.",
        }
    )

    tapering_guide = {
        "volume_reduction_pct": "41~60%",
        "intensity_rule": "강도는 유지하되 반복 횟수와 총 주행 시간만 축소",
        "week_minus_2": (
            f"D-14 ~ D-8 (테이퍼링 1주차): 주간 볼륨(시간·TSS)을 평소 대비 41~50% 축소하고, "
            f"짧은 역치/스위트스팟({round(safe_ftp * 0.90)}~{round(safe_ftp * 1.00)}W, 2×10분) 1~2회로 감각만 유지합니다."
        ),
        "week_minus_1": (
            f"D-7 ~ D-1 (목표 주간): 주간 볼륨을 평소 대비 50~60%까지 축소합니다. "
            f"D-2에는 Z2 30분 + 1분 역치({round(safe_ftp * 1.02)}W) × 3회 오프너로 다리를 깨우고, 목표 당일 Form(TSB) +5 ~ +15에 맞춥니다."
        ),
    }

    return {
        "current_ftp_w": round(safe_ftp, 1),
        "current_weight_kg": round(safe_weight, 1),
        "goal_weight_kg": round(safe_goal_weight, 1),
        "goal_w_per_kg": round(safe_goal_wpk, 2),
        "current_w_per_kg": round(current_wpk, 2),
        "wpk_by_weight_loss_only": round(wpk_by_weight_loss_only, 2),
        "weight_loss_wpk_gain": round(wpk_by_weight_loss_only - current_wpk, 2),
        "required_ftp_current_weight": round(req_ftp_current_wt, 1),
        "delta_watts_current_weight": round(delta_w_current_wt, 1),
        "required_ftp_goal_weight": round(req_ftp_goal_wt, 1),
        "delta_watts_goal_weight": round(delta_w_goal_wt, 1),
        "z2_lower_w": int(z2_lower_w),
        "z2_upper_w": int(z2_upper_w),
        "recommended_blocks": blocks,
        "tapering_guide": tapering_guide,
    }


# ---------------------------------------------------------------------------
# 3. IF 기반 주간 강도 분포 & 직전 4주 평균 대비 볼륨 증감 (W-SUN)
# ---------------------------------------------------------------------------


def analyze_weekly_volume_and_if(
    activities_df: pd.DataFrame | None,
    ftp_w: float = DEFAULT_FTP_W,
) -> dict[str, Any]:
    """activities를 W-SUN 주간 집계하고, 직전 4주 롤링 평균 대비 증감률과 IF 강도 분포를 산출한다."""
    empty_cols = [
        "week_end",
        "week_label",
        "weekly_tss",
        "hours",
        "distance_km",
        "elevation_m",
        "ride_count",
        "low_h",
        "mid_h",
        "high_h",
        "low_pct",
        "mid_pct",
        "high_pct",
        "prev_4w_tss_avg",
        "tss_vs_4w_pct",
        "hours_vs_4w_pct",
        "distance_vs_4w_pct",
    ]
    empty_result = {
        "has_data": False,
        "weekly_df": pd.DataFrame(columns=empty_cols),
        "latest_week": None,
        "overall_intensity": {
            "low_h": 0.0,
            "mid_h": 0.0,
            "high_h": 0.0,
            "low_pct": 0.0,
            "mid_pct": 0.0,
            "high_pct": 0.0,
        },
    }

    base_df = _prepare_activities_frame(activities_df, ftp_w)
    valid_df = base_df.dropna(subset=["start_dt"]).copy()
    if valid_df.empty:
        return empty_result

    if_vals = valid_df["intensity_factor"].to_numpy(dtype=float)
    hours_vals = valid_df["moving_time_h"].to_numpy(dtype=float)

    # IF 기준 저강도(<0.75), 중강도(0.75~0.85), 고강도(>0.85) 분류
    valid_df["low_h"] = np.where(if_vals < 0.75, hours_vals, 0.0)
    valid_df["mid_h"] = np.where((if_vals >= 0.75) & (if_vals <= 0.85), hours_vals, 0.0)
    valid_df["high_h"] = np.where(if_vals > 0.85, hours_vals, 0.0)

    # W-SUN (일요일 마감 주간) 집계
    weekly = (
        valid_df.groupby(pd.Grouper(key="start_dt", freq="W-SUN"))
        .agg(
            weekly_tss=("est_tss", "sum"),
            hours=("moving_time_h", "sum"),
            distance_km=("distance_km", "sum"),
            elevation_m=("elevation_gain_m", "sum"),
            ride_count=("moving_time_h", "count"),
            low_h=("low_h", "sum"),
            mid_h=("mid_h", "sum"),
            high_h=("high_h", "sum"),
        )
        .reset_index()
        .rename(columns={"start_dt": "week_end"})
        .sort_values("week_end", ascending=True)
        .reset_index(drop=True)
    )

    if weekly.empty:
        return empty_result

    weekly["week_label"] = weekly["week_end"].dt.strftime("%Y-%m-%d")

    total_h_arr = weekly["hours"].to_numpy(dtype=float)
    valid_total_h = np.isfinite(total_h_arr) & (total_h_arr > 0.0)
    for src_col, pct_col in (("low_h", "low_pct"), ("mid_h", "mid_pct"), ("high_h", "high_pct")):
        src_arr = weekly[src_col].to_numpy(dtype=float)
        pct_out = np.zeros_like(total_h_arr, dtype=float)
        np.divide(src_arr * 100.0, total_h_arr, out=pct_out, where=valid_total_h)
        weekly[pct_col] = np.round(pct_out, 1)

    # 직전 4주 롤링 평균 (현재 주 제외한 이전 최대 4주) 대비 증감률(%)
    prev_4w_tss = weekly["weekly_tss"].shift(1).rolling(window=4, min_periods=1).mean()
    prev_4w_hours = weekly["hours"].shift(1).rolling(window=4, min_periods=1).mean()
    prev_4w_dist = weekly["distance_km"].shift(1).rolling(window=4, min_periods=1).mean()

    weekly["prev_4w_tss_avg"] = np.round(prev_4w_tss.fillna(0.0), 1)
    for cur_col, prev_ser, out_col in (
        ("weekly_tss", prev_4w_tss, "tss_vs_4w_pct"),
        ("hours", prev_4w_hours, "hours_vs_4w_pct"),
        ("distance_km", prev_4w_dist, "distance_vs_4w_pct"),
    ):
        cur_arr = weekly[cur_col].to_numpy(dtype=float)
        prev_arr = prev_ser.to_numpy(dtype=float)
        pct_delta = np.full_like(prev_arr, np.nan, dtype=float)
        valid_prev = np.isfinite(prev_arr) & (prev_arr > 0.0) & np.isfinite(cur_arr)
        np.divide((cur_arr - prev_arr) * 100.0, prev_arr, out=pct_delta, where=valid_prev)
        weekly[out_col] = np.round(pct_delta, 1)

    for col, digits in [
        ("weekly_tss", 1),
        ("hours", 2),
        ("distance_km", 1),
        ("elevation_m", 0),
        ("low_h", 2),
        ("mid_h", 2),
        ("high_h", 2),
    ]:
        weekly[col] = weekly[col].round(digits)

    overall_low = float(weekly["low_h"].sum())
    overall_mid = float(weekly["mid_h"].sum())
    overall_high = float(weekly["high_h"].sum())
    overall_total = overall_low + overall_mid + overall_high

    overall_intensity = {
        "low_h": round(overall_low, 2),
        "mid_h": round(overall_mid, 2),
        "high_h": round(overall_high, 2),
        "low_pct": round((overall_low / overall_total) * 100.0, 1) if overall_total > 0.0 else 0.0,
        "mid_pct": round((overall_mid / overall_total) * 100.0, 1) if overall_total > 0.0 else 0.0,
        "high_pct": round((overall_high / overall_total) * 100.0, 1) if overall_total > 0.0 else 0.0,
    }

    latest_row = weekly.iloc[-1].to_dict()

    return {
        "has_data": True,
        "weekly_df": weekly,
        "latest_week": latest_row,
        "overall_intensity": overall_intensity,
    }


# ---------------------------------------------------------------------------
# 4. CTL / ATL / Form(TSB) 일별 시계열 & 과부하 경보
# ---------------------------------------------------------------------------


def calculate_pmc_metrics(
    activities_df: pd.DataFrame | None,
    ftp_w: float = DEFAULT_FTP_W,
    reference_date: datetime | None = None,
) -> dict[str, Any]:
    """휴식일(0 TSS) 포함 일별 시계열로 EMA CTL(42일), ATL(7일), Form(전일 CTL - 전일 ATL)을 계산한다."""
    ref_day = pd.Timestamp(reference_date or datetime.now()).normalize()
    empty_pmc = pd.DataFrame(columns=["date", "date_str", "daily_tss", "ctl", "atl", "form"])
    empty_result = {
        "has_data": False,
        "current_ctl": 0.0,
        "current_atl": 0.0,
        "current_form": 0.0,
        "overreaching_alert": False,
        "status_label": "데이터 없음",
        "status_level": "info",
        "recovery_prescription": "동기화된 라이딩 활동이 쌓이면 CTL/ATL/Form 추이와 과부하 경보가 자동 계산됩니다.",
        "pmc_full": empty_pmc,
        "pmc_90d": empty_pmc,
    }

    base_df = _prepare_activities_frame(activities_df, ftp_w)
    valid_df = base_df.dropna(subset=["start_dt"]).copy()
    if valid_df.empty:
        return empty_result

    valid_df["ride_date"] = valid_df["start_dt"].dt.normalize()
    daily_load_series = valid_df.groupby("ride_date")["est_tss"].sum()

    first_date = min(daily_load_series.index.min(), ref_day - pd.Timedelta(days=89))
    end_date = max(ref_day, daily_load_series.index.max())
    full_index = pd.date_range(start=first_date, end=end_date, freq="D")

    daily_tss = daily_load_series.reindex(full_index, fill_value=0.0).astype(float)

    # 지수이동평균(EMA): CTL(42일 시정수), ATL(7일 시정수)
    ctl_series = daily_tss.ewm(alpha=1.0 / 42.0, adjust=False).mean()
    atl_series = daily_tss.ewm(alpha=1.0 / 7.0, adjust=False).mean()

    # 당일 Form(TSB) = 전일 CTL - 전일 ATL
    form_series = ctl_series.shift(1).fillna(0.0) - atl_series.shift(1).fillna(0.0)

    pmc_full = pd.DataFrame(
        {
            "date": full_index,
            "date_str": full_index.strftime("%Y-%m-%d"),
            "daily_tss": np.round(daily_tss.to_numpy(), 1),
            "ctl": np.round(ctl_series.to_numpy(), 1),
            "atl": np.round(atl_series.to_numpy(), 1),
            "form": np.round(form_series.to_numpy(), 1),
        }
    )

    ref_slice = pmc_full[pmc_full["date"] <= ref_day]
    latest = ref_slice.iloc[-1] if not ref_slice.empty else pmc_full.iloc[-1]
    current_ctl = float(latest["ctl"])
    current_atl = float(latest["atl"])
    current_form = float(latest["form"])

    overreaching_alert = current_form < -30.0
    if overreaching_alert:
        status_label = "과부하 위험 (Overreaching)"
        status_level = "error"
        recovery_prescription = (
            "현재 Form(TSB)이 -30 미만으로 심각한 피로가 누적된 상태입니다. "
            "즉시 48~72시간 완전 휴식 또는 Z1(55% FTP 이하) 40분 이내 가벼운 회전만 실시하고, "
            "충분한 수면·탄수화물 섭취 후 Form이 -15 이상 회복되었을 때 강도 훈련을 재개하세요."
        )
    elif current_form < -10.0:
        status_label = "최적 훈련 부하 구간"
        status_level = "warning"
        recovery_prescription = (
            "체력(CTL)이 상승하는 생산적 훈련 구간입니다. "
            "연속 고강도 세션은 피하고 주 1~2일 휴식일 또는 Z2 회복 라이딩을 배치하세요."
        )
    elif current_form <= 5.0:
        status_label = "균형 유지 구간 (Gray Zone)"
        status_level = "info"
        recovery_prescription = (
            "피로와 체력이 균형을 이루는 상태입니다. 목표에 맞춰 점진적 과부하를 주거나 유지할 수 있습니다."
        )
    elif current_form <= 20.0:
        status_label = "회복 완료 · 레이스/PR 적기"
        status_level = "success"
        recovery_prescription = (
            "신선도(Form)가 최상인 구간입니다. FTP 테스트, 남산·북악 PR 도전, 대회 출전에 가장 적합합니다."
        )
    else:
        status_label = "장기 회복 · 디트레이닝 주의"
        status_level = "info"
        recovery_prescription = (
            "피로는 완전히 해소되었으나 장기간 휴식으로 체력(CTL)이 하락할 수 있습니다. 가벼운 Z2/스위트스팟으로 훈련을 재개하세요."
        )

    window_90d_start = ref_day - pd.Timedelta(days=89)
    pmc_90d = pmc_full[(pmc_full["date"] >= window_90d_start) & (pmc_full["date"] <= ref_day)].reset_index(drop=True)

    return {
        "has_data": True,
        "current_ctl": round(current_ctl, 1),
        "current_atl": round(current_atl, 1),
        "current_form": round(current_form, 1),
        "overreaching_alert": overreaching_alert,
        "status_label": status_label,
        "status_level": status_level,
        "recovery_prescription": recovery_prescription,
        "pmc_full": pmc_full,
        "pmc_90d": pmc_90d,
    }


# ---------------------------------------------------------------------------
# 5. Coggan 7존 + Sweet Spot 훈련 영역표
# ---------------------------------------------------------------------------


def get_coggan_zones(
    ftp_w: float = DEFAULT_FTP_W,
    weight_kg: float = DEFAULT_WEIGHT_KG,
) -> pd.DataFrame:
    """현재 FTP와 체중 기준으로 Coggan 7존 및 Sweet Spot(88~94% FTP) 표를 생성한다."""
    safe_ftp = _safe_positive_float(ftp_w, DEFAULT_FTP_W)
    safe_weight = _safe_positive_float(weight_kg, DEFAULT_WEIGHT_KG)

    specs: list[tuple[str, float | None, float | None, str, str]] = [
        ("Z1 액티브 리커버리", None, 0.55, "< 55%", "혈류 촉진, 피로 물질 제거 및 적극적 회복"),
        ("Z2 유산소 지구력", 0.56, 0.75, "56 ~ 75%", "지방 산화 극대화, 미토콘드리아·모세혈관 발달, 베이스 구축"),
        ("Z3 템포", 0.76, 0.90, "76 ~ 90%", "근지구력 향상, 글리코겐 저장량 증가, 그룹 라이딩 페이스"),
        ("Sweet Spot (SST)", 0.88, 0.94, "88 ~ 94%", "시간 대비 최고 효율로 FTP 상승 및 CTL 축적 (피로 최소화)"),
        ("Z4 젖산 역치 (FTP)", 0.91, 1.05, "91 ~ 105%", "젖산 역치(LT) 및 지속 시간(TTE) 직접 향상, 장거리 업힐 페이스"),
        ("Z5 VO2max", 1.06, 1.20, "106 ~ 120%", "최대 산소 섭취량(VO2max) 향상, 3~8분 고강도 업힐 대응"),
        ("Z6 무산소 용량", 1.21, 1.50, "121 ~ 150%", "무산소 해당 능력 및 젖산 내성 강화, 1~2분 급경사 어택"),
        ("Z7 신경근 파워", 1.50, None, "> 150%", "최대 순간 출력 및 스프린트 근신경 동원력 극대화"),
    ]

    rows: list[dict[str, str]] = []
    for zone_name, low_r, high_r, pct_label, effect in specs:
        if low_r is None and high_r is not None:
            hi_w = round(safe_ftp * high_r)
            hi_wpk = (safe_ftp * high_r) / safe_weight
            power_range = f"~ {hi_w} W"
            wpk_range = f"~ {hi_wpk:.2f} W/kg"
        elif low_r is not None and high_r is None:
            lo_w = round(safe_ftp * low_r)
            lo_wpk = (safe_ftp * low_r) / safe_weight
            power_range = f"{lo_w} W +"
            wpk_range = f"{lo_wpk:.2f} W/kg +"
        else:
            assert low_r is not None and high_r is not None
            lo_w = round(safe_ftp * low_r)
            hi_w = round(safe_ftp * high_r)
            lo_wpk = (safe_ftp * low_r) / safe_weight
            hi_wpk = (safe_ftp * high_r) / safe_weight
            power_range = f"{lo_w} ~ {hi_w} W"
            wpk_range = f"{lo_wpk:.2f} ~ {hi_wpk:.2f} W/kg"

        rows.append(
            {
                "훈련 영역 (Zone)": zone_name,
                "FTP 비율": pct_label,
                "파워 범위 (W)": power_range,
                "W/kg 범위": wpk_range,
                "핵심 훈련 효과": effect,
            }
        )

    return pd.DataFrame(rows)
