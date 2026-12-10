# 지인 공유용 Strava 라이딩 분석 웹앱

지인들과 함께 사용할 수 있는 회원제 Strava 라이딩 데이터 분석 Streamlit 웹앱입니다.  
Google Sheets를 데이터베이스로 사용하며, 로그인한 회원 본인의 데이터만 엄격히 격리하여 조회·동기화·분석합니다.  
**Strava API로 수집한 모든 라이딩·생체 데이터는 외부 AI/LLM API로 전송하지 않으며**, 오직 로컬 `pandas`와 `numpy` 연산으로만 분석합니다.

---

## 주요 기능

- **간편 회원가입 및 보안 인증**: 초대 코드 없이 즉시 가입, `SHA-256 + 랜덤 Salt` 비밀번호 해싱 저장
- **회원별 데이터 격리**: 모든 조회·동기화·수정 로직이 로그인 사용자의 `user_id` 기준으로 격리
- **Google Sheets 자동 스키마 초기화**: 앱 시작 시 `users`, `tokens`, `activities` 3개 탭 및 헤더 자동 생성
- **Strava OAuth 연동 & 자동 갱신**: `state` 검증 콜백 처리, 만료 5분 전 `refresh_token` 자동 갱신, `(user_id, activity_id)` 중복 제거 라이딩 동기화
- **로컬 라이딩 분석 대시보드**: 기간별 KPI(총 거리, 획득고도, 평균속도, 평균 `W/kg`, 추정 `TSS`), 주간 바 차트, 최근 라이딩 기록 테이블

---

## 1. Google Cloud 서비스 계정 발급 및 Google Sheets 공유

1. [Google Cloud Console](https://console.cloud.google.com/)에서 프로젝트를 생성하거나 선택합니다.
2. **API 및 서비스 → 라이브러리**에서 아래 두 API를 사용 설정합니다.
   - `Google Sheets API`
   - `Google Drive API`
3. **IAM 및 관리자 → 서비스 계정**에서 새 서비스 계정을 생성합니다.
4. 생성된 서비스 계정의 **키 → 키 추가 → 새 키 만들기 → JSON**을 선택해 키 파일을 다운로드합니다.
5. Google Drive에서 새 Google 스프레드시트를 생성하고, URL의 `/d/<SPREADSHEET_ID>/edit`에서 `SPREADSHEET_ID`를 복사합니다.
6. 스프레드시트 우측 상단의 **공유** 버튼을 누르고, 다운로드한 JSON 키의 `client_email` 주소를 **편집자(Editor)** 권한으로 초대합니다.
   - 워크시트 탭(`users`, `tokens`, `activities`)과 헤더는 앱 최초 실행 시 자동으로 생성됩니다.

---

## 2. Strava API Application 설정

1. [Strava API 설정 페이지](https://www.strava.com/settings/api)에 접속하여 애플리케이션을 생성합니다.
2. 아래 항목을 환경에 맞게 입력합니다.
   - **Website**: 예) `http://localhost:8501` (또는 배포 URL)
   - **Authorization Callback Domain**:
     - 로컬 실행 시: `localhost`
     - Streamlit Cloud 배포 시: `your-app-name.streamlit.app` *(프로토콜 `http://` 및 포트 번호 제외, 도메인만 입력)*
3. 발급된 `Client ID`와 `Client Secret`을 확인합니다.

---

## 3. 시크릿 설정 및 로컬 실행

### 1) 의존성 설치
```bash
pip install -r requirements.txt
```

### 2) `.streamlit/secrets.toml` 생성
`.streamlit/secrets.toml.example` 파일을 복사해 `.streamlit/secrets.toml` 파일을 만든 뒤 실제 키 값을 입력합니다.

```powershell
Copy-Item .streamlit/secrets.toml.example .streamlit/secrets.toml
```

> **보안 주의**: `.streamlit/secrets.toml`은 `.gitignore`에 등록되어 있습니다. 절대 공개 저장소에 커밋하지 마세요.

### 3) 앱 실행
```bash
streamlit run app.py
```

브라우저에서 `http://localhost:8501`로 접속하여 회원가입 후 Strava 계정을 연동해 사용할 수 있습니다.
