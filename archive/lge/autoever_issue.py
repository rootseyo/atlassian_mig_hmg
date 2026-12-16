from common.jiraIssueLibNew import jiraIssueNew as jiraIssue

# HKMC Autoever Jira 이슈 정보를 관리한다. 
class AutoeverIssue(jiraIssue):

    def __init__(self): 
        super().__init__()

        # HKMC project 필드 리스트를 우선 정의한다. 
        self.FieldInfo = {
            'Project' : {'id' : 'project', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'updated' : {'id' : 'updated', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'created' : {'id' : 'created', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'Issue Type' : {'id' : 'issuetype', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'status': {'id' : 'status', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'parent': {'id' : 'parent', 'isArray' : False, 'type' : 'native', 'valueType' : 'key'},

            # ----------------------------------------------------------------------------------------------
            'Affects Version/s' : {'id' : 'versions', 'name' : 'versions', 'isArray' : True, 'type' : 'native', 'valueType' : 'name'},
            'Assignee' : {'id' : 'assignee', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Attachment' : {'id' : 'attachment', 'isArray' : True, 'type' : 'native', 'valueType' : None},
            'Comment' : {'id' : 'comment', 'isArray' : True, 'type' : 'native', 'valueType' : None},
            'Component/s' : {'id' : 'components', 'name' : 'Component', 'isArray' : True, 'type' : 'native', 'valueType' : 'name'},
            'Description' : {'id' : 'description','name':'description', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'Due Date' : {'id' : 'duedate', 'name' : 'duedate', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'Fix Version/s' : {'id' : 'fixVersions', 'isArray' : True, 'type' : 'native', 'valueType' : 'name'},
            'Labels' : {'id' : 'labels','name':'labels', 'isArray' : True, 'type' : 'native', 'valueType' : None},
            'Priority' : {'id' : 'priority', 'name' : 'priority', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Reporter' : {'id' : 'reporter', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Resolution' : {'id' : 'resolution', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Security Level' : {'id' : 'security', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Severity' : {'id' : 'priority', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'Summary' : {'id' : 'summary','name':'summary', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'Affects Version' : {'id' : 'customfield_11630', 'name' : 'Affects Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Fix Version' : {'id' : 'customfield_11629', 'name' : 'Fix Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Manager' : {'id' : 'customfield_12400', 'name' : 'Manager', 'isArray' : True, 'type' : 'multiuserpicker', 'valueType' : 'name'},
            'Co-Worker' : {'id' : 'customfield_11626', 'name' : 'Co-Worker', 'isArray' : True, 'type' : 'multiuserpicker', 'valueType' : 'name'},
            'Target region' : {'id' : 'customfield_15435', 'name' : 'Target region', 'isArray' : True, 'type' : 'multiselect', 'valueType' : 'value'},
            'First Vehicle' : {'id' : 'customfield_15434', 'name' : 'First Vehicle', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Epic Link' : {'id' : 'customfield_10002', 'name' : '큰틀 연결', 'isArray' : False, 'type' : 'com.pyxis.greenhopper.jira:gh-epic-link', 'valueType' : ''},
            'Gantt Start Date' : {'id' : 'customfield_12120', 'name' : 'Gantt Start Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'Gantt End Date' : {'id' : 'customfield_12121', 'name' : 'Gantt End Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},

            'hkmc_Project' : {'id' : 'Project', 'name' : 'Project', 'isArray' : False, 'type' : 'textfield', 'valueType' : None},
            'hkmc_Created' : {'id' : 'created', 'name' : 'created', 'isArray' : False, 'type' : 'datetime', 'valueType' : None},
            'hkmc_Creator' : {'id' : 'reporter', 'name' : 'reporter', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'hkmc_Status' : {'id' : 'status', 'name' : 'status', 'isArray' : False, 'type' : 'textfield', 'valueType' : 'name'},
            'hkmc_Updated' : {'id' : 'updated', 'name' : 'updated', 'isArray' : False, 'type' : 'datetime', 'valueType' : None},
            'hkmc_Assignee' : {'id' : 'assignee', 'name' : 'assignee', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'hkmc_Key' : {'id' : 'key', 'name' : 'key', 'isArray' : False, 'type' : 'textfield', 'valueType' : None},
            'hkmc_Link' : {'id' : 'key', 'name' : 'key', 'isArray' : False, 'type' : 'textfield', 'valueType' : None},
            'hkmc_Labels' : {'id' : 'labels', 'name' : 'labels', 'isArray' : True, 'type' : 'native', 'valueType' : ''},
            'hkmc_Priority' : {'id' : 'priority', 'name' : 'priority', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'hkmc_Affects Version' : {'id' : 'customfield_11630', 'name' : 'Affects Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Fix Version' : {'id' : 'customfield_11629', 'name' : 'Fix Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Components' : {'id' : 'components','name' : 'components', 'isArray' : True, 'type' : 'native', 'valueType' : 'name'},
            # intaek.han, 2023/09/08 http://vlm.lge.com/issue/browse/IVISPRT-22332
            'LGE_Key' : {'id' : 'customfield_15803', 'name' : 'LGE_Key', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Test Category' : {'id' : 'customfield_15802', 'name' : 'Test Category', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            # intaek.han, 2023/11/01 http://vlm.lge.com/issue/browse/IVISPRT-22536
            'Issued Date' : {'id' : 'customfield_16201', 'name' : 'Issued Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'Req Chapter' : {'id' : 'customfield_16198', 'name' : 'Req Chapter', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Req Doc Name' : {'id' : 'customfield_16197', 'name' : 'Req Doc Name', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Req ID' : {'id' : 'customfield_16199', 'name' : 'Req ID', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'SW Version' : {'id' : 'customfield_13611', 'name' : 'SW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Test Case ID' : {'id' : 'customfield_16200', 'name' : 'Test Case ID', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            # intaek.han, 2023/12/22 http://vlm.lge.com/issue/browse/IVISPRT-22865
            'Executive Summary' : {'id' : 'customfield_16515', 'name' : 'Executive Summary', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            # intaek.han, 2024/04/15 http://vlm.lge.com/issue/browse/IVISPRT-23482
            'hkmc_Resolution' : {'id' : 'resolution', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'hkmc_First Vehicle' : {'id' : 'customfield_15434', 'name' : 'First Vehicle', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_SW Version' : {'id' : 'customfield_13611', 'name' : 'SW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            
            'Problem Version' : {'id' : 'customfield_13086', 'name' : 'Problem Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Related Issues' : {'id' : 'customfield_13089', 'name' : 'Related Issues', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Region' : {'id' : 'customfield_13040', 'name' : 'Region', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_차종_전자' : {'id' : 'customfield_15316', 'name' : '차종_전자', 'isArray' : True, 'type' : 'multiselect', 'valueType' : ''},
            'hkmc_개발단계_전자' : {'id' : 'customfield_15318', 'name' : '개발단계_전자', 'isArray' : True, 'type' : 'multiselect', 'valueType' : ''},
            'hkmc_프로젝트유형_전자' : {'id' : 'customfield_15319', 'name' : '프로젝트유형_전자', 'isArray' : True, 'type' : 'multiselect', 'valueType' : ''},
            'hkmc_부품명_전자' : {'id' : 'customfield_15317', 'name' : '부품명_전자', 'isArray' : True, 'type' : 'multiselect', 'valueType' : ''},
            'hkmc_전자센터 부품여부' : {'id' : 'customfield_15322', 'name' : '전자센터 부품여부', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            
            # intaek.han, 2024/04/17 동기화 언급은 하지 않았지만, 추후 동기화 가능성으로 인하여 필드만 나열해 둔다.
            '대시보드 연결여부' : {'id' : 'customfield_15452', 'name' : '대시보드 연결여부', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            '문제등급_전자' : {'id' : 'customfield_15321', 'name' : '문제등급_전자', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            '조치부문_전자' : {'id' : 'customfield_15320', 'name' : '조치부문_전자', 'isArray' : True, 'type' : 'multiselect', 'valueType' : ''},
            '시험 진행현황' : {'id' : 'customfield_15487', 'name' : '시험 진행현황', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            '시험 필요여부' : {'id' : 'customfield_15486', 'name' : '시험 필요여부', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            # intaek.han, 2024/10/17 http://vlm.lge.com/issue/browse/IVISPRT-24743
            '차종' : {'id' : 'customfield_13226', 'name' : 'Vehicle', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Event' : {'id' : 'customfield_18212', 'name' : 'Event', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Test Environment' : {'id' : 'customfield_20628', 'name' : 'Test Environment', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            
            # intaek.han, 2025/03/11 http://vlm.lge.com/issue/browse/IVISPRT-25432
            'Branch' : {'id' : 'customfield_20050', 'name' : 'Branch', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Dependency CCC' : {'id' : 'customfield_23127', 'name' : 'Dependency CCC', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            'HMG Internal App Use' : {'id' : 'customfield_26800', 'name' : 'HMG Internal App Use', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Last Status' : {'id' : 'customfield_28812', 'name' : 'Last Status', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Spec Number(or Figma Link)' : {'id' : 'customfield_26801', 'name' : 'Spec Number(or Figma Link)', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'commit' : {'id' : 'customfield_20049', 'name' : 'commit', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            # intaek.han, 2025/03/17 http://vlm.lge.com/issue/browse/IVISPRT-25590
            'hkmc_검증대응' : {'id' : 'customfield_23425', 'name' : '검증 대응', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            
            # CCSISSUE Tracker 동기화 관련 필드
            'CCS Category' : {'id' : 'customfield_20941', 'name' : 'CCS Category', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'CCS Center' : {'id' : 'customfield_22602', 'name' : 'CCS Center', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Description (CCSISSUE)' : {'id' : 'customfield_20942', 'name' : 'Description (CCSISSUE)', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            'Epic Link_CCSISSUE' : {'id' : 'customfield_19502', 'name' : 'Epic Link', 'isArray' : False, 'type' : 'com.pyxis.greenhopper.jira:gh-epic-link', 'valueType' : ''},
            'Labels_CCSISSUE' : {'id' : 'customfield_20940', 'name' : 'Labels', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Region Info (지역)' : {'id' : 'customfield_43306', 'name' : 'Region Info (지역)', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'Root Cause' : {'id' : 'customfield_19574', 'name' : 'Root Cause', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            'Vehicle Name (차종)' : {'id' : 'customfield_20938', 'name' : 'Vehicle Name (차종)', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'LGE_Key_CCSISSUE' : {'id' : 'customfield_15803', 'name' : 'LGE_Key', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Test Category_CCSISSUE' : {'id' : 'customfield_15802', 'name' : 'Test Category', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Description (Enrollment)' : {'id' : 'description', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'LGE Spec' : {'id' : 'customfield_34200', 'name' : 'LGE Spec', 'isArray' : False, 'type' : 'radiobuttons', 'valueType' : 'value'},
            # intaek.han, 2025/07/28 http://jira.lge.com/issue/browse/IVISPRT-26521
            'SW Version_C2W' : {'id' : 'customfield_29306', 'name' : 'SW Version', 'isArray' : False, 'type' : 'version', 'valueType' : 'name'},
            'Platform' : {'id' : 'customfield_30038', 'name' : 'Platform', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'xTS 테스트 차수' : {'id' : 'customfield_40827', 'name' : 'xTS 테스트 차수', 'isArray' : True, 'type' : 'multiselect', 'valueType' : 'value'},
            'oem_assignee' : {'id' : 'assignee', 'name' : 'Assignee', 'isArray' : False, 'type' : 'native', 'valueType' : 'displayName'},
            'oem_created' : {'id' : 'created', 'name' : 'Created', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'oem_reporter' : {'id' : 'reporter', 'name' : 'Reporter', 'isArray' : False, 'type' : 'native', 'valueType' : 'displayName'},
            'oem_key' : {'id' : 'key', 'name' : 'key', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'oem_link' : {'id' : 'key', 'name' : 'key', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'oem_status' : {'id' : 'status', 'name' : 'Status', 'isArray' : False, 'type' : 'native', 'valueType' : 'name'},
            'oem_updated' : {'id' : 'updated', 'name' : 'Updated', 'isArray' : False, 'type' : 'native', 'valueType' : None},
            'Security Issue (Groups)' : {'id' : 'customfield_19518', 'name' : 'Security Issue (Groups)', 'isArray' : True, 'type' : 'multigrouppicker', 'valueType' : 'name'},
            # intaek.han, 2026/01/12 http://jira.lge.com/issue/browse/IVISPRT-27436
            'Category' : {'id' : 'customfield_19851', 'name' : 'Category', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_Category_name' : {'id' : 'customfield_19851', 'name' : 'Category', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_Comment' : {'id' : 'comment', 'name' : 'Comment', 'isArray' : False, 'type' : 'native', 'valueType' : ''},
            'hkmc_LG Tracker ID' : {'id' : 'customfield_19580', 'name' : 'LG Tracker ID', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Issue SW Version' : {'id' : 'customfield_32701', 'name' : 'Issue SW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            '원인' : {'id' : 'customfield_13058', 'name' : '원인', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            '개선 대책' : {'id' : 'customfield_15599', 'name' : '개선 대책', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            '개선일정' : {'id' : 'customfield_39302', 'name' : '개선일정', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'Module names' : {'id' : 'customfield_43124', 'name' : 'Module Name', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Epic Name' : {'id' : 'customfield_10004', 'name' : 'Epic Name', 'isArray' : False, 'type' : 'com.pyxis.greenhopper.jira:gh-epic-label', 'valueType' : ''},
            'Software Version' : {'id' : 'customfield_43001', 'name' : 'Software Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            # intaek.han, 2026/02/10 http://jira.lge.com/issue/browse/IVISPRT-27648
            'Event_HP1' : {'id' : 'customfield_19856', 'name' : 'Event Category', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'Vehicle_HP1' : {'id' : 'customfield_20639', 'name' : 'Vehicle', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            # intaek.han, 2026/02/25 http://jira.lge.com/issue/browse/IVISPRT-27744
            'Bug Evaluation' : {'id' : 'customfield_44902', 'name' : 'Bug Evaluation', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Bug Pattern' : {'id' : 'customfield_44901', 'name' : 'Bug Pattern', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Product Category' : {'id' : 'customfield_44903', 'name' : 'Product Category', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Reproducibility' : {'id' : 'customfield_44907', 'name' : 'Reproducibility', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'SW Type' : {'id' : 'customfield_44900', 'name' : 'SW Type', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Sales Market' : {'id' : 'customfield_44904', 'name' : 'Sale market', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Test Category_CAQW' : {'id' : 'customfield_44909', 'name' : 'Test Category', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'Test Environment_CAQW' : {'id' : 'customfield_44908', 'name' : 'Test Environment', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Severity_CAQW' : {'id' : 'customfield_44905', 'name' : 'Severity', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Original Created At' : {'id' : 'customfield_44910', 'name' : 'Original Created At', 'isArray' : False, 'type' : 'datetime', 'valueType' : ''},
            'Fixed version_CAQW' : {'id' : 'customfield_20800', 'name' : 'Fixed version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            # intaek.han, 2026/06/11 http://jira.lge.com/issue/browse/IVISPRT-28490
            '등급' : {'id' : 'customfield_13313', 'name' : '등급', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},

            # intaek.han, 2026/07/29 http://jira.lge.com/issue/browse/IVISPRT-28706
            'hkmc_Cause Type' : {'id' : 'customfield_34511', 'name' : 'Cause Type', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_Detailed Source' : {'id' : 'customfield_34500', 'name' : 'Detailed Source', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'hkmc_ECR/PDIS/PPR Details' : {'id' : 'customfield_12616', 'name' : 'ECR/PDIS/PPR Details', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_EO No' : {'id' : 'customfield_19530', 'name' : 'EO No', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_External Issue Link' : {'id' : 'customfield_13511', 'name' : 'External Issue Link', 'isArray' : False, 'type' : 'url', 'valueType' : ''},
            'hkmc_Fix HW Version' : {'id' : 'customfield_34518', 'name' : 'Fix HW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Fix SW Version' : {'id' : 'customfield_34517', 'name' : 'Fix SW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Fix Target Date' : {'id' : 'customfield_34508', 'name' : 'Fix Target Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'hkmc_Impact Scope' : {'id' : 'customfield_34512', 'name' : 'Impact Scope', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_Index Source' : {'id' : 'customfield_34501', 'name' : 'Index Source', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'hkmc_Issue Date' : {'id' : 'customfield_20642', 'name' : 'Issue Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'hkmc_Issue HW Version' : {'id' : 'customfield_32702', 'name' : 'Issue HW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Issue SW Version' : {'id' : 'customfield_32701', 'name' : 'Issue SW Version', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_Issue Stage' : {'id' : 'customfield_32303', 'name' : 'Issue Stage', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_Report Source' : {'id' : 'customfield_32304', 'name' : 'Report Source', 'isArray' : False, 'type' : 'select', 'valueType' : 'value'},
            'hkmc_Responsible Organization' : {'id' : 'customfield_34503', 'name' : 'Responsible Organization', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'hkmc_Top10_양산임박' : {'id' : 'customfield_34506', 'name' : 'Top10_양산임박', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_Top10_원인 불명확' : {'id' : 'customfield_34505', 'name' : 'Top10_원인 불명확', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_Top10_장기미결' : {'id' : 'customfield_34504', 'name' : 'Top10_장기미결', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_Vehicle Code' : {'id' : 'customfield_35900', 'name' : 'Vehicle Code', 'isArray' : False, 'type' : 'cascadingselect', 'valueType' : 'value'},
            'hkmc_Vehicle Code_sub' : {'id' : 'customfield_35900', 'name' : 'Vehicle Code', 'isArray' : False, 'type' : 'cascadingselect', 'valueType' : 'child'},
            'hkmc_Verification Date' : {'id' : 'customfield_34509', 'name' : 'Verification Date', 'isArray' : False, 'type' : 'datepicker', 'valueType' : ''},
            'hkmc_Verification Review' : {'id' : 'customfield_34516', 'name' : 'Verification Review', 'isArray' : False, 'type' : 'textarea', 'valueType' : ''},
            'hkmc_개선 버전' : {'id' : 'customfield_12442', 'name' : '개선 버전', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_사양 담당자' : {'id' : 'customfield_19584', 'name' : '사양 담당자', 'isArray' : True, 'type' : 'multigrouppicker', 'valueType' : 'name'},
            'hkmc_사이버보안' : {'id' : 'customfield_34507', 'name' : '사이버보안', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_제어기 명칭' : {'id' : 'customfield_32711', 'name' : '제어기 명칭', 'isArray' : False, 'type' : 'cascadingselect', 'valueType' : 'value'},
            'hkmc_제어기 명칭_sub' : {'id' : 'customfield_32711', 'name' : '제어기 명칭', 'isArray' : False, 'type' : 'cascadingselect', 'valueType' : 'child'},
            'hkmc_제어기 문제 여부' : {'id' : 'customfield_32708', 'name' : '제어기 문제 여부', 'isArray' : False, 'type' : 'radiobuttons', 'valueType' : 'value'},
            'hkmc_최초 적용 차종' : {'id' : 'customfield_15583', 'name' : '최초 적용 차종', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
            'hkmc_협력사' : {'id' : 'customfield_12107', 'name' : '협력사', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'hkmc_협조제어기 영향성' : {'id' : 'customfield_34513', 'name' : '협조제어기 영향성', 'isArray' : True, 'type' : 'multicheckboxes', 'valueType' : 'value'},
            'hkmc_협조제어기' : {'id' : 'customfield_34514', 'name' : '협조제어기', 'isArray' : True, 'type' : 'labels', 'valueType' : ''},
            'Product Name' : {'id' : 'customfield_46144', 'name' : 'Product Name', 'isArray' : False, 'type' : 'textfield', 'valueType' : ''},
        }


        self.baseFields = {
            'System' : [
                'created',
                'updated',   
                'Summary',
                'Description',
                'Issue Type',
                'Project',
                'status',
                'Priority',
                # 'Severity',
            ],
            'Bug':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Fix Version/s',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Severity',
                'Component/s',
                'Summary',
                'Comment',
                'Affects Version/s',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status' ,
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )
                'Affects Version',
                'Fix Version',
                'Manager',
                'Co-Worker',
                'Target region',
                'First Vehicle',
                'Epic Link',
                'Gantt Start Date',
                'Gantt End Date',
                'hkmc_Affects Version',
                'hkmc_Fix Version',
                'hkmc_Components',
                'LGE_Key',
                'Issued Date',
                'Req Chapter',
                'Req Doc Name',
                'Req ID',
                'SW Version',
                'Test Case ID',
                'Executive Summary',
                'hkmc_검증대응', # intaek.han, 2025/03/17 http://vlm.lge.com/issue/browse/IVISPRT-25590
                'SW Version_C2W',
            ],
            'Issue':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Fix Version/s',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Severity',
                'Component/s',
                'Summary',
                'Comment',
                'Affects Version/s',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status' ,
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )
                'Affects Version',
                'Fix Version',
                'Manager',
                'Co-Worker',
                'Target region',
                'First Vehicle',
                'Epic Link',
                'Gantt Start Date',
                'Gantt End Date',
                'hkmc_Affects Version',
                'hkmc_Fix Version',
                'hkmc_Components',
                # intaek.han, 2023/09/08 http://vlm.lge.com/issue/browse/IVISPRT-22332
                'LGE_Key',
                'Executive Summary',
                'hkmc_검증대응', # intaek.han, 2025/03/17 http://vlm.lge.com/issue/browse/IVISPRT-25590
                'Test Case ID',
            ],
            # intaek.han, 2024/04/15 http://vlm.lge.com/issue/browse/IVISPRT-23482
            '양산 이슈':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Severity',
                'Component/s',
                'Summary',
                'Comment',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status' ,
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'Affects Version',
                'Fix Version',
                'First Vehicle',
                'hkmc_Affects Version',
                'hkmc_Fix Version',
                'hkmc_Components',
                'hkmc_First Vehicle',
                'hkmc_SW Version',
                'Executive Summary',
                'LGE_Key',
                'hkmc_검증대응', # intaek.han, 2025/03/17 http://vlm.lge.com/issue/browse/IVISPRT-25590
                'Test Case ID',
                'Fix Version/s',
                '차종',
            ],
            'Improvement':[
                'Resolution',
                'Environment',
                'Reproducibility',
                # 'Reproducibility',
                'Labels',
                'Reporter',
                'Rework reason',
                'Reopen reason',
                'Description',
                'Fix Version/s',
                'Priority',
                'DEV_Test_Case',
                'DEV_Expected_Side_Effect',
                'Q_Test_Case',
                'DEV_Test_Result',
                'Dev_Change_Type',
                # 'Q_Test_Result',
                'Attachment',
                'Assignee',
                'Due Date',
                'CommitMerged',
                'Validation Result',
                'Defect Type',
                'Corrective Action',
                'Rework reason',
                'Reopen reason',
                # 'Bug Category',
                'Test Location',
                'Test Case ID',
                'Test Vehicle info',
                'NPI Event',
                'NPI Event Order',
                'Sales Market',
                'Defect Root Cause',
                'Test Part',
                'Test Category',
                'Test Environment',
                'Reproducibility',
                # 'Severity',
                'Report Team',
                'Component/s',
                # 'Start Date',
                # 'Summary',
                # 'Comment',
                'Affects Version/s',
                # 'Security Level',                
   
            ],
            'New Feature':[
                'Resolution',
                'Environment',
                'Reproducibility',
                # 'Reproducibility',
                'Labels',
                'Reporter',
                'Rework reason',
                'Reopen reason',
                'Description',
                'Fix Version/s',
                'Priority',
                'DEV_Test_Case',
                'DEV_Expected_Side_Effect',
                'Q_Test_Case',
                'DEV_Test_Result',
                'Dev_Change_Type',
                # 'Q_Test_Result',
                'Attachment',
                'Assignee',
                'Due Date',
                'CommitMerged',
                'Validation Result',
                'Defect Type',
                'Corrective Action',
                'Rework reason',
                'Reopen reason',
                # 'Bug Category',
                'Test Location',
                'Test Case ID',
                'Test Vehicle info',
                'NPI Event',
                'NPI Event Order',
                'Sales Market',
                'Defect Root Cause',
                'Test Part',
                'Test Category',
                'Test Environment',
                'Reproducibility',
                # 'Severity',
                'Report Team',
                'Component/s',
                # 'Start Date',
                # 'Summary',
                # 'Comment',
                'Affects Version/s',
                # 'Security Level',               
            ],
            'Request':[
                'Resolution',
                'Environment',
                'Labels',
                'Reporter',
                'Fix Version/s',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Component/s',
            ],
            'Risk':[
                'Resolution',
                'Environment',
                'Reproducibility',
                # 'Reproducibility',
                'Labels',
                'Reporter',
                'Rework reason',
                'Reopen reason',
                'Description',
                'Fix Version/s',
                'Priority',
                'DEV_Test_Case',
                'DEV_Expected_Side_Effect',
                'Q_Test_Case',
                'DEV_Test_Result',
                'Dev_Change_Type',
                # 'Q_Test_Result',
                'Attachment',
                'Assignee',
                'Due Date',
                'CommitMerged',
                'Validation Result',
                'Defect Type',
                'Corrective Action',
                'Rework reason',
                'Reopen reason',
                # 'Bug Category',
                'Test Location',
                'Test Case ID',
                'Test Vehicle info',
                'NPI Event',
                'NPI Event Order',
                'Sales Market',
                'Defect Root Cause',
                'Test Part',
                'Test Category',
                'Test Environment',
                'Reproducibility',
                # 'Severity',
                'Report Team',
                'Component/s',
                # 'Start Date',
                # 'Summary',
                # 'Comment',
                'Affects Version/s',
             
            ],
            # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
            'Specification':[
                'Labels',
                'Assignee',
                'Reporter',
                'Attachment',
                'created',
                'updated',   
                'Summary',
                'Description',
                'Executive Summary', # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                'LGE_Key',
            ],
            # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
            'Task':[
                'Labels',
                'Assignee',
                'Reporter',
                'Attachment',
                'created',
                'updated',   
                'Summary',
                'Description',
                'Executive Summary', # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                'LGE_Key',
            ],
            'Sub-task':[
                'Resolution',
                'Environment',
                'Labels',
                'Reporter',
                'Fix Version/s',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Component/s',
                'parent'
            ],
            'Question':[
                'Resolution',
                'Environment',
                'Labels',
                'Reporter',
                'Fix Version/s',
                'Priority',
                'Attachment',
                'Assignee',
                'Due Date',
                'Component/s',
                'parent'
            ],
            
            # intaek.han, 2025/03/11 http://vlm.lge.com/issue/browse/IVISPRT-25432
            'CwHmg':[
                'Labels',
                'Reporter',
                'Attachment',
                'Assignee',
                'created',
                'updated',   
                'Summary',
                'Comment',
                'Description',
                'Affects Version/s',
                'Branch',
                'Component/s',
                'Dependency CCC',
                'Fix Version/s',
                'HMG Internal App Use',
                'Last Status',
                'Priority',
                'Spec Number(or Figma Link)',
                'commit',
                'parent',
                'hkmc_Project',
                'Platform',
                'xTS 테스트 차수',
                'oem_assignee',
                'oem_created',
                'oem_reporter',
                'oem_key',
                'oem_link',
                'oem_status',
                'oem_updated',
                'Module names',
            ],
            # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'CcsIssue':[
                'Resolution',
                'Assignee',
                'Attachment',
                'CCS Category',
                'CCS Center',
                'Comment',
                'Component/s',
                'Description (CCSISSUE)',
                'Due Date',
                'Fix Version/s',
                'Labels_CCSISSUE',
                'Priority',
                'Region Info (지역)',
                'Root Cause',
                'Test Category_CCSISSUE',
                'Vehicle Name (차종)',
                'hkmc_Project',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Assignee',
                'hkmc_Key',
                'hkmc_Priority',
                'hkmc_Components',
                'LGE_Key_CCSISSUE',
            ],
            # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'Enrollment':[
                'Resolution',
                'Assignee',
                'Attachment',
                'CCS Category',
                'CCS Center',
                'Comment',
                'Component/s',
                'Description (Enrollment)',
                'Due Date',
                'Fix Version/s',
                'Labels_CCSISSUE',
                'Priority',
                'Region Info (지역)',
                'Root Cause',
                'Test Category_CCSISSUE',
                'Vehicle Name (차종)',
                'hkmc_Project',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Assignee',
                'hkmc_Key',
                'hkmc_Priority',
                'hkmc_Components',
                'LGE_Key_CCSISSUE',
            ],
            'BugHP1':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Assignee',
                'Summary',
                'Comment',
                'hkmc_Key',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'Vehicle_HP1',
            ],
            'EpicHP1':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Assignee',
                'Summary',
                'Comment',
                'hkmc_Key',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'Vehicle_HP1',
            ],
            # intaek.han, 2026/05/20 http://jira.lge.com/issue/browse/IVISPRT-28301
            'TaskCR':[
                'Resolution',
                'Labels',
                'Description',
                'Attachment',
                'Assignee',
                'Summary',
                'Comment',
                'hkmc_Key',
                'hkmc_Project',
                'hkmc_Labels',
            ],
            # intaek.han, 2026/01/12 http://jira.lge.com/issue/browse/IVISPRT-27436
            'BugPoip':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Assignee',
                'Summary',
                'Comment',
                'hkmc_Key',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'Category',
                'hkmc_Category_name',
                'hkmc_Comment',
                'hkmc_LG Tracker ID',
                'Issue SW Version',
                '개선 대책',
                '원인',
                '등급', # intaek.han, 2026/06/11 http://jira.lge.com/issue/browse/IVISPRT-28490
            ],
            # intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'CaqWBug':[
                'Resolution',
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Assignee',
                'Software Version',
                'Component/s',
                'Comment',
                'hkmc_Key',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'hkmc_LG Tracker ID',
                'Fixed version_CAQW',
            ],
            # intaek.han, 2026/08/06 http://jira.lge.com/issue/browse/IVISPRT-28706
            'PC':[
                'Labels',
                'Reporter',
                'Description',
                'Priority',
                'Attachment',
                'Component/s',
                'Comment',
                'hkmc_Key',
                'hkmc_Link',
                'hkmc_Project',
                'hkmc_Created',
                'hkmc_Creator',
                'hkmc_Status',
                'hkmc_Updated',
                'hkmc_Assignee',
                'hkmc_Labels',
                'hkmc_Priority',
                'hkmc_LG Tracker ID',
                'hkmc_Cause Type',
                'hkmc_Detailed Source',
                'hkmc_ECR/PDIS/PPR Details',
                'hkmc_EO No',
                'hkmc_External Issue Link',
                'hkmc_Fix HW Version',
                'hkmc_Fix SW Version',
                'hkmc_Fix Target Date',
                'hkmc_Impact Scope',
                'hkmc_Index Source',
                'hkmc_Issue Date',
                'hkmc_Issue HW Version',
                'hkmc_Issue SW Version',
                'hkmc_Issue Stage',
                'hkmc_Region',
                'hkmc_Report Source',
                'hkmc_Responsible Organization',
                'hkmc_Top10_양산임박',
                'hkmc_Top10_원인 불명확',
                'hkmc_Top10_장기미결',
                'hkmc_Vehicle Code',
                'hkmc_Vehicle Code_sub',
                'hkmc_Verification Date',
                'hkmc_Verification Review',
                'hkmc_개선 버전',
                'hkmc_사양 담당자',
                'hkmc_사이버보안',
                'hkmc_제어기 명칭',
                'hkmc_제어기 명칭_sub',
                'hkmc_제어기 문제 여부',
                'hkmc_최초 적용 차종',
                'hkmc_협력사',
                'hkmc_협조제어기 영향성',
                'hkmc_협조제어기',
            ],
        }     



        self.defaultScreenFields = {
            'Create':{
                'Reproducibility':'Always',
                'Description':'',
                'Priority':'P2',
                'Severity':'Major',
                'Component/s':'None',
                'Summary':'', 
            },
            'Sub-taskCreate':{
                'Description':'',
                'Priority':'P2',
                'Component/s':'None',
                'Summary':'',
                'parent':'', 
            },

            'BugCreate':{
                'Description':'',
                'Priority':'Medium',
                'Summary':'',                 
                # 'Assignee'  :'',
                # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )
                'Affects Version'   :'',
                # 'Fix Version'   : None, # intaek.han, 2025/03/05 현대 Jira Tracker에서 확인되지 않음
                'Labels'    : None,
                'Component/s'    : None,
                # intaek.han, 2023/09/11 test category 추가
                'Test Category' : '',
                # intaek.han, 2023/11/01 http://vlm.lge.com/issue/browse/IVISPRT-22536
                # 'Req Chapter' : None,
                # 'Req Doc Name' : None,
                'Req ID' : None,
                'SW Version' : '',
                'Test Case ID' : '',
                'Due Date' : None, # intaek.han, 2024/06/25 http://vlm.lge.com/issue/browse/IVISPRT-24044
                # intaek.han, 2024/10/17 http://vlm.lge.com/issue/browse/IVISPRT-24743
                '차종' : None,
                'Event' : None,
                'Test Environment' : None,
                'Affects Version/s' : None, # intaek.han, 2025/04/21 http://vlm.lge.com/issue/browse/IVISPRT-25795
                
            },
            'IssueCreate':{
                'Description':'',
                'Priority':'Medium',
                'Summary':'',                 
                # 'Fix Version'   :'', # intaek.han, 2025/03/05 현대 Jira Tracker에서 확인되지 않음
                'Labels'    : None,
                'Component/s'    : None,
                'Due Date' : None, # intaek.han, 2024/06/25 http://vlm.lge.com/issue/browse/IVISPRT-24044
                'Test Case ID' : '',
            },
            'PdCreate':{
                'Description':'',
                'Priority':'P2',
                'Test Case ID' : '',
            },
            'CcsIssueCreate':{ # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
                'Summary':'',
                'Assignee': '7233361', # jung-hun.lee@hyundai.com
                'Component/s' : None,
                'Vehicle Name (차종)' : None,
                'Region Info (지역)' : None, 
                'Labels_CCSISSUE' : None,
                'Test Category_CCSISSUE' : None,
                # 'CCS Category' : None, # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'CCS Center' : None,
                'Description (CCSISSUE)' : '',
                'Fix Version/s' : None,
                'Priority' : None,
                'Due Date' : None,
                # 'Epic Link_CCSISSUE' : 'CCSISSUE-4467', # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'LGE_Key_CCSISSUE':'',
            },
            'EnrollmentCreate':{ # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
                'Summary':'',
                'Assignee': '7233361', # jung-hun.lee@hyundai.com
                # 'Component/s' : None, # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                # 'Vehicle Name (차종)' : None, # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                'Region Info (지역)' : None, # intaek.han, 2026/01/22 현대 Jira에서 해당 필드의 타입이 변경되어 동기화 제외 http://jira.lge.com/issue/browse/IVISPRT-27568
                # 'Labels_CCSISSUE' : None, # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                # 'Test Category_CCSISSUE' : None, # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                # 'CCS Category' : None, # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'CCS Center' : None,
                'Description (Enrollment)' : '',
                'Fix Version/s' : None,
                'Due Date' : None,
                # 'Epic Link_CCSISSUE' : 'CCSISSUE-4915', # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'LGE_Key_CCSISSUE':'',
            },
            'CwHmgSubtaskCreate':{ # intaek.han, 2025/12/10 http://jira.lge.com/issue/browse/IVISPRT-27068
                'Summary':'',
                'Description': '',
                'Assignee' : None,
                'Component/s' : None,
                'Affects Version/s' : None,
                'Fix Version/s' : None,
                'Labels' : 'Connect-W',
                'Due Date' : None,
                # 'Epic Link_CCSISSUE' : None,
                'Epic Link' : None,
                'Branch':'hmgcp_14_release',
                'xTS 테스트 차수': None,
                'Platform': 'Connect-W',
                'Security Issue (Groups)' : 'connectwide-lge-users',
                'Module names': '',
            },
            # intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'CaqWBugCreate':{ 
                'Summary':'',
                'Description': '',
                'Assignee' : None,
                'Labels' : 'LGE-SYNC',
                'Priority' : 'B',
                'hkmc_LG Tracker ID' : '',
                'Software Version' : '',
                'Component/s' : None,
                'Bug Evaluation' : None,
                'Bug Pattern' : None,
                'Product Category' : None,
                'Reproducibility' : None,
                'SW Type' : None,
                'Sales Market' : None,
                'Test Category_CAQW' : '',
                'Test Environment_CAQW' : None,
                'Severity_CAQW' : None,
                'Original Created At' : None,
                'Fixed version_CAQW' : '',
            },
            # intaek.han, 2026/02/10 http://jira.lge.com/issue/browse/IVISPRT-27648
            'BugHP1Create':{ 
                'Summary':'',
                'Description': '',
                'Assignee' : None,
                'Labels' : None,
                'Priority' : 'Meduum',
                'Component/s' : None,
                'Event_HP1' : None,
                'Vehicle_HP1' : 'EA1c',
            },
            'Edit':[
                'Description',
                'Priority',
                # 'Component/s',
                'Summary',
                # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )
                'Affects Version',
                'Fix Version',
            ],
            'BugEdit':[
                'Description',
                'Priority',
                'Summary',                 
                # 'Assignee',
                # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )
                'Affects Version',
                # 'Fix Version', # intaek.han, 2025/03/05 현대 Jira Tracker에서 확인되지 않음
                'Labels',
                'Component/s',
                # intaek.han, 2023/09/11 test category 추가
                'Test Category',
                # intaek.han, 2023/11/01 http://vlm.lge.com/issue/browse/IVISPRT-22536
                'Issued Date',
                # 'Req Chapter',
                # 'Req Doc Name',
                'Req ID',
                'SW Version',
                'Test Case ID',
                'Due Date', # intaek.han, 2024/06/25 http://vlm.lge.com/issue/browse/IVISPRT-24044
                # intaek.han, 2024/10/17 http://vlm.lge.com/issue/browse/IVISPRT-24743
                '차종',
                'Event',
                'Test Environment',
                # intaek.han, 2026/01/12 version 필드 확인 안됨.
                # 'Affects Version/s', # intaek.han, 2025/04/21 http://vlm.lge.com/issue/browse/IVISPRT-25795
            ],
            'IssueEdit':[
                'Description',
                'Priority',
                'Summary',                 
                # 'Assignee',
                'Fix Version',
                'Labels',
                'Component/s',
                'Due Date', # intaek.han, 2024/06/25 http://vlm.lge.com/issue/browse/IVISPRT-24044
                'Test Case ID', # intaek.han, 2025/03/18 # intaek.han, 2025/03/18 http://vlm.lge.com/issue/browse/IVISPRT-25589
            ],
            'PdEdit':[
                'Executive Summary',
                'Labels',
                'Test Case ID', # intaek.han, 2025/03/18 # intaek.han, 2025/03/18 http://vlm.lge.com/issue/browse/IVISPRT-25589
            ],
            'CcsIssueEdit':[ # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
                'Component/s',
                'LGE_Key_CCSISSUE',
                'Vehicle Name (차종)',
                'Region Info (지역)', # intaek.han, 2026/01/22 현대 Jira에서 해당 필드의 타입이 변경되어 동기화 제외 http://jira.lge.com/issue/browse/IVISPRT-27568
                # 'CCS Category', # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'CCS Center',
                'Description (CCSISSUE)',
            ],
            'EnrollmentEdit':[ # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
                # 'Component/s', # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                'LGE_Key_CCSISSUE',
                # 'Vehicle Name (차종)', # intaek.han, 2026/03/16 http://jira.lge.com/issue/browse/IVISPRT-27887
                'Region Info (지역)', # intaek.han, 2026/01/22 현대 Jira에서 해당 필드의 타입이 변경되어 동기화 제외 http://jira.lge.com/issue/browse/IVISPRT-27568
                'CCS Center',
                # 'CCS Category', # intaek.han, 2026/02/26 http://jira.lge.com/issue/browse/IVISPRT-27769
                'Description (Enrollment)',
            ],
            'SpecificationEdit':[ # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                # 'Summary', # intaek.han, 2025/12/23 http://jira.lge.com/issue/browse/IVISPRT-27405 sync 제외
                'Description',
                'Executive Summary',
                'Labels',
            ],
            'TaskEdit':[ # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                # 'Summary', # intaek.han, 2025/12/23 http://jira.lge.com/issue/browse/IVISPRT-27405 sync 제외
                'Description',
                'Executive Summary',
                'Labels',
            ],
            # intaek.han, 2025/12/09 http://jira.lge.com/issue/browse/IVISPRT-27256
            'BugHP1Edit':[
                'Summary',
                'Description',
                'Labels',
            ],
            # intaek.han, 2025/12/09 http://jira.lge.com/issue/browse/IVISPRT-27256
            'EpicHP1Edit':[
                'Summary',
                'Description',
                'Labels',
            ],
            # intaek.han, 2026/05/20 http://jira.lge.com/issue/browse/IVISPRT-28301
            'TaskCREdit':[
                'Labels',
            ],
            'CwHmgSubtaskEdit':[
                'Description',
                'Affects Version/s',
                'xTS 테스트 차수',
                'Due Date',
                'Fix Version/s',
                'Module names',
            ],
            # intaek.han, 2025/12/09 http://jira.lge.com/issue/browse/IVISPRT-27256
            'BugPoipEdit':[
                # 'Category',
                # intaek.han, 2026/04/28 http://jira.lge.com/issue/browse/IVISPRT-28193
                '원인',
                '개선 대책',
            ],
            #  intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'CaqWBugEdit':[
                'Description',
                'Software Version',
                'Component/s',
                'Bug Evaluation',
                'Bug Pattern',
                'Product Category',
                'Reproducibility',
                'SW Type',
                'Sales Market',
                'Test Category_CAQW',
                'Test Environment_CAQW',
                'Severity_CAQW',
                'Fixed version_CAQW',
            ],
            # intaek.han, 2026/08/06 http://jira.lge.com/issue/browse/IVISPRT-28706
            'PCEdit':[
                'Description',
            ],
        }

        self.baseCreateFields = {
            'Default':self.defaultScreenFields['Create'],
            'Bug':self.defaultScreenFields['BugCreate'],
            'Issue':self.defaultScreenFields['IssueCreate'],
            'ccsIssue':self.defaultScreenFields['CcsIssueCreate'], # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'enrollment':self.defaultScreenFields['EnrollmentCreate'], # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'SubtaskCwHmg':self.defaultScreenFields['CwHmgSubtaskCreate'],
            'CaqWBug':self.defaultScreenFields['CaqWBugCreate'], # intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'BugHP1':self.defaultScreenFields['BugHP1Create'], # intaek.han, 2026/02/10 http://jira.lge.com/issue/browse/IVISPRT-27648
            
        }       

        self.baseEditFields = {
            'Default':self.defaultScreenFields['Edit'],
            'Bug':self.defaultScreenFields['BugEdit'],
            'Issue':self.defaultScreenFields['IssueEdit'],
            '양산 이슈':self.defaultScreenFields['PdEdit'],
            'ccsIssue':self.defaultScreenFields['CcsIssueEdit'], # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'enrollment':self.defaultScreenFields['EnrollmentEdit'], # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'Specification':self.defaultScreenFields['SpecificationEdit'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
            'Task':self.defaultScreenFields['TaskEdit'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
            'BugHP1':self.defaultScreenFields['BugHP1Edit'], 
            'EpicHP1':self.defaultScreenFields['EpicHP1Edit'],
            'SubtaskCwHmg':self.defaultScreenFields['CwHmgSubtaskEdit'],
            'BugPoip':self.defaultScreenFields['BugPoipEdit'],
            'CaqWBug':self.defaultScreenFields['CaqWBugEdit'], # intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'TaskCR':self.defaultScreenFields['TaskCREdit'], # intaek.han, 2026/05/20 http://jira.lge.com/issue/browse/IVISPRT-28301
            'PC':self.defaultScreenFields['PCEdit'], # intaek.han, 2026/08/06 http://jira.lge.com/issue/browse/IVISPRT-28706
            
        }   

        self.fields = {            
            'CCU2S':{    # semann, 2023/06/02: Autoever Jira 'CCU2S' Tracker specific info. ( VLM 'CCUTWO' Tracker 동기화 )  
                'Bug':{
                    'BASE':self.baseFields['Bug'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    'CREATE': self.baseCreateFields['Bug'],
                    'EDIT': self.baseEditFields['Bug'], 
                },
                # intaek.han, 2023/07/10 Issue타입 추가 동기화 요청 http://vlm.lge.com/issue/browse/IVISPRT-21984
                'Issue':{
                    'BASE':self.baseFields['Issue'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    'CREATE': self.baseCreateFields['Issue'],
                    'EDIT': self.baseEditFields['Issue'], 
                },
                # intaek.han, 2024/04/15 http://vlm.lge.com/issue/browse/IVISPRT-23482
                '양산 이슈':{
                    'BASE':self.baseFields['양산 이슈'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    # 'CREATE': self.baseCreateFields['양산 이슈'],
                    'EDIT': self.baseEditFields['양산 이슈'], 
                },
                # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
                'Specification':{
                    'BASE':self.baseFields['Specification'],
                    'EDIT': self.baseEditFields['Specification'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
                'Task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                # intaek.han, 2025/07/24 http://jira.lge.com/issue/browse/IVISPRT-26513
                'Sub-task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
                # intaek.han, 2025/05/26 http://vlm.lge.com/issue/browse/IVISPRT-26030
                '신규 사양 개발':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
            }, 
            'OTAGEN2':{    # intaek.han, 2024/02/19: http://vlm.lge.com/issue/browse/IVISPRT-23167
                'Bug':{
                    'BASE':self.baseFields['Bug'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    'CREATE': self.baseCreateFields['Bug'],
                    'EDIT': self.baseEditFields['Bug'], 
                },
                'Issue':{
                    'BASE':self.baseFields['Issue'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    'CREATE': self.baseCreateFields['Issue'],
                    'EDIT': self.baseEditFields['Issue'], 
                },
                # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
                'Specification':{
                    'BASE':self.baseFields['Specification'],
                    'EDIT': self.baseEditFields['Specification'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                # intaek.han, 2025/03/05 http://vlm.lge.com/issue/browse/IVISPRT-25518
                'Task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                # intaek.han, 2025/07/24 http://jira.lge.com/issue/browse/IVISPRT-26513
                'Sub-task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
            }, 
            'CCS1T':{    # intaek.han, 2025/03/24 http://vlm.lge.com/issue/browse/IVISPRT-25636
                'Specification':{
                    'BASE':self.baseFields['Specification'],
                    'EDIT': self.baseEditFields['Specification'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                'Task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'], # intaek.han, 2025/05/08 http://vlm.lge.com/issue/browse/IVISPRT-25882
                },
                # intaek.han, 2025/07/24 http://jira.lge.com/issue/browse/IVISPRT-26513
                'Sub-task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
            }, 
            # intaek.han, 2025/03/11 http://vlm.lge.com/issue/browse/IVISPRT-25432
            'HMGOPSPT':{
                'Bug':{
                    'BASE':self.baseFields['CwHmg'],
                     
                },
                'Task':{
                    'BASE':self.baseFields['CwHmg'],
                },
                'CCC':{
                    'BASE':self.baseFields['CwHmg'],
                },
                'Event CCC':{
                    'BASE':self.baseFields['CwHmg'],
                },
                'Question':{
                    'BASE':self.baseFields['CwHmg'],
                },
                'Request':{
                    'BASE':self.baseFields['CwHmg'],
                },
                'API Request':{
                    'BASE':self.baseFields['CwHmg'],
                },
                # intaek.han, 2025/08/05 http://jira.lge.com/issue/browse/IVISPRT-26562 Sub-task 추가
                'Sub-task':{
                    'BASE':self.baseFields['CwHmg'],
                    'CREATE': self.baseCreateFields['SubtaskCwHmg'],
                    'EDIT': self.baseEditFields['SubtaskCwHmg'],
                },
            }, 
            # intaek.han, 2025/04/02 http://vlm.lge.com/issue/browse/IVISPRT-25692
            'CCSISSUE':{
                'CCS_Issue':{
                    'BASE':self.baseFields['CcsIssue'],
                    'CREATE': self.baseCreateFields['ccsIssue'],
                    'EDIT': self.baseEditFields['ccsIssue'], 
                },
                'Enrollment':{
                    'BASE':self.baseFields['Enrollment'],
                    'CREATE': self.baseCreateFields['enrollment'],
                    'EDIT': self.baseEditFields['enrollment'], 
                },
            }, 
            # intaek.han, 2025/07/28 http://jira.lge.com/issue/browse/IVISPRT-26521
            'CCU2W':{
                'Bug':{
                    'BASE':self.baseFields['Bug'],
                    'ADD':{ 
                    },
                    'DELETE':[
                    ],
                    'CREATE': self.baseCreateFields['Bug'],
                    'EDIT': self.baseEditFields['Bug'], 
                },
                'Specification':{
                    'BASE':self.baseFields['Specification'],
                    'EDIT': self.baseEditFields['Specification'],
                },
                'Task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
                'Sub-task':{
                    'BASE':self.baseFields['Task'],
                    'EDIT': self.baseEditFields['Task'],
                },
            }, 
            # intaek.han, 2025/12/09 http://jira.lge.com/issue/browse/IVISPRT-27256
            'HMTCPASS01':{
                'Bug':{
                    'BASE':self.baseFields['BugHP1'],
                    'CREATE': self.baseCreateFields['BugHP1'], # intaek.han, 2026/02/10 http://jira.lge.com/issue/browse/IVISPRT-27648 
                    'EDIT': self.baseEditFields['BugHP1'], 
                },
                'Epic':{
                    'BASE':self.baseFields['EpicHP1'],
                    'EDIT': self.baseEditFields['EpicHP1'],
                },
                # intaek.han, 2026/01/15 http://jira.lge.com/issue/browse/IVISPRT-27517
                'Logic Problem':{
                    'BASE':self.baseFields['EpicHP1'],
                    'EDIT': self.baseEditFields['EpicHP1'],
                },
                'Log Analysis':{
                    'BASE':self.baseFields['EpicHP1'],
                    'EDIT': self.baseEditFields['EpicHP1'],
                },
            }, 
            # intaek.han, 2026/01/12 http://jira.lge.com/issue/browse/IVISPRT-27436
            'CQIW':{
                'Bug':{
                    'BASE':self.baseFields['BugPoip'],
                    'EDIT': self.baseEditFields['BugPoip'], 
                },
            },
            # intaek.han, 2026/01/30 http://jira.lge.com/issue/browse/IVISPRT-27436
            'CAQW':{
                'Bug':{
                    'BASE':self.baseFields['CaqWBug'],
                    'CREATE': self.baseCreateFields['CaqWBug'],
                    'EDIT': self.baseEditFields['CaqWBug'], 
                },
            },
            # intaek.han, 2026/05/20 http://jira.lge.com/issue/browse/IVISPRT-28301
            'CCUSPECMGR':{
                'Task':{
                    'BASE':self.baseFields['TaskCR'],
                    'EDIT': self.baseEditFields['TaskCR'], 
                },
                'Sub-task':{
                    'BASE':self.baseFields['TaskCR'],
                    'EDIT': self.baseEditFields['TaskCR'],
                },
            }, 
            # intaek.han, 2026/07/29 http://jira.lge.com/issue/browse/IVISPRT-28706
            'ICMULG':{
                '설계변경':{
                    'BASE':self.baseFields['PC'],
                    'EDIT': self.baseEditFields['PC'], 
                },
                '문제점':{
                    'BASE':self.baseFields['PC'],
                    'EDIT': self.baseEditFields['PC'], 
                },
            }, 
        }
