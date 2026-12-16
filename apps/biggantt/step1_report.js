        const allBoxData = __EMBEDDED_BOXES_JSON__;
        let currentFilter = 'open';
        let currentSortKey = 'default';
        let currentSortOrder = 'asc';
        let currentViewMode = 'card';

        // Selection state management
        const selectedBoxIds = new Set();
        let lastClickedBoxId = null;

        // Hierarchy tree state management
        const parentMap = new Map();
        const collapsedBoxIds = new Set();

        function initTreeHierarchy() {
            allBoxData.forEach(box => {
                const id = String(box.boxId);
                const pid = String(box.parentBoxId || 'ROOT');
                parentMap.set(id, pid);
            });
        }

        function isAncestorCollapsed(boxId) {
            let visited = new Set();
            let curr = parentMap.get(String(boxId));
            while (curr && curr !== 'ROOT' && curr !== 'None' && curr !== '' && !visited.has(curr)) {
                visited.add(curr);
                if (collapsedBoxIds.has(curr)) {
                    return true;
                }
                curr = parentMap.get(curr);
            }
            return false;
        }

        function toggleTreeItem(boxId, event) {
            if (event) {
                event.stopPropagation();
                event.preventDefault();
            }
            boxId = String(boxId);
            if (collapsedBoxIds.has(boxId)) {
                collapsedBoxIds.delete(boxId);
            } else {
                collapsedBoxIds.add(boxId);
            }
            updateTreeUI();
            filterBoxes();
        }

        function updateTreeUI() {
            document.querySelectorAll('.tree-toggle-btn').forEach(btn => {
                const id = String(btn.getAttribute('data-tree-id'));
                const icon = btn.querySelector('.tree-toggle-icon');
                const isCollapsed = collapsedBoxIds.has(id);
                if (icon) {
                    icon.textContent = isCollapsed ? '▶' : '▼';
                }
                btn.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
                btn.classList.toggle('is-collapsed', isCollapsed);
            });

            document.querySelectorAll('.child-count-pill').forEach(pill => {
                const id = String(pill.getAttribute('data-tree-id'));
                const isCollapsed = collapsedBoxIds.has(id);
                pill.classList.toggle('is-collapsed', isCollapsed);
            });

            document.querySelectorAll('.box-item').forEach(item => {
                const id = String(item.getAttribute('data-raw-id'));
                item.classList.toggle('tree-node-collapsed', collapsedBoxIds.has(id));
            });
            document.querySelectorAll('.excel-table-row').forEach(row => {
                const id = String(row.getAttribute('data-raw-id'));
                row.classList.toggle('tree-node-collapsed', collapsedBoxIds.has(id));
            });
        }

        function expandAllTree() {
            collapsedBoxIds.clear();
            updateTreeUI();
            filterBoxes();
            showToast("🌳 모든 하위 Box 트리를 펼쳤습니다.");
        }

        function collapseAllTree() {
            collapsedBoxIds.clear();
            allBoxData.forEach(box => {
                if (box.has_children) {
                    collapsedBoxIds.add(String(box.boxId));
                }
            });
            updateTreeUI();
            filterBoxes();
            showToast("📁 모든 상위 Box 트리를 접었습니다.");
        }

        function toggleClosedBoxSection() {
            const content = document.getElementById('closedBoxContent');
            const icon = document.getElementById('closedBoxToggleIcon');
            const btnText = document.getElementById('btnToggleClosedText');
            if (!content) return;

            const isHidden = content.style.display === 'none';
            if (isHidden) {
                content.style.display = 'block';
                if (icon) icon.textContent = '▼';
                if (btnText) btnText.textContent = '접기 ▲';
            } else {
                content.style.display = 'none';
                if (icon) icon.textContent = '▶';
                if (btnText) btnText.textContent = '펼치기 ▼ (__CLOSED_COUNT__개)';
            }
        }

        function getVisibleBoxIds() {
            // Both views use the same sorted order and visibility as the cards.
            return Array.from(document.querySelectorAll('.box-item'))
                .filter(item => item.style.display !== 'none')
                .map(item => String(item.getAttribute('data-raw-id')));
        }

        function syncSelectionUI() {
            document.querySelectorAll('.box-select-checkbox').forEach(cb => {
                cb.checked = selectedBoxIds.has(String(cb.getAttribute('data-raw-id')));
            });
            updateSelectedCount();
        }

        function onBoxCheckboxChange(checkboxEl, event) {
            const boxId = String(checkboxEl.getAttribute('data-raw-id'));
            const isChecked = checkboxEl.checked;
            const visibleIds = getVisibleBoxIds();
            const anchorIndex = visibleIds.indexOf(lastClickedBoxId);
            const clickedIndex = visibleIds.indexOf(boxId);
            let affectedIds = [boxId];

            if (event && event.shiftKey && anchorIndex !== -1 && clickedIndex !== -1) {
                const start = Math.min(anchorIndex, clickedIndex);
                const end = Math.max(anchorIndex, clickedIndex);
                affectedIds = visibleIds.slice(start, end + 1);
            }

            affectedIds.forEach(id => {
                if (isChecked) {
                    selectedBoxIds.add(id);
                } else {
                    selectedBoxIds.delete(id);
                }
            });
            lastClickedBoxId = boxId;
            syncSelectionUI();
        }

        function toggleSelectAll(checked) {
            const visibleIds = getVisibleBoxIds();
            visibleIds.forEach(id => {
                if (checked) {
                    selectedBoxIds.add(id);
                } else {
                    selectedBoxIds.delete(id);
                }
            });
            lastClickedBoxId = null;
            syncSelectionUI();
            showToast(`화면 목록 ${visibleIds.length}개 Box ${checked ? '선택' : '선택 해제'} 완료 (전체 선택: ${selectedBoxIds.size}개)`);
        }

        function clearSelection() {
            selectedBoxIds.clear();
            lastClickedBoxId = null;
            syncSelectionUI();
            showToast("모든 Box 선택이 해제되었습니다.");
        }

        function selectMigrationTargetsOnly() {
            selectedBoxIds.clear();
            lastClickedBoxId = null;

            let count = 0;
            allBoxData.forEach(box => {
                if (box.is_migration_target) {
                    const id = String(box.boxId);
                    selectedBoxIds.add(id);
                    count++;
                }
            });

            syncSelectionUI();
            showToast(`🚀 이관 대상 Box ${count}개가 선택되었습니다!`);
        }

        function selectByBoxIds() {
            const inputEl = document.getElementById('boxIdsInput');
            const inputVal = inputEl ? inputEl.value : '';
            if (!inputVal.trim()) {
                showToast("⚠️ Box ID를 입력해 주세요. (예: 1001, 1002, 1003)");
                return;
            }

            const rawIds = inputVal.split(/[\s,;\t\r\n]+/)
                .map(k => k.trim().replace(/^["']|["']$/g, ''))
                .filter(k => k.length > 0);
            if (rawIds.length === 0) return;

            const uniqueInputIds = Array.from(new Set(rawIds));
            const validBoxIdMap = new Map();
            allBoxData.forEach(box => {
                validBoxIdMap.set(String(box.boxId).trim(), box);
            });

            const matchedIds = [];
            const notFoundIds = [];

            uniqueInputIds.forEach(id => {
                if (validBoxIdMap.has(id)) {
                    matchedIds.push(id);
                } else {
                    notFoundIds.push(id);
                }
            });

            if (matchedIds.length === 0) {
                const preview = uniqueInputIds.slice(0, 5).join(', ') + (uniqueInputIds.length > 5 ? ' 외...' : '');
                showToast(`⚠️ 입력한 Box ID [${preview}]와 일치하는 Box가 없습니다.`);
                return;
            }

            matchedIds.forEach(id => {
                selectedBoxIds.add(id);
            });

            lastClickedBoxId = null;
            syncSelectionUI();

            let msg = `🎯 Box ID 총 ${matchedIds.length}개가 선택되었습니다!`;
            if (notFoundIds.length > 0) {
                const missedPreview = notFoundIds.slice(0, 3).join(', ') + (notFoundIds.length > 3 ? '...' : '');
                msg += ` (미일치: ${notFoundIds.length}개 [${missedPreview}])`;
            }
            showToast(msg);
        }

        function updateSelectedCount() {
            const countEl = document.getElementById('selectedCountDisplay');
            if (countEl) {
                countEl.textContent = selectedBoxIds.size;
            }
            const exportButton = document.getElementById('exportSelectedButton');
            const exportCount = document.getElementById('exportSelectedCount');
            if (exportButton) exportButton.disabled = selectedBoxIds.size === 0;
            if (exportCount) exportCount.textContent = `(${selectedBoxIds.size}개)`;

            const visibleIds = getVisibleBoxIds();
            const selectedVisibleCount = visibleIds.filter(id => selectedBoxIds.has(id)).length;
            ['selectAllCardHeader', 'selectAllHeader'].forEach(headerId => {
                const header = document.getElementById(headerId);
                if (!header) return;
                header.checked = visibleIds.length > 0 && selectedVisibleCount === visibleIds.length;
                header.indeterminate = selectedVisibleCount > 0 && selectedVisibleCount < visibleIds.length;
                header.disabled = visibleIds.length === 0;
            });
        }

        function exportSelectedBoxesToCSV() {
            if (selectedBoxIds.size === 0) {
                showToast("⚠️ 선택된 Box가 없습니다. 먼저 Box를 체크하거나 Box ID로 선택해 주세요.");
                return;
            }

            const targetBoxes = allBoxData.filter(b => selectedBoxIds.has(String(b.boxId)));

            const headers = [
                "Box ID",
                "Box Name",
                "Box Type",
                "시작일 (Start Date)",
                "종료일 (End Date)",
                "소유자 (Owner Name)",
                "소유자 이메일 (Owner Email)",
                "연동 Jira 프로젝트 (Jira Projects)",
                "상위 Box ID (Parent Box ID)",
                "Narrowing Query (JQL)",
                "Source Base URL",
                "Source Environment",
                "New Box ID"
            ];

            const rows = targetBoxes.map(b => {
                const pKeys = (b.jira_projects && b.jira_projects.length > 0) 
                    ? b.jira_projects 
                    : (b.configured_projects || []);
                return [
                    b.boxId || "",
                    b.boxName || "",
                    b.boxType || "",
                    b.boxStartDate || "",
                    b.boxEndDate || "",
                    b.owner_name || "",
                    b.owner_email || "",
                    pKeys.join(", "),
                    b.parentBoxId || "ROOT",
                    b.narrowing_query || "",
                    b.source_base_url || "",
                    b.source_environment || "STG",
                    b.newBoxId || ""
                ];
            });

            const escapeCsv = value => {
                const text = String(value == null ? '' : value).replace(/[\t\r\n]+/g, ' ');
                return `"${text.replace(/"/g, '""')}"`;
            };

            const csvContent = [headers.map(escapeCsv).join(','), ...rows.map(r => r.map(escapeCsv).join(','))].join('\r\n');
            const blob = new Blob(['\ufeff', csvContent], { type: 'text/csv;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = "migration_boxes.csv";
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);

            showToast(`✅ ${targetBoxes.length}개 Box가 'migration_boxes.csv'로 다운로드되었습니다! step2_import_cloud_boxes.py 실행 시 사용할 수 있습니다.`);
        }

        function toggleAccordion(headerElem, event) {
            if (event.target.closest('a') || window.getSelection().toString()) return;
            const item = headerElem.parentElement;
            item.classList.toggle('open');
        }

        function setFilter(filterType, btnElem) {
            currentFilter = filterType;
            document.querySelectorAll('.btn-filter').forEach(b => b.classList.remove('active'));
            btnElem.classList.add('active');
            filterBoxes();
        }

        function onSortSelectChange() {
            const select = document.getElementById('sortSelect');
            const [key, order] = select.value.split('-');
            applySort(key, order);
        }

        function sortByColumn(key) {
            if (currentSortKey === key) {
                currentSortOrder = (currentSortOrder === 'asc') ? 'desc' : 'asc';
            } else {
                currentSortKey = key;
                currentSortOrder = (key === 'dup') ? 'desc' : 'asc';
            }
            const selectVal = `${key}-${currentSortOrder}`;
            const selectElem = document.getElementById('sortSelect');
            if (selectElem) selectElem.value = selectVal;
            applySort(key, currentSortOrder);
        }

        function applySort(key, order) {
            currentSortKey = key;
            currentSortOrder = order;

            // Reset column header styles and icons
            ['id', 'name', 'projects', 'dup'].forEach(k => {
                const head = document.getElementById(`col-head-${k}`);
                const icon = document.getElementById(`sort-icon-${k}`);
                if (head) head.classList.remove('active-sort');
                if (icon) icon.textContent = '↕';
            });

            if (key !== 'default') {
                const activeHead = document.getElementById(`col-head-${key}`);
                const activeIcon = document.getElementById(`sort-icon-${key}`);
                if (activeHead) activeHead.classList.add('active-sort');
                if (activeIcon) activeIcon.textContent = (order === 'asc') ? '▲' : '▼';
            }

            const container = document.getElementById('boxList');
            const items = Array.from(container.children);

            const tableBody = document.getElementById('tableBody');
            const tableRows = Array.from(tableBody ? tableBody.children : []);

            const sortComparator = (a, b) => {
                if (key === 'default') {
                    const idxA = parseInt(a.getAttribute('data-raw-index') || '0');
                    const idxB = parseInt(b.getAttribute('data-raw-index') || '0');
                    return order === 'asc' ? (idxA - idxB) : (idxB - idxA);
                }

                if (key === 'dup') {
                    const dupA = parseInt(a.getAttribute('data-raw-dup') || '0');
                    const dupB = parseInt(b.getAttribute('data-raw-dup') || '0');
                    return order === 'asc' ? (dupA - dupB) : (dupB - dupA);
                }

                let valA = '', valB = '';
                if (key === 'id') {
                    valA = a.getAttribute('data-raw-id') || '';
                    valB = b.getAttribute('data-raw-id') || '';
                } else if (key === 'name') {
                    valA = a.getAttribute('data-raw-name') || '';
                    valB = b.getAttribute('data-raw-name') || '';
                } else if (key === 'projects') {
                    valA = a.getAttribute('data-raw-projects') || '';
                    valB = b.getAttribute('data-raw-projects') || '';
                }

                const cmp = valA.localeCompare(valB, 'ko-KR', { numeric: true, sensitivity: 'base' });
                return order === 'asc' ? cmp : -cmp;
            };

            items.sort(sortComparator);
            items.forEach(item => container.appendChild(item));

            if (tableBody && tableRows.length > 0) {
                tableRows.sort(sortComparator);
                tableRows.forEach(row => tableBody.appendChild(row));
            }
        }

        function filterBoxes() {
            const query = document.getElementById('searchInput').value.toLowerCase().trim();
            const boxIdQuery = document.getElementById('boxIdFilter').value.toLowerCase().trim();
            const boxType = document.getElementById('boxTypeFilter').value;
            const items = document.querySelectorAll('.box-item');
            const tableRows = document.querySelectorAll('.excel-table-row');
            const rowsById = new Map(Array.from(tableRows, row => [row.getAttribute('data-raw-id'), row]));
            let visibleCount = 0;

            items.forEach(item => {
                const id = item.getAttribute('data-id') || '';
                const type = item.getAttribute('data-type') || '';
                const name = item.getAttribute('data-name') || '';
                const owner = item.getAttribute('data-owner') || '';
                const projects = item.getAttribute('data-projects') || '';
                const jql = item.getAttribute('data-jql') || '';
                
                const isClosed = item.getAttribute('data-closed') === 'true';
                const isMigration = item.getAttribute('data-migration') === 'true';
                const isJqlEmpty = item.getAttribute('data-jqlempty') === 'true';
                const isDup = item.getAttribute('data-dup') === 'true';
                const isOwnerErr = item.getAttribute('data-ownererr') === 'true';
                const isDateErr = item.getAttribute('data-dateerr') === 'true';
                const isScopeErr = item.getAttribute('data-scopeerr') === 'true';
                const isJqlErr = item.getAttribute('data-jqlerr') === 'true';

                const matchesSearch = !query || id.includes(query) || name.includes(query) || owner.includes(query) || projects.includes(query) || jql.includes(query) || type.toLowerCase().includes(query);
                const matchesColumns = id.includes(boxIdQuery) && (!boxType || type === boxType);

                let matchesFilter = true;
                if (currentFilter === 'open') matchesFilter = isMigration;
                else if (currentFilter === 'closed') matchesFilter = isClosed;
                else if (currentFilter === 'jql_empty') matchesFilter = isJqlEmpty;
                else if (currentFilter === 'dup') matchesFilter = isDup;
                else if (currentFilter === 'scope_err') matchesFilter = isScopeErr;
                else if (currentFilter === 'jql_err') matchesFilter = isJqlErr;
                else if (currentFilter === 'owner_err') matchesFilter = isOwnerErr;
                else if (currentFilter === 'date_err') matchesFilter = isDateErr;

                const isSearching = Boolean(query || boxIdQuery);
                const rawId = item.getAttribute('data-raw-id') || '';
                const isTreeHidden = !isSearching && isAncestorCollapsed(rawId);

                const isVisible = matchesSearch && matchesColumns && matchesFilter && !isTreeHidden;
                item.style.display = isVisible ? 'block' : 'none';
                const tableRow = rowsById.get(item.getAttribute('data-raw-id'));
                if (tableRow) {
                    tableRow.style.display = isVisible ? '' : 'none';
                }
                if (isVisible) visibleCount++;
            });

            document.getElementById('visibleCount').textContent = visibleCount + ' / ' + items.length;
            updateSelectedCount();
        }

        function getVisibleBoxes() {
            const visibleIds = new Set(getVisibleBoxIds());
            return allBoxData.filter(box => visibleIds.has(String(box.boxId)));
        }

        function downloadBoxes(format) {
            const boxes = getVisibleBoxes();
            const headers = [
                "순번", "상위 Box ID (Parent Box ID)", "Box ID", "Box Name", "계층 레벨 (Depth)", "Box Type", "Box 상태 (Status)",
                "시작일", "종료일", "Owner Name", "Owner Email", 
                "Jira Projects", "Scope 상태", "JQL (Narrowing Query)", "JQL 상태", "검증 상태", "BigGantt URL", "BigPicture URL"
            ];
            const rows = boxes.map((box, index) => {
                const base = (box.source_base_url || '').replace(/\/$/, '');
                let statusStr = 'OPEN (이관 대상)';
                if (box.is_closed) statusStr = 'CLOSED (제외)';
                else if (box.is_jql_empty) statusStr = 'OPEN (JQL 0건 제외)';
                else if (box.jql_status === 'INVALID' || box.jql_status === 'ERROR') statusStr = 'OPEN (JQL 오류 제외)';
                else if (box.scope_anomaly || !box.is_scope_valid) statusStr = `OPEN (${box.scope_status_label || 'Scope제외'} - 제외)`;
                else if (!box.is_migration_target) statusStr = 'OPEN (제외)';

                const parentId = box.parentBoxId || 'ROOT';
                const depth = box.depth != null ? box.depth : 0;
                const prefix = box.hierarchy_prefix || (depth > 0 ? ('│  '.repeat(depth - 1) + '│  ⎿  ') : '');
                const cleanName = (prefix + (box.boxName || '')).replace(/\t|\r|\n/g, ' ');

                return [
                    index + 1,
                    parentId,
                    box.boxId,
                    cleanName,
                    depth,
                    box.boxType,
                    statusStr,
                    box.boxStartDate,
                    box.boxEndDate,
                    box.owner_name,
                    box.owner_email,
                    (box.jira_projects || []).join(', '),
                    box.scope_status_label,
                    box.narrowing_query || '-',
                    box.jql_status === 'WARNING' ? `경고: ${box.jql_error || ''}` : box.jql_status,
                    box.validation_status,
                    base ? `${base}/plugins/servlet/softwareplant-biggantt/#/box/${encodeURIComponent(box.boxId)}/g` : '',
                    base ? `${base}/secure/BigPicture.jspa?boxId=${encodeURIComponent(box.boxId)}#box/${encodeURIComponent(box.boxId)}` : ''
                ];
            });
            const separator = format === 'csv' ? ',' : '\t';
            const encode = value => {
                const text = String(value == null ? '' : value).replace(/[\t\r\n]+/g, ' ');
                return format === 'csv' ? `"${text.replace(/"/g, '""')}"` : text;
            };
            const content = [headers, ...rows].map(row => row.map(encode).join(separator)).join('\r\n');
            const blob = new Blob(['\ufeff', content], { type: format === 'csv' ? 'text/csv;charset=utf-8' : 'text/tab-separated-values;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = `exported_boxes_filtered.${format}`;
            document.body.appendChild(link);
            link.click();
            link.remove();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        }

        function copyToExcel(onlyVisible = true) {
            const visibleIds = new Set();
            if (onlyVisible) {
                document.querySelectorAll('.box-item').forEach(item => {
                    if (item.style.display !== 'none') {
                        visibleIds.add(item.getAttribute('data-raw-id'));
                    }
                });
            }

            const targetBoxes = onlyVisible 
                ? allBoxData.filter(b => visibleIds.has(String(b.boxId)))
                : allBoxData;

            if (targetBoxes.length === 0) {
                showToast("⚠️ 복사할 Box 데이터가 없습니다.");
                return;
            }

            const headers = [
                "순번", "상위 Box ID (Parent Box ID)", "Box ID", "Box Name", "계층 레벨 (Depth)", "Box Type", "Box 상태 (Status)",
                "시작일", "종료일", "Owner Name", "Owner Email", 
                "Jira Projects", "Scope 상태", "JQL (Narrowing Query)", "JQL 상태", "검증 상태", "BigGantt URL", "BigPicture URL"
            ];

            const rows = targetBoxes.map((b, idx) => {
                const ganttUrl = b.source_base_url ? `${b.source_base_url.replace(/\/$/, '')}/plugins/servlet/softwareplant-biggantt/#/box/${encodeURIComponent(b.boxId)}/g` : "";
                const bpUrl = b.source_base_url ? `${b.source_base_url}/secure/BigPicture.jspa?boxId=${b.boxId}#box/${b.boxId}` : "";
                
                const parentId = b.parentBoxId || 'ROOT';
                const depth = b.depth != null ? b.depth : 0;
                const prefix = b.hierarchy_prefix || (depth > 0 ? ('│  '.repeat(depth - 1) + '│  ⎿  ') : '');
                const cleanName = (prefix + (b.boxName || "")).replace(/\t|\r|\n/g, " ");
                const cleanJql = (b.narrowing_query || "-").replace(/\t|\r|\n/g, " ");

                let statusStr = 'OPEN (이관 대상)';
                if (b.is_closed) statusStr = 'CLOSED (제외)';
                else if (b.is_jql_empty) statusStr = 'OPEN (JQL 0건 제외)';
                else if (b.jql_status === 'INVALID' || b.jql_status === 'ERROR') statusStr = 'OPEN (JQL 오류 제외)';
                else if (b.scope_anomaly || !b.is_scope_valid) statusStr = `OPEN (${b.scope_status_label || 'Scope제외'} - 제외)`;
                else if (!b.is_migration_target) statusStr = 'OPEN (제외)';
                let jqlStatusText = b.jql_status || "NONE";
                if (b.jql_status === "VALID") jqlStatusText = `정상 (${b.jql_total_matched || 0}건)`;
                else if (b.jql_status === "WARNING") jqlStatusText = `경고: ${b.jql_error || ''}`;
                else if (b.jql_status === "INVALID") jqlStatusText = `오류: ${b.jql_error || ''}`;

                return [
                    idx + 1,
                    parentId,
                    b.boxId || "",
                    cleanName,
                    depth,
                    b.boxType || "",
                    statusStr,
                    b.boxStartDate || "",
                    b.boxEndDate || "",
                    b.owner_name || "",
                    b.owner_email || "",
                    (b.jira_projects || []).join(", "),
                    b.scope_status_label || "",
                    cleanJql,
                    jqlStatusText,
                    b.validation_status || "",
                    ganttUrl,
                    bpUrl
                ].join("\t");
            });

            const tsvText = [headers.join("\t"), ...rows].join("\n");

            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(tsvText).then(() => {
                    showToast(`✅ ${targetBoxes.length}개 Box 정보가 엑셀 형식(TSV)으로 복사되었습니다! 엑셀에서 Ctrl+V 하세요.`);
                }).catch(err => {
                    console.warn("Clipboard API failed, opening modal:", err);
                    openCopyModal(tsvText);
                });
            } else {
                openCopyModal(tsvText);
            }
        }

        function showToast(msg) {
            const toast = document.getElementById('toast');
            toast.textContent = msg;
            toast.style.display = 'block';
            toast.style.opacity = '1';
            clearTimeout(window._toastTimeout);
            window._toastTimeout = setTimeout(() => {
                toast.style.opacity = '0';
                setTimeout(() => { toast.style.display = 'none'; }, 300);
            }, 3500);
        }

        function openCopyModal(text) {
            if (!text) {
                const visibleIds = new Set();
                document.querySelectorAll('.box-item').forEach(item => {
                    if (item.style.display !== 'none') visibleIds.add(item.getAttribute('data-raw-id'));
                });
                const targetBoxes = allBoxData.filter(b => visibleIds.has(String(b.boxId)));
                const headers = [
                    "순번", "상위 Box ID (Parent Box ID)", "Box ID", "Box Name", "계층 레벨 (Depth)", "Box Type", "Box 상태 (Status)",
                    "시작일", "종료일", "Owner Name", "Owner Email", 
                    "Jira Projects", "Scope 상태", "JQL (Narrowing Query)", "JQL 상태", "검증 상태", "BigGantt URL", "BigPicture URL"
                ];
                const rows = targetBoxes.map((b, idx) => {
                    const ganttUrl = b.source_base_url ? `${b.source_base_url.replace(/\/$/, '')}/plugins/servlet/softwareplant-biggantt/#/box/${encodeURIComponent(b.boxId)}/g` : "";
                    const bpUrl = b.source_base_url ? `${b.source_base_url}/secure/BigPicture.jspa?boxId=${b.boxId}#box/${b.boxId}` : "";
                    const parentId = b.parentBoxId || 'ROOT';
                    const depth = b.depth != null ? b.depth : 0;
                    const prefix = b.hierarchy_prefix || (depth > 0 ? ('│  '.repeat(depth - 1) + '│  ⎿  ') : '');
                    const cleanName = (prefix + (b.boxName || "")).replace(/\t|\r|\n/g, " ");
                    const cleanJql = (b.narrowing_query || "-").replace(/\t|\r|\n/g, " ");
                    let statusStr = 'OPEN (이관 대상)';
                    if (b.is_closed) statusStr = 'CLOSED (제외)';
                    else if (b.is_jql_empty) statusStr = 'OPEN (JQL 0건 제외)';
                    else if (b.jql_status === 'INVALID' || b.jql_status === 'ERROR') statusStr = 'OPEN (JQL 오류 제외)';
                    else if (b.scope_anomaly || !b.is_scope_valid) statusStr = `OPEN (${b.scope_status_label || 'Scope제외'} - 제외)`;
                    else if (!b.is_migration_target) statusStr = 'OPEN (제외)';
                    let jqlStatusText = b.jql_status || "NONE";
                    if (b.jql_status === "VALID") jqlStatusText = `정상 (${b.jql_total_matched || 0}건)`;
                    else if (b.jql_status === "WARNING") jqlStatusText = `경고: ${b.jql_error || ''}`;
                    else if (b.jql_status === "INVALID") jqlStatusText = `오류: ${b.jql_error || ''}`;

                    return [
                        idx + 1, parentId, b.boxId || "", cleanName, depth, b.boxType || "", statusStr,
                        b.boxStartDate || "", b.boxEndDate || "", b.owner_name || "", b.owner_email || "",
                        (b.jira_projects || []).join(", "), b.scope_status_label || "", cleanJql,
                        jqlStatusText, b.validation_status || "", ganttUrl, bpUrl
                    ].join("\t");
                });
                text = [headers.join("\t"), ...rows].join("\n");
            }
            const modal = document.getElementById('copyModal');
            const textarea = document.getElementById('copyTextarea');
            textarea.value = text;
            modal.style.display = 'flex';
            textarea.focus();
            textarea.select();
        }

        function closeCopyModal() {
            document.getElementById('copyModal').style.display = 'none';
        }

        function copyFromModalTextarea() {
            const textarea = document.getElementById('copyTextarea');
            textarea.focus();
            textarea.select();
            document.execCommand('copy');
            showToast("✅ 클립보드에 복사되었습니다! 엑셀에서 Ctrl+V 하세요.");
        }

        function setViewMode(mode) {
            currentViewMode = mode;
            const cardBtn = document.getElementById('btnViewCard');
            const tableBtn = document.getElementById('btnViewTable');
            const cardList = document.getElementById('boxList');
            const cardHeaders = document.querySelector('.box-list-column-headers');
            const tableContainer = document.getElementById('boxTableContainer');

            if (mode === 'card') {
                cardBtn.classList.add('active');
                tableBtn.classList.remove('active');
                cardList.style.display = 'flex';
                cardHeaders.style.display = 'grid';
                tableContainer.style.display = 'none';
            } else {
                tableBtn.classList.add('active');
                cardBtn.classList.remove('active');
                cardList.style.display = 'none';
                cardHeaders.style.display = 'none';
                tableContainer.style.display = 'block';
            }
        }

        // Start with migration targets visible and no implicit selection.
        initTreeHierarchy();
        updateTreeUI();
        filterBoxes();
