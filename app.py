"""지인 공유용 회원제 Strava 라이딩 분석 웹앱.

- 데이터 저장소: Google Sheets (users, tokens, activities 3개 탭)
- 보안 원칙: SHA-256 + 랜덤 Salt 해싱, user_id 기반 완전 데이터 격리
- 개인정보 규정: Strava 라이딩·생체 데이터는 외부 AI/LLM으로 전송하지 않으며
  오직 로컬 pandas/numpy 연산으로만 분석한다.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode

import gspread
import numpy as np
import pandas as pd
import requests
import streamlit as st
from google.oauth2.service_account import Credentials

# ---------------------------------------------------------------------------
# 상수 및 워크시트 스키마 정의
# ---------------------------------------------------------------------------

GOOGLE_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

STRAVA_AUTH_URL = "https://www.strava.com/oauth/authorize"
STRAVA_TOKEN_URL = "https://www.strava.com/oauth/token"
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
# Google Sheets 연결 및 스키마 자동 초기화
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
    """users, tokens, activities 3개 워크시트와 첫 행 헤더를 자동 초기화한다."""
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

        first_row = ws.row_values(1)
        # 첫 행 헤더가 비어 있는 경우에만 헤더 자동 삽입
        if not first_row or all(str(cell).strip() == "" for cell in first_row):
            ws.update(values=[headers], range_name="A1")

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
    """users 시트 행을 세션 저장용 사용자 딕셔너리(비밀번호 해시 제외)로 변환한다."""
    return {
        "user_id": str(row["user_id"]).strip(),
        "username": str(row["username"]).strip(),
        "nickname": str(row["nickname"]).strip(),
        "ftp_w": _safe_float(row["ftp_w"], 200.0),
        "weight_kg": _safe_float(row["weight_kg"], 70.0),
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
) -> tuple[bool, str, dict[str, Any] | None]:
    """초대 코드 없이 신규 회원을 즉시 등록한다."""
    clean_username = username.strip().lower()
    clean_nickname = nickname.strip()

    if not re.fullmatch(r"[a-z0-9_.-]{3,30}", clean_username):
        return False, "아이디는 3~30자의 영문 소문자, 숫자, `_`, `.`, `-`만 사용할 수 있습니다.", None
    if len(password) < 6:
        return False, "비밀번호는 최소 6자 이상 입력해 주세요.", None
    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0:
        return False, "FTP(W)와 체중(kg)은 0보다 큰 값이어야 합니다.", None

    users_df = read_worksheet_df(users_ws, WORKSHEET_SCHEMAS["users"])
    if not users_df.empty:
        existing_usernames = users_df["username"].astype(str).str.strip().str.lower()
        if (existing_usernames == clean_username).any():
            return False, "이미 사용 중인 아이디입니다. 다른 아이디를 입력해 주세요.", None

    user_id = uuid.uuid4().hex
    password_hash = hash_password(password)
    created_at = datetime.now(timezone.utc).isoformat()
    role = "member"

    new_row = [
        user_id,
        clean_username,
        password_hash,
        clean_nickname,
        round(float(ftp_w), 1),
        round(float(weight_kg), 1),
        role,
        created_at,
    ]
    users_ws.append_row(new_row, value_input_option="USER_ENTERED")

    user_session = {
        "user_id": user_id,
        "username": clean_username,
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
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
) -> tuple[bool, str, dict[str, Any] | None]:
    """로그인 본인(user_id)의 닉네임, FTP, 체중만 안전하게 수정한다."""
    clean_nickname = nickname.strip()
    if not clean_nickname:
        return False, "닉네임을 입력해 주세요.", None
    if ftp_w <= 0 or weight_kg <= 0:
        return False, "FTP(W)와 체중(kg)은 0보다 큰 값이어야 합니다.", None

    row_idx = _find_row_index_by_value(users_ws, "user_id", user_id)
    if row_idx is None:
        return False, "회원 정보를 찾을 수 없습니다.", None

    current_row = users_ws.row_values(row_idx)
    expected_len = len(WORKSHEET_SCHEMAS["users"])
    if len(current_row) < expected_len:
        current_row = current_row + [""] * (expected_len - len(current_row))

    updated_row = [
        str(user_id).strip(),
        current_row[1],  # username 보존
        current_row[2],  # password_hash 보존
        clean_nickname,
        round(float(ftp_w), 1),
        round(float(weight_kg), 1),
        current_row[6] or "member",
        current_row[7],
    ]
    end_col = _col_index_to_letter(expected_len)
    users_ws.update(values=[updated_row], range_name=f"A{row_idx}:{end_col}{row_idx}")

    updated_user = {
        "user_id": str(user_id).strip(),
        "username": str(current_row[1]).strip(),
        "nickname": clean_nickname,
        "ftp_w": round(float(ftp_w), 1),
        "weight_kg": round(float(weight_kg), 1),
        "role": str(current_row[6]).strip() or "member",
        "created_at": str(current_row[7]).strip(),
    }
    return True, "프로필이 업데이트되었습니다.", updated_user


# ---------------------------------------------------------------------------
# Strava OAuth 연동, 토큰 Upsert/자동 갱신 및 활동 동기화
# ---------------------------------------------------------------------------


def build_strava_auth_url(
    client_id: str,
    redirect_uri: str,
    user_id: str,
    client_secret: str,
) -> str:
    """현재 로그인 user_id가 포함된 Strava OAuth 인가 URL을 생성한다."""
    state = create_oauth_state(user_id=user_id, client_secret=client_secret)
    params = {
        "client_id": str(client_id).strip(),
        "redirect_uri": str(redirect_uri).strip(),
        "response_type": "code",
        "approval_prompt": "auto",
        "scope": "read,activity:read_all",
        "state": state,
    }
    return f"{STRAVA_AUTH_URL}?{urlencode(params)}"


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


def analyze_user_activities(
    activities_df: pd.DataFrame,
    user_id: str,
    ftp_w: float,
    weight_kg: float,
) -> dict[str, Any]:
    """특정 user_id의 활동만 완전 격리하여 로컬 pandas/numpy로 지표를 계산한다.

    계산 항목:
    - distance_km: 주행거리(km)
    - moving_time_h: 주행시간(h)
    - elevation_gain_m: 획득고도(m)
    - avg_speed_kmh: 평균속도(km/h)
    - effective_watts: 가중평균파워(NP 우선, 없으면 평균파워)
    - w_per_kg: effective_watts / weight_kg
    - est_tss: (moving_time_s / 3600) * (effective_watts / ftp_w)^2 * 100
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

    if activities_df is None or activities_df.empty or "user_id" not in activities_df.columns:
        return {
            "activities": pd.DataFrame(columns=WORKSHEET_SCHEMAS["activities"]),
            "weekly": empty_weekly,
            "summary": empty_summary,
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

    avg_watts = df["average_watts"].to_numpy(dtype=float)
    weighted_watts = df["weighted_average_watts"].to_numpy(dtype=float)
    effective_watts = np.where(weighted_watts > 0.0, weighted_watts, avg_watts)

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

    df["start_dt"] = _parse_local_datetime_series(df["start_date_local"])
    df["distance_km"] = np.round(distance_km, 2)
    df["moving_time_h"] = np.round(moving_time_h, 2)
    df["elevation_gain_m"] = np.round(elevation_m, 1)
    df["avg_speed_kmh"] = np.round(avg_speed_kmh, 2)
    df["effective_watts"] = np.round(effective_watts, 1)
    df["w_per_kg"] = np.round(w_per_kg, 2)
    df["intensity_factor"] = np.round(intensity_factor, 3)
    df["est_tss"] = np.round(est_tss, 1)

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
        "ride_count": int(len(df)),
        "total_distance_km": round(total_distance_km, 2),
        "total_elevation_m": round(total_elevation_m, 1),
        "total_moving_time_h": round(total_moving_time_h, 2),
        "avg_speed_kmh": round(weighted_avg_speed, 2),
        "avg_w_per_kg": round(avg_w_per_kg, 2),
        "max_w_per_kg": round(max_w_per_kg, 2),
        "total_est_tss": round(total_est_tss, 1),
        "avg_est_tss": round(avg_est_tss, 1),
    }

    return {
        "activities": df,
        "weekly": weekly_df,
        "summary": summary,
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
        st.info("초대 코드 없이 바로 가입할 수 있습니다. FTP와 체중은 가입 후 언제든 수정 가능합니다.")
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
                    )
                    if ok and user:
                        st.session_state["user"] = user
                        st.success(f"{msg} 자동으로 로그인됩니다.")
                        st.rerun()
                    else:
                        st.error(msg)


def _render_dashboard(worksheets: dict[str, Any]) -> None:
    """로그인한 회원의 격리된 라이딩 분석 대시보드를 렌더링한다."""
    user = st.session_state["user"]
    current_user_id = user["user_id"]

    client_id = str(st.secrets["strava"]["client_id"]).strip()
    client_secret = str(st.secrets["strava"]["client_secret"]).strip()
    redirect_uri = str(st.secrets["strava"]["redirect_uri"]).strip()

    # 플래시 메시지 표시
    if st.session_state.get("flash_success"):
        st.success(st.session_state.pop("flash_success"))
    if st.session_state.get("flash_error"):
        st.error(st.session_state.pop("flash_error"))

    token_record = get_user_token_record(worksheets["tokens"], current_user_id)

    # -----------------------------------------------------------------------
    # 사이드바: 프로필 관리 / Strava 연동 및 동기화 / 로그아웃
    # -----------------------------------------------------------------------
    with st.sidebar:
        st.header(f"👋 {user['nickname']}님")
        ftp_wpk = user["ftp_w"] / user["weight_kg"] if user["weight_kg"] > 0 else 0.0
        st.caption(
            f"아이디: `{user['username']}` | "
            f"FTP: **{user['ftp_w']:.0f} W** | "
            f"체중: **{user['weight_kg']:.1f} kg** ({ftp_wpk:.2f} W/kg)"
        )

        st.divider()
        st.subheader("🔗 Strava 연동 및 동기화")
        auth_url = build_strava_auth_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            user_id=current_user_id,
            client_secret=client_secret,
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

            st.link_button("Strava 계정 다시 연동", auth_url, use_container_width=True)
        else:
            st.warning("아직 Strava 계정이 연동되지 않았습니다.")
            st.link_button("🟠 Strava 계정 연동하기", auth_url, use_container_width=True, type="primary")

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
                "체중 (kg)",
                min_value=30.0,
                max_value=180.0,
                value=float(user["weight_kg"]),
                step=0.5,
            )
            if st.form_submit_button("프로필 저장", use_container_width=True):
                ok, msg, updated_user = update_user_profile(
                    users_ws=worksheets["users"],
                    user_id=current_user_id,
                    nickname=edit_nickname,
                    ftp_w=edit_ftp,
                    weight_kg=edit_weight,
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

    raw_activities_df = read_worksheet_df(worksheets["activities"], WORKSHEET_SCHEMAS["activities"])
    # 최우선 user_id 격리 필터링 후 기간 필터 적용
    user_raw_df = (
        raw_activities_df[raw_activities_df["user_id"].astype(str).str.strip() == str(current_user_id).strip()].copy()
        if not raw_activities_df.empty
        else raw_activities_df
    )
    period_raw_df = filter_activities_by_period(user_raw_df, period_label)

    analysis = analyze_user_activities(
        activities_df=period_raw_df,
        user_id=current_user_id,
        ftp_w=float(user["ftp_w"]),
        weight_kg=float(user["weight_kg"]),
    )
    summary = analysis["summary"]
    analyzed_df = analysis["activities"]
    weekly_df = analysis["weekly"]

    # KPI 카드
    kpi_cols = st.columns(6)
    kpi_cols[0].metric("라이딩 횟수", f"{summary['ride_count']}회")
    kpi_cols[1].metric("총 주행거리", f"{summary['total_distance_km']:,.1f} km")
    kpi_cols[2].metric("총 획득고도", f"{summary['total_elevation_m']:,.0f} m")
    kpi_cols[3].metric("평균 속도", f"{summary['avg_speed_kmh']:.1f} km/h")
    kpi_cols[4].metric("평균 파워비", f"{summary['avg_w_per_kg']:.2f} W/kg")
    kpi_cols[5].metric("누적 추정 TSS", f"{summary['total_est_tss']:,.0f}")

    if analyzed_df.empty:
        st.info(
            "선택한 기간에 분석할 라이딩 기록이 없습니다. "
            "좌측 사이드바에서 Strava 계정을 연동한 뒤 **Strava 라이딩 동기화** 버튼을 눌러 주세요."
        )
        return

    # 주간 차트 섹션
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

    # 라이딩 상세 내역 테이블
    st.subheader("📋 라이딩 상세 기록")
    display_df = analyzed_df[
        [
            "start_date_local",
            "name",
            "sport_type",
            "distance_km",
            "moving_time_h",
            "elevation_gain_m",
            "avg_speed_kmh",
            "effective_watts",
            "w_per_kg",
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
            "sport_type": "종목",
            "distance_km": "거리 (km)",
            "moving_time_h": "주행시간 (h)",
            "elevation_gain_m": "획득고도 (m)",
            "avg_speed_kmh": "평균속도 (km/h)",
            "effective_watts": "유효파워 (W)",
            "w_per_kg": "W/kg",
            "est_tss": "추정 TSS",
            "average_heartrate": "평균심박",
            "max_heartrate": "최대심박",
        }
    )

    st.dataframe(display_df, use_container_width=True, hide_index=True)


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
