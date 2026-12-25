"""지인 공유용 회원제 Strava 라이딩 분석 웹앱.

- 데이터 저장소: Google Sheets (users, tokens, activities, sessions 4개 탭)
- 보안 원칙: SHA-256 + 랜덤 Salt 해싱, 세션 토큰 SHA-256 해시 저장, user_id 기반 완전 데이터 격리
- 개인정보 규정: Strava 라이딩·생체 데이터는 외부 AI/LLM으로 전송하지 않으며
  오직 로컬 pandas/numpy 연산으로만 분석한다.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib
import inspect
import logging
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import altair as alt
import gspread
import numpy as np
import pandas as pd
import requests
import streamlit as st
from google.oauth2.service_account import Credentials
from gspread.exceptions import APIError
from gspread.http_client import HTTPClient

try:
    import extra_streamlit_components as stx
except ImportError:
    stx = None

import analytics_engine as ae
import app_navigation_ui as _nav_mod
import csv_import_module as _csv_mod
import simulator_module as _sim_mod
import ui_components as uic

UI_THEME_VERSION = "glassmorphism_v7"

# Streamlit Cloud 핫리로드 시 sys.modules에 구버전 하위 모듈(이전 CSS/3x2 세로 버튼 등)이 캐시되어 남는 현상 강제 갱신
if (
    getattr(ae, "UI_THEME_VERSION", "") != UI_THEME_VERSION
    or not hasattr(ae, "estimate_if_and_tss_arrays")
    or not hasattr(ae, "estimate_single_activity_tss")
    or not hasattr(ae, "compute_elev_per_km")
    or not hasattr(ae, "calculate_goal_progress_summary")
):
    ae = importlib.reload(ae)
if (
    getattr(uic, "UI_THEME_VERSION", "") != UI_THEME_VERSION
    or not hasattr(uic, "compute_readiness_coaching_state")
    or not hasattr(uic, "inject_global_glass_css")
    or not hasattr(uic, "render_goal_status_bento_card")
    or not hasattr(uic, "build_metric_delta_kwargs")
    or not hasattr(uic, "build_plotly_bottom_legend_layout")
):
    uic = importlib.reload(uic)
if (
    getattr(_nav_mod, "UI_THEME_VERSION", "") != UI_THEME_VERSION
    or not hasattr(_nav_mod, "render_icon_rail_nav")
    or "between_sim_and_zones_renderer" not in inspect.signature(_nav_mod.render_app_shell).parameters
):
    _nav_mod = importlib.reload(
        _nav_mod
    )
if getattr(_csv_mod, "UI_THEME_VERSION", "") != UI_THEME_VERSION or not hasattr(_csv_mod, "CSV_EXPANDER_LABEL"):
    _csv_mod = importlib.reload(_csv_mod)
if (
    getattr(_sim_mod, "UI_THEME_VERSION", "") != UI_THEME_VERSION
    or not hasattr(_sim_mod, "render_wkg_simulator")
    or "default_goal_ftp" not in inspect.signature(_sim_mod.render_wkg_simulator).parameters
    or not hasattr(_sim_mod, "PLOTLY_RESPONSIVE_LEGEND_V1")
):
    _sim_mod = importlib.reload(_sim_mod)

render_app_shell = _nav_mod.render_app_shell
render_csv_upload_panel = _csv_mod.render_csv_upload_panel
render_wkg_simulator = _sim_mod.render_wkg_simulator
build_metric_delta_kwargs = uic.build_metric_delta_kwargs
build_static_metric_sub_kwargs = uic.build_static_metric_sub_kwargs

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 상수 및 워크시트 스키마 정의
# ---------------------------------------------------------------------------

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

STRAVA_AUTH_URL = "https://www.strava.com/oauth/authorize"
STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"
STRAVA_DEAUTHORIZE_URL = "https://www.strava.com/oauth/deauthorize"
STRAVA_ATHLETE_URL = "https://www.strava.com/api/v3/athlete"
STRAVA_ACTIVITIES_URL = "https://www.strava.com/api/v3/athlete/activities"
TOKEN_REFRESH_BUFFER_SECONDS = 300  # 만료 5분 전 자동 갱신

AUTH_COOKIE_NAME = "auth_token"
AUTH_SESSION_DAYS = 30
BANNED_ACCOUNT_MESSAGE = "이용이 제한된 계정입니다."

WORKSHEET_SCHEMAS: dict[str, list[str]] = {
    "users": [
        "user_id",
        "username",
        "password_hash",
        "nickname",
        "ftp_w",
        "weight_kg",
        "role",
        "created_at",
        "target_weight_kg",  # 기존 8열 시트와 하위 호환되는 레거시 확장 컬럼
        "status",  # 계정 상태 확장 컬럼 (미존재 시 기본값 active)
        "bike_weight_kg",  # 자전거 무게 확장 컬럼 (미존재 시 기본값 7.4)
        "target_weight",  # 목표 체중 (kg)
        "target_ftp",  # 목표 FTP (W)
        "goal_start_weight",  # 목표 설정 시점 기준 체중 (kg)
        "goal_start_ftp",  # 목표 설정 시점 기준 FTP (W)
    ],
    "tokens": [
        "user_id",
        "strava_athlete_id",
        "access_token",
        "refresh_token",
        "expires_at",
        "updated_at",
    ],
    "activities": [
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
    ],
    "sessions": [
        "token_hash",
        "user_id",
        "expires_at",
        "created_at",
    ],
}

CYCLING_EXTRA_TYPES = {"handcycle", "velomobile"}

RIDE_STYLE_ORDER = ["평지/크루징", "낙타등/혼합", "업힐 집중"]

UPHILL_KEYWORDS = [
    "남산",
    "북악",
    "고개",
    "업힐",
    "구룡령",
    "대관령",
    "화악산",
    "명달리",
    "분원리",
    "벗고개",
    "서후고개",
    "중미산",
    "호명산",
    "climb",
    "uphill",
    "alpe",
    "kom",
]

UPHILL_PRESET_OPTIONS = ["전체 업힐(자동 추출)", "남산", "북악", "고개", "업힐", "구룡령"]

POWER_ZONE_LABELS = [
    "Z1 회복 (<55%)",
    "Z2 지구력 (55~75%)",
    "Z3 템포 (75~90%)",
    "Z4 역치 (90~105%)",
    "Z5 무산소+ (105%+)",
]


# ---------------------------------------------------------------------------
# 마크다운 렌더링 유틸리티 (GFM 단일 물결표 취소선 오인 방지)
# ---------------------------------------------------------------------------


def _escape_markdown_tilde(text: Any) -> str:
    """마크다운 텍스트의 물결표(~)가 취소선으로 오인되지 않도록 이스케이프한다."""
    return str(text).replace(r"\~", "~").replace("~", r"\~")


# ---------------------------------------------------------------------------
# 보안 유틸리티 (비밀번호 해싱 / OAuth state 서명)
# ---------------------------------------------------------------------------


def hash_password(password: str, salt: str | None = None) -> str:
    """SHA-256 + 랜덤 Salt 방식으로 비밀번호 해시 문자열을 생성한다."""
    if not isinstance(password, str) or not password:
        raise ValueError("비밀번호는 비어 있을 수 없습니다.")
    actual_salt = salt if salt is not None else secrets.token_hex(16)
    digest = hashlib.sha256(f"{actual_salt}:{password}".encode("utf-8")).hexdigest()
    return f"sha256${actual_salt}${digest}"


def verify_password(password: str, stored_hash: str) -> bool:
    """입력 비밀번호가 저장된 해시(SHA-256 + Salt)와 일치하는지 안전하게 검증한다."""
    if not password or not stored_hash or not isinstance(stored_hash, str):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    algorithm, salt, expected_digest = parts
    if algorithm != "sha256" or not salt or not expected_digest:
        return False
    actual_digest = hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()
    return hmac.compare_digest(actual_digest, expected_digest)


def create_oauth_state(user_id: str, client_secret: str) -> str:
    """OAuth state 파라미터에 user_id와 위변조 방지 HMAC 서명을 포함한다."""
    uid = str(user_id).strip()
    signature = hmac.new(
        client_secret.encode("utf-8"),
        uid.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]
    return f"{uid}:{signature}"


def verify_oauth_state(
    state: str,
    client_secret: str,
    expected_user_id: str | None = None,
) -> tuple[bool, str | None]:
    """콜백 state의 HMAC 서명과 현재 로그인 user_id 일치 여부를 검증한다."""
    if not state or ":" not in state:
        return False, None
    uid, received_sig = state.split(":", 1)
    uid = uid.strip()
    if not uid or not received_sig:
        return False, None
    expected_sig = hmac.new(
        client_secret.encode("utf-8"),
        uid.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:16]
    if not hmac.compare_digest(received_sig, expected_sig):
        return False, None
    if expected_user_id is not None and uid != str(expected_user_id).strip():
        return False, None
    return True, uid


# ---------------------------------------------------------------------------
# Google Sheets 연결 및 스키마 자동 초기화 (하위 호환 확장 포함)
# ---------------------------------------------------------------------------


def _col_index_to_letter(col_idx: int) -> str:
    """1-based 열 번호를 엑셀/시트 열 문자(A, B, ..., Z, AA)로 변환한다."""
    result = ""
    current = col_idx
    while current > 0:
        current, remainder = divmod(current - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _safe_update_worksheet_range(worksheet: Any, values: list[list[Any]], range_name: str, required_cols: int) -> None:
    """그리드 열 개수 제한(exceeds grid limits) 발생 시 자동으로 열을 확장한 뒤 재시도한다."""
    if hasattr(worksheet, "col_count") and hasattr(worksheet, "add_cols"):
        try:
            col_count = getattr(worksheet, "col_count", required_cols)
            if isinstance(col_count, int) and col_count < required_cols:
                worksheet.add_cols(required_cols - col_count)
        except Exception:
            pass
    try:
        worksheet.update(values=values, range_name=range_name)
    except APIError as err:
        if "exceeds grid limits" in str(err).lower() and hasattr(worksheet, "add_cols"):
            worksheet.add_cols(max(4, required_cols))
            worksheet.update(values=values, range_name=range_name)
        else:
            raise


def ensure_worksheets(spreadsheet: Any) -> dict[str, Any]:
    """users, tokens, activities, sessions 워크시트와 첫 행 헤더를 자동 초기화/하위호환 확장한다."""
    existing_map = {ws.title: ws for ws in spreadsheet.worksheets()}
    worksheets: dict[str, Any] = {}

    for sheet_name, headers in WORKSHEET_SCHEMAS.items():
        if sheet_name in existing_map:
            ws = existing_map[sheet_name]
        else:
            ws = spreadsheet.add_worksheet(
                title=sheet_name,
                rows=1000,
                cols=len(headers),
            )

        first_row = [str(cell).strip() for cell in ws.row_values(1)]
        if not first_row or all(cell == "" for cell in first_row):
            # 첫 행이 비어 있으면 전체 스키마 헤더 삽입
            _safe_update_worksheet_range(ws, values=[headers], range_name="A1", required_cols=len(headers))
        else:
            # 기존 시트에 신규 확장 컬럼(예: target_weight, target_ftp 등)이 누락된 경우 오른쪽 끝에 안전하게 추가
            missing_headers = [col for col in headers if col not in first_row]
            if missing_headers:
                updated_headers = first_row + missing_headers
                end_col = _col_index_to_letter(len(updated_headers))
                _safe_update_worksheet_range(
                    ws,
                    values=[updated_headers],
                    range_name=f"A1:{end_col}1",
                    required_cols=len(updated_headers),
                )

        worksheets[sheet_name] = ws

    return worksheets


class ResilientSheetsHTTPClient(HTTPClient):
    """Google Sheets 429 할당량 초과 및 5xx/일시 네트워크 오류 시 스레드 안전하게 지수 백오프 재시도한다."""

    MAX_RETRIES: int = 4
    BASE_DELAY_SEC: float = 1.0
    MAX_DELAY_SEC: float = 12.0

    def request(self, *args: Any, **kwargs: Any) -> Any:
        last_err: Exception | None = None
        for attempt in range(self.MAX_RETRIES + 1):
            try:
                return super().request(*args, **kwargs)
            except APIError as err:
                last_err = err
                code = int(getattr(err, "code", 0) or 0)
                is_retryable = code in {408, 429} or code >= 500
                if not is_retryable or attempt >= self.MAX_RETRIES:
                    raise
                delay = min(self.BASE_DELAY_SEC * (2**attempt), self.MAX_DELAY_SEC)
                jitter = secrets.randbelow(300) / 1000.0
                time.sleep(delay + jitter)
            except requests.RequestException as err:
                last_err = err
                if attempt >= self.MAX_RETRIES:
                    raise
                delay = min(self.BASE_DELAY_SEC * (2**attempt), self.MAX_DELAY_SEC)
                jitter = secrets.randbelow(300) / 1000.0
                time.sleep(delay + jitter)
        if last_err is not None:
            raise last_err
        return super().request(*args, **kwargs)


def _format_friendly_operational_error(exc: Exception) -> str:
    """Google Sheets·Strava API 및 네트워크 예외를 사용자 친화적인 한국어 안내 문구로 변환한다."""
    if isinstance(exc, APIError):
        code = int(getattr(exc, "code", 0) or 0)
        if code == 429:
            return (
                "접속이 일시적으로 집중되어 Google Sheets 조회 한도(분당 할당량)에 도달했습니다. "
                "약 10~20초 후 다시 시도해 주세요."
            )
        if code in {401, 403}:
            return (
                "Google Sheets 접근 권한을 확인할 수 없습니다. "
                "서비스 계정 이메일(`client_email`)에 스프레드시트 편집 권한이 공유되어 있는지 확인해 주세요."
            )
        if code >= 500:
            return "Google Sheets 서버가 일시적으로 응답하지 않습니다. 잠시 후 다시 시도해 주세요."

    if isinstance(exc, requests.HTTPError) and getattr(exc, "response", None) is not None:
        status_code = int(exc.response.status_code)
        req_url = str(getattr(exc.response, "url", "") or "")
        if "strava.com" in req_url:
            if status_code in {400, 401}:
                return (
                    "Strava 인증 토큰이 만료되었거나 연동이 해제되었습니다. "
                    "**Connect with Strava (다시 연동)** 버튼을 눌러 재연동해 주세요."
                )
            if status_code == 403:
                return (
                    "Strava 권한 범위(활동 읽기 권한)가 부족하거나 앱 연동 인원 한도에 도달했습니다. "
                    "활동 읽기 권한 체크 후 다시 연동해 주세요."
                )
            if status_code == 429:
                return "Strava API 요청 한도(15분 할당량)에 일시 도달했습니다. 약 15분 후 다시 동기화해 주세요."
            if status_code >= 500:
                return "Strava 서버가 일시적으로 불안정합니다. 잠시 후 다시 시도해 주세요."

    if isinstance(exc, requests.Timeout):
        return "외부 서버 응답 시간이 초과되었습니다. 네트워크 상태를 확인한 뒤 잠시 후 다시 시도해 주세요."
    if isinstance(exc, requests.ConnectionError):
        return "네트워크 연결이 일시적으로 불안정합니다. 잠시 후 다시 시도해 주세요."

    return str(exc)


@st.cache_resource(show_spinner=False)
def get_spreadsheet_and_worksheets() -> tuple[Any, dict[str, Any]]:
    """Streamlit secrets 기반 서비스 계정으로 Google Sheets에 연결하고 시트를 초기화한다."""
    service_account_info = dict(st.secrets["gcp_service_account"])
    spreadsheet_id = str(st.secrets["google_sheets"]["spreadsheet_id"]).strip()

    credentials = Credentials.from_service_account_info(
        service_account_info,
        scopes=GOOGLE_SCOPES,
    )
    client = gspread.authorize(credentials, http_client=ResilientSheetsHTTPClient)
    spreadsheet = client.open_by_key(spreadsheet_id)
    worksheets = ensure_worksheets(spreadsheet)
    return spreadsheet, worksheets


def _get_worksheets_with_reconnect() -> tuple[Any, dict[str, Any]]:
    """캐시된 Sheets 연결에서 예기치 않은 세션 오류가 나면 캐시를 비우고 1회 재연결한다."""
    try:
        return get_spreadsheet_and_worksheets()
    except Exception:
        if hasattr(get_spreadsheet_and_worksheets, "clear"):
            get_spreadsheet_and_worksheets.clear()
        return get_spreadsheet_and_worksheets()


def _fetch_worksheet_df_uncached(worksheet: Any, expected_columns: list[str]) -> pd.DataFrame:
    """캐시를 거치지 않고 워크시트 원본 데이터를 DataFrame으로 직접 읽어온다."""
    values = worksheet.get_all_values()
    if not values or len(values) <= 1:
        return pd.DataFrame(columns=expected_columns)

    raw_headers_orig = [str(col).strip() for col in values[0]]
    seen_headers: set[str] = set()
    raw_headers: list[str] = []
    for idx, col_name in enumerate(raw_headers_orig):
        if not col_name or col_name in seen_headers:
            raw_headers.append(f"_extra_col_{idx}")
        else:
            seen_headers.add(col_name)
            raw_headers.append(col_name)

    rows = values[1:]
    normalized_rows: list[list[str]] = []
    header_len = len(raw_headers)
    for row in rows:
        if len(row) < header_len:
            row = row + [""] * (header_len - len(row))
        elif len(row) > header_len:
            row = row[:header_len]
        normalized_rows.append(row)

    df = pd.DataFrame(normalized_rows, columns=raw_headers)
    for col in expected_columns:
        if col not in df.columns:
            df[col] = ""
    return df[expected_columns]


@st.cache_data(ttl=30, show_spinner=False)
def _read_worksheet_df_cached(
    _worksheet: Any,
    sheet_instance_key: str,
    expected_columns: tuple[str, ...],
) -> pd.DataFrame:
    """워크시트 읽기 결과를 30초간 단기 캐싱해 Google Sheets 분당 읽기 할당량(60회) 소모를 방지한다."""
    _ = sheet_instance_key  # 인스턴스별 고유 캐시 키 구분용
    return _fetch_worksheet_df_uncached(_worksheet, list(expected_columns))


def read_worksheet_df(
    worksheet: Any,
    expected_columns: list[str],
    *,
    use_cache: bool = True,
) -> pd.DataFrame:
    """워크시트 전체 데이터를 안전하게 DataFrame으로 읽어온다(기본 30초 단기 캐시 적용)."""
    if not use_cache:
        return _fetch_worksheet_df_uncached(worksheet, expected_columns)

    sheet_title = str(getattr(worksheet, "title", "ws"))
    sheet_key = f"{sheet_title}:{id(worksheet)}"
    cached_df = _read_worksheet_df_cached(worksheet, sheet_key, tuple(expected_columns))
    return cached_df.copy()


def _find_row_index_by_value(worksheet: Any, column_name: str, target_value: str) -> int | None:
    """특정 컬럼 값이 일치하는 첫 행의 1-based 행 번호를 반환한다."""
    values = worksheet.get_all_values()
    if not values or len(values) <= 1:
        return None
    headers = [str(h).strip() for h in values[0]]
    if column_name not in headers:
        return None
    col_pos = headers.index(column_name)
    target = str(target_value).strip()
    for idx, row in enumerate(values[1:], start=2):
        cell_val = str(row[col_pos]).strip() if col_pos < len(row) else ""
        if cell_val == target:
            return idx
    return None


def _safe_float(value: Any, default: float = 0.0) -> float:
    """문자열/결측치(None, NaN, 빈 값)를 안전하게 유한 float으로 변환한다."""
    try:
        if value is None:
            return default
        text = str(value).strip()
        if not text or text.lower() in {"nan", "none", "null", "nat"}:
            return default
        parsed = float(text)
        return parsed if np.isfinite(parsed) else default
    except (TypeError, ValueError):
        return default


def _safe_optional_positive_float(value: Any) -> float | None:
    """유효한 양수(>0) 셀 값은 float으로, 결측치(None/NaN/빈 문자열/0 이하)는 None으로 안전 변환한다."""
    parsed = _safe_float(value, 0.0)
    return parsed if parsed > 0.0 else None


def _safe_int(value: Any, default: int = 0) -> int:
    """문자열/결측치를 안전하게 int로 변환한다."""
    try:
        if value is None or str(value).strip() == "":
            return default
        return int(float(value))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# 회원 관리 로직 (회원가입 / 로그인 / 프로필 조회·수정)
# ---------------------------------------------------------------------------


def _row_to_user_session(row: pd.Series | dict[str, Any]) -> dict[str, Any]:
    """users 시트 행을 세션 저장용 사용자 딕셔너리(비밀번호 해시 제외)로 변환한다.

    기존 행에 target_weight, target_ftp, target_weight_kg, bike_weight_kg 등이 없거나 비어 있어도
    KeyError·NaN·None 오류 없이 안전한 기본값을 사용한다.
    """
    ftp_raw = _safe_optional_positive_float(row.get("ftp_w"))
    ftp_w = round(ftp_raw, 1) if ftp_raw is not None else 200.0

    weight_raw = _safe_optional_positive_float(row.get("weight_kg"))
    weight_kg = round(weight_raw, 1) if weight_raw is not None else 70.0

    explicit_target_weight = _safe_optional_positive_float(row.get("target_weight"))
    target_weight = round(explicit_target_weight, 1) if explicit_target_weight is not None else None

    explicit_target_ftp = _safe_optional_positive_float(row.get("target_ftp"))
    target_ftp = round(explicit_target_ftp, 1) if explicit_target_ftp is not None else None

    raw_start_weight = _safe_optional_positive_float(row.get("goal_start_weight"))
    goal_start_weight = round(raw_start_weight, 1) if raw_start_weight is not None else None

    raw_start_ftp = _safe_optional_positive_float(row.get("goal_start_ftp"))
    goal_start_ftp = round(raw_start_ftp, 1) if raw_start_ftp is not None else None

    legacy_target_weight = _safe_optional_positive_float(row.get("target_weight_kg"))
    if target_weight is not None:
        target_weight_kg = target_weight
    elif legacy_target_weight is not None:
        target_weight_kg = round(legacy_target_weight, 1)
    else:
        target_weight_kg = weight_kg

    raw_bike_weight = _safe_optional_positive_float(row.get("bike_weight_kg"))
    bike_weight_kg = round(raw_bike_weight, 1) if raw_bike_weight is not None else 7.4

    raw_status = str(row.get("status", "")).strip().lower()
    account_status = raw_status if raw_status and raw_status not in {"nan", "none", "null"} else "active"

    raw_role = str(row.get("role", "")).strip()
    role = raw_role if raw_role and raw_role.lower() not in {"nan", "none", "null"} else "member"

    raw_created = str(row.get("created_at", "")).strip()
    created_at = "" if raw_created.lower() in {"nan", "none", "null"} else raw_created

    return {
        "user_id": str(row.get("user_id", "")).strip(),
        "username": str(row.get("username", "")).strip(),
        "nickname": str(row.get("nickname", "")).strip(),
        "ftp_w": ftp_w,
        "weight_kg": weight_kg,
        "target_weight": target_weight,
        "target_ftp": target_ftp,
        "goal_start_weight": goal_start_weight,
        "goal_start_ftp": goal_start_ftp,
        "has_goals": (target_weight is not None) and (target_ftp is not None),
        "target_weight_kg": target_weight_kg,
        "bike_weight_kg": bike_weight_kg,
        "role": role,
        "status": account_status,
        "created_at": created_at,
    }


def get_user_by_id(users_ws: Any, user_id: str) -> dict[str, Any] | None:
    """user_id로 회원 정보를 조회한다."""
    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"])
    if users_df.empty:
        return None
    matched = users_df[users_df["user_id"].astype(str).str.strip() == str(user_id).strip()]
    if matched.empty:
        return None
    return _row_to_user_session(matched.iloc[0])


def register_user(
    users_ws: Any,
    username: str,
    password: str,
    nickname: str,
    ftp_w: float,
    weight_kg: float,
    target_weight_kg: float | None = None,
    target_weight: float | None = None,
    target_ftp: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """초대 코드 없이 신규 회원을 즉시 등록한다."""
    clean_username = username.strip().lower()
    clean_nickname = nickname.strip()
    actual_target_weight = float(target_weight_kg) if target_weight_kg and float(target_weight_kg) > 0 else float(weight_kg)
    explicit_tw = _safe_optional_positive_float(target_weight)
    explicit_tf = _safe_optional_positive_float(target_ftp)

    if not re.fullmatch(r"[a-z0-9_.-]{3,30}", clean_username):
        return False, "아이디는 3~30자의 영문 소문자, 숫자, `_`, `.`, `-`만 사용할 수 있습니다.", None
    if len(password) < 6:
        return False, "비밀번호는 최소 6자 이상 입력해 주세요.", None
    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0 or actual_target_weight <= 0:
        return False, "FTP(W), 체중(kg), 목표 체중(kg)은 모두 0보다 큰 값이어야 합니다.", None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
    if not users_df.empty:
        existing_usernames = users_df["username"].astype(str).str.strip().str.lower()
        if (existing_usernames == clean_username).any():
            return False, "이미 사용 중인 아이디입니다. 다른 아이디를 입력해 주세요.", None

    user_id = uuid.uuid4().hex
    password_hash = hash_password(password)
    created_at = datetime.now(timezone.utc).isoformat()
    role = "member"

    rounded_tw = round(explicit_tw, 1) if explicit_tw is not None else None
    rounded_tf = round(explicit_tf, 1) if explicit_tf is not None else None

    # 시트의 현재 헤더 순서에 맞춰 안전하게 행 구성 (하위 호환 보장)
    sheet_headers = [str(h).strip() for h in users_ws.row_values(1)] or list(WORKSHEET_SCHEMAS["users"])
    row_map: dict[str, Any] = {
        "user_id": user_id,
        "username": clean_username,
        "password_hash": password_hash,
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
        "role": role,
        "created_at": created_at,
        "target_weight_kg": rounded_tw if rounded_tw is not None else round(actual_target_weight, 1),
        "status": "active",
        "bike_weight_kg": 7.4,
        "target_weight": rounded_tw if rounded_tw is not None else "",
        "target_ftp": rounded_tf if rounded_tf is not None else "",
        "goal_start_weight": round(float(weight_kg), 1) if rounded_tw is not None else "",
        "goal_start_ftp": round(float(ftp_w), 1) if rounded_tf is not None else "",
    }
    new_row = [row_map.get(col, "") for col in sheet_headers]
    users_ws.append_row(new_row, value_input_option="USER_ENTERED")
    st.cache_data.clear()
    clear_admin_members_cache()

    user_session = {
        "user_id": user_id,
        "username": clean_username,
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
        "target_weight": rounded_tw,
        "target_ftp": rounded_tf,
        "goal_start_weight": round(float(weight_kg), 1) if rounded_tw is not None else None,
        "goal_start_ftp": round(float(ftp_w), 1) if rounded_tf is not None else None,
        "has_goals": (rounded_tw is not None) and (rounded_tf is not None),
        "target_weight_kg": rounded_tw if rounded_tw is not None else round(actual_target_weight, 1),
        "bike_weight_kg": 7.4,
        "role": role,
        "status": "active",
        "created_at": created_at,
    }
    return True, "회원가입이 완료되었습니다.", user_session


def authenticate_user(users_ws: Any, username: str, password: str) -> tuple[bool, str, dict[str, Any] | None]:
    """아이디와 비밀번호를 검증해 로그인 사용자 정보를 반환한다(차단 계정 검사 포함)."""
    clean_username = username.strip().lower()
    if not clean_username or not password:
        return False, "아이디와 비밀번호를 모두 입력해 주세요.", None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
    if users_df.empty:
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    matched = users_df[users_df["username"].astype(str).str.strip().str.lower() == clean_username]
    if matched.empty:
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    user_row = matched.iloc[0]
    if not verify_password(password, str(user_row["password_hash"])):
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    # 비밀번호 검증 통과 직후 계정 차단(banned) 상태 확인
    if is_user_banned(user_row):
        return False, BANNED_ACCOUNT_MESSAGE, None

    return True, "로그인되었습니다.", _row_to_user_session(user_row)


def _ensure_user_sheet_columns(
    users_ws: Any,
    sheet_headers: list[str],
    required_cols: list[str],
) -> list[str]:
    """users 시트 첫 행에 누락된 확장 컬럼이 있으면 오른쪽 끝에 안전하게 보정 추가한다."""
    updated_headers = list(sheet_headers)
    header_changed = False
    for req_col in required_cols:
        if req_col not in updated_headers:
            updated_headers.append(req_col)
            header_changed = True
    if header_changed:
        header_end_col = _col_index_to_letter(len(updated_headers))
        _safe_update_worksheet_range(
            users_ws,
            values=[updated_headers],
            range_name=f"A1:{header_end_col}1",
            required_cols=len(updated_headers),
        )
    return updated_headers


def _find_matching_user_rows(
    all_values: list[list[str]],
    sheet_headers: list[str],
    clean_uid: str,
    clean_uname: str,
) -> list[int]:
    """users 시트 전체 값에서 user_id(우선) 또는 username(폴백)과 일치하는 1-based 행 번호들을 반환한다."""
    uid_col_pos = sheet_headers.index("user_id") if "user_id" in sheet_headers else -1
    uname_col_pos = sheet_headers.index("username") if "username" in sheet_headers else -1

    matched_row_indices: list[int] = []
    if clean_uid and uid_col_pos >= 0:
        for r_idx, raw_row in enumerate(all_values[1:], start=2):
            cell_uid = str(raw_row[uid_col_pos]).strip() if uid_col_pos < len(raw_row) else ""
            if cell_uid == clean_uid:
                matched_row_indices.append(r_idx)

    if not matched_row_indices and clean_uname and uname_col_pos >= 0:
        for r_idx, raw_row in enumerate(all_values[1:], start=2):
            cell_uname = str(raw_row[uname_col_pos]).strip().lower() if uname_col_pos < len(raw_row) else ""
            if cell_uname == clean_uname:
                matched_row_indices.append(r_idx)
    return matched_row_indices


# ---------------------------------------------------------------------------
# Google Sheets sessions 탭 기반 자동 로그인(30일 쿠키) · banned 차단 · 세션 관리
# ---------------------------------------------------------------------------


def is_user_banned(user_or_status: Any) -> bool:
    """사용자 객체 또는 status 값이 banned(대소문자 무시·공백 제거)인지 판별한다.

    status 컬럼이 없거나 비어 있으면 정상 유저(False)로 간주한다.
    """
    if user_or_status is None:
        return False
    if isinstance(user_or_status, dict):
        raw_status = user_or_status.get("status", "")
    elif isinstance(user_or_status, pd.Series):
        raw_status = user_or_status.get("status", "") if "status" in user_or_status.index else ""
    else:
        raw_status = user_or_status

    clean_status = str(raw_status or "").strip().lower()
    if not clean_status or clean_status in {"nan", "none"}:
        return False
    return clean_status == "banned"


def check_user_status_in_sheet(users_ws: Any, user_id: str) -> tuple[bool, dict[str, Any] | None]:
    """users 탭에서 user_id의 최신 계정 정보와 banned 차단 여부를 실시간 조회한다."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid or users_ws is None:
        return False, None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
    if users_df.empty:
        return False, None

    matched = users_df[users_df["user_id"].astype(str).str.strip() == clean_uid]
    if matched.empty:
        return False, None

    user_row = matched.iloc[0]
    user_session = _row_to_user_session(user_row)
    return is_user_banned(user_row), user_session


def hash_token(raw_token: str) -> str:
    """원본 세션 토큰 문자열을 SHA-256 16진수 해시 문자열로 변환한다."""
    return hashlib.sha256(str(raw_token).encode("utf-8")).hexdigest()


def _parse_session_iso_utc(raw_value: Any) -> datetime | None:
    """sessions 시트의 ISO 포맷 문자열(YYYY-MM-DDTHH:MM:SS 등)을 UTC naive datetime으로 파싱한다."""
    text = str(raw_value or "").strip()
    if not text or text.lower() in {"nan", "none"}:
        return None
    normalized = text.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            dt = datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _get_or_create_sessions_worksheet(
    sessions_ws: Any | None = None,
    spreadsheet: Any | None = None,
) -> Any:
    """sessions 워크시트를 반환하고, 탭이나 1행 헤더가 없으면 자동으로 생성·초기화한다."""
    expected_headers = list(WORKSHEET_SCHEMAS["sessions"])
    ws = sessions_ws

    if ws is None:
        if spreadsheet is None:
            spreadsheet, worksheets = _get_worksheets_with_reconnect()
            ws = worksheets.get("sessions")
        if ws is None and spreadsheet is not None:
            try:
                ws = spreadsheet.worksheet("sessions")
            except Exception:
                ws = spreadsheet.add_worksheet(
                    title="sessions",
                    rows=1000,
                    cols=len(expected_headers),
                )

    if ws is None:
        raise RuntimeError("sessions 워크시트를 초기화할 수 없습니다.")

    # 1행 헤더 누락 방어 처리
    try:
        first_row = [str(cell).strip() for cell in ws.row_values(1)]
        if not first_row or all(cell == "" for cell in first_row):
            ws.update(values=[expected_headers], range_name="A1")
        else:
            missing = [col for col in expected_headers if col not in first_row]
            if missing:
                updated_headers = first_row + missing
                if hasattr(ws, "col_count") and hasattr(ws, "add_cols"):
                    col_count = getattr(ws, "col_count", len(updated_headers))
                    if isinstance(col_count, int) and col_count < len(updated_headers):
                        ws.add_cols(len(updated_headers) - col_count)
                end_col = _col_index_to_letter(len(updated_headers))
                ws.update(values=[updated_headers], range_name=f"A1:{end_col}1")
    except Exception as exc:
        logger.warning("sessions 헤더 확인/초기화 중 경고: %s", exc)

    return ws


def create_session_in_sheet(
    user_id: str,
    days: int = AUTH_SESSION_DAYS,
    sessions_ws: Any | None = None,
) -> str:
    """랜덤 세션 토큰을 발급하고 SHA-256 해시만 sessions 탭에 저장한 뒤 원본 토큰을 반환한다."""
    clean_uid = str(user_id or "").strip()
    if not clean_uid:
        raise ValueError("user_id는 비어 있을 수 없습니다.")

    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_token(raw_token)

    now_utc = datetime.now(timezone.utc)
    created_at = now_utc.strftime("%Y-%m-%dT%H:%M:%S")
    expires_at = (now_utc + timedelta(days=int(days))).strftime("%Y-%m-%dT%H:%M:%S")

    ws = _get_or_create_sessions_worksheet(sessions_ws=sessions_ws)
    sheet_headers = [str(h).strip() for h in ws.row_values(1)] or list(WORKSHEET_SCHEMAS["sessions"])
    row_map = {
        "token_hash": token_hash,
        "user_id": clean_uid,
        "expires_at": expires_at,
        "created_at": created_at,
    }
    new_row = [row_map.get(col, "") for col in sheet_headers]
    ws.append_row(new_row, value_input_option="RAW")
    return raw_token


def verify_session_from_sheet(
    raw_token: str,
    sessions_ws: Any | None = None,
) -> str | None:
    """원본 토큰을 SHA-256 해싱해 sessions 탭에서 조회하고 만료 전이면 user_id를 반환한다."""
    if not raw_token or not isinstance(raw_token, str):
        return None
    clean_token = raw_token.strip()
    if not clean_token:
        return None

    token_hash = hash_token(clean_token)
    ws = _get_or_create_sessions_worksheet(sessions_ws=sessions_ws)
    sessions_df = read_worksheet_df(ws, WORKSHEET_SCHEMAS["sessions"], use_cache=False)
    if sessions_df.empty:
        return None

    matched = sessions_df[sessions_df["token_hash"].astype(str).str.strip() == token_hash]
    if matched.empty:
        return None

    row = matched.iloc[-1]
    expires_dt = _parse_session_iso_utc(row.get("expires_at"))
    now_utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)
    if expires_dt is None or expires_dt <= now_utc_naive:
        return None

    uid = str(row.get("user_id", "")).strip()
    return uid if uid and uid.lower() not in {"nan", "none"} else None


def delete_session_from_sheet(
    raw_token: str,
    sessions_ws: Any | None = None,
) -> int:
    """원본 토큰의 해시값에 해당하는 행을 sessions 탭에서 찾아 삭제하고 삭제 건수를 반환한다."""
    if not raw_token or not isinstance(raw_token, str):
        return 0
    clean_token = raw_token.strip()
    if not clean_token:
        return 0

    token_hash = hash_token(clean_token)
    ws = _get_or_create_sessions_worksheet(sessions_ws=sessions_ws)
    matched_rows = _find_all_row_indices_by_value(ws, "token_hash", token_hash)
    if not matched_rows:
        return 0
    return _delete_worksheet_rows_safely(ws, matched_rows)


def get_active_session_counts(ws_sessions: Any) -> dict[str, int]:
    """sessions 탭을 1회만 조회해 user_id별 활성 세션 개수를 딕셔너리로 집계해 반환한다."""
    if ws_sessions is None:
        return {}

    values = ws_sessions.get_all_values()
    if not values or len(values) <= 1:
        return {}

    headers = [str(h).strip() for h in values[0]]
    if "user_id" not in headers:
        return {}

    uid_col = headers.index("user_id")
    exp_col = headers.index("expires_at") if "expires_at" in headers else -1
    now_utc_naive = datetime.now(timezone.utc).replace(tzinfo=None)

    counts: dict[str, int] = {}
    for row in values[1:]:
        uid = str(row[uid_col]).strip() if uid_col < len(row) else ""
        if not uid or uid.lower() in {"nan", "none"}:
            continue

        # expires_at 값이 존재하고 파싱 가능한 경우 만료된 세션은 활성 개수에서 제외
        if exp_col >= 0 and exp_col < len(row):
            raw_exp = str(row[exp_col]).strip()
            if raw_exp:
                exp_dt = _parse_session_iso_utc(raw_exp)
                if exp_dt is not None and exp_dt <= now_utc_naive:
                    continue

        counts[uid] = counts.get(uid, 0) + 1

    return counts


def revoke_all_sessions_for_user(ws_sessions: Any, target_user_id: str) -> int:
    """sessions 탭에서 target_user_id와 일치하는 모든 행을 아래에서 위 역순으로 삭제한다."""
    clean_uid = str(target_user_id or "").strip()
    if ws_sessions is None or not clean_uid:
        return 0

    values = ws_sessions.get_all_values()
    if not values or len(values) <= 1:
        return 0

    headers = [str(h).strip() for h in values[0]]
    if "user_id" not in headers:
        return 0

    uid_col = headers.index("user_id")
    matched_rows: list[int] = []
    for row_idx, row in enumerate(values[1:], start=2):
        cell_uid = str(row[uid_col]).strip() if uid_col < len(row) else ""
        if cell_uid == clean_uid:
            matched_rows.append(row_idx)

    if not matched_rows:
        return 0

    # 행 번호 밀림 방지를 위해 반드시 큰 행 번호(아래)부터 역순으로 delete_rows 실행
    for row_idx in sorted(matched_rows, reverse=True):
        ws_sessions.delete_rows(row_idx)

    return len(matched_rows)


def _init_cookie_manager() -> Any | None:
    """앱 상단에서 extra_streamlit_components.CookieManager를 1회 초기화한다."""
    if stx is None:
        return None
    try:
        return stx.CookieManager(key="auth_cookie_manager")
    except TypeError:
        return stx.CookieManager()


def _get_auth_cookie(cookie_manager: Any | None) -> str | None:
    """브라우저 쿠키에서 auth_token 값을 안전하게 읽어온다."""
    if cookie_manager is None:
        return None
    try:
        all_cookies = cookie_manager.get_all()
        if isinstance(all_cookies, dict):
            raw_val = all_cookies.get(AUTH_COOKIE_NAME)
            if isinstance(raw_val, str) and raw_val.strip():
                return raw_val.strip()
        raw_single = cookie_manager.get(AUTH_COOKIE_NAME)
        if isinstance(raw_single, str) and raw_single.strip():
            return raw_single.strip()
    except Exception as exc:
        logger.warning("쿠키 조회 중 예외 발생: %s", exc)
    return None


def _set_auth_cookie(
    cookie_manager: Any | None,
    raw_token: str,
    days: int = AUTH_SESSION_DAYS,
) -> bool:
    """브라우저 쿠키에 auth_token을 유효기간(기본 30일)과 함께 저장한다."""
    if cookie_manager is None or not raw_token:
        return False
    try:
        expires_at = datetime.now() + timedelta(days=int(days))
        set_params = inspect.signature(cookie_manager.set).parameters
        kwargs: dict[str, Any] = {
            "expires_at": expires_at,
            "key": "set_auth_token_cookie",
        }
        if "same_site" in set_params:
            kwargs["same_site"] = "lax"
        cookie_manager.set(AUTH_COOKIE_NAME, str(raw_token), **kwargs)
        return True
    except Exception as exc:
        logger.warning("쿠키 저장 중 예외 발생: %s", exc)
        return False


def _delete_auth_cookie(cookie_manager: Any | None) -> bool:
    """브라우저 쿠키에서 auth_token을 삭제한다."""
    if cookie_manager is None:
        return False
    try:
        del_params = inspect.signature(cookie_manager.delete).parameters
        if "key" in del_params:
            cookie_manager.delete(AUTH_COOKIE_NAME, key="delete_auth_token_cookie")
        else:
            cookie_manager.delete(AUTH_COOKIE_NAME)
        return True
    except Exception as exc:
        logger.warning("쿠키 삭제 중 예외 발생: %s", exc)
        return False


def _set_logged_in_session(user: dict[str, Any], raw_token: str | None = None) -> None:
    """st.session_state의 user와 logged_in_user를 일관되게 동기화한다."""
    st.session_state["user"] = user
    st.session_state["logged_in_user"] = user
    if raw_token:
        st.session_state["current_auth_token"] = raw_token


def _clear_logged_in_session(*, reset_auto_login: bool = True) -> None:
    """로그인 및 뷰 파생 세션 상태를 깨끗하게 초기화한다."""
    for pop_key in (
        "user",
        "logged_in_user",
        "current_auth_token",
        "active_app_view",
        "bike_weight_kg",
        "csv_panel_open",
        "sim_target_weight",
        "sim_target_ftp",
        "zones_goal_weight",
        "zones_goal_wpk",
        "cached_weak_domains",
        "dashboard_refreshed_at",
        "home_unit_mode",
        "home_workout_env",
    ):
        st.session_state.pop(pop_key, None)
    if reset_auto_login:
        st.session_state.pop("auto_login_checked", None)


def _columns_centered(spec: Any) -> list[Any]:
    """현재 설치된 Streamlit 버전이 vertical_alignment를 지원할 때만 적용해 컬럼을 생성한다."""
    if "vertical_alignment" in inspect.signature(st.columns).parameters:
        return st.columns(spec, vertical_alignment="center")
    return st.columns(spec)


def _attempt_auto_login(
    worksheets: dict[str, Any],
    cookie_manager: Any | None,
    *,
    skip_because_deleted: bool = False,
) -> None:
    """쿠키의 auth_token을 기반으로 세션당 1회 자동 로그인 및 banned 차단 검사를 수행한다."""
    if skip_because_deleted:
        return

    # 이미 로그인된 세션이면 user / logged_in_user만 동기화하고 종료
    existing_user = st.session_state.get("logged_in_user") or st.session_state.get("user")
    if existing_user:
        _set_logged_in_session(existing_user)
        return

    # Google Sheets API 과다 호출 방지: 세션당 1회만 검사
    if st.session_state.get("auto_login_checked", False):
        return

    # 모바일 첫 렌더링 시 쿠키가 아직 도착하지 않았으면(None) API를 호출하지 않고 다음 리렌더를 대기
    raw_token = _get_auth_cookie(cookie_manager)
    if not raw_token:
        return

    # 실제 토큰이 감지되어 시트 검증을 수행할 때 1회 플래그를 확정
    st.session_state["auto_login_checked"] = True
    sessions_ws = _get_or_create_sessions_worksheet(worksheets.get("sessions"))

    try:
        verified_user_id = verify_session_from_sheet(raw_token, sessions_ws=sessions_ws)
    except Exception as exc:
        logger.warning("자동 로그인 세션 검증 실패: %s", exc)
        return

    if not verified_user_id:
        # 시트에 없거나 만료된 토큰 쿠키는 정리
        _delete_auth_cookie(cookie_manager)
        return

    # 자동 로그인 검증 직후 users 탭에서 banned 여부 확인
    try:
        banned, user_info = check_user_status_in_sheet(worksheets["users"], verified_user_id)
    except Exception as exc:
        logger.warning("자동 로그인 계정 상태 조회 실패: %s", exc)
        return

    if banned:
        try:
            delete_session_from_sheet(raw_token, sessions_ws=sessions_ws)
        except Exception as exc:
            logger.warning("차단 유저 세션 삭제 실패: %s", exc)
        _delete_auth_cookie(cookie_manager)
        _clear_logged_in_session(reset_auto_login=False)
        st.session_state["auto_login_checked"] = True
        st.session_state["auth_blocked_error"] = BANNED_ACCOUNT_MESSAGE
        return

    if user_info is None:
        # 존재하지 않거나 강퇴된 계정이면 세션/쿠키 정리
        try:
            delete_session_from_sheet(raw_token, sessions_ws=sessions_ws)
        except Exception:
            pass
        _delete_auth_cookie(cookie_manager)
        _clear_logged_in_session(reset_auto_login=False)
        st.session_state["auto_login_checked"] = True
        return

    st.session_state.pop("auth_blocked_error", None)
    _set_logged_in_session(user_info, raw_token=raw_token)


def update_user_profile(
    users_ws: Any,
    user_id: str,
    nickname: str,
    ftp_w: float,
    weight_kg: float,
    target_weight_kg: float | None = None,
    bike_weight_kg: float | None = None,
    username: str | None = None,
    target_weight: float | None = None,
    target_ftp: float | None = None,
    preserve_existing_goals: bool = False,
) -> tuple[bool, str, dict[str, Any] | None]:
    """로그인 본인(user_id)의 닉네임·현재 FTP·현재 체중·자전거 무게(및 선택적 목표값)를 Google Sheets에 저장한다."""
    clean_nickname = str(nickname or "").strip()
    actual_bike_weight = (
        float(bike_weight_kg) if bike_weight_kg and float(bike_weight_kg) > 0 else 7.4
    )
    explicit_tw = _safe_optional_positive_float(target_weight)
    explicit_tf = _safe_optional_positive_float(target_ftp)
    explicit_legacy_tw = _safe_optional_positive_float(target_weight_kg)

    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0 or actual_bike_weight <= 0:
        return False, "FTP(W), 체중(kg), 자전거 무게(kg)는 모두 0보다 큰 값이어야 합니다.", None
    if target_weight_kg is not None and float(target_weight_kg) <= 0:
        return False, "목표 체중(kg)은 0보다 큰 값이어야 합니다.", None

    clean_uid = str(user_id or "").strip()
    clean_uname = str(username or "").strip().lower()

    try:
        all_values = users_ws.get_all_values()
        if not all_values or len(all_values) <= 1:
            return False, "회원 DB(users 시트)에서 사용자 행을 찾을 수 없습니다.", None

        required_profile_cols = [
            "nickname",
            "ftp_w",
            "weight_kg",
            "target_weight_kg",
            "bike_weight_kg",
            "target_weight",
            "target_ftp",
            "goal_start_weight",
            "goal_start_ftp",
        ]
        sheet_headers = _ensure_user_sheet_columns(
            users_ws,
            [str(h).strip() for h in all_values[0]],
            required_profile_cols,
        )

        matched_row_indices = _find_matching_user_rows(all_values, sheet_headers, clean_uid, clean_uname)
        if not matched_row_indices:
            return False, "회원 정보를 시트에서 찾을 수 없습니다. 다시 로그인한 뒤 시도해 주세요.", None

        rounded_ftp = round(float(ftp_w), 1)
        rounded_weight = round(float(weight_kg), 1)
        rounded_bike_weight = round(float(actual_bike_weight), 1)
        end_col = _col_index_to_letter(len(sheet_headers))

        for r_idx in matched_row_indices:
            existing_row = list(all_values[r_idx - 1])
            if len(existing_row) < len(sheet_headers):
                existing_row = existing_row + [""] * (len(sheet_headers) - len(existing_row))
            row_dict = {col: existing_row[i] for i, col in enumerate(sheet_headers) if col}
            prev_row_weight = _safe_optional_positive_float(row_dict.get("weight_kg")) or rounded_weight
            prev_row_ftp = _safe_optional_positive_float(row_dict.get("ftp_w")) or rounded_ftp
            prev_tw = _safe_optional_positive_float(row_dict.get("target_weight"))
            prev_tf = _safe_optional_positive_float(row_dict.get("target_ftp"))

            if clean_uid:
                row_dict["user_id"] = clean_uid
            row_dict["nickname"] = clean_nickname
            row_dict["ftp_w"] = rounded_ftp
            row_dict["weight_kg"] = rounded_weight
            row_dict["bike_weight_kg"] = rounded_bike_weight

            if explicit_tw is not None:
                rtw = round(explicit_tw, 1)
                if prev_tw is None or abs(prev_tw - rtw) > 0.04 or not _safe_optional_positive_float(row_dict.get("goal_start_weight")):
                    row_dict["goal_start_weight"] = round(prev_row_weight, 1)
                row_dict["target_weight"] = rtw
                row_dict["target_weight_kg"] = rtw
            elif not preserve_existing_goals and explicit_legacy_tw is not None:
                row_dict["target_weight_kg"] = round(explicit_legacy_tw, 1)
            elif prev_tw is not None:
                row_dict["target_weight_kg"] = round(prev_tw, 1)
            elif not _safe_optional_positive_float(row_dict.get("target_weight_kg")):
                row_dict["target_weight_kg"] = rounded_weight

            if explicit_tf is not None:
                rtf = round(explicit_tf, 1)
                if prev_tf is None or abs(prev_tf - rtf) > 0.09 or not _safe_optional_positive_float(row_dict.get("goal_start_ftp")):
                    row_dict["goal_start_ftp"] = round(prev_row_ftp, 1)
                row_dict["target_ftp"] = rtf

            if not str(row_dict.get("role", "")).strip():
                row_dict["role"] = "member"
            if "status" in sheet_headers and not str(row_dict.get("status", "")).strip():
                row_dict["status"] = "active"

            updated_row = [row_dict.get(col, "") for col in sheet_headers]
            _safe_update_worksheet_range(
                users_ws,
                values=[updated_row],
                range_name=f"A{r_idx}:{end_col}{r_idx}",
                required_cols=len(sheet_headers),
            )

        st.cache_data.clear()
        clear_sheets_cache()

        fresh_users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
        verified_user = _sync_session_user_from_df(fresh_users_df, clean_uid)
        if verified_user is None and clean_uname and not fresh_users_df.empty:
            uname_match = fresh_users_df[
                fresh_users_df["username"].astype(str).str.strip().str.lower() == clean_uname
            ]
            if not uname_match.empty:
                verified_user = _row_to_user_session(uname_match.iloc[0])

        if verified_user is None:
            return False, "프로필 저장 후 DB 재조회 검증에 실패했습니다. 시트 권한을 확인해 주세요.", None

        if (
            abs(float(verified_user["ftp_w"]) - rounded_ftp) > 0.11
            or abs(float(verified_user["weight_kg"]) - rounded_weight) > 0.11
            or abs(float(verified_user["bike_weight_kg"]) - rounded_bike_weight) > 0.11
            or str(verified_user["nickname"]).strip() != clean_nickname
        ):
            return False, "Google Sheets에 변경된 프로필 값이 정상 반영되지 않았습니다.", None

        return True, "프로필이 업데이트되었습니다.", verified_user
    except Exception as exc:
        logger.exception("Failed to update user profile in Google Sheets | user_id=%s", clean_uid)
        friendly_err = _format_friendly_operational_error(exc)
        return False, f"프로필 DB 저장 중 오류가 발생했습니다: {friendly_err}", None


def update_user_goals(
    users_ws: Any,
    user_id: str,
    target_weight: float,
    target_ftp: float,
    username: str | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """로그인 본인(user_id)의 목표 체중(target_weight)과 목표 FTP(target_ftp)를 Google Sheets에 영구 저장한다."""
    parsed_tw = _safe_optional_positive_float(target_weight)
    parsed_tf = _safe_optional_positive_float(target_ftp)
    if parsed_tw is None or parsed_tf is None:
        return False, "목표 체중(kg)과 목표 FTP(W)는 모두 0보다 큰 값이어야 합니다.", None

    rounded_tw = round(float(parsed_tw), 1)
    rounded_tf = round(float(parsed_tf), 1)
    clean_uid = str(user_id or "").strip()
    clean_uname = str(username or "").strip().lower()

    try:
        all_values = users_ws.get_all_values()
        if not all_values or len(all_values) <= 1:
            return False, "회원 DB(users 시트)에서 사용자 행을 찾을 수 없습니다.", None

        required_goal_cols = [
            "target_weight",
            "target_ftp",
            "target_weight_kg",
            "goal_start_weight",
            "goal_start_ftp",
        ]
        sheet_headers = _ensure_user_sheet_columns(
            users_ws,
            [str(h).strip() for h in all_values[0]],
            required_goal_cols,
        )

        matched_row_indices = _find_matching_user_rows(all_values, sheet_headers, clean_uid, clean_uname)
        if not matched_row_indices:
            return False, "회원 정보를 시트에서 찾을 수 없습니다. 다시 로그인한 뒤 시도해 주세요.", None

        end_col = _col_index_to_letter(len(sheet_headers))
        for r_idx in matched_row_indices:
            existing_row = list(all_values[r_idx - 1])
            if len(existing_row) < len(sheet_headers):
                existing_row = existing_row + [""] * (len(sheet_headers) - len(existing_row))
            row_dict = {col: existing_row[i] for i, col in enumerate(sheet_headers) if col}

            cur_weight = _safe_optional_positive_float(row_dict.get("weight_kg")) or 70.0
            cur_ftp = _safe_optional_positive_float(row_dict.get("ftp_w")) or 200.0
            prev_tw = _safe_optional_positive_float(row_dict.get("target_weight"))
            prev_tf = _safe_optional_positive_float(row_dict.get("target_ftp"))
            prev_start_w = _safe_optional_positive_float(row_dict.get("goal_start_weight"))
            prev_start_f = _safe_optional_positive_float(row_dict.get("goal_start_ftp"))

            # 목표값이 새로 설정되거나 변경된 경우 현재 체중·FTP를 진행률 기준점(시작값)으로 기록
            if prev_tw is None or abs(prev_tw - rounded_tw) > 0.04 or prev_start_w is None:
                row_dict["goal_start_weight"] = round(cur_weight, 1)
            if prev_tf is None or abs(prev_tf - rounded_tf) > 0.09 or prev_start_f is None:
                row_dict["goal_start_ftp"] = round(cur_ftp, 1)

            row_dict["target_weight"] = rounded_tw
            row_dict["target_ftp"] = rounded_tf
            row_dict["target_weight_kg"] = rounded_tw

            updated_row = [row_dict.get(col, "") for col in sheet_headers]
            _safe_update_worksheet_range(
                users_ws,
                values=[updated_row],
                range_name=f"A{r_idx}:{end_col}{r_idx}",
                required_cols=len(sheet_headers),
            )

        st.cache_data.clear()
        clear_sheets_cache()

        fresh_users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
        verified_user = _sync_session_user_from_df(fresh_users_df, clean_uid)
        if verified_user is None and clean_uname and not fresh_users_df.empty:
            uname_match = fresh_users_df[
                fresh_users_df["username"].astype(str).str.strip().str.lower() == clean_uname
            ]
            if not uname_match.empty:
                verified_user = _row_to_user_session(uname_match.iloc[0])

        if verified_user is None:
            return False, "목표 저장 후 DB 재조회 검증에 실패했습니다. 시트 권한을 확인해 주세요.", None

        if (
            verified_user.get("target_weight") is None
            or verified_user.get("target_ftp") is None
            or abs(float(verified_user["target_weight"]) - rounded_tw) > 0.11
            or abs(float(verified_user["target_ftp"]) - rounded_tf) > 0.11
        ):
            return False, "Google Sheets에 목표 체중·목표 FTP가 정상 반영되지 않았습니다.", None

        target_wpk = rounded_tf / rounded_tw
        return (
            True,
            f"목표가 저장되었습니다. (목표 체중 {rounded_tw:.1f}kg · 목표 FTP {rounded_tf:.0f}W · {target_wpk:.2f} W/kg)",
            verified_user,
        )
    except Exception as exc:
        logger.exception("Failed to update user goals in Google Sheets | user_id=%s", clean_uid)
        friendly_err = _format_friendly_operational_error(exc)
        return False, f"목표 DB 저장 중 오류가 발생했습니다: {friendly_err}", None


# ---------------------------------------------------------------------------
# 관리자 권한 판별 및 회원 관리 (권한 변경 / 비밀번호 초기화 / 강퇴)
# ---------------------------------------------------------------------------

VALID_USER_ROLES = {"admin", "member"}

ACCOUNT_STATUS_LABELS: dict[str, str] = {
    "active": "정상",
    "approved": "정상",
    "normal": "정상",
    "pending": "승인 대기",
    "suspended": "정지",
    "inactive": "비활성",
    "banned": "차단",
    "deleted": "삭제됨",
}


def _format_account_status_label(raw_status: Any) -> str:
    """계정 상태 원문 값을 한글 표시 라벨로 변환한다."""
    code = str(raw_status or "").strip().lower()
    if not code or code in {"nan", "none"}:
        return "정상"
    return ACCOUNT_STATUS_LABELS.get(code, str(raw_status).strip())


def _is_non_empty_token(val: Any) -> bool:
    """토큰 셀 값이 공백·결측치(None/nan)가 아닌 유효 문자열인지 판별한다."""
    if val is None:
        return False
    text = str(val).strip()
    return bool(text) and text.lower() not in {"nan", "none", "null"}


def build_strava_linked_user_ids(tokens_df: pd.DataFrame) -> set[str]:
    """tokens 시트에서 refresh_token 또는 access_token이 비어 있지 않은 user_id 집합을 반환한다."""
    if tokens_df is None or tokens_df.empty:
        return set()
    linked_ids: set[str] = set()
    for _, row in tokens_df.iterrows():
        uid = str(row.get("user_id", "")).strip()
        if not uid or uid.lower() in {"nan", "none"}:
            continue
        has_refresh = _is_non_empty_token(row.get("refresh_token"))
        has_access = _is_non_empty_token(row.get("access_token"))
        if has_refresh or has_access:
            linked_ids.add(uid)
    return linked_ids


@st.cache_data(ttl=60, show_spinner=False)
def load_admin_members_with_strava_cached(
    _users_ws: Any,
    _tokens_ws: Any,
    admin_usernames_key: tuple[str, ...] = (),
) -> pd.DataFrame:
    """users 탭과 tokens 탭을 조회해 user_id 기준으로 Strava 연동 여부를 매칭한 DataFrame을 캐싱 반환한다.

    - 비밀번호 해시(password_hash) 및 토큰 원문은 절대 반환하지 않는다.
    - tokens 탭에 user_id가 존재하고 refresh_token 또는 access_token이 비어 있지 않으면 '연동됨',
      없으면 '미연동'으로 매칭한다.
    """
    users_df = read_worksheet_df(_users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
    tokens_df = read_worksheet_df(_tokens_ws, WORKSHEET_SCHEMAS["tokens"], use_cache=False)
    linked_user_ids = build_strava_linked_user_ids(tokens_df)

    if users_df.empty:
        return pd.DataFrame(
            columns=[
                "user_id",
                "username",
                "nickname",
                "strava_linked",
                "strava_status",
                "ftp_w",
                "weight_kg",
                "role_effective",
                "role_label",
                "status_code",
                "status_label",
                "created_at_kst",
            ]
        )

    configured_admins = {u.strip().lower() for u in admin_usernames_key if str(u).strip()}
    records: list[dict[str, Any]] = []
    for _, row in users_df.iterrows():
        sess = _row_to_user_session(row)
        uid = sess["user_id"]
        uname = sess["username"]
        effective_admin = (sess["role"].lower() == "admin") or (uname.lower() in configured_admins)
        is_linked = uid in linked_user_ids
        status_code = str(sess.get("status", "active")).strip().lower() or "active"
        records.append(
            {
                "user_id": uid,
                "username": uname,
                "nickname": sess["nickname"],
                "strava_linked": is_linked,
                "strava_status": "연동됨" if is_linked else "미연동",
                "ftp_w": int(round(float(sess["ftp_w"]))),
                "weight_kg": round(float(sess["weight_kg"]), 1),
                "role_effective": "admin" if effective_admin else "member",
                "role_label": "관리자" if effective_admin else "일반 회원",
                "status_code": status_code,
                "status_label": _format_account_status_label(status_code),
                "created_at_kst": _format_kst_datetime(sess["created_at"]),
            }
        )
    return pd.DataFrame(records)


def clear_sheets_cache() -> None:
    """시트 단기 읽기 캐시와 관리자 회원 매칭 캐시를 모두 즉시 초기화한다."""
    for cached_fn in (_read_worksheet_df_cached, load_admin_members_with_strava_cached):
        try:
            cached_fn.clear()
        except Exception:
            pass


def clear_admin_members_cache() -> None:
    """관리자 회원 목록 및 시트 단기 읽기 캐시를 즉시 초기화한다."""
    clear_sheets_cache()


def get_configured_admin_usernames() -> set[str]:
    """Streamlit Secrets `[admin] usernames`에 지정된 관리자 아이디 집합을 반환한다."""
    try:
        admin_sec = st.secrets.get("admin", None)
    except Exception:
        return set()
    if not admin_sec:
        return set()

    raw_usernames = admin_sec.get("usernames", []) if hasattr(admin_sec, "get") else []
    if isinstance(raw_usernames, str):
        items = [part.strip().lower() for part in raw_usernames.split(",")]
    elif isinstance(raw_usernames, (list, tuple, set)):
        items = [str(part).strip().lower() for part in raw_usernames]
    else:
        items = []
    return {item for item in items if item}


def is_admin_user(user: dict[str, Any] | None) -> bool:
    """사용자 세션 딕셔너리가 관리자 권한(role=='admin' 또는 Secrets 등록)을 갖는지 판별한다."""
    if not user or not isinstance(user, dict):
        return False
    role_val = str(user.get("role", "member")).strip().lower()
    if role_val == "admin":
        return True
    username_val = str(user.get("username", "")).strip().lower()
    return bool(username_val and username_val in get_configured_admin_usernames())


def _sync_session_user_from_df(users_df: pd.DataFrame, user_id: str) -> dict[str, Any] | None:
    """최신 users 시트 DataFrame에서 현재 로그인 회원 정보를 재조회한다(강퇴/삭제 시 None)."""
    uid = str(user_id or "").strip()
    if not uid or users_df.empty:
        return None
    matched = users_df[users_df["user_id"].astype(str).str.strip() == uid]
    if matched.empty:
        return None
    return _row_to_user_session(matched.iloc[0])


def _count_total_admins(users_df: pd.DataFrame) -> int:
    """시트와 Secrets 설정을 종합해 현재 유효한 관리자 수를 반환한다."""
    if users_df.empty:
        return 0
    configured_admins = get_configured_admin_usernames()
    roles = users_df["role"].astype(str).str.strip().str.lower()
    usernames = users_df["username"].astype(str).str.strip().str.lower()
    return int(((roles == "admin") | usernames.isin(configured_admins)).sum())


def _verify_actor_is_admin(users_ws: Any, actor_user_id: str) -> tuple[bool, str, pd.DataFrame]:
    """실행자(actor_user_id)가 실제 users 시트 기준 유효한 관리자인지 재검증한다."""
    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"], use_cache=False)
    actor_session = _sync_session_user_from_df(users_df, actor_user_id)
    if not actor_session:
        return False, "실행자 계정을 확인할 수 없습니다. 다시 로그인해 주세요.", users_df
    if not is_admin_user(actor_session):
        return False, "관리자 권한이 없는 계정입니다.", users_df
    return True, "", users_df


def _format_kst_datetime(raw_iso: Any) -> str:
    """ISO 8601 가입일시 문자열을 KST(UTC+9) 보기 형식(YYYY-MM-DD HH:MM)으로 변환한다."""
    text = str(raw_iso or "").strip()
    if not text:
        return "-"
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        kst_dt = dt.astimezone(timezone(timedelta(hours=9)))
        return kst_dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        return text[:16].replace("T", " ")


def admin_update_user_role(
    users_ws: Any,
    actor_user_id: str,
    target_user_id: str,
    new_role: str,
) -> tuple[bool, str]:
    """관리자가 특정 회원의 권한(admin/member)을 변경한다."""
    clean_role = str(new_role or "").strip().lower()
    if clean_role not in VALID_USER_ROLES:
        return False, "유효하지 않은 권한 값입니다. (`admin` 또는 `member`만 가능)"

    ok, err_msg, users_df = _verify_actor_is_admin(users_ws, actor_user_id)
    if not ok:
        return False, err_msg

    actor_uid = str(actor_user_id).strip()
    target_uid = str(target_user_id).strip()
    target_session = _sync_session_user_from_df(users_df, target_uid)
    if not target_session:
        return False, "대상 회원을 찾을 수 없습니다."

    if actor_uid == target_uid and clean_role != "admin":
        return False, "본인 계정의 관리자 권한은 직접 해제할 수 없습니다."

    current_is_admin = is_admin_user(target_session)
    if current_is_admin and clean_role != "admin" and _count_total_admins(users_df) <= 1:
        return False, "최소 1명의 관리자가 필요하므로 마지막 관리자의 권한은 해제할 수 없습니다."

    row_idx = _find_row_index_by_value(users_ws, "user_id", target_uid)
    if row_idx is None:
        return False, "대상 회원의 시트 행을 찾을 수 없습니다."

    sheet_headers = [str(h).strip() for h in users_ws.row_values(1)] or list(WORKSHEET_SCHEMAS["users"])
    current_row = users_ws.row_values(row_idx)
    if len(current_row) < len(sheet_headers):
        current_row = current_row + [""] * (len(sheet_headers) - len(current_row))

    row_dict = {col: current_row[idx] for idx, col in enumerate(sheet_headers)}
    row_dict["role"] = clean_role
    updated_row = [row_dict.get(col, "") for col in sheet_headers]
    end_col = _col_index_to_letter(len(sheet_headers))
    users_ws.update(values=[updated_row], range_name=f"A{row_idx}:{end_col}{row_idx}")
    clear_admin_members_cache()

    role_label = "관리자(admin)" if clean_role == "admin" else "일반 회원(member)"
    note = ""
    if clean_role == "member" and target_session["username"].lower() in get_configured_admin_usernames():
        note = " (단, Secrets `[admin] usernames`에 등록된 아이디는 관리자 권한이 유지됩니다.)"
    return True, f"`{target_session['username']}` ({target_session['nickname']}) 회원의 권한을 **{role_label}**로 변경했습니다.{note}"


def admin_reset_user_password(
    users_ws: Any,
    actor_user_id: str,
    target_user_id: str,
    new_password: str,
) -> tuple[bool, str]:
    """관리자가 비밀번호를 분실한 회원의 비밀번호를 안전한 임시 비밀번호로 재설정한다."""
    if not isinstance(new_password, str) or len(new_password) < 8:
        return False, "새 임시 비밀번호는 8자 이상이어야 합니다."

    ok, err_msg, users_df = _verify_actor_is_admin(users_ws, actor_user_id)
    if not ok:
        return False, err_msg

    target_uid = str(target_user_id).strip()
    target_session = _sync_session_user_from_df(users_df, target_uid)
    if not target_session:
        return False, "대상 회원을 찾을 수 없습니다."

    row_idx = _find_row_index_by_value(users_ws, "user_id", target_uid)
    if row_idx is None:
        return False, "대상 회원의 시트 행을 찾을 수 없습니다."

    sheet_headers = [str(h).strip() for h in users_ws.row_values(1)] or list(WORKSHEET_SCHEMAS["users"])
    current_row = users_ws.row_values(row_idx)
    if len(current_row) < len(sheet_headers):
        current_row = current_row + [""] * (len(sheet_headers) - len(current_row))

    row_dict = {col: current_row[idx] for idx, col in enumerate(sheet_headers)}
    row_dict["password_hash"] = hash_password(new_password)
    updated_row = [row_dict.get(col, "") for col in sheet_headers]
    end_col = _col_index_to_letter(len(sheet_headers))
    users_ws.update(values=[updated_row], range_name=f"A{row_idx}:{end_col}{row_idx}")
    clear_admin_members_cache()

    return True, f"`{target_session['username']}` ({target_session['nickname']}) 회원의 비밀번호를 재설정했습니다."


def admin_expel_user(
    worksheets: dict[str, Any],
    actor_user_id: str,
    target_user_id: str,
) -> tuple[bool, str, dict[str, Any]]:
    """관리자가 대상 회원을 강퇴하고 계정·Strava 토큰·활동 기록을 영구 삭제한다."""
    empty_res = {
        "deleted_users": 0,
        "deleted_tokens": 0,
        "deleted_activities": 0,
        "deauthorized_remote": False,
    }
    users_ws = worksheets["users"]
    ok, err_msg, users_df = _verify_actor_is_admin(users_ws, actor_user_id)
    if not ok:
        return False, err_msg, empty_res

    actor_uid = str(actor_user_id).strip()
    target_uid = str(target_user_id).strip()
    if not target_uid:
        return False, "강퇴할 대상을 선택해 주세요.", empty_res
    if actor_uid == target_uid:
        return False, "본인 계정은 강퇴할 수 없습니다.", empty_res

    target_session = _sync_session_user_from_df(users_df, target_uid)
    if not target_session:
        return False, "대상 회원을 찾을 수 없거나 이미 삭제되었습니다.", empty_res

    if is_admin_user(target_session) and _count_total_admins(users_df) <= 1:
        return False, "마지막 남은 관리자 계정은 강퇴할 수 없습니다.", empty_res

    # 1) 대상 회원의 Strava 원격 연동 해제 시도 및 토큰·활동 기록 영구 삭제
    strava_res = disconnect_strava_and_delete_user_data(
        tokens_ws=worksheets["tokens"],
        activities_ws=worksheets["activities"],
        user_id=target_uid,
    )

    # 2) users 시트에서 대상 회원 행 삭제 및 sessions 탭 활성 세션 일괄 정리
    user_rows = _find_all_row_indices_by_value(users_ws, "user_id", target_uid)
    deleted_users = _delete_worksheet_rows_safely(users_ws, user_rows)
    try:
        sessions_ws = worksheets.get("sessions")
        if sessions_ws is not None:
            revoke_all_sessions_for_user(sessions_ws, target_uid)
    except Exception as exc:
        logger.warning("강퇴 회원의 sessions 정리 중 경고: %s", exc)
    clear_admin_members_cache()

    result = {
        "deleted_users": deleted_users,
        "deleted_tokens": strava_res["deleted_tokens"],
        "deleted_activities": strava_res["deleted_activities"],
        "deauthorized_remote": strava_res["deauthorized_remote"],
    }
    msg = (
        f"`{target_session['username']}` ({target_session['nickname']}) 회원을 강퇴 처리했습니다. "
        f"(계정 {deleted_users}건, 토큰 {result['deleted_tokens']}건, 활동 기록 {result['deleted_activities']}건 삭제)"
    )
    return True, msg, result


# ---------------------------------------------------------------------------
# Strava OAuth 연동, 토큰 Upsert/자동 갱신 및 활동 동기화
# ---------------------------------------------------------------------------


def normalize_redirect_uri(raw_redirect_uri: str, request_host: str | None = None) -> dict[str, Any]:
    """st.secrets['strava']['redirect_uri']를 Strava 규격에 맞게 정규화하고 진단 정보를 반환한다.

    - 앞뒤 공백·따옴표·내부 개행 제거
    - 프로토콜(http/https) 누락 시 localhost는 http://, 외부 도메인은 https:// 자동 보완
    - 루트/끝자리 슬래시('/') 및 불필요한 query/fragment 제거
    - 현재 접속 호스트(request_host)와 도메인 불일치 시 경고 생성
    """
    cleaned = str(raw_redirect_uri or "").strip().strip('"').strip("'")
    cleaned = re.sub(r"\s+", "", cleaned)
    warnings_list: list[str] = []

    if not cleaned:
        return {
            "redirect_uri": "",
            "callback_domain": "",
            "is_valid": False,
            "is_localhost": False,
            "host_mismatch": False,
            "warnings": ["st.secrets['strava']['redirect_uri'] 값이 비어 있습니다."],
        }

    if "://" not in cleaned:
        lower_head = cleaned.lower()
        inferred_scheme = (
            "http"
            if lower_head.startswith("localhost") or lower_head.startswith("127.0.0.1")
            else "https"
        )
        cleaned = f"{inferred_scheme}://{cleaned}"
        warnings_list.append(f"redirect_uri에 프로토콜이 누락되어 `{inferred_scheme}://`를 자동 보완했습니다.")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "https").lower()
    hostname = (parsed.hostname or "").lower()
    port = parsed.port

    if not hostname or scheme not in {"http", "https"}:
        return {
            "redirect_uri": cleaned,
            "callback_domain": "",
            "is_valid": False,
            "is_localhost": False,
            "host_mismatch": False,
            "warnings": ["유효한 redirect_uri 형식이 아닙니다. 예: https://your-app.streamlit.app"],
        }

    is_localhost = hostname in {"localhost", "127.0.0.1"}
    if not is_localhost and scheme != "https":
        warnings_list.append("배포 환경 redirect_uri는 `https://` 사용을 권장합니다.")

    # 표준 포트(http:80, https:443)는 생략하여 Strava 비교 오차 방지
    if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{hostname}:{port}"
    else:
        netloc = hostname

    # 끝자리 슬래시('/') 제거로 로컬/모바일/배포 환경 간 불일치 방지
    normalized_path = (parsed.path or "").rstrip("/")
    if parsed.path and parsed.path.endswith("/"):
        warnings_list.append("redirect_uri 끝자리 슬래시(`/`)를 자동으로 제거했습니다.")

    normalized_uri = urlunparse((scheme, netloc, normalized_path, "", "", ""))

    host_mismatch = False
    clean_req_host = str(request_host or "").strip().lower().split(":")[0]
    if clean_req_host and clean_req_host != hostname:
        host_mismatch = True
        warnings_list.append(
            f"현재 접속 도메인(`{clean_req_host}`)과 Secrets의 redirect_uri 도메인(`{hostname}`)이 다릅니다. "
            "Streamlit Cloud Secrets의 `[strava] redirect_uri`를 현재 앱 URL로 맞춰 주세요."
        )

    return {
        "redirect_uri": normalized_uri,
        "callback_domain": hostname,
        "is_valid": True,
        "is_localhost": is_localhost,
        "host_mismatch": host_mismatch,
        "warnings": warnings_list,
    }


def _get_current_request_host() -> str | None:
    """Streamlit 컨텍스트 헤더에서 현재 접속 중인 호스트명을 안전하게 조회한다."""
    try:
        ctx = getattr(st, "context", None)
        headers = getattr(ctx, "headers", None) if ctx is not None else None
        if headers:
            host = headers.get("host") or headers.get("Host") or headers.get("x-forwarded-host")
            if host:
                return str(host).split(",")[0].strip()
    except Exception:
        return None
    return None


def build_strava_auth_url(
    client_id: str,
    redirect_uri: str,
    user_id: str,
    client_secret: str,
) -> str:
    """현재 로그인 user_id가 포함된 Strava OAuth 인가 URL을 생성한다."""
    norm_info = normalize_redirect_uri(redirect_uri)
    safe_redirect_uri = norm_info["redirect_uri"] or str(redirect_uri).strip()
    state = create_oauth_state(user_id=user_id, client_secret=client_secret)
    params = {
        "client_id": str(client_id).strip(),
        "redirect_uri": safe_redirect_uri,
        "response_type": "code",
        "approval_prompt": "auto",
        "scope": "read,activity:read_all",
        "state": state,
    }
    return f"{STRAVA_AUTH_URL}?{urlencode(params)}"


def build_safe_oauth_debug_info(
    auth_url: str,
    redirect_info: dict[str, Any],
) -> dict[str, Any]:
    """비밀키·토큰·state 원문을 마스킹한 안전한 OAuth 검증용 정보를 생성한다."""
    parsed = urlparse(auth_url)
    safe_params: list[tuple[str, str]] = []
    for k, v in parse_qsl(parsed.query, keep_blank_values=True):
        if k.lower() in {"state", "client_secret", "code", "access_token", "refresh_token"}:
            safe_params.append((k, "***MASKED***"))
        else:
            safe_params.append((k, v))

    masked_auth_url = urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, "", urlencode(safe_params), "")
    )
    return {
        "redirect_uri": redirect_info.get("redirect_uri", ""),
        "callback_domain": redirect_info.get("callback_domain", ""),
        "masked_auth_url": masked_auth_url,
        "warnings": list(redirect_info.get("warnings", [])),
        "host_mismatch": bool(redirect_info.get("host_mismatch", False)),
    }


def exchange_strava_code(client_id: str, client_secret: str, code: str) -> dict[str, Any]:
    """Strava 인가 코드를 액세스/리프레시 토큰으로 교환한다."""
    response = requests.post(
        STRAVA_TOKEN_URL,
        data={
            "client_id": str(client_id).strip(),
            "client_secret": str(client_secret).strip(),
            "code": str(code).strip(),
            "grant_type": "authorization_code",
        },
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def refresh_strava_token(client_id: str, client_secret: str, refresh_token: str) -> dict[str, Any]:
    """refresh_token으로 만료 임박 Strava 액세스 토큰을 갱신한다."""
    response = requests.post(
        STRAVA_TOKEN_URL,
        data={
            "client_id": str(client_id).strip(),
            "client_secret": str(client_secret).strip(),
            "refresh_token": str(refresh_token).strip(),
            "grant_type": "refresh_token",
        },
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def get_user_token_record(tokens_ws: Any, user_id: str) -> dict[str, Any] | None:
    """tokens 시트에서 로그인 본인(user_id)의 토큰 레코드만 조회한다."""
    tokens_df = read_worksheet_df(tokens_ws, WORKSHEET_SCHEMAS["tokens"])
    if tokens_df.empty:
        return None
    matched = tokens_df[tokens_df["user_id"].astype(str).str.strip() == str(user_id).strip()]
    if matched.empty:
        return None
    row = matched.iloc[0]
    return {
        "user_id": str(row["user_id"]).strip(),
        "strava_athlete_id": str(row["strava_athlete_id"]).strip(),
        "access_token": str(row["access_token"]).strip(),
        "refresh_token": str(row["refresh_token"]).strip(),
        "expires_at": _safe_int(row["expires_at"], 0),
        "updated_at": str(row["updated_at"]).strip(),
    }


def upsert_user_token(
    tokens_ws: Any,
    user_id: str,
    strava_athlete_id: str | int,
    access_token: str,
    refresh_token: str,
    expires_at: int,
) -> dict[str, Any]:
    """tokens 시트에 user_id 기준으로 토큰 정보를 Upsert 저장한다."""
    updated_at = datetime.now(timezone.utc).isoformat()
    row_values = [
        str(user_id).strip(),
        str(strava_athlete_id).strip(),
        str(access_token).strip(),
        str(refresh_token).strip(),
        int(expires_at),
        updated_at,
    ]

    row_idx = _find_row_index_by_value(tokens_ws, "user_id", user_id)
    if row_idx is not None:
        end_col = _col_index_to_letter(len(WORKSHEET_SCHEMAS["tokens"]))
        tokens_ws.update(values=[row_values], range_name=f"A{row_idx}:{end_col}{row_idx}")
    else:
        tokens_ws.append_row(row_values, value_input_option="USER_ENTERED")
    clear_admin_members_cache()

    return {
        "user_id": str(user_id).strip(),
        "strava_athlete_id": str(strava_athlete_id).strip(),
        "access_token": str(access_token).strip(),
        "refresh_token": str(refresh_token).strip(),
        "expires_at": int(expires_at),
        "updated_at": updated_at,
    }


def get_valid_access_token(
    tokens_ws: Any,
    user_id: str,
    client_id: str,
    client_secret: str,
) -> dict[str, Any] | None:
    """유효한 액세스 토큰을 반환하며, 만료 5분 전(now + 300)이면 자동 갱신 후 저장한다."""
    token_record = get_user_token_record(tokens_ws, user_id)
    if token_record is None:
        return None

    now_ts = int(time.time())
    if token_record["expires_at"] <= now_ts + TOKEN_REFRESH_BUFFER_SECONDS:
        refreshed = refresh_strava_token(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=token_record["refresh_token"],
        )
        athlete_id = (
            refreshed.get("athlete", {}).get("id")
            or token_record["strava_athlete_id"]
        )
        return upsert_user_token(
            tokens_ws=tokens_ws,
            user_id=user_id,
            strava_athlete_id=athlete_id,
            access_token=refreshed["access_token"],
            refresh_token=refreshed["refresh_token"],
            expires_at=int(refreshed["expires_at"]),
        )

    return token_record


def _find_all_row_indices_by_value(worksheet: Any, column_name: str, target_value: str) -> list[int]:
    """특정 컬럼 값이 일치하는 모든 행의 1-based 행 번호 목록을 반환한다."""
    values = worksheet.get_all_values()
    if not values or len(values) <= 1:
        return []
    headers = [str(h).strip() for h in values[0]]
    if column_name not in headers:
        return []
    col_pos = headers.index(column_name)
    target = str(target_value).strip()
    matched_indices: list[int] = []
    for idx, row in enumerate(values[1:], start=2):
        cell_val = str(row[col_pos]).strip() if col_pos < len(row) else ""
        if cell_val == target:
            matched_indices.append(idx)
    return matched_indices


def _delete_worksheet_rows_safely(worksheet: Any, row_indices: list[int]) -> int:
    """연속된 행 번호 구간을 묶어 아래 행부터 역순으로 안전하게 삭제한다."""
    unique_sorted = sorted({idx for idx in row_indices if idx >= 2})
    if not unique_sorted:
        return 0

    ranges: list[tuple[int, int]] = []
    start = unique_sorted[0]
    end = unique_sorted[0]
    for idx in unique_sorted[1:]:
        if idx == end + 1:
            end = idx
        else:
            ranges.append((start, end))
            start = idx
            end = idx
    ranges.append((start, end))

    for r_start, r_end in reversed(ranges):
        if r_start == r_end:
            worksheet.delete_rows(r_start)
        else:
            worksheet.delete_rows(r_start, r_end)
    return len(unique_sorted)


def disconnect_strava_and_delete_user_data(
    tokens_ws: Any,
    activities_ws: Any,
    user_id: str,
) -> dict[str, Any]:
    """Strava 권한 해제를 시도하고, 로그인 본인(user_id)의 토큰 및 저장된 활동 기록만 삭제한다."""
    uid = str(user_id).strip()
    deauthorized_remote = False

    token_record = get_user_token_record(tokens_ws, uid)
    if token_record and token_record.get("access_token"):
        try:
            resp = requests.post(
                STRAVA_DEAUTHORIZE_URL,
                data={"access_token": token_record["access_token"]},
                timeout=15,
            )
            deauthorized_remote = resp.status_code in {200, 204}
        except requests.RequestException:
            # 원격 해제가 실패하더라도 로컬 저장소 데이터 삭제는 반드시 완료한다
            deauthorized_remote = False

    token_rows = _find_all_row_indices_by_value(tokens_ws, "user_id", uid)
    activity_rows = _find_all_row_indices_by_value(activities_ws, "user_id", uid)

    deleted_tokens = _delete_worksheet_rows_safely(tokens_ws, token_rows)
    deleted_activities = _delete_worksheet_rows_safely(activities_ws, activity_rows)
    clear_admin_members_cache()

    return {
        "deauthorized_remote": deauthorized_remote,
        "deleted_tokens": deleted_tokens,
        "deleted_activities": deleted_activities,
    }


def is_cycling_activity(sport_type: str, activity_type: str = "") -> bool:
    """Strava 활동이 Ride 또는 Cycling 계열인지 판별한다."""
    combined = f"{sport_type or ''} {activity_type or ''}".strip().lower()
    if "ride" in combined or "cycl" in combined:
        return True
    tokens = {token.strip() for token in combined.split() if token.strip()}
    return bool(tokens & CYCLING_EXTRA_TYPES)


def sync_strava_activities(
    tokens_ws: Any,
    activities_ws: Any,
    user_id: str,
    client_id: str,
    client_secret: str,
    max_pages: int = 5,
    per_page: int = 100,
    users_ws: Any | None = None,
    sync_athlete_profile: bool = False,
) -> dict[str, Any]:
    """Strava API에서 로그인 본인의 신규 라이딩 활동(및 선택적 선수 체중·FTP)을 동기화한다."""
    token_record = get_valid_access_token(
        tokens_ws=tokens_ws,
        user_id=user_id,
        client_id=client_id,
        client_secret=client_secret,
    )
    if token_record is None:
        raise RuntimeError("Strava 계정이 먼저 연동되어야 합니다.")

    existing_df = read_worksheet_df(activities_ws, WORKSHEET_SCHEMAS["activities"], use_cache=False)
    existing_keys: set[tuple[str, str]] = set()
    if not existing_df.empty:
        existing_keys = set(
            zip(
                existing_df["user_id"].astype(str).str.strip(),
                existing_df["activity_id"].astype(str).str.strip(),
            )
        )

    headers = {"Authorization": f"Bearer {token_record['access_token']}"}
    uid = str(user_id).strip()
    new_rows: list[list[Any]] = []
    fetched_count = 0
    skipped_duplicate = 0
    skipped_non_ride = 0
    profile_updated = False

    if sync_athlete_profile and users_ws is not None:
        try:
            athlete_resp = requests.get(STRAVA_ATHLETE_URL, headers=headers, timeout=15)
            if athlete_resp.ok:
                payload = athlete_resp.json()
                athlete_data = payload if isinstance(payload, dict) else {}
                strava_weight = _safe_optional_positive_float(athlete_data.get("weight"))
                strava_ftp = _safe_optional_positive_float(athlete_data.get("ftp"))
                if strava_weight is not None or strava_ftp is not None:
                    cur_user = get_user_by_id(users_ws, uid) or st.session_state.get("user") or {}
                    new_w = strava_weight if strava_weight is not None else float(cur_user.get("weight_kg") or 70.0)
                    new_f = strava_ftp if strava_ftp is not None else float(cur_user.get("ftp_w") or 200.0)
                    ok_prof, _, updated_u = update_user_profile(
                        users_ws=users_ws,
                        user_id=uid,
                        nickname=str(cur_user.get("nickname") or cur_user.get("username") or "라이더"),
                        ftp_w=new_f,
                        weight_kg=new_w,
                        bike_weight_kg=float(cur_user.get("bike_weight_kg") or 7.4),
                        username=str(cur_user.get("username") or ""),
                        preserve_existing_goals=True,
                    )
                    if ok_prof and updated_u:
                        st.session_state["user"] = updated_u
                        profile_updated = True
        except Exception:
            logger.debug("Optional Strava athlete profile sync skipped | user_id=%s", uid)

    for page in range(1, max_pages + 1):
        resp = requests.get(
            STRAVA_ACTIVITIES_URL,
            headers=headers,
            params={"page": page, "per_page": per_page},
            timeout=25,
        )
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break

        fetched_count += len(batch)
        for act in batch:
            sport_type = str(act.get("sport_type") or act.get("type") or "").strip()
            legacy_type = str(act.get("type") or "").strip()
            if not is_cycling_activity(sport_type, legacy_type):
                skipped_non_ride += 1
                continue

            act_id = str(act.get("id", "")).strip()
            if not act_id:
                continue

            pair_key = (uid, act_id)
            if pair_key in existing_keys:
                skipped_duplicate += 1
                continue

            existing_keys.add(pair_key)
            new_rows.append(
                [
                    uid,
                    act_id,
                    str(act.get("name") or "Untitled Ride").strip(),
                    sport_type or legacy_type or "Ride",
                    str(act.get("start_date_local") or "").strip(),
                    _safe_float(act.get("distance"), 0.0),
                    _safe_int(act.get("moving_time"), 0),
                    _safe_float(act.get("total_elevation_gain"), 0.0),
                    _safe_float(act.get("average_watts"), 0.0),
                    _safe_float(act.get("weighted_average_watts"), 0.0),
                    _safe_float(act.get("average_heartrate"), 0.0),
                    _safe_float(act.get("max_heartrate"), 0.0),
                ]
            )

        if len(batch) < per_page:
            break

    if new_rows:
        activities_ws.append_rows(new_rows, value_input_option="USER_ENTERED")
    clear_sheets_cache()

    return {
        "fetched": fetched_count,
        "added": len(new_rows),
        "skipped_duplicate": skipped_duplicate,
        "skipped_non_ride": skipped_non_ride,
        "profile_updated": profile_updated,
    }


# ---------------------------------------------------------------------------
# 순수 로컬 Python(pandas/numpy) 라이딩 분석 엔진
# (외부 AI/LLM API 전송 없음)
# ---------------------------------------------------------------------------


def _parse_local_datetime_series(series: pd.Series) -> pd.Series:
    """혼합 포맷·타임존·결측치가 섞인 start_date_local을 항상 datetime64 naive Series로 안전 파싱한다."""
    if hasattr(ae, "_parse_local_datetime"):
        return ae._parse_local_datetime(series)
    if series is None or len(series) == 0:
        idx = series.index if isinstance(series, pd.Series) else None
        return pd.Series(dtype="datetime64[ns]", index=idx)
    cleaned = series.astype(str).str.strip().str.replace(r"(?:Z|[+-]\d{2}:?\d{2})$", "", regex=True)
    try:
        parsed = pd.to_datetime(cleaned, errors="coerce", format="mixed")
    except TypeError:
        parsed = pd.to_datetime(cleaned, errors="coerce")
    if isinstance(parsed.dtype, pd.DatetimeTZDtype):
        parsed = parsed.dt.tz_localize(None)
    return parsed


def calculate_weight_goal_metrics(
    ftp_w: float,
    weight_kg: float,
    target_weight_kg: float | None = None,
) -> dict[str, float]:
    """현재 체중과 목표 체중 기준 FTP W/kg 및 1kg 감량 시 W/kg 상승폭을 계산한다."""
    safe_ftp = float(ftp_w) if ftp_w and float(ftp_w) > 0 else 0.0
    safe_weight = float(weight_kg) if weight_kg and float(weight_kg) > 0 else 0.0
    safe_target = (
        float(target_weight_kg)
        if target_weight_kg and float(target_weight_kg) > 0
        else safe_weight
    )

    current_wpk = safe_ftp / safe_weight if safe_weight > 0.0 else 0.0
    target_wpk = safe_ftp / safe_target if safe_target > 0.0 else 0.0
    minus_1kg_wpk = safe_ftp / (safe_weight - 1.0) if safe_weight > 1.0 else current_wpk
    gain_per_1kg_loss = minus_1kg_wpk - current_wpk if safe_weight > 1.0 else 0.0

    return {
        "current_weight_kg": round(safe_weight, 1),
        "target_weight_kg": round(safe_target, 1),
        "weight_to_lose_kg": round(safe_weight - safe_target, 1),
        "current_ftp_wpk": round(current_wpk, 2),
        "target_ftp_wpk": round(target_wpk, 2),
        "delta_wpk": round(target_wpk - current_wpk, 2),
        "minus_1kg_wpk": round(minus_1kg_wpk, 2),
        "gain_per_1kg_loss": round(gain_per_1kg_loss, 3),
    }


def classify_ride_style(
    distance_km: float,
    elevation_gain_m: float,
    intensity_factor: float = 0.0,
    avg_heartrate: float = 0.0,
) -> str:
    """거리 대비 획득고도(m/km)와 파워·심박 데이터를 기준으로 라이딩 유형을 분류한다.

    - 업힐 집중: 15.0 m/km 이상, 또는 12.0 m/km 이상이면서 고강도(IF >= 0.85 또는 평균심박 >= 160)
    - 낙타등/혼합: 7.0 m/km 이상, 또는 5.0 m/km 이상이면서 중·고강도(IF >= 0.80 또는 평균심박 >= 155)
    - 평지/크루징: 그 외
    """
    elev_per_km = float(ae.compute_elev_per_km(elevation_gain_m, distance_km))
    high_effort = (intensity_factor >= 0.85) or (avg_heartrate >= 160.0)
    moderate_effort = (intensity_factor >= 0.80) or (avg_heartrate >= 155.0)

    if elev_per_km >= 15.0 or (elev_per_km >= 12.0 and high_effort):
        return "업힐 집중"
    if elev_per_km >= 7.0 or (elev_per_km >= 5.0 and moderate_effort):
        return "낙타등/혼합"
    return "평지/크루징"


def classify_power_zone(effective_watts: float, ftp_w: float) -> str:
    """유효파워와 FTP 비율(IF)을 기준으로 Z1~Z5 파워 존을 분류한다."""
    if effective_watts <= 0.0 or ftp_w <= 0.0:
        return ""
    ratio = effective_watts / ftp_w
    if ratio < 0.55:
        return POWER_ZONE_LABELS[0]
    if ratio < 0.75:
        return POWER_ZONE_LABELS[1]
    if ratio < 0.90:
        return POWER_ZONE_LABELS[2]
    if ratio < 1.05:
        return POWER_ZONE_LABELS[3]
    return POWER_ZONE_LABELS[4]


def diagnose_tsb_status(tsb: float) -> dict[str, str]:
    """현재 TSB(컨디션 지수) 수치에 따른 상태 진단 배지 정보를 반환한다."""
    if tsb > 15.0:
        return {
            "label": "완전 회복 · 컨디션 여유",
            "level": "info",
            "description": "피로가 충분히 해소된 상태입니다. 장기간 훈련 공백 시 체력 저하(디트레이닝)에 유의하세요.",
        }
    if tsb >= 5.0:
        return {
            "label": "회복 완료 · PR 도전 적기",
            "level": "success",
            "description": "체력과 회복의 균형이 가장 좋은 구간입니다. FTP 테스트나 업힐 PR 도전에 적합합니다.",
        }
    if tsb >= -10.0:
        return {
            "label": "안정 구간 · 밸런스 유지",
            "level": "info",
            "description": "일상적인 훈련과 회복이 균형을 이루고 있는 안정 상태입니다.",
        }
    if tsb >= -25.0:
        return {
            "label": "적정 훈련 부하 · 체력 상승 중",
            "level": "warning",
            "description": "생산적인 훈련 부하가 쌓이고 있습니다. 충분한 수면과 영양 보충을 병행하세요.",
        }
    return {
        "label": "고피로 누적 · 휴식 권장",
        "level": "error",
        "description": "단기 피로(ATL)가 체력(CTL)보다 크게 높습니다. 1~3일 완전 휴식 또는 가벼운 리커버리를 권장합니다.",
    }


def compute_training_load_metrics(
    analyzed_all_df: pd.DataFrame,
    reference_date: datetime | None = None,
) -> dict[str, Any]:
    """로그인 회원의 전체 일별 est_tss 시계열로 CTL(42일), ATL(7일), TSB를 계산한다."""
    ref_day = pd.Timestamp(reference_date or datetime.now()).normalize()
    empty_pmc = pd.DataFrame(columns=["date", "daily_tss", "ctl", "atl", "tsb"])
    empty_result = {
        "has_data": False,
        "current_ctl": 0.0,
        "current_atl": 0.0,
        "current_tsb": 0.0,
        "last_7d_tss": 0.0,
        "prev_7d_tss": 0.0,
        "tss_7d_change_pct": None,
        "status": diagnose_tsb_status(0.0),
        "pmc_60d": empty_pmc,
    }

    if analyzed_all_df is None or analyzed_all_df.empty or "start_dt" not in analyzed_all_df.columns:
        return empty_result

    valid_df = analyzed_all_df.dropna(subset=["start_dt"]).copy()
    if valid_df.empty:
        return empty_result

    valid_df["ride_date"] = valid_df["start_dt"].dt.normalize()
    daily_tss_series = valid_df.groupby("ride_date")["est_tss"].sum()

    first_date = min(daily_tss_series.index.min(), ref_day - pd.Timedelta(days=59))
    end_date = max(ref_day, daily_tss_series.index.max())
    full_index = pd.date_range(start=first_date, end=end_date, freq="D")

    daily_tss = daily_tss_series.reindex(full_index, fill_value=0.0).astype(float)
    # 지수가중이동평균(EWMA): CTL(42일), ATL(7일), TSB = CTL - ATL
    ctl_series = daily_tss.ewm(alpha=1.0 / 42.0, adjust=False).mean()
    atl_series = daily_tss.ewm(alpha=1.0 / 7.0, adjust=False).mean()
    tsb_series = ctl_series - atl_series

    pmc_full = pd.DataFrame(
        {
            "date": full_index,
            "daily_tss": np.round(daily_tss.to_numpy(), 1),
            "ctl": np.round(ctl_series.to_numpy(), 1),
            "atl": np.round(atl_series.to_numpy(), 1),
            "tsb": np.round(tsb_series.to_numpy(), 1),
        }
    )

    # 기준일(오늘) 스냅샷 추출
    ref_slice = pmc_full[pmc_full["date"] <= ref_day]
    latest_row = ref_slice.iloc[-1] if not ref_slice.empty else pmc_full.iloc[-1]
    current_ctl = float(latest_row["ctl"])
    current_atl = float(latest_row["atl"])
    current_tsb = round(current_ctl - current_atl, 1)

    # 최근 7일 vs 직전 7일 누적 TSS
    last_7d_start = ref_day - pd.Timedelta(days=6)
    prev_7d_start = ref_day - pd.Timedelta(days=13)
    prev_7d_end = ref_day - pd.Timedelta(days=7)

    last_7d_tss = float(daily_tss.loc[(daily_tss.index >= last_7d_start) & (daily_tss.index <= ref_day)].sum())
    prev_7d_tss = float(daily_tss.loc[(daily_tss.index >= prev_7d_start) & (daily_tss.index <= prev_7d_end)].sum())

    if prev_7d_tss > 0.0:
        tss_7d_change_pct: float | None = round(((last_7d_tss - prev_7d_tss) / prev_7d_tss) * 100.0, 1)
    elif last_7d_tss > 0.0:
        tss_7d_change_pct = 100.0
    else:
        tss_7d_change_pct = 0.0

    window_60d_start = ref_day - pd.Timedelta(days=59)
    pmc_60d = pmc_full[(pmc_full["date"] >= window_60d_start) & (pmc_full["date"] <= ref_day)].copy()
    pmc_60d["date_str"] = pmc_60d["date"].dt.strftime("%Y-%m-%d")

    return {
        "has_data": True,
        "current_ctl": round(current_ctl, 1),
        "current_atl": round(current_atl, 1),
        "current_tsb": current_tsb,
        "last_7d_tss": round(last_7d_tss, 1),
        "prev_7d_tss": round(prev_7d_tss, 1),
        "tss_7d_change_pct": tss_7d_change_pct,
        "status": diagnose_tsb_status(current_tsb),
        "pmc_60d": pmc_60d.reset_index(drop=True),
    }


def extract_period_highlights(analyzed_df: pd.DataFrame) -> dict[str, dict[str, Any] | None]:
    """선택한 기간 내 최장 거리, 최다 획득고도, 최고 파워비(W/kg) 라이딩 Top 3를 추출한다."""
    if analyzed_df is None or analyzed_df.empty:
        return {
            "longest_distance": None,
            "highest_elevation": None,
            "highest_w_per_kg": None,
        }

    def _format_date(row: pd.Series) -> str:
        dt_val = row.get("start_dt")
        if pd.notna(dt_val):
            return pd.Timestamp(dt_val).strftime("%Y-%m-%d")
        return str(row.get("start_date_local", ""))[:10]

    longest_idx = analyzed_df["distance_km"].idxmax()
    longest_row = analyzed_df.loc[longest_idx]
    longest_distance = {
        "name": str(longest_row.get("name", "Untitled Ride")),
        "date": _format_date(longest_row),
        "distance_km": float(longest_row["distance_km"]),
        "avg_speed_kmh": float(longest_row["avg_speed_kmh"]),
        "ride_style": str(longest_row.get("ride_style", "")),
    }

    elev_idx = analyzed_df["elevation_gain_m"].idxmax()
    elev_row = analyzed_df.loc[elev_idx]
    highest_elevation = {
        "name": str(elev_row.get("name", "Untitled Ride")),
        "date": _format_date(elev_row),
        "elevation_gain_m": float(elev_row["elevation_gain_m"]),
        "elev_per_km": float(elev_row.get("elev_per_km", 0.0)),
        "ride_style": str(elev_row.get("ride_style", "")),
    }

    valid_wpk_df = analyzed_df.dropna(subset=["w_per_kg"])
    if not valid_wpk_df.empty:
        wpk_idx = valid_wpk_df["w_per_kg"].idxmax()
        wpk_row = valid_wpk_df.loc[wpk_idx]
        highest_w_per_kg: dict[str, Any] | None = {
            "name": str(wpk_row.get("name", "Untitled Ride")),
            "date": _format_date(wpk_row),
            "w_per_kg": float(wpk_row["w_per_kg"]),
            "effective_watts": float(wpk_row["effective_watts"]),
            "ride_style": str(wpk_row.get("ride_style", "")),
        }
    else:
        highest_w_per_kg = None

    return {
        "longest_distance": longest_distance,
        "highest_elevation": highest_elevation,
        "highest_w_per_kg": highest_w_per_kg,
    }


def filter_analyzed_activities(
    analyzed_df: pd.DataFrame,
    keyword: str = "",
    ride_styles: list[str] | None = None,
) -> pd.DataFrame:
    """상세 기록 테이블용 라이딩명 키워드 검색 및 라이딩 유형 필터링을 수행한다."""
    if analyzed_df is None or analyzed_df.empty:
        return pd.DataFrame(columns=analyzed_df.columns if analyzed_df is not None else [])

    filtered = analyzed_df.copy()
    clean_keyword = str(keyword or "").strip()
    if clean_keyword and "name" in filtered.columns:
        filtered = filtered[
            filtered["name"].astype(str).str.contains(clean_keyword, case=False, na=False, regex=False)
        ]

    if ride_styles is not None and "ride_style" in filtered.columns:
        filtered = filtered[filtered["ride_style"].isin(ride_styles)]

    return filtered.reset_index(drop=True)


def extract_uphill_activities(
    analyzed_df: pd.DataFrame,
    preset_keyword: str = "전체 업힐(자동 추출)",
    custom_keyword: str = "",
    min_elev_per_km: float = 12.0,
) -> pd.DataFrame:
    """업힐 키워드 또는 고도밀도(m/km) 기준으로 업힐 라이딩을 추출·필터링한다.

    - 직접 키워드 입력 또는 특정 코스 프리셋(남산/북악 등) 선택 시:
      전체 기간 내 본인 활동 중 라이딩명에 해당 키워드가 포함된 기록을 추출한다.
    - '전체 업힐(자동 추출)' 선택 시:
      대표 업힐 키워드 포함, 고도밀도(min_elev_per_km 이상), '업힐 집중' 유형,
      또는 획득고도 500m 이상 & 고도밀도 10m/km 이상인 활동을 자동 추출한다.
    """
    if analyzed_df is None or analyzed_df.empty:
        return pd.DataFrame(columns=analyzed_df.columns if analyzed_df is not None else [])

    df = analyzed_df.copy()
    names_lower = df["name"].astype(str).str.lower() if "name" in df.columns else pd.Series("", index=df.index)
    clean_custom = str(custom_keyword or "").strip()
    clean_preset = str(preset_keyword or "전체 업힐(자동 추출)").strip()

    if clean_custom:
        mask = names_lower.str.contains(clean_custom.lower(), na=False, regex=False)
        return df[mask].reset_index(drop=True)

    if clean_preset != "전체 업힐(자동 추출)":
        mask = names_lower.str.contains(clean_preset.lower(), na=False, regex=False)
        return df[mask].reset_index(drop=True)

    # 자동 업힐 세션 추출: 키워드 매칭 OR 고도밀도 기준 OR 업힐 집중 태깅
    keyword_mask = pd.Series(False, index=df.index)
    for kw in UPHILL_KEYWORDS:
        keyword_mask = keyword_mask | names_lower.str.contains(kw.lower(), na=False, regex=False)

    elev_per_km_series = (
        pd.to_numeric(df["elev_per_km"], errors="coerce").fillna(0.0)
        if "elev_per_km" in df.columns
        else pd.Series(0.0, index=df.index)
    )
    elev_gain_series = (
        pd.to_numeric(df["elevation_gain_m"], errors="coerce").fillna(0.0)
        if "elevation_gain_m" in df.columns
        else pd.Series(0.0, index=df.index)
    )
    style_mask = (
        df["ride_style"].astype(str) == "업힐 집중"
        if "ride_style" in df.columns
        else pd.Series(False, index=df.index)
    )

    density_mask = elev_per_km_series >= float(min_elev_per_km)
    big_climb_mask = (elev_gain_series >= 500.0) & (elev_per_km_series >= 10.0)

    combined_mask = keyword_mask | density_mask | style_mask | big_climb_mask
    return df[combined_mask].reset_index(drop=True)


def summarize_uphill_activities(uphill_df: pd.DataFrame) -> dict[str, Any]:
    """필터링된 업힐 라이딩의 핵심 요약 지표(횟수, 총/최고 고도, 최고 파워·W/kg, 최고 평속)를 계산한다."""
    if uphill_df is None or uphill_df.empty:
        return {
            "ride_count": 0,
            "total_elevation_m": 0.0,
            "max_elevation_m": 0.0,
            "max_elevation_name": "",
            "max_elevation_date": "",
            "max_effective_watts": 0.0,
            "max_w_per_kg": 0.0,
            "max_power_name": "",
            "max_avg_speed_kmh": 0.0,
            "max_speed_name": "",
            "max_speed_date": "",
        }

    def _date_text(row: pd.Series) -> str:
        dt_val = row.get("start_dt")
        if pd.notna(dt_val):
            return pd.Timestamp(dt_val).strftime("%Y-%m-%d")
        return str(row.get("start_date_local", ""))[:10]

    elev_idx = uphill_df["elevation_gain_m"].idxmax()
    elev_row = uphill_df.loc[elev_idx]

    speed_idx = uphill_df["avg_speed_kmh"].idxmax()
    speed_row = uphill_df.loc[speed_idx]

    valid_power_df = uphill_df[uphill_df["effective_watts"] > 0.0]
    if not valid_power_df.empty:
        max_watts_idx = valid_power_df["effective_watts"].idxmax()
        max_watts_row = valid_power_df.loc[max_watts_idx]
        max_effective_watts = float(max_watts_row["effective_watts"])
        max_power_name = str(max_watts_row.get("name", ""))
    else:
        max_effective_watts = 0.0
        max_power_name = ""

    valid_wpk = uphill_df["w_per_kg"].dropna()
    max_w_per_kg = float(valid_wpk.max()) if not valid_wpk.empty else 0.0

    return {
        "ride_count": int(len(uphill_df)),
        "total_elevation_m": round(float(uphill_df["elevation_gain_m"].sum()), 1),
        "max_elevation_m": round(float(elev_row["elevation_gain_m"]), 1),
        "max_elevation_name": str(elev_row.get("name", "")),
        "max_elevation_date": _date_text(elev_row),
        "max_effective_watts": round(max_effective_watts, 1),
        "max_w_per_kg": round(max_w_per_kg, 2),
        "max_power_name": max_power_name,
        "max_avg_speed_kmh": round(float(speed_row["avg_speed_kmh"]), 2),
        "max_speed_name": str(speed_row.get("name", "")),
        "max_speed_date": _date_text(speed_row),
    }


def analyze_user_activities(
    activities_df: pd.DataFrame,
    user_id: str,
    ftp_w: float,
    weight_kg: float,
) -> dict[str, Any]:
    """특정 user_id의 활동만 완전 격리하여 로컬 pandas/numpy로 지표를 계산한다.

    계산 항목:
    - distance_km, moving_time_h, elevation_gain_m, elev_per_km, avg_speed_kmh
    - effective_watts (가중평균파워 우선, 없으면 평균파워)
    - w_per_kg, intensity_factor, est_tss
    - ride_style (평지/크루징, 낙타등/혼합, 업힐 집중), power_zone (Z1~Z5)
    - 주간 집계(weekly), 베스트 하이라이트(highlights), 유형 비중(ride_styles), 파워 존(power_zones)
    """
    empty_weekly = pd.DataFrame(
        columns=[
            "week_start",
            "distance_km",
            "elevation_gain_m",
            "est_tss",
            "moving_time_h",
            "ride_count",
        ]
    )
    empty_ride_styles = pd.DataFrame(
        {
            "ride_style": RIDE_STYLE_ORDER,
            "ride_count": [0, 0, 0],
            "ratio_pct": [0.0, 0.0, 0.0],
        }
    )
    empty_power_zones = pd.DataFrame(
        {
            "power_zone": POWER_ZONE_LABELS,
            "ride_count": [0] * len(POWER_ZONE_LABELS),
            "ratio_pct": [0.0] * len(POWER_ZONE_LABELS),
        }
    )
    empty_summary = {
        "ride_count": 0,
        "total_distance_km": 0.0,
        "total_elevation_m": 0.0,
        "total_moving_time_h": 0.0,
        "avg_speed_kmh": 0.0,
        "avg_w_per_kg": 0.0,
        "max_w_per_kg": 0.0,
        "total_est_tss": 0.0,
        "avg_est_tss": 0.0,
    }
    empty_highlights = {
        "longest_distance": None,
        "highest_elevation": None,
        "highest_w_per_kg": None,
    }

    if activities_df is None or activities_df.empty or "user_id" not in activities_df.columns:
        return {
            "activities": pd.DataFrame(columns=WORKSHEET_SCHEMAS["activities"]),
            "weekly": empty_weekly,
            "summary": empty_summary,
            "highlights": empty_highlights,
            "ride_styles": empty_ride_styles,
            "power_zones": empty_power_zones,
        }

    uid = str(user_id).strip()
    df = activities_df.copy()
    # 타 회원 데이터 노출 방지를 위한 최우선 user_id 필터링
    df = df[df["user_id"].astype(str).str.strip() == uid].copy()

    if df.empty:
        return {
            "activities": df,
            "weekly": empty_weekly,
            "summary": empty_summary,
            "highlights": empty_highlights,
            "ride_styles": empty_ride_styles,
            "power_zones": empty_power_zones,
        }

    numeric_cols = [
        "distance_m",
        "moving_time_s",
        "total_elevation_gain_m",
        "average_watts",
        "weighted_average_watts",
        "average_heartrate",
        "max_heartrate",
    ]
    for col in numeric_cols:
        if col not in df.columns:
            df[col] = 0.0
        df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0.0)

    safe_ftp = float(ftp_w) if ftp_w and float(ftp_w) > 0 else 0.0
    safe_weight = float(weight_kg) if weight_kg and float(weight_kg) > 0 else 0.0

    distance_km = np.nan_to_num(df["distance_m"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0) / 1000.0
    moving_time_s = np.nan_to_num(df["moving_time_s"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    moving_time_h = moving_time_s / 3600.0
    elevation_m = np.nan_to_num(df["total_elevation_gain_m"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    elev_per_km = np.asarray(ae.compute_elev_per_km(elevation_m, distance_km), dtype=float)

    avg_watts = np.nan_to_num(df["average_watts"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    weighted_watts = np.nan_to_num(df["weighted_average_watts"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    effective_watts = np.where(weighted_watts > 0.0, weighted_watts, avg_watts)
    avg_hr = np.nan_to_num(df["average_heartrate"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    max_hr = np.nan_to_num(df["max_heartrate"].to_numpy(dtype=float), nan=0.0, posinf=0.0, neginf=0.0)

    avg_speed_kmh = np.zeros_like(distance_km, dtype=float)
    np.divide(distance_km, moving_time_h, out=avg_speed_kmh, where=(moving_time_h > 0.0))

    w_per_kg = np.full_like(effective_watts, np.nan, dtype=float)
    if safe_weight > 0.0:
        np.divide(effective_watts, safe_weight, out=w_per_kg, where=(effective_watts > 0.0))

    existing_tss_col = (
        pd.to_numeric(df["est_tss"], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if "est_tss" in df.columns
        else None
    )
    tss_estimator = getattr(ae, "estimate_if_and_tss_arrays", None)
    if callable(tss_estimator):
        intensity_factor, est_tss = tss_estimator(
            moving_time_s=moving_time_s,
            effective_watts=effective_watts,
            ftp_w=safe_ftp if safe_ftp > 0.0 else getattr(ae, "DEFAULT_FTP_W", 225.0),
            average_heartrate=avg_hr,
            max_heartrate=max_hr,
            distance_m=df["distance_m"].to_numpy(dtype=float),
            elevation_gain_m=elevation_m,
            existing_tss=existing_tss_col,
        )
    else:
        eff_ftp = safe_ftp if safe_ftp > 0.0 else 225.0
        intensity_factor = np.zeros_like(effective_watts, dtype=float)
        if eff_ftp > 0.0:
            np.divide(effective_watts, eff_ftp, out=intensity_factor, where=(effective_watts > 0.0))
        est_tss = np.where(
            (effective_watts > 0.0) & (moving_time_s > 0.0),
            moving_time_h * (intensity_factor**2) * 100.0,
            0.0,
        )

    ride_style_list = [
        classify_ride_style(
            distance_km=float(d_km),
            elevation_gain_m=float(e_m),
            intensity_factor=float(if_val),
            avg_heartrate=float(hr_val),
        )
        for d_km, e_m, if_val, hr_val in zip(distance_km, elevation_m, intensity_factor, avg_hr)
    ]
    power_zone_list = [
        classify_power_zone(effective_watts=float(pw), ftp_w=safe_ftp)
        for pw in effective_watts
    ]

    df["start_dt"] = _parse_local_datetime_series(df["start_date_local"])
    df["distance_km"] = np.round(distance_km, 2)
    df["moving_time_h"] = np.round(moving_time_h, 2)
    df["elevation_gain_m"] = np.round(elevation_m, 1)
    df["elev_per_km"] = np.round(elev_per_km, 1)
    df["avg_speed_kmh"] = np.round(avg_speed_kmh, 2)
    df["effective_watts"] = np.round(effective_watts, 1)
    df["w_per_kg"] = np.round(w_per_kg, 2)
    df["intensity_factor"] = np.round(intensity_factor, 3)
    df["est_tss"] = np.round(est_tss, 1)
    df["ride_style"] = ride_style_list
    df["power_zone"] = power_zone_list

    df = df.sort_values(by="start_dt", ascending=False, na_position="last").reset_index(drop=True)

    # 주간 차트 집계 (월요일 시작 주 기준)
    valid_dt_df = df.dropna(subset=["start_dt"]).copy()
    if not valid_dt_df.empty:
        week_start_dt = valid_dt_df["start_dt"] - pd.to_timedelta(
            valid_dt_df["start_dt"].dt.day_of_week,
            unit="D",
        )
        valid_dt_df["week_start"] = week_start_dt.dt.strftime("%Y-%m-%d")
        weekly_df = (
            valid_dt_df.groupby("week_start", as_index=False)
            .agg(
                distance_km=("distance_km", "sum"),
                elevation_gain_m=("elevation_gain_m", "sum"),
                est_tss=("est_tss", "sum"),
                moving_time_h=("moving_time_h", "sum"),
                ride_count=("activity_id", "count"),
            )
            .sort_values("week_start", ascending=True)
            .reset_index(drop=True)
        )
        weekly_df["distance_km"] = weekly_df["distance_km"].round(2)
        weekly_df["elevation_gain_m"] = weekly_df["elevation_gain_m"].round(1)
        weekly_df["est_tss"] = weekly_df["est_tss"].round(1)
        weekly_df["moving_time_h"] = weekly_df["moving_time_h"].round(2)
    else:
        weekly_df = empty_weekly

    # 라이딩 유형별 비중 요약
    total_rides = len(df)
    style_counts = df["ride_style"].value_counts()
    ride_styles_df = pd.DataFrame(
        [
            {
                "ride_style": style,
                "ride_count": int(style_counts.get(style, 0)),
                "ratio_pct": round((int(style_counts.get(style, 0)) / total_rides) * 100.0, 1)
                if total_rides > 0
                else 0.0,
            }
            for style in RIDE_STYLE_ORDER
        ]
    )

    # 파워 존(Z1~Z5) 비중 요약 (유효파워가 존재하는 활동 기준)
    valid_power_df = df[df["power_zone"] != ""]
    total_power_rides = len(valid_power_df)
    zone_counts = valid_power_df["power_zone"].value_counts()
    power_zones_df = pd.DataFrame(
        [
            {
                "power_zone": zone,
                "ride_count": int(zone_counts.get(zone, 0)),
                "ratio_pct": round((int(zone_counts.get(zone, 0)) / total_power_rides) * 100.0, 1)
                if total_power_rides > 0
                else 0.0,
            }
            for zone in POWER_ZONE_LABELS
        ]
    )

    total_distance_km = float(np.sum(distance_km))
    total_elevation_m = float(np.sum(elevation_m))
    total_moving_time_h = float(np.sum(moving_time_h))
    weighted_avg_speed = (
        total_distance_km / total_moving_time_h if total_moving_time_h > 0.0 else 0.0
    )

    valid_wpk = w_per_kg[~np.isnan(w_per_kg)]
    avg_w_per_kg = float(np.mean(valid_wpk)) if valid_wpk.size > 0 else 0.0
    max_w_per_kg = float(np.max(valid_wpk)) if valid_wpk.size > 0 else 0.0
    total_est_tss = float(np.sum(est_tss))
    avg_est_tss = float(np.mean(est_tss)) if len(est_tss) > 0 else 0.0

    summary = {
        "ride_count": int(total_rides),
        "total_distance_km": round(total_distance_km, 2),
        "total_elevation_m": round(total_elevation_m, 1),
        "total_moving_time_h": round(total_moving_time_h, 2),
        "avg_speed_kmh": round(weighted_avg_speed, 2),
        "avg_w_per_kg": round(avg_w_per_kg, 2),
        "max_w_per_kg": round(max_w_per_kg, 2),
        "total_est_tss": round(total_est_tss, 1),
        "avg_est_tss": round(avg_est_tss, 1),
        "power_ride_count": int(total_power_rides),
    }

    highlights = extract_period_highlights(df)

    return {
        "activities": df,
        "weekly": weekly_df,
        "summary": summary,
        "highlights": highlights,
        "ride_styles": ride_styles_df,
        "power_zones": power_zones_df,
    }


def filter_activities_by_period(activities_df: pd.DataFrame | None, period_label: str) -> pd.DataFrame:
    """선택한 기간 프리셋에 맞게 활동 DataFrame을 필터링한다."""
    if activities_df is None or not isinstance(activities_df, pd.DataFrame) or activities_df.empty:
        return pd.DataFrame(columns=WORKSHEET_SCHEMAS["activities"])
    if period_label == "전체" or "start_date_local" not in activities_df.columns:
        return activities_df

    dt_series = _parse_local_datetime_series(activities_df["start_date_local"])
    now_local = datetime.now()

    if period_label == "최근 7일":
        cutoff = now_local - timedelta(days=7)
    elif period_label == "최근 30일":
        cutoff = now_local - timedelta(days=30)
    elif period_label == "최근 90일":
        cutoff = now_local - timedelta(days=90)
    elif period_label == "올해":
        cutoff = datetime(now_local.year, 1, 1)
    else:
        return activities_df

    return activities_df[dt_series >= cutoff].copy()


# ---------------------------------------------------------------------------
# Streamlit UI 구성
# ---------------------------------------------------------------------------


def _validate_secrets() -> tuple[bool, str]:
    """필수 secrets 항목이 모두 설정되어 있는지 점검한다."""
    required_sections = {
        "google_sheets": ["spreadsheet_id"],
        "strava": ["client_id", "client_secret", "redirect_uri"],
        "gcp_service_account": ["project_id", "private_key", "client_email"],
    }
    missing: list[str] = []
    for section, keys in required_sections.items():
        if section not in st.secrets:
            missing.append(f"[{section}]")
            continue
        sec_obj = st.secrets[section]
        for key in keys:
            if key not in sec_obj or not str(sec_obj[key]).strip():
                missing.append(f"{section}.{key}")

    if missing:
        return False, "누락된 설정 항목: " + ", ".join(missing)
    return True, ""


def _handle_strava_oauth_callback(worksheets: dict[str, Any]) -> None:
    """URL 쿼리 파라미터(?code=&state=)로 돌아온 Strava OAuth 콜백을 처리한다."""
    params = st.query_params
    if "error" in params:
        err_msg = params.get("error")
        st.query_params.clear()
        st.error(f"Strava 연동이 취소되었거나 오류가 발생했습니다: {err_msg}")
        return

    code = params.get("code")
    state = params.get("state")
    if not code:
        return

    client_id = str(st.secrets["strava"]["client_id"]).strip()
    client_secret = str(st.secrets["strava"]["client_secret"]).strip()

    current_user = st.session_state.get("user")
    expected_uid = current_user["user_id"] if current_user else None

    is_valid, state_user_id = verify_oauth_state(
        state=str(state or ""),
        client_secret=client_secret,
        expected_user_id=expected_uid,
    )
    if not is_valid or not state_user_id:
        st.query_params.clear()
        st.error("Strava OAuth state 검증에 실패했습니다. 로그인 상태를 확인한 뒤 다시 연동해 주세요.")
        return

    # 리다이렉트 과정에서 세션이 초기화된 경우 서명 검증 통과 user_id로 안전 복원
    if current_user is None:
        banned, restored_user = check_user_status_in_sheet(worksheets["users"], state_user_id)
        if banned:
            st.query_params.clear()
            st.session_state["auth_blocked_error"] = BANNED_ACCOUNT_MESSAGE
            st.error(BANNED_ACCOUNT_MESSAGE)
            return
        if restored_user is None:
            st.query_params.clear()
            st.error("연동 대상 회원 정보를 찾을 수 없습니다. 다시 로그인해 주세요.")
            return
        _set_logged_in_session(restored_user)

    try:
        token_payload = exchange_strava_code(
            client_id=client_id,
            client_secret=client_secret,
            code=str(code),
        )
        athlete_id = token_payload.get("athlete", {}).get("id", "")
        upsert_user_token(
            tokens_ws=worksheets["tokens"],
            user_id=state_user_id,
            strava_athlete_id=athlete_id,
            access_token=token_payload["access_token"],
            refresh_token=token_payload["refresh_token"],
            expires_at=int(token_payload["expires_at"]),
        )
        st.session_state["flash_success"] = "Strava 계정 연동이 완료되었습니다! 이제 라이딩 활동을 동기화할 수 있습니다."
    except requests.RequestException as exc:
        st.session_state["flash_error"] = f"Strava 토큰 발급 실패: {_format_friendly_operational_error(exc)}"
    finally:
        st.query_params.clear()
        st.rerun()


class _ResponsiveAltairChart:
    """Altair 차트를 Vega-Lite 스펙으로 직렬화할 때 컨테이너 전체 경계(bounds) 기준 좌측 정렬 범례 레이아웃을 주입한다."""

    def __init__(self, chart: Any, legend_layout: dict[str, Any]) -> None:
        object.__setattr__(self, "_chart", chart)
        object.__setattr__(self, "_legend_layout", legend_layout)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._chart, name)

    def to_dict(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        spec = self._chart.to_dict(*args, **kwargs)
        spec.setdefault("config", {}).setdefault("legend", {})["layout"] = self._legend_layout
        return spec


def _style_altair_glass_chart(
    chart: Any,
    height: int = 260,
    legend_columns: int = 2,
) -> Any:
    """Altair 차트에 글래스모피즘 다크 투명 배경, 최소 좌우 여백 및 컨테이너 전체 폭 기준 2열 하단 범례를 일괄 적용한다."""
    styled_chart = (
        chart.properties(
            height=height,
            background="transparent",
            padding={"top": 12, "bottom": 6, "left": 0, "right": 4},
        )
        .configure_view(strokeOpacity=0)
        .configure_axis(
            gridColor="rgba(255, 255, 255, 0.08)",
            domainColor="rgba(255, 255, 255, 0.14)",
            tickColor="rgba(255, 255, 255, 0.14)",
            labelColor="#94A3B8",
            titleColor="#CBD5E1",
            labelFont="Pretendard Variable, Pretendard, sans-serif",
            titleFont="Pretendard Variable, Pretendard, sans-serif",
            labelFontSize=11,
            titleFontSize=11.5,
            labelPadding=5,
            titlePadding=6,
        )
        .configure_legend(
            orient="bottom",
            direction="horizontal",
            columns=max(1, int(legend_columns)),
            gridAlign="each",
            title=None,
            titlePadding=0,
            padding=0,
            offset=10,
            columnPadding=10,
            rowPadding=5,
            symbolSize=68,
            symbolOffset=0,
            labelOffset=4,
            labelPadding=4,
            labelFontSize=11,
            titleFontSize=11,
            labelLimit=160,
            labelColor="#CBD5E1",
            titleColor="#94A3B8",
            labelFont="Pretendard Variable, Pretendard, sans-serif",
            titleFont="Pretendard Variable, Pretendard, sans-serif",
        )
    )
    # Vega 기본값(frame='group': Y축 안쪽 데이터 영역 기준) 대신 전체 차트 컨테이너 경계(frame='bounds') 좌측 끝으로 범례를 당김
    return _ResponsiveAltairChart(
        styled_chart,
        legend_layout={
            "bottom": {
                "anchor": "start",
                "frame": "bounds",
                "margin": 0,
            }
        },
    )


def _render_privacy_and_strava_footer() -> None:
    """Strava 공식 출처 표기(Powered by Strava)와 한·영 개인정보 처리방침 안내를 렌더링한다."""
    st.markdown("<div style='height:18px;'></div>", unsafe_allow_html=True)
    with st.expander("개인정보 처리방침 및 Strava API 규정 준수 안내 (Privacy Policy)"):
        st.markdown(
            """
**개인정보 처리 및 데이터 보호 안내 (Korean)**
- **수집 범위**: 사용자가 직접 OAuth 권한을 승인한 본인의 Strava 라이딩 활동(`read`, `activity:read_all`)만 동기화합니다.
- **데이터 격리**: 모든 토큰과 활동 기록은 로그인한 `user_id` 기준으로 철저히 격리되며 다른 회원에게 노출·공유되지 않습니다.
- **외부 AI/LLM 미전송**: Strava 라이딩·생체 데이터는 외부 AI/LLM API로 전송하거나 모델 학습에 사용하지 않으며, 로컬 Python(`pandas`/`numpy`) 연산으로만 분석합니다.
- **연동 해제 및 데이터 삭제**: 사용자는 로그인 후 **데이터 업로드·연동** 메뉴의 **Strava 연동 해제 및 내 데이터 삭제** 기능을 통해 언제든 연동 권한을 해제하고 저장된 토큰 및 활동 기록을 즉시 영구 삭제할 수 있습니다.

---

**Privacy Policy & Strava API Compliance (English)**
- **Scope**: This non-commercial web app accesses only your own Strava cycling activities (`read`, `activity:read_all`) after explicit OAuth 2.0 consent.
- **Strict User Isolation**: All Strava activity metrics and OAuth tokens are strictly isolated per authenticated `user_id` and are never shared with or displayed to other users.
- **No AI/ML Usage**: Strava activity and biometric data are never sent to external AI/LLM APIs or used for AI/ML model training. All analytics are computed strictly using deterministic Python (`pandas`, `numpy`).
- **Deauthorization & Data Deletion**: You may revoke Strava access and permanently delete all stored tokens and cached activity records at any time from the **Data Sync** menu (**Disconnect Strava & Delete My Data**) or via your Strava account settings.
            """
        )
    st.markdown(
        "<div style='text-align:center; color:#64748B; font-weight:600; font-size:0.80rem; margin-top:8px;'>"
        "Powered by <span style='color:#FC4C02; font-weight:700;'>Strava</span>"
        "</div>",
        unsafe_allow_html=True,
    )


def _render_auth_page(users_ws: Any, sessions_ws: Any | None = None) -> None:
    """로그인 및 즉시 회원가입 화면을 글래스모피즘 테마로 렌더링한다."""
    uic.inject_global_glass_css(show_rail=False)
    uic.render_subpage_glass_header(
        title="멤버십 라이딩 퍼포먼스 보드",
        subtitle="회원별 데이터 완전 격리 · 모든 라이딩 지표는 외부 AI 없이 로컬 Python으로 계산됩니다",
        badge_text="Member Access",
        icon_name="mountain",
    )

    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_error"):
        st.error(st.session_state.pop("flash_error"))
    if st.session_state.get("auth_blocked_error"):
        st.error(st.session_state["auth_blocked_error"])

    login_tab, signup_tab = st.tabs(["로그인", "회원가입"])

    with login_tab:
        with st.form("login_form"):
            username = st.text_input("아이디", placeholder="영문 소문자/숫자")
            password = st.text_input("비밀번호", type="password")
            remember_me = st.checkbox(
                "로그인 상태 유지 (30일)",
                value=True,
                key="login_remember_me",
            )
            submitted = st.form_submit_button("로그인", width="stretch", type="primary")
            if submitted:
                st.session_state.pop("auth_blocked_error", None)
                ok, msg, user = authenticate_user(users_ws, username, password)
                if ok and user:
                    # 일반 로그인 성공 직후 users 탭의 최신 status 재확인 (banned 차단)
                    banned, latest_user = check_user_status_in_sheet(users_ws, user["user_id"])
                    if banned:
                        st.error(BANNED_ACCOUNT_MESSAGE)
                    else:
                        final_user = latest_user or user
                        raw_token: str | None = None
                        if remember_me:
                            try:
                                raw_token = create_session_in_sheet(
                                    final_user["user_id"],
                                    days=AUTH_SESSION_DAYS,
                                    sessions_ws=sessions_ws,
                                )
                                st.session_state["pending_cookie_set"] = {
                                    "token": raw_token,
                                    "days": AUTH_SESSION_DAYS,
                                }
                            except Exception as exc:
                                logger.warning("자동 로그인 세션 생성 실패: %s", exc)
                        _set_logged_in_session(final_user, raw_token=raw_token)
                        st.session_state["auto_login_checked"] = True
                        st.success(msg)
                        st.rerun()
                else:
                    st.error(msg)

    with signup_tab:
        st.info("초대 코드 없이 바로 가입할 수 있습니다. FTP, 체중, 목표 체중은 가입 후 언제든 수정 가능합니다.")
        with st.form("signup_form"):
            new_username = st.text_input("아이디 *", placeholder="예: rider_kim (3~30자 영문 소문자/숫자)")
            col_pw1, col_pw2 = st.columns(2)
            with col_pw1:
                new_password = st.text_input("비밀번호 * (6자 이상)", type="password")
            with col_pw2:
                confirm_password = st.text_input("비밀번호 확인 *", type="password")

            new_nickname = st.text_input("닉네임 *", placeholder="예: 남산업힐러")
            col_ftp, col_wt = st.columns(2)
            with col_ftp:
                new_ftp = st.number_input("FTP (W) *", min_value=50.0, max_value=600.0, value=220.0, step=5.0)
            with col_wt:
                new_weight = st.number_input("체중 (kg) *", min_value=30.0, max_value=180.0, value=68.0, step=0.5)

            signup_submitted = st.form_submit_button("회원가입", width="stretch", type="primary")
            if signup_submitted:
                st.session_state.pop("auth_blocked_error", None)
                if new_password != confirm_password:
                    st.error("비밀번호와 비밀번호 확인이 일치하지 않습니다.")
                else:
                    ok, msg, user = register_user(
                        users_ws=users_ws,
                        username=new_username,
                        password=new_password,
                        nickname=new_nickname,
                        ftp_w=new_ftp,
                        weight_kg=new_weight,
                        target_weight_kg=new_weight,
                    )
                    if ok and user:
                        _set_logged_in_session(user)
                        st.session_state["auto_login_checked"] = True
                        st.success(f"{msg} 자동으로 로그인됩니다.")
                        st.rerun()
                    else:
                        st.error(msg)

    _render_privacy_and_strava_footer()


def _sync_derived_goal_session_state(updated_user: dict[str, Any]) -> None:
    """목표·프로필 저장 시 시뮬레이터 및 훈련 처방 뷰의 파생 session_state를 즉시 동기화한다."""
    _set_logged_in_session(updated_user)
    st.session_state["bike_weight_kg"] = float(updated_user.get("bike_weight_kg", 7.4))

    eff_tw = _safe_optional_positive_float(updated_user.get("target_weight")) or float(
        updated_user.get("target_weight_kg") or updated_user.get("weight_kg") or 67.0
    )
    eff_tf = _safe_optional_positive_float(updated_user.get("target_ftp")) or float(
        updated_user.get("ftp_w") or 225.0
    )
    st.session_state["sim_target_weight"] = round(float(np.clip(eff_tw, 40.0, 120.0)), 1)
    st.session_state["sim_target_ftp"] = int(round(float(np.clip(eff_tf, 80.0, 450.0))))
    st.session_state["zones_goal_weight"] = round(float(np.clip(eff_tw, 35.0, 160.0)), 1)
    if _safe_optional_positive_float(updated_user.get("target_weight")) and _safe_optional_positive_float(
        updated_user.get("target_ftp")
    ):
        derived_wpk = float(updated_user["target_ftp"]) / float(updated_user["target_weight"])
        st.session_state["zones_goal_wpk"] = round(float(np.clip(derived_wpk, 1.50, 7.00)), 2)
    st.session_state.pop("cached_weak_domains", None)


def _render_goal_setting_form(
    users_ws: Any,
    user: dict[str, Any],
    form_key: str,
) -> None:
    """사용자의 목표 체중(target_weight)과 목표 FTP(target_ftp)를 입력·저장하는 UI 폼을 렌더링한다."""
    u_dict = user if isinstance(user, dict) else {}
    cur_weight = _safe_optional_positive_float(u_dict.get("weight_kg")) or 70.0
    cur_ftp = _safe_optional_positive_float(u_dict.get("ftp_w")) or 225.0
    cur_wpk = cur_ftp / cur_weight if cur_weight > 0 else 0.0

    saved_tw = _safe_optional_positive_float(u_dict.get("target_weight"))
    saved_tf = _safe_optional_positive_float(u_dict.get("target_ftp"))
    default_tw = saved_tw if saved_tw is not None else cur_weight
    default_tf = saved_tf if saved_tf is not None else cur_ftp

    st.caption(f"현재 기준: 체중 **{cur_weight:.1f}kg** · FTP **{cur_ftp:.0f}W** (**{cur_wpk:.2f} W/kg**)")
    with st.form(form_key):
        g_col1, g_col2 = st.columns(2)
        with g_col1:
            input_target_weight = st.number_input(
                "목표 체중 (kg)",
                min_value=30.0,
                max_value=180.0,
                value=float(np.clip(default_tw, 30.0, 180.0)),
                step=0.1,
            )
        with g_col2:
            input_target_ftp = st.number_input(
                "목표 FTP (W)",
                min_value=50.0,
                max_value=600.0,
                value=float(np.clip(default_tf, 50.0, 600.0)),
                step=1.0,
            )
        if st.form_submit_button("목표 체중 · FTP 저장", width="stretch", type="primary"):
            ok, msg, updated_user = update_user_goals(
                users_ws=users_ws,
                user_id=str(u_dict.get("user_id", "")),
                target_weight=float(input_target_weight),
                target_ftp=float(input_target_ftp),
                username=str(u_dict.get("username", "")),
            )
            if ok and updated_user:
                st.cache_data.clear()
                clear_sheets_cache()
                _sync_derived_goal_session_state(updated_user)
                st.session_state["flash_success"] = msg
                st.rerun()
            else:
                st.error(msg)


def _render_profile_editor_form(
    users_ws: Any,
    user: dict[str, Any],
    current_weight: float,
    current_target_weight: float,
    bike_weight_kg: float,
    form_key: str,
) -> None:
    """현재 신체/FTP/자전거 무게 수정 폼을 렌더링하고 저장한다(저장된 목표 체중·FTP는 안전 보존)."""
    _ = current_target_weight  # 하위 호환 시그니처 유지
    u_dict = user if isinstance(user, dict) else {}
    cur_nick = str(u_dict.get("nickname") or u_dict.get("username") or "라이더")
    cur_ftp_val = _safe_optional_positive_float(u_dict.get("ftp_w")) or 225.0
    with st.form(form_key):
        edit_nickname = st.text_input("닉네임", value=cur_nick)
        col1, col2 = st.columns(2)
        with col1:
            edit_ftp = st.number_input(
                "현재 FTP (W)",
                min_value=50.0,
                max_value=600.0,
                value=float(np.clip(cur_ftp_val, 50.0, 600.0)),
                step=1.0,
            )
            edit_bike_weight = st.number_input(
                "자전거 무게 (kg)",
                min_value=4.0,
                max_value=25.0,
                value=float(np.clip(bike_weight_kg, 4.0, 25.0)),
                step=0.1,
            )
        with col2:
            edit_weight = st.number_input(
                "현재 체중 (kg)",
                min_value=30.0,
                max_value=180.0,
                value=float(np.clip(current_weight, 30.0, 180.0)),
                step=0.1,
            )
        if st.form_submit_button("프로필 저장", width="stretch", type="primary"):
            try:
                ok, msg, updated_user = update_user_profile(
                    users_ws=users_ws,
                    user_id=str(u_dict.get("user_id", "")),
                    nickname=edit_nickname,
                    ftp_w=float(edit_ftp),
                    weight_kg=float(edit_weight),
                    bike_weight_kg=float(edit_bike_weight),
                    username=str(u_dict.get("username", "")),
                    preserve_existing_goals=True,
                )
            except Exception as exc:
                ok = False
                msg = f"프로필 DB 저장 중 오류가 발생했습니다: {_format_friendly_operational_error(exc)}"
                updated_user = None

            if ok and updated_user:
                st.cache_data.clear()
                clear_sheets_cache()
                _sync_derived_goal_session_state(updated_user)
                st.session_state["flash_success"] = msg
                st.rerun()
            else:
                st.error(msg)


def render_view_home(
    users_ws: Any,
    user: dict[str, Any],
    user_raw_df: pd.DataFrame,
    current_weight: float,
    current_target_weight: float,
    bike_weight_kg: float,
    has_strava_token: bool = False,
) -> None:
    """[home] 홈 대시보드: 상단 히어로 코칭 헤더 + 2x2 글래스모피즘 벤토 카드 그리드."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])
    weight_kg = float(safe_profile["weight_kg"])
    goal_weight_kg = float(current_target_weight or safe_profile["goal_weight_kg"])

    now_kst = datetime.now(uic.KST_TZ)
    if "dashboard_refreshed_at" not in st.session_state:
        st.session_state["dashboard_refreshed_at"] = now_kst.strftime("%Y-%m-%d %H:%M")
    if "home_unit_mode" not in st.session_state:
        st.session_state["home_unit_mode"] = "km"
    if "home_workout_env" not in st.session_state:
        st.session_state["home_workout_env"] = "indoor"

    active_unit_mode = str(st.session_state.get("home_unit_mode", "km"))
    active_env_mode = str(st.session_state.get("home_workout_env", "indoor"))

    # -----------------------------------------------------------------------
    # 1. 상단 메타 바 (날짜·데이터 기준 시각 / 새로고침 알약 버튼 / 뷰·단위 토글)
    # -----------------------------------------------------------------------
    meta_left, meta_refresh, meta_toggle = st.columns([2.35, 0.92, 1.38], vertical_alignment="center")
    with meta_left:
        meta_date_str = uic.format_korean_date_meta(
            dt_kst=now_kst,
            refreshed_str=str(st.session_state.get("dashboard_refreshed_at", "")),
        )
        st.markdown(f'<div class="hero-meta-date">{meta_date_str}</div>', unsafe_allow_html=True)
    with meta_refresh:
        if st.button("대시보드 새로고침", key="btn_hero_refresh", width="stretch"):
            st.cache_data.clear()
            clear_sheets_cache()
            st.session_state["dashboard_refreshed_at"] = datetime.now(uic.KST_TZ).strftime("%Y-%m-%d %H:%M")
            st.rerun()
    with meta_toggle:
        with st.container(key="hero_unit_toggle"):
            u_c1, u_c2, u_c3 = st.columns(3, gap="small")
            if u_c1.button("거리(km)", key="unit_btn_km", width="stretch"):
                st.session_state["home_unit_mode"] = "km"
                st.rerun()
            if u_c2.button("부하(TSS)", key="unit_btn_tss", width="stretch"):
                st.session_state["home_unit_mode"] = "tss"
                st.rerun()
            if u_c3.button("상세 PR", key="unit_btn_pr", width="stretch"):
                st.session_state["home_unit_mode"] = "pr"
                st.rerun()

    # -----------------------------------------------------------------------
    # 2. 기존 엔진 데이터 연산 (PMC / 주간 볼륨 / 파워 약점 / 업힐 시뮬레이션)
    # -----------------------------------------------------------------------
    u_dict = user if isinstance(user, dict) else {}
    uid_str = str(u_dict.get("user_id", "")).strip()
    pmc = ae.calculate_pmc_metrics(activities_df=user_raw_df, ftp_w=ftp_w)
    all_analyzed = analyze_user_activities(
        activities_df=user_raw_df,
        user_id=uid_str,
        ftp_w=ftp_w,
        weight_kg=weight_kg,
    )
    weekly_vol = ae.analyze_weekly_volume_and_if(activities_df=user_raw_df, ftp_w=ftp_w)

    all_acts = all_analyzed["activities"]
    now_naive = now_kst.replace(tzinfo=None)
    monday_start = pd.Timestamp(now_naive).normalize() - pd.Timedelta(days=now_naive.weekday())
    if not all_acts.empty and "start_dt" in all_acts.columns:
        this_week_df = all_acts[all_acts["start_dt"] >= monday_start]
        weekly_km = float(this_week_df["distance_km"].sum()) if not this_week_df.empty else 0.0
        weekly_tss = float(this_week_df["est_tss"].sum()) if not this_week_df.empty else 0.0
    else:
        weekly_km = 0.0
        weekly_tss = 0.0

    prev_4w_km = 0.0
    prev_4w_tss = 0.0
    if weekly_vol["has_data"] and not weekly_vol["weekly_df"].empty:
        wdf_hist = weekly_vol["weekly_df"]
        hist_slice = wdf_hist.iloc[:-1].tail(4) if len(wdf_hist) > 1 else wdf_hist.tail(4)
        if not hist_slice.empty:
            prev_4w_km = float(hist_slice["distance_km"].mean())
            prev_4w_tss = float(hist_slice["weekly_tss"].mean())

    weak_domains = st.session_state.get("cached_weak_domains")
    if weak_domains is None:
        weak_domains = ae.analyze_power_profile(
            peaks_w=None, ftp_w=ftp_w, weight_kg=weight_kg, activities_df=user_raw_df
        )["weak_domains"]
        st.session_state["cached_weak_domains"] = weak_domains

    coaching_state = uic.compute_readiness_coaching_state(
        pmc=pmc,
        ftp_w=ftp_w,
        weight_kg=weight_kg,
        weekly_km=weekly_km,
        weekly_tss=weekly_tss,
        prev_4w_km=prev_4w_km,
        prev_4w_tss=prev_4w_tss,
        weak_domains=weak_domains,
        workout_env=active_env_mode,
    )

    display_unit = "tss" if active_unit_mode == "tss" else "km"

    # -----------------------------------------------------------------------
    # 3. 히어로 코칭 헤드라인 & 메인 대시보드 상단 목표 현황 카드
    # -----------------------------------------------------------------------
    uic.render_hero_coaching_banner(coaching_state=coaching_state, unit_mode=display_unit)

    goal_summary = ae.calculate_goal_progress_summary(
        current_weight=weight_kg,
        current_ftp=ftp_w,
        target_weight=u_dict.get("target_weight"),
        target_ftp=u_dict.get("target_ftp"),
        start_weight=u_dict.get("goal_start_weight"),
        start_ftp=u_dict.get("goal_start_ftp"),
    )
    uic.render_goal_status_bento_card(goal_summary)

    cfg_col1, cfg_col2 = st.columns(2, gap="medium")
    with cfg_col1:
        with st.expander("목표 체중 · FTP 설정", expanded=False):
            _render_goal_setting_form(
                users_ws=users_ws,
                user=user,
                form_key="home_goal_setting_form",
            )
    with cfg_col2:
        with st.expander("내 신체 · FTP 프로필 빠른 수정", expanded=False):
            _render_profile_editor_form(
                users_ws=users_ws,
                user=user,
                current_weight=current_weight,
                current_target_weight=current_target_weight,
                bike_weight_kg=bike_weight_kg,
                form_key="home_profile_update_form",
            )

    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)

    # -----------------------------------------------------------------------
    # 4. 메인 2x2 글래스모피즘 벤토 그리드
    # -----------------------------------------------------------------------
    top_col1, top_col2 = st.columns(2, gap="medium")
    with top_col1:
        with st.container(key="bento_card_1"):
            uic.render_readiness_bento_card(
                coaching_state=coaching_state,
                ftp_w=ftp_w,
                unit_mode=display_unit,
            )

    with top_col2:
        rx_source_caption = (
            f"{now_kst.month}월 {now_kst.day}일 기록 기반 처방 · "
            f"{'Strava 연동' if has_strava_token else 'CSV 로컬 기록'} · "
            f"파워는 FTP {ftp_w:.0f}W 기준"
        )
        with st.container(key="bento_card_2"):
            uic.render_workout_card_top(coaching_state)
            with st.container(key="workout_env_toggle"):
                env_c1, env_c2 = st.columns(2, gap="small")
                if env_c1.button("실내", key="env_btn_indoor", width="stretch"):
                    if active_env_mode != "indoor":
                        st.session_state["home_workout_env"] = "indoor"
                        st.rerun()
                if env_c2.button("야외", key="env_btn_outdoor", width="stretch"):
                    if active_env_mode != "outdoor":
                        st.session_state["home_workout_env"] = "outdoor"
                        st.rerun()
            uic.render_workout_card_bottom(
                coaching_state=coaching_state,
                ftp_w=ftp_w,
                weight_kg=weight_kg,
                source_caption=rx_source_caption,
            )

    st.markdown("<div style='height:18px;'></div>", unsafe_allow_html=True)

    cur_wpk = ftp_w / weight_kg if weight_kg > 0 else 0.0
    if goal_summary["has_goals"] and goal_summary["target_wpk"] is not None:
        stepped_target_wpk = float(goal_summary["target_wpk"])
        eff_goal_wt = float(goal_summary["target_weight_kg"])
        eff_goal_ftp = float(goal_summary["target_ftp_w"])
    else:
        base_goal_wpk = float(safe_profile["goal_w_per_kg"])
        if cur_wpk >= base_goal_wpk:
            stepped_target_wpk = round((int(cur_wpk * 2.0) + 1) / 2.0, 2)
        else:
            stepped_target_wpk = base_goal_wpk
        eff_goal_wt = goal_weight_kg
        eff_goal_ftp = ftp_w

    plan_summary = ae.plan_target_training(
        ftp_w=ftp_w,
        weight_kg=weight_kg,
        goal_weight_kg=eff_goal_wt,
        goal_w_per_kg=stepped_target_wpk,
        weak_domains=weak_domains,
    )
    namsan_pred = _sim_mod.predict_climb_comparison(
        course_key="namsan",
        current_ftp=ftp_w,
        current_weight=weight_kg,
        target_ftp=eff_goal_ftp,
        target_weight=eff_goal_wt,
        bike_weight=bike_weight_kg,
    )
    bukak_pred = _sim_mod.predict_climb_comparison(
        course_key="bukak",
        current_ftp=ftp_w,
        current_weight=weight_kg,
        target_ftp=eff_goal_ftp,
        target_weight=eff_goal_wt,
        bike_weight=bike_weight_kg,
    )
    rider_category = _sim_mod.get_coggan_category(cur_wpk)
    latest_activity = all_acts.iloc[0] if not all_acts.empty else None

    bot_col1, bot_col2 = st.columns(2, gap="medium")
    with bot_col1:
        with st.container(key="bento_card_3"):
            uic.render_power_uphill_bento_card(
                ftp_w=ftp_w,
                weight_kg=weight_kg,
                bike_weight_kg=bike_weight_kg,
                category_label=rider_category,
                namsan_res=namsan_pred,
                bukak_res=bukak_pred,
                target_wpk=stepped_target_wpk,
                required_ftp_w=float(plan_summary["required_ftp_current_weight"]),
            )

    with bot_col2:
        with st.container(key="bento_card_4"):
            uic.render_recent_activity_bento_card(
                latest_row=latest_activity,
                has_strava_token=has_strava_token,
            )

    # -----------------------------------------------------------------------
    # 5. 상세 PR 뷰 토글 활성 시 PR 하이라이트 표시
    # -----------------------------------------------------------------------
    if active_unit_mode == "pr":
        st.markdown("<div style='height:18px;'></div>", unsafe_allow_html=True)
        hl = all_analyzed["highlights"]
        pr_cols = st.columns(3)
        with pr_cols[0]:
            ld = hl.get("longest_distance") if isinstance(hl, dict) else None
            ld_name = str(ld.get("name") or "")[:18] if isinstance(ld, dict) else None
            st.metric(
                "최장 거리 PR",
                f"{ld['distance_km']:.1f} km" if isinstance(ld, dict) else "-",
                **build_static_metric_sub_kwargs(ld_name),
            )
        with pr_cols[1]:
            he = hl.get("highest_elevation") if isinstance(hl, dict) else None
            he_name = str(he.get("name") or "")[:18] if isinstance(he, dict) else None
            st.metric(
                "최다 고도 PR",
                f"{he['elevation_gain_m']:,.0f} m" if isinstance(he, dict) else "-",
                **build_static_metric_sub_kwargs(he_name),
            )
        with pr_cols[2]:
            hw = hl.get("highest_w_per_kg") if isinstance(hl, dict) else None
            hw_name = str(hw.get("name") or "")[:18] if isinstance(hw, dict) else None
            st.metric(
                "최고 W/kg PR",
                f"{hw['w_per_kg']:.2f} W/kg" if isinstance(hw, dict) else "파워 없음",
                **build_static_metric_sub_kwargs(hw_name),
            )


def render_view_power(user: dict[str, Any], user_raw_df: pd.DataFrame, embedded: bool = False) -> None:
    """[power] 파워 프로파일: 15초~60분 피크 파워 커브 + 강점/약점 및 라이더 성향 진단."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])
    weight_kg = float(safe_profile["weight_kg"])

    if not embedded:
        uic.render_subpage_glass_header(
            title="파워 프로파일 & 강점·약점 정밀 진단",
            subtitle=f"FTP {ftp_w:.0f}W · 체중 {weight_kg:.1f}kg 기준 15초~60분 지속 파워 분석",
            badge_text=f"{ftp_w / weight_kg:.2f} W/kg",
            icon_name="analysis",
        )

    est_peaks, is_est = ae.estimate_peaks_from_activities(user_raw_df, ftp_w=ftp_w)

    with st.expander("15초~60분 구간별 피크 파워 직접 입력 / 보정", expanded=user_raw_df.empty):
        if is_est:
            st.caption("현재 FTP와 동기화된 활동 파워를 바탕으로 추정치가 자동 입력되어 있습니다. 실제 측정값을 넣으면 즉시 재진단됩니다.")
        with st.container(key="power_peaks_4col"):
            r1 = st.columns(4)
            user_peaks: dict[str, float] = {}
            for dur_key, col_ctx in [
                ("15s", r1[0]),
                ("1m", r1[1]),
                ("2m", r1[2]),
                ("5m", r1[3]),
            ]:
                with col_ctx:
                    user_peaks[dur_key] = float(
                        st.number_input(
                            f"{ae.DURATION_LABELS[dur_key]} (W)",
                            min_value=10.0,
                            max_value=2500.0,
                            value=float(est_peaks[dur_key]),
                            step=5.0,
                            key=f"view_power_peak_{dur_key}",
                        )
                    )
        r2 = st.columns(3)
        for dur_key, col_ctx in [
            ("10m", r2[0]),
            ("20m", r2[1]),
            ("60m", r2[2]),
        ]:
            with col_ctx:
                user_peaks[dur_key] = float(
                    st.number_input(
                        f"{ae.DURATION_LABELS[dur_key]} (W)",
                        min_value=10.0,
                        max_value=2500.0,
                        value=float(est_peaks[dur_key]),
                        step=5.0,
                        key=f"view_power_peak_{dur_key}",
                    )
                )

    profile_result = ae.analyze_power_profile(
        peaks_w=user_peaks,
        ftp_w=ftp_w,
        weight_kg=weight_kg,
        activities_df=user_raw_df,
    )
    st.session_state["cached_weak_domains"] = profile_result["weak_domains"]

    with st.container(border=True):
        st.markdown(f"#### 라이더 성향: **{profile_result['rider_type']}**")
        st.write(_escape_markdown_tilde(profile_result["rider_summary"]))
        c1, c2 = st.columns(2)
        strengths_text = _escape_markdown_tilde(", ".join(profile_result["strengths"])) if profile_result["strengths"] else "균형 발달"
        weaknesses_text = _escape_markdown_tilde(", ".join(profile_result["weaknesses"])) if profile_result["weaknesses"] else "뚜렷한 약점 없음"
        c1.success(f"**강점 영역**: {strengths_text}")
        c2.warning(f"**보강(약점) 영역**: {weaknesses_text}")

    with st.container(border=True):
        prof_chart_df = profile_result["profile_df"][["duration", "현재 W/kg", "Coggan 목표 W/kg"]].melt(
            id_vars=["duration"], var_name="구분", value_name="W/kg"
        )
        prof_chart = (
            alt.Chart(prof_chart_df)
            .mark_line(point=True, strokeWidth=2.6)
            .encode(
                x=alt.X("duration:N", sort=ae.DURATION_ORDER, title="지속 구간"),
                y=alt.Y("W/kg:Q", title="W/kg"),
                color=alt.Color(
                    "구분:N",
                    scale=alt.Scale(domain=["현재 W/kg", "Coggan 목표 W/kg"], range=["#4ADE80", "#818CF8"]),
                ),
                tooltip=["duration:N", "구분:N", alt.Tooltip("W/kg:Q", format=".2f")],
            )
        )
        st.altair_chart(_style_altair_glass_chart(prof_chart, height=260), width="stretch")

    st.dataframe(
        profile_result["profile_df"][
            [
                "구간",
                "영역",
                "현재 파워 (W)",
                "현재 W/kg",
                "Coggan 목표 (W)",
                "Coggan 목표 W/kg",
                "FTP 대비 (%)",
                "표준 밴드 (%)",
                "진단",
            ]
        ],
        width="stretch",
        hide_index=True,
    )


def render_view_load(user: dict[str, Any], user_raw_df: pd.DataFrame, embedded: bool = False) -> None:
    """[load] 체력 & 폼: 최근 90일 CTL(42일)/ATL(7일)/Form 추이 및 W-SUN 주간 강도 분포."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])

    if not embedded:
        uic.render_subpage_glass_header(
            title="체력(CTL) · 피로(ATL) · 컨디션(Form) 분석",
            subtitle="최근 90일 PMC 지수이동평균 부하 추이 및 W-SUN 주간 강도 분포",
            badge_text=f"FTP {ftp_w:.0f}W",
            icon_name="analysis",
        )

    pmc = ae.calculate_pmc_metrics(activities_df=user_raw_df, ftp_w=ftp_w)
    weekly_if = ae.analyze_weekly_volume_and_if(activities_df=user_raw_df, ftp_w=ftp_w)

    if not pmc["has_data"]:
        st.info("동기화된 라이딩 활동이 없습니다. 상단 네비게이션 바의 **데이터 업로드·연동** 또는 **라이딩 로그** 메뉴에서 활동을 먼저 추가해 주세요.")
        return

    safe_load_prescription = _escape_markdown_tilde(pmc["recovery_prescription"])
    if pmc["overreaching_alert"]:
        st.error(f"**[과부하 주의] {pmc['status_label']}** (Form {pmc['current_form']:+.1f}) — {safe_load_prescription}")
    else:
        st.info(f"**{pmc['status_label']}** (Form {pmc['current_form']:+.1f}) — {safe_load_prescription}")

    with st.container(key="load_kpi_4col"):
        m_cols = st.columns(4)
        m_cols[0].metric("체력 (CTL · 42일)", f"{pmc['current_ctl']:.1f}")
        m_cols[1].metric("피로 (ATL · 7일)", f"{pmc['current_atl']:.1f}")
        m_cols[2].metric("당일 Form (TSB)", f"{pmc['current_form']:+.1f}")
        if weekly_if["has_data"] and weekly_if["latest_week"]:
            lw = weekly_if["latest_week"]
            raw_tss_pct = lw.get("tss_vs_4w_pct")
            if pd.notna(raw_tss_pct):
                tss_delta_kw = build_metric_delta_kwargs(
                    float(raw_tss_pct),
                    precision=1,
                    unit="%",
                    context="4주 평균 대비",
                    zero_text="- (4주 평균과 동일)",
                )
            elif len(weekly_if.get("weekly_df", [])) <= 1:
                tss_delta_kw = build_static_metric_sub_kwargs("기준 주차")
            elif float(lw.get("weekly_tss", 0.0)) > 0.0 and float(lw.get("prev_4w_tss_avg", 0.0)) == 0.0:
                tss_delta_kw = build_metric_delta_kwargs(
                    float(lw["weekly_tss"]),
                    precision=0,
                    unit=" TSS",
                    context="직전 4주 휴식 대비",
                )
            else:
                tss_delta_kw = build_static_metric_sub_kwargs("- (변동 없음)")
            m_cols[3].metric("최근 주간 TSS", f"{lw['weekly_tss']:.0f}", **tss_delta_kw)
        else:
            m_cols[3].metric("최근 주간 TSS", "-")

    # 최근 90일 PMC 멀티라인 차트
    with st.container(border=True):
        st.caption("최근 90일 EMA CTL(42일) · ATL(7일) · Form(전일 CTL - 전일 ATL) · 코랄 점선: -30 과부하 경계")
        pmc_melt = pmc["pmc_90d"][["date", "ctl", "atl", "form"]].rename(
            columns={"ctl": "체력 (CTL)", "atl": "피로 (ATL)", "form": "Form (TSB)"}
        ).melt(id_vars=["date"], var_name="지표", value_name="값")
        base_lines = (
            alt.Chart(pmc_melt)
            .mark_line(strokeWidth=2.3)
            .encode(
                x=alt.X("date:T", title="날짜"),
                y=alt.Y("값:Q", title="지수"),
                color=alt.Color(
                    "지표:N",
                    scale=alt.Scale(
                        domain=["체력 (CTL)", "피로 (ATL)", "Form (TSB)"],
                        range=["#34D399", "#FB7185", "#FBBF24"],
                    ),
                ),
                tooltip=[
                    alt.Tooltip("date:T", title="날짜", format="%Y-%m-%d"),
                    alt.Tooltip("지표:N", title="지표"),
                    alt.Tooltip("값:Q", title="수치", format=".1f"),
                ],
            )
        )
        zero_rule = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(strokeDash=[4, 4], color="#94A3B8").encode(y="y:Q")
        danger_rule = alt.Chart(pd.DataFrame({"y": [-30]})).mark_rule(strokeDash=[3, 3], color="#FB7185").encode(y="y:Q")
        st.altair_chart(_style_altair_glass_chart(base_lines + zero_rule + danger_rule, height=285), width="stretch")

    # 주간(W-SUN) IF 강도 누적 막대 그래프
    if weekly_if["has_data"] and not weekly_if["weekly_df"].empty:
        with st.container(border=True):
            st.markdown("#### 주간(W-SUN) IF 강도 분포 및 볼륨 증감")
            ov = weekly_if["overall_intensity"]
            st.caption(
                f"누적 강도 비율 — 저강도(IF<0.75): **{ov['low_pct']:.1f}%** · "
                f"중강도(0.75~0.85): **{ov['mid_pct']:.1f}%** · 고강도(IF>0.85): **{ov['high_pct']:.1f}%**"
            )
            wdf = weekly_if["weekly_df"].tail(12).copy()
            intensity_melt = wdf[["week_label", "low_h", "mid_h", "high_h"]].rename(
                columns={
                    "low_h": "저강도 (IF<0.75)",
                    "mid_h": "중강도 (0.75~0.85)",
                    "high_h": "고강도 (IF>0.85)",
                }
            ).melt(id_vars=["week_label"], var_name="강도 구간", value_name="시간(h)")
            stacked_bar = (
                alt.Chart(intensity_melt)
                .mark_bar(cornerRadiusTopLeft=3, cornerRadiusTopRight=3)
                .encode(
                    x=alt.X("week_label:N", title="주 마감일 (일요일)", sort=None),
                    y=alt.Y("시간(h):Q", title="주행시간 (h)"),
                    color=alt.Color(
                        "강도 구간:N",
                        scale=alt.Scale(
                            domain=["저강도 (IF<0.75)", "중강도 (0.75~0.85)", "고강도 (IF>0.85)"],
                            range=["#818CF8", "#FBBF24", "#FB7185"],
                        ),
                    ),
                    tooltip=[
                        alt.Tooltip("week_label:N", title="주 마감일"),
                        alt.Tooltip("강도 구간:N", title="강도"),
                        alt.Tooltip("시간(h):Q", title="시간(h)", format=".2f"),
                    ],
                )
            )
            st.altair_chart(_style_altair_glass_chart(stacked_bar, height=245), width="stretch")


def render_view_analysis(user: dict[str, Any], user_raw_df: pd.DataFrame) -> None:
    """[analysis] 파워·부하 통합 분석 뷰: 훈련 부하(PMC)와 파워 프로파일 진단을 서브 토글로 전환한다."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])
    weight_kg = float(safe_profile["weight_kg"])

    uic.render_subpage_glass_header(
        title="파워 프로파일 & 훈련 부하 분석",
        subtitle="90일 PMC(CTL · ATL · TSB) 시계열 추이, 주간 IF 분포 및 15초~60분 피크 파워 정밀 진단",
        badge_text=f"FTP {ftp_w:.0f}W · {ftp_w / weight_kg:.2f} W/kg",
        icon_name="analysis",
    )

    if "analysis_sub_tab" not in st.session_state:
        st.session_state["analysis_sub_tab"] = "load"
    sub_tab = str(st.session_state.get("analysis_sub_tab", "load"))

    with st.container(key="analysis_sub_toggle"):
        sw_c1, sw_c2 = st.columns(2, gap="small")
        if sw_c1.button(
            "훈련 부하 · 폼 (PMC)",
            key="btn_analysis_tab_load",
            type="primary" if sub_tab == "load" else "secondary",
            width="stretch",
        ):
            st.session_state["analysis_sub_tab"] = "load"
            st.rerun()
        if sw_c2.button(
            "파워 프로파일 진단",
            key="btn_analysis_tab_power",
            type="primary" if sub_tab == "power" else "secondary",
            width="stretch",
        ):
            st.session_state["analysis_sub_tab"] = "power"
            st.rerun()

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)
    if sub_tab == "power":
        render_view_power(user=user, user_raw_df=user_raw_df, embedded=True)
    else:
        render_view_load(user=user, user_raw_df=user_raw_df, embedded=True)


def render_view_sim(user: dict[str, Any], bike_weight_kg: float) -> None:
    """[sim] W/kg 시뮬레이터: simulator_module.render_wkg_simulator 직접 호출."""
    user_ftp = user.get("ftp_w") if isinstance(user, dict) else None
    if user_ftp is None and isinstance(user, dict):
        user_ftp = user.get("ftp")
    user_weight = user.get("weight_kg") if isinstance(user, dict) else None
    if user_weight is None and isinstance(user, dict):
        user_weight = user.get("weight")
    goal_weight = user.get("target_weight") if isinstance(user, dict) else None
    if goal_weight is None and isinstance(user, dict):
        goal_weight = user.get("target_weight_kg")
    if goal_weight is None and isinstance(user, dict):
        goal_weight = user.get("goal_weight_kg")
    goal_ftp = user.get("target_ftp") if isinstance(user, dict) else None

    render_wkg_simulator(
        current_ftp=user_ftp,
        current_weight=user_weight,
        bike_weight=bike_weight_kg,
        default_goal_weight=goal_weight if goal_weight else 67.0,
        default_goal_ftp=goal_ftp,
    )


def render_view_zones(user: dict[str, Any], user_raw_df: pd.DataFrame) -> None:
    """[zones] 훈련 처방 & 존: 목표 W/kg 역산 + 맞춤형 인터벌 블록 + 테이퍼링 + Coggan 7존 표."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])
    weight_kg = float(safe_profile["weight_kg"])

    uic.render_subpage_glass_header(
        title="맞춤형 훈련 처방 & Coggan 7존 · Sweet Spot",
        subtitle=f"라이더 FTP {ftp_w:.0f}W · 체중 {weight_kg:.1f}kg 기준 목표 파워비 역산 및 약점 보강 인터벌",
        badge_text=f"{ftp_w / weight_kg:.2f} W/kg",
        icon_name="zones",
    )

    with st.container(border=True):
        cfg_col1, cfg_col2 = st.columns(2)
        with cfg_col1:
            goal_weight = st.number_input(
                "목표 체중 (kg)",
                min_value=35.0,
                max_value=160.0,
                value=float(safe_profile["goal_weight_kg"]),
                step=0.1,
                key="zones_goal_weight",
            )
        with cfg_col2:
            goal_wpk = st.number_input(
                "목표 W/kg",
                min_value=1.50,
                max_value=7.00,
                value=float(safe_profile["goal_w_per_kg"]),
                step=0.05,
                format="%.2f",
                key="zones_goal_wpk",
            )

    weak_domains = st.session_state.get("cached_weak_domains")
    if weak_domains is None:
        weak_domains = ae.analyze_power_profile(
            peaks_w=None, ftp_w=ftp_w, weight_kg=weight_kg, activities_df=user_raw_df
        )["weak_domains"]

    plan = ae.plan_target_training(
        ftp_w=ftp_w,
        weight_kg=weight_kg,
        goal_weight_kg=goal_weight,
        goal_w_per_kg=goal_wpk,
        weak_domains=weak_domains,
    )
    zones_df = ae.get_coggan_zones(ftp_w=ftp_w, weight_kg=weight_kg)

    p_cols = st.columns(3)
    delta_cur_w = float(plan["delta_watts_current_weight"])
    p_cols[0].metric(
        f"현재 체중({weight_kg:.1f}kg) 필요 FTP",
        f"{plan['required_ftp_current_weight']:.1f} W",
        **build_metric_delta_kwargs(
            delta_cur_w,
            precision=1,
            unit=" W",
            context="추가 필요" if round(delta_cur_w, 1) > 0 else "여유",
            inverse=True,
            zero_text="- (현재 FTP와 동일)",
        ),
    )
    delta_goal_w = float(plan["delta_watts_goal_weight"])
    p_cols[1].metric(
        f"목표 체중({goal_weight:.1f}kg) 필요 FTP",
        f"{plan['required_ftp_goal_weight']:.1f} W",
        **build_metric_delta_kwargs(
            delta_goal_w,
            precision=1,
            unit=" W",
            context=f"체중 반영 시 {plan['wpk_by_weight_loss_only']:.2f} W/kg",
            inverse=True,
            zero_text=f"- (체중만으로 {plan['wpk_by_weight_loss_only']:.2f} W/kg 달성)",
        ),
    )
    p_cols[2].metric(
        "Z2 유산소 상한선 (75% FTP)",
        f"{plan['z2_upper_w']} W",
        **build_static_metric_sub_kwargs(f"권장 {plan['z2_lower_w']} ~ {plan['z2_upper_w']} W"),
    )

    st.markdown("#### 맞춤형 인터벌 블록 처방")
    for block in plan["recommended_blocks"]:
        with st.container(border=True):
            st.markdown(
                f"**{_escape_markdown_tilde(block['title'])}** · "
                f"`{block['frequency']}` ({_escape_markdown_tilde(block['target_domain'])})"
            )
            st.markdown(f"- **처방**: {_escape_markdown_tilde(block['protocol'])}")
            st.caption(_escape_markdown_tilde(block["purpose"]))

    with st.expander(r"목표일 2주 전 테이퍼링 가이드 (볼륨 41\~60% 축소 · 강도 유지)", expanded=False):
        taper = plan["tapering_guide"]
        st.markdown(f"- {_escape_markdown_tilde(taper['week_minus_2'])}")
        st.markdown(f"- {_escape_markdown_tilde(taper['week_minus_1'])}")

    st.markdown(f"#### Coggan 7존 + Sweet Spot 영역표 (FTP {ftp_w:.0f}W / {weight_kg:.1f}kg)")
    st.dataframe(zones_df, width="stretch", hide_index=True)


def render_view_logs(
    worksheets: dict[str, Any],
    user: dict[str, Any],
    user_raw_df: pd.DataFrame,
    token_record: dict[str, Any] | None,
    auth_url: str,
    client_id: str,
    client_secret: str,
) -> None:
    """[logs] 라이딩 로그: Strava 동기화 버튼 + 업힐/키워드/유형 필터링된 활동 내역 테이블."""
    safe_profile = ae.extract_safe_user_profile(user)
    ftp_w = float(safe_profile["ftp_w"])
    weight_kg = float(safe_profile["weight_kg"])

    uic.render_subpage_glass_header(
        title="라이딩 로그 & 업힐 코스 검색",
        subtitle="Strava 동기화 및 CSV 업로드로 저장된 본인 라이딩 기록을 기간·업힐·유형별로 조회합니다",
        badge_text=f"총 {len(user_raw_df) if user_raw_df is not None else 0}건",
        icon_name="logs",
    )

    # 상단 Strava 동기화 액션 바
    with st.container(border=True):
        if token_record:
            s_col1, s_col2 = st.columns([1.4, 1.6])
            with s_col1:
                max_pages = st.selectbox(
                    "Strava 동기화 범위",
                    options=[1, 3, 5, 10],
                    index=1,
                    format_func=lambda p: f"최근 최대 {p * 100}개 활동 확인",
                    key="logs_sync_max_pages",
                )
                sync_profile_logs = st.checkbox(
                    "Strava 프로필 체중·FTP도 함께 반영",
                    value=False,
                    key="logs_sync_athlete_profile",
                )
            with s_col2:
                st.markdown("<div class='desktop-align-spacer'></div>", unsafe_allow_html=True)
                if st.button("Strava 라이딩 즉시 동기화", width="stretch", type="primary", key="logs_sync_btn"):
                    with st.spinner("Strava 라이딩 데이터를 불러오는 중..."):
                        try:
                            sync_result = sync_strava_activities(
                                tokens_ws=worksheets["tokens"],
                                activities_ws=worksheets["activities"],
                                user_id=user["user_id"],
                                client_id=client_id,
                                client_secret=client_secret,
                                max_pages=int(max_pages),
                                per_page=100,
                                users_ws=worksheets["users"],
                                sync_athlete_profile=bool(sync_profile_logs),
                            )
                            prof_note = " · 프로필 체중/FTP 동기화됨" if sync_result.get("profile_updated") else ""
                            st.session_state["flash_success"] = (
                                f"동기화 완료: 신규 라이딩 {sync_result['added']}건 추가 "
                                f"(중복 건너뜀 {sync_result['skipped_duplicate']}건, "
                                f"비라이딩 제외 {sync_result['skipped_non_ride']}건{prof_note})"
                            )
                            st.session_state["dashboard_refreshed_at"] = datetime.now(uic.KST_TZ).strftime(
                                "%Y-%m-%d %H:%M"
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"활동 동기화 실패: {_format_friendly_operational_error(exc)}")
        else:
            st.warning(
                "아직 Strava 계정이 연동되지 않았습니다. 아래 버튼으로 연동하거나 상단 네비게이션 바의 "
                "**데이터 업로드·연동** 메뉴에서 CSV 파일을 업로드해 기록을 추가할 수 있습니다."
            )
            st.link_button("Connect with Strava", auth_url, width="stretch", type="primary")

    if user_raw_df is None or user_raw_df.empty:
        st.info(
            "저장된 라이딩 활동이 없습니다. 위 **Strava 연동·동기화** 또는 상단 네비게이션 바의 "
            "**데이터 업로드·연동** 메뉴를 이용해 주세요."
        )
        return

    with st.container(border=True):
        f_row1 = st.columns([1.1, 1.5, 1.4])
        with f_row1[0]:
            period_label = st.selectbox(
                "분석 기간",
                options=["최근 7일", "최근 30일", "최근 90일", "올해", "전체"],
                index=4,
                key="logs_period_select",
            )
        with f_row1[1]:
            search_keyword = st.text_input(
                "라이딩명 / 코스 키워드 검색",
                placeholder="예: 남산, 북악, 한강, 구룡령...",
                key="logs_keyword_input",
            )
        with f_row1[2]:
            uphill_mode = st.selectbox(
                "업힐 코스 필터",
                options=["전체 라이딩"] + UPHILL_PRESET_OPTIONS,
                index=0,
                key="logs_uphill_filter",
            )

        selected_styles = st.multiselect(
            "라이딩 유형 필터",
            options=RIDE_STYLE_ORDER,
            default=RIDE_STYLE_ORDER,
            key="logs_style_multiselect",
        )

    period_df = filter_activities_by_period(user_raw_df, period_label)
    analyzed = analyze_user_activities(
        activities_df=period_df,
        user_id=user["user_id"],
        ftp_w=ftp_w,
        weight_kg=weight_kg,
    )["activities"]

    if uphill_mode != "전체 라이딩":
        analyzed = extract_uphill_activities(
            analyzed_df=analyzed,
            preset_keyword=uphill_mode,
            custom_keyword=search_keyword,
        )
        filtered_df = filter_analyzed_activities(analyzed, keyword="", ride_styles=selected_styles)
    else:
        filtered_df = filter_analyzed_activities(analyzed, keyword=search_keyword, ride_styles=selected_styles)

    if filtered_df.empty:
        st.warning("선택한 조건에 일치하는 라이딩 기록이 없습니다.")
        return

    f_dist = float(filtered_df["distance_km"].sum())
    f_elev = float(filtered_df["elevation_gain_m"].sum())
    f_time = float(filtered_df["moving_time_h"].sum())
    f_speed = f_dist / f_time if f_time > 0.0 else 0.0
    valid_wpk = filtered_df["w_per_kg"].dropna()
    f_wpk = float(valid_wpk.mean()) if not valid_wpk.empty else 0.0

    with st.container(key="logs_kpi_4col"):
        k_cols = st.columns(4)
        k_cols[0].metric("필터된 라이딩", f"{len(filtered_df)}회")
        k_cols[1].metric("총 거리", f"{f_dist:,.1f} km")
        k_cols[2].metric("총 획득고도", f"{f_elev:,.0f} m")
        k_cols[3].metric("평균 평속 / W/kg", f"{f_speed:.1f} km/h · {f_wpk:.2f}" if f_wpk > 0 else f"{f_speed:.1f} km/h")

    display_df = filtered_df[
        [
            "start_date_local",
            "name",
            "ride_style",
            "distance_km",
            "elevation_gain_m",
            "elev_per_km",
            "avg_speed_kmh",
            "effective_watts",
            "w_per_kg",
            "est_tss",
        ]
    ].copy()
    display_df["start_date_local"] = (
        display_df["start_date_local"]
        .astype(str)
        .str.replace("T", " ", regex=False)
        .str.replace("Z", "", regex=False)
        .str.slice(0, 16)
    )
    display_df = display_df.rename(
        columns={
            "start_date_local": "날짜",
            "name": "라이딩명",
            "ride_style": "유형",
            "distance_km": "거리(km)",
            "elevation_gain_m": "고도(m)",
            "elev_per_km": "m/km",
            "avg_speed_kmh": "평속(km/h)",
            "effective_watts": "유효파워(W)",
            "w_per_kg": "W/kg",
            "est_tss": "추정 TSS",
        }
    )
    st.dataframe(display_df, width="stretch", hide_index=True)


def render_view_sync(
    worksheets: dict[str, Any],
    user: dict[str, Any],
    user_raw_df: pd.DataFrame,
    token_record: dict[str, Any] | None,
    auth_url: str,
    oauth_debug: dict[str, Any],
    redirect_info: dict[str, Any],
    client_id: str,
    client_secret: str,
    current_weight: float,
    current_target_weight: float,
    bike_weight_kg: float,
    is_admin: bool,
    cookie_manager: Any | None = None,
) -> None:
    """[sync] 데이터 업로드·연동 뷰: CSV 파일 업로드, Strava OAuth 연동·동기화·삭제, 프로필 설정 및 로그아웃."""
    current_user_id = str(user.get("user_id", "")).strip()
    user_ftp = float(user.get("ftp_w", 225.0) or 225.0)
    role_text = "관리자" if is_admin else "일반 회원"

    uic.render_subpage_glass_header(
        title="데이터 업로드 · Strava 연동 · 계정 설정",
        subtitle=(
            f"{user['nickname']} (@{user['username']}) · 권한: {role_text} · "
            f"FTP {user_ftp:.0f}W · 체중 {current_weight:.1f}kg"
        ),
        badge_text="Strava 연동됨" if token_record else "Strava 미연동",
        icon_name="sync",
    )

    # 1. CSV 업로드 패널 (Garmin / Zwift / MyWhoosh)
    st.session_state["csv_panel_open"] = False
    render_csv_upload_panel(
        activities_ws=worksheets["activities"],
        user=user,
        ftp_w=user_ftp,
        existing_user_activities_df=user_raw_df,
        read_latest_activities_fn=lambda ws: read_worksheet_df(
            ws, WORKSHEET_SCHEMAS["activities"], use_cache=False
        ),
        clear_cache_fn=clear_sheets_cache,
        format_error_fn=_format_friendly_operational_error,
        expanded=True,
    )

    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)

    # 2. Strava OAuth 연동 · 동기화 · 설정 점검 · 연동 해제
    with st.container(border=True):
        st.markdown("##### Strava 계정 연동 및 활동 동기화")
        if oauth_debug["host_mismatch"] or not redirect_info["is_valid"]:
            st.warning(
                "Strava `redirect_uri` 도메인 설정을 확인해 주세요. "
                "아래 **Strava 연동 설정 점검**에서 일치 여부를 확인할 수 있습니다."
            )

        if token_record:
            kst_tz = timezone(timedelta(hours=9))
            expires_dt = datetime.fromtimestamp(token_record["expires_at"], tz=kst_tz).strftime("%Y-%m-%d %H:%M KST")
            st.success(f"Strava 연동됨 (Athlete ID: {token_record['strava_athlete_id']}) · 토큰 만료 예정: {expires_dt}")

            sc1, sc2, sc3 = st.columns([1.3, 1.3, 1.1])
            with sc1:
                max_pages = st.selectbox(
                    "동기화 조회 범위",
                    options=[1, 3, 5, 10],
                    index=1,
                    format_func=lambda p: f"최대 최근 {p * 100}개 활동 확인",
                    key="sync_view_max_pages",
                )
                sync_profile_opt = st.checkbox(
                    "Strava 프로필 체중·FTP도 함께 반영",
                    value=False,
                    key="sync_view_athlete_profile",
                )
            with sc2:
                st.markdown("<div class='desktop-align-spacer'></div>", unsafe_allow_html=True)
                if st.button("Strava 라이딩 동기화", width="stretch", type="primary", key="sync_view_btn"):
                    with st.spinner("Strava 라이딩 데이터를 불러오는 중..."):
                        try:
                            sync_result = sync_strava_activities(
                                tokens_ws=worksheets["tokens"],
                                activities_ws=worksheets["activities"],
                                user_id=current_user_id,
                                client_id=client_id,
                                client_secret=client_secret,
                                max_pages=int(max_pages),
                                per_page=100,
                                users_ws=worksheets["users"],
                                sync_athlete_profile=bool(sync_profile_opt),
                            )
                            prof_note = " · 프로필 체중/FTP 동기화됨" if sync_result.get("profile_updated") else ""
                            st.session_state["flash_success"] = (
                                f"동기화 완료: 신규 라이딩 {sync_result['added']}건 추가 "
                                f"(중복 건너뜀 {sync_result['skipped_duplicate']}건, "
                                f"비라이딩 제외 {sync_result['skipped_non_ride']}건{prof_note})"
                            )
                            st.session_state["dashboard_refreshed_at"] = datetime.now(uic.KST_TZ).strftime(
                                "%Y-%m-%d %H:%M"
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(f"활동 동기화 실패: {_format_friendly_operational_error(exc)}")
            with sc3:
                st.markdown("<div class='desktop-align-spacer'></div>", unsafe_allow_html=True)
                st.link_button("Connect with Strava (재연동)", auth_url, width="stretch")
        else:
            st.warning("아직 Strava 계정이 연동되지 않았습니다.")
            st.link_button("Connect with Strava", auth_url, width="stretch", type="primary")

        with st.expander(
            "Strava 연동 설정 점검 (오류 시 확인)",
            expanded=bool(oauth_debug["host_mismatch"] or not redirect_info["is_valid"]),
        ):
            for warn_msg in oauth_debug["warnings"]:
                st.warning(warn_msg)
            st.caption("1) Streamlit Secrets `[strava] redirect_uri` (정규화 적용값)")
            st.code(oauth_debug["redirect_uri"] or "(미설정)", language="text")
            st.caption("2) Strava API 설정 `Authorization Callback Domain` 입력값")
            st.code(oauth_debug["callback_domain"] or "(확인 불가)", language="text")
            st.caption("3) 생성된 Strava Authorize URL (`state` 마스킹됨)")
            st.code(oauth_debug["masked_auth_url"], language="text")

        with st.expander("Strava 연동 해제 및 내 데이터 삭제", expanded=False):
            st.caption(
                "Strava 연동 권한을 해제하고, 이 앱에 저장된 본인의 Strava 토큰 및 모든 라이딩 기록을 영구 삭제합니다. "
                "(다른 회원의 데이터에는 영향이 없습니다.)"
            )
            confirm_delete = st.checkbox(
                "내 Strava 토큰과 저장된 라이딩 기록을 모두 삭제하는 것에 동의합니다.",
                key="confirm_delete_strava_data",
            )
            if st.button(
                "연동 해제 및 내 데이터 즉시 삭제",
                width="stretch",
                disabled=not confirm_delete,
                key="btn_disconnect_delete_strava",
            ):
                with st.spinner("Strava 연동 해제 및 본인 데이터 삭제 중..."):
                    try:
                        del_res = disconnect_strava_and_delete_user_data(
                            tokens_ws=worksheets["tokens"],
                            activities_ws=worksheets["activities"],
                            user_id=current_user_id,
                        )
                        st.session_state["flash_success"] = (
                            f"Strava 연동 해제 및 데이터 삭제가 완료되었습니다. "
                            f"(토큰 {del_res['deleted_tokens']}건, 활동 기록 {del_res['deleted_activities']}건 삭제)"
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"데이터 삭제 중 오류가 발생했습니다: {_format_friendly_operational_error(exc)}")

    st.markdown("<div style='height:12px;'></div>", unsafe_allow_html=True)

    # 3. 목표 체중 · FTP 설정, 내 신체 · FTP 프로필 수정 및 계정 로그아웃
    col_goal, col_prof = st.columns(2, gap="medium")
    with col_goal:
        st.markdown("##### 목표 체중 · FTP 설정")
        _render_goal_setting_form(
            users_ws=worksheets["users"],
            user=user,
            form_key="sync_view_goal_setting_form",
        )
    with col_prof:
        st.markdown("##### 내 신체 · FTP 프로필 설정")
        _render_profile_editor_form(
            users_ws=worksheets["users"],
            user=user,
            current_weight=current_weight,
            current_target_weight=current_target_weight,
            bike_weight_kg=bike_weight_kg,
            form_key="sync_view_profile_update_form",
        )
    st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)
    with st.container(border=True):
        st.markdown("##### 세션 관리")
        st.caption(
            f"현재 로그인 계정: **{user['nickname']}** (`{user['username']}`) — "
            "공용 기기 사용 후에는 로그아웃해 세션을 안전하게 종료하세요."
        )
        if st.button("로그아웃", width="stretch", key="sync_view_logout_btn"):
            # 1) sessions 탭에서 현재 쿠키 토큰 행 삭제
            current_token = _get_auth_cookie(cookie_manager) or st.session_state.get("current_auth_token")
            if current_token:
                try:
                    sessions_ws = _get_or_create_sessions_worksheet(worksheets.get("sessions"))
                    delete_session_from_sheet(str(current_token), sessions_ws=sessions_ws)
                except Exception as exc:
                    logger.warning("로그아웃 중 sessions 행 삭제 경고: %s", exc)
            # 2) 브라우저 쿠키 auth_token 삭제 예약 (st.rerun 후 로그인 화면 렌더 시 확실히 실행)
            st.session_state.pop("pending_cookie_set", None)
            st.session_state["pending_cookie_delete"] = True
            # 3) 세션 로그인 정보 및 auto_login_checked 초기화 후 재실행
            _clear_logged_in_session(reset_auto_login=True)
            st.rerun()


def render_view_admin(
    worksheets: dict[str, Any],
    user: dict[str, Any],
    users_df: pd.DataFrame,
    raw_activities_df: pd.DataFrame,
) -> None:
    """[admin] 관리자 전용 회원 관리 뷰: 가입자 현황, Strava 연동 매칭, 권한 변경, 비밀번호 초기화, 강퇴."""
    _ = users_df
    if not is_admin_user(user):
        st.error("관리자 권한이 필요한 메뉴입니다.")
        return

    uic.render_subpage_glass_header(
        title="관리자 · 가입 회원 관리",
        subtitle="Google Sheets users·tokens 탭을 user_id 기준으로 매칭해 연동 현황 확인 및 권한·강퇴를 관리합니다",
        badge_text="Admin Console",
        icon_name="admin",
    )

    _, refresh_col = st.columns([3.3, 1.0])
    with refresh_col:
        if st.button("회원 목록 새로고침", width="stretch", key="admin_refresh_members_btn"):
            clear_admin_members_cache()
            st.rerun()

    admin_usernames_key = tuple(sorted(get_configured_admin_usernames()))
    members_df = load_admin_members_with_strava_cached(
        worksheets["users"],
        worksheets["tokens"],
        admin_usernames_key=admin_usernames_key,
    )

    if members_df.empty:
        st.info("가입된 회원이 없습니다.")
        return

    # 회원별 누적 동기화 활동 건수 집계 (강퇴 안내용, 상세 활동/생체 원문 미노출)
    if not raw_activities_df.empty:
        activity_counts = (
            raw_activities_df["user_id"]
            .astype(str)
            .str.strip()
            .value_counts()
            .to_dict()
        )
    else:
        activity_counts = {}

    members_df = members_df.copy()
    members_df["activity_count"] = members_df["user_id"].map(lambda uid: int(activity_counts.get(str(uid), 0)))

    total_members = len(members_df)
    linked_count = int(members_df["strava_linked"].sum())
    unlinked_count = total_members - linked_count

    metric_cols = st.columns(3)
    metric_cols[0].metric("전체 가입 회원 수", f"{total_members}명")
    metric_cols[1].metric("Strava 연동 완료 수", f"{linked_count}명")
    metric_cols[2].metric("미연동 회원 수", f"{unlinked_count}명")

    with st.container(border=True):
        st.markdown("#### 가입 회원 목록")
        f_cols = st.columns([1.8, 1.0, 1.0])
        search_q = f_cols[0].text_input(
            "회원 검색 (아이디/닉네임)",
            placeholder="예: kim, 라이더",
            key="admin_member_search",
        ).strip().lower()
        role_filter = f_cols[1].selectbox(
            "권한 필터",
            options=["전체", "관리자", "일반 회원"],
            key="admin_role_filter",
        )
        link_filter = f_cols[2].selectbox(
            "Strava 연동",
            options=["전체", "연동됨", "미연동"],
            key="admin_link_filter",
        )

        filtered_df = members_df.copy()
        if search_q:
            mask_q = (
                filtered_df["username"].str.lower().str.contains(search_q, na=False, regex=False)
                | filtered_df["nickname"].str.lower().str.contains(search_q, na=False, regex=False)
            )
            filtered_df = filtered_df[mask_q]
        if role_filter == "관리자":
            filtered_df = filtered_df[filtered_df["role_effective"] == "admin"]
        elif role_filter == "일반 회원":
            filtered_df = filtered_df[filtered_df["role_effective"] != "admin"]
        if link_filter == "연동됨":
            filtered_df = filtered_df[filtered_df["strava_linked"]]
        elif link_filter == "미연동":
            filtered_df = filtered_df[~filtered_df["strava_linked"]]

        display_members = filtered_df[
            ["username", "nickname", "strava_status", "ftp_w", "weight_kg", "role_label", "status_label"]
        ].rename(
            columns={
                "username": "아이디",
                "nickname": "닉네임",
                "strava_status": "Strava 연동",
                "ftp_w": "FTP",
                "weight_kg": "체중",
                "role_label": "권한",
                "status_label": "계정 상태",
            }
        )
        st.dataframe(display_members, width="stretch", hide_index=True)

    member_records = members_df.to_dict(orient="records")
    current_user_id = str(user["user_id"]).strip()
    all_member_options = [
        f"{rec['nickname']} (@{rec['username']}) — {rec['role_label']} · {rec['strava_status']}"
        for rec in member_records
    ]
    option_to_rec = dict(zip(all_member_options, member_records))

    # 유저별 활성 세션 현황 및 행별 강제 로그아웃 테이블
    st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)
    with st.container(border=True, key="admin_session_table"):
        st.markdown("#### 활성 세션 및 강제 로그아웃 관리")
        st.caption("sessions 탭 기준으로 유저별 활성 자동 로그인 세션을 확인하고 즉시 종료합니다.")

        admin_logout_flash = st.session_state.pop("admin_logout_flash", None)
        if admin_logout_flash:
            st.success(admin_logout_flash)

        ws_sessions = _get_or_create_sessions_worksheet(worksheets.get("sessions"))
        try:
            active_session_counts = get_active_session_counts(ws_sessions)
        except Exception as exc:
            logger.warning("활성 세션 개수 조회 실패: %s", exc)
            st.warning(f"활성 세션 정보를 불러오지 못했습니다: {_format_friendly_operational_error(exc)}")
            active_session_counts = {}

        # 상단 헤더 행 (모바일 넘침 방지를 위한 4열 비율)
        hdr_cols = _columns_centered([2.2, 1.3, 1.3, 1.8])
        hdr_cols[0].markdown("**아이디**")
        hdr_cols[1].markdown("**상태**")
        hdr_cols[2].markdown("**활성 세션**")
        hdr_cols[3].markdown("**관리**")
        st.divider()

        for idx, rec in enumerate(member_records):
            uid = str(rec["user_id"]).strip()
            uname = str(rec["username"]).strip()
            status_text = "차단됨" if is_user_banned(rec.get("status_code")) else "정상"
            active_cnt = int(active_session_counts.get(uid, 0))

            row_cols = _columns_centered([2.2, 1.3, 1.3, 1.8])
            row_cols[0].markdown(f"`{uname}`")
            row_cols[1].markdown(status_text)
            row_cols[2].markdown(f"{active_cnt}개")

            with row_cols[3]:
                if uid == current_user_id:
                    st.button(
                        "본인 계정",
                        key=f"force_logout_{uid}",
                        disabled=True,
                        width="stretch",
                    )
                elif active_cnt == 0:
                    st.button(
                        "강제 로그아웃",
                        key=f"force_logout_{uid}",
                        type="secondary",
                        disabled=True,
                        width="stretch",
                    )
                else:
                    if st.button(
                        "강제 로그아웃",
                        key=f"force_logout_{uid}",
                        type="primary",
                        width="stretch",
                    ):
                        try:
                            deleted = revoke_all_sessions_for_user(ws_sessions, uid)
                            st.session_state["admin_logout_flash"] = (
                                f"{uid} 계정의 활성 세션 {deleted}개를 삭제했습니다."
                            )
                            st.rerun()
                        except Exception as exc:
                            st.error(
                                f"강제 로그아웃 처리 중 오류가 발생했습니다: {_format_friendly_operational_error(exc)}"
                            )

            if idx < len(member_records) - 1:
                st.divider()

    st.markdown("<div style='height:10px;'></div>", unsafe_allow_html=True)
    with st.expander("회원 강퇴 및 데이터 영구 삭제", expanded=True):
        expel_candidates = [rec for rec in member_records if rec["user_id"] != current_user_id]
        if not expel_candidates:
            st.info("강퇴할 수 있는 다른 가입 회원이 없습니다. (본인 계정은 강퇴할 수 없습니다.)")
        else:
            expel_labels = [
                f"{rec['nickname']} (@{rec['username']}) · {rec['strava_status']} · {rec['role_label']} · 활동 {rec['activity_count']}건"
                for rec in expel_candidates
            ]
            expel_map = dict(zip(expel_labels, expel_candidates))
            selected_expel_label = st.selectbox(
                "강퇴 대상 회원 선택",
                options=expel_labels,
                key="admin_expel_target_select",
            )
            target_rec = expel_map[selected_expel_label]

            st.warning(
                f"**주의**: `{target_rec['username']}` ({target_rec['nickname']}) 회원을 강퇴하면 "
                f"계정(`users`), Strava OAuth 토큰(`tokens`, 원격 해제 시도), "
                f"동기화된 라이딩 활동 {target_rec['activity_count']}건(`activities`)이 모두 영구 삭제되며 복구할 수 없습니다."
            )

            target_uid_key = target_rec["user_id"]
            confirm_expel_check = st.checkbox(
                f"`{target_rec['username']}` 회원의 계정 및 모든 저장 데이터를 영구 삭제하는 데 동의합니다.",
                key=f"admin_expel_confirm_checkbox_{target_uid_key}",
            )
            confirm_username_input = st.text_input(
                f"2중 확인: 삭제를 진행하려면 대상 아이디 `{target_rec['username']}`을(를) 정확히 입력하세요.",
                placeholder=target_rec["username"],
                key=f"admin_expel_confirm_username_{target_uid_key}",
            ).strip().lower()

            can_expel = confirm_expel_check and (confirm_username_input == target_rec["username"].lower())
            if st.button(
                f"{target_rec['nickname']} (@{target_rec['username']}) 영구 강퇴 실행",
                type="primary",
                width="stretch",
                disabled=not can_expel,
                key="admin_expel_submit_btn",
            ):
                with st.spinner("회원 계정 및 연동 데이터를 영구 삭제하는 중..."):
                    ok, msg, _ = admin_expel_user(
                        worksheets=worksheets,
                        actor_user_id=current_user_id,
                        target_user_id=target_rec["user_id"],
                    )
                if ok:
                    st.session_state["flash_success"] = msg
                else:
                    st.session_state["flash_error"] = msg
                st.rerun()

    with st.expander("회원 권한 변경 (관리자 지정 / 해제)", expanded=False):
        selected_role_label = st.selectbox(
            "권한 변경 대상 회원",
            options=all_member_options,
            key="admin_role_target_select",
        )
        role_target = option_to_rec[selected_role_label]
        new_role_choice = st.radio(
            "변경할 권한",
            options=["member", "admin"],
            index=1 if role_target["role_effective"] == "admin" else 0,
            format_func=lambda r: "관리자 (admin)" if r == "admin" else "일반 회원 (member)",
            horizontal=True,
            key="admin_role_new_value",
        )
        if st.button("권한 변경 저장", width="stretch", key="admin_role_submit_btn"):
            ok, msg = admin_update_user_role(
                users_ws=worksheets["users"],
                actor_user_id=current_user_id,
                target_user_id=role_target["user_id"],
                new_role=new_role_choice,
            )
            if ok:
                st.session_state["flash_success"] = msg
            else:
                st.session_state["flash_error"] = msg
            st.rerun()

    with st.expander("회원 임시 비밀번호 재설정", expanded=False):
        with st.form("admin_reset_password_form", clear_on_submit=True):
            selected_pw_label = st.selectbox(
                "비밀번호 재설정 대상 회원",
                options=all_member_options,
                key="admin_pw_target_select",
            )
            pw_target = option_to_rec[selected_pw_label]
            temp_pw = st.text_input("새 임시 비밀번호 (8자 이상)", type="password")
            temp_pw_confirm = st.text_input("새 임시 비밀번호 확인", type="password")
            submitted_pw = st.form_submit_button("임시 비밀번호 적용", width="stretch")
            if submitted_pw:
                if temp_pw != temp_pw_confirm:
                    st.error("입력한 두 비밀번호가 일치하지 않습니다.")
                else:
                    ok, msg = admin_reset_user_password(
                        users_ws=worksheets["users"],
                        actor_user_id=current_user_id,
                        target_user_id=pw_target["user_id"],
                        new_password=temp_pw,
                    )
                    if ok:
                        st.session_state["flash_success"] = msg
                        st.rerun()
                    else:
                        st.error(msg)


def _render_dashboard(
    worksheets: dict[str, Any],
    cookie_manager: Any | None = None,
) -> None:
    """로그인한 회원의 좌측 아이콘 레일 기반 글래스모피즘 대시보드를 렌더링한다."""
    session_user = st.session_state.get("logged_in_user") or st.session_state["user"]
    current_user_id = str(session_user["user_id"]).strip()

    # 실시간 users 시트 동기화: 강퇴·차단된 계정은 즉시 세션 종료, role 변경 시 즉시 반영
    users_df = read_worksheet_df(worksheets["users"], WORKSHEET_SCHEMAS["users"])
    latest_user = _sync_session_user_from_df(users_df, current_user_id)
    if latest_user is None:
        current_token = _get_auth_cookie(cookie_manager) or st.session_state.get("current_auth_token")
        if current_token:
            try:
                sessions_ws = _get_or_create_sessions_worksheet(worksheets.get("sessions"))
                delete_session_from_sheet(str(current_token), sessions_ws=sessions_ws)
            except Exception:
                pass
        st.session_state["pending_cookie_delete"] = True
        _clear_logged_in_session(reset_auto_login=True)
        st.session_state["flash_error"] = "계정이 존재하지 않거나 관리자에 의해 이용이 종료되었습니다."
        st.rerun()

    if is_user_banned(latest_user):
        current_token = _get_auth_cookie(cookie_manager) or st.session_state.get("current_auth_token")
        if current_token:
            try:
                sessions_ws = _get_or_create_sessions_worksheet(worksheets.get("sessions"))
                delete_session_from_sheet(str(current_token), sessions_ws=sessions_ws)
            except Exception:
                pass
        st.session_state.pop("pending_cookie_set", None)
        st.session_state["pending_cookie_delete"] = True
        _clear_logged_in_session(reset_auto_login=False)
        st.session_state["auto_login_checked"] = True
        st.session_state["auth_blocked_error"] = BANNED_ACCOUNT_MESSAGE
        st.rerun()

    _set_logged_in_session(latest_user)
    user = latest_user
    is_admin = is_admin_user(user)

    current_weight = float(user.get("weight_kg", 77.9) or 77.9)
    current_target_weight = float(user.get("target_weight_kg") or current_weight)
    if current_target_weight <= 0.0:
        current_target_weight = current_weight
    bike_weight_kg = float(user.get("bike_weight_kg") or 7.4)
    if bike_weight_kg <= 0.0:
        bike_weight_kg = 7.4
    st.session_state["bike_weight_kg"] = bike_weight_kg

    client_id = str(st.secrets["strava"]["client_id"]).strip()
    client_secret = str(st.secrets["strava"]["client_secret"]).strip()
    raw_redirect_uri = str(st.secrets["strava"]["redirect_uri"]).strip()
    request_host = _get_current_request_host()
    redirect_info = normalize_redirect_uri(raw_redirect_uri, request_host=request_host)
    redirect_uri = redirect_info["redirect_uri"] or raw_redirect_uri

    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_error"):
        st.error(st.session_state.pop("flash_error"))

    token_record = get_user_token_record(worksheets["tokens"], current_user_id)
    auth_url = build_strava_auth_url(
        client_id=client_id,
        redirect_uri=redirect_uri,
        user_id=current_user_id,
        client_secret=client_secret,
    )
    oauth_debug = build_safe_oauth_debug_info(auth_url, redirect_info)
    logger.info(
        "Strava OAuth prepared | redirect_uri=%s | callback_domain=%s | host_mismatch=%s",
        oauth_debug["redirect_uri"],
        oauth_debug["callback_domain"],
        oauth_debug["host_mismatch"],
    )

    raw_activities_df = read_worksheet_df(worksheets["activities"], WORKSHEET_SCHEMAS["activities"])
    user_raw_df = (
        raw_activities_df[raw_activities_df["user_id"].astype(str).str.strip() == str(current_user_id).strip()].copy()
        if not raw_activities_df.empty
        else raw_activities_df
    )

    view_handlers = {
        "home": lambda: render_view_home(
            users_ws=worksheets["users"],
            user=user,
            user_raw_df=user_raw_df,
            current_weight=current_weight,
            current_target_weight=current_target_weight,
            bike_weight_kg=bike_weight_kg,
            has_strava_token=bool(token_record),
        ),
        "analysis": lambda: render_view_analysis(user=user, user_raw_df=user_raw_df),
        "power": lambda: render_view_power(user=user, user_raw_df=user_raw_df),
        "load": lambda: render_view_load(user=user, user_raw_df=user_raw_df),
        "sim": lambda: render_view_sim(user=user, bike_weight_kg=bike_weight_kg),
        "zones": lambda: render_view_zones(user=user, user_raw_df=user_raw_df),
        "logs": lambda: render_view_logs(
            worksheets=worksheets,
            user=user,
            user_raw_df=user_raw_df,
            token_record=token_record,
            auth_url=auth_url,
            client_id=client_id,
            client_secret=client_secret,
        ),
        "sync": lambda: render_view_sync(
            worksheets=worksheets,
            user=user,
            user_raw_df=user_raw_df,
            token_record=token_record,
            auth_url=auth_url,
            oauth_debug=oauth_debug,
            redirect_info=redirect_info,
            client_id=client_id,
            client_secret=client_secret,
            current_weight=current_weight,
            current_target_weight=current_target_weight,
            bike_weight_kg=bike_weight_kg,
            is_admin=is_admin,
            cookie_manager=cookie_manager,
        ),
    }

    if is_admin:
        view_handlers["admin"] = lambda: render_view_admin(
            worksheets=worksheets,
            user=user,
            users_df=users_df,
            raw_activities_df=raw_activities_df,
        )

    user_ftp_for_shell = float(user.get("ftp_w", 225.0) or 225.0)

    render_app_shell(
        view_handlers=view_handlers,
        rider_name=str(user.get("nickname") or user.get("username") or "라이더"),
        ftp=user_ftp_for_shell,
        weight_kg=current_weight,
        target_weight_kg=current_target_weight,
        bike_weight_kg=bike_weight_kg,
        is_admin=is_admin,
    )

    _render_privacy_and_strava_footer()


def main() -> None:
    """Streamlit 애플리케이션 진입점."""
    st.set_page_config(
        page_title="멤버십 라이딩 분석",
        page_icon="icon.png",
        layout="wide",
        initial_sidebar_state="collapsed",
    )

    # 모바일 홈 화면 바로가기 커스텀 아이콘 동적 주입 (캐시 방지 쿼리 포함)
    icon_url = "https://raw.githubusercontent.com/cvxc597-sys/membership_riding/main/icon.png?v=3"
    icon_inject_html = f"""
        <script>
            (function () {{
                try {{
                    if (window.frameElement) {{
                        window.frameElement.style.display = "none";
                    }}
                    const parentHead = window.parent.document.head;
                    if (!parentHead) return;

                    // 기존 아이콘 관련 link 태그 제거
                    parentHead.querySelectorAll('link[rel*="icon"]').forEach(function (el) {{
                        el.remove();
                    }});

                    // iOS 홈 화면 추가용 apple-touch-icon 태그 삽입
                    const appleTouchIcon = window.parent.document.createElement("link");
                    appleTouchIcon.rel = "apple-touch-icon";
                    appleTouchIcon.href = "{icon_url}";
                    parentHead.appendChild(appleTouchIcon);

                    // 일반 브라우저 및 Android 홈 화면용 icon 태그 삽입
                    const standardIcon = window.parent.document.createElement("link");
                    standardIcon.rel = "icon";
                    standardIcon.type = "image/png";
                    standardIcon.href = "{icon_url}";
                    parentHead.appendChild(standardIcon);
                }} catch (err) {{
                    console.warn("모바일 아이콘 태그 주입 실패:", err);
                }}
            }})();
        </script>
    """
    if hasattr(st, "iframe"):
        st.iframe(icon_inject_html, width=1, height=1)
    else:
        import streamlit.components.v1 as _legacy_components

        _legacy_components.html(icon_inject_html, height=0, width=0)

    secrets_ok, secrets_err = _validate_secrets()
    if not secrets_ok:
        uic.inject_global_glass_css(show_rail=False)
        st.title("멤버십 라이딩 분석")
        st.error(f"환경 설정(`.streamlit/secrets.toml`)이 완료되지 않았습니다. ({secrets_err})")
        st.info("`.streamlit/secrets.toml.example`을 복사해 `.streamlit/secrets.toml` 파일을 생성하고 값을 채워 주세요.")
        st.stop()

    try:
        spreadsheet, worksheets = _get_worksheets_with_reconnect()
        # sessions 탭이 누락된 경우 예외 없이 자동 생성·초기화 보장
        worksheets["sessions"] = _get_or_create_sessions_worksheet(
            sessions_ws=worksheets.get("sessions"),
            spreadsheet=spreadsheet,
        )
    except Exception as exc:
        uic.inject_global_glass_css(show_rail=False)
        st.title("멤버십 라이딩 분석")
        st.error(f"Google Sheets 연결 또는 워크시트 초기화 실패: {_format_friendly_operational_error(exc)}")
        st.info("서비스 계정 이메일(`client_email`)에 해당 스프레드시트 편집 권한이 공유되어 있는지 확인해 주세요.")
        st.stop()

    # 앱 상단에서 CookieManager 1회 초기화
    cookie_manager = _init_cookie_manager()

    # 직전 rerun에서 예약된 쿠키 저장/삭제 실행 (st.rerun 직전 호출 시 유실되는 문제 방지)
    just_deleted_cookie = False
    if st.session_state.pop("pending_cookie_delete", False):
        _delete_auth_cookie(cookie_manager)
        just_deleted_cookie = True
    else:
        pending_cookie = st.session_state.pop("pending_cookie_set", None)
        if isinstance(pending_cookie, dict) and pending_cookie.get("token"):
            _set_auth_cookie(
                cookie_manager,
                str(pending_cookie["token"]),
                days=int(pending_cookie.get("days", AUTH_SESSION_DAYS)),
            )

    # 자동 로그인 검사 (세션당 1회, 모바일 첫 렌더링 쿠키 지연 대응)
    try:
        _attempt_auto_login(
            worksheets=worksheets,
            cookie_manager=cookie_manager,
            skip_because_deleted=just_deleted_cookie,
        )
    except Exception as exc:
        logger.warning("자동 로그인 처리 중 경고: %s", exc)

    # OAuth 콜백 및 화면 렌더링 시 전체 스택트레이스 대신 짧은 안내 메시지만 표시
    try:
        _handle_strava_oauth_callback(worksheets)
    except Exception as exc:
        logger.warning("OAuth callback error: %s", exc)
        st.warning("Strava 연동 처리 중 일시적인 오류가 발생했습니다. 다시 로그인 후 시도해 주세요.")

    try:
        logged_in_user = st.session_state.get("logged_in_user") or st.session_state.get("user")
        if not logged_in_user:
            _render_auth_page(worksheets["users"], sessions_ws=worksheets.get("sessions"))
        else:
            _set_logged_in_session(logged_in_user)
            _render_dashboard(worksheets, cookie_manager=cookie_manager)
    except Exception as exc:
        logger.warning("Application render error: %s", exc)
        uic.inject_global_glass_css(show_rail=False)
        st.warning("데이터를 불러오는 중 일시적인 오류가 발생했습니다. 페이지를 새로고침해 주세요.")


if __name__ == "__main__":
    main()
