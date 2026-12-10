"""지인 공유용 회원제 Strava 라이딩 분석 웹앱.

- 데이터 저장소: Google Sheets (users, tokens, activities 3개 탭)
- 보안 원칙: SHA-256 + 랜덤 Salt 해싱, user_id 기반 완전 데이터 격리
- 개인정보 규정: Strava 라이딩·생체 데이터는 외부 AI/LLM으로 전송하지 않으며
  오직 로컬 pandas/numpy 연산으로만 분석한다.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import gspread
import numpy as np
import pandas as pd
import requests
import streamlit as st
from google.oauth2.service_account import Credentials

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
STRAVA_ACTIVITIES_URL = "https://www.strava.com/api/v3/athlete/activities"
TOKEN_REFRESH_BUFFER_SECONDS = 300  # 만료 5분 전 자동 갱신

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
        "target_weight_kg",  # 기존 8열 시트와 하위 호환되는 확장 컬럼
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


def ensure_worksheets(spreadsheet: Any) -> dict[str, Any]:
    """users, tokens, activities 3개 워크시트와 첫 행 헤더를 자동 초기화/하위호환 확장한다."""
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
            ws.update(values=[headers], range_name="A1")
        else:
            # 기존 시트에 신규 확장 컬럼(예: target_weight_kg)이 누락된 경우 오른쪽 끝에 안전하게 추가
            missing_headers = [col for col in headers if col not in first_row]
            if missing_headers:
                updated_headers = first_row + missing_headers
                if hasattr(ws, "col_count") and hasattr(ws, "add_cols"):
                    col_count = getattr(ws, "col_count", len(updated_headers))
                    if isinstance(col_count, int) and col_count < len(updated_headers):
                        ws.add_cols(len(updated_headers) - col_count)
                end_col = _col_index_to_letter(len(updated_headers))
                ws.update(values=[updated_headers], range_name=f"A1:{end_col}1")

        worksheets[sheet_name] = ws

    return worksheets


@st.cache_resource(show_spinner=False)
def get_spreadsheet_and_worksheets() -> tuple[Any, dict[str, Any]]:
    """Streamlit secrets 기반 서비스 계정으로 Google Sheets에 연결하고 시트를 초기화한다."""
    service_account_info = dict(st.secrets["gcp_service_account"])
    spreadsheet_id = str(st.secrets["google_sheets"]["spreadsheet_id"]).strip()

    credentials = Credentials.from_service_account_info(
        service_account_info,
        scopes=GOOGLE_SCOPES,
    )
    client = gspread.authorize(credentials)
    spreadsheet = client.open_by_key(spreadsheet_id)
    worksheets = ensure_worksheets(spreadsheet)
    return spreadsheet, worksheets


def read_worksheet_df(worksheet: Any, expected_columns: list[str]) -> pd.DataFrame:
    """워크시트 전체 데이터를 안전하게 DataFrame으로 읽어온다."""
    values = worksheet.get_all_values()
    if not values or len(values) <= 1:
        return pd.DataFrame(columns=expected_columns)

    raw_headers = [str(col).strip() for col in values[0]]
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
    """문자열/결측치를 안전하게 float으로 변환한다."""
    try:
        if value is None or str(value).strip() == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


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


def _row_to_user_session(row: pd.Series) -> dict[str, Any]:
    """users 시트 행을 세션 저장용 사용자 딕셔너리(비밀번호 해시 제외)로 변환한다.

    기존 행에 target_weight_kg 값이 비어 있으면 현재 체중(weight_kg)을 기본값으로 사용한다.
    """
    weight_kg = _safe_float(row.get("weight_kg"), 70.0)
    raw_target_weight = _safe_float(row.get("target_weight_kg"), 0.0)
    target_weight_kg = raw_target_weight if raw_target_weight > 0.0 else weight_kg

    return {
        "user_id": str(row["user_id"]).strip(),
        "username": str(row["username"]).strip(),
        "nickname": str(row["nickname"]).strip(),
        "ftp_w": _safe_float(row["ftp_w"], 200.0),
        "weight_kg": weight_kg,
        "target_weight_kg": target_weight_kg,
        "role": str(row["role"]).strip() or "member",
        "created_at": str(row["created_at"]).strip(),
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
) -> tuple[bool, str, dict[str, Any] | None]:
    """초대 코드 없이 신규 회원을 즉시 등록한다."""
    clean_username = username.strip().lower()
    clean_nickname = nickname.strip()
    actual_target_weight = float(target_weight_kg) if target_weight_kg and float(target_weight_kg) > 0 else float(weight_kg)

    if not re.fullmatch(r"[a-z0-9_.-]{3,30}", clean_username):
        return False, "아이디는 3~30자의 영문 소문자, 숫자, `_`, `.`, `-`만 사용할 수 있습니다.", None
    if len(password) < 6:
        return False, "비밀번호는 최소 6자 이상 입력해 주세요.", None
    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0 or actual_target_weight <= 0:
        return False, "FTP(W), 체중(kg), 목표 체중(kg)은 모두 0보다 큰 값이어야 합니다.", None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"])
    if not users_df.empty:
        existing_usernames = users_df["username"].astype(str).str.strip().str.lower()
        if (existing_usernames == clean_username).any():
            return False, "이미 사용 중인 아이디입니다. 다른 아이디를 입력해 주세요.", None

    user_id = uuid.uuid4().hex
    password_hash = hash_password(password)
    created_at = datetime.now(timezone.utc).isoformat()
    role = "member"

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
        "target_weight_kg": round(actual_target_weight, 1),
    }
    new_row = [row_map.get(col, "") for col in sheet_headers]
    users_ws.append_row(new_row, value_input_option="USER_ENTERED")

    user_session = {
        "user_id": user_id,
        "username": clean_username,
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
        "target_weight_kg": round(actual_target_weight, 1),
        "role": role,
        "created_at": created_at,
    }
    return True, "회원가입이 완료되었습니다.", user_session


def authenticate_user(users_ws: Any, username: str, password: str) -> tuple[bool, str, dict[str, Any] | None]:
    """아이디와 비밀번호를 검증해 로그인 사용자 정보를 반환한다."""
    clean_username = username.strip().lower()
    if not clean_username or not password:
        return False, "아이디와 비밀번호를 모두 입력해 주세요.", None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"])
    if users_df.empty:
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    matched = users_df[users_df["username"].astype(str).str.strip().str.lower() == clean_username]
    if matched.empty:
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    user_row = matched.iloc[0]
    if not verify_password(password, str(user_row["password_hash"])):
        return False, "아이디 또는 비밀번호가 올바르지 않습니다.", None

    return True, "로그인되었습니다.", _row_to_user_session(user_row)


def update_user_profile(
    users_ws: Any,
    user_id: str,
    nickname: str,
    ftp_w: float,
    weight_kg: float,
    target_weight_kg: float | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """로그인 본인(user_id)의 닉네임, FTP, 체중, 목표 체중만 안전하게 수정한다."""
    clean_nickname = nickname.strip()
    actual_target_weight = float(target_weight_kg) if target_weight_kg and float(target_weight_kg) > 0 else float(weight_kg)

    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0 or actual_target_weight <= 0:
        return False, "FTP(W), 체중(kg), 목표 체중(kg)은 모두 0보다 큰 값이어야 합니다.", None

    row_idx = _find_row_index_by_value(users_ws, "user_id", user_id)
    if row_idx is None:
        return False, "회원 정보를 찾을 수 없습니다.", None

    sheet_headers = [str(h).strip() for h in users_ws.row_values(1)]
    if "target_weight_kg" not in sheet_headers:
        sheet_headers.append("target_weight_kg")
        if hasattr(users_ws, "col_count") and hasattr(users_ws, "add_cols"):
            col_count = getattr(users_ws, "col_count", len(sheet_headers))
            if isinstance(col_count, int) and col_count < len(sheet_headers):
                users_ws.add_cols(len(sheet_headers) - col_count)
        header_end_col = _col_index_to_letter(len(sheet_headers))
        users_ws.update(values=[sheet_headers], range_name=f"A1:{header_end_col}1")

    current_row = users_ws.row_values(row_idx)
    if len(current_row) < len(sheet_headers):
        current_row = current_row + [""] * (len(sheet_headers) - len(current_row))

    row_dict = {col: current_row[idx] for idx, col in enumerate(sheet_headers)}
    row_dict["user_id"] = str(user_id).strip()
    row_dict["nickname"] = clean_nickname
    row_dict["ftp_w"] = round(float(ftp_w), 1)
    row_dict["weight_kg"] = round(float(weight_kg), 1)
    row_dict["target_weight_kg"] = round(actual_target_weight, 1)
    if not str(row_dict.get("role", "")).strip():
        row_dict["role"] = "member"

    updated_row = [row_dict.get(col, "") for col in sheet_headers]
    end_col = _col_index_to_letter(len(sheet_headers))
    users_ws.update(values=[updated_row], range_name=f"A{row_idx}:{end_col}{row_idx}")

    updated_user = {
        "user_id": str(user_id).strip(),
        "username": str(row_dict.get("username", "")).strip(),
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
        "target_weight_kg": round(actual_target_weight, 1),
        "role": str(row_dict.get("role", "member")).strip() or "member",
        "created_at": str(row_dict.get("created_at", "")).strip(),
    }
    return True, "프로필이 업데이트되었습니다.", updated_user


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
) -> dict[str, int]:
    """Strava API에서 로그인 본인의 신규 라이딩 활동만 중복 제거 후 activities 시트에 추가한다."""
    token_record = get_valid_access_token(
        tokens_ws=tokens_ws,
        user_id=user_id,
        client_id=client_id,
        client_secret=client_secret,
    )
    if token_record is None:
        raise RuntimeError("Strava 계정이 먼저 연동되어야 합니다.")

    existing_df = read_worksheet_df(activities_ws, WORKSHEET_SCHEMAS["activities"])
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

    return {
        "fetched": fetched_count,
        "added": len(new_rows),
        "skipped_duplicate": skipped_duplicate,
        "skipped_non_ride": skipped_non_ride,
    }


# ---------------------------------------------------------------------------
# 순수 로컬 Python(pandas/numpy) 라이딩 분석 엔진
# (외부 AI/LLM API 전송 없음)
# ---------------------------------------------------------------------------


def _parse_local_datetime_series(series: pd.Series) -> pd.Series:
    """Strava start_date_local 문자열을 로컬 기준 naive datetime으로 안전하게 파싱한다."""
    cleaned = series.astype(str).str.strip().str.replace("Z", "", regex=False)
    parsed = pd.to_datetime(cleaned, errors="coerce")
    if getattr(parsed.dt, "tz", None) is not None:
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
    elev_per_km = elevation_gain_m / distance_km if distance_km > 0.0 else 0.0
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

    distance_km = df["distance_m"].to_numpy(dtype=float) / 1000.0
    moving_time_s = df["moving_time_s"].to_numpy(dtype=float)
    moving_time_h = moving_time_s / 3600.0
    elevation_m = df["total_elevation_gain_m"].to_numpy(dtype=float)
    elev_per_km = np.where(distance_km > 0.0, elevation_m / distance_km, 0.0)

    avg_watts = df["average_watts"].to_numpy(dtype=float)
    weighted_watts = df["weighted_average_watts"].to_numpy(dtype=float)
    effective_watts = np.where(weighted_watts > 0.0, weighted_watts, avg_watts)
    avg_hr = df["average_heartrate"].to_numpy(dtype=float)

    avg_speed_kmh = np.where(moving_time_h > 0.0, distance_km / moving_time_h, 0.0)

    if safe_weight > 0.0:
        w_per_kg = np.where(effective_watts > 0.0, effective_watts / safe_weight, np.nan)
    else:
        w_per_kg = np.full(len(df), np.nan, dtype=float)

    if safe_ftp > 0.0:
        intensity_factor = np.where(effective_watts > 0.0, effective_watts / safe_ftp, 0.0)
        est_tss = np.where(
            (effective_watts > 0.0) & (moving_time_s > 0.0),
            moving_time_h * (intensity_factor ** 2) * 100.0,
            0.0,
        )
    else:
        intensity_factor = np.zeros(len(df), dtype=float)
        est_tss = np.zeros(len(df), dtype=float)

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


def filter_activities_by_period(activities_df: pd.DataFrame, period_label: str) -> pd.DataFrame:
    """선택한 기간 프리셋에 맞게 활동 DataFrame을 필터링한다."""
    if activities_df.empty or period_label == "전체":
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
        restored_user = get_user_by_id(worksheets["users"], state_user_id)
        if restored_user is None:
            st.query_params.clear()
            st.error("연동 대상 회원 정보를 찾을 수 없습니다. 다시 로그인해 주세요.")
            return
        st.session_state["user"] = restored_user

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
        st.session_state["flash_error"] = f"Strava 토큰 발급 중 오류가 발생했습니다: {exc}"
    finally:
        st.query_params.clear()
        st.rerun()


def _render_privacy_and_strava_footer() -> None:
    """Strava 공식 출처 표기(Powered by Strava)와 한·영 개인정보 처리방침 안내를 렌더링한다."""
    st.divider()
    with st.expander("🔒 개인정보 처리방침 및 Strava API 규정 준수 안내 (Privacy Policy)"):
        st.markdown(
            """
**개인정보 처리 및 데이터 보호 안내 (Korean)**
- **수집 범위**: 사용자가 직접 OAuth 권한을 승인한 본인의 Strava 라이딩 활동(`read`, `activity:read_all`)만 동기화합니다.
- **데이터 격리**: 모든 토큰과 활동 기록은 로그인한 `user_id` 기준으로 철저히 격리되며 다른 회원에게 노출·공유되지 않습니다.
- **외부 AI/LLM 미전송**: Strava 라이딩·생체 데이터는 외부 AI/LLM API로 전송하거나 모델 학습에 사용하지 않으며, 로컬 Python(`pandas`/`numpy`) 연산으로만 분석합니다.
- **연동 해제 및 데이터 삭제**: 사용자는 로그인 후 좌측 사이드바의 **Strava 연동 해제 및 내 데이터 삭제** 기능을 통해 언제든 연동 권한을 해제하고 저장된 토큰 및 활동 기록을 즉시 영구 삭제할 수 있습니다.

---

**Privacy Policy & Strava API Compliance (English)**
- **Scope**: This non-commercial web app accesses only your own Strava cycling activities (`read`, `activity:read_all`) after explicit OAuth 2.0 consent.
- **Strict User Isolation**: All Strava activity metrics and OAuth tokens are strictly isolated per authenticated `user_id` and are never shared with or displayed to other users.
- **No AI/ML Usage**: Strava activity and biometric data are never sent to external AI/LLM APIs or used for AI/ML model training. All analytics are computed strictly using deterministic Python (`pandas`, `numpy`).
- **Deauthorization & Data Deletion**: You may revoke Strava access and permanently delete all stored tokens and cached activity records at any time from the sidebar (**Disconnect Strava & Delete My Data**) or via your Strava account settings.
            """
        )
    st.markdown(
        "<div style='text-align:center; color:#FC4C02; font-weight:700; font-size:0.9rem; margin-top:4px;'>"
        "Powered by Strava"
        "</div>",
        unsafe_allow_html=True,
    )


def _render_auth_page(users_ws: Any) -> None:
    """로그인 및 즉시 회원가입 화면을 렌더링한다."""
    st.title("🚴 지인용 Strava 라이딩 분석")
    st.caption("회원별 데이터가 완전 격리되며, 모든 라이딩 지표는 외부 AI 없이 로컬 Python으로만 계산됩니다.")

    login_tab, signup_tab = st.tabs(["로그인", "회원가입"])

    with login_tab:
        with st.form("login_form"):
            username = st.text_input("아이디", placeholder="영문 소문자/숫자")
            password = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", use_container_width=True, type="primary")
            if submitted:
                ok, msg, user = authenticate_user(users_ws, username, password)
                if ok and user:
                    st.session_state["user"] = user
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

            signup_submitted = st.form_submit_button("회원가입", use_container_width=True, type="primary")
            if signup_submitted:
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
                        st.session_state["user"] = user
                        st.success(f"{msg} 자동으로 로그인됩니다.")
                        st.rerun()
                    else:
                        st.error(msg)

    _render_privacy_and_strava_footer()


def _render_dashboard(worksheets: dict[str, Any]) -> None:
    """로그인한 회원의 격리된 라이딩 분석 대시보드를 렌더링한다."""
    user = st.session_state["user"]
    current_user_id = user["user_id"]
    current_weight = float(user.get("weight_kg", 70.0))
    current_target_weight = float(user.get("target_weight_kg") or current_weight)
    if current_target_weight <= 0.0:
        current_target_weight = current_weight

    client_id = str(st.secrets["strava"]["client_id"]).strip()
    client_secret = str(st.secrets["strava"]["client_secret"]).strip()
    raw_redirect_uri = str(st.secrets["strava"]["redirect_uri"]).strip()
    request_host = _get_current_request_host()
    redirect_info = normalize_redirect_uri(raw_redirect_uri, request_host=request_host)
    redirect_uri = redirect_info["redirect_uri"] or raw_redirect_uri

    # 플래시 메시지 표시
    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_error"):
        st.error(st.session_state.pop("flash_error"))

    token_record = get_user_token_record(worksheets["tokens"], current_user_id)
    weight_goal = calculate_weight_goal_metrics(
        ftp_w=float(user["ftp_w"]),
        weight_kg=current_weight,
        target_weight_kg=current_target_weight,
    )

    # -----------------------------------------------------------------------
    # 사이드바: 프로필 관리 / Strava 연동 및 동기화 / 로그아웃
    # -----------------------------------------------------------------------
    with st.sidebar:
        st.header(f"👋 {user['nickname']}님")
        st.caption(
            f"아이디: `{user['username']}` | "
            f"FTP: **{user['ftp_w']:.0f} W** | "
            f"체중: **{current_weight:.1f} kg** ({weight_goal['current_ftp_wpk']:.2f} W/kg) | "
            f"목표: **{current_target_weight:.1f} kg**"
        )

        st.divider()
        st.subheader("🔗 Strava 연동 및 동기화")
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

        if oauth_debug["host_mismatch"] or not redirect_info["is_valid"]:
            st.warning(
                "Strava `redirect_uri` 도메인 설정을 확인해 주세요. "
                "아래 **Strava 연동 설정 점검**에서 일치 여부를 확인할 수 있습니다."
            )

        if token_record:
            expires_dt = datetime.fromtimestamp(token_record["expires_at"]).strftime("%Y-%m-%d %H:%M")
            st.success(f"Strava 연동됨 (Athlete ID: {token_record['strava_athlete_id']})")
            st.caption(f"토큰 만료 예정: {expires_dt} (만료 5분 전 자동 갱신)")

            max_pages = st.selectbox(
                "동기화 조회 범위",
                options=[1, 3, 5, 10],
                index=1,
                format_func=lambda p: f"최대 최근 {p * 100}개 활동 확인",
            )
            if st.button("🔄 Strava 라이딩 동기화", use_container_width=True, type="primary"):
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
                        )
                        st.session_state["flash_success"] = (
                            f"동기화 완료: 신규 라이딩 {sync_result['added']}건 추가 "
                            f"(중복 건너뜀 {sync_result['skipped_duplicate']}건, "
                            f"비라이딩 제외 {sync_result['skipped_non_ride']}건)"
                        )
                        st.rerun()
                    except Exception as exc:
                        st.error(f"활동 동기화 실패: {exc}")

            st.link_button("Connect with Strava (다시 연동)", auth_url, use_container_width=True)
        else:
            st.warning("아직 Strava 계정이 연동되지 않았습니다.")
            st.link_button("🟠 Connect with Strava", auth_url, use_container_width=True, type="primary")

        with st.expander("🗑️ Strava 연동 해제 및 내 데이터 삭제"):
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
                use_container_width=True,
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
                        st.error(f"데이터 삭제 중 오류가 발생했습니다: {exc}")

        with st.expander(
            "🛠️ Strava 연동 설정 점검 (오류 시 확인)",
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

        st.divider()
        st.subheader("⚙️ 프로필 (FTP · 체중) 수정")
        with st.form("profile_update_form"):
            edit_nickname = st.text_input("닉네임", value=user["nickname"])
            edit_ftp = st.number_input(
                "FTP (W)",
                min_value=50.0,
                max_value=600.0,
                value=float(user["ftp_w"]),
                step=5.0,
            )
            edit_weight = st.number_input(
                "현재 체중 (kg)",
                min_value=30.0,
                max_value=180.0,
                value=current_weight,
                step=0.5,
            )
            edit_target_weight = st.number_input(
                "목표 체중 (kg)",
                min_value=30.0,
                max_value=180.0,
                value=current_target_weight,
                step=0.5,
            )
            if st.form_submit_button("프로필 저장", use_container_width=True):
                ok, msg, updated_user = update_user_profile(
                    users_ws=worksheets["users"],
                    user_id=current_user_id,
                    nickname=edit_nickname,
                    ftp_w=edit_ftp,
                    weight_kg=edit_weight,
                    target_weight_kg=edit_target_weight,
                )
                if ok and updated_user:
                    st.session_state["user"] = updated_user
                    st.session_state["flash_success"] = msg
                    st.rerun()
                else:
                    st.error(msg)

        st.divider()
        if st.button("로그아웃", use_container_width=True):
            st.session_state.pop("user", None)
            st.rerun()

    # -----------------------------------------------------------------------
    # 메인 대시보드: 본인 활동만 격리 조회 + 로컬 pandas/numpy 분석
    # -----------------------------------------------------------------------
    st.title("🚴 나의 Strava 라이딩 분석 대시보드")

    header_col1, header_col2 = st.columns([3, 1])
    with header_col1:
        st.caption(
            "표시되는 모든 라이딩 기록은 로그인한 회원 본인의 데이터로만 격리되며, "
            "외부 AI/LLM으로 전송되지 않고 로컬 Python(pandas/numpy)으로만 분석됩니다."
        )
    with header_col2:
        period_label = st.selectbox(
            "분석 기간",
            options=["최근 7일", "최근 30일", "최근 90일", "올해", "전체"],
            index=2,
            label_visibility="collapsed",
        )

    # -----------------------------------------------------------------------
    # 1. 현재 W/kg vs 목표 체중 달성 시 예상 W/kg 비교 섹션
    # -----------------------------------------------------------------------
    with st.container(border=True):
        st.subheader("⚖️ 현재 W/kg vs 목표 체중 달성 시 예상 W/kg")
        wg_col1, wg_col2, wg_col3, wg_col4 = st.columns([1.1, 1.2, 1.2, 1.5])
        with wg_col1:
            st.metric(
                "현재 FTP 기준 W/kg",
                f"{weight_goal['current_ftp_wpk']:.2f} W/kg",
                delta=f"현재 체중 {weight_goal['current_weight_kg']:.1f} kg",
                delta_color="off",
            )
        with wg_col2:
            weight_diff_label = (
                f"{weight_goal['weight_to_lose_kg']:.1f} kg 감량 목표"
                if weight_goal["weight_to_lose_kg"] > 0
                else (
                    f"{abs(weight_goal['weight_to_lose_kg']):.1f} kg 증량 목표"
                    if weight_goal["weight_to_lose_kg"] < 0
                    else "목표 체중 달성!"
                )
            )
            st.metric(
                f"목표 체중 ({weight_goal['target_weight_kg']:.1f} kg) 예상 W/kg",
                f"{weight_goal['target_ftp_wpk']:.2f} W/kg",
                delta=f"{weight_goal['delta_wpk']:+.2f} W/kg ({weight_diff_label})",
            )
        with wg_col3:
            st.metric(
                "1kg 감량 시 W/kg 상승폭",
                f"+{weight_goal['gain_per_1kg_loss']:.3f} W/kg",
                delta=f"-1kg 시 {weight_goal['minus_1kg_wpk']:.2f} W/kg",
                delta_color="off",
            )
        with wg_col4:
            wpk_compare_df = pd.DataFrame(
                {
                    "구분": ["1. 현재 체중", "2. -1kg 감량", "3. 목표 체중"],
                    "예상 W/kg": [
                        weight_goal["current_ftp_wpk"],
                        weight_goal["minus_1kg_wpk"],
                        weight_goal["target_ftp_wpk"],
                    ],
                }
            ).set_index("구분")
            st.bar_chart(wpk_compare_df, height=130)

    # 전체 본인 활동 로드 및 격리 필터링
    raw_activities_df = read_worksheet_df(worksheets["activities"], WORKSHEET_SCHEMAS["activities"])
    user_raw_df = (
        raw_activities_df[raw_activities_df["user_id"].astype(str).str.strip() == str(current_user_id).strip()].copy()
        if not raw_activities_df.empty
        else raw_activities_df
    )

    # CTL/ATL/TSB는 전체 시계열을 기준으로 계산해야 지수가중이동평균이 왜곡되지 않음
    full_analysis = analyze_user_activities(
        activities_df=user_raw_df,
        user_id=current_user_id,
        ftp_w=float(user["ftp_w"]),
        weight_kg=current_weight,
    )
    pmc_metrics = compute_training_load_metrics(full_analysis["activities"])

    # 선택한 분석 기간 기준 지표 분석
    period_raw_df = filter_activities_by_period(user_raw_df, period_label)
    analysis = analyze_user_activities(
        activities_df=period_raw_df,
        user_id=current_user_id,
        ftp_w=float(user["ftp_w"]),
        weight_kg=current_weight,
    )
    summary = analysis["summary"]
    analyzed_df = analysis["activities"]
    weekly_df = analysis["weekly"]
    highlights = analysis["highlights"]
    ride_styles_df = analysis["ride_styles"]
    power_zones_df = analysis["power_zones"]

    # 기간 핵심 KPI 카드
    kpi_cols = st.columns(6)
    kpi_cols[0].metric("라이딩 횟수", f"{summary['ride_count']}회")
    kpi_cols[1].metric("총 주행거리", f"{summary['total_distance_km']:,.1f} km")
    kpi_cols[2].metric("총 획득고도", f"{summary['total_elevation_m']:,.0f} m")
    kpi_cols[3].metric("평균 속도", f"{summary['avg_speed_kmh']:.1f} km/h")
    kpi_cols[4].metric("평균 파워비", f"{summary['avg_w_per_kg']:.2f} W/kg")
    kpi_cols[5].metric("누적 추정 TSS", f"{summary['total_est_tss']:,.0f}")

    if full_analysis["activities"].empty:
        st.info(
            "동기화된 라이딩 기록이 아직 없습니다. "
            "좌측 사이드바에서 **Connect with Strava**로 계정을 연동한 뒤 **Strava 라이딩 동기화** 버튼을 눌러 주세요."
        )
        _render_privacy_and_strava_footer()
        return

    # -----------------------------------------------------------------------
    # 2. 훈련 부하 & 컨디션 분석 (CTL / ATL / TSB)
    # -----------------------------------------------------------------------
    st.divider()
    st.subheader("📈 훈련 부하 & 컨디션 분석 (CTL / ATL / TSB)")

    if pmc_metrics["has_data"]:
        status_info = pmc_metrics["status"]
        status_level = status_info["level"]
        badge_text = f"**현재 컨디션 진단: {status_info['label']}** (TSB {pmc_metrics['current_tsb']:+.1f}) — {status_info['description']}"
        if status_level == "success":
            st.success(badge_text)
        elif status_level == "warning":
            st.warning(badge_text)
        elif status_level == "error":
            st.error(badge_text)
        else:
            st.info(badge_text)

        pmc_cols = st.columns(4)
        pmc_cols[0].metric("체력 지수 (CTL · 42일)", f"{pmc_metrics['current_ctl']:.1f}")
        pmc_cols[1].metric("피로 지수 (ATL · 7일)", f"{pmc_metrics['current_atl']:.1f}")
        pmc_cols[2].metric("컨디션 지수 (TSB = CTL - ATL)", f"{pmc_metrics['current_tsb']:+.1f}")
        change_pct = pmc_metrics["tss_7d_change_pct"]
        delta_str = (
            f"직전 7일({pmc_metrics['prev_7d_tss']:.0f}) 대비 {change_pct:+.1f}%"
            if change_pct is not None
            else f"직전 7일 {pmc_metrics['prev_7d_tss']:.0f}"
        )
        pmc_cols[3].metric("최근 7일 누적 TSS", f"{pmc_metrics['last_7d_tss']:.0f}", delta=delta_str)

        pmc_chart_df = pmc_metrics["pmc_60d"][["date_str", "ctl", "atl", "tsb"]].set_index("date_str")
        pmc_chart_df = pmc_chart_df.rename(
            columns={
                "ctl": "체력 (CTL)",
                "atl": "피로 (ATL)",
                "tsb": "컨디션 (TSB)",
            }
        )
        st.caption("최근 60일 CTL · ATL · TSB 추이 (전체 동기화 기록 기반 일별 EWMA)")
        st.line_chart(pmc_chart_df, height=260)
    else:
        st.info("훈련 부하 지수를 계산할 날짜·파워 데이터가 부족합니다.")

    if analyzed_df.empty:
        st.info(f"선택한 기간({period_label})에 해당하는 라이딩 기록이 없습니다. 우측 상단에서 분석 기간을 넓혀 보세요.")
        _render_privacy_and_strava_footer()
        return

    # -----------------------------------------------------------------------
    # 3. 기간 내 베스트(PR) 하이라이트 & 라이딩 성향 / 파워 존 요약
    # -----------------------------------------------------------------------
    st.divider()
    st.subheader(f"🏆 {period_label} 베스트(PR) 하이라이트 Top 3")
    pr_cols = st.columns(3)

    with pr_cols[0]:
        with st.container(border=True):
            ld = highlights["longest_distance"]
            if ld:
                st.metric("🛣️ 최장 거리 라이딩", f"{ld['distance_km']:.1f} km")
                st.caption(f"**{ld['name']}** ({ld['date']})")
                st.caption(f"평균속도 {ld['avg_speed_kmh']:.1f} km/h · 유형: `{ld['ride_style']}`")
            else:
                st.metric("🛣️ 최장 거리 라이딩", "-")

    with pr_cols[1]:
        with st.container(border=True):
            he = highlights["highest_elevation"]
            if he:
                st.metric("⛰️ 최다 획득고도 라이딩", f"{he['elevation_gain_m']:,.0f} m")
                st.caption(f"**{he['name']}** ({he['date']})")
                st.caption(f"고도 밀도 {he['elev_per_km']:.1f} m/km · 유형: `{he['ride_style']}`")
            else:
                st.metric("⛰️ 최다 획득고도 라이딩", "-")

    with pr_cols[2]:
        with st.container(border=True):
            hw = highlights["highest_w_per_kg"]
            if hw:
                st.metric("⚡ 최고 파워비 (W/kg) 라이딩", f"{hw['w_per_kg']:.2f} W/kg")
                st.caption(f"**{hw['name']}** ({hw['date']})")
                st.caption(f"유효파워 {hw['effective_watts']:.0f} W · 유형: `{hw['ride_style']}`")
            else:
                st.metric("⚡ 최고 파워비 (W/kg) 라이딩", "파워 데이터 없음")
                st.caption("선택 기간 내 유효 파워가 기록된 라이딩이 없습니다.")

    style_col, zone_col = st.columns(2)
    with style_col:
        st.subheader("🧭 라이딩 유형별 비중")
        st.caption("거리 대비 획득고도(m/km) 및 파워·심박 강도 기준 자동 분류")
        style_chart_df = ride_styles_df.set_index("ride_style")[["ratio_pct"]].rename(
            columns={"ratio_pct": "비중 (%)"}
        )
        st.bar_chart(style_chart_df, height=220)
        st.dataframe(
            ride_styles_df.rename(
                columns={"ride_style": "라이딩 유형", "ride_count": "횟수", "ratio_pct": "비중 (%)"}
            ),
            use_container_width=True,
            hide_index=True,
        )

    with zone_col:
        st.subheader("🔥 FTP 대비 파워 존 분포 (Z1~Z5)")
        st.caption(f"유효파워가 기록된 라이딩 {summary['power_ride_count']}건 기준")
        if summary["power_ride_count"] > 0:
            zone_chart_df = power_zones_df.set_index("power_zone")[["ratio_pct"]].rename(
                columns={"ratio_pct": "비중 (%)"}
            )
            st.bar_chart(zone_chart_df, height=220)
            st.dataframe(
                power_zones_df.rename(
                    columns={"power_zone": "파워 존", "ride_count": "횟수", "ratio_pct": "비중 (%)"}
                ),
                use_container_width=True,
                hide_index=True,
            )
        else:
            st.info("선택 기간 내 파워 데이터가 기록된 활동이 없어 파워 존 분포를 표시할 수 없습니다.")

    # -----------------------------------------------------------------------
    # 3-B. 남산 · 북악 등 업힐 라이딩 전용 분석 섹션
    # -----------------------------------------------------------------------
    st.divider()
    st.subheader("⛰️ 남산 · 북악 등 업힐 라이딩 전용 분석")
    st.caption(
        "라이딩명 업힐 키워드(남산, 북악, 고개, 업힐, 구룡령 등) 또는 거리 대비 획득고도(m/km) 기준으로 "
        "업힐 세션을 자동 추출하며, 원하는 코스를 직접 검색해 성장 추이를 비교할 수 있습니다."
    )

    up_filter_col1, up_filter_col2, up_filter_col3 = st.columns([1.4, 1.8, 1.3])
    with up_filter_col1:
        uphill_preset = st.selectbox(
            "업힐 코스 프리셋",
            options=UPHILL_PRESET_OPTIONS,
            index=0,
            key="uphill_preset_select",
        )
    with up_filter_col2:
        uphill_custom_keyword = st.text_input(
            "직접 코스/키워드 검색 (입력 시 프리셋보다 우선 적용)",
            placeholder="예: 남산, 북악, 명달리, 분원리...",
            key="uphill_custom_keyword_input",
        )
    with up_filter_col3:
        min_elev_density = st.slider(
            "자동 추출 고도밀도 기준 (m/km)",
            min_value=8.0,
            max_value=25.0,
            value=12.0,
            step=1.0,
            disabled=bool(uphill_custom_keyword.strip()) or uphill_preset != "전체 업힐(자동 추출)",
            key="uphill_min_density_slider",
        )

    uphill_df = extract_uphill_activities(
        analyzed_df=analyzed_df,
        preset_keyword=uphill_preset,
        custom_keyword=uphill_custom_keyword,
        min_elev_per_km=float(min_elev_density),
    )
    uphill_summary = summarize_uphill_activities(uphill_df)

    if uphill_df.empty:
        active_filter_desc = uphill_custom_keyword.strip() or uphill_preset
        st.info(
            f"선택한 기간({period_label}) 내 `{active_filter_desc}` 조건에 해당하는 업힐 라이딩이 없습니다. "
            "분석 기간을 넓히거나 다른 키워드·고도밀도 기준을 선택해 보세요."
        )
    else:
        # 업힐 전용 요약 KPI 카드
        up_kpi_cols = st.columns(5)
        up_kpi_cols[0].metric("업힐 라이딩 횟수", f"{uphill_summary['ride_count']}회")
        up_kpi_cols[1].metric("총 획득고도", f"{uphill_summary['total_elevation_m']:,.0f} m")
        up_kpi_cols[2].metric(
            "최고 획득고도 기록",
            f"{uphill_summary['max_elevation_m']:,.0f} m",
            delta=f"{uphill_summary['max_elevation_date']}" if uphill_summary["max_elevation_date"] else None,
            delta_color="off",
        )
        power_value_str = (
            f"{uphill_summary['max_effective_watts']:.0f} W / {uphill_summary['max_w_per_kg']:.2f} W/kg"
            if uphill_summary["max_effective_watts"] > 0.0
            else "파워 데이터 없음"
        )
        up_kpi_cols[3].metric("최고 유효파워 / W/kg", power_value_str)
        up_kpi_cols[4].metric(
            "최고 평균 속도",
            f"{uphill_summary['max_avg_speed_kmh']:.1f} km/h",
            delta=f"{uphill_summary['max_speed_date']}" if uphill_summary["max_speed_date"] else None,
            delta_color="off",
        )

        # 날짜별 업힐 성장 추이 차트 (평균 속도 / 유효파워 / W/kg)
        uphill_trend_df = uphill_df.dropna(subset=["start_dt"]).sort_values("start_dt", ascending=True).copy()
        if len(uphill_trend_df) >= 2:
            uphill_trend_df["session_label"] = [
                f"{dt.strftime('%Y-%m-%d')} (#{i + 1})"
                for i, dt in enumerate(uphill_trend_df["start_dt"])
            ]
            up_chart_indexed = uphill_trend_df.set_index("session_label")
            up_tab1, up_tab2, up_tab3 = st.tabs(
                ["업힐 평균 속도 추이 (km/h)", "업힐 유효파워 추이 (W)", "업힐 W/kg 추이"]
            )
            with up_tab1:
                st.line_chart(
                    up_chart_indexed[["avg_speed_kmh"]].rename(columns={"avg_speed_kmh": "평균 속도 (km/h)"}),
                    height=220,
                )
            with up_tab2:
                st.line_chart(
                    up_chart_indexed[["effective_watts"]].rename(columns={"effective_watts": "유효파워 (W)"}),
                    height=220,
                )
            with up_tab3:
                st.line_chart(
                    up_chart_indexed[["w_per_kg"]].rename(columns={"w_per_kg": "W/kg"}),
                    height=220,
                )
        else:
            st.caption("업힐 라이딩이 2건 이상 쌓이면 날짜별 평균 속도·유효파워·W/kg 성장 추이 차트가 자동으로 표시됩니다.")

        # 업힐 라이딩 비교 테이블
        uphill_table_df = uphill_df[
            [
                "start_date_local",
                "name",
                "distance_km",
                "elevation_gain_m",
                "elev_per_km",
                "avg_speed_kmh",
                "effective_watts",
                "w_per_kg",
                "est_tss",
            ]
        ].copy()
        uphill_table_df["start_date_local"] = (
            uphill_table_df["start_date_local"]
            .astype(str)
            .str.replace("T", " ", regex=False)
            .str.replace("Z", "", regex=False)
            .str.slice(0, 16)
        )
        uphill_table_df = uphill_table_df.rename(
            columns={
                "start_date_local": "날짜",
                "name": "라이딩명",
                "distance_km": "거리(km)",
                "elevation_gain_m": "획득고도(m)",
                "elev_per_km": "고도밀도(m/km)",
                "avg_speed_kmh": "평균속도(km/h)",
                "effective_watts": "유효파워(W)",
                "w_per_kg": "W/kg",
                "est_tss": "추정 TSS",
            }
        )
        st.dataframe(uphill_table_df, use_container_width=True, hide_index=True)

    # -----------------------------------------------------------------------
    # 주간 차트 섹션
    # -----------------------------------------------------------------------
    st.divider()
    st.subheader("📊 주간 라이딩 추이 (월요일 시작 기준)")
    chart_tab1, chart_tab2, chart_tab3 = st.tabs(["주간 거리 (km)", "주간 획득고도 (m)", "주간 추정 TSS"])

    if not weekly_df.empty:
        chart_base = weekly_df.set_index("week_start")
        with chart_tab1:
            st.bar_chart(chart_base[["distance_km"]].rename(columns={"distance_km": "주행거리 (km)"}))
        with chart_tab2:
            st.bar_chart(chart_base[["elevation_gain_m"]].rename(columns={"elevation_gain_m": "획득고도 (m)"}))
        with chart_tab3:
            st.bar_chart(chart_base[["est_tss"]].rename(columns={"est_tss": "추정 TSS"}))
    else:
        st.info("주간 차트를 표시할 날짜 데이터가 없습니다.")

    # -----------------------------------------------------------------------
    # 4. 상세 기록 테이블 검색 및 필터링 강화
    # -----------------------------------------------------------------------
    st.divider()
    st.subheader("📋 라이딩 상세 기록 (검색 · 유형별 추이 비교)")

    filter_col1, filter_col2 = st.columns([2, 2])
    with filter_col1:
        search_keyword = st.text_input(
            "라이딩명 키워드 검색",
            placeholder="예: 남산, 북악, 한강, 즈위프트...",
        )
    with filter_col2:
        selected_styles = st.multiselect(
            "라이딩 유형 필터",
            options=RIDE_STYLE_ORDER,
            default=RIDE_STYLE_ORDER,
        )

    filtered_df = filter_analyzed_activities(
        analyzed_df=analyzed_df,
        keyword=search_keyword,
        ride_styles=selected_styles,
    )

    if filtered_df.empty:
        st.warning("검색어 또는 선택한 라이딩 유형에 일치하는 기록이 없습니다.")
        _render_privacy_and_strava_footer()
        return

    # 필터링된 기록 요약 지표 및 추이 비교 차트
    f_count = len(filtered_df)
    f_total_dist = float(filtered_df["distance_km"].sum())
    f_total_time = float(filtered_df["moving_time_h"].sum())
    f_avg_speed = f_total_dist / f_total_time if f_total_time > 0.0 else 0.0
    valid_f_power = filtered_df[filtered_df["effective_watts"] > 0.0]["effective_watts"]
    f_avg_watts = float(valid_f_power.mean()) if not valid_f_power.empty else 0.0
    valid_f_wpk = filtered_df["w_per_kg"].dropna()
    f_avg_wpk = float(valid_f_wpk.mean()) if not valid_f_wpk.empty else 0.0

    f_kpi_cols = st.columns(5)
    f_kpi_cols[0].metric("필터된 라이딩", f"{f_count}회")
    f_kpi_cols[1].metric("총 거리", f"{f_total_dist:,.1f} km")
    f_kpi_cols[2].metric("평균 속도", f"{f_avg_speed:.1f} km/h")
    f_kpi_cols[3].metric("평균 유효파워", f"{f_avg_watts:.0f} W" if f_avg_watts > 0 else "-")
    f_kpi_cols[4].metric("평균 W/kg", f"{f_avg_wpk:.2f} W/kg" if f_avg_wpk > 0 else "-")

    trend_base = filtered_df.dropna(subset=["start_dt"]).sort_values("start_dt", ascending=True).copy()
    if len(trend_base) >= 2:
        trend_base["date_label"] = trend_base["start_dt"].dt.strftime("%Y-%m-%d") + " #" + trend_base.index.astype(str)
        trend_tab1, trend_tab2, trend_tab3 = st.tabs(["평균속도 추이 (km/h)", "W/kg 추이", "유효파워 추이 (W)"])
        trend_indexed = trend_base.set_index("date_label")
        with trend_tab1:
            st.line_chart(trend_indexed[["avg_speed_kmh"]].rename(columns={"avg_speed_kmh": "평균속도 (km/h)"}), height=200)
        with trend_tab2:
            st.line_chart(trend_indexed[["w_per_kg"]].rename(columns={"w_per_kg": "W/kg"}), height=200)
        with trend_tab3:
            st.line_chart(trend_indexed[["effective_watts"]].rename(columns={"effective_watts": "유효파워 (W)"}), height=200)

    display_df = filtered_df[
        [
            "start_date_local",
            "name",
            "ride_style",
            "sport_type",
            "distance_km",
            "moving_time_h",
            "elevation_gain_m",
            "elev_per_km",
            "avg_speed_kmh",
            "effective_watts",
            "w_per_kg",
            "power_zone",
            "est_tss",
            "average_heartrate",
            "max_heartrate",
        ]
    ].copy()

    display_df["start_date_local"] = (
        display_df["start_date_local"].astype(str).str.replace("T", " ", regex=False).str.replace("Z", "", regex=False)
    )
    display_df = display_df.rename(
        columns={
            "start_date_local": "일시",
            "name": "라이딩명",
            "ride_style": "라이딩 유형",
            "sport_type": "종목",
            "distance_km": "거리 (km)",
            "moving_time_h": "주행시간 (h)",
            "elevation_gain_m": "획득고도 (m)",
            "elev_per_km": "m/km",
            "avg_speed_kmh": "평균속도 (km/h)",
            "effective_watts": "유효파워 (W)",
            "w_per_kg": "W/kg",
            "power_zone": "파워 존",
            "est_tss": "추정 TSS",
            "average_heartrate": "평균심박",
            "max_heartrate": "최대심박",
        }
    )

    st.dataframe(display_df, use_container_width=True, hide_index=True)
    _render_privacy_and_strava_footer()


def main() -> None:
    """Streamlit 애플리케이션 진입점."""
    st.set_page_config(
        page_title="지인용 Strava 라이딩 분석",
        page_icon="🚴",
        layout="wide",
    )

    secrets_ok, secrets_err = _validate_secrets()
    if not secrets_ok:
        st.title("🚴 지인용 Strava 라이딩 분석")
        st.error(f"환경 설정(`.streamlit/secrets.toml`)이 완료되지 않았습니다. ({secrets_err})")
        st.info("`.streamlit/secrets.toml.example`을 복사해 `.streamlit/secrets.toml` 파일을 생성하고 값을 채워 주세요.")
        st.stop()

    try:
        _, worksheets = get_spreadsheet_and_worksheets()
    except Exception as exc:
        st.title("🚴 지인용 Strava 라이딩 분석")
        st.error(f"Google Sheets 연결 또는 워크시트 초기화 중 오류가 발생했습니다: {exc}")
        st.info("서비스 계정 이메일(`client_email`)에 해당 스프레드시트 편집 권한이 공유되어 있는지 확인해 주세요.")
        st.stop()

    # OAuth 콜백 처리 (?code=...&state=...)
    _handle_strava_oauth_callback(worksheets)

    if "user" not in st.session_state or not st.session_state["user"]:
        _render_auth_page(worksheets["users"])
    else:
        _render_dashboard(worksheets)


if __name__ == "__main__":
    main()
