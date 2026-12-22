"""마이우쉬(MyWhoosh) · 즈위프트(Zwift) · 가민(Garmin) CSV 라이딩 기록 파싱 및 통합 모듈.

- 외부 AI/LLM/API 호출 없이 순수 Python 표준 라이브러리와 pandas/numpy, Streamlit으로 동작한다.
- utf-8-sig, utf-8, cp949, euc-kr 인코딩 폴백 디코딩 및 구분자 자동 감지를 지원한다.
- 활동 요약 목록 CSV, 단일 라이딩 초단위 시계열(1Hz 스트림) CSV, FitCSVTool 변환 CSV를 모두 정규화한다.
- 모든 기록은 로그인한 본인(user_id)에게만 귀속되며 기존 activities 12열 스키마와 100% 호환된다.
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import importlib

import numpy as np
import pandas as pd
import streamlit as st

import analytics_engine as ae

UI_THEME_VERSION = "glassmorphism_v7"

if not hasattr(ae, "estimate_single_activity_tss") or not hasattr(ae, "estimate_if_and_tss_arrays"):
    ae = importlib.reload(ae)

# ---------------------------------------------------------------------------
# 상수 및 출처·컬럼 매핑 정의
# ---------------------------------------------------------------------------

ACTIVITIES_SCHEMA_COLUMNS: list[str] = [
    "user_id",
    "activity_id",
    "name",
    "sport_type",
    "start_date_local",
    "distance_m",
    "moving_time_s",
    "total_elevation_gain_m",
    "average_watts",
    "weighted_average_watts",
    "average_heartrate",
    "max_heartrate",
]

CSV_EXPANDER_LABEL: str = "라이딩 CSV 파일 업로드 (Garmin / Zwift / MyWhoosh)"

CSV_SOURCE_OPTIONS: list[str] = [
    "자동 감지",
    "마이우쉬 CSV",
    "즈위프트 CSV",
    "가민 CSV",
]

SOURCE_LABEL_TO_CODE: dict[str, str] = {
    "자동 감지": "auto",
    "마이우쉬 CSV": "mywhoosh",
    "즈위프트 CSV": "zwift",
    "가민 CSV": "garmin",
}

SOURCE_CODE_TO_DISPLAY: dict[str, str] = {
    "mywhoosh": "MyWhoosh",
    "zwift": "Zwift",
    "garmin": "Garmin",
    "generic": "CSV",
}

SUPPORTED_ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "cp949", "euc-kr")

NULL_TOKENS: set[str] = {
    "",
    "-",
    "--",
    "---",
    "n/a",
    "na",
    "null",
    "none",
    "nan",
    "undefined",
    "없음",
}

SUMMARY_FOOTER_TOKENS: set[str] = {
    "total",
    "totals",
    "summary",
    "average",
    "averages",
    "합계",
    "총계",
    "평균",
    "요약",
}

MYWHOOSH_KEYWORDS: tuple[str, ...] = (
    "mywhoosh",
    "whoosh",
    "hudayriyat",
    "alula",
    "arabia",
    "jebel hafeet",
    "jebel jais",
    "al qudra",
    "mywhoosh world",
)

ZWIFT_KEYWORDS: tuple[str, ...] = (
    "zwift",
    "zwiftpower",
    "watopia",
    "alpe du zwift",
    "makuri",
    "neokyo",
    "urukazi",
    "ven-top",
    "innsbruck",
    "crit city",
    "yorkshire",
    "richmond",
    "robo pacer",
    "pacer group",
)

GARMIN_HEADER_HINTS: tuple[str, ...] = (
    "aerobic te",
    "유산소 te",
    "normalized power",
    "training stress score",
    "avg bike cadence",
    "평균 자전거 케이던스",
    "total ascent",
    "총 상승",
    "favorite",
    "즐겨찾기",
)

NON_CYCLING_TYPE_KEYWORDS: tuple[str, ...] = (
    "run",
    "running",
    "treadmill",
    "walk",
    "walking",
    "hike",
    "hiking",
    "swim",
    "swimming",
    "row",
    "rowing",
    "yoga",
    "pilates",
    "strength",
    "weight",
    "cardio",
    "elliptical",
    "stair",
    "golf",
    "ski",
    "snowboard",
    "tennis",
    "러닝",
    "달리기",
    "트레드밀",
    "걷기",
    "산책",
    "등산",
    "하이킹",
    "수영",
    "근력",
    "웨이트",
    "요가",
    "필라테스",
    "로잉",
    "일립티컬",
    "골프",
)

INDOOR_CYCLING_KEYWORDS: tuple[str, ...] = (
    "virtual",
    "indoor",
    "trainer",
    "smart trainer",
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

CYCLING_TYPE_KEYWORDS: tuple[str, ...] = (
    "ride",
    "cycl",
    "bike",
    "biking",
    "ebike",
    "e-bike",
    "gravel",
    "mtb",
    "mountain",
    "road",
    "bmx",
    "velomobile",
    "handcycle",
    "commut",
    "spin",
    "spinning",
    "자전거",
    "사이클",
    "싸이클",
    "라이딩",
    "로드",
    "산악",
    "그래블",
    "실내 사이클링",
    "가상 사이클링",
)

# FIT 프로토콜 기준 시각 (1989-12-31 00:00:00 UTC)
FIT_EPOCH_UTC = datetime(1989, 12, 31, 0, 0, 0, tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# 1. 인코딩 폴백 디코딩 및 CSV 테이블 로더
# ---------------------------------------------------------------------------


def decode_csv_bytes(raw_bytes: bytes) -> tuple[str, str]:
    """CSV 바이트를 utf-8-sig -> utf-8 -> cp949 -> euc-kr 순서로 안전하게 디코딩한다."""
    if not raw_bytes:
        return "", "utf-8"

    for enc in SUPPORTED_ENCODINGS:
        try:
            decoded = raw_bytes.decode(enc)
            return decoded, enc
        except UnicodeDecodeError:
            continue

    # 최후 폴백: 손상 바이트를 치환하여 파싱 중단 방지
    return raw_bytes.decode("utf-8", errors="replace"), "utf-8(replace)"


def _detect_delimiter(sample_lines: list[str]) -> str:
    """상단 유효 텍스트 줄에서 CSV 구분자(쉼표, 세미콜론, 탭)를 감지한다."""
    if not sample_lines:
        return ","
    sample_text = "\n".join(sample_lines[:10])
    try:
        dialect = csv.Sniffer().sniff(sample_text, delimiters=",;\t")
        if dialect.delimiter in {",", ";", "\t"}:
            return dialect.delimiter
    except csv.Error:
        pass

    header_line = sample_lines[0]
    counts = {sep: header_line.count(sep) for sep in (",", ";", "\t")}
    best_sep = max(counts, key=lambda k: counts[k])
    return best_sep if counts[best_sep] > 0 else ","


def load_raw_csv_dataframe(raw_bytes: bytes) -> tuple[pd.DataFrame, str]:
    """인코딩 폴백·주석 스킵·구분자 감지를 거쳐 원본 CSV를 문자열 DataFrame으로 로드한다."""
    text, used_encoding = decode_csv_bytes(raw_bytes)
    if not text or not text.strip():
        return pd.DataFrame(), used_encoding

    raw_lines = [line for line in text.splitlines() if line.strip() != ""]
    if not raw_lines:
        return pd.DataFrame(), used_encoding

    # 상단 주석 줄(# ...) 또는 구분자가 전혀 없는 메타 타이틀 줄 건너뛰기
    start_idx = 0
    while start_idx < min(len(raw_lines) - 1, 5):
        candidate = raw_lines[start_idx].lstrip("\ufeff").strip()
        if candidate.startswith("#"):
            start_idx += 1
            continue
        if all(sep not in candidate for sep in (",", ";", "\t")) and any(
            sep in raw_lines[start_idx + 1] for sep in (",", ";", "\t")
        ):
            start_idx += 1
            continue
        break

    effective_lines = raw_lines[start_idx:]
    delimiter = _detect_delimiter(effective_lines)
    cleaned_text = "\n".join(effective_lines)

    try:
        df = pd.read_csv(
            io.StringIO(cleaned_text),
            sep=delimiter,
            dtype=str,
            keep_default_na=False,
            on_bad_lines="skip",
        )
    except Exception:
        # 열 개수가 불규칙한 FitCSVTool 파일 등을 위한 csv.reader 수동 폴백
        reader = list(csv.reader(io.StringIO(cleaned_text), delimiter=delimiter))
        if not reader:
            return pd.DataFrame(), used_encoding
        max_cols = max(len(r) for r in reader)
        raw_header = reader[0] + [f"extra_col_{i}" for i in range(len(reader[0]), max_cols)]
        norm_rows = [r + [""] * (max_cols - len(r)) for r in reader[1:]]
        df = pd.DataFrame(norm_rows, columns=raw_header)

    if df.empty:
        return pd.DataFrame(), used_encoding

    # 모든 셀이 공백/결측인 빈 행 제거
    stripped = df.apply(lambda col: col.astype(str).str.strip())
    non_empty_mask = ~(stripped.isin(["", "nan", "None"]).all(axis=1))
    df = df.loc[non_empty_mask].reset_index(drop=True)
    return df, used_encoding


# ---------------------------------------------------------------------------
# 2. 단위·숫자·시간·날짜 정제 유틸리티
# ---------------------------------------------------------------------------


def _is_null_like(value: Any) -> bool:
    """결측치 또는 '--', 'N/A' 등 무효 토큰 여부를 판별한다."""
    if value is None:
        return True
    if isinstance(value, float) and np.isnan(value):
        return True
    text = str(value).strip().lower()
    return text in NULL_TOKENS


def parse_clean_float(value: Any, default: float = 0.0) -> float:
    """천단위 쉼표와 단위 텍스트(W, bpm, km, m 등)를 제거하고 float으로 안전 변환한다."""
    if _is_null_like(value):
        return default
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if np.isfinite(float(value)) else default

    text = str(value).strip().replace(",", "")
    match = re.search(r"[-+]?\d+(?:\.\d+)?", text)
    if not match:
        return default
    try:
        val = float(match.group(0))
        return val if np.isfinite(val) else default
    except ValueError:
        return default


def parse_distance_to_meters(
    value: Any,
    header_name: str = "",
    moving_time_s: float = 0.0,
) -> float:
    """거리 문자열(km, m, mi, 천단위 쉼표 포함)을 미터(m) 단위로 정규화한다."""
    if _is_null_like(value):
        return 0.0

    raw_text = str(value).strip().lower().replace(",", "")
    num = parse_clean_float(raw_text, 0.0)
    if num <= 0.0:
        return 0.0

    header_low = str(header_name or "").strip().lower()

    # 1) 셀 값 자체에 명시된 단위 접미사 우선
    if re.search(r"\b(mi|mile|miles)\b", raw_text):
        return round(num * 1609.344, 1)
    if re.search(r"\bkm\b|킬로", raw_text):
        return round(num * 1000.0, 1)
    if re.search(r"\b(m|meter|meters|미터)\b", raw_text) and "km" not in raw_text:
        return round(num, 1)

    # 2) 컬럼 헤더에 명시된 단위 힌트 확인
    if any(tok in header_low for tok in ("(mi)", "_mi", "miles", "mile")):
        return round(num * 1609.344, 1)
    if any(tok in header_low for tok in ("distance_m", "(m)", "_m", "meters", "미터")) and "km" not in header_low:
        return round(num, 1)
    if any(tok in header_low for tok in ("distance_km", "(km)", "_km", "킬로")):
        return round(num * 1000.0, 1)

    # 3) 단위 미명시 'Distance'/'거리' 컬럼: 이동시간 대비 속도 교차 검증으로 km vs m 자동 판별
    if moving_time_s > 60.0:
        hours = moving_time_s / 3600.0
        speed_if_km = num / hours
        speed_if_m = (num / 1000.0) / hours
        if speed_if_km > 130.0 and 3.0 <= speed_if_m <= 110.0:
            return round(num, 1)

    # Garmin/MyWhoosh/Zwift 요약 CSV의 기본 Distance는 km 단위, 1000 이상 큰 수는 m 단위로 판별
    if num >= 1000.0:
        return round(num, 1)
    return round(num * 1000.0, 1)


def parse_elevation_to_meters(value: Any, header_name: str = "") -> float:
    """획득고도 문자열(m, ft, 천단위 쉼표 포함)을 미터(m) 단위로 정규화한다."""
    if _is_null_like(value):
        return 0.0

    raw_text = str(value).strip().lower().replace(",", "")
    num = parse_clean_float(raw_text, 0.0)
    if num <= 0.0:
        return 0.0

    header_low = str(header_name or "").strip().lower()
    if re.search(r"\b(ft|feet|foot)\b", raw_text) or any(tok in header_low for tok in ("(ft)", "_ft", "feet")):
        return round(num * 0.3048, 1)
    return round(num, 1)


def parse_speed_to_kmh(value: Any, header_name: str = "") -> float:
    """평균속도 문자열(km/h, mph, m/s)을 km/h 단위로 정규화한다."""
    if _is_null_like(value):
        return 0.0
    raw_text = str(value).strip().lower().replace(",", "")
    num = parse_clean_float(raw_text, 0.0)
    if num <= 0.0:
        return 0.0

    header_low = str(header_name or "").strip().lower()
    if "mph" in raw_text or "mph" in header_low or "mi/h" in raw_text:
        return num * 1.609344
    if "m/s" in raw_text or "m/s" in header_low or "mps" in header_low:
        return num * 3.6
    return num


def parse_duration_to_seconds(value: Any, header_name: str = "") -> int:
    """시간 문자열(hh:mm:ss, mm:ss, '1h 20m 15s', '75 min', 초/분/시간 숫자)을 초(int)로 변환한다."""
    if _is_null_like(value):
        return 0

    raw_text = str(value).strip().lower().replace(",", "")
    header_low = str(header_name or "").strip().lower()

    # 1) 콜론 포맷: hh:mm:ss(.ms) 또는 mm:ss(.ms)
    if ":" in raw_text:
        clean_colon = re.sub(r"[^0-9:.]", "", raw_text)
        parts = [p for p in clean_colon.split(":") if p != ""]
        try:
            if len(parts) == 3:
                hours = float(parts[0])
                minutes = float(parts[1])
                seconds = float(parts[2])
                return max(0, int(round(hours * 3600.0 + minutes * 60.0 + seconds)))
            if len(parts) == 2:
                # Garmin 등에서 '45:12.4' 또는 '01:15' 표기: mm:ss로 해석
                first = float(parts[0])
                second = float(parts[1])
                if any(tok in header_low for tok in ("(h", "hour", "hh:mm")) and "." not in parts[1]:
                    return max(0, int(round(first * 3600.0 + second * 60.0)))
                return max(0, int(round(first * 60.0 + second)))
        except ValueError:
            pass

    # 2) 복합 단위 포맷: '1h 25m 30s', '1시간 20분 10초', '75 min', '1.5 hr'
    unit_total = 0.0
    matched_units = False
    hr_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours|시간)\b", raw_text)
    if not hr_m:
        hr_m = re.search(r"(\d+(?:\.\d+)?)\s*시간", raw_text)
    if hr_m:
        unit_total += float(hr_m.group(1)) * 3600.0
        matched_units = True

    min_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:m|min|mins|minute|minutes)(?!\s*/|\w)", raw_text)
    if not min_m:
        min_m = re.search(r"(\d+(?:\.\d+)?)\s*분", raw_text)
    if min_m:
        unit_total += float(min_m.group(1)) * 60.0
        matched_units = True

    sec_m = re.search(r"(\d+(?:\.\d+)?)\s*(?:s|sec|secs|second|seconds)\b", raw_text)
    if not sec_m:
        sec_m = re.search(r"(\d+(?:\.\d+)?)\s*초", raw_text)
    if sec_m:
        unit_total += float(sec_m.group(1))
        matched_units = True

    if matched_units:
        return max(0, int(round(unit_total)))

    # 3) 순수 숫자 포맷: 헤더 단위 힌트(분/시간/초) 반영
    num = parse_clean_float(raw_text, 0.0)
    if num <= 0.0:
        return 0
    if any(tok in header_low for tok in ("(h)", "_h", "hours", "hour", "시간")) and "초" not in header_low:
        return max(0, int(round(num * 3600.0)))
    if any(tok in header_low for tok in ("(min)", "_min", "minutes", "minute", "(m)", "분")):
        return max(0, int(round(num * 60.0)))
    return max(0, int(round(num)))


def parse_flexible_datetime_iso(date_val: Any, time_val: Any = None) -> str:
    """다양한 한·영 날짜/시간 문자열 또는 Unix/FIT 타임스탬프를 'YYYY-MM-DDTHH:MM:SS'로 변환한다."""
    if _is_null_like(date_val):
        return ""

    raw = str(date_val).strip()
    if time_val is not None and not _is_null_like(time_val):
        t_str = str(time_val).strip()
        if t_str and t_str not in raw:
            raw = f"{raw} {t_str}"

    # 숫자형 Epoch 타임스탬프 처리 (Unix epoch vs Garmin FIT epoch)
    if re.fullmatch(r"\d{9,13}(?:\.\d+)?", raw):
        ts_num = float(raw)
        if ts_num > 1e12:
            ts_num /= 1000.0  # 밀리초 Unix timestamp
        # Garmin FIT timestamp는 1989-12-31 기준 (2020~2035년은 약 9.4e8 ~ 1.45e9)
        # 일반 Unix timestamp 2020~2035년은 약 1.57e9 ~ 2.05e9
        if 6.0e8 <= ts_num < 1.50e9:
            dt_fit = FIT_EPOCH_UTC + timedelta(seconds=ts_num)
            return dt_fit.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%dT%H:%M:%S")
        dt_unix = datetime.fromtimestamp(ts_num, tz=timezone(timedelta(hours=9)))
        return dt_unix.strftime("%Y-%m-%dT%H:%M:%S")

    # 한국어 날짜 표현('2026. 12. 10. 오후 7:30:00', '2026년 12월 10일 오전 8:15') 정규화
    kor_norm = raw
    is_pm = "오후" in kor_norm
    is_am = "오전" in kor_norm
    kor_norm = kor_norm.replace("오전", " ").replace("오후", " ")
    kor_norm = re.sub(r"(\d{4})\s*년\s*(\d{1,2})\s*월\s*(\d{1,2})\s*일", r"\1-\2-\3", kor_norm)
    kor_norm = re.sub(r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?", r"\1-\2-\3", kor_norm)
    kor_norm = re.sub(r"\s+", " ", kor_norm).strip()

    # 타임존 접미사 Z 및 오프셋 정리
    clean_iso = kor_norm.replace("Z", "")
    parsed = pd.to_datetime(clean_iso, errors="coerce")
    if pd.isna(parsed):
        parsed = pd.to_datetime(clean_iso, errors="coerce", dayfirst=True)
    if pd.isna(parsed):
        return ""

    if getattr(parsed, "tzinfo", None) is not None:
        parsed = parsed.tz_localize(None)

    dt_py = parsed.to_pydatetime()
    if is_pm and dt_py.hour < 12:
        dt_py = dt_py + timedelta(hours=12)
    elif is_am and dt_py.hour == 12:
        dt_py = dt_py - timedelta(hours=12)

    return dt_py.strftime("%Y-%m-%dT%H:%M:%S")


def format_seconds_hms(seconds: int | float) -> str:
    """초(s)를 'HH:MM:SS' 가독 문자열로 변환한다."""
    sec = max(0, int(round(float(seconds or 0))))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# 3. 헤더 정규화 · 출처 자동 감지 · 종목 판별
# ---------------------------------------------------------------------------


def _canonical_header_token(col_name: str) -> str:
    """헤더명을 비교하기 쉽도록 단위 괄호와 특수기호를 제거한 소문자 토큰으로 정규화한다."""
    text = str(col_name or "").lstrip("\ufeff").strip().lower()
    text = text.replace("®", "").replace("™", "")
    # 괄호 안 단위/보조 표기 제거: 'Normalized Power (NP)' -> 'normalized power', 'Distance (km)' -> 'distance'
    text_no_paren = re.sub(r"\([^)]*\)", " ", text)
    text_clean = re.sub(r"[^a-z0-9가-힣]+", "_", text_no_paren).strip("_")
    return text_clean


COLUMN_EXACT_ALIASES: dict[str, set[str]] = {
    "date": {
        "date",
        "start_date",
        "start_date_local",
        "activity_date",
        "ride_date",
        "workout_date",
        "datetime",
        "timestamp",
        "start_time",
        "event_date",
        "날짜",
        "일시",
        "시작_시간",
        "시작시간",
        "시작일시",
        "활동_날짜",
        "라이딩_날짜",
    },
    "time_of_day": {
        "time_of_day",
        "start_clock",
        "시작_시각",
        "시작시각",
    },
    "name": {
        "name",
        "title",
        "activity_name",
        "workout_name",
        "workout",
        "ride_name",
        "event_name",
        "event",
        "route",
        "route_name",
        "course",
        "activity",
        "제목",
        "활동명",
        "라이딩명",
        "워크아웃",
        "코스",
        "코스명",
    },
    "world": {
        "world",
        "map",
        "월드",
        "맵",
    },
    "sport_type": {
        "sport_type",
        "activity_type",
        "type",
        "sport",
        "category",
        "event_type",
        "ride_type",
        "활동_유형",
        "활동유형",
        "종목",
        "유형",
    },
    "distance": {
        "distance",
        "distance_m",
        "distance_km",
        "distance_mi",
        "total_distance",
        "dist",
        "ride_distance",
        "거리",
        "총_거리",
        "총거리",
        "주행_거리",
        "주행거리",
    },
    "moving_time": {
        "moving_time",
        "moving_time_s",
        "moving_duration",
        "ride_time",
        "duration",
        "time",
        "timer_time",
        "total_timer_time",
        "workout_time",
        "이동_시간",
        "이동시간",
        "주행_시간",
        "주행시간",
        "운동_시간",
        "운동시간",
        "시간",
        "소요_시간",
        "소요시간",
    },
    "elapsed_time": {
        "elapsed_time",
        "elapsed_duration",
        "total_time",
        "total_elapsed_time",
        "경과_시간",
        "경과시간",
        "총_시간",
    },
    "avg_speed": {
        "avg_speed",
        "average_speed",
        "speed",
        "mean_speed",
        "평균_속도",
        "평균속도",
        "평속",
    },
    "elevation": {
        "total_elevation_gain_m",
        "total_elevation_gain",
        "elevation_gain",
        "elevation",
        "elev_gain",
        "elev",
        "total_ascent",
        "ascent",
        "climbing",
        "climb",
        "altitude_gain",
        "총_상승",
        "총상승",
        "고도_상승",
        "고도상승",
        "획득고도",
        "획득_고도",
        "누적_고도",
        "상승_고도",
        "고도",
    },
    "avg_power": {
        "average_watts",
        "avg_power",
        "average_power",
        "avg_watts",
        "watts",
        "power",
        "mean_power",
        "mean_watts",
        "평균_파워",
        "평균파워",
        "파워",
    },
    "np_power": {
        "weighted_average_watts",
        "normalized_power",
        "norm_power",
        "np",
        "weighted_power",
        "weighted_avg_power",
        "xpower",
        "iso_power",
        "effective_watts",
        "정규화_파워",
        "정규화파워",
        "가중_평균_파워",
        "가중평균파워",
        "가중파워",
        "유효파워",
    },
    "avg_hr": {
        "average_heartrate",
        "avg_hr",
        "average_hr",
        "avg_heart_rate",
        "average_heart_rate",
        "heart_rate",
        "heartrate",
        "hr",
        "mean_hr",
        "평균_심박수",
        "평균심박수",
        "평균_심박",
        "평균심박",
        "심박수",
    },
    "max_hr": {
        "max_heartrate",
        "max_hr",
        "maximum_hr",
        "max_heart_rate",
        "maximum_heart_rate",
        "peak_hr",
        "최대_심박수",
        "최대심박수",
        "최대_심박",
        "최대심박",
    },
    "tss": {
        "est_tss",
        "tss",
        "training_stress_score",
        "training_load",
        "stress_score",
        "icu_training_load",
        "훈련_부하",
        "추정_tss",
    },
    "activity_id": {
        "activity_id",
        "ride_id",
        "workout_id",
        "id",
    },
}


def map_summary_columns(columns: list[str]) -> dict[str, str]:
    """원본 CSV 컬럼 목록을 표준 의미 키(date, name, distance 등)로 충돌 없이 매핑한다."""
    mapped: dict[str, str] = {}
    canon_map = {col: _canonical_header_token(col) for col in columns}
    raw_low_map = {col: str(col).strip().lower() for col in columns}

    # 1단계: 정확 별칭 매칭
    for field_key, alias_set in COLUMN_EXACT_ALIASES.items():
        for col in columns:
            if col in mapped.values():
                continue
            if canon_map[col] in alias_set:
                mapped[field_key] = col
                break

    # 2단계: 괄호 안에 NP나 TSS가 들어 있는 특수 헤더 보조 매칭 (예: 'Normalized Power® (NP®)')
    for col in columns:
        if col in mapped.values():
            continue
        low = raw_low_map[col]
        c_tok = canon_map[col]
        if "np_power" not in mapped and ("normalized power" in low or "(np" in low or "정규화 파워" in low):
            mapped["np_power"] = col
        elif "tss" not in mapped and ("training stress score" in low or "(tss" in low):
            mapped["tss"] = col
        elif "avg_power" not in mapped and ("power" in c_tok or "watts" in c_tok or "파워" in c_tok):
            if not any(bad in c_tok for bad in ("max", "min", "peak", "norm", "np", "weight", "20", "5", "1", "최대", "정규")):
                mapped["avg_power"] = col
        elif "avg_hr" not in mapped and ("heart_rate" in c_tok or "심박" in c_tok):
            if not any(bad in c_tok for bad in ("max", "min", "zone", "최대", "최소")):
                mapped["avg_hr"] = col
        elif "max_hr" not in mapped and ("heart_rate" in c_tok or "hr" in c_tok or "심박" in c_tok):
            if any(ok in c_tok for ok in ("max", "최대")):
                mapped["max_hr"] = col
        elif "elevation" not in mapped and any(ok in c_tok for ok in ("elev", "ascent", "climb", "고도", "상승")):
            if not any(bad in c_tok for bad in ("descent", "loss", "min", "max", "하강", "최저", "최고")):
                mapped["elevation"] = col
        elif "distance" not in mapped and ("distance" in c_tok or "거리" in c_tok):
            if not any(bad in c_tok for bad in ("stride", "보폭", "step")):
                mapped["distance"] = col

    return mapped


def detect_csv_source(df: pd.DataFrame, filename: str = "", selected_option: str = "자동 감지") -> str:
    """사용자 선택 또는 파일명·헤더·샘플 텍스트 시그니처로 CSV 출처(mywhoosh/zwift/garmin)를 판별한다."""
    forced_code = SOURCE_LABEL_TO_CODE.get(selected_option, "auto")
    if forced_code != "auto":
        return forced_code

    fname_low = str(filename or "").lower()
    headers_joined = " | ".join(str(c).lower() for c in df.columns)
    sample_values = " | ".join(
        df.head(20).astype(str).apply(lambda row: " ".join(row.values), axis=1).tolist()
    ).lower()
    combined_blob = f"{fname_low} || {headers_joined} || {sample_values}"

    if any(kw in fname_low for kw in ("mywhoosh", "whoosh")):
        return "mywhoosh"
    if any(kw in fname_low for kw in ("zwift", "watopia")):
        return "zwift"
    if "garmin" in fname_low:
        return "garmin"

    if any(kw in combined_blob for kw in MYWHOOSH_KEYWORDS):
        return "mywhoosh"
    if any(kw in combined_blob for kw in ZWIFT_KEYWORDS):
        return "zwift"
    if any(hint in headers_joined for hint in GARMIN_HEADER_HINTS):
        return "garmin"
    if {"type", "local number", "message"}.issubset({str(c).strip().lower() for c in df.columns}):
        return "garmin"

    return "generic"


def classify_and_filter_cycling_sport_type(raw_type: Any, source_code: str, activity_name: str = "") -> tuple[bool, str]:
    """활동 유형 문자열이 사이클링인지 판별하고 표준 sport_type('VirtualRide' 또는 'Ride')을 반환한다."""
    type_text = "" if _is_null_like(raw_type) else str(raw_type).strip()
    type_low = type_text.lower()
    name_low = str(activity_name or "").strip().lower()

    # MyWhoosh와 Zwift 전용 CSV는 기본적으로 가상 사이클링 활동
    if source_code in {"mywhoosh", "zwift"}:
        if type_low and any(non_kw in type_low for non_kw in ("run", "running", "walk", "러닝", "달리기", "걷기")):
            return False, ""
        return True, "VirtualRide"

    # 활동 유형 컬럼이 비어 있는 일반 라이딩 요약 CSV는 라이딩으로 수용
    if not type_low:
        if any(kw in name_low for kw in INDOOR_CYCLING_KEYWORDS):
            return True, "VirtualRide"
        return True, "Ride"

    # 명확히 사이클링 키워드가 있는지 먼저 확인
    is_bike = any(ckw in type_low for ckw in CYCLING_TYPE_KEYWORDS)
    if not is_bike and any(nkw in type_low for nkw in NON_CYCLING_TYPE_KEYWORDS):
        return False, ""
    if not is_bike:
        # 알 수 없는 기타 스포츠(예: '기타', 'Other')에서 러닝 등이 아니면 보수적으로 제외 여부 판단
        return False, ""

    if any(ikw in type_low or ikw in name_low for ikw in INDOOR_CYCLING_KEYWORDS):
        return True, "VirtualRide"
    return True, "Ride"


# ---------------------------------------------------------------------------
# 4. 레이아웃별 파서 (요약 테이블 / 1Hz 시계열 스트림 / FitCSVTool)
# ---------------------------------------------------------------------------


def _compute_coggan_np_from_stream(power_series: np.ndarray, sample_interval_s: float = 1.0) -> float:
    """초단위 파워 시계열로부터 30초 이동평균 4제곱 평균 기반 Coggan Normalized Power를 계산한다."""
    clean_p = np.maximum(np.nan_to_num(np.asarray(power_series, dtype=float), nan=0.0), 0.0)
    if len(clean_p) == 0 or float(clean_p.max()) <= 0.0:
        return 0.0

    step = max(float(sample_interval_s), 0.2)
    window = max(1, int(round(30.0 / step)))
    if len(clean_p) < window or window <= 1:
        return round(float(clean_p.mean()), 1)

    rolling_30s = pd.Series(clean_p).rolling(window=window, min_periods=window).mean().dropna().to_numpy(dtype=float)
    if len(rolling_30s) == 0:
        return round(float(clean_p.mean()), 1)
    np_watts = float(np.power(np.mean(np.power(rolling_30s, 4)), 0.25))
    return round(np_watts, 1)


def _is_fit_csv_tool_format(df: pd.DataFrame) -> bool:
    """Garmin FitCSVTool 변환 포맷(Type, Local Number, Message, Field 1, Value 1...)인지 판별한다."""
    low_cols = {str(c).strip().lower() for c in df.columns}
    return {"type", "message"}.issubset(low_cols) and any(c.startswith("field ") for c in low_cols)


def _is_timeseries_stream_format(df: pd.DataFrame, col_map: dict[str, str]) -> bool:
    """단일 라이딩의 초단위 시계열(1Hz 스트림) CSV인지 판별한다."""
    if len(df) < 5 or "name" in col_map:
        return False

    canon_cols = {_canonical_header_token(c) for c in df.columns}
    has_stream_metric = bool(
        canon_cols
        & {
            "power",
            "watts",
            "heart_rate",
            "heartrate",
            "hr",
            "cadence",
            "altitude",
            "speed",
        }
    )
    if not has_stream_metric:
        return False

    # 시간/경과초 컬럼 확인: 초 숫자가 단조 증가하거나 동일 날짜 내 초 간격 타임스탬프인 경우
    time_candidates = [
        c
        for c in df.columns
        if _canonical_header_token(c) in {"timestamp", "time", "secs", "seconds", "elapsed_time", "timer_time"}
    ]
    if not time_candidates:
        return False

    t_col = time_candidates[0]
    sample_vals = df[t_col].head(20).tolist()
    numeric_secs = [parse_clean_float(v, -1.0) for v in sample_vals if re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", str(v))]
    if len(numeric_secs) >= 5:
        diffs = np.diff(numeric_secs)
        if np.all(diffs >= 0) and float(np.median(diffs)) <= 15.0:
            return True

    iso_list = [parse_flexible_datetime_iso(v) for v in sample_vals]
    valid_dt = pd.to_datetime([x for x in iso_list if x], errors="coerce").dropna()
    if len(valid_dt) >= 5:
        diffs_s = valid_dt.to_series().diff().dt.total_seconds().dropna()
        if not diffs_s.empty and float(diffs_s.abs().median()) <= 15.0:
            return True

    return False


def _default_activity_title(source_code: str, filename: str, world_text: str = "") -> str:
    """활동명이 비어 있을 때 출처와 파일명/월드명을 활용해 깔끔한 기본 제목을 생성한다."""
    prefix = SOURCE_CODE_TO_DISPLAY.get(source_code, "CSV")
    stem = os.path.splitext(os.path.basename(str(filename or "")))[0].strip()
    if world_text and not _is_null_like(world_text):
        return f"{prefix} - {str(world_text).strip()}"
    if stem and stem.lower() not in {"activities", "activity", "export", "rides", "data", "활동"}:
        return stem
    if source_code in {"mywhoosh", "zwift"}:
        return f"{prefix} Virtual Ride"
    return f"{prefix} Cycling Ride"


def _extract_date_from_filename(filename: str) -> str:
    """파일명에 YYYY-MM-DD 또는 YYYYMMDD 날짜가 포함된 경우 ISO 시작 시각 문자열로 추출한다."""
    stem = os.path.basename(str(filename or ""))
    m_dash = re.search(r"(20\d{2})[-_.](\d{2})[-_.](\d{2})(?:[T_-](\d{2})[-_.]?(\d{2}))?", stem)
    if m_dash:
        hh = m_dash.group(4) or "09"
        mm = m_dash.group(5) or "00"
        return f"{m_dash.group(1)}-{m_dash.group(2)}-{m_dash.group(3)}T{hh}:{mm}:00"
    m_compact = re.search(r"(20\d{2})(\d{2})(\d{2})", stem)
    if m_compact:
        return f"{m_compact.group(1)}-{m_compact.group(2)}-{m_compact.group(3)}T09:00:00"
    return datetime.now().strftime("%Y-%m-%dT09:00:00")


def _parse_fit_csv_tool_dataframe(
    df: pd.DataFrame,
    source_code: str,
    filename: str,
    ftp_w: float,
) -> list[dict[str, Any]]:
    """Garmin FitCSVTool 변환 CSV의 session 또는 record 행에서 활동 요약을 추출한다."""
    col_lookup = {str(c).strip().lower(): c for c in df.columns}
    type_col = col_lookup.get("type", "")
    msg_col = col_lookup.get("message", "")

    data_df = df
    if type_col:
        data_only = df[df[type_col].astype(str).str.strip().str.lower() == "data"]
        if not data_only.empty:
            data_df = data_only

    def _extract_kv_from_row(row: pd.Series) -> dict[str, tuple[str, str]]:
        kv: dict[str, tuple[str, str]] = {}
        idx = 1
        while True:
            f_col = col_lookup.get(f"field {idx}")
            v_col = col_lookup.get(f"value {idx}")
            u_col = col_lookup.get(f"units {idx}")
            if not f_col or not v_col:
                break
            f_name = str(row.get(f_col, "")).strip().lower()
            v_val = str(row.get(v_col, "")).strip()
            u_val = str(row.get(u_col, "")).strip().lower() if u_col else ""
            if f_name and v_val != "":
                kv[f_name] = (v_val, u_val)
            idx += 1
        return kv

    session_rows = data_df[data_df[msg_col].astype(str).str.strip().str.lower() == "session"]
    if not session_rows.empty:
        kv = _extract_kv_from_row(session_rows.iloc[-1])
        sport_raw = kv.get("sport", ("cycling", ""))[0]
        sub_sport_raw = kv.get("sub_sport", ("", ""))[0]
        is_bike, sport_type = classify_and_filter_cycling_sport_type(
            f"{sport_raw} {sub_sport_raw}", source_code, filename
        )
        if not is_bike:
            return []

        start_iso = parse_flexible_datetime_iso(
            kv.get("start_time", kv.get("timestamp", ("", "")))[0]
        ) or _extract_date_from_filename(filename)
        moving_s = int(round(parse_clean_float(kv.get("total_timer_time", kv.get("total_elapsed_time", ("0", "")))[0], 0.0)))
        dist_val, dist_unit = kv.get("total_distance", ("0", "m"))
        dist_m = parse_distance_to_meters(f"{dist_val} {dist_unit}".strip(), "distance_m", moving_s)
        elev_m = parse_clean_float(kv.get("total_ascent", ("0", ""))[0], 0.0)
        avg_w = parse_clean_float(kv.get("avg_power", ("0", ""))[0], 0.0)
        np_w = parse_clean_float(kv.get("normalized_power", ("0", ""))[0], 0.0)
        avg_hr = parse_clean_float(kv.get("avg_heart_rate", ("0", ""))[0], 0.0)
        max_hr = parse_clean_float(kv.get("max_heart_rate", ("0", ""))[0], 0.0)
        explicit_tss = parse_clean_float(kv.get("training_stress_score", ("0", ""))[0], 0.0)

        title = _default_activity_title(source_code, filename)
        est_tss = ae.estimate_single_activity_tss(
            moving_time_s=moving_s,
            average_watts=avg_w,
            weighted_average_watts=np_w,
            ftp_w=ftp_w,
            average_heartrate=avg_hr,
            max_heartrate=max_hr,
            distance_m=dist_m,
            elevation_gain_m=elev_m,
            explicit_tss=explicit_tss,
        )
        return [
            {
                "name": title,
                "sport_type": sport_type,
                "start_date_local": start_iso,
                "distance_m": round(max(dist_m, 0.0), 1),
                "moving_time_s": max(moving_s, 0),
                "total_elevation_gain_m": round(max(elev_m, 0.0), 1),
                "average_watts": round(max(avg_w, 0.0), 1),
                "weighted_average_watts": round(max(np_w, 0.0), 1),
                "average_heartrate": round(max(avg_hr, 0.0), 1),
                "max_heartrate": round(max(max_hr, 0.0), 1),
                "est_tss": est_tss,
                "source_code": source_code,
                "raw_activity_id": "",
            }
        ]

    # session 행이 없으면 record 행들을 시계열로 변환해 집계
    record_rows = data_df[data_df[msg_col].astype(str).str.strip().str.lower() == "record"]
    if record_rows.empty:
        return []

    records_expanded: list[dict[str, str]] = []
    for _, r in record_rows.iterrows():
        kv = _extract_kv_from_row(r)
        records_expanded.append({k: v[0] for k, v in kv.items()})
    stream_df = pd.DataFrame(records_expanded)
    return _parse_timeseries_stream_dataframe(stream_df, source_code, filename, ftp_w)


def _parse_timeseries_stream_dataframe(
    df: pd.DataFrame,
    source_code: str,
    filename: str,
    ftp_w: float,
) -> list[dict[str, Any]]:
    """단일 라이딩의 초단위 시계열(1Hz 스트림) DataFrame을 1개의 라이딩 활동으로 집계한다."""
    if df.empty:
        return []

    canon_to_col = {_canonical_header_token(c): c for c in df.columns}

    def _pick_col(*candidates: str) -> str | None:
        for cand in candidates:
            if cand in canon_to_col:
                return canon_to_col[cand]
        return None

    t_col = _pick_col("timestamp", "time", "secs", "seconds", "elapsed_time", "timer_time")
    p_col = _pick_col("power", "watts", "avg_power")
    hr_col = _pick_col("heart_rate", "heartrate", "hr")
    dist_col = _pick_col("distance", "distance_m", "distance_km", "total_distance")
    alt_col = _pick_col("altitude", "elevation", "enhanced_altitude")
    spd_col = _pick_col("speed", "enhanced_speed", "velocity")

    # 1) 시작 시각 및 총 이동 시간 계산
    start_iso = ""
    sample_dt_sec = 1.0
    moving_s = len(df)
    if t_col:
        first_valid = next((v for v in df[t_col].tolist() if not _is_null_like(v)), None)
        if first_valid is not None and not re.fullmatch(r"\s*\d{1,6}(?:\.\d+)?\s*", str(first_valid)):
            start_iso = parse_flexible_datetime_iso(first_valid)
            iso_series = pd.to_datetime([parse_flexible_datetime_iso(v) for v in df[t_col]], errors="coerce").dropna()
            if len(iso_series) >= 2:
                diffs = iso_series.to_series().diff().dt.total_seconds().dropna()
                active_diffs = diffs[(diffs > 0) & (diffs <= 30)]
                if not active_diffs.empty:
                    sample_dt_sec = float(active_diffs.median())
                    moving_s = int(round(float(active_diffs.sum())))
        else:
            num_t = pd.to_numeric(df[t_col], errors="coerce").dropna()
            if len(num_t) >= 2:
                diffs = num_t.diff().dropna()
                active_diffs = diffs[(diffs > 0) & (diffs <= 30)]
                if not active_diffs.empty:
                    sample_dt_sec = float(active_diffs.median())
                    moving_s = int(round(float(active_diffs.sum())))
                else:
                    moving_s = max(1, int(round(float(num_t.iloc[-1] - num_t.iloc[0]))))

    if not start_iso:
        start_iso = _extract_date_from_filename(filename)

    # 2) 파워(평균 + 30초 롤링 Coggan NP)
    avg_w = 0.0
    np_w = 0.0
    if p_col:
        p_vals = np.array([max(0.0, parse_clean_float(v, 0.0)) for v in df[p_col]], dtype=float)
        if len(p_vals) > 0 and float(p_vals.max()) > 0.0:
            avg_w = round(float(p_vals.mean()), 1)
            np_w = _compute_coggan_np_from_stream(p_vals, sample_interval_s=sample_dt_sec)

    # 3) 심박(평균/최대, 0 제외)
    avg_hr = 0.0
    max_hr = 0.0
    if hr_col:
        hr_vals = np.array([parse_clean_float(v, 0.0) for v in df[hr_col]], dtype=float)
        valid_hr = hr_vals[hr_vals > 30.0]
        if len(valid_hr) > 0:
            avg_hr = round(float(valid_hr.mean()), 1)
            max_hr = round(float(valid_hr.max()), 1)

    # 4) 누적 거리(m) 또는 속도 적분
    dist_m = 0.0
    if dist_col:
        d_vals = np.array([parse_clean_float(v, np.nan) for v in df[dist_col]], dtype=float)
        valid_d = d_vals[np.isfinite(d_vals) & (d_vals >= 0.0)]
        if len(valid_d) >= 2:
            raw_span = float(valid_d.max() - valid_d.min())
            dist_m = parse_distance_to_meters(raw_span, dist_col, moving_s)
    if dist_m <= 0.0 and spd_col:
        s_vals = np.array([max(0.0, parse_clean_float(v, 0.0)) for v in df[spd_col]], dtype=float)
        if len(s_vals) > 0 and float(s_vals.max()) > 0.0:
            # FIT speed는 주로 m/s (최댓값이 25 이하면 m/s, 그 이상이면 km/h 휴리스틱)
            is_mps = ("m/s" in str(spd_col).lower()) or (float(np.percentile(s_vals, 95)) <= 22.0)
            mps_vals = s_vals if is_mps else (s_vals / 3.6)
            dist_m = round(float(np.sum(mps_vals) * sample_dt_sec), 1)

    # 5) 획득고도(m): 3샘플 이동평균 후 양(+)의 고도 변화 합산
    elev_m = 0.0
    if alt_col:
        alt_vals = pd.Series([parse_clean_float(v, np.nan) for v in df[alt_col]], dtype=float).dropna()
        if len(alt_vals) >= 3:
            smooth_alt = alt_vals.rolling(window=3, min_periods=1).mean()
            diffs = smooth_alt.diff().dropna()
            pos_diffs = diffs[(diffs > 0.05) & (diffs < 25.0)]
            elev_m = round(float(pos_diffs.sum()), 1)
            if "ft" in str(alt_col).lower() or "feet" in str(alt_col).lower():
                elev_m = round(elev_m * 0.3048, 1)

    sport_type = "VirtualRide" if source_code in {"mywhoosh", "zwift"} else "Ride"
    title = _default_activity_title(source_code, filename)
    est_tss = ae.estimate_single_activity_tss(
        moving_time_s=moving_s,
        average_watts=avg_w,
        weighted_average_watts=np_w,
        ftp_w=ftp_w,
        average_heartrate=avg_hr,
        max_heartrate=max_hr,
        distance_m=dist_m,
        elevation_gain_m=elev_m,
    )
    return [
        {
            "name": title,
            "sport_type": sport_type,
            "start_date_local": start_iso,
            "distance_m": round(max(dist_m, 0.0), 1),
            "moving_time_s": max(moving_s, 0),
            "total_elevation_gain_m": round(max(elev_m, 0.0), 1),
            "average_watts": avg_w,
            "weighted_average_watts": np_w,
            "average_heartrate": avg_hr,
            "max_heartrate": max_hr,
            "est_tss": est_tss,
            "source_code": source_code,
            "raw_activity_id": "",
        }
    ]


def _is_summary_footer_row(row: pd.Series, col_map: dict[str, str]) -> bool:
    """엑셀/CSV 하단 합계·평균 요약 행('Total', '합계' 등)인지 판별한다."""
    check_cols = [col_map[k] for k in ("date", "name", "sport_type") if k in col_map]
    if not check_cols:
        check_cols = list(row.index[:2])
    for col in check_cols:
        val_low = str(row.get(col, "")).strip().lower()
        if val_low in SUMMARY_FOOTER_TOKENS:
            return True
    return False


# ---------------------------------------------------------------------------
# 5. 메인 CSV 파싱 · 중복 검사 · Google Sheets 저장 파이프라인
# ---------------------------------------------------------------------------


def _build_deterministic_csv_activity_id(
    source_code: str,
    start_date_local: str,
    name: str,
    distance_m: float,
    moving_time_s: int,
    raw_id: str = "",
) -> str:
    """동일 파일 재업로드 시 100% 동일하게 재현되는 결정론적 activity_id를 생성한다."""
    prefix = source_code if source_code in {"mywhoosh", "zwift", "garmin"} else "csv"
    clean_raw_id = "" if _is_null_like(raw_id) else re.sub(r"[^a-zA-Z0-9_-]", "", str(raw_id).strip())
    if clean_raw_id:
        return f"csv_{prefix}_{clean_raw_id}"

    sig = f"{prefix}|{start_date_local[:16]}|{name.strip().lower()}|{round(distance_m, -1):.0f}|{int(moving_time_s)}"
    digest = hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]
    return f"csv_{prefix}_{digest}"


def _normalize_title_for_dedup(title: Any) -> str:
    """중복 판정용으로 활동명의 공백·특수문자를 정규화한다."""
    text = str(title or "").strip().lower()
    return re.sub(r"[\s\-_/·]+", " ", text)


def _is_duplicate_against_reference(candidate: dict[str, Any], ref: dict[str, Any]) -> bool:
    """후보 활동이 기존 활동과 동일한 라이딩인지(날짜/시간 + 활동명 + 거리/시간) 정밀 판정한다."""
    if candidate["activity_id"] and candidate["activity_id"] == ref["activity_id"]:
        return True

    cand_dt: datetime | None = candidate.get("_parsed_dt")
    ref_dt: datetime | None = ref.get("_parsed_dt")
    if cand_dt is None or ref_dt is None:
        return False

    cand_name = _normalize_title_for_dedup(candidate.get("name", ""))
    ref_name = _normalize_title_for_dedup(ref.get("name", ""))
    dist_diff_m = abs(float(candidate.get("distance_m", 0.0)) - float(ref.get("distance_m", 0.0)))
    time_diff_s = abs(int(candidate.get("moving_time_s", 0)) - int(ref.get("moving_time_s", 0)))
    dt_diff_s = abs((cand_dt - ref_dt).total_seconds())

    # 조건 1: 동일 날짜·분(±2분 이내) + 동일 활동명 + 거리 오차 ±250m 이내
    if dt_diff_s <= 120.0 and cand_name == ref_name and dist_diff_m <= 250.0:
        return True

    # 조건 2: 동일 일자(YYYY-MM-DD) + 동일 활동명 + 거리 오차 ±200m + 이동시간 오차 ±90초
    if cand_dt.date() == ref_dt.date() and cand_name == ref_name and dist_diff_m <= 200.0 and time_diff_s <= 90:
        return True

    # 조건 3: 구체적 시작 시각(00:00 제외)이 ±3분 이내로 일치하고 거리(±250m)·이동시간(±90초)이 모두 일치
    has_real_clock = not (cand_dt.hour == 0 and cand_dt.minute == 0) and not (ref_dt.hour == 0 and ref_dt.minute == 0)
    if (
        has_real_clock
        and dt_diff_s <= 180.0
        and dist_diff_m <= 250.0
        and time_diff_s <= 90
        and (float(candidate.get("distance_m", 0.0)) > 0.0 or int(candidate.get("moving_time_s", 0)) > 0)
    ):
        return True

    return False


def parse_and_prepare_csv_activities(
    raw_bytes: bytes,
    filename: str,
    user_id: str,
    ftp_w: float,
    selected_source_option: str = "자동 감지",
    existing_user_activities_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """단일 CSV 바이트를 파싱·정규화·중복 검사하여 미리보기 및 저장 가능한 구조체로 반환한다."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        raise ValueError("로그인 사용자 식별자(user_id)가 필요합니다.")

    safe_ftp = float(ftp_w) if ftp_w and float(ftp_w) > 0 else 225.0
    raw_df, used_encoding = load_raw_csv_dataframe(raw_bytes)

    empty_result = {
        "filename": filename,
        "encoding": used_encoding,
        "detected_source": "generic",
        "detected_source_label": "CSV",
        "records": [],
        "new_records": [],
        "duplicate_count": 0,
        "skipped_non_ride": 0,
        "skipped_invalid": 0,
        "warnings": [],
    }

    if raw_df.empty:
        empty_result["warnings"].append(f"`{filename}`: 유효한 데이터 행이 없는 빈 CSV 파일입니다.")
        return empty_result

    source_code = detect_csv_source(raw_df, filename=filename, selected_option=selected_source_option)
    source_display = SOURCE_CODE_TO_DISPLAY.get(source_code, "CSV")
    col_map = map_summary_columns(list(raw_df.columns))

    parsed_candidates: list[dict[str, Any]] = []
    skipped_non_ride = 0
    skipped_invalid = 0
    warnings_list: list[str] = []

    # 1) 특수 레이아웃 분기: Garmin FitCSVTool 또는 단일 라이딩 1Hz 시계열 CSV
    if _is_fit_csv_tool_format(raw_df):
        parsed_candidates = _parse_fit_csv_tool_dataframe(raw_df, source_code, filename, safe_ftp)
        if not parsed_candidates:
            warnings_list.append(f"`{filename}`: FitCSVTool 파일에서 사이클링 세션 데이터를 찾지 못했습니다.")
    elif _is_timeseries_stream_format(raw_df, col_map):
        parsed_candidates = _parse_timeseries_stream_dataframe(raw_df, source_code, filename, safe_ftp)
    else:
        # 2) 일반 활동 요약 목록 CSV 파싱
        recognized_metric_keys = {"date", "distance", "moving_time", "elapsed_time", "avg_power", "np_power", "avg_hr"}
        if not (set(col_map.keys()) & recognized_metric_keys):
            empty_result["detected_source"] = source_code
            empty_result["detected_source_label"] = source_display
            empty_result["warnings"].append(
                f"`{filename}`: 인식 가능한 라이딩 컬럼(날짜, 거리, 시간, 파워 등)을 찾지 못했습니다."
            )
            return empty_result

        for _, row in raw_df.iterrows():
            if _is_summary_footer_row(row, col_map):
                continue

            raw_name = row.get(col_map["name"], "") if "name" in col_map else ""
            raw_world = row.get(col_map["world"], "") if "world" in col_map else ""
            raw_sport = row.get(col_map["sport_type"], "") if "sport_type" in col_map else ""

            title = "" if _is_null_like(raw_name) else str(raw_name).strip()
            if not title:
                title = _default_activity_title(source_code, filename, world_text=str(raw_world))
            elif raw_world and not _is_null_like(raw_world) and str(raw_world).strip().lower() not in title.lower():
                title = f"{title} ({str(raw_world).strip()})"

            is_bike, sport_type = classify_and_filter_cycling_sport_type(raw_sport, source_code, title)
            if not is_bike:
                skipped_non_ride += 1
                continue

            date_raw = row.get(col_map["date"], "") if "date" in col_map else ""
            time_of_day_raw = row.get(col_map["time_of_day"], None) if "time_of_day" in col_map else None
            start_iso = parse_flexible_datetime_iso(date_raw, time_of_day_raw)

            moving_col = col_map.get("moving_time", "")
            elapsed_col = col_map.get("elapsed_time", "")
            moving_s = parse_duration_to_seconds(row.get(moving_col, ""), moving_col) if moving_col else 0
            if moving_s <= 0 and elapsed_col:
                moving_s = parse_duration_to_seconds(row.get(elapsed_col, ""), elapsed_col)

            dist_col = col_map.get("distance", "")
            dist_m = parse_distance_to_meters(row.get(dist_col, ""), dist_col, moving_s) if dist_col else 0.0

            # 이동시간이 없고 거리 + 평균속도가 있는 경우 이동시간 역산 보완
            if moving_s <= 0 and dist_m > 0.0 and "avg_speed" in col_map:
                spd_col = col_map["avg_speed"]
                spd_kmh = parse_speed_to_kmh(row.get(spd_col, ""), spd_col)
                if spd_kmh > 0.5:
                    moving_s = int(round(((dist_m / 1000.0) / spd_kmh) * 3600.0))

            # 반대로 거리가 없고 이동시간 + 평균속도가 있는 경우 거리 역산 보완
            if dist_m <= 0.0 and moving_s > 0 and "avg_speed" in col_map:
                spd_col = col_map["avg_speed"]
                spd_kmh = parse_speed_to_kmh(row.get(spd_col, ""), spd_col)
                if spd_kmh > 0.5:
                    dist_m = round((spd_kmh * (moving_s / 3600.0)) * 1000.0, 1)

            elev_col = col_map.get("elevation", "")
            elev_m = parse_elevation_to_meters(row.get(elev_col, ""), elev_col) if elev_col else 0.0

            avg_w = max(0.0, parse_clean_float(row.get(col_map["avg_power"], ""), 0.0)) if "avg_power" in col_map else 0.0
            np_w = max(0.0, parse_clean_float(row.get(col_map["np_power"], ""), 0.0)) if "np_power" in col_map else 0.0
            avg_hr = max(0.0, parse_clean_float(row.get(col_map["avg_hr"], ""), 0.0)) if "avg_hr" in col_map else 0.0
            max_hr = max(0.0, parse_clean_float(row.get(col_map["max_hr"], ""), 0.0)) if "max_hr" in col_map else 0.0
            if avg_hr > 0.0 and 0.0 < max_hr < avg_hr:
                max_hr = avg_hr

            explicit_tss = max(0.0, parse_clean_float(row.get(col_map["tss"], ""), 0.0)) if "tss" in col_map else 0.0
            raw_act_id = str(row.get(col_map["activity_id"], "")).strip() if "activity_id" in col_map else ""

            # 날짜가 없거나 모든 운동 지표(거리·시간·파워)가 0인 무효 행은 건너뜀
            if not start_iso or (dist_m <= 0.0 and moving_s <= 0 and avg_w <= 0.0 and np_w <= 0.0):
                skipped_invalid += 1
                continue

            est_tss = ae.estimate_single_activity_tss(
                moving_time_s=moving_s,
                average_watts=avg_w,
                weighted_average_watts=np_w,
                ftp_w=safe_ftp,
                average_heartrate=avg_hr,
                max_heartrate=max_hr,
                distance_m=dist_m,
                elevation_gain_m=elev_m,
                explicit_tss=explicit_tss,
            )

            parsed_candidates.append(
                {
                    "name": title,
                    "sport_type": sport_type,
                    "start_date_local": start_iso,
                    "distance_m": round(dist_m, 1),
                    "moving_time_s": int(moving_s),
                    "total_elevation_gain_m": round(elev_m, 1),
                    "average_watts": round(avg_w, 1),
                    "weighted_average_watts": round(np_w, 1),
                    "average_heartrate": round(avg_hr, 1),
                    "max_heartrate": round(max_hr, 1),
                    "est_tss": est_tss,
                    "source_code": source_code,
                    "raw_activity_id": raw_act_id,
                }
            )

    # 3) 본인(clean_uid) 기존 활동 참조 목록 구성 (타 회원 행 완전 격리)
    existing_refs: list[dict[str, Any]] = []
    if existing_user_activities_df is not None and not existing_user_activities_df.empty:
        own_df = existing_user_activities_df
        if "user_id" in own_df.columns:
            own_df = own_df[own_df["user_id"].astype(str).str.strip() == clean_uid]
        for _, ex_row in own_df.iterrows():
            ex_iso = parse_flexible_datetime_iso(ex_row.get("start_date_local", ""))
            ex_dt = pd.to_datetime(ex_iso, errors="coerce")
            existing_refs.append(
                {
                    "activity_id": str(ex_row.get("activity_id", "")).strip(),
                    "name": str(ex_row.get("name", "")).strip(),
                    "distance_m": parse_clean_float(ex_row.get("distance_m", 0.0), 0.0),
                    "moving_time_s": int(round(parse_clean_float(ex_row.get("moving_time_s", 0), 0.0))),
                    "_parsed_dt": None if pd.isna(ex_dt) else ex_dt.to_pydatetime(),
                }
            )

    # 4) 결정론적 activity_id 부여, user_id 강제 귀속, 중복 판정
    final_records: list[dict[str, Any]] = []
    accepted_batch_refs: list[dict[str, Any]] = []
    duplicate_count = 0

    for item in parsed_candidates:
        act_id = _build_deterministic_csv_activity_id(
            source_code=item["source_code"],
            start_date_local=item["start_date_local"],
            name=item["name"],
            distance_m=item["distance_m"],
            moving_time_s=item["moving_time_s"],
            raw_id=item.get("raw_activity_id", ""),
        )
        dt_obj = pd.to_datetime(item["start_date_local"], errors="coerce")
        parsed_dt = None if pd.isna(dt_obj) else dt_obj.to_pydatetime()

        record: dict[str, Any] = {
            "user_id": clean_uid,
            "activity_id": act_id,
            "name": item["name"],
            "sport_type": item["sport_type"],
            "start_date_local": item["start_date_local"],
            "distance_m": float(item["distance_m"]),
            "moving_time_s": int(item["moving_time_s"]),
            "total_elevation_gain_m": float(item["total_elevation_gain_m"]),
            "average_watts": float(item["average_watts"]),
            "weighted_average_watts": float(item["weighted_average_watts"]),
            "average_heartrate": float(item["average_heartrate"]),
            "max_heartrate": float(item["max_heartrate"]),
            "est_tss": float(item["est_tss"]),
            "source_label": SOURCE_CODE_TO_DISPLAY.get(item["source_code"], "CSV"),
            "_parsed_dt": parsed_dt,
        }

        dup_reason = ""
        if any(_is_duplicate_against_reference(record, ref) for ref in existing_refs):
            dup_reason = "기존 기록 중복"
        elif any(_is_duplicate_against_reference(record, ref) for ref in accepted_batch_refs):
            dup_reason = "업로드 파일 내 중복"

        record["is_duplicate"] = bool(dup_reason)
        record["status_label"] = f"스킵 ({dup_reason})" if dup_reason else "신규 반영"

        if record["is_duplicate"]:
            duplicate_count += 1
        else:
            accepted_batch_refs.append(record)

        final_records.append(record)

    new_records = [r for r in final_records if not r["is_duplicate"]]
    return {
        "filename": filename,
        "encoding": used_encoding,
        "detected_source": source_code,
        "detected_source_label": source_display,
        "records": final_records,
        "new_records": new_records,
        "duplicate_count": duplicate_count,
        "skipped_non_ride": skipped_non_ride,
        "skipped_invalid": skipped_invalid,
        "warnings": warnings_list,
    }


def merge_multiple_csv_results(
    files_payload: list[tuple[str, bytes]],
    user_id: str,
    ftp_w: float,
    selected_source_option: str = "자동 감지",
    existing_user_activities_df: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """1개 또는 여러 개의 업로드 CSV 파일을 순차 파싱하고 파일 간 중복까지 통합 검사한다."""
    clean_uid = str(user_id or "").strip()
    running_existing_df = (
        existing_user_activities_df[
            existing_user_activities_df["user_id"].astype(str).str.strip() == clean_uid
        ].copy()
        if existing_user_activities_df is not None
        and not existing_user_activities_df.empty
        and "user_id" in existing_user_activities_df.columns
        else pd.DataFrame(columns=ACTIVITIES_SCHEMA_COLUMNS)
    )

    all_records: list[dict[str, Any]] = []
    all_new_records: list[dict[str, Any]] = []
    total_dup = 0
    total_non_ride = 0
    total_invalid = 0
    all_warnings: list[str] = []
    file_summaries: list[str] = []

    for fname, fbytes in files_payload:
        res = parse_and_prepare_csv_activities(
            raw_bytes=fbytes,
            filename=fname,
            user_id=clean_uid,
            ftp_w=ftp_w,
            selected_source_option=selected_source_option,
            existing_user_activities_df=running_existing_df,
        )
        all_records.extend(res["records"])
        all_new_records.extend(res["new_records"])
        total_dup += int(res["duplicate_count"])
        total_non_ride += int(res["skipped_non_ride"])
        total_invalid += int(res["skipped_invalid"])
        all_warnings.extend(res["warnings"])
        file_summaries.append(
            f"`{fname}` ({res['detected_source_label']} · `{res['encoding']}`: "
            f"신규 {len(res['new_records'])}건 / 중복 {res['duplicate_count']}건)"
        )

        # 다음 파일 파싱 시 앞선 파일의 신규 레코드와도 중복 검사되도록 누적 병합
        if res["new_records"]:
            added_df = pd.DataFrame(
                [{col: rec[col] for col in ACTIVITIES_SCHEMA_COLUMNS} for rec in res["new_records"]]
            )
            running_existing_df = pd.concat([running_existing_df, added_df], ignore_index=True)

    new_dist_km = round(sum(float(r["distance_m"]) for r in all_new_records) / 1000.0, 2)
    new_elev_m = round(sum(float(r["total_elevation_gain_m"]) for r in all_new_records), 1)
    new_tss = round(sum(float(r["est_tss"]) for r in all_new_records), 1)

    return {
        "records": all_records,
        "new_records": all_new_records,
        "new_count": len(all_new_records),
        "duplicate_count": total_dup,
        "skipped_non_ride": total_non_ride,
        "skipped_invalid": total_invalid,
        "total_distance_km": new_dist_km,
        "total_elevation_m": new_elev_m,
        "total_est_tss": new_tss,
        "warnings": all_warnings,
        "file_summaries": file_summaries,
    }


def save_imported_activities_to_sheet(
    activities_ws: Any,
    user_id: str,
    candidate_new_records: list[dict[str, Any]],
    read_latest_activities_fn: Callable[[Any], pd.DataFrame],
    clear_cache_fn: Callable[[], None] | None = None,
) -> dict[str, int]:
    """확정 버튼 클릭 시 최신 activities 시트와 재검증한 뒤 현재 회원(user_id) 행만 배치 저장한다."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        raise ValueError("로그인 사용자 식별자(user_id)가 유효하지 않습니다.")
    if not candidate_new_records:
        return {"added": 0, "skipped_duplicate": 0}

    latest_df = read_latest_activities_fn(activities_ws)
    own_latest = (
        latest_df[latest_df["user_id"].astype(str).str.strip() == clean_uid]
        if latest_df is not None and not latest_df.empty and "user_id" in latest_df.columns
        else pd.DataFrame(columns=ACTIVITIES_SCHEMA_COLUMNS)
    )

    latest_refs: list[dict[str, Any]] = []
    for _, ex_row in own_latest.iterrows():
        ex_iso = parse_flexible_datetime_iso(ex_row.get("start_date_local", ""))
        ex_dt = pd.to_datetime(ex_iso, errors="coerce")
        latest_refs.append(
            {
                "activity_id": str(ex_row.get("activity_id", "")).strip(),
                "name": str(ex_row.get("name", "")).strip(),
                "distance_m": parse_clean_float(ex_row.get("distance_m", 0.0), 0.0),
                "moving_time_s": int(round(parse_clean_float(ex_row.get("moving_time_s", 0), 0.0))),
                "_parsed_dt": None if pd.isna(ex_dt) else ex_dt.to_pydatetime(),
            }
        )

    rows_to_append: list[list[Any]] = []
    skipped_dup = 0
    for rec in candidate_new_records:
        dt_obj = pd.to_datetime(rec.get("start_date_local", ""), errors="coerce")
        check_rec = dict(rec)
        check_rec["_parsed_dt"] = None if pd.isna(dt_obj) else dt_obj.to_pydatetime()

        if any(_is_duplicate_against_reference(check_rec, ref) for ref in latest_refs):
            skipped_dup += 1
            continue

        latest_refs.append(check_rec)
        # 기존 activities 탭 12열 스키마와 컬럼 순서·자료형 완전 일치 및 user_id 강제 고정
        rows_to_append.append(
            [
                clean_uid,
                str(rec["activity_id"]).strip(),
                str(rec["name"]).strip() or "CSV Ride",
                str(rec["sport_type"]).strip() or "Ride",
                str(rec["start_date_local"]).strip(),
                round(float(rec["distance_m"]), 1),
                int(rec["moving_time_s"]),
                round(float(rec["total_elevation_gain_m"]), 1),
                round(float(rec["average_watts"]), 1),
                round(float(rec["weighted_average_watts"]), 1),
                round(float(rec["average_heartrate"]), 1),
                round(float(rec["max_heartrate"]), 1),
            ]
        )

    if rows_to_append:
        activities_ws.append_rows(rows_to_append, value_input_option="USER_ENTERED")
        if callable(clear_cache_fn):
            clear_cache_fn()

    return {
        "added": len(rows_to_append),
        "skipped_duplicate": skipped_dup,
    }


# ---------------------------------------------------------------------------
# 6. Streamlit CSV 업로드 · 미리보기 · 확정 저장 UI 컴포넌트
# ---------------------------------------------------------------------------


def build_preview_dataframe(records: list[dict[str, Any]]) -> pd.DataFrame:
    """변환된 레코드 목록을 사용자 미리보기용 한글 컬럼 DataFrame으로 포맷팅한다."""
    if not records:
        return pd.DataFrame()

    rows: list[dict[str, Any]] = []
    for rec in records:
        rows.append(
            {
                "상태": rec["status_label"],
                "출처": rec["source_label"],
                "날짜/시간": str(rec["start_date_local"]).replace("T", " ")[:16],
                "라이딩명": rec["name"],
                "종목": rec["sport_type"],
                "거리(km)": round(float(rec["distance_m"]) / 1000.0, 2),
                "이동시간": format_seconds_hms(rec["moving_time_s"]),
                "획득고도(m)": round(float(rec["total_elevation_gain_m"]), 0),
                "평균파워(W)": round(float(rec["average_watts"]), 0),
                "NP/가중파워(W)": round(float(rec["weighted_average_watts"]), 0),
                "평균심박(bpm)": round(float(rec["average_heartrate"]), 0),
                "추정 TSS": round(float(rec["est_tss"]), 1),
            }
        )
    return pd.DataFrame(rows)


def render_csv_upload_panel(
    activities_ws: Any,
    user: dict[str, Any],
    ftp_w: float,
    existing_user_activities_df: pd.DataFrame | None,
    read_latest_activities_fn: Callable[[Any], pd.DataFrame],
    clear_cache_fn: Callable[[], None] | None = None,
    format_error_fn: Callable[[Exception], str] | None = None,
    expanded: bool = False,
) -> None:
    """CSV 파일 업로드·미리보기·확정 저장 카드를 렌더링한다."""
    _ = expanded  # 하위 호환 인자 유지
    user_id = str(user.get("user_id", "")).strip()
    uploader_nonce = int(st.session_state.get("csv_uploader_nonce", 0))
    show_close_btn = bool(st.session_state.get("csv_panel_open", False))

    with st.container(border=True):
        if show_close_btn:
            h_col1, h_col2 = st.columns([3.4, 1.0])
            with h_col1:
                st.markdown("##### 라이딩 CSV 파일 업로드 (Garmin · Zwift · MyWhoosh)")
            with h_col2:
                if st.button("닫기", key="csv_panel_close_btn", width="stretch"):
                    st.session_state["csv_panel_open"] = False
                    st.rerun()
        else:
            st.markdown("##### 라이딩 CSV 파일 업로드 (Garmin · Zwift · MyWhoosh)")
        st.caption(
            "**MyWhoosh**, **Zwift**, **Garmin** 활동 요약 CSV 또는 FIT→CSV 변환 파일을 업로드하면 "
            "현재 로그인한 본인 계정의 라이딩 기록으로 정규화·통합합니다. "
            "(미리보기 확인 후 **[현재 회원 기록에 반영]** 버튼을 눌러야 저장됩니다.)"
        )

        u_col1, u_col2 = st.columns([1.1, 2.2])
        with u_col1:
            selected_source = st.selectbox(
                "파일 출처 선택",
                options=CSV_SOURCE_OPTIONS,
                index=0,
                key="csv_import_source_select",
            )
        with u_col2:
            uploaded_files = st.file_uploader(
                "CSV 파일 선택 (1개 또는 여러 개 동시 업로드 가능)",
                type=["csv"],
                accept_multiple_files=True,
                key=f"csv_import_file_uploader_{uploader_nonce}",
            )

        if not uploaded_files:
            return

        files_payload = [(uf.name, uf.getvalue()) for uf in uploaded_files]
        merged = merge_multiple_csv_results(
            files_payload=files_payload,
            user_id=user_id,
            ftp_w=ftp_w,
            selected_source_option=selected_source,
            existing_user_activities_df=existing_user_activities_df,
        )

        for warn_text in merged["warnings"]:
            st.warning(warn_text)

        if merged["file_summaries"]:
            st.caption("파싱 요약: " + " · ".join(merged["file_summaries"]))

        extra_notes: list[str] = []
        if merged["duplicate_count"] > 0:
            extra_notes.append(f"기존/중복 기록 **{merged['duplicate_count']}건** 자동 스킵")
        if merged["skipped_non_ride"] > 0:
            extra_notes.append(f"비라이딩 종목 **{merged['skipped_non_ride']}건** 제외")
        if merged["skipped_invalid"] > 0:
            extra_notes.append(f"빈 행/무효 행 **{merged['skipped_invalid']}건** 제외")
        if extra_notes:
            st.info(" · ".join(extra_notes))

        if not merged["records"]:
            st.warning("반영 가능한 사이클링 활동 행이 없습니다. CSV 컬럼 구성을 확인해 주세요.")
            return

        # 미리보기 요약 KPI (신규 반영 예정 기준)
        with st.container(key="csv_kpi_4col"):
            m_cols = st.columns(4)
            m_cols[0].metric("신규 반영 건수", f"{merged['new_count']}건")
            m_cols[1].metric("총 거리", f"{merged['total_distance_km']:,.1f} km")
            m_cols[2].metric("총 획득고도", f"{merged['total_elevation_m']:,.0f} m")
            m_cols[3].metric("추정 TSS 합계", f"{merged['total_est_tss']:,.0f} TSS")

        preview_df = build_preview_dataframe(merged["records"])
        st.dataframe(preview_df, width="stretch", hide_index=True)

        can_commit = merged["new_count"] > 0
        if not can_commit:
            st.info("업로드한 파일의 모든 라이딩이 이미 본인 기록에 존재하여 새로 추가할 항목이 없습니다.")
            return

        if st.button(
            f"현재 회원 기록에 반영 ({merged['new_count']}건 저장)",
            type="primary",
            width="stretch",
            key=f"csv_commit_save_btn_{uploader_nonce}",
        ):
            with st.spinner("선택한 CSV 라이딩 기록을 Google Sheets에 저장하는 중..."):
                try:
                    save_res = save_imported_activities_to_sheet(
                        activities_ws=activities_ws,
                        user_id=user_id,
                        candidate_new_records=merged["new_records"],
                        read_latest_activities_fn=read_latest_activities_fn,
                        clear_cache_fn=clear_cache_fn,
                    )
                    st.session_state["csv_uploader_nonce"] = uploader_nonce + 1
                    st.session_state["csv_panel_open"] = False
                    st.session_state["flash_success"] = (
                        f"CSV 라이딩 기록 반영 완료: 신규 {save_res['added']}건 저장 "
                        f"(중복 스킵 {merged['duplicate_count'] + save_res['skipped_duplicate']}건)"
                    )
                    st.rerun()
                except Exception as exc:
                    err_text = format_error_fn(exc) if callable(format_error_fn) else str(exc)
                    st.error(f"CSV 기록 저장 실패: {err_text}")
