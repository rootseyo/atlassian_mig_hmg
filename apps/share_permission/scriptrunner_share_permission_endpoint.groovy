import com.atlassian.jira.bc.JiraServiceContextImpl
import com.atlassian.jira.bc.filter.SearchRequestService
import com.atlassian.jira.bc.portal.PortalPageService
import com.atlassian.jira.component.ComponentAccessor
import com.atlassian.jira.issue.search.SearchRequestManager
import com.atlassian.jira.permission.GlobalPermissionKey
import com.atlassian.jira.portal.PortalPage
import com.atlassian.jira.portal.PortalPageManager
import com.atlassian.jira.sharing.SharePermissionImpl
import com.atlassian.jira.sharing.SharedEntity
import com.atlassian.jira.sharing.type.ShareType
import com.onresolve.scriptrunner.runner.rest.common.CustomEndpointDelegate
import groovy.json.JsonBuilder
import groovy.json.JsonSlurper
import groovy.transform.BaseScript

import javax.ws.rs.core.MediaType
import javax.ws.rs.core.MultivaluedMap
import javax.ws.rs.core.Response

@BaseScript CustomEndpointDelegate delegate

/**
 * Jira DC 대시보드(PortalPage) / 필터(SearchRequest) 프로젝트 공유 권한 관리 Custom REST Endpoint
 *
 * 등록 방법:
 *   Jira DC -> ScriptRunner -> REST Endpoints -> Add New Item -> Custom endpoint
 *   Endpoint URL: <JIRA_DC_URL>/rest/scriptrunner/latest/custom/sharePermission
 *
 * 요청 예시 (POST, application/json):
 * {
 *   "action": "add" | "remove" | "inspect",
 *   "entityType": "dashboard" | "filter",
 *   "items": [
 *     {"id": 68403, "projectKey": "CWTRACK"}
 *   ],
 *   "dryRun": false
 * }
 */
sharePermission(httpMethod: "POST", groups: ["jira-administrators"]) { MultivaluedMap queryParams, String body ->
    def authCtx = ComponentAccessor.jiraAuthenticationContext
    def currentUser = authCtx.loggedInUser
    def globalPermMgr = ComponentAccessor.globalPermissionManager

    if (!currentUser || !globalPermMgr.hasPermission(GlobalPermissionKey.ADMINISTER, currentUser)) {
        return Response.status(Response.Status.FORBIDDEN)
            .type(MediaType.APPLICATION_JSON)
            .entity(new JsonBuilder([error: "Jira Administrator 권한이 필요합니다."]).toString())
            .build()
    }

    def req
    try {
        req = new JsonSlurper().parseText(body ?: "{}")
    } catch (Exception e) {
        return Response.status(Response.Status.BAD_REQUEST)
            .type(MediaType.APPLICATION_JSON)
            .entity(new JsonBuilder([error: "잘못된 JSON 본문: ${e.message}"]).toString())
            .build()
    }

    String action = (req.action ?: "").toString().toLowerCase()
    String entityType = (req.entityType ?: "").toString().toLowerCase()
    boolean dryRun = (req.dryRun == true)
    List items = (req.items instanceof List) ? (req.items as List) : []

    if (!(action in ["add", "remove", "inspect"])) {
        return Response.status(Response.Status.BAD_REQUEST)
            .type(MediaType.APPLICATION_JSON)
            .entity(new JsonBuilder([error: "action 은 add, remove, inspect 중 하나여야 합니다."]).toString())
            .build()
    }
    if (!(entityType in ["dashboard", "filter"])) {
        return Response.status(Response.Status.BAD_REQUEST)
            .type(MediaType.APPLICATION_JSON)
            .entity(new JsonBuilder([error: "entityType 은 dashboard 또는 filter 여야 합니다."]).toString())
            .build()
    }
    if (!items) {
        return Response.status(Response.Status.BAD_REQUEST)
            .type(MediaType.APPLICATION_JSON)
            .entity(new JsonBuilder([error: "items 목록이 비어 있습니다."]).toString())
            .build()
    }

    def projectManager = ComponentAccessor.projectManager
    def portalPageManager = ComponentAccessor.getComponent(PortalPageManager)
    def portalPageService = ComponentAccessor.getComponent(PortalPageService)
    def searchRequestManager = ComponentAccessor.getComponent(SearchRequestManager)
    def searchRequestService = ComponentAccessor.getComponent(SearchRequestService)

    def formatPerms = { Set perms ->
        perms.collect { p ->
            [
                type: p.type?.name ?: p.type?.toString(),
                param1: p.param1,
                param2: p.param2,
                rights: p.rights?.toString()
            ]
        }
    }

    List results = []
    int okCount = 0
    int skipCount = 0
    int failCount = 0

    items.each { item ->
        Long entityId = null
        try {
            entityId = (item.id as Long)
        } catch (ignored) {}
        String projectKey = (item.projectKey ?: "").toString().trim()

        if (!entityId) {
            results << [id: item.id, projectKey: projectKey, status: "FAIL", message: "유효하지 않은 ID"]
            failCount++
            return
        }

        def project = projectKey ? projectManager.getProjectObjByKey(projectKey) : null
        if (action != "inspect" && !project) {
            results << [id: entityId, projectKey: projectKey, status: "FAIL", message: "프로젝트를 찾을 수 없음: ${projectKey}"]
            failCount++
            return
        }

        try {
            if (entityType == "dashboard") {
                PortalPage dash = portalPageManager.getPortalPageById(entityId)
                if (!dash) {
                    results << [id: entityId, projectKey: projectKey, status: "FAIL", message: "대시보드를 찾을 수 없음"]
                    failCount++
                    return
                }
                Set existingSet = dash.permissions?.permissionSet ?: ([] as Set)
                if (action == "inspect") {
                    results << [
                        id: entityId,
                        name: dash.name,
                        owner: dash.owner?.username,
                        status: "OK",
                        permissions: formatPerms(existingSet)
                    ]
                    okCount++
                    return
                }

                String projIdStr = project.id.toString()
                def existingProjPerm = existingSet.find {
                    it.type == ShareType.Name.PROJECT && it.param1 == projIdStr && it.param2 == null
                }

                if (action == "add") {
                    if (existingProjPerm) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "SKIP", message: "이미 프로젝트 권한 존재"]
                        skipCount++
                        return
                    }
                    if (dryRun) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "DRY_RUN", message: "추가 예정"]
                        okCount++
                        return
                    }
                    Set newSet = new LinkedHashSet(existingSet)
                    newSet.add(new SharePermissionImpl(null, ShareType.Name.PROJECT, projIdStr, null))
                    def updatedDash = new PortalPage.Builder()
                        .portalPage(dash)
                        .permissions(new SharedEntity.SharePermissions(newSet))
                        .build()
                    def actingUser = dash.owner ?: currentUser
                    def ctx = new JiraServiceContextImpl(actingUser)
                    boolean isFav = portalPageService.isFavourite(actingUser, dash)
                    portalPageService.updatePortalPage(ctx, updatedDash, isFav)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                    } else {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "OK", message: "대시보드 권한 추가 완료"]
                        okCount++
                    }
                } else if (action == "remove") {
                    if (!existingProjPerm) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "SKIP", message: "해당 프로젝트 권한 없음"]
                        skipCount++
                        return
                    }
                    if (dryRun) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "DRY_RUN", message: "제거 예정"]
                        okCount++
                        return
                    }
                    Set newSet = new LinkedHashSet(existingSet)
                    newSet.remove(existingProjPerm)
                    def updatedDash = new PortalPage.Builder()
                        .portalPage(dash)
                        .permissions(new SharedEntity.SharePermissions(newSet))
                        .build()
                    def actingUser = dash.owner ?: currentUser
                    def ctx = new JiraServiceContextImpl(actingUser)
                    boolean isFav = portalPageService.isFavourite(actingUser, dash)
                    portalPageService.updatePortalPage(ctx, updatedDash, isFav)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                    } else {
                        results << [id: entityId, name: dash.name, projectKey: projectKey, status: "OK", message: "대시보드 권한 제거 완료"]
                        okCount++
                    }
                }
            } else {
                def filter = searchRequestManager.getSearchRequestById(entityId)
                if (!filter) {
                    results << [id: entityId, projectKey: projectKey, status: "FAIL", message: "필터를 찾을 수 없음"]
                    failCount++
                    return
                }
                Set existingSet = filter.permissions?.permissionSet ?: ([] as Set)
                if (action == "inspect") {
                    results << [
                        id: entityId,
                        name: filter.name,
                        owner: filter.owner?.username,
                        status: "OK",
                        permissions: formatPerms(existingSet)
                    ]
                    okCount++
                    return
                }

                String projIdStr = project.id.toString()
                def existingProjPerm = existingSet.find {
                    it.type == ShareType.Name.PROJECT && it.param1 == projIdStr && it.param2 == null
                }

                if (action == "add") {
                    if (existingProjPerm) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "SKIP", message: "이미 프로젝트 권한 존재"]
                        skipCount++
                        return
                    }
                    if (dryRun) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "DRY_RUN", message: "추가 예정"]
                        okCount++
                        return
                    }
                    Set newSet = new LinkedHashSet(existingSet)
                    newSet.add(new SharePermissionImpl(null, ShareType.Name.PROJECT, projIdStr, null))
                    filter.setPermissions(new SharedEntity.SharePermissions(newSet))
                    def actingUser = filter.owner ?: currentUser
                    def ctx = new JiraServiceContextImpl(actingUser)
                    searchRequestService.validateFilterForUpdate(ctx, filter)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                        return
                    }
                    searchRequestService.updateFilter(ctx, filter)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                    } else {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "OK", message: "필터 권한 추가 완료"]
                        okCount++
                    }
                } else if (action == "remove") {
                    if (!existingProjPerm) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "SKIP", message: "해당 프로젝트 권한 없음"]
                        skipCount++
                        return
                    }
                    if (dryRun) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "DRY_RUN", message: "제거 예정"]
                        okCount++
                        return
                    }
                    Set newSet = new LinkedHashSet(existingSet)
                    newSet.remove(existingProjPerm)
                    filter.setPermissions(new SharedEntity.SharePermissions(newSet))
                    def actingUser = filter.owner ?: currentUser
                    def ctx = new JiraServiceContextImpl(actingUser)
                    searchRequestService.validateFilterForUpdate(ctx, filter)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                        return
                    }
                    searchRequestService.updateFilter(ctx, filter)
                    if (ctx.errorCollection.hasAnyErrors()) {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "FAIL", message: "${ctx.errorCollection.errorMessages} ${ctx.errorCollection.errors}"]
                        failCount++
                    } else {
                        results << [id: entityId, name: filter.name, projectKey: projectKey, status: "OK", message: "필터 권한 제거 완료"]
                        okCount++
                    }
                }
            }
        } catch (Exception e) {
            results << [id: entityId, projectKey: projectKey, status: "FAIL", message: e.message]
            failCount++
        }
    }

    return Response.ok(
        new JsonBuilder([
            action: action,
            entityType: entityType,
            dryRun: dryRun,
            summary: [ok: okCount, skip: skipCount, fail: failCount, total: items.size()],
            results: results
        ]).toString(),
        MediaType.APPLICATION_JSON
    ).build()
}
