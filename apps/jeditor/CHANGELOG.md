# Changelog

## [Unreleased] - 대량(약 15만 이슈) 처리 속도 개선

- **댓글 변환 지원**
  - `jeditor_comment_queries.sql`: `comment_id`, `comment_author`, `comment_created`, `comment_index`(이슈 내 순서), `comment_total`, `created`(이슈 생성일) 컬럼을 추가했습니다. step2를 다시 실행해 `data_comments.jsonl`을 새로 추출해야 합니다.
  - step4 `--input data_comments.jsonl`: 이슈별로 Cloud 댓글 목록을 한 번 조회하고, 각 원본 댓글에 대응하는 Cloud 댓글을 찾아 `PUT /rest/api/3/issue/{key}/comment/{id}`로 본문을 ADF로 덮어씁니다(visibility 유지, 알림 없음). 이후 PUT 응답 또는 GET으로 결과를 검증합니다.
  - 매칭: 작성 시각이 정확히 같으면 그 댓글을 고르고, 같은 시각의 댓글이 여럿이면 이슈 내 순서로 고릅니다. 시간대 차이(15분 단위, 최대 14시간)나 순서만으로 찾은 경우에는 내용 유사도 0.5 이상이어야 합니다. 그 외에는 `COMMENT_MATCH` 실패로 남기고 수정하지 않습니다.
  - Cloud 댓글이 이미 변환 결과와 같으면 PUT을 생략합니다. 첨부·이미지 이관, ADF 검증, 내용 보존 검사는 필드와 동일하며, 32,767자를 넘는 댓글은 축약하지 않고 실패 처리합니다.
  - 필드와 댓글이 섞인 입력은 같은 이슈의 필드를 먼저 일괄 저장한 뒤 댓글을 처리합니다. `--fields comment`로 댓글만 선택할 수 있습니다.

- **실패 유형 보정 (실행 결과 289건 분석 반영)**
  - `repair_adf()` 추가 (`migration_content.py`): 검증 직전 구조 보정 단계. 행마다 셀 수가 다른 표는 직사각형으로 맞추고(셀 1개 제목 행은 전체 폭 병합, 그 외에는 빈 셀 추가, 범위를 넘는 rowspan은 잘라냄), 빈 인용문은 제거하며, 문단으로 시작하지 않는 목록 항목 앞에는 빈 문단을 넣습니다. 보정한 표가 있으면 `Ragged table normalized...` 경고를 남깁니다.
  - `markdown_adf.py`: `>`만 있는 줄(JSX 닫는 태그 등)은 빈 인용문이 아니라 `>` 텍스트로 유지하고, 하위 목록으로 시작하는 목록 항목에는 빈 문단을 넣습니다.
  - 셀 없는 표(`<table><tr><a>`) 안의 첨부 링크를 일반 텍스트로 처리하던 문제를 고쳐 첨부가 이관됩니다(ATTACHMENT_LOSS 방지).
  - 원본 이슈에 같은 파일명의 첨부가 없는 경우(0건 조회) 필드 전체를 실패시키지 않고 `[원본 첨부파일 없음: 파일명]` 텍스트로 대체한 뒤 경고 성공으로 처리합니다. 2건 이상 조회되는 경우는 기존처럼 실패합니다.
  - ADF 스키마 오류 메시지에 노드 전체 대신 가장 구체적인 원인을 표시합니다.

- **소요 시간 진단(PERF)**: 진행 화면 3번째 줄과 60초마다 로그로 `PERF | Cloud PUT n회 평균 ms (비중%) | DC 다운로드 ... | 변환 CPU ... | 429/5xx 대기 n회 Ns (%)`를 출력합니다. 비중은 전체 워커 시간 대비 비율이며, 실행 종료 시에도 한 번 출력합니다.

`VERSION`은 체크포인트 컨텍스트 해시에 포함되므로 이어하기 기록 보존을 위해 올리지 않았습니다.

### Performance (`convert_adf.py`, `export_data.py`)
- **이슈 단위 일괄 처리 (기본값)**: 입력을 먼저 색인(이슈 → 행 offset)한 뒤 이슈마다 GET 1회로 모든 대상 필드를 조회하고, 변경된 필드를 PUT 1회로 함께 저장합니다. 입력이 이슈 순으로 정렬돼 있지 않아도 묶입니다. 결과·체크포인트는 기존처럼 필드(행)별로 기록됩니다.
  - 32,767자 초과 필드, 같은 대상 필드 중복 행, 일괄 PUT 실패 시 해당 필드는 기존 필드별 PUT 경로(CONTENT_LIMIT 축약·원본 HTML 첨부 포함)로 처리합니다. 일괄 조회 실패 시 해당 이슈 전체를 필드별 처리로 전환합니다.
  - 색인 단계가 전체 건수를 계산하므로 별도 사전 집계를 생략합니다. 입력 오류는 Cloud 저장 전에 드러납니다.
  - `--no-batch`: 기존 스트리밍·필드별 GET/PUT 방식으로 실행.
- **현재 값 대량 조회**: 이슈별 GET 대신 `GET /rest/api/3/search/jql`(`key in (...)`)로 이슈 50개(`--bulk-read-size`, 1~100)씩 현재 값·첨부 목록을 읽고, 작업 스레드보다 한 묶음 앞서 미리 조회합니다.
  - 존재하지 않는 키로 JQL이 400을 반환하면 묶음을 반으로 나눠 재시도해 나머지 키는 계속 대량 조회합니다. 결과에 없는 이슈(이름 변경·권한 없음)나 요청 필드가 빠진 이슈는 이슈 GET으로 처리합니다.
  - 검색 색인은 최근 저장을 늦게 반영할 수 있으므로, 대량 조회 값으로 "변경 없음"이 나온 필드는 이슈 GET(이슈당 최대 1회)으로 재확인한 뒤에만 PUT을 생략합니다.
  - `--no-bulk-read`: 이슈별 GET으로 조회.
- **동일 값 PUT 생략**: 변환 결과가 Cloud 현재 값과 같으면 PUT/재조회를 생략하고 SUCCEEDED(`write_skipped: true`)로 기록합니다. `--force-write`로 비활성화.
- **PUT 응답 검증**: `PUT ?returnIssue=true` 응답으로 1차 검증하고, 불일치·필드 누락 시에만 GET 재조회합니다. `--verify-get`으로 기존 GET 검증 사용.
- **로컬 I/O·출력 축소**: 미리보기 JSON 1회·compact 저장, `names,schema` expand는 필드 메타데이터 확보 전까지만 요청, DC URL 목록 캐시, `--quiet`/`-q`로 행별 상세 로그 생략(실패·경고·검증 불일치는 항상 출력).

## [4.0.1] - 2026-11-25

### Fixed (P0)
- **`listItem` 내부 `heading` 변환 오류 수정 (`migration_content.py`)**:
  - `bulletList` / `orderedList` (중첩 리스트 포함)의 `listItem` 하위 `h1`~`h6` 요소를 ADF 규격에 맞게 `paragraph`로 변환하고, 불필요한 선행 빈 `paragraph` 삽입을 제거했습니다 (`Heading inside listItem converted to paragraph` 경고 기록).
  - 인라인 서식(`strong`, `em`, `underline`, `strike`, `textColor`, `link`, `hardBreak`) 및 문서 최상위 `heading`은 그대로 보존하며, 리스트 내 테이블 분리(`table` lift) 발생 시에도 `<ol start="...">` 시작 번호 연속성을 유지합니다.
- **`heading` 내부 이미지 및 첨부파일 누락 수정 (`migration_content.py`)**:
  - `h1`~`h6` 하위(중첩 `span`, `div`, `a` 포함)의 `<img>`, `<migration-image>`, `<migration-file>` 및 JEditor/Jira 첨부 링크를 탐색해 기존 `AttachmentMigrator`로 이전하고, 전후 텍스트와 `mediaSingle`을 원래 순서대로 분리합니다 (`Heading with block content converted to separate blocks` 경고 기록).
  - `<br>\r\n\t` 개행 시 불필요한 중복 `hardBreak`가 생성되지 않도록 정규화를 개선했습니다.
- **Cloud 대상 필드 스키마 사전 검증 (`adf_validation.py`, `convert_adf.py`)**:
  - `description`, `environment` 및 `com.atlassian.jira.plugin.system.customfieldtypes:textarea` (`schema.type == "string"`인 경우 포함) 필드에 대해 ADF JSON Object 전송을 허용하고, `textfield` 등 비지원 필드(`UNSUPPORTED_ADF_FIELD`) 및 스키마 미확인 커스텀 필드(`FIELD_SCHEMA_UNKNOWN`)는 PUT 이전에 차단합니다.
- **공식 Atlassian ADF JSON Schema 및 Jira 제약 검증 (`adf_validation.py`, `adf_schema.json`)**:
  - 로컬 번들된 공식 ADF JSON Schema(`adf_schema.json`, `jsonschema`) 검증과 Jira 구조 제약(빈 `text` 노드 금지, `listItem` 첫 자식 `paragraph` 강제 및 `heading` 불허, 중첩 `table` 금지, `tableRow` 논리 열 수/병합 일치, `mediaSingle` UUID 형식, 링크 URL 유효성)을 초기 변환 문서 및 축약 문서 모두에 수행합니다 (`INVALID_ADF_STRUCTURE`).
- **무응답 데이터 유실(Silent Data Loss) 차단 (`adf_validation.py`, `convert_adf.py`)**:
  - 원문 HTML과 생성된 ADF/`AttachmentMigrator` 이력을 대조하여 설명되지 않은 이미지(`IMAGE_LOSS_DETECTED`), 첨부파일(`ATTACHMENT_LOSS_DETECTED`), 본문 텍스트(`TEXT_LOSS_DETECTED`) 유실 시 Cloud 덮어쓰기를 즉시 중단합니다.
- **단계별 오류 진단 및 `results.jsonl` 실패 메타데이터 확장 (`convert_adf.py`)**:
  - 8개 실패 단계(`FIELD_READ` ~ `CLOUD_VERIFICATION`) 추적, 상세 `diagnostics` 스냅샷 저장, 동일 `INVALID_INPUT` 무의미 재시도/문자열 강제 변환 금지, `results.jsonl` 실패 레코드 필드(`source_field`, `failure_stage`, `error_type`, `http_status`, `jira_errors`, `offset`, `preview`, `write_accepted`, `verified`)를 표준화했습니다.

### Improved (P1 & P2)
- **재조회 검증 상태 분리 및 체크포인트 보호 (`convert_adf.py`)**:
  - `SUCCEEDED`, `SUCCEEDED_WITH_WARNINGS`, `VERIFICATION_FAILED`, `PREVIEW`, `SKIPPED`, `RESUMED`, `FAILED` 상태를 구분합니다.
  - PUT 성공 후 재조회가 불일치하거나 실패한 항목은 `VERIFICATION_FAILED`로 기록하고 체크포인트 완료 처리에서 제외하여 재실행 시 누락되지 않도록 개선했습니다.
- **`CONTENT_LIMIT_EXCEEDED` 처리 안정성 강화 (`convert_adf.py`)**:
  - 원본 HTML 첨부(`{이슈}_{필드명}.html`) 성공을 먼저 확인한 뒤에만 축약 안내 문구 삽입 및 덮어쓰기를 수행하며, 첨부 실패 시 `ORIGINAL_HTML_ATTACHMENT_FAILED`로 중단합니다.
  - 표 정리 시 셀 내부 링크(`link` mark)·인라인 서식·이미지를 보존하고, 비테이블 초대형 본문까지 포함해 항상 목표 길이(31,000자) 이하로 축약하며, 재실행 시 동일 SHA-256 HTML 첨부파일의 중복 업로드를 방지합니다.
- **중복 파일명 첨부파일 SHA-256 매칭 (`migration_attachments.py`)**:
  - Cloud 이슈에 동일 파일명 첨부파일이 여러 개 존재할 때 즉시 실패하지 않고, 파일 크기 및 SHA-256 해시를 대조해 일치하는 기존 첨부를 결정적으로 재사용하거나 다른 내용의 파일은 신규 업로드합니다 (원본 확인 불가 시 임의 선택 차단 `AMBIGUOUS_ATTACHMENT`).
- **SSL 인증서 검증 기본 활성화 (`convert_adf.py`)**:
  - 기본값을 `verify=True`로 전환하고 `--ca-bundle <path>` 지원 및 `--insecure` 명시 시에만 검증을 비활성화하도록 개선했습니다 (`OPS` 환경 `--insecure` 사용 시 경고 출력).
