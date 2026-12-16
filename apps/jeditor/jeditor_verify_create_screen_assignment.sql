-- Jira Data Center / MySQL·MariaDB: 화면 배치 오탐 추적용
-- 실행 위치: 운영/테스트 환경의 Jira DC DB (조회 전용 계정 권장).
-- SET은 아래 세 세션 변수만 설정하며 테이블 데이터는 변경하지 않습니다.
-- 1) 아래 프로젝트와 필드를 실제 오탐 사례로 변경하세요.
-- 2) 이슈 유형 ID를 알면 문자열로 입력하세요. NULL이면 DB의 모든 이슈 유형을 비교합니다.
--    NULL 결과에는 해당 프로젝트에서 사용하지 않는 이슈 유형도 포함됩니다.
-- 3) 동일 세션에서 전체 파일을 실행하고 [0]~[5] 결과를 각각 전달해 주세요.
-- Cloud 화면 구성은 DC DB에서 검증할 수 없습니다. DC/Cloud 중 어디에서 확인했는지도 알려 주세요.
-- XML 기본값 본문과 이슈 본문은 출력하지 않습니다.

SET @verify_project_key = 'ATCU';
SET @verify_field_id = 'customfield_19523';
SET @verify_issue_type_id = NULL; -- 예: '10001'

-- [0] 접속 DB와 입력값 검증. 프로젝트/필드가 없으면 이름 및 ID가 NULL입니다.
SELECT '[0] INPUT' AS section, VERSION() AS db_version, DATABASE() AS db_name,
    @verify_project_key AS requested_project, p.id AS project_id, p.pname AS project_name,
    @verify_field_id AS requested_field, cf.id AS customfield_numeric_id,
    cf.cfname AS field_name, @verify_issue_type_id AS requested_issue_type,
    it.pname AS requested_issue_type_name
FROM (SELECT 1 AS n) seed
LEFT JOIN project p ON p.pkey=@verify_project_key
LEFT JOIN customfield cf ON CONCAT('customfield_', cf.id)=@verify_field_id
LEFT JOIN issuetype it ON CAST(it.id AS CHAR)=@verify_issue_type_id;

-- [1] 프로젝트의 스킴 연결을 전체 확인합니다.
-- 필드 구성 스킴과 화면 스킴의 연결은 서로 다릅니다.
SELECT '[1] PROJECT ASSOCIATIONS' AS section, p.pkey AS project_key,
    na.source_node_entity, na.source_node_id, na.sink_node_entity,
    na.sink_node_id, na.association_type,
    itss.name AS issue_type_screen_scheme_name
FROM project p
LEFT JOIN nodeassociation na ON na.source_node_id=p.id AND na.source_node_entity='Project'
LEFT JOIN issuetypescreenscheme itss ON itss.id=na.sink_node_id
    AND na.sink_node_entity='IssueTypeScreenScheme'
WHERE p.pkey=@verify_project_key
ORDER BY na.sink_node_entity, na.sink_node_id;

-- [2] 연결된 화면 스킴의 원본 매핑. Create뿐 아니라 Edit/View/기본 operation도 출력합니다.
-- operation=0: Create, NULL: 기본 화면. 필드가 없어도 행을 보존합니다.
SELECT '[2] RAW SCREEN ROUTES' AS section, p.pkey AS project_key,
    na.sink_node_id AS issue_type_screen_scheme_id, itss.name AS issue_type_screen_scheme_name,
    route.id AS route_id, route.issuetype AS route_issue_type_id,
    it.pname AS route_issue_type_name,
    fss.id AS field_screen_scheme_id, fss.name AS field_screen_scheme_name,
    item.id AS screen_scheme_item_id, item.operation,
    fs.id AS screen_id, fs.name AS screen_name,
    CASE WHEN fs.id IS NULL THEN NULL ELSE EXISTS (
        SELECT 1 FROM fieldscreentab t
        JOIN fieldscreenlayoutitem li ON li.fieldscreentab=t.id
        WHERE t.fieldscreen=fs.id AND li.fieldidentifier=@verify_field_id
    ) END AS field_on_this_screen
FROM project p
LEFT JOIN nodeassociation na ON na.source_node_id=p.id
    AND na.source_node_entity='Project' AND na.sink_node_entity='IssueTypeScreenScheme'
    AND na.association_type='ProjectScheme'
LEFT JOIN issuetypescreenscheme itss ON itss.id=na.sink_node_id
LEFT JOIN issuetypescreenschemeentity route ON route.scheme=itss.id
LEFT JOIN issuetype it ON CAST(it.id AS CHAR)=CAST(route.issuetype AS CHAR)
LEFT JOIN fieldscreenscheme fss ON fss.id=route.fieldscreenscheme
LEFT JOIN fieldscreenschemeitem item ON item.fieldscreenscheme=fss.id
LEFT JOIN fieldscreen fs ON fs.id=item.fieldscreen
WHERE p.pkey=@verify_project_key
ORDER BY route.issuetype, route.id, item.operation, item.id;

-- [3] 이슈 유형별 실제 Create 화면 선택 및 필드 배치 확인.
-- A. 명시 이슈 유형 매핑이 있으면 기본(NULL/빈값/0) 매핑을 사용하지 않습니다.
-- B. Create operation=1이 있으면 기본 operation=NULL 화면을 사용하지 않습니다.
-- C. 기본 스킴 ID를 1로 추정하지 않습니다. 미연결/깨진 연결은 UNKNOWN으로 출력합니다.
-- D. 중복 연결은 여러 행으로 노출합니다. 단일 INCLUDED 행만 보고 최종 판정하지 마세요.
SELECT '[3] EFFECTIVE CREATE SCREEN' AS section, p.pkey AS project_key,
    'DC screen routing only; issue type availability in project not checked' AS scope_note,
    it.id AS issue_type_id, it.pname AS issue_type_name,
    na.sink_node_id AS issue_type_screen_scheme_id,
    route.id AS effective_route_id, route.issuetype AS route_issue_type_id,
    CASE WHEN CAST(route.issuetype AS CHAR)=CAST(it.id AS CHAR) THEN 'EXPLICIT'
         WHEN route.id IS NOT NULL THEN 'DEFAULT' ELSE 'MISSING' END AS route_selection,
    fss.id AS field_screen_scheme_id, fss.name AS field_screen_scheme_name,
    item.id AS effective_item_id, item.operation,
    CASE WHEN item.operation=0 THEN 'CREATE' WHEN item.id IS NOT NULL THEN 'DEFAULT'
         ELSE 'MISSING' END AS operation_selection,
    fs.id AS effective_screen_id, fs.name AS effective_screen_name,
    tab.id AS tab_id, tab.name AS tab_name, li.id AS layout_item_id,
    li.fieldidentifier AS matched_field_id,
    CASE WHEN na.sink_node_id IS NULL THEN 'UNKNOWN_NO_PROJECT_SCREEN_SCHEME'
         WHEN route.id IS NULL THEN 'UNKNOWN_NO_ISSUE_TYPE_ROUTE'
         WHEN fss.id IS NULL OR item.id IS NULL OR fs.id IS NULL THEN 'UNKNOWN_BROKEN_SCREEN_ROUTE'
         WHEN li.id IS NULL THEN 'ABSENT_ON_CREATE_SCREEN'
         ELSE 'INCLUDED_ON_CREATE_SCREEN' END AS screen_check
FROM project p
JOIN issuetype it ON (@verify_issue_type_id IS NULL OR CAST(it.id AS CHAR)=@verify_issue_type_id)
LEFT JOIN nodeassociation na ON na.source_node_id=p.id
    AND na.source_node_entity='Project' AND na.sink_node_entity='IssueTypeScreenScheme'
    AND na.association_type='ProjectScheme'
LEFT JOIN issuetypescreenschemeentity route ON route.scheme=na.sink_node_id AND (
    CAST(route.issuetype AS CHAR)=CAST(it.id AS CHAR) OR (
        (route.issuetype IS NULL OR CAST(route.issuetype AS CHAR) IN ('', '0'))
        AND NOT EXISTS (SELECT 1 FROM issuetypescreenschemeentity explicit_route
            WHERE explicit_route.scheme=na.sink_node_id
              AND CAST(explicit_route.issuetype AS CHAR)=CAST(it.id AS CHAR))))
LEFT JOIN fieldscreenscheme fss ON fss.id=route.fieldscreenscheme
LEFT JOIN fieldscreenschemeitem item ON item.fieldscreenscheme=fss.id AND (
    item.operation=0 OR (item.operation IS NULL AND NOT EXISTS (
        SELECT 1 FROM fieldscreenschemeitem explicit_create
        WHERE explicit_create.fieldscreenscheme=fss.id AND explicit_create.operation=0)))
LEFT JOIN fieldscreen fs ON fs.id=item.fieldscreen
LEFT JOIN fieldscreenlayoutitem li ON li.fieldidentifier=@verify_field_id
    AND EXISTS (SELECT 1 FROM fieldscreentab check_tab
        WHERE check_tab.id=li.fieldscreentab AND check_tab.fieldscreen=fs.id)
LEFT JOIN fieldscreentab tab ON tab.id=li.fieldscreentab
WHERE p.pkey=@verify_project_key
ORDER BY it.id, route.id, item.id, tab.id, li.id;

-- [4] 대상 필드가 배치된 전체 화면 역추적 (다른 프로젝트/미사용 화면일 수 있습니다).
-- [3]에는 없고 [4]에만 있다면 해당 프로젝트의 유효 Create 화면 배치가 아닙니다.
SELECT '[4] ALL SCREENS CONTAINING FIELD' AS section,
    li.fieldidentifier AS field_id, fs.id AS screen_id, fs.name AS screen_name,
    tab.id AS tab_id, tab.name AS tab_name, li.id AS layout_item_id,
    item.operation, fss.id AS field_screen_scheme_id, fss.name AS field_screen_scheme_name,
    route.scheme AS issue_type_screen_scheme_id, route.issuetype AS route_issue_type_id,
    p.pkey AS linked_project_key
FROM fieldscreenlayoutitem li
JOIN fieldscreentab tab ON tab.id=li.fieldscreentab
JOIN fieldscreen fs ON fs.id=tab.fieldscreen
LEFT JOIN fieldscreenschemeitem item ON item.fieldscreen=fs.id
LEFT JOIN fieldscreenscheme fss ON fss.id=item.fieldscreenscheme
LEFT JOIN issuetypescreenschemeentity route ON route.fieldscreenscheme=fss.id
LEFT JOIN nodeassociation na ON na.sink_node_id=route.scheme
    AND na.sink_node_entity='IssueTypeScreenScheme' AND na.source_node_entity='Project'
    AND na.association_type='ProjectScheme'
LEFT JOIN project p ON p.id=na.source_node_id
WHERE li.fieldidentifier=@verify_field_id
ORDER BY fs.id, tab.id, p.pkey, item.operation;

-- [5] 기본값 조회기가 해당 프로젝트를 대상으로 잡은 컨텍스트 근거.
-- 컨텍스트 연결은 화면 배치를 의미하지 않습니다. 기본값 XML은 길이만 출력합니다.
SELECT '[5] DEFAULT VALUE CONTEXTS' AS section, p.pkey AS project_key,
    fcs.fieldid AS field_id, fcs.id AS context_id, fcs.configname AS context_name,
    CASE WHEN cc.project IS NOT NULL THEN 'Project'
         WHEN cc.projectcategory IS NOT NULL THEN 'Category' ELSE 'Global' END AS context_scope,
    fcsi.issuetype AS context_issue_type_id, fc.id AS field_configuration_id,
    gc.id AS default_value_id, CHAR_LENGTH(gc.xmlvalue) AS default_xml_chars
FROM project p
JOIN configurationcontext cc ON cc.project=p.id OR
    (cc.project IS NULL AND cc.projectcategory IS NULL) OR
    (cc.project IS NULL AND EXISTS (SELECT 1 FROM nodeassociation category_link
        WHERE category_link.source_node_id=p.id AND category_link.source_node_entity='Project'
          AND category_link.sink_node_entity='ProjectCategory'
          AND category_link.sink_node_id=cc.projectcategory))
JOIN fieldconfigscheme fcs ON fcs.id=cc.fieldconfigscheme AND fcs.fieldid=@verify_field_id
LEFT JOIN fieldconfigschemeissuetype fcsi ON fcsi.fieldconfigscheme=fcs.id
LEFT JOIN fieldconfiguration fc ON fc.id=fcsi.fieldconfiguration AND fc.fieldid=fcs.fieldid
LEFT JOIN genericconfiguration gc ON gc.datakey=CAST(fc.id AS CHAR) AND gc.datatype='DefaultValue'
WHERE p.pkey=@verify_project_key
ORDER BY fcs.id, fcsi.issuetype, fc.id;
