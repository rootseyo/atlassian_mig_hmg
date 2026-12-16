from common.config import HKMC_SyncConfig as SyncConfig

from servers.hkmc.hkmc_api import HkmcAPI as TargetAPI
# from servers.hkmc.hkmc_issue import HkmcIssue as TargetIssue
# intaek.han, 2024/05/30 CCOS -> Cody 변경
from servers.autoever.autoever_ccos_issue import AutoeverCcosIssue as TargetIssue
from servers.hkmc.hkmc_dao import HkmcDAO as BaseDAO

from common.vissLogLib import VissLogAPI
from datetime import datetime, timedelta

from servers.nvlm.vlm_hkmc_issue import VlmHkmcIssue as BaseIssue
from servers.nvlm.vlm_api import VlmAPI as BaseAPI
from servers.nvlm.vlm_dao import VlmDAO 

from common.constants import CONST


class SyncVlmToCcosSw:

    logType = None
    workId = None
    prjInfo = None
    srcServer = 'VLM'

    srcApi = None
    destApi = None
    srcIssueObj = None
    destIssueObj = None
    syncDao = None

    syncPrjKey = None
    srcPrjKey = None
    destPrjKey = None
    issueType = None
    syncType = None 
    syncID = ''
    syncJobID = None
    jenkinsJobId = None
    syncJenkinsId = None
    syncCaseIssueKey = None
    syncCaseYn = None

    # log = None

    def __init__(self,serverName, SyncProjectKey, jenkinsId, syncIssueKey, syncCaseYn, jobId=0, logType="console" ):
        super().__init__()

        self.debugMode = False
        self.logType = logType
        self.jenkinsJobId = jobId
        self.workId = 0

        self.syncPrjKey = SyncProjectKey

        self.syncToBase = False  # VLM to OEM
        self.syncType = CONST._SYNC_TYPE_.SYNC_TO_TARGET

        self.syncDao = BaseDAO()
        # 현대의 여러 프로젝트와 VLM의 1개의 프로젝트가 각각 동기화 되는 경우가 있어 Config에 작성시 문제가 된다. prjInfo 정보를 가져올 때 하기 정보를 추가하여 처리
        self.targetInfo = 'HKMC_SW_VLM'
        self.prjInfo = SyncConfig(serverName, SyncProjectKey, self.targetInfo)

        self.srcServer = serverName
        self.destServer = self.prjInfo.SYNC_TARGET_SERVER_NAME

        # intaek.han, DC jira 이관 적용
        self.srcApi = BaseAPI(srcPrjKey=self.syncPrjKey)
        self.destApi = TargetAPI(server=self.prjInfo.SYNC_TARGET_HOST_URL, basic_auth=(self.prjInfo.SYNC_TARGET_USER_ID, self.prjInfo.SYNC_TARGET_USER_PASSWORD)) 

        self.srcIssueObj = BaseIssue()
        self.destIssueObj = TargetIssue()

        # Jenkins Job에서 parameter로 받아오는 값 and 단건동기화
        self.syncJenkinsId = jenkinsId
        self.syncCaseIssueKey = syncIssueKey
        self.syncCaseYn = syncCaseYn

        self.srcPrjKey = SyncProjectKey
        self.destPrjKey = self.prjInfo.SYNC_TARGET_KEY

        if self.syncToBase:
            self.srcServer, self.destServer  = (lambda a,b: (b,a))(self.srcServer, self.destServer)
            self.srcApi, self.destApi  = (lambda a,b: (b,a))(self.srcApi, self.destApi)
            self.srcIssueObj, self.destIssueObj  = (lambda a,b: (b,a))(self.srcIssueObj, self.destIssueObj)
            self.srcPrjKey, self.destPrjKey  = (lambda a,b: (b,a))(self.srcPrjKey, self.destPrjKey)
            self.prjInfo.SYNC_SOURCE_SERVER_TYPE, self.prjInfo.SYNC_TARGET_SERVER_TYPE = (lambda a,b: (b,a))(self.prjInfo.SYNC_SOURCE_SERVER_TYPE, self.prjInfo.SYNC_TARGET_SERVER_TYPE)

        self.vlog = VissLogAPI(self.prjInfo.SYNC_TARGET_NAME, self.prjInfo.SYNC_VISS_PRJ_KEY, self.syncType, self.debugMode)
        self.syncID = self.vlog.getSyncID()

        if self.syncID is None:
            print('not registered SYNC ID')
            exit(-1)

        # 이전 Job 중 Jenkins Job에서 Fail or abort인 경우 status 가 Running으로 남아있기 때문에 Fail 처리
        if(self.syncCaseYn == "N"):
            self.vlog.runningCloseJob(self.syncID, CONST._JOB_STATUS_.FAILED)

        

    #  sync begin.. 
    def run(self, lastChangedTime):
        print("run begin ...")
        synLogList=[]
        resSync = None

        # sync 대상 issue type 조회 
        issueTypeList = self.prjInfo.SYNC_TYPES
        print(issueTypeList)

        # issue Type 별 sync 수행 
        for issuTypeItem in issueTypeList:

            # sync Job 등록 
            self.syncJobID = self.vlog.startSyncJob(self.syncJenkinsId, self.syncCaseYn)
            self.issueType = issuTypeItem

            issueList, errorLog = self.getSyncIssueList(self.srcPrjKey, self.issueType, self.syncCaseYn, lastChangedTime)
            

            if issueList == False:
                print('Cannot get Issues from Src, abort syncing..')
                # self.vlog.closeSyncJob(self.syncJobID,CONST._JOB_STATUS_.FAILED, 'Cannot get Issues.. abort syncing..')
                self.vlog.closeSyncJob(self.syncJobID,CONST._JOB_STATUS_.FAILED, errorLog)
                continue

            # issue List 에 대해 sync 수행 
            resSync = self.executeSyncIssueType( issueList, self.issueType)

            # Sync job Action count
            jobCntRes = self.vlog.closeSyncJobResult(self.syncJobID)
            if(jobCntRes == False):
                print("closeSyncJobResult is False... ")

            # sync job Close
            self.vlog.closeSyncJob(self.syncJobID, CONST._JOB_STATUS_.SUCCESS )
            synLogList.append(resSync)

        print('SYNC RESULT : ')
        print(synLogList)

        return synLogList


    # sync 대상 issue list 조회 
    def getSyncIssueList(self, srcPrjKey, issueType, syncCaseYn, lastUpdated):
        res = False
        errorLog = "No Data found"
        retryCount= 3
        totalCount = 0
        issueCount = 0
        startIndex= 0
        issueList =[]
        
        # intaek.han,2024/01/26 http://vlm.lge.com/issue/browse/IVISPRT-23052
        # 조회 getQuesryString 변수 변경해야함.
        queryIssuType = issueType
        if self.prjInfo.SYNC_TO_OTHER_ISSUETYPE:
            queryIssuType = self.prjInfo.SYNC_TO_OTHER_ISSUETYPE

        jqlStr = self.getQuesryString(srcPrjKey, queryIssuType, syncCaseYn, lastUpdated)
        print(jqlStr)

        # issue type별 동기화 필드 리스트 조회 
        fieldList = self.srcIssueObj.getFieldIdList(srcPrjKey,issueType, resList=True)

        # print('fileds List .........')
        # print(fieldList)

        while(True):
            # intaek.han, DC jira 이관 적용 2025/04/17 srcPrjKey 추가
            res, errorLog = self.srcApi.getIssueList(jqlStr, startAt=startIndex, maxResults=100, fields=fieldList, srcPrjKey=self.syncPrjKey)
            if(res.total is None):
                if(retryCount > 0):
                    retryCount -= 1
                    continue
                else:
                    return False

            if(totalCount == 0):
                totalCount = res.total

            issueList.extend(res)
            issueCount += len(res)
            print("--- getting updated  Issues : %d / %d"%(issueCount, totalCount))
            if( issueCount >= totalCount ):
                break                
            startIndex = issueCount
        
        if issueList:
            res = issueList

        return res, errorLog


    def getProjectID(self, srcPrjKey):
        res = srcPrjKey

        if hasattr(self.prjInfo, 'SYNC_TARGET_ID'):
            res = self.prjInfo.SYNC_TARGET_ID

        return res




    # get id list 
    def getTrackerIDList(self, srcPrjKey, issueType):
        res = [issueType]

        if hasattr(self.prjInfo, 'SYNC_TYPES_TRACKERS'):
            trackers = self.prjInfo.SYNC_TYPES_TRACKERS[issueType]
            print('has attribute... SYNC_TYPES_TRACKERS')

            for i in trackers:
                tInfo = self.srcApi.getTrackerInfoByName(srcPrjKey,i) #[0]['uri']
                print(tInfo)
            res = [self.srcApi.getTrackerInfoByName(srcPrjKey,i)[0]['uri'].replace('/tracker/','') for i in trackers]
            

        return res


    # jql string을 리턴 
    def getQuesryString(self, srcPrjKey, issueType, syncCaseYn, lastUpdated=None):

        itemlist = 'key in (ECNUPGRADE-11307) and '
        itemlist = ''
        
        if(syncCaseYn == "Y"):
            jqlStr = itemlist + "project in (%s) and type ='%s' and reporter = oem.ivi and 'Report Team' in ('OEM', 'HKMC') and cf[35300] ~ 'SWUPDATE' and key = '%s' "%(srcPrjKey, issueType, self.syncCaseIssueKey)
        elif lastUpdated:
            jqlStr = itemlist + "project in (%s) and type ='%s' and reporter = oem.ivi and updated >='%s' and 'Report Team' in ('OEM', 'HKMC') and status not in ('Closed') and cf[35300] ~ 'SWUPDATE' "%(srcPrjKey, issueType, lastUpdated)
        else:
            jqlStr = itemlist + "project in (%s) and type ='%s' and reporter = oem.ivi and 'Report Team' in ('OEM', 'HKMC') and status not in ('Closed') and cf[35300] ~ 'SWUPDATE' "%(srcPrjKey, issueType)

        print('jql=',jqlStr)
        return jqlStr

    # issue List 를 받아 각 issue 별 동기화 수행 
    def executeSyncIssueType(self, issueList, issueType='Bug'):
        resultList ={}
        res =False
        # item 업데이트 리스트
        syncVissLogList=[]

        for srcIssue in issueList:

            if(self.debugMode):
                # Test 
                if(srcIssue.key not in ('THKMC-87', 'THKMC-88')):
                    continue

            issueItem = srcIssue.raw['fields']
            print('[',srcIssue,']', 'issue Item ..')
            srcIssueUpdated = issueItem['updated']
            srcIssueKey= srcIssue.key.replace('/','')
            # srcProjectKey=self.srcPrjKey
            srcIssue.raw['fields']['key'] = srcIssueKey

            targetIssue = None
            targetIssueKey = None
            syncStatus = CONST._JOB_STATUS_.RUNNING
            errorLog = 'sync skip..'
            diffList = []
            tmpSrcIssueKey = None
            tmpTargetIssueKey = None

            # 최근 sync info 조회 
            lastSyncInfo = self.syncDao.getSrcIssue(srcIssueKey, self.syncPrjKey, self.syncToBase)

            if lastSyncInfo:
                targetIssueKey = lastSyncInfo['target_issue_key']

            tmpSrcIssueKey = srcIssueKey
            tmpTargetIssueKey = targetIssueKey
            if self.syncToBase:
                tmpSrcIssueKey, tmpTargetIssueKey  = (lambda a,b: (b,a))(srcIssueKey, targetIssueKey)

            syncItemID = self.vlog.startSyncItem(self.syncJobID, tmpTargetIssueKey, tmpSrcIssueKey, CONST._ACTION_.REMAIN, CONST._JOB_STATUS_.UNKNOWN)
            if(syncItemID == False):
                print("startSyncItem Error")

            # Bug Owner 가 'MNSoft' 인 경우, 현대 SWUPDATE Tracker Comment에 남길 정보가 있을 경우 처리
            if(issueItem[self.getCustomFieldID('Bug Owner', True)]):
                print("Bug Owner value   : " + str(issueItem[self.getCustomFieldID('Bug Owner', True)]['value']))
                if(issueItem[self.getCustomFieldID('Bug Owner', True)]['value'] == 'MNSoft'):
                    print("Bug Owner field is MNSoft ...")
                    errorLog = 'MNSoft Issue'
                    syncStatus = CONST._JOB_STATUS_.SKIP
                    # Check & sync 'hkmc_add_comment'
                    vlmSupplierComment = srcIssue.raw['fields'][self.getCustomFieldID('hkmc_add_comment', True)]

                    if vlmSupplierComment:
                        print('There exists "hkmc_add_comment" --> Try adding comment to HKMC item')
                        errorLog = 'Completed entering MNSoft issue comment'
                        syncStatus = CONST._JOB_STATUS_.SUCCESS
                        # itemNo = targetIssue['id']
                        res, errorLog = self.destApi.addComment(tmpTargetIssueKey, vlmSupplierComment)
                        if res is False:
                            errorLog = 'Failed adding comment: %s'%errorLog
                            syncStatus = CONST._JOB_STATUS_.FAILED
                            print(errorLog)

                        # Update 'hkmc_add_comment' to be EMPTY
                        updateData = {}
                        updateData[self.getCustomFieldID('hkmc_add_comment', True)] = ''
                        res = self.srcApi.updateIssue(srcIssue.key, updateData, srcIssue)
                        if res is False:
                            errorLog = 'Failed to post-update VLM Issue after update sync!'
                            syncStatus = CONST._JOB_STATUS_.FAILED

                    tmpSyncItem = {"syncItemId": syncItemID, "syncAction":CONST._ACTION_.UPDATE, "syncStatus":syncStatus, "attachID":None, "failLog":errorLog, "oemKey":tmpTargetIssueKey, "issueKey":tmpSrcIssueKey}
                    syncVissLogList.append(tmpSyncItem)

                    continue

            # sync action 확인     
            syncAction=self.checkSyncAction(srcIssueKey, self.syncPrjKey, srcIssueUpdated,lastSyncInfo)
            print('syncAction : ', syncAction)

            # semann, 2021/11/29
            if (self.syncCaseYn == 'Y') and (syncAction == CONST._ACTION_.SKIP):
                print('syncCaseYn = ', self.syncCaseYn)
                print('==> Changing sync action to be UPDATE!')
                syncAction = CONST._ACTION_.UPDATE

            # sync action 에 따라 sync 수행 
            if syncAction == CONST._ACTION_.UPDATE:
                destFieldIdList = self.destIssueObj.getFieldIdList(self.destPrjKey, self.issueType, resList=True)        
                targetIssue, errorLog = self.destApi.getIssueInfo(targetIssueKey,fields=destFieldIdList) 
                if not targetIssue :
                    errorLog = 'target Issue does not exists ['+ targetIssueKey + ']'
                    # return res, errorLog
                    resultList[srcIssueKey] = (res, errorLog)

                    # Sync Log List add
                    tmpSyncItem = {"syncItemId": syncItemID, "syncAction":CONST._ACTION_.UPDATE, "syncStatus":CONST._JOB_STATUS_.FAILED, "attachID":None, "failLog":errorLog, "oemKey":tmpTargetIssueKey, "issueKey": tmpSrcIssueKey}
                    syncVissLogList.append(tmpSyncItem)
                    continue

                # 추후 세부 기준에 대해  추가 
                res, errorLog = self.checkUpdate(srcIssue, targetIssue)
                if res is False:
                    syncAction = CONST._ACTION_.SKIP
                else:
                    diffList = res

            if syncAction == CONST._ACTION_.SKIP:
                failLog = errorLog
                # self.vlog.createSyncItemClosed(self.syncJobID, targetIssueKey, srcIssueKey, CONST._ACTION_.SKIP, syncStatus, attachID=None, failLog=failLog )
                resultList[srcIssueKey] = ('Skip', errorLog)

                # Sync Log List add
                tmpSyncItem = {"syncItemId": syncItemID, "syncAction":CONST._ACTION_.UPDATE, "syncStatus":CONST._JOB_STATUS_.SKIP, "attachID":None, "failLog":errorLog, "oemKey":tmpTargetIssueKey, "issueKey": tmpSrcIssueKey}
                syncVissLogList.append(tmpSyncItem)
                continue

            res, errorLog, tmpSyncItem = self.executeSyncIssue(syncItemID, srcIssue, syncAction, targetIssue,diffList)
            print("sync result : ")
            print('[',srcIssueKey,'][',syncStatus,'][',errorLog,']')
                
            resultList[srcIssueKey] = (res, errorLog)

            # Sync Log List add
            syncVissLogList.append(tmpSyncItem)
        
        # VISS 가시화 아이템 업데이트
        for syncVissItem in syncVissLogList:
            print("syncVissItem   : " + str(syncVissItem))
            syncItemDt = self.vlog.closeSyncItem(syncVissItem["syncItemId"], syncVissItem["syncAction"], syncVissItem["syncStatus"], syncVissItem["attachID"], syncVissItem["failLog"], syncVissItem["oemKey"], syncVissItem["issueKey"])
            if(syncItemDt == False):
                print("sync Item Update Fail....")
                # print("Fail issue key : "+syncVissItem["issueKey"])
                continue
            
        return resultList


    # issue 별 sync 수행 
    def executeSyncIssue(self, syncItemID, srcIssue, syncAction, targetIssue ,diffList):
        res = True
        errorLog=''
        syncStatus = CONST._JOB_STATUS_.SUCCESS

        srcIssueKey = srcIssue.key
        targetIssueKey = None
        if targetIssue:
            targetIssueKey = targetIssue.key

        res, errorLog = self.syncIssueItem(syncItemID, srcIssue, syncAction,targetIssue, diffList)

        if res is False:
            syncStatus=CONST._JOB_STATUS_.FAILED
        else:
            res = True

        tmpSrcIssueKey = srcIssueKey
        tmpTargetIssueKey = targetIssueKey
        if self.syncToBase:
            tmpSrcIssueKey, tmpTargetIssueKey  = (lambda a,b: (b,a))(srcIssueKey, targetIssueKey)

        tmpSyncItem = {"syncItemId": syncItemID, "syncAction":syncAction, "syncStatus":syncStatus, "attachID":None, "failLog":errorLog, "oemKey":tmpTargetIssueKey, "issueKey":tmpSrcIssueKey}

        return res, errorLog, tmpSyncItem


    # Customfield ID 조회 
    def getCustomFieldID(self, fieldName, srcIssue=True ):
        if srcIssue:
            cfid = self.srcIssueObj.getFieldID(fieldName, self.syncPrjKey)
        else:
            cfid = self.destIssueObj.getFieldID(fieldName, self.syncPrjKey)
        if cfid is False:
            print("no key exists... ")
        return cfid 


    # issue item sync 수행
    def syncIssueItem(self, syncItemID, srcIssue, syncAction, targetIssue, diffList):
        res = False
        errorLog = ''
        regErrorLog = ''
        targetIssueUpdated = None
        targetIssueUpdatedTime = None

        if srcIssue is None :
            errorLog = 'no src issue item exists' 
            return res, errorLog

        if syncAction not in (CONST._ACTION_.CREATE, CONST._ACTION_.UPDATE):
            errorLog = 'Wrong Sync Action '+syncAction 
            return res, errorLog

        targetIssueKey = None
        if targetIssue:
            targetIssueKey = targetIssue.key
            targetIssueUpdated = targetIssue.raw['fields']['updated']
            targetIssueUpdatedTime = targetIssueUpdated[:-9].replace('T',' ')


        print('src Issue key ', srcIssue.key)
        print('src Issue Type ', self.issueType)
        srcIssueUpdated = srcIssue.raw['fields']['updated']
        srcIssueUpdatedTime = srcIssueUpdated[:-9].replace('T',' ')
        
        fpUpdate = None

        # sync update 수행 
        if syncAction == CONST._ACTION_.UPDATE : 
            res, errorLog = self.syncItemUpdate(srcIssue, targetIssue, diffList)
            
            # register attachment 
            regResult, regErrorLog = self.registerAttachments(srcIssue, targetIssue)

            if res:
                res = True
                fpUpdate = self.syncDao.updateSyncTime
                
            # return res, errorLog

        # sync create 수행 
        # BS2에 대한 시나리오는 없다.
        # elif syncAction == CONST._ACTION_.CREATE :
            
        #     issueItem, errorLog = self.syncItemCreate(srcIssue)
        #     fpUpdate = self.syncDao.updateTargetIssueKey
        #     if issueItem:
        #         targetIssueKey = issueItem.key
        #         targetIssueUpdated = issueItem.raw['fields']['updated']
        #         targetIssueUpdatedTime = targetIssueUpdated[:-9].replace('T',' ')

        #         fpUpdate(srcIssue.key, self.syncPrjKey, targetIssueKey, srcIssueUpdatedTime, None, self.syncToBase)
                
        #         res = True

        #     if res:
        #         syncAction = CONST._ACTION_.UPDATE
        #         resUpdate, errorLog = self.executeSyncIssue(syncItemID, srcIssue, syncAction, issueItem, diffList)
        #         print('create & update : ', resUpdate, errorLog)

# ---------------------------------------------------------------
        if fpUpdate:
            fpUpdate(srcIssue.key, self.syncPrjKey, targetIssueKey, srcIssueUpdatedTime, None, self.syncToBase)
# ---------------------------------------------------------------


        return res, errorLog

    # update 확인 
    # 추후 필요시 구현 
    def checkUpdate(self, srcIssue, targetIssue):
        res = False
        errorLog = ''
        isSkip = 0
        
        # fieldList = self.srcIssueObj.getEditFields(self.srcPrjKey , self.issueType)
        fieldList = self.destIssueObj.getEditFields(self.destPrjKey , self.issueType)

        # field list 대상으로 target
        # 추후 시간되면 diff 식별하여 
        # diffList = self.checkDiff(srcIssue,targetIssue, fieldList)
        diffList = fieldList

        if len(diffList) <= 0 :
            errorLog='no diff field exist...'
        else:
            isSkip += 1
            res = diffList

        # srcStatus = srcIssue.raw['fields']['status']
        # targetStatus = targetIssue.raw['fields']['status']

        # if srcStatus['name'] == targetStatus['name']:
        #     errorLog = 'no data changed..'
        # else:
        #     isSkip += 1

        if isSkip <= 0:
            res = False

        return res , errorLog
        



    # issue Create 
    def syncItemCreate(self, srcIssue):
        res = False
        errorLog = ''

        print('syncItemCreate begin ')
        print('target : ', self.destPrjKey)
        # create field 조회 
        fieldList = self.destIssueObj.getCreateFields(self.destPrjKey, self.issueType)  

        # create data 생성 
        sendFields, errorLog =self.makeCreateData(fieldList, srcIssue)
        # print('sendFields : ')
        # print(sendFields)
        if sendFields is False:
            return res, errorLog
        
        # print(sendFields)
        res = self.destApi.createIssue(sendFields)
        print(res)

        if res is None or res is False:
            errorLog = "create issue failed to dest server"

         # Add comment 'New Issue By LGE' to STARC item
        targetIssue = res
        vlmSupplierComment = 'New Issue By LGE'
        print('Try adding comment "%s" to STARC item', vlmSupplierComment)
        itemNo = targetIssue['id']
        result, errorLog = self.destApi.addComment(itemNo, vlmSupplierComment)
        if result is False:
            errorLog = 'Failed adding comment: %s'%errorLog
            print(errorLog)

        return res, errorLog


    # issue update 수행 
    def syncItemUpdate(self, srcIssue, targetIssue, diffList):
        res = False
        errorLog=''
        print('syncItemUpdate begin')
        if targetIssue is None:
            errorLog = 'target Issue is None'
            return res, errorLog

        print('targetIssueKey : ', targetIssue.key)

        srcStatus = srcIssue.raw['fields']['status']

        mapType=None
        
        nextTargetStatus, errorLog = self.getNextTargetStatus(srcStatus, mapType)

        # status 변경 
        res, errorLog = self.changeStatus(srcIssue, targetIssue, nextTargetStatus)

        # Check & sync 'hkmc_add_comment'
        vlmSupplierComment = srcIssue.raw['fields'][self.getCustomFieldID('hkmc_add_comment', True)]

        if vlmSupplierComment:
            print('There exists "hkmc_add_comment" --> Try adding comment to HKMC item')
            # itemNo = targetIssue['id']
            resAddComment, errorLog = self.destApi.addComment(targetIssue.key, vlmSupplierComment)
            if resAddComment is False:
                errorLog = 'Failed adding comment: %s'%errorLog
                print(errorLog)

            # Update 'dmlr_SupplierProtocols' to be EMPTY
            # lastSyncLog도 'success'로 함께 업데이트해주고, 이후 update sync 수행 결과에 따라, 필요 시 Fail로 다시 update해주기로 한다.
            # 단, Fail로 다시 update해주는 시점은 syncItemUpdate() 리턴 결과를 check하는 부분에서 수행해주자.
            updateData = {}
            updateData[self.getCustomFieldID('hkmc_add_comment', True)] = ''
            resUpdateComment = self.srcApi.updateIssue(srcIssue.key, updateData, srcIssue)
            if resUpdateComment is False:
                print("retry update hkmc_add_comment")
                resUpdateComment = self.srcApi.updateIssue(srcIssue.key, updateData, srcIssue)
                if resUpdateComment is False:
                    errorLog = 'Failed to post-update VLM Issue after update sync!'

        if len(diffList) > 0 :

            sendFields, errorLog=self.makeUpdateData(diffList, srcIssue, targetIssue)

            # print('sendFields : ')
            # print(sendFields)

            if sendFields:
                res = self.destApi.updateIssue(targetIssue.key , sendFields)
                if res is False:
                    print("retry update issue")
                    res = self.destApi.updateIssue(targetIssue.key , sendFields)


        # comment 등록 
        # self.createComment(srcIssue, targetIssue)


        if res is False:
            errorLog = 'Fail to update Target'

        return res, errorLog

    # status 변경 
    def changeStatus(self,srcIssue, targetIssue, nextTargetStatus):
        res = False
        errorLog = 'issue item does not exists'

        print("changeStatus!!")

        if srcIssue is None or targetIssue is None:
            return res, errorLog

        srcStatus = srcIssue.raw['fields']['status']
        targetStatus = targetIssue.raw['fields']['status']
        curTargetStatus = targetStatus['name']

        print("nextTargetStatus   : " + str(nextTargetStatus))

        if  nextTargetStatus is None:
            errorLog = "no transition "
            return None, errorLog 

        if curTargetStatus == nextTargetStatus:
            errorLog = "same status "
            return None, errorLog 



        transIDList, errorLog = self.getTransitionID(curTargetStatus, nextTargetStatus, self.issueType,  isSrc=False)

        print('cur:next [',curTargetStatus,'][',nextTargetStatus,'] transition id:',transIDList )

        if transIDList is False:
            errorLog = 'can not move from [' + curTargetStatus + '] to  ['+ nextTargetStatus + ']'
            return res, errorLog

        udpateFields = None

        for transID in transIDList:
            self.resolveTransition = False # intaek.han, 2023/05/30 
            udpateFields, errorLog = self.getTransitionData(srcIssue,targetIssue, transID)

            res, errorLog = self.destApi.execTransition(targetIssue.key, transID,fields=udpateFields)

            # 최종 target으로 업데이트 후 VLM target의 status 업데이트 내역 처리 2020-10-26 intaek.han
            if(res):
                destFieldIdList = self.destIssueObj.getFieldIdList(self.destPrjKey, self.issueType, resList=True)        
                targetIssue, errorLog = self.destApi.getIssueInfo(targetIssue.key,fields=destFieldIdList)
                targetStatus = targetIssue.raw['fields']['status']['name']
                updateData = {}
                updateData[self.getCustomFieldID('hkmc_Status', True)] = targetStatus
                res = self.srcApi.updateIssue(srcIssue.key, updateData, srcIssue)
                if res is False:
                    errorLog = 'Failed to post-update VLM Issue after update sync!'
            
                # intaek.han, 2023/05/30 Resolve transition 시 Comment를 남기기 때문에 transition Fail이 발생하는 경우 Comment가 계속 남게됨. 
                # Transition이 처리되고, Resolve transition의 경우만 Comment 작업 진행하도록 변경
                if self.resolveTransition:        
                    # Check & sync 'add_comment'
                    vlmSupplierComment = None
                    tmpFv = None
                    tmpCa = None
                    tmpRc = None
                    tmpFv = srcIssue.raw['fields'][self.getCustomFieldID('Fix Version/s', True)]
                    tmpCa = srcIssue.raw['fields'][self.getCustomFieldID('Corrective Action', True)]
                    tmpRc = srcIssue.raw['fields'][self.getCustomFieldID('Defect Root Cause', True)]
                    print("tmpFv   :  " + str(tmpFv))
                    print("tmpCa   :  " + str(tmpCa))
                    if(tmpFv is not None or tmpCa is not None or tmpRc is not None):
                        if(tmpRc is not None):
                            if vlmSupplierComment is None:
                                vlmSupplierComment = ''
                            vlmSupplierComment += "[ Root Cause ] "+ tmpRc + "\n"
                        if(tmpCa is not None):
                            if vlmSupplierComment is None:
                                vlmSupplierComment = ''
                            vlmSupplierComment += "[ Corrective Action ] "+ tmpCa
                            
                        if(tmpFv is not None):
                            print('tmpFv  : ',  str(type(tmpFv)))
                            if vlmSupplierComment is None:
                                vlmSupplierComment = ''

                            if type(tmpFv) == list:
                                print('tmpFv len : ',  str(len(tmpFv)))
                                if len(tmpFv) > 0:
                                    tmpResult = ''
                                    for fixVersionInfo in tmpFv:
                                        vlmFixVersion = fixVersionInfo['name']
                                        if tmpResult:
                                            tmpResult += ', '
                                        tmpResult += vlmFixVersion

                                    vlmSupplierComment += "[ Fix Version ] "+ tmpResult + "\n"
                    

                    if vlmSupplierComment:
                        print('add Comment')
                        # itemNo = targetIssue['id']
                        res, errorLog = self.destApi.addComment(targetIssue.key, vlmSupplierComment)
                        if res is False:
                            errorLog = 'Failed adding comment: %s'%errorLog
                            print(errorLog)
            
            if res is False:
                break
       
        return res, errorLog



    def getTransitionData(self, srcIssue, targetIssue, transID):
        res = None
        errorLog = ''

        # 추후 서버별 분할 관리  
        if self.syncToBase:
            print('sync to Base')

        dt = {}

        # VLM Transitoin 
        # 3	Reopen Issue
        # 4	Start Progress
        # 5	Resolve Issue
        # 701	Close Issue
        # 711	Reopen Issue
        # 721	Inquire To Reporter issue
        # 741	Close Issue
        # 751	Monitoring
        # 761	Rejected
        # 771	Open

        # 'In Progress','Inquire To Reporter','Resolved','Monitoring','Closed','Reopen'

        # elif str(transID) in ('3','4','5','701','711','721','741','751','761','771'):
        print("str(transID) : " + str(transID))

        if str(transID) in ('5'):
            self.resolveTransition = True # intaek.han, 2023/05/30 
            plannedFixDate = self.destIssueObj.getField('hkmc_Planned Fix Date')
            # intaek.han,2024/01/26 http://vlm.lge.com/issue/browse/IVISPRT-23052
            if self.syncPrjKey == 'HMCCCRC':
                resoltuonDate = datetime.now()
                resoltuonDate = resoltuonDate.strftime('%Y-%m-%d')
                dt[self.getCustomFieldID('hkmc_Planned Fix Date', False)]  = resoltuonDate
            else:
                srcResolveDate = srcIssue.raw['fields']['resolutiondate']
                print("srcResolveDate   : " + str(srcResolveDate))
                dt[self.getCustomFieldID('hkmc_Planned Fix Date', False)]  = srcResolveDate

            try:
                srcResolution = srcIssue.raw['fields']['resolution']['name']
            except:
                srcResolution = "Done"
                
            resolutionMap = {
                "Duplicate" : "Duplicate",
                "Cannot Reproduce" : "Cannot Reproduce",
                "Done" : "Done",
                "Won't Do" : "Won't Do",
                # semann, 2021/02/05
                "Won't Fix" : "Won't Do",
                "Fixed" : "Done",
                "Incomplete" : "Won't Do",
                "Holding" : "review",
                "False Positive": "Won't Do",
                "Not a Bug": "Won't Do",
                "3rd Party Issue": "Won't Do",
                "Phone Issue": "Won't Do",
                "Buy off": "Won't Do",
                "Spec Update": "Won't Do"
            }

            if srcResolution not in resolutionMap.keys():
                srcResolution = "Done"
                
            dt['resolution'] = {'name': resolutionMap[srcResolution]}
            
            # intaek.han, 2024/03/04 http://vlm.lge.com/issue/browse/IVISPRT-23315
            # dt[self.getCustomFieldID('Defect Root Cause', False)] = srcIssue.raw['fields'][self.getCustomFieldID('Defect Root Cause', True)]
            rootCauseText = ''
            if self.getCustomFieldID('Defect Root Cause', True) in srcIssue.raw['fields'] and srcIssue.raw['fields'][self.getCustomFieldID('Defect Root Cause', True)]:
                if rootCauseText:
                    rootCauseText += "[ Root Cause ] "+ srcIssue.raw['fields'][self.getCustomFieldID('Defect Root Cause', True)] + "\n"
                else:
                    rootCauseText = "[ Root Cause ] "+ srcIssue.raw['fields'][self.getCustomFieldID('Defect Root Cause', True)] + "\n"
            if self.getCustomFieldID('Corrective Action', True) in srcIssue.raw['fields'] and srcIssue.raw['fields'][self.getCustomFieldID('Corrective Action', True)]:
                if rootCauseText:
                    rootCauseText += "[ Corrective Action ] "+ srcIssue.raw['fields'][self.getCustomFieldID('Corrective Action', True)] + "\n"
                else:
                    rootCauseText = "[ Corrective Action ] "+ srcIssue.raw['fields'][self.getCustomFieldID('Corrective Action', True)] + "\n"
            if self.getCustomFieldID('Fix Version/s', True) in srcIssue.raw['fields'] and srcIssue.raw['fields'][self.getCustomFieldID('Fix Version/s', True)]:
                tmpFv = srcIssue.raw['fields'][self.getCustomFieldID('Fix Version/s', True)]
                if type(tmpFv) == list:
                    if len(tmpFv) > 0:
                        tmpResult = ''
                        for fixVersionInfo in tmpFv:
                            vlmFixVersion = fixVersionInfo['name']
                            if tmpResult:
                                tmpResult += ', '
                            tmpResult += vlmFixVersion
                            
                        if rootCauseText:
                            rootCauseText += "[ Fix Version ] "+ tmpResult + "\n"
                        else:
                            rootCauseText = "[ Fix Version ] "+ tmpResult + "\n"
                            
            dt[self.getCustomFieldID('Defect Root Cause', False)] = rootCauseText

            
        # if str(transID) in ('4'):

        #     res, errorLog = self.makeInProgress(srcIssue, targetIssue, transID)

        #     ddate = self.destIssueObj.getField('Due Date')
        #     if ddate['id'] not in targetIssue.raw['fields']:
        #         dudate = datetime.now() + timedelta( days = 7 ) 
        #         # dudate = dudate.strftime('%Y-%m-%d %H:%M')
        #         dudate = dudate.strftime('%Y-%m-%d')
        #         dt[ddate['id']] = dudate

        #     assigneeInfo = self.destIssueObj.getField('Assignee')
        #     assigneeID = assigneeInfo['id']
        #     asssignee = 'lgevs-iss'
        #     dt[assigneeID] = {'name' : asssignee}

        # elif str(transID) in ('311'):  #('Triage','Closed')
            
        #     srcResolution = srcIssue.raw['fields']['resolution']['name']
        #     dt['resolution'] = {'name': srcResolution}
        #     # res = dt

        res = dt
        return res, errorLog


    # status ID 조회 
    def getStatusID(self, statusName, isSrc=True):
        statusId = None 
        errorLog = ''

        srcStatusList = {
            'Open':1,
            'In Progress':3,
            'Done':10659,
        }

        #  
        targetStatusList = {
            'Open':1,
            'In Progress':3,
            'Done':10102,
        }

        if self.syncToBase:
            srcStatusList, targetStatusList  = (lambda a,b: (b,a))(srcStatusList, targetStatusList)

        try:
            if isSrc:
                statusId = srcStatusList[statusName]
            else:
                statusId = targetStatusList[statusName]
        except KeyError as err:
            statusId = False
            errorLog = 'no Status exists ' + str(err)

        return statusId, errorLog


    # target status 조회 
    def getTargetStatus(self, srcStatus, mapType=None):
        res = None
        mapID = 'Default'


        targetStatusMap = {
            'Default': {
                'Open': None,
                'In Progress':'In Progress',
                'Reopened':None,
                'Inquire To Reporter' : None,
                'Response From Reporter' : None,
                'Resolved' : 'Resolved',
                # intaek.han 2021-03-10 Fixed status 추가
                'Fixed' : 'Fixed',
                'Closed' : None,
            },
            'LGE': {
                'Open':'Open',
                'In Progress':'In Progress',
                'Reopened':'Reopened',
                'Inquire To Reporter' : None,
                'Response From Reporter' : None,
                'Resolved' : 'Resolved',
                'Closed' : None,
            },
        }

        if mapType is not None and mapType in targetStatusMap.keys():
            mapID = mapType

        if srcStatus in targetStatusMap[mapID]:
            res = targetStatusMap[mapID][srcStatus]
        return res




    # transition ID 조회 
    # current status, next status 에 대해 transition id 조회 
    def getTransitionID(self, prevStatus, nextStatus , issueType='Default', isSrc=True):
        transId = None 
        errorLog = ''
        transVal = (prevStatus,nextStatus)

        # for VLM 
        srcTransList = {
            'Default':{
                ('Open', 'In Progress') :  [4 ],
                ('Open', 'Closed') :  [701 ],
                ('In Progress', 'Resolved') :  [5 ],
                ('In Progress','Open'):[301],
                ('In Progress', 'Closed') :  [701 ],
                ('In Progress', 'Inquire To Reporter') :  [721 ],
                ('Inquire To Reporter', 'In Progress') :  [4 ],
                ('Inquire To Reporter', 'Resolved') :  [701, 3, 4, 5],
                ('Inquire To Reporter', 'Closed') :  [701 ],
                ('Inquire To Reporter', 'Response From Reporter') :  [731 ],
                ('Response From Reporter', 'Resolved') :  [5 ],
                ('Response From Reporter', 'Closed') :  [701 ],
                ('Response From Reporter', 'Inquire To Reporter') :  [721 ],
                ('Resolved', 'Closed') :  [741 ],
                ('Resolved', 'open') :  [751 ],
                ('Resolved', 'Reopened') :  [711 ],
                ('Closed', 'Reopened') :  [3 ],
                ('Closed', 'In Progress') :  [3,4 ],
     

                # ('Open','In Progress'):4,
                # ('Open','Done'):311,
                # ('In Progress','Open'):301,
                # ('In Progress','Done'):311,
                # ('Done','Open'):321,
                # ('Done','In Progress'):331,

            }
        }


        # for HKMC
        targetTransList = {
            'Default':{
                ('Open','In Progress'):[4],
                ('Open','Resolved'):[4,5],
                ('Reopened','In Progress'):[4],
                ('Reopened','Resolved'):[4,5],
                # ('In Progress','Open'):[301],
                ('In Progress','Resolved'):[5],
                # inteak.han 2021-03-10 Fixed status 추가
                ('Open','Fixed'):[4, 5, 751],
                ('In Progress','Fixed'):[5, 751],
                ('Resolved','Fixed'):[751],
                # ('Resolved','Open'):[3],
                # ('Resolved','In Progress'):[3, 4],
            },
        }       
        
        transType = 'Default'

        if self.syncToBase:
            srcTransList, targetTransList  = (lambda a,b: (b,a))(srcTransList, targetTransList)

        try:

            if isSrc:
                transList = srcTransList[transType]
            else:
                transList = targetTransList[transType]

            transId = transList[transVal]

        except KeyError as err:
            transId = False
            errorLog = 'no transition exists ' + str(err)

        return transId,errorLog 

    # In Progress 수행 
    # status 변경 시 입력 필드에 대한 처리를 수행 
    def makeInProgress(self, srcIssue, targetIssue , transID):
        res = False
        errorLog = ''
        dt = {}
        DEFAULT_TARGET_DUDATE_DAYS = 7
        DEFAULT_TARGET_ASSIGNEE = 'oem.ivi'

        ddate = self.destIssueObj.getField('Due Date')
        if ddate['id'] not in targetIssue.raw['fields']:
            dudate = datetime.now() + timedelta( days = DEFAULT_TARGET_DUDATE_DAYS ) 
            # dudate = dudate.strftime('%Y-%m-%d %H:%M')
            dudate = dudate.strftime('%Y-%m-%d')
            dt[ddate['id']] = dudate

        assigneeInfo = self.destIssueObj.getField('Assignee')
        assigneeID = assigneeInfo['id']
        asssignee = 'lgevs-iss'
        dt[assigneeID] = {'name' : asssignee}

        res = dt
        return res, errorLog


    # 변경할 target status 조회 
    def getNextTargetStatus(self, srcStatus, mapType):
        res = False
        errorLog = ''
        if srcStatus is None :
            errorLog = 'status item does not exists'
            return res, errorLog

        res = self.getTargetStatus(srcStatus['name'], mapType)

        return res, errorLog

    # make send data
    def makeUpdateData(self, fieldList, srcIssue, targetIssue):
        print('makeUpdateData begin...')

        sndData = {}
        errorLog = ''
        issueItem = srcIssue.raw['fields']
        srcIssueItem = srcIssue.raw['fields']
        targetIssueItem = targetIssue.raw['fields']


        for fieldName in fieldList:
            fieldVal = None

            try:
                fieldVal, errorLog = self.getTargetFieldValue(issueItem, fieldName)

            except TypeError as err:
                print(err)
                continue

            if fieldVal is False:
                continue


            fieldVal = self.modifyField(fieldName, fieldVal, srcIssueItem, CONST._ACTION_.UPDATE , targetIssueItem)

            if fieldVal:
                cfId = self.getCustomFieldID(fieldName,False)
                if cfId:
                    sndData[cfId] = fieldVal
                    
        return sndData, errorLog


    def addLinkedIssueKey(self, sndData, issueKey):
        
        linkKeyField = self.prjInfo.SYNC_TARGET_ISSUE_FIELD
        if linkKeyField:
            cfId = self.getCustomFieldID(linkKeyField,False)
            if cfId:
                sndData[cfId] = issueKey

        return sndData


    # srcfield 의 값을 조회 
    def getSrcFieldValue(self, issueItem, fieldName, defaultVal=None):
        res = False
        errorLog = ''
        if issueItem is None or fieldName is None:
            errorLog = 'wrong parameter'
            return False, errorLog

        srcFieldInfo = self.srcIssueObj.getField(fieldName)

        if srcFieldInfo is None:
            isArray = False
            valueType = None
        else:
            isArray = srcFieldInfo['isArray']
            valueType = srcFieldInfo['valueType']

        try:
            if fieldName in issueItem:
                fieldItem = issueItem[fieldName]
            else:
                fieldItem = None

            # cfId = self.getCustomFieldID(fieldName,True)
            # if cfId:
            #     fieldItem = issueItem[cfId]
            # else:
            #     fieldItem = None

        except KeyError as err:
            if valueType:
                if defaultVal is None:
                    return res, errorLog

                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

            errorLog = str(err)
            print(err)
            return res, errorLog

        if fieldItem:
            try:
                if valueType:

                    if type(fieldItem) is list:
                        compList = []
                        for i in fieldItem:
                            if valueType in i.keys():
                                resItem = {valueType : i[valueType]}
                                compList.append(resItem)

                        res = compList
                    else:
                        res = {valueType : fieldItem[valueType]}
                else:
                    res = fieldItem

            except Exception as e:
                print('issueItem : ', fieldItem, ', value Type : ', valueType)
                print(e)
        else:
            if valueType:
                if defaultVal is None:
                    return res, errorLog
                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

        return res, errorLog




    # target field 타입에 맞춰 srcfield 의 값을 조회 
    def getTargetFieldValue(self, issueItem, fieldName, defaultVal=None):
        res = False
        errorLog = ''
        if issueItem is None or fieldName is None:
            errorLog = 'wrong parameter'
            return False, errorLog

        targetFieldInfo = self.destIssueObj.getField(fieldName)
        srcFieldInfo = self.srcIssueObj.getField(fieldName)

        if srcFieldInfo is None:
            # srcIsArray = False
            srcValueType = None
        else:
            # srcIsArray = srcFieldInfo['isArray']
            srcValueType = srcFieldInfo['valueType']

        if targetFieldInfo is None:
            isArray = False
            valueType = None
        else:
            isArray = targetFieldInfo['isArray']
            valueType = targetFieldInfo['valueType']


        # targetFieldName = targetFieldInfo['id']
        srcFieldName = None
        if srcFieldInfo:
            # intaek.han, DC jira 이관 적용
            # srcFieldName = srcFieldInfo['id']
            srcFieldName = self.getCustomFieldID(fieldName,True)

        fieldItem = None
        # if fieldName not in issueItem:
        if srcFieldName not in issueItem:
            # fieldItem = None

            if valueType:
                if defaultVal is None:
                    return res, errorLog

                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

            return res, errorLog
        
        else:
            if srcFieldName:
                fieldItem = issueItem[srcFieldName]

            # fieldItem = issueItem[targetFieldName]

        if fieldItem:
            try:
                if valueType:

                    if type(fieldItem) is list:
                        compList = []
                        for i in fieldItem:
                            if srcValueType in i.keys():
                                if srcValueType == 'uri':
                                    srcItemVal, errorLog = self.getUriItem(i['uri'])
                                else:
                                    srcItemVal = i[srcValueType]
                                resItem = {valueType : srcItemVal}
                                compList.append(resItem)

                        res = compList
                    else:
                        if srcValueType == 'uri':
                            if type(fieldItem) is list:
                                srcItemVal, errorLog = self.getUriItem(fieldItem[0]['uri'])
                            else:
                                srcItemVal, errorLog = self.getUriItem(fieldItem['uri'])

                            # srcItemVal, errorLog = self.getUriItem(fieldItem)

                            if isArray:
                                res = [{valueType : srcItemVal}]
                            else:
                                res = {valueType : srcItemVal}

                        else:
                            if isArray:
                                res = [{valueType : fieldItem[srcValueType]}]
                            else:
                                res = {valueType : fieldItem[srcValueType]}

                        # res = {valueType : fieldItem[srcValueType]}
                else:
                    if srcValueType:
                        if srcValueType == 'uri':
                            if type(fieldItem) is list:
                                srcItemVal, errorLog = self.getUriItem(fieldItem[0]['uri'])
                            else:
                                srcItemVal, errorLog = self.getUriItem(fieldItem['uri'])
                        else:
                            if type(fieldItem) is list:
                                srcItemVal = fieldItem[0][srcValueType]
                            else:
                                srcItemVal = fieldItem[srcValueType]
                    else:
                        if type(fieldItem) is list:
                            srcItemVal = fieldItem[0]
                        else:
                            srcItemVal = fieldItem


                    if isArray:
                        res = [srcItemVal]
                    else:
                        res = srcItemVal

                    

            except Exception as e:
                print('issueItem : ', fieldItem, ', value Type : ', valueType)
                print(e)
        else:
            if valueType:
                if defaultVal is None:
                    return res, errorLog
                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

        return res, errorLog


    # target field 타입에 맞춰 srcfield 의 값을 조회 
    def getTargetFieldValue_2(self, issueItem, fieldName, defaultVal=None):
        res = False
        errorLog = ''
        if issueItem is None or fieldName is None:
            errorLog = 'wrong parameter'
            return False, errorLog

        targetFieldInfo = self.destIssueObj.getField(fieldName)
        srcFieldInfo = self.srcIssueObj.getField(fieldName)

        if srcFieldInfo is None:
            # srcIsArray = False
            srcValueType = None
        else:
            # srcIsArray = srcFieldInfo['isArray']
            srcValueType = srcFieldInfo['valueType']

        if targetFieldInfo is None:
            isArray = False
            valueType = None
        else:
            isArray = targetFieldInfo['isArray']
            valueType = targetFieldInfo['valueType']


        fieldName = targetFieldInfo['id']

        if fieldName not in issueItem:
            fieldItem = None

            if valueType:
                if defaultVal is None:
                    return res, errorLog

                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

            return res, errorLog
        
        else:
            fieldItem = issueItem[fieldName]

        if fieldItem:
            try:
                if valueType:

                    if type(fieldItem) is list:
                        compList = []
                        for i in fieldItem:
                            if srcValueType in i.keys():
                                if srcValueType == 'uri':
                                    srcItemVal, errorLog = self.getUriItem(i['uri'])
                                else:
                                    srcItemVal = i[srcValueType]
                                resItem = {valueType : srcItemVal}
                                compList.append(resItem)

                        res = compList
                    else:
                        if srcValueType == 'uri':
                            if type(fieldItem) is list:
                                srcItemVal, errorLog = self.getUriItem(fieldItem[0]['uri'])
                            else:
                                srcItemVal, errorLog = self.getUriItem(fieldItem['uri'])

                            # srcItemVal, errorLog = self.getUriItem(fieldItem)

                            if isArray:
                                res = [{valueType : srcItemVal}]
                            else:
                                res = {valueType : srcItemVal}

                        else:
                            if isArray:
                                res = [{valueType : fieldItem[srcValueType]}]
                            else:
                                res = {valueType : fieldItem[srcValueType]}

                        # res = {valueType : fieldItem[srcValueType]}
                else:
                    if srcValueType:
                        if srcValueType == 'uri':
                            if type(fieldItem) is list:
                                srcItemVal, errorLog = self.getUriItem(fieldItem[0]['uri'])
                            else:
                                srcItemVal, errorLog = self.getUriItem(fieldItem['uri'])
                        else:
                            if type(fieldItem) is list:
                                srcItemVal = fieldItem[0][srcValueType]
                            else:
                                srcItemVal = fieldItem[srcValueType]
                    else:
                        if type(fieldItem) is list:
                            srcItemVal = fieldItem[0]
                        else:
                            srcItemVal = fieldItem


                    if isArray:
                        res = [srcItemVal]
                    else:
                        res = srcItemVal

                    

            except Exception as e:
                print('issueItem : ', fieldItem, ', value Type : ', valueType)
                print(e)
        else:
            if valueType:
                if defaultVal is None:
                    return res, errorLog
                if isArray:
                    res = [{valueType : defaultVal}]
                else:
                    res = {valueType : defaultVal}
            else:
                res = defaultVal

        return res, errorLog


    def getUriItem(self, uri):
        res = False
        errorLog = ''
        itemVal,errorLog  = self.srcApi.getUriItem(uri)
        if itemVal:
            res = itemVal['name']
    
        return res, errorLog

    # make send data
    def makeCreateData(self, fieldList, srcIssue):
        print('makeCreateData begin...')
        sndData = {}
        errorLog = ''

        if fieldList is None:
            errorLog = 'no data in fieldList '
            return False, errorLog

        if srcIssue is None:
            errorLog = 'no data in srcIssue '
            return False, errorLog

        issueItem = srcIssue.raw['fields']

        print("fieldList   : " + str(fieldList))
        for fieldName, defaultVal in fieldList.items():
            fieldVal = None
            try:
                # fieldVal, errorLog = self.getSrcFieldValue(issueItem, fieldName, defaultVal)
                fieldVal, errorLog = self.getTargetFieldValue(issueItem, fieldName, defaultVal)

            except TypeError as err:
                print(err)
                continue

            if fieldVal is False:
                continue
            
            fieldVal = self.modifyField(fieldName, fieldVal, issueItem , CONST._ACTION_.CREATE)
            cfId = self.getCustomFieldID(fieldName,False)
            if cfId:
                sndData[cfId] = fieldVal

        sndData['project'] = self.destPrjKey
        sndData['issuetype'] = self.issueType
        
         # sndData = self.addLinkedIssueKey(sndData, srcIssue.key)

        # linkKeyField = self.prjInfo.SYNC_TARGET_ISSUE_FIELD
        # if linkKeyField:
        #     cfId = self.getCustomFieldID(linkKeyField,False)
        #     sndData[cfId] = srcIssue.key
        return sndData, errorLog


    # project 별 필드 값 재정의 필여한 경우 수행 
    def modifyField(self, fieldName, fieldVal, issueItem, syncAction=CONST._ACTION_.UPDATE, targetIssueItem=None):
        changedVal=fieldVal

        # if fieldName == 'Component/s':
        #     # self.addComponents(self.destPrjKey, fieldVal)
        #     changedVal = [{'name': self.getTargetComponent(self.syncPrjKey)}]
                    

        # if fieldName in ('Fix Version/s'):
        #     self.addVersions(self.destPrjKey, fieldVal)
        #     changedVal = [{'name': 'test'}]

        if fieldName in ('Priority'):
            targetPriority = self.getTargetPriority(fieldVal['name'])
            changedVal['name'] = targetPriority

        # if fieldName in ('Defect Root Cause'):
        #     dt = ''
        #     defectRC = ''
        #     correctiveAct = ''
        #     originValue = None
            
        #     cfRc = self.getCustomFieldID('Defect Root Cause')
        #     cfCa = self.getCustomFieldID('Corrective Action')

        #     if(targetIssueItem is not None):
        #         originValue = targetIssueItem[self.getCustomFieldID('Defect Root Cause', False)]
        #         if(originValue):
        #             fieldVal = originValue

        #     if cfRc in issueItem:
        #         defectRC = issueItem[cfRc]

        #     if cfCa in issueItem:
        #         correctiveAct = issueItem[cfCa]

        #     if(fieldVal is None):
        #         fieldVal = ''
            
        #     if(defectRC is not None and correctiveAct is not None):
        #         changedVal = fieldVal + """\n
        #         "[Defect Root Cause]"
        #         \n
        #         %s
        #         "[Corrective Action]"
        #         \n
        #         %s
        #         """%(defectRC, correctiveAct)
        #     elif(defectRC is not None):
        #         changedVal = fieldVal + """\n
        #         "[Defect Root Cause]"
        #         \n
        #         %s
        #         """%(defectRC)
        #     elif(correctiveAct is not None):
        #         changedVal = fieldVal + """\n
        #         "[Corrective Action]"
        #         \n
        #         %s
        #         """%(correctiveAct)

        #     print("changedVal : " + str(changedVal))

        #     if(changedVal):
        #         mergedString = fieldVal

        #         if(fieldVal):             
        #             newPhraseList = changedVal.replace('\r','').split('\n\n')
        #             curPhraseList = fieldVal.replace('\r','').split('\n\n')

        #             for idx in reversed(range(len(newPhraseList))):
        #                 if(newPhraseList[idx].strip() not in curPhraseList):
        #                     mergedString = newPhraseList[idx].strip() + '\n\n' + mergedString
        #         else:
        #             mergedString = changedVal

        #         changedVal = mergedString


        # if fieldName in ('Attachment'):
        #     targetPriority = self.getTargetPriority(fieldVal['name'])
        #     changedVal['name'] = targetPriority



        # if fieldName in ('Reproducibility'):
        #     targetVal = self.getTargetReproducibility(fieldVal['value'])
        #     changedVal['value'] = targetVal

        # # 현대 측 jira description 글자 제한 
        # if fieldName in ('Description'):
        #     if fieldVal is None:
        #         changedVal = "No Data"
        #     elif len(fieldVal) >= 32767:
        #         changedVal = fieldVal[0:32767]

        return changedVal

    # version 등록 
    def addVersions(self, destPrjKey, fieldVal):
        res = False
        if len(fieldVal)<=0:
            return res

        versionObj = self.destApi.getVersionList(destPrjKey)
        # versionObj = self.destApi.getVersionList(destPrjKey)

        if versionObj:
            verList = [ i.name for i in versionObj]

            if type(fieldVal) == list : 

                for i in fieldVal:
                    if i['name'] not in verList:
                        res = self.destApi.createVersion(i['name'],destPrjKey )
            else:
                if fieldVal['name'] not in verList:
                    res = self.destApi.createVersion(fieldVal['name'],destPrjKey )

        return res

    # component 등록 
    def addComponents(self, destPrjKey, fieldVal):
        res = False
        print('addCompoents  fieldVal : ', fieldVal)
        if not fieldVal:
            print("No components..")
            return res

        compObj = self.destApi.getComponentList(destPrjKey)
        if compObj:
            compList = [ i.name for i in compObj]

            if type(fieldVal) == list : 
                for i in fieldVal:
                    if i['name'] not in compList:
                        res = self.destApi.createComponent(i['name'],destPrjKey )
            else:
                if fieldVal['name'] not in compList:
                    res = self.destApi.createComponent(fieldVal['name'],destPrjKey )

        return res

    # Reproducibility 필드 값 변경 
    def getTargetReproducibility(self, fieldVal):
        
        targetFieldMap = {
            'Always':'Always',
            'Sometimes':'Sometimes',
            'Random':'Frequently',
            'Once':'Once',            
        }

        return targetFieldMap[fieldVal]





    # Priority 필드 값 변경 
    def getTargetPriority(self, fieldVal):
        
        srcPriorityMap = {
            'P0':'Major',
            'P1':'Major',
            'P2':'Minor',
            'P3':'Review',            
        }

        targetPriorityMap = {
            'Major':'P0',
            'Major':'P1',
            'Minor':'P2',
            'Review':'P3',            
        }


        priorityMap = srcPriorityMap
        res = 'Major'

        if self.syncToBase:
            priorityMap = targetPriorityMap
            res = 'P1'

        if fieldVal in priorityMap.keys():
            res = priorityMap[fieldVal]

        return res
    
    def getTargetComponent(self, prjKey):
        targetComponentMap = {
            # 'THKMC': 'Premium Gen6 Navigation',    # Test Tracker
            'THKMC': '테스트',    # Test Tracker
            'HYUNDAIRU': '고급형2.0',   # 고급형2.0
            'ECNUPGRADE': '표준형5세대(LG)',  # 표준형5세대 내수 HKMC KOECN 정기업데이트
            'HKMCAURU': '표준형5세대(LG)',  # 표준형5세대 호주 호주경제형/통합형 정기업그레이드
            'HKMCRU': '표준형5세대(LG)',  # 표준형5세대 유럽 경제형/표준형/통합형 유럽 정기 업그레이드
            'HKMCPRU': '고급형5세대', # 고급형5세대
            'HKGENVW': '표준형5세대W',  # 표준형5세대Wide
            'HKGENSIX': '고급형6세대', # 고급형6세대
        }
        
        return targetComponentMap[prjKey]


    # check diff field list  추후 검토 
    def checkDiff(self, srcIssue,targetIssue, fieldList):

        print('checkDiff begin..')
        diffList = []

        srcIssueItem    = srcIssue.raw['fields']
        targetIssueItem = targetIssue.raw['fields']
        cf = self.getCustomFieldID

        cfList = { f :(cf(f),cf(f,False)) for f in fieldList if cf(f) and cf(f,False) }
        valList = {}
        for k,v in cfList.items():
            srcVal = None
            targetVal = None

            fieldInfo = self.srcIssueObj.getField(k)
            print(fieldInfo)
            valType = fieldInfo['valueType']

            if v[0] in srcIssueItem.keys():
                if valType is not None:
                    item = srcIssueItem[v[0]]
                    if fieldInfo['type'] == 'multicheckboxes':
                        if item:
                            item = item[0]

                    if item:
                        try:
                            srcVal = item[valType]
                        except TypeError as err:
                            print(err)
                            continue
                else:
                    srcVal = srcIssueItem[v[0]]

            if v[1] in targetIssueItem.keys():
                if valType is not None:
                    item= targetIssueItem[v[1]]
                    if fieldInfo['type'] == 'multicheckboxes':
                        if item:
                            item = item[0]
                    
                    if item:
                        try:
                            targetVal = item[valType]
                        except TypeError as err:
                            print(err)
                            continue

                else:
                    targetVal= targetIssueItem[v[1]] 

            valList[k] = (srcVal, targetVal)

        return diffList


    # issue sync time stamp 를 비교하여 sync type 을 리턴한다.  
    def checkSyncAction(self, srcIssueKey, syncPrjKey, srcIssueUpdated, lastSyncInfo):
        syncType= CONST._ACTION_.SKIP

        srcIssueUpdatedTime = srcIssueUpdated[:-9].replace('T',' ')

        # False 이면 오류   
        if lastSyncInfo in (False, None):
            syncType= CONST._ACTION_.CREATE
            if self.syncToBase:
                self.syncDao.insertTargetIssue(srcIssueKey, syncPrjKey)
            else:
                self.syncDao.insertSrcIssue(srcIssueKey, syncPrjKey)

        else :
            lastSrcIssueUpdated = str(lastSyncInfo['src_issue_updated'])

            print('lastSyncInfo', lastSyncInfo)
            print('lastSrcIssueUpdated :', lastSrcIssueUpdated)
            if lastSyncInfo['target_issue_key'] is None or lastSyncInfo['target_issue_key'] == '':
                syncType= CONST._ACTION_.CREATE
            elif srcIssueUpdatedTime > lastSyncInfo['src_issue_updated'] or srcIssueUpdatedTime > lastSyncInfo['sync_send_time']:
                syncType= CONST._ACTION_.UPDATE

        return syncType

    # sync filed list 조회 
    def getSyncFieldList(self):
        fieldList = self.srcApi.getFields()
        return fieldList
 


    def getAttachList(self, issueItem, serverType):
        res = []
        if serverType == "CODEBEAMER":
            r = issueItem.raw['fields']['Attachment']
            # rs = {}
            # if r and 'attachments' in r:
            for k in r:
                for j in k['attachments']:
                    rs = {}
                    slist = j['uri'].split('/')
                    rs['id'] = slist[-1]
                    rs['filename'] = j['name']
                    rs['size'] = j['size']

                    res.append(rs)

        else:
            res = issueItem.raw['fields']['attachment']
        return res


    # sync 대상 attachment 등록 
    def registerAttachments(self, srcIssue, targetIssue):
        res = False
        errorLog = ''
        rst = {}
        closeList = [] 
        direction = 'O'
        if self.syncToBase:
            direction = 'I'
            # srcIssue, targetIssue = (lambda x,y:(y,x))(srcIssue, targetIssue)

        if srcIssue is None or targetIssue is None:
            return res, errorLog


        
        srcAttachList = self.getAttachList(srcIssue, self.prjInfo.SYNC_SOURCE_SERVER_TYPE)
        targetAttachList = self.getAttachList(targetIssue, self.prjInfo.SYNC_TARGET_SERVER_TYPE)


        # if self.syncToBase:
        #     srcAttachList, targetAttachList = (lambda x,y:(y,x))(srcAttachList, targetAttachList)

        targetAttachNameList = [a['filename']  for a in targetAttachList]


        # DB에 이미 register되어있는 attachment는 등록대상에서 제외시킨다.
        rsList, fieldNames = self.syncDao.selectIssueAttachmentList(self.syncPrjKey, srcIssue.key)
        regAttachList = []
        if rsList:
            idx=fieldNames.index('attach_name')
            regAttachList = [ i[idx] for i in rsList ]

        sndAttachList = {}
        if len(srcAttachList)>0 :

            sndAttachList = {a['id'] : {'name':a['filename'], 'size':a['size']}  for a in srcAttachList if a['filename'] not in regAttachList}

            # if self.prjInfo.SYNC_SOURCE_SERVER_TYPE == "JIRA": #"SYNC_SOURCE_SERVER_TYPE"
            #     sndAttachList = {a['id'] : {'name':a['filename'], 'size':a['size']}  for a in srcAttachList if a['filename'] not in regAttachList}
            # else:
            #     srcAttachList = srcAttachList['attachments']
            #     sndAttachList = {a['id'] : {'name':a['filename'], 'size':a['size']}  for a in srcAttachList if a['filename'] not in regAttachList}

        for fid, fval in sndAttachList.items():

            srcIssueKey, targetIssueKey = srcIssue.key, targetIssue.key
            if self.syncToBase:
                srcIssueKey, targetIssueKey = (lambda a,b: (b,a))(srcIssueKey, targetIssueKey )

            # rt = self.syncDao.insertOpenAttachmentItem(srcIssue.key, targetIssue.key, self.syncPrjKey , direction, fid, fval['name'], fval['size'])
            rt = self.syncDao.insertOpenAttachmentItem(srcIssueKey, targetIssueKey, self.syncPrjKey , direction, fid, fval['name'], fval['size'])

            if rt and fval['name'] in targetAttachNameList :
                closeList.append(str(rt))
            else:
                # rst[fval['name']]=(rt, srcIssue.key, targetIssue.key, direction, fid)
                rst[fval['name']]=(rt, srcIssueKey, targetIssueKey, direction, fid)

        if(len(closeList) > 0):
            self.syncDao.updateAttachmentItemClose(closeList)

        return rst, errorLog

    # add comment 
    def createComment(self,srcIssue, targetIssue):
        res = True
        errorLog = ''

        if srcIssue is None or targetIssue is None:
            return res, errorLog
        print("add comment ... from ",srcIssue.key, ' to ',targetIssue.key)

        # get src comment list
        cmtList, errorLog = self.srcApi.getCommentList(srcIssue.key)

        if cmtList is None:
            errorLog = 'comment does not exists'
            return res, errorLog

        # -------------------------------------------------------------
        # for TEST
        # regCmtList = self.syncDao.selectCommentList(self.srcPrjKey, srcIssue.key, self.srcPrjKey )
        regCmtList = self.syncDao.selectCommentList(self.srcPrjKey, srcIssue.key, self.destPrjKey, targetIssue.key )
        # -------------------------------------------------------------


        # sc_id, src_project_key, src_issue_key, src_comment_id, 
        # target_project_key, target_issue_key, target_comment_id, 
        # sync_send_time, created, updated

        print(regCmtList)

        openCmtList = {i['src_comment_id']:i['sc_id'] for i in regCmtList if i['target_comment_id'] is None }
        openCmtList['-1']=None

        print('openCmtList : ', openCmtList)
        doneCmtList = [i['src_comment_id'] for i in regCmtList if i['target_comment_id']]
        print('doneCmtList : ', doneCmtList)
        # print(cmtList)
        print("cmt count : ", len(cmtList))

        for cmt in cmtList :
            i = cmt.raw
            srcCmtId = i['id']
            if srcCmtId in doneCmtList:
                print('already synced...')
                continue

            strCmt = "From : [~" + i['author']['displayName'] + "] ("+ self.srcPrjKey + ")(" + srcCmtId + ")(" #+ "\n"
            strCmt = strCmt + ")[" + i['created'] + "]\n"
            strCmt = strCmt + "--------------------------------------------------- \n"
            # strCmt = strCmt + "body: "+ i.raw['body']  + "\n"
            strCmt = strCmt + i['body']  + "\n"


            print("-"*50)


            # -------------------------------------------------------------
            # for TEST
            # if srcIssue.key == 'HHKGENSIX-2165': 
            #     testTargetKey = 'HHKGENSIX-2173'
            # elif srcIssue.key == 'HHKGENSIX-2173': 
            #     testTargetKey = 'HHKGENSIX-2165'
            # rsCmt = self.srcApi.addComment(testTargetKey, strCmt)
            rsCmt, errorLog = self.destApi.addComment(targetIssue.key, strCmt)
            # -------------------------------------------------------------

            if rsCmt:
                rsCmtId = None
                rsCmtId = rsCmt.id

                if srcCmtId not in openCmtList.keys():
                    self.syncDao.insertCommentItemClosed(self.srcPrjKey, srcIssue.key, srcCmtId, self.destPrjKey, targetIssue.key, rsCmtId)
                else:
                    self.syncDao.updateCommentItem(openCmtList[srcCmtId],rsCmtId)
            else:
                if srcCmtId not in openCmtList.keys():
                    self.syncDao.insertCommentItem(self.srcPrjKey, srcIssue.key, srcCmtId, self.destPrjKey, targetIssue.key)

        print('create Comment has been finished..')

        # exit(-1)

        return res, errorLog


class IssueItem():

    def __init__(self, issue, issueObj, destIssueObj, srcPrjKey,issueType):
        data = {}
        self.key = issue['uri'][6:] 
        # data['fields'] = issue
        # data['fields']['updated'] = issue['modifiedAt'] 
        self.issueObj = issueObj
        self.destIssueObj = destIssueObj

        # getFieldIdList(self, prjKey , issueType='Bug' ,resList=True):
        fieldList = self.issueObj.getFieldIdList(srcPrjKey,issueType, resList=False)

        # destFieldList = self.destIssueObj.getFieldIdList(srcPrjKey,issueType, resList=False)

        print('filedList : ')
        print(fieldList)

        print('issue : ')
        print(issue)

        # for k,v in fieldList.items():
        #     print(k,v)
        #     print('has key : ', 'exists' if v in issue else 'not exists')
        #     if v in issue :
        #         print('issue[v] : ', issue[v])
        #     else :
        #         print(v, ' is not in list')
            


        # dt = { k:issue[v] if v in issue else self.checkDataType(k) for k,v in fieldList.items() }
        dt = { k: self.changeVal(issue, k,v)  for k,v in fieldList.items() }

        data['fields'] = dt

        self.raw = data 

    def changeVal(self, issue, fieldName, filedId):
        res = None
        srcIsArray = False
        destIsArray = False

        srcFieldInfo = self.issueObj.getField(fieldName )
        destFieldInfo = self.destIssueObj.getField(fieldName )

        if srcFieldInfo:
            srcIsArray = srcFieldInfo['isArray']

        if destFieldInfo:
            destIsArray = destFieldInfo['isArray']
        
        if srcIsArray and destIsArray == False:
            if filedId in issue:
                res = issue[filedId][0]
        else:
            if filedId in issue:
                res = issue[filedId]

        return res 



    def checkDataType(self, fieldName):
        res = None
        fieldInfo = self.issueObj.getField(fieldName )
        isArray = fieldInfo['isArray']
        if isArray:
            res = []
        
        return res

