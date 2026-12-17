# verification — JCMA 이관 후 검증

JCMA로 Wave를 이관한 뒤 Cloud에서 확인해야 하는 항목을 스크립트로 모아 둔 앱입니다.
모든 스크립트는 **조회 전용(GET)** 입니다.

```bash
python main.py verification          # 메뉴
```

## 1. 중복 Entity 추출 — `duplicate_entities.py`

같은 Cloud 사이트에 이전 Wave의 `(migrated)` 항목이 남아 있으므로, **이번 Wave 대상 프로젝트에 연결된**
`(migrated` 이름의 Entity만 12개 항목별로 추립니다. 결과는 Confluence 페이지
`Wave 2_Jira) 중복 Entity 이관데이터 검증` 표(항목 | 건수 | 상세 목록)에 그대로 붙여 넣을 수 있습니다.

```bash
# 대화형 (환경, Summary CSV, 매핑 zip을 물어봄)
python apps/verification/duplicate_entities.py

# 한 줄 실행
python apps/verification/duplicate_entities.py --target OPS \
  --summary-csv "input/Summary_Post-migration report_Jira_2026-12-12_15-38-50.csv" \
  --mapping input/jira_mapping_20261212.zip

# 일부 항목만 다시 실행
python apps/verification/duplicate_entities.py --target OPS --summary-csv ... --only workflow,screen
```

입력 파일은 `apps/verification/input/`에 두면 자동으로 찾아 기본값으로 제안합니다 (`input/`은 git 제외).

| # | 항목 | 추출 방법 |
|---|------|-----------|
| 1 | Issue Type | `issuetype/project?projectId=` (프로젝트별) |
| 2 | Custom Field | Wave 프로젝트 Screen 배치 필드 + `(migrated` 필드의 `context/projectmapping`에 Wave 프로젝트 포함. 글로벌 컨텍스트만 있는 필드는 `sources=global_context`로 함께 기록 |
| 3 | Status | `project/{key}/statuses` |
| 4 | Permission Scheme | `project/{key}/permissionscheme` |
| 5 | Issue Security | `project/{key}/issuesecuritylevelscheme` (404 = 스킴 없음) |
| 6 | Workflow Scheme | `workflowscheme/project?projectId=...` (50개씩 배치) |
| 7 | Workflow | Wave 프로젝트에 연결된 **모든** Workflow Scheme의 defaultWorkflow + issueTypeMappings 중 `(migrated` 이름 (ID는 `workflow/search`) |
| 8 | Issue Type Screen Scheme | `issuetypescreenscheme/project?projectId=...` (배치) |
| 9 | Screen Scheme | 8번 ITSS 전체의 `issuetypescreenscheme/mapping` → `screenscheme` |
| 10 | Screen | 9번 Screen Scheme 전체의 screens → `screens?id=` |
| 11 | Priority Scheme | `priorityscheme` 중 `(migrated` → `/{id}/projects`에 Wave 프로젝트 포함 |
| 12 | Notification Scheme | `project/{key}/notificationscheme` |

7, 9, 10번은 이름에 `(migrated`가 없는 상위 Scheme 아래에 `(migrated)` 하위 Entity가 붙는 경우도 잡기 위해,
상위 단계에서 이름으로 거르기 전의 "Wave 프로젝트에 연결된 전체"를 따라 내려갑니다.

### 산출물 (`apps/verification/output/`, git 제외)
* `wave2_duplicate_entities.json` — 항목별 `count`, `in_wave2_mapping_count`, `items`(id, name, in_wave2_mapping, wave2_project_count, wave2_project_keys 샘플, sources)
* `wave2_duplicate_entities.csv` — `category, entity_id, entity_name, in_wave2_mapping, wave2_project_count, sample_projects, sources`
* `wave2_duplicate_entities.md` — Confluence 표 (매핑 파일이 있으면 `전체(Wave2 프로젝트 연결) N / Wave2 신규 매핑분 M`, 매핑에 없는 항목은 `[매핑X]`)
* `wave2_duplicate_entities_errors.log` — 조회 실패(프로젝트/항목/URL/상태코드) JSON Lines

### ID 매핑 파일
zip 안의 csv/json을 읽습니다. Entity 유형은 `jira/classic:customField` 같은 값의 컬럼이나 파일명에서,
Cloud ID는 `cloud`/`destination`/`target`이 들어간 컬럼에서 찾습니다. 실행 로그의
`ID 매핑 파일에서 읽은 Entity 유형:` 줄에서 항목별로 제대로 읽혔는지 확인하세요. 매핑에 없는 유형은
`in_wave2_mapping`이 빈 값(판단 불가)으로 남습니다.

### 속도 / 안정성
* `--workers`(기본 6, 최대 10) 스레드로 병렬 조회, `--rate`(기본 초당 8건)로 전체 요청 속도 제한
* 429·5xx는 `Retry-After` 우선, 없으면 지수 백오프로 최대 6회 재시도. 429를 받으면 모든 스레드가 함께 대기
* 종료 코드: 0 정상, 3 일부 조회 실패(에러 로그 확인), 2 대상 프로젝트 없음

## 2. Migrated 접미사 스캔 — `migrated_suffix_scan.py`

Confluence "[현황] Migrated 접미사 스캔 결과 — hmg.atlassian.net" 페이지와 같은 형식입니다.
1번과 달리 **Wave 프로젝트와 상관없이 사이트 전체**를 봅니다.

```bash
python apps/verification/migrated_suffix_scan.py                    # 대화형
python apps/verification/migrated_suffix_scan.py --target OPS \
    --link-url https://hmg-mig-test-sandbox2.atlassian.net            # 표 링크를 다른 사이트로
python apps/verification/migrated_suffix_scan.py --target OPS --only status,notificationscheme
```

* 대상 유형 15개: 상태(`/statuses/search`, 팀관리형 포함), 워크플로우, 워크플로우 스킴, 업무 유형, 업무 유형 스킴,
  화면, 화면 스킴, 업무 유형 화면 스킴, 권한 스킴, 알림 스킴, 이슈 보안 스킴, 우선순위, 보안 레벨,
  사용자 정의 필드(`customfield`), 우선순위 스킴(`priorityscheme`)
* 접미사: 이름 끝의 `(migrated)` / `(migrated N)`. `base_name` = 접미사를 뗀 이름
* `기존동명존재(base_exists)=Y`: 같은 유형에 접미사 없는 동명 객체가 있음(대소문자·공백 무시). 보안 레벨은 같은 스킴 안에서만 비교
  → 정리 가이드의 **케이스 A(기존 객체로 통합 후 삭제)** 후보
* `설명 마커(desc_marker)`: 설명에 `(Migrated on ...)` 있음. 이름엔 접미사가 없고 설명에만 마커가 있는 항목은 정리 대상이 아니므로 별도 CSV
* `--target`: `SANDBOX`/`OPS` = `JIRA_CLOUD_<target>_*`, `AUTH` = `CONF_DOMAIN`/`CONF_EMAIL`/`CONF_API_TOKEN`(예전 auth.py 계정)
* 링크는 관리자 목록 페이지 URL(항목 이름으로 Ctrl+F)

산출물 (`output/`, git 제외): `<label>_migrated_suffix.json/.csv/.md`, `<label>_migrated_suffix.confluence.html`
(Confluence storage 형식 — 소스 편집기·REST로 페이지에 넣기용), `<label>_migrated_desc_marker.csv`, `_errors.log`.
종료 코드: 0 정상, 3 일부 유형 조회 실패(요약표에 "조회 실패"로 표시), 2 전부 실패.

## 테스트
```bash
pip install pytest
python -m pytest apps/verification/tests     # 가짜 응답으로 동작, 네트워크 사용 안 함
```
