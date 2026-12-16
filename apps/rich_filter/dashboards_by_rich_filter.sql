-- 지정한 Rich Filter ID 목록을 사용하는 Jira Dashboard 목록 조회
-- 사용법: IN (...) 안의 Rich Filter ID 목록을 원하는 ID로 교체 후 실행

SELECT
    d.id AS dashboard_id,
    d.pagename AS dashboard_name,
    d.username AS dashboard_owner,
    CAST(p.userprefvalue AS UNSIGNED) AS rich_filter_id,
    rf.NAME AS rich_filter_name,
    COUNT(DISTINCT g.id) AS gadget_count
FROM portalpage d
JOIN portletconfiguration g ON d.id = g.portalpage
JOIN gadgetuserpreference p ON g.id = p.portletconfiguration
LEFT JOIN `AO_24D977_QRFRFE0` rf
       ON rf.ID = CAST(p.userprefvalue AS UNSIGNED)
WHERE p.userprefkey = 'rf'
  AND p.userprefvalue REGEXP '^[0-9]+$'
  AND CAST(p.userprefvalue AS UNSIGNED) IN (
      3460, 4079, 4119, 4152, 4153, 4154, 4281
  )
GROUP BY
    d.id,
    d.pagename,
    d.username,
    CAST(p.userprefvalue AS UNSIGNED),
    rf.NAME
ORDER BY d.id, rich_filter_id;
