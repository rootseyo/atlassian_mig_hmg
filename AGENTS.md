# 에이전트 작업 지침 (AGENTS.md)

## 1. 작업 환경 정의 (Environment Role)
- **현재 환경**: **코드 작성 및 개발 전용 로컬 환경 (Development Only)**
- **제약 사항**: 본 로컬 환경에서는 실제 운영/연동 테스트 및 마이그레이션 스크립트를 직접 실행하지 않습니다.
  - **예외**: `https://cloud-osci.atlassian.net/` 도메인 대상 작업/스크립트는 로컬 환경에서 바로 실행 가능합니다.
- **역할**: 코드 작성, 수정, 리팩토링, 정적 분석 및 산출물 파일 전송 준비를 전담합니다.

---

## 2. 테스트 및 실행 워크플로우 (Testing & Execution Workflow)
모든 기능 테스트 및 실제 스크립트 실행은 별도로 구성된 **테스트/운영 환경**에서 수행해야 합니다.

### [기본 절차]
1. **코드 작성/수정**: 본 환경에서 필요한 기능 개발 및 코드 수정 완료.
2. **파일 전송 (로컬 -> 테스트 환경)**:
   - 수정된 스크립트 또는 설정 파일을 전송 도구(`apps/transfer/send_file.py`)를 통해 전달합니다.
   ```bash
   # 예: 특정 파일 전송
   python main.py transfer send_file apps/jeditor/convert_adf.py
   # 또는
   python apps/transfer/send_file.py apps/jeditor/convert_adf.py
   # 권장: 저장소 경로 그대로 묶어 보내기 (받는 쪽은 python main.py sync 로 제자리에 적용)
   python main.py send --changed            # 또는 파일·폴더 지정, --since <커밋>, --all
   ```
3. **테스트 환경에서 수신 및 실행**:
   - 테스트 환경에서 전달된 파일을 다운로드/복사(`download.py` 등)한 후 실행 및 검증을 진행합니다.
   - 받는 쪽: `python main.py sync` 또는 `python apps/transfer/download.py` — 둘 다 받은 파일을 저장소 제자리에 넣습니다 (처음 설치만 `python hmg_repo.zip --dest <폴더>`).
   - 테스트 결과 피드백에 따라 본 환경에서 코드를 추가 수정합니다.

---

## 3. 에이전트 행동 수칙 (Agent Guidelines)
- 사용자가 코드 작성/수정을 요청하면 본 환경에서 코드를 완성합니다.
- 사용자가 테스트 또는 실행을 요청하거나 테스트가 필요한 상황인 경우:
  - 단, `https://cloud-osci.atlassian.net/` 도메인 대상 작업은 로컬에서 직접 실행 가능합니다.
  - 그 외 도메인/환경은 현재 환경이 **코드 작성 전용 환경**임을 인지하고 로컬에서 임의로 실행하지 않습니다.
  - 테스트 환경으로 파일을 복사/전송할 수 있도록 변경된 파일 목록과 전송 방법(`python main.py transfer send_file <파일>`)을 안내합니다.
- 항상 이 규칙을 최우선으로 준수하여 작업을 진행합니다.

---

## 4. 저장소 구조 규칙 (Repository Layout)
- 루트: `main.py`(실행기), `env.py`(공통 설정), `common/`(공용 코드), `data/`(공용 입력), `apps/<앱>/`(앱별 코드).
- 앱마다 `apps/<앱>/main.py`에 `MENU`를 두고, 스크립트를 추가하면 메뉴에도 등록합니다. `python main.py --check`로 확인합니다.
- 접속 정보는 루트 설정 파일에서 `env.py`로 읽습니다 — `env`가 있으면 우선, 없으면 `.env`(둘 다 있으면 `.env`는 빠진 키만 보충). 키 이름 표준은 운영환경 `env`(= `.env.example`)이고 예전 이름은 `env.ALIASES`로 자동 연결됩니다(앱 폴더에 env 파일을 두거나 스크립트가 직접 찾지 않음 — `env.load_file()` / `env.file_values()` 사용). **토큰·비밀번호·개인 이메일을 코드에 하드코딩하지 않습니다.** 새 키는 `.env.example`에 이름만 추가합니다.
- 실행 결과·고객 데이터는 앱의 `output/`에 저장하고 커밋하지 않습니다 (`.gitignore`).
- 새 앱은 `python main.py --new <앱이름>`으로 `apps/_template`을 복사해 시작합니다.
- 자세한 협업 규칙: `CONTRIBUTING.md`
