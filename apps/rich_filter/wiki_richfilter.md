# Confluence Rich Filter 관련 페이지 및 이관 가이드 정리

- 조회 기준: `auth.py` (`https://cloud-osci.atlassian.net`, 2026-12-16)
- 검색 결과: 총 55개 페이지 (제목 매칭 20개, `AC2` 본문 매칭 35개)

---

## 1. 핵심 이관 절차 및 주의사항 (`12-1.1.1-1. Rich Filter 애드온` 기준)

### 지원 버전 및 JCMA
- **JCMA 지원**: 전체(O) / Phase(O)
- **지원 App 버전**: Server `1.23+`, Data Center `2.1.0+` (현재 DC: `2.5.2`)
- **Phase 전략 시**: Rich Filter 데이터는 마지막 마이그레이션 플랜에서 1회 활성화 권장

### 사전/실행 절차
1. **앱 평가**: `Rich Filter` → `Needed in Cloud` (확장 애드온은 `Not needed in cloud`)
2. **Cloud 글로벌 권한 확인**: `System` → `Global permissions` → `Share dashboard and filters`에 `atlassian-addons-admin` 그룹 포함 여부 확인 (없으면 추가)
3. **Phase 마이그레이션 시**: `Jira DC` → `Manage Apps` → `Rich Filters` → `Cloud Migration (JCMA)`에서 이관할 Rich Filter / Dashboard ID를 콤마(`,`)로 지정
4. **대시보드/필터 권한**: 이관 전 대상 프로젝트를 참조하는 대시보드/필터에 프로젝트 권한이 없으면 임시 부여 후 이관 완료 시 원복 (`12-1.1.4`)

### 제한사항 및 JQL 변경 주의
- Cloud 대시보드당 **최대 20개 가젯** 지원
- Cloud 전체 **Rich Filter 5,000개 제한**, Rich Filter 1개당 **최대 50,000 이슈** 반환
- **JQL 차이**:
  - `cf[id]` 형식은 Cloud에서 변환/지원 확인 필요
  - ScriptRunner JQL (`issueFunction in subtasksOf(...)` 등)은 Cloud Enhanced Search 문법으로 전환 필요

---

## 2. CWTRACK / UPDATECARE 관련 Rich Filter 대시보드 현황

`CWTRACK` 참조 Rich Filter 대시보드 7개 모두 기존 Wave 2 과정에서 이미 Cloud로 이관된 상태입니다. (`UPDATECARE`는 0건)

| DC Dashboard ID | Cloud Dashboard ID | 대시보드 이름 | Rich Filter ID (DC) | `마이그레이션 실패 대시보드` 상태 | `Rich Filter 대시보드` 검증 | 비고 |
|---:|---:|---|---:|---|---|---|
| `64208` | `25122` | `[COASM] A1. Development (DEVTRACK + R4J workflow updated)` | `3460` | 완료 | O | JQL 내 `subtasksOf` 포함 |
| `64606` | `24195` | `MZ 주간보고용 [COASM] A1. Development (R4J workflow updated)` | `3460` | 완료 | O | JQL 내 `subtasksOf` 포함 |
| `73111` | `24662` | `[WIP][COASM] A1. Development (DEVTRACK workflow updated)` | `4079` | 완료 | O | - |
| `74000` | `24416` | `[TEST][COASM] A1. Development (R4J + DEVTRACK workflow updated)` | `4119` | 완료 | O | - |
| `74116` | `25216` | `Connect Home ESTRACK20 Dashboard` | `4152`, `4153`, `4154` | 완료 | O | RF 3개 사용 |
| `68403` | `24346` | `Profile Open Issues` | - | - | 미검증 | 이관 후 확인 필요 |
| `77904` | `25284` | `[TEST]A1. Development(1-5)` | `4281` | - | 미검증 | 이관 후 확인 필요 |

*(참고: `78102` `[TEST]A1. Development_02`는 Rich Filter 가젯 없이 `rte-text-gadget.xml`만 포함)*

---

## 3. Confluence Rich Filter 전체 페이지 목록

### 3.1 제목 매칭 페이지 (20개)

#### Wave 2
| Page ID | 제목 | 최종 수정 | URL |
|---|---|---|---|
| `24667160689` | `12-1.1.1-1. Rich Filter 애드온` | 2026-10-16 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24667160689/12-1.1.1-1.+Rich+Filter |
| `24667160750` | `12-1.1.1-1-1. Rich Filter 마이그레이션 된 항목 찾는 방법` | 2026-10-16 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24667160750/12-1.1.1-1-1.+Rich+Filter |
| `24667160772` | `12-1.1.1-1-2. WAVE 2 대상 Rich Filter, Dashboard 목록` | 2026-10-21 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24667160772/12-1.1.1-1-2.+WAVE+2+Rich+Filter+Dashboard |
| `24667160817` | `12-1.1.1-1-3. id-mapping 기반 마이그레이션 Dashboard, Rich Filter` | 2026-10-16 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24667160817/12-1.1.1-1-3.+id-mapping+Dashboard+Rich+Filter |
| `24685084734` | `12-1.1.1-1-4 RichFilter Working Query 조회` | 2026-12-08 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24685084734/12-1.1.1-1-4+RichFilter+Working+Query |
| `24734303452` | `Wave 2_Jira) - Rich Filter for Jira Dashboards` | 2026-12-13 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24734303452/Wave+2_Jira+-+Rich+Filter+for+Jira+Dashboards |
| `24736466239` | `Rich Filter` | 2026-12-13 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24736466239/Rich+Filter |
| `24736989255` | `Rich Filter 대시보드` | 2026-12-15 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24736989255/Rich+Filter |
| `24674009156` | `Rich Filter 요청 이관 목록` | 2026-10-23 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24674009156/Rich+Filter |

#### Wave 1
| Page ID | 제목 | 최종 수정 | URL |
|---|---|---|---|
| `24503746655` | `(C)11-1.1.1-1. Rich Filter 애드온` | 2026-06-16 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24503746655/C+11-1.1.1-1.+Rich+Filter |
| `24503746718` | `(C)11-1.1.1-1-1. Rich Filter 마이그레이션 된 항목 찾는 방법` | 2026-08-26 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24503746718/C+11-1.1.1-1-1.+Rich+Filter |
| `24503746755` | `(C)11-1.1.1-1-2. WAVE 1 대상 Rich Filter, Dashboard 목록` | 2026-08-12 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24503746755/C+11-1.1.1-1-2.+WAVE+1+Rich+Filter+Dashboard |
| `24554504433` | `(C)11-1.1.1-1-3. id-mapping 기반 마이그레이션 Dashboard, Rich Filter` | 2026-07-21 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24554504433/C+11-1.1.1-1-3.+id-mapping+Dashboard+Rich+Filter |
| `24601199070` | `Wave 1_Jira) - Rich Filter for Jira Dashboards` | 2026-08-23 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24601199070/Wave+1_Jira+-+Rich+Filter+for+Jira+Dashboards |
| `24600805557` | `Wave 1_이관된 Rich Filter 대시보드` | 2026-08-25 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24600805557/Wave+1_+Rich+Filter |

#### Wave 0 및 기타
| Page ID | 제목 | 최종 수정 | URL |
|---|---|---|---|
| `24427528525` | `10-1.1.1-1. Rich Filter 애드온` | 2026-05-26 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24427528525/10-1.1.1-1.+Rich+Filter |
| `24433459317` | `10-1.1.1-1-1. Rich Filter 마이그레이션 된 항목 찾는 방법` | 2026-06-01 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24433459317/10-1.1.1-1-1.+Rich+Filter |
| `24457511086` | `10-1.1.1-1-2. WAVE0 대상 Rich Filter, Dashboard 목록` | 2026-05-29 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24457511086/10-1.1.1-1-2.+WAVE0+Rich+Filter+Dashboard |
| `24532091684` | `Wave 0_Jira) - Rich Filter for Jira Dashboards` | 2026-06-28 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24532091684/Wave+0_Jira+-+Rich+Filter+for+Jira+Dashboards |
| `24531863860` | `Rich Filter 사용하는 대시보드 목록` | 2026-06-30 | https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24531863860/Rich+Filter |

### 3.2 본문 매칭 주요 `AC2` 페이지 (35개)
- [11-1.1.3 Jira DC Dashboard 프로젝트 Permission 부여 및 제거](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24593956938/11-1.1.3+Jira+DC+Dashboard+Permission) (`24593956938`)
- [12-1.1.2 Jira DC Dashboard 프로젝트 Permission 부여](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24592580611/12-1.1.2+Jira+DC+Dashboard+Permission) (`24592580611`)
- [12-1.1.4 Jira DC Dashboard 프로젝트 Permission 부여 및 제거](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24630755435/12-1.1.4+Jira+DC+Dashboard+Permission) (`24630755435`)
- [마이그레이션 실패 대시보드](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24736204123) (`24736204123`)
- [Jira Cloud 이관에 따른 JQL 동작 문제 확인 및 조치 가이드](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24699830390/Jira+Cloud+JQL) (`24699830390`)
- [Wave 2_작업 계획서_Jira](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24687902936/Wave+2_+_Jira) (`24687902936`)
- [Wave 2_작업 진행 결과_Jira (진행 중)](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24734302209/Wave+2_+_Jira) (`24734302209`)
- [Wave 2_JCMA 단계별 상세 기록](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24721588261/Wave+2_JCMA) (`24721588261`)
- [12-3.1.1 JCMA](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24666374339/12-3.1.1+JCMA) (`24666374339`)
- [Wave 2-1 cwtrack, updatecare 이관 분석](https://cloud-osci.atlassian.net/wiki/spaces/AC2/pages/24741543997/Wave+2-1+cwtrack+updatecare) (`24741543997`)
- UAT 관련: `11-4.1`, `11-4.2`, `11-4.3`, `12-4.1`, `12-4.3`, `12-4.4`, `12-4.6`, `12-4.9`
- 기타: `Wave 0/1/2` 작업 계획서·결과서·비교 검증·JCMA 상세 기록, `20-9. 추출 쿼리/개발 스크립트 모음`, `[임시] 추출 쿼리/개발 스크립트 모음`, `Jira Admin Agent 커스텀필드 병합 테스트`, 주간업무보고(`07-01`, `07-22`, `07-29`, `08-05`, `10-28`, `11-04`, `11-11`)
