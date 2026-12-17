# automation

Jira Data Center의 Automation for Jira 룰을 내부 REST API(`/rest/cb-automation/latest/project/GLOBAL/rule`)로 조회·검색하고, projects 파일 대상 룰을 끄거나(스냅샷) 원복하는 앱입니다. `toggle_rules.py` 외에는 조회 전용입니다.

## 실행 방법

```bash
# 대화형 메뉴
python main.py automation

# CLI 바로 실행 (예시)
python main.py automation search_rules --target OPS --keyword "Connect-S/L sync ticket monitoring"
python main.py automation search_rules --target OPS --keyword "sync ticket monitoring" --email-only
python main.py automation search_rules --target OPS --export-only
```

## 룰 끄기(OFF) / 원복(ON) — `toggle_rules.py`

대상은 항상 `data/projects.txt`(또는 `--projects-file`)의 프로젝트입니다.

```bash
python apps/automation/toggle_rules.py                                   # 대화형
python apps/automation/toggle_rules.py off --target OPS                  # 미리보기 (변경 없음)
python apps/automation/toggle_rules.py off --target OPS --apply --limit 1 # 한 건만 시험
python apps/automation/toggle_rules.py off --target OPS --apply          # 전체 OFF + 스냅샷
python apps/automation/toggle_rules.py restore --snapshot output/snapshots/automation_off_ops_<시각>.json --apply
```

* 대상: 룰의 프로젝트가 **모두** 파일 안에 있는 ENABLED 룰. 파일 밖 프로젝트도 걸린 룰은 기본 제외(`--include-mixed`), 글로벌 룰은 항상 제외
* 스냅샷(`output/snapshots/automation_off_<target>_<시각>.json` + `.csv`): 끄기 **전에** 룰 원본 JSON·이전 상태를 저장하고, 건마다 결과를 기록
* 룰 목록: 관리자 전체 목록(`project/GLOBAL/rule`)을 먼저 읽고, 거기에 프로젝트 룰이 하나도 없으면 경고 후
  projects 파일의 프로젝트마다 `project/<ID>/rule` 을 따로 읽어 합칩니다 (`--per-project auto|always|never`).
  프로젝트 목록에서만 보이고 범위 정보가 없는 룰은 '범위 추정'으로 따로 보여 주고 기본 제외(`--include-inferred`).
  관리자 경로로 상태 변경이 404 면 그 룰의 프로젝트 경로로 한 번 더 시도합니다.
* 디버깅: 미리보기·실행·원복 모두 결과 JSON 의 `debug` 와 `.log` 에 버전·옵션·수집 방식·분류 건수·HTTP 호출(실패 응답 포함)·로그를,
  CSV 에 `found_via`·`scope_inferred`·`off_method`·`off_http` 등을 남깁니다. 운영환경에서
  `python main.py debug apps/automation/output/snapshots` 로 보내면 개발 PC 에서 그대로 분석할 수 있습니다.
* 룰 주소: 드라이런·실제 실행·원복 모두 처리하는 룰마다 편집 화면 주소(`<DC>/secure/AutomationGlobalAdminAction!default.jspa#/rule/<id>`)를
  콘솔에 출력하고, 미리보기·결과 CSV 의 `url` 열에 기록합니다.
* 원복은 스냅샷에서 **이 스크립트가 끈 룰만** 다시 켭니다. 원래 꺼져 있던 룰·이미 켜진 룰·삭제된 룰은 건너뜀. 여러 번 실행해도 안전
* 스냅샷의 사이트 URL과 env의 URL이 다르면 원복을 멈춤
* 끄는 방식: `PUT .../rule/{id}/state` → 미지원(404/405)이면 룰 전체 GET 후 state만 바꿔 `PUT .../rule/{id}` (`--method`로 고정)
* 끝나면 전체 룰을 다시 읽어 실제 상태를 확인. 종료 코드 0 정상 / 3 일부 실패

## 필요 환경변수 (루트 `.env`)
- `JIRA_DC_OPS_URL` / `JIRA_DC_STG_URL`
- 인증(택1, PAT 우선):
  - `JIRA_DC_OPS_TOKEN` (또는 `JIRA_DC_OPS_API_TOKEN`)
  - `JIRA_DC_OPS_USERNAME` + `JIRA_DC_OPS_PASSWORD`
- `JIRA_SSL_VERIFY` (기본 `false`)

## 출력
- `apps/automation/output/`에 JSON 및 CSV 결과 저장 (`.gitignore` 대상)
