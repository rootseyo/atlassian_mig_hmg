# Atlassian 마이그레이션 도구 모음 (HMG DC → Cloud)

Jira / Confluence Data Center → Cloud 이관 작업에 쓰는 스크립트를 **앱 단위**로 모아 둔 저장소입니다.
루트의 `main.py` 하나로 앱을 고르고, 앱 안에서 실행할 스크립트를 고릅니다.

## 빠른 시작

```bash
git clone git@github.com:rootseyo/atlassian_mig_hmg.git
cd atlassian_mig_hmg
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt

cp .env.example .env      # 값 채우기 (또는 python main.py tools env_manager 로 웹 편집)
python main.py            # 대화형으로 앱 선택 → 스크립트 선택
```

```bash
python main.py --list                     # 앱 목록
python main.py jeditor                    # jeditor 메뉴로 바로 이동
python main.py transfer send_file a.py    # 앱의 항목을 바로 실행 (번호·파일명 모두 가능)
python main.py --check                    # .env 파일, 메뉴 구성 점검
python main.py --new my_app               # 새 앱 만들기 (apps/_template 복사)
```

## 구조

```
main.py              실행기: apps/*/main.py 를 찾아 메뉴로 보여 줌
env.py               공통 설정: 루트 .env 로드, 접속 정보, 공용 경로
.env.example         .env 견본 (키 이름만, 값 없음)  ← 새 키가 생기면 여기에도 추가
common/cli.py        앱 메뉴/스크립트 실행 도우미
data/                여러 앱이 같이 쓰는 입력 (projects.txt, confluence_spaces.txt)
apps/<앱>/main.py    앱 메뉴 (MENU 목록)
apps/<앱>/...        앱 스크립트, README, requirements.txt
apps/_template/      새 앱 견본
archive/             지금은 실행하지 않는 예전 코드 (참고용)
local/               개인 작업 파일 (git 제외)
```

| 앱 | 내용 |
|----|------|
| `wave` | Wave0/1/2 대상 목록 갱신, JCMA 리포트, ID 매핑 → `data/id-mappings.html` |
| `project_analysis` | 프로젝트 사전 분석, 사용량·리드 이력·업데이트일, Status/Issue Type 비교 |
| `jeditor` | JEditor 본문 → ADF 변환·이관 (Step 1~5) |
| `biggantt` | BigGantt(BigPicture) Box 이관 |
| `component_watcher` | Component Watcher 스캔·이관·검증 |
| `exalate` | Exalate 설정 보안점검, Cloud 전환 문서 |
| `rich_filter` | Rich Filter / Dashboard 추출 |
| `share_permission` | 대시보드·필터 공유 권한 |
| `user_group` | DC → Cloud 그룹 멤버 동기화 |
| `jse` | JSE JQL 리포트 |
| `confluence_pages` | 작업 공유용 Confluence 페이지 갱신 |
| `transfer` | 로컬 ↔ 테스트 환경 파일/텍스트 전송 |
| `tools` | env 웹 편집기, 보안 스캔 |

## 설정 (env)

* 접속 정보는 **루트의 `.env` 파일 하나**에서 관리합니다. git에는 올라가지 않습니다. 모든 스크립트는 `env.py`를 거쳐 이 파일만 읽습니다 (앱 폴더의 `env` 파일은 읽지 않음).
* 코드에서는 `env.py`를 통해 읽습니다. 토큰·비밀번호·개인 이메일을 코드에 직접 쓰지 마세요.

```python
import env
env.get("JIRA_CLOUD_OPS_URL")                                  # 없으면 None
env.require("JIRA_CLOUD_OPS_API_TOKEN", "Cloud 토큰", secret=True)  # 없으면 물어보고 env 에 저장
env.jira_dc("OPS"), env.jira_cloud("SANDBOX")                   # 접속 정보 묶음
env.read_list(env.PROJECTS_FILE)                                # data/projects.txt
```

* 앱 폴더의 스크립트를 직접 실행할 때도 `env.py`를 찾을 수 있도록 파일 맨 위에 아래 한 줄을 둡니다.

```python
sys.path.insert(0, str(next(p for p in Path(__file__).resolve().parents if (p / "env.py").is_file())))
```

### 파일 옮기기: send / sync (로컬 ↔ 운영/테스트 환경)
보낼 때 저장소 안 경로를 그대로 zip(`sync_<시각>.zip`)에 담아 전송 페이지에 올리고,
받는 쪽은 `sync`로 **제자리에** 넣습니다. 같은 페이지로 양방향(운영 → 로컬 결과 파일)도 됩니다.
```bash
# 보내는 쪽
python main.py send --changed                 # 커밋 안 된 수정·새 파일·삭제
python main.py send --since origin/main       # 그 이후 바뀐 것 전부
python main.py send apps/verification/ apps/automation/toggle_rules.py   # 파일·폴더 직접
python main.py send --all                     # 저장소 전체
# 받는 쪽
python main.py sync --dry-run                 # 무엇이 바뀌는지만
python main.py sync                           # 받기 → 확인 → 적용 → 첨부 삭제
```
* env·auth.py·output/·local/·input/ 은 보내지도, 덮어쓰지도 않습니다. 토큰처럼 보이는 문자열이 있으면 send 가 멈춥니다.
* 보낸 순서대로 적용, 자기가 보낸 묶음은 건너뜀, 바뀌거나 지워지는 파일은 `local/backup_repo/`에 백업, 기록은 `local/sync_log.jsonl`.
* 처음 설치(운영에 아직 아무것도 없을 때): `pack_repo.py --send` → 페이지에서 `hmg_repo.zip` 받기 → `python hmg_repo.zip --dest <폴더>`.
* `python apps/transfer/download.py` 도 같은 방식입니다: 묶음은 sync 로, `send_file`로 보낸 파일은 첨부 설명의 `repo-path` 대로 제자리에,
  경로 정보가 없는 예전 첨부만 지금 폴더에 저장합니다 (`--dry-run` 미리보기, `--keep` 첨부 남김).
* 디버깅: 운영환경에서 문제가 생기면 `python main.py debug [폴더·파일] [--run "명령"] [--note "메모"]` 로 상태(PC·설치 버전·
  설정 키 이름만·`--check`·sync 기록)와 로그·결과를 묶어 올립니다. 비밀값은 `[REDACTED]` 로 가리고 `.env`·`auth.py` 는 넣지 않습니다.
  개발 PC 에서 `python apps/transfer/download.py` → `local/debug_inbox/<이름>/` 에 풀립니다 (`DEBUG_INFO.json` 부터 보기).

### 예전 작업 폴더에서 옮겨 올 때 (운영/테스트 환경)
앱마다 흩어져 있던 `env`, `.env`, `auth.py`와 루트의 예전 이름 `env`를 루트 `.env` 하나로 합칩니다. 키는 버리거나 이름을 바꾸지 않고,
기존 루트 `.env`는 `.env.<시각>.bak`로 백업합니다. 기본은 미리보기이고, 화면에는 비밀 값을 가려서 보여 줍니다.

```bash
python apps/tools/migrate_env.py                         # 대화형
python apps/tools/migrate_env.py --source D:\WAVE_2       # 미리보기
python apps/tools/migrate_env.py --source D:\WAVE_2 --apply
```

## 실행 환경

이 저장소는 **코드 작성용**입니다. 실제 실행·검증은 테스트/운영 환경에서 합니다 (`AGENTS.md` 참고).
로컬에서 고친 파일은 `python main.py transfer send_file <파일>` 로 보내고, 테스트 환경에서 `download.py` 로 받습니다.

함께 작업하는 규칙은 [CONTRIBUTING.md](CONTRIBUTING.md)를 보세요.
