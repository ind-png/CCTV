// frontend/js/app.js
// CCTV Operations & Intelligence System - Client Logic

let activeUnitIp = '';
let activePlaybackUnitIp = '';
let activeMainTab = 'overview'; // 'overview', 'updown', 'playback', 'storage', or 'history'
let auditDays = 2;

// Cached State
let cachedUpDownData = null;
let cachedPlaybackData = null;
let cachedHealthPlaybackData = null;
let cachedNvrOverview = null;
let selectedOverviewUnitIp = '';
let activeOverviewStatusFilter = 'ALL';
let previousOverviewCameraStatuses = null;
let nvrOverviewRequestInProgress = false;
let previousOfflineSet = new Set();
let playbackAuditInProgress = false;

// Active Filters
let activeUpDownFilter = 'ALL';
let activePlaybackFilter = 'ALL';
let lastModalPlaybackData = null;
let auditMinGap = 300; // 5 minutes default real gap threshold
let modalGapThreshold = 300; // 5 minutes default modal filter

function escapeHtml(str) {
    if (!str) return '';
    return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

// Audio context for sound chime
let audioCtx = null;

// =========================================================================
// Initialization
// =========================================================================
document.addEventListener('DOMContentLoaded', () => {
    updateDesktopNotificationStatus();
    loadNvrShortcuts();
    loadNvrOverview();

    // Wire Enter key listeners for smooth typing experience
    const upDownInput = document.getElementById('upDownIpInput');
    if (upDownInput) {
        upDownInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') submitUpDownScan();
        });
    }

    const playbackInput = document.getElementById('playbackIpInput');
    if (playbackInput) {
        playbackInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') submitPlaybackAudit();
        });
    }

    const storageInput = document.getElementById('storageIpInput');
    if (storageInput) {
        storageInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') submitStorageCheck();
        });
    }

});

async function loadNvrShortcuts() {
    const containers = document.querySelectorAll('.nvr-shortcut-list');
    if (!containers.length) return;

    try {
        const response = await fetch('/api/units');
        const contentType = response.headers.get('content-type') || '';
        if (!contentType.includes('application/json')) {
            const detail = response.ok
                ? 'The NVR list returned an unexpected response.'
                : `Could not load NVR units (HTTP ${response.status}).`;
            throw new Error(detail);
        }
        const data = await response.json();
        if (!response.ok || !Array.isArray(data.units) || !data.units.length) {
            throw new Error(data.error || 'Could not load configured NVR units.');
        }

        containers.forEach(container => {
            const links = data.units.map(unit => {
                const ip = typeof unit.full_ip === 'string' ? unit.full_ip : '';
                const octets = ip.split('.');
                if (
                    octets.length !== 4
                    || octets.some(octet => !/^\d{1,3}$/.test(octet) || Number(octet) > 255)
                ) {
                    throw new Error('The server returned an invalid NVR IP address.');
                }

                const link = document.createElement('a');
                link.className = 'nvr-shortcut';
                link.href = `http://${ip}`;
                link.target = '_blank';
                link.rel = 'noopener noreferrer';
                link.setAttribute(
                    'aria-label',
                    `Open ${unit.name || 'NVR Unit'} (${unit.short_ip || ip}) login page`
                );

                const name = document.createElement('span');
                name.className = 'nvr-shortcut-name';
                name.textContent = unit.name || 'NVR Unit';

                const address = document.createElement('span');
                address.className = 'nvr-shortcut-ip';
                address.textContent = unit.short_ip || ip;

                link.append(name, address);
                return link;
            });
            container.replaceChildren(...links);
        });
    } catch (error) {
        console.error('NVR login shortcuts error:', error);
        showGlobalError(error.message || 'Could not load NVR login shortcuts.');
    }
}

async function logoutFromDashboard() {
    const button = document.querySelector('.logout-button');
    if (button) button.disabled = true;
    try {
        const response = await fetch('/api/auth/logout', { method: 'POST' });
        if (!response.ok) {
            const result = await response.json();
            throw new Error(result.error || 'Could not sign out.');
        }
        window.location.replace('/login');
    } catch (error) {
        if (button) button.disabled = false;
        showGlobalError(error.message);
    }
}

// =========================================================================
// Main Navigation Tab Switching (Vertical Sidebar)
// =========================================================================
function switchMainTab(tab) {
    activeMainTab = tab;
    if (tab !== 'playback') {
        document.getElementById('globalErrorAlert')?.classList.add('hidden');
    }

    // Toggle vertical sidebar button styles
    const btnOverview = document.getElementById('navItemOverview');
    const btnUpDown = document.getElementById('navItemUpDown');
    const btnPlayback = document.getElementById('navItemPlayback');
    const btnHistory = document.getElementById('navItemHistory');
    const btnStorage = document.getElementById('navItemStorage');

    if (btnOverview) btnOverview.classList.toggle('active', tab === 'overview');
    if (btnUpDown) btnUpDown.classList.toggle('active', tab === 'updown');
    if (btnPlayback) btnPlayback.classList.toggle('active', tab === 'playback');
    if (btnHistory) btnHistory.classList.toggle('active', tab === 'history');
    if (btnStorage) btnStorage.classList.toggle('active', tab === 'storage');

    // Toggle view containers
    const viewOverview = document.getElementById('viewOverview');
    const viewUpDown = document.getElementById('viewUpDown');
    const viewPlayback = document.getElementById('viewPlayback');
    const viewHistory = document.getElementById('viewHistory');
    const viewStorage = document.getElementById('viewStorage');

    if (viewOverview) viewOverview.classList.toggle('hidden', tab !== 'overview');
    if (viewUpDown) viewUpDown.classList.toggle('hidden', tab !== 'updown');
    if (viewPlayback) viewPlayback.classList.toggle('hidden', tab !== 'playback');
    if (viewHistory) viewHistory.classList.toggle('hidden', tab !== 'history');
    if (viewStorage) viewStorage.classList.toggle('hidden', tab !== 'storage');

    // Update breadcrumb
    const crumb = document.getElementById('crumbCurrent');
    if (crumb) {
        crumb.innerText = tab === 'overview'
            ? 'NVR Overview'
            : tab === 'updown'
                ? 'Camera Health (Up/Down)'
                : tab === 'playback'
                    ? 'Playback & Gap Audit'
                    : tab === 'storage'
                        ? 'Camera Storage'
                        : 'Recording History';
    }

    if (tab === 'history') loadRecordingHistory();
}

async function loadNvrOverview() {
    if (nvrOverviewRequestInProgress) return;
    nvrOverviewRequestInProgress = true;
    const button = document.getElementById('btnRefreshOverview');
    const updatedAt = document.getElementById('overviewUpdatedAt');
    document.getElementById('globalErrorAlert')?.classList.add('hidden');
    if (button) button.disabled = true;
    if (updatedAt) updatedAt.innerText = 'Checking configured NVRs...';

    try {
        const response = await fetch('/api/nvr-overview');
        const data = await response.json();
        if (!response.ok || data.error) {
            throw new Error(data.error || 'Could not load NVR status.');
        }

        notifyOverviewStatusChanges(data.units || []);
        cachedNvrOverview = data;
        if (!data.units?.some(unit => unit.ip === selectedOverviewUnitIp)) {
            selectedOverviewUnitIp = '';
        }
        renderNvrOverview();
        if (updatedAt) {
            updatedAt.innerText = `Last checked ${new Date().toLocaleTimeString()}`;
        }
    } catch (error) {
        if (updatedAt) updatedAt.innerText = 'NVR status check failed.';
        showGlobalError(error.message);
        console.error('NVR overview error:', error);
    } finally {
        if (button) button.disabled = false;
        nvrOverviewRequestInProgress = false;
    }
}

function notifyOverviewStatusChanges(units) {
    const previousStatuses = previousOverviewCameraStatuses;
    const nextStatuses = new Map(previousStatuses || []);
    const wentOffline = [];
    const recovered = [];

    units.forEach(unit => {
        if (unit.error) return;

        const unitPrefix = `${unit.ip}:`;
        nextStatuses.forEach((_, key) => {
            if (key.startsWith(unitPrefix)) nextStatuses.delete(key);
        });

        (unit.channels || []).forEach(camera => {
            const cameraKey = `${unit.ip}:${camera.channel_id ?? camera.channel}`;
            const previousStatus = previousStatuses?.get(cameraKey);
            nextStatuses.set(cameraKey, camera.status);

            if (previousStatus === 'ONLINE' && camera.status === 'OFFLINE') {
                wentOffline.push({ unit, camera });
            } else if (previousStatus === 'OFFLINE' && camera.status === 'ONLINE') {
                recovered.push({ unit, camera });
            }
        });
    });

    previousOverviewCameraStatuses = nextStatuses;
    if (!previousStatuses) return;

    const summarize = cameras => {
        const names = cameras.slice(0, 5).map(({ unit, camera }) =>
            `${unit.name} ${camera.channel || `CH-${camera.channel_id}`} ${camera.name}`
        );
        const additionalCount = cameras.length - names.length;
        return `${names.join('; ')}${additionalCount > 0 ? `; +${additionalCount} more` : ''}`;
    };

    if (wentOffline.length) {
        sendDesktopAlert('CCTV Camera Offline', summarize(wentOffline));
        triggerChime(false);
    }
    if (recovered.length) {
        sendDesktopAlert('CCTV Camera Recovered', summarize(recovered));
        triggerChime(true);
    }
}

function renderNvrOverview() {
    if (!cachedNvrOverview) return;

    const units = cachedNvrOverview.units || [];
    const unitSelect = document.getElementById('overviewUnitSelect');
    const tbody = document.getElementById('overviewCameraTbody');
    const selectedUnits = selectedOverviewUnitIp
        ? units.filter(unit => unit.ip === selectedOverviewUnitIp)
        : units;
    const channels = selectedUnits.flatMap(unit =>
        (unit.channels || []).map(camera => ({ ...camera, unit }))
    );
    const working = channels.filter(camera => camera.status === 'ONLINE').length;
    const stopped = channels.length - working;
    const isCameraVisible = camera =>
        activeOverviewStatusFilter === 'ALL' ||
        (activeOverviewStatusFilter === 'WORKING'
            ? camera.status === 'ONLINE'
            : camera.status !== 'ONLINE');
    const visibleChannels = channels.filter(isCameraVisible);
    const selectedUnit = selectedUnits.length === 1 && selectedOverviewUnitIp
        ? selectedUnits[0]
        : null;

    document.getElementById('overviewTotalCameras').innerText = channels.length;
    document.getElementById('overviewWorkingCameras').innerText = working;
    document.getElementById('overviewStoppedCameras').innerText = stopped;
    document.getElementById('overviewCameraScope').innerText = selectedUnit
        ? `${selectedUnit.name} (${selectedUnit.short_ip || selectedUnit.ip})`
        : 'All configured NVRs';
    [
        ['overviewFilterAll', 'ALL'],
        ['overviewFilterWorking', 'WORKING'],
        ['overviewFilterStopped', 'STOPPED'],
    ].forEach(([id, filter]) => {
        const button = document.getElementById(id);
        button.classList.toggle('active', activeOverviewStatusFilter === filter);
        button.setAttribute('aria-pressed', String(activeOverviewStatusFilter === filter));
    });

    const options = [new Option('All NVRs', '')];
    units.forEach(unit => {
        const label = `${unit.short_ip || unit.ip} (${formatUnitDisplayName(unit.name)})`;
        options.push(new Option(label, unit.ip));
    });
    unitSelect.replaceChildren(...options);
    unitSelect.value = selectedOverviewUnitIp;

    const rows = document.createDocumentFragment();
    selectedUnits.forEach(unit => {
        if (unit.error) {
            const row = document.createElement('tr');
            const errorCell = document.createElement('td');
            errorCell.colSpan = 6;
            errorCell.textContent =
                `${unit.name} (${unit.short_ip || unit.ip}) — NVR DOWN: ${unit.error}`;
            row.appendChild(errorCell);
            rows.appendChild(row);
        }

        (unit.channels || []).filter(isCameraVisible).forEach(camera => {
            const row = document.createElement('tr');
            const values = [
                unit.short_ip || unit.ip,
                camera.channel || `CH-${camera.channel_id}`,
                camera.name || 'Unnamed camera',
                camera.ip || 'N/A',
            ];
            values.forEach((value, index) => {
                const cell = document.createElement('td');
                cell.textContent = value;
                if (index === 1) {
                    const strong = document.createElement('strong');
                    strong.textContent = value;
                    cell.replaceChildren(strong);
                }
                row.appendChild(cell);
            });

            const statusCell = document.createElement('td');
            const isWorking = camera.status === 'ONLINE';
            const badge = document.createElement('span');
            badge.className = `badge ${isWorking ? 'badge-green' : 'badge-red'}`;
            badge.textContent = isWorking ? 'WORKING' : 'STOPPED';
            statusCell.appendChild(badge);
            row.appendChild(statusCell);

            const detailsCell = document.createElement('td');
            detailsCell.textContent = camera.diagnostic || (isWorking ? 'Active Stream' : 'No Signal');
            row.appendChild(detailsCell);
            rows.appendChild(row);
        });
    });

    if (!visibleChannels.length && !selectedUnits.some(unit => unit.error)) {
        const row = document.createElement('tr');
        const cell = document.createElement('td');
        cell.colSpan = 6;
        cell.textContent = channels.length
            ? `No ${activeOverviewStatusFilter.toLowerCase()} cameras.`
            : 'No camera status data is available.';
        row.appendChild(cell);
        rows.appendChild(row);
    }
    tbody.replaceChildren(rows);
}

function setOverviewStatusFilter(filter) {
    activeOverviewStatusFilter = filter;
    renderNvrOverview();
}

function selectOverviewNvr(ip) {
    selectedOverviewUnitIp = ip;
    renderNvrOverview();
}

async function submitStorageCheck() {
    const input = document.getElementById('storageIpInput');
    const targetIp = input ? input.value.trim() : '';
    if (!targetIp) {
        showGlobalError('Enter an NVR IP or configured alias in Camera Storage.');
        return;
    }

    const loader = document.getElementById('globalLoader');
    const loaderMsg = document.getElementById('loaderMessage');
    const checkButton = document.getElementById('btnCheckStorage');
    document.getElementById('globalErrorAlert')?.classList.add('hidden');
    loaderMsg.innerText = `Reading NVR storage from ${targetIp}...`;
    loader.classList.remove('hidden');
    if (checkButton) checkButton.disabled = true;

    try {
        const response = await fetch(`/api/storage?ip=${encodeURIComponent(targetIp)}`);
        const data = await response.json();
        if (!response.ok || data.error) {
            throw new Error(data.error || 'Failed to retrieve NVR storage.');
        }
        renderStorageResults(data);
    } catch (error) {
        showGlobalError(error.message);
        console.error('NVR storage check error:', error);
    } finally {
        loader.classList.add('hidden');
        if (checkButton) checkButton.disabled = false;
    }
}

function formatStorageSize(megabytes) {
    const value = Number(megabytes);
    if (!Number.isFinite(value) || value < 0) return 'Unavailable';
    return `${(value / 1024).toLocaleString(undefined, { maximumFractionDigits: 2 })} GB`;
}

function renderStorageResults(data) {
    const disks = data.disks || [];
    document.getElementById('storageTotalCapacity').innerText = formatStorageSize(data.total_capacity_mb);
    document.getElementById('storageTotalUsed').innerText = formatStorageSize(data.total_used_mb);
    document.getElementById('storageTotalFree').innerText = formatStorageSize(data.total_free_mb);
    document.getElementById('storageUnitName').innerText = data.name || 'NVR storage';
    document.getElementById('storageUnitHeading').innerText = `${data.name || 'NVR Unit'} (${data.ip || ''}) — NVR Disks`;

    const tbody = document.getElementById('storageTbody');
    tbody.replaceChildren();
    disks.forEach(disk => {
        const row = document.createElement('tr');
        const capacity = Number(disk.capacity_mb);
        const used = Number(disk.used_mb);
        const usage = capacity > 0 && Number.isFinite(used)
            ? Math.min(100, Math.max(0, (used / capacity) * 100))
            : 0;
        const diskStatus = String(disk.status || 'Unknown');
        const normalizedStatus = diskStatus.toLowerCase();
        const statusClass = ['ok', 'normal', 'healthy', 'online'].includes(normalizedStatus)
            ? 'badge-green'
            : ['error', 'abnormal', 'failed', 'offline'].includes(normalizedStatus)
                ? 'badge-red'
                : 'badge-amber';
        const statusBadge = document.createElement('span');
        statusBadge.className = `badge ${statusClass}`;
        statusBadge.innerText = diskStatus;

        const values = [
            disk.name || `Disk ${disk.id}`,
            null,
            formatStorageSize(disk.capacity_mb),
            formatStorageSize(disk.used_mb),
            formatStorageSize(disk.free_mb),
        ];
        values.forEach((value, index) => {
            const cell = document.createElement('td');
            if (index === 1) {
                cell.appendChild(statusBadge);
            } else {
                cell.innerText = value;
                if (index === 0) {
                    const strong = document.createElement('strong');
                    strong.innerText = value;
                    cell.replaceChildren(strong);
                }
            }
            row.appendChild(cell);
        });

        const usageCell = document.createElement('td');
        const progress = document.createElement('progress');
        progress.className = 'storage-progress';
        progress.max = 100;
        progress.value = usage;
        progress.setAttribute('aria-label', `${usage.toFixed(1)}% used`);
        const usageLabel = document.createElement('span');
        usageLabel.innerText = `${usage.toFixed(1)}%`;
        usageCell.append(progress, usageLabel);
        row.appendChild(usageCell);
        tbody.appendChild(row);
    });

    document.getElementById('storageNoResults').classList.toggle('hidden', disks.length > 0);
    document.getElementById('storageResultsArea').classList.remove('hidden');
}

// =========================================================================
// MODULE 1: Camera Health (Up & Down Live Status)
// =========================================================================
function submitUpDownScan() {
    const input = document.getElementById('upDownIpInput');
    let targetIp = input ? input.value.trim() : '';

    if (!targetIp) {
        targetIp = activeUnitIp || '19.10';
        if (input) input.value = targetIp;
    }

    scanUpDownHealth(targetIp);
}

async function scanUpDownHealth(targetIp) {
    const loader = document.getElementById('globalLoader');
    const loaderMsg = document.getElementById('loaderMessage');
    const errorAlert = document.getElementById('globalErrorAlert');
    const scanBtn = document.getElementById('btnCheckUpDown');
    const resultsArea = document.getElementById('upDownResultsArea');

    errorAlert.classList.add('hidden');
    loaderMsg.innerText = `Connecting to ${targetIp} safely via single bulk ISAPI... Zero-Lockout guaranteed.`;
    loader.classList.remove('hidden');
    if (scanBtn) scanBtn.disabled = true;

    try {
        const resp = await fetch(`/api/check-status?ip=${encodeURIComponent(targetIp)}`);
        const data = await resp.json();

        if (!resp.ok || data.error) {
            throw new Error(data.error || "Failed to inspect camera health");
        }

        cachedUpDownData = data;
        activeUnitIp = data.ip || targetIp;
        if (cachedHealthPlaybackData && cachedHealthPlaybackData.unit_ip !== activeUnitIp) {
            cachedHealthPlaybackData = null;
        }

        // Update Top Active Unit Chip
        const unitChip = document.getElementById('activeUnitChip');
        if (unitChip) {
            unitChip.innerText = `NVR: ${data.name || 'Unit'} (${data.ip})`;
            unitChip.style.display = 'inline-block';
        }

        // Auto-Recovery & Alert Tracking
        trackRecoveryAndAlerts(data);

        // Update Stat Cards
        document.getElementById('upDownTotal').innerText = data.total || 0;
        document.getElementById('upDownOnline').innerText = data.online || 0;
        document.getElementById('upDownOffline').innerText = data.offline || 0;

        // Filter Counts
        document.getElementById('fCountAll').innerText = data.total || 0;
        document.getElementById('fCountOffline').innerText = data.offline || 0;
        document.getElementById('fCountOnline').innerText = data.online || 0;

        // Reveal results container smoothly!
        if (resultsArea) resultsArea.classList.remove('hidden');

        // Render Table
        renderUpDownTable();

    } catch (err) {
        showGlobalError(err.message);
        console.error("Up/Down scan error:", err);
    } finally {
        loader.classList.add('hidden');
        if (scanBtn) scanBtn.disabled = false;
    }
}

// Map of unit IP -> Set of offline channel IDs
let previousOfflineByUnit = {};

function trackRecoveryAndAlerts(data) {
    const unitKey = data.ip;
    const channels = data.channels || [];
    const hasPreviousSnapshot = Object.prototype.hasOwnProperty.call(
        previousOfflineByUnit,
        unitKey
    );
    const prevOfflineSet = previousOfflineByUnit[unitKey] || new Set();
    const currentOfflineIds = new Set(
        channels.filter(camera => camera.status === 'OFFLINE').map(camera => camera.channel_id)
    );
    const newlyOfflineList = hasPreviousSnapshot
        ? channels.filter(camera =>
            camera.status === 'OFFLINE' && !prevOfflineSet.has(camera.channel_id)
        )
        : [];

    // Report recovered cameras; stopped cameras stay in the Stopped category.
    const recoveredList = [];
    prevOfflineSet.forEach(cid => {
        if (!currentOfflineIds.has(cid)) {
            const cam = channels.find(c => c.channel_id === cid);
            if (cam) {
                recoveredList.push({
                    channel: cam.channel,
                    name: cam.name,
                    ip: cam.ip
                });
            }
        }
    });

    const recBanner = document.getElementById('recoveredBanner');
    const recCount = document.getElementById('recoveredBannerCount');
    const recContainer = document.getElementById('recoveredItemsContainer');

    if (recoveredList.length > 0 && prevOfflineSet.size > 0) {
        if (recCount) recCount.innerText = `${recoveredList.length} Cameras Recovered`;
        if (recContainer) {
            recContainer.innerHTML = '';
            recoveredList.forEach(c => {
                const row = document.createElement('div');
                row.className = 'recovered-item-row';
                row.innerHTML = `
                    <span class="recovered-badge">ONLINE</span>
                    <strong>${c.channel}</strong>: ${c.name}
                    <span style="color:#047857; font-size:12px; margin-left:auto;">[IP: ${c.ip}] - Camera connection restored</span>
                `;
                recContainer.appendChild(row);
            });
        }
        if (recBanner) recBanner.classList.remove('hidden');
        sendDesktopAlert(
            'CCTV Camera Recovered',
            recoveredList.map(camera => `${camera.channel} ${camera.name}`).join('; ')
        );
        triggerChime(true);
    } else {
        if (recBanner) recBanner.classList.add('hidden');
    }

    if (newlyOfflineList.length) {
        const cameraList = newlyOfflineList
            .slice(0, 5)
            .map(camera => `${camera.channel} ${camera.name}`)
            .join('; ');
        const additionalCount = newlyOfflineList.length - 5;
        sendDesktopAlert(
            'CCTV Camera Offline',
            `${cameraList}${additionalCount > 0 ? `; +${additionalCount} more` : ''}`
        );
        triggerChime(false);
    }

    // Save current offline set for this specific unit
    previousOfflineByUnit[unitKey] = currentOfflineIds;
}

function dismissRecoveredBanner() {
    document.getElementById('recoveredBanner').classList.add('hidden');
}

function setUpDownFilter(filter) {
    activeUpDownFilter = filter;
    ['fAll', 'fOffline', 'fOnline'].forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.remove('active');
    });

    if (filter === 'ALL') {
        const b = document.getElementById('fAll');
        if (b) b.classList.add('active');
    } else if (filter === 'OFFLINE') {
        const b = document.getElementById('fOffline');
        if (b) b.classList.add('active');
    } else if (filter === 'ONLINE') {
        const b = document.getElementById('fOnline');
        if (b) b.classList.add('active');
    }

    renderUpDownTable();
}

function onUpDownSearch() {
    renderUpDownTable();
}

function renderUpDownTable() {
    if (!cachedUpDownData) return;

    const tbody = document.getElementById('upDownTbody');
    const noResults = document.getElementById('upDownNoResults');
    const searchVal = (document.getElementById('upDownSearch').value || '').trim().toLowerCase();

    const channels = cachedUpDownData.channels || [];
    const cachedGapByChannel = new Map();
    if (cachedHealthPlaybackData?.unit_ip === activeUnitIp) {
        const cameraLists = [
            cachedHealthPlaybackData.gaps_list || [],
            cachedHealthPlaybackData.continuous_list || [],
            cachedHealthPlaybackData.stopped_list || [],
            cachedHealthPlaybackData.time_issue_list || []
        ];
        cameraLists.forEach(cameraList => {
            cameraList.forEach(camera => {
                const channelId = Number(camera.channel_id);
                if (Number.isFinite(channelId) && !cachedGapByChannel.has(channelId)) {
                    cachedGapByChannel.set(channelId, camera);
                }
            });
        });
    }

    const filtered = channels.filter(item => {
        if (activeUpDownFilter === 'ONLINE' && item.status !== 'ONLINE') return false;
        if (activeUpDownFilter === 'OFFLINE' && item.status !== 'OFFLINE') return false;

        if (searchVal) {
            const mName = (item.name || '').toLowerCase().includes(searchVal);
            const mCh = (item.channel || '').toLowerCase().includes(searchVal);
            const mIp = (item.ip || '').toLowerCase().includes(searchVal);
            const mDiag = (item.diagnostic || '').toLowerCase().includes(searchVal);
            return mName || mCh || mIp || mDiag;
        }
        return true;
    });

    if (filtered.length === 0) {
        tbody.replaceChildren();
        noResults.classList.remove('hidden');
        return;
    } else {
        noResults.classList.add('hidden');
    }

    const rows = document.createDocumentFragment();
    filtered.forEach(item => {
        const row = document.createElement('tr');
        const isOnline = item.status === 'ONLINE';

        if (!isOnline) {
            row.classList.add('row-stopped');
        }

        const streamBadge = isOnline 
            ? `<span class="badge badge-green">UP (Online)</span>` 
            : `<span class="badge badge-red">DOWN (Offline)</span>`;

        const ipBadge = item.ip && item.ip !== 'N/A'
            ? `<code style="background:#eff6ff; color:#0284c7; padding:2px 8px; border-radius:6px; border:1px solid #bfdbfe; font-size:12px;">${item.ip}</code>`
            : `<span style="color:#94a3b8">N/A</span>`;

        row.innerHTML = `
            <td><strong>${item.channel}</strong></td>
            <td><strong>${item.name}</strong></td>
            <td>${ipBadge}</td>
            <td>${streamBadge}</td>
            <td style="color:${isOnline ? '#475569' : '#dc2626'}">${item.diagnostic || 'Active Stream'}</td>
        `;

        const gapCell = document.createElement('td');
        gapCell.style.textAlign = 'center';
        gapCell.id = `gapCell-${item.channel_id}`;

        const cachedGapCam = cachedGapByChannel.get(Number(item.channel_id)) || null;

        if (cachedGapCam) {
            const hasGaps = Number(cachedGapCam.gaps_count) > 0;
            const isStopped = cachedGapCam.recording_state === 'STOPPED';
            const isUnverified = cachedGapCam.recording_state === 'TIME_UNCERTAIN';
            const badgeClass = isUnverified ? 'badge-amber' : isStopped ? 'badge-red' : (hasGaps ? 'badge-amber' : 'badge-green');
            const badgeText = isUnverified
                ? 'Unverified'
                : isStopped
                    ? 'Stopped'
                    : hasGaps
                        ? `${cachedGapCam.gaps_count} Gap(s)`
                        : 'No Gaps';
            gapCell.innerHTML = `<span class="badge ${badgeClass}" style="font-size:11px;">${badgeText}</span>`;
        } else {
            gapCell.innerHTML = cachedHealthPlaybackData &&
                cachedHealthPlaybackData.unit_ip === activeUnitIp
                ? '<span class="muted-value">Not returned</span>'
                : '<span class="muted-value">Run Playback Audit</span>';
        }

        row.appendChild(gapCell);
        rows.appendChild(row);
    });
    tbody.replaceChildren(rows);
}

// =========================================================================
// MODULE 2: Playback & Gap Audit (Recording Continuity)
// =========================================================================
function setAuditDays(days) {
    auditDays = days;
    ['winDays2', 'winDays7', 'winDays30'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.classList.toggle('active', el.id.includes(days.toString()));
    });

}

function submitPlaybackAudit() {
    const input = document.getElementById('playbackIpInput');
    const targetIp = input ? input.value.trim() : '';

    if (!targetIp) {
        showGlobalError('Enter an NVR IP or configured alias in Playback Audit.');
        return;
    }

    runBulkGapAudit(targetIp);
}

function isMotionScheduleCamera(camera) {
    return camera.recording_state === 'MOTION_SCHEDULE';
}

function getPlaybackCameraItems(data) {
    const categories = [
        ['time_issue_list', 'UNVERIFIED', 5],
        ['stopped_list', 'STOPPED', 4],
        ['gaps_list', 'GAPS', 2],
        ['continuous_list', 'CONTINUOUS', 1],
    ];
    const byChannel = new Map();

    categories.forEach(([listName, fallbackCategory, fallbackPriority]) => {
        (data[listName] || []).forEach(camera => {
            const category = camera.recording_state === 'TIME_UNCERTAIN' ||
                listName === 'time_issue_list'
                ? 'UNVERIFIED'
                : camera.online_status === 'OFFLINE' ||
                    camera.recording_state === 'STOPPED'
                    ? 'STOPPED'
                    : isMotionScheduleCamera(camera)
                        ? 'MOTION'
                        : listName === 'stopped_list'
                            ? 'STOPPED'
                            : Number(camera.gaps_count) > 0 || listName === 'gaps_list'
                                ? 'GAPS'
                                : fallbackCategory;
            const priority = {
                UNVERIFIED: 5,
                STOPPED: 4,
                MOTION: 3,
                GAPS: 2,
                CONTINUOUS: 1,
            }[category] || fallbackPriority;
            const channelId = camera.channel_id;
            const previous = byChannel.get(channelId);
            if (channelId != null && (!previous || priority > previous.priority)) {
                byChannel.set(channelId, {
                    item: { ...camera, playbackCategory: category },
                    priority,
                });
            }
        });
    });

    return [...byChannel.values()].map(entry => entry.item);
}

function updatePlaybackResultSummary(data) {
    document.getElementById('pbTotalAudited').innerText = data.scanned_count || 0;
    const audioStatusWarning = document.getElementById('pbAudioStatusWarning');
    if (audioStatusWarning) {
        audioStatusWarning.innerText = data.audio_status_warning || '';
        audioStatusWarning.classList.toggle('hidden', !data.audio_status_warning);
    }
    const auditedCameras = getPlaybackCameraItems(data);
    const timeIssueList = auditedCameras.filter(
        camera => camera.playbackCategory === 'UNVERIFIED'
    );
    const unclassifiedCount = timeIssueList.length;
    const unknownScheduleCount = timeIssueList.filter(
        camera => camera.recording_schedule_mode === 'UNKNOWN'
    ).length;
    const unknownReasons = [];
    if (unknownScheduleCount) unknownReasons.push(`${unknownScheduleCount} schedule unavailable`);
    const uncertainTimestampCount = unclassifiedCount - unknownScheduleCount;
    if (uncertainTimestampCount) unknownReasons.push(`${uncertainTimestampCount} playback time unverified`);
    const gapCameraCount = auditedCameras.filter(
        camera => camera.playbackCategory === 'GAPS'
    ).length;
    document.getElementById('pbUnclassified').innerText = unclassifiedCount
        ? `${unclassifiedCount} camera(s) unverified (${unknownReasons.join('; ')}); excluded from gap/stopped counts`
        : 'All cameras classified';
    document.getElementById('pbGapsFound').innerText = gapCameraCount;
    const noGapCount = auditedCameras.filter(
        camera => camera.playbackCategory === 'CONTINUOUS'
    ).length;
    const stoppedCount = auditedCameras.filter(
        camera => camera.playbackCategory === 'STOPPED'
    ).length;
    const motionCount = auditedCameras.filter(
        camera => camera.playbackCategory === 'MOTION'
    ).length;
    const audioCount = auditedCameras.length;
    document.getElementById('pbContinuous').innerText = noGapCount;
    document.getElementById('pbStopped').innerText = stoppedCount;
    document.getElementById('pbCountAll').innerText = data.scanned_count || 0;
    document.getElementById('pbCountGaps').innerText = gapCameraCount;
    document.getElementById('pbCountContinuous').innerText = noGapCount;
    document.getElementById('pbCountStopped').innerText = stoppedCount;
    document.getElementById('pbCountMotion').innerText = motionCount;
    document.getElementById('pbCountAudio').innerText = audioCount;

    updateHealthGapSummary(data);
    const issueCount = gapCameraCount + stoppedCount;
    const navBadge = document.getElementById('navPlaybackBadge');
    if (navBadge) {
        if (issueCount > 0) {
            navBadge.innerText = issueCount;
            navBadge.style.display = 'inline-block';
        } else {
            navBadge.style.display = 'none';
        }
    }
}

function updateHealthGapSummary(data) {
    if (Number(data.audit_days) !== 2) return;
    cachedHealthPlaybackData = data;

    const gapCount = (data.gaps_list || []).length;
    const stoppedCount = (data.stopped_list || []).length;
    const unverifiedCount = (data.time_issue_list || []).length;
    const gapValue = document.getElementById('healthGapsFound');
    const gapSub = document.getElementById('healthGapsFoundSub');

    if (gapValue) {
        gapValue.innerText = gapCount
            ? `${gapCount} gap cam${gapCount === 1 ? '' : 's'}`
            : '0 gaps';
        gapValue.classList.toggle('green-text', gapCount === 0 && stoppedCount === 0);
        gapValue.classList.toggle('amber-text', gapCount > 0 || stoppedCount > 0);
    }
    if (gapSub) {
        const statusParts = [
            `${data.scanned_count || 0} checked`,
            `${stoppedCount} stopped`,
        ];
        if (unverifiedCount) statusParts.push(`${unverifiedCount} unverified`);
        gapSub.innerText = `48h · ${statusParts.join(' · ')} · ${formatProjectDateTime(data.audited_at)}`;
    }

    if (activeUnitIp === data.unit_ip) renderUpDownTable();
}

function formatUnitDisplayName(name) {
    return String(name || 'NVR Unit').replace(/^unit-h$/i, 'Unit-H');
}

function formatProjectDateTime(value) {
    const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
        'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    if (value instanceof Date && !Number.isNaN(value.getTime())) {
        const hour = value.getHours();
        return `${String(value.getDate()).padStart(2, '0')}-${months[value.getMonth()]}-${value.getFullYear()} ` +
            `${String(hour % 12 || 12).padStart(2, '0')}:${String(value.getMinutes()).padStart(2, '0')}:` +
            `${String(value.getSeconds()).padStart(2, '0')} ${hour >= 12 ? 'PM' : 'AM'}`;
    }

    return String(value || 'Time unavailable')
        .replace(/\b(\d{4})-(\d{2})-(\d{2})\b/g, (_, year, month, day) => {
            const monthName = months[Number(month) - 1];
            return monthName ? `${day}-${monthName}-${year}` : `${year}-${month}-${day}`;
        })
        .replace(/\b(\d{1,2})\s+([A-Za-z]{3})\s+(\d{4})\b/g, (_, day, month, year) =>
            `${day.padStart(2, '0')}-${month[0].toUpperCase()}${month.slice(1).toLowerCase()}-${year}`
        )
        .replace(/\b(\d{1,2})-([A-Za-z]{3})-(\d{4})\b/g, (_, day, month, year) =>
            `${day.padStart(2, '0')}-${month[0].toUpperCase()}${month.slice(1).toLowerCase()}-${year}`
        )
        .replace(/\bT(?=\d{2}:\d{2})/g, ' ');
}

function formatRecordingAction(event) {
    const channel = event.channel || `CH-${event.channel_id}`;
    const cameraName = event.camera_name || `Camera ${event.channel_id}`;
    const action = event.event_type === 'RECORDING_STOPPED'
        ? 'stopped recording'
        : 'started recording again';
    const ongoing = event.event_type === 'RECORDING_STOPPED' ? ' (ongoing)' : '';
    return `${channel} ${cameraName} ${action} at ${formatProjectDateTime(event.event_time)}${ongoing}.`;
}

function formatRecordingHistoryAction(event) {
    const channel = event.channel || `CH-${event.channel_id}`;
    const cameraName = event.camera_name || `Camera ${event.channel_id}`;
    if (event.event_type === 'MOTION') {
        return `${channel} ${cameraName} is set to Motion recording.`;
    }
    if (event.previous_stop_time) {
        return `${channel} ${cameraName} stopped at ` +
            `${formatProjectDateTime(event.previous_stop_time)} and started recording again at ` +
            `${formatProjectDateTime(event.event_time)}.`;
    }
    return formatRecordingAction(event);
}

function formatRecordingNotification(event) {
    return `In ${formatUnitDisplayName(event.unit_name)} (${event.unit_ip}), ` +
        formatRecordingAction(event);
}

function handleRecordingEvents(events) {
    const newEvents = events
        .filter(event =>
            event.should_notify &&
            ['RECORDING_STOPPED', 'RECORDING_RESUMED'].includes(event.event_type)
        )
        .sort((left, right) => Number(right.id) - Number(left.id));

    const banner = document.getElementById('recordingEventAlertBanner');
    if (!newEvents.length) {
        if (banner) banner.classList.add('hidden');
        return;
    }

    const title = document.getElementById('recordingEventAlertTitle');
    const count = document.getElementById('recordingEventAlertCount');
    const container = document.getElementById('recordingEventAlertItems');

    const hasStopped = newEvents.some(event => event.event_type === 'RECORDING_STOPPED');
    const hasResumed = newEvents.some(event => event.event_type === 'RECORDING_RESUMED');
    const alertTitle = hasStopped && hasResumed
        ? 'RECORDING CHANGES'
        : hasStopped
            ? 'RECORDING STOPPED'
            : 'RECORDING RESUMED';
    banner.classList.remove('red', 'green');
    banner.classList.add(hasStopped ? 'red' : 'green');
    title.innerText = `${alertTitle}:`;
    count.innerText = `${newEvents.length} latest change${newEvents.length === 1 ? '' : 's'}`;
    container.innerHTML = '';

    newEvents.slice(0, 10).forEach(event => {
        const row = document.createElement('div');
        row.className = 'stopped-chip';
        row.textContent = formatRecordingNotification(event);
        container.appendChild(row);
    });

    banner.classList.remove('hidden');
    const firstEvents = newEvents.slice(0, 5).map(formatRecordingNotification);
    const additionalCount = newEvents.length - firstEvents.length;
    sendDesktopAlert(
        `CCTV ${alertTitle.charAt(0)}${alertTitle.slice(1).toLowerCase()}`,
        `${firstEvents.join('; ')}${additionalCount > 0 ? `; +${additionalCount} more` : ''}`
    );
    triggerChime(!hasStopped);
    if (activeMainTab === 'history') loadRecordingHistory();
}

function dismissRecordingEventBanner() {
    const banner = document.getElementById('recordingEventAlertBanner');
    if (banner) banner.classList.add('hidden');
}

async function loadRecordingHistory() {
    const status = document.getElementById('historyMonitoringStatus');
    const historyList = document.getElementById('recordingHistoryList');
    const unitFilter = document.getElementById('historyUnitFilter');
    const summary = document.getElementById('historyCountsSummary');
    if (!historyList || !unitFilter || !summary) return;

    if (status) status.innerText =
        'History is saved locally. Playback checks run only when you request an audit.';

    try {
        const [unitsResponse, historyResponse] = await Promise.all([
            fetch('/api/units'),
            fetch('/api/recording-history?latest=1&limit=500'),
        ]);
        const [unitsData, data] = await Promise.all([
            unitsResponse.json(),
            historyResponse.json(),
        ]);
        if (!unitsResponse.ok || unitsData.error) {
            throw new Error(unitsData.error || 'Failed to load NVR units.');
        }
        if (!historyResponse.ok || data.error) {
            throw new Error(data.error || 'Failed to load recording history.');
        }

        const events = data.events || [];
        const latestByCamera = new Map();
        const latestStopByCamera = new Map();
        events.forEach(event => {
            const key = `${event.unit_ip}:${event.channel_id}`;
            if (event.event_type === 'RECORDING_STOPPED') {
                const previousStop = latestStopByCamera.get(key);
                if (!previousStop || Number(event.id) > Number(previousStop.id)) {
                    latestStopByCamera.set(key, event);
                }
            }
            const previous = latestByCamera.get(key);
            if (!previous || Number(event.id) > Number(previous.id)) {
                latestByCamera.set(key, event);
            }
        });
        const cameraStatuses = [...latestByCamera.values()]
            .filter(event => event.event_type === 'RECORDING_RESUMED')
            .map(event => {
                const key = `${event.unit_ip}:${event.channel_id}`;
                const previousStop = latestStopByCamera.get(key);
                return {
                    ...event,
                    previous_stop_time: event.previous_stop_time ||
                        (previousStop && Number(previousStop.id) <= Number(event.id)
                            ? previousStop.event_time
                            : ''),
                };
            })
            .sort((left, right) => Number(right.id) - Number(left.id));
        const previousSelection = unitFilter.value;
        const unitsByIp = new Map(
            (unitsData.units || []).map(unit => [
                unit.full_ip,
                { ip: unit.full_ip, name: unit.name || 'NVR Unit' },
            ])
        );
        events.forEach(event => {
            if (event.unit_ip && !unitsByIp.has(event.unit_ip)) {
                unitsByIp.set(event.unit_ip, {
                    ip: event.unit_ip,
                    name: event.unit_name || 'NVR Unit',
                });
            }
        });
        const units = [...unitsByIp.values()];

        unitFilter.innerHTML = '<option value="">All NVRs</option>';
        units.forEach(unit => {
            const option = document.createElement('option');
            option.value = unit.ip;
            option.textContent = `${formatUnitDisplayName(unit.name)} (${unit.ip})`;
            unitFilter.appendChild(option);
        });
        unitFilter.value = unitsByIp.has(previousSelection) ? previousSelection : '';

        const selectedUnitIp = unitFilter.value;
        const visibleEvents = selectedUnitIp
            ? cameraStatuses.filter(event => event.unit_ip === selectedUnitIp)
            : cameraStatuses;
        const recoveredCount = visibleEvents.filter(
            event => event.event_type === 'RECORDING_RESUMED' && event.previous_stop_time
        ).length;
        summary.innerText = `${visibleEvents.length} working cameras` +
            `${recoveredCount ? ` | ${recoveredCount} recovered` : ''}`;

        historyList.innerHTML = '';
        const visibleUnits = selectedUnitIp
            ? units.filter(unit => unit.ip === selectedUnitIp)
            : units;
        visibleUnits.forEach(unit => {
            const unitEvents = visibleEvents.filter(event => event.unit_ip === unit.ip);
            const section = document.createElement('section');
            section.className = 'history-unit-group';

            const header = document.createElement('div');
            header.className = 'history-unit-heading';
            const title = document.createElement('strong');
            title.innerText = `${formatUnitDisplayName(unit.name)} (${unit.ip})`;
            const count = document.createElement('span');
            count.innerText = `${unitEvents.length} working`;
            header.append(title, count);
            section.appendChild(header);

            const list = document.createElement('ul');
            list.className = 'history-event-list';
            if (!unitEvents.length) {
                const emptyItem = document.createElement('li');
                emptyItem.className = 'history-event-empty';
                emptyItem.innerText = 'No camera updates recorded.';
                list.appendChild(emptyItem);
            } else {
                unitEvents.forEach(event => {
                    const item = document.createElement('li');
                    item.className = 'history-event-item history-event-resumed';
                    const statusBadge = document.createElement('span');
                    statusBadge.className = 'history-event-status history-event-status-working';
                    statusBadge.innerText = '✓ WORKING';
                    const message = document.createElement('span');
                    message.className = 'history-event-message';
                    message.innerText = formatRecordingHistoryAction(event);
                    item.append(statusBadge, message);
                    list.appendChild(item);
                });
            }
            section.appendChild(list);
            historyList.appendChild(section);
        });

        if (status && visibleEvents.length) {
            status.innerText += ` Showing the latest status for each camera${selectedUnitIp ? ` on ${selectedUnitIp}` : ''}.`;
        }
    } catch (error) {
        if (status) status.innerText = `Could not load recording history: ${error.message}`;
        showGlobalError(error.message);
    }
}

async function runBulkGapAudit(targetIp) {
    const days = auditDays;
    const minGap = auditMinGap;
    if (playbackAuditInProgress) return false;
    playbackAuditInProgress = true;

    const loader = document.getElementById('globalLoader');
    const loaderMsg = document.getElementById('loaderMessage');
    const errorAlert = document.getElementById('globalErrorAlert');
    const auditBtn = document.getElementById('btnRunAudit');
    const resultsArea = document.getElementById('playbackResultsArea');

    if (errorAlert) errorAlert.classList.add('hidden');
    cachedPlaybackData = null;
    if (resultsArea) resultsArea.classList.add('hidden');
    if (auditBtn) auditBtn.disabled = true;
    loaderMsg.innerText = `Checking recording history for ${targetIp} (last ${days} days)... Read-only audit.`;
    loader.classList.remove('hidden');

    try {
        const resp = await fetch(
            `/api/recording-monitor?ip=${encodeURIComponent(targetIp)}&days=${days}&min_gap=${minGap}`,
            { method: 'POST' }
        );
        const data = await resp.json();

        if (!resp.ok || data.error) {
            throw new Error(data.error || "Failed to audit playback gaps");
        }

        const unitIp = data.unit_ip || targetIp;
        handleRecordingEvents(data.recording_events || []);

        const unitChip = document.getElementById('activeUnitChip');
        if (unitChip) {
            unitChip.innerText = `NVR: ${data.unit_name || 'Unit'} (${data.unit_ip})`;
            unitChip.style.display = 'inline-block';
        }

        cachedPlaybackData = data;
        activePlaybackUnitIp = unitIp;
        updatePlaybackResultSummary(data);

        if (resultsArea) resultsArea.classList.remove('hidden');
        setPlaybackFilter('ALL');
        requestAnimationFrame(() => {
            resultsArea?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        });
        return true;
    } catch (err) {
        if (activeMainTab === 'playback') showGlobalError(err.message);
        console.error("Bulk gap audit error:", err);
        return false;
    } finally {
        playbackAuditInProgress = false;
        loader.classList.add('hidden');
        if (auditBtn) auditBtn.disabled = false;
    }
}

function setMinGapThreshold(seconds) {
    auditMinGap = Number(seconds) || 300;
    ['mg300', 'mg600', 'mg900', 'mg120'].forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.remove('active');
    });
    const activeId = seconds === 300 ? 'mg300' : seconds === 600 ? 'mg600' : seconds === 900 ? 'mg900' : 'mg120';
    const activeBtn = document.getElementById(activeId);
    if (activeBtn) activeBtn.classList.add('active');

    // Also sync modalGapThreshold
    modalGapThreshold = auditMinGap;
    syncModalFilterPills(modalGapThreshold);

}

function filterModalGaps(minSeconds) {
    modalGapThreshold = Number(minSeconds) || 0;
    syncModalFilterPills(modalGapThreshold);

    if (lastModalPlaybackData) {
        renderModalContent(lastModalPlaybackData);
    }
}

function syncModalFilterPills(seconds) {
    ['mPill5m', 'mPill10m', 'mPillAll'].forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.remove('active-pill');
    });
    const pillId = seconds >= 600 ? 'mPill10m' : seconds >= 300 ? 'mPill5m' : 'mPillAll';
    const activePill = document.getElementById(pillId);
    if (activePill) activePill.classList.add('active-pill');
}

function setPlaybackFilter(filter) {
    activePlaybackFilter = filter;
    const tableHeading = document.getElementById('pbTableHeading');
    const tableSubheading = document.getElementById('pbTableSubheading');
    const filterDescriptions = {
        ALL: ['All Cameras', 'All audited cameras, including any whose recording times could not be verified'],
        GAPS: ['Gap Cam List', 'Every reported gap in the selected audit window is listed below'],
        STOPPED: ['Stopped / Inactive Cameras', 'Cameras with no recent footage or reported offline status'],
        MOTION: ['Motion Cameras', 'Cameras configured for motion-triggered recording; idle time is not a continuous-recording gap'],
        CONTINUOUS: ['No-Gap Cameras', 'No missing footage was found during scheduled continuous-recording periods'],
        AUDIO: ['Audio / Mic', 'Camera audio/microphone status: Yes or No'],
    };
    const [heading, subheading] = filterDescriptions[filter] || filterDescriptions.ALL;
    if (tableHeading) tableHeading.innerText = heading;
    if (tableSubheading) tableSubheading.innerText = subheading;

    ['pbFilterAll', 'pbFilterGaps', 'pbFilterContinuous', 'pbFilterStopped', 'pbFilterMotion', 'pbFilterAudio'].forEach(id => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.remove('active');
    });

    if (filter === 'ALL') {
        const b = document.getElementById('pbFilterAll');
        if (b) b.classList.add('active');
    } else if (filter === 'GAPS') {
        const b = document.getElementById('pbFilterGaps');
        if (b) b.classList.add('active');
    } else if (filter === 'CONTINUOUS') {
        const b = document.getElementById('pbFilterContinuous');
        if (b) b.classList.add('active');
    } else if (filter === 'STOPPED') {
        const b = document.getElementById('pbFilterStopped');
        if (b) b.classList.add('active');
    } else if (filter === 'MOTION') {
        const b = document.getElementById('pbFilterMotion');
        if (b) b.classList.add('active');
    } else if (filter === 'AUDIO') {
        const b = document.getElementById('pbFilterAudio');
        if (b) b.classList.add('active');
    }

    renderPlaybackTable();
}

function onPlaybackSearch() {
    renderPlaybackTable();
}

function renderPlaybackTable() {
    if (!cachedPlaybackData) return;

    const tbody = document.getElementById('playbackTbody');
    const noResults = document.getElementById('playbackNoResults');
    const tableCard = document.getElementById('pbTableCard');
    const searchVal = (document.getElementById('playbackSearch').value || '').trim().toLowerCase();

    if (tableCard) {
        tableCard.classList.toggle('gap-camera-list-only', activePlaybackFilter === 'GAPS');
    }

    const allItems = getPlaybackCameraItems(cachedPlaybackData);

    allItems.sort((a, b) => (a.channel_id || 0) - (b.channel_id || 0));

    const filtered = allItems.filter(item => {
        const category = item.playbackCategory;
        if (activePlaybackFilter === 'GAPS' && category !== 'GAPS') return false;
        if (activePlaybackFilter === 'CONTINUOUS' && category !== 'CONTINUOUS') return false;
        if (activePlaybackFilter === 'STOPPED' && category !== 'STOPPED') return false;
        if (activePlaybackFilter === 'MOTION' && category !== 'MOTION') return false;
        const isMotionSchedule = category === 'MOTION';
        if (searchVal) {
            const mName = (item.name || '').toLowerCase().includes(searchVal);
            const mCh = (item.channel || '').toLowerCase().includes(searchVal);
            const mIp = (item.ip || '').toLowerCase().includes(searchVal);
            const mReason = (item.reason || '').toLowerCase().includes(searchVal);
            const mTimeWarning = (item.time_warning || '').toLowerCase().includes(searchVal);
            const mMotion = isMotionSchedule && 'motion'.includes(searchVal);
            const mAudio = (item.audio_status === 'ENABLED' ? 'yes' : 'no')
                .includes(searchVal);
            return mName || mCh || mIp || mReason || mTimeWarning || mMotion || mAudio;
        }
        return true;
    });

    if (filtered.length === 0) {
        tbody.replaceChildren();
        noResults.classList.remove('hidden');
        const noResultsText = document.getElementById('playbackNoResultsText');
        if (noResultsText) {
            noResultsText.innerText = allItems.length
                ? 'No cameras match the current filter.'
                : 'No camera results were returned for this audit.';
        }
        return;
    } else {
        noResults.classList.add('hidden');
    }

    const rows = document.createDocumentFragment();
    filtered.forEach(item => {
        const row = document.createElement('tr');
        const isStopped = item.playbackCategory === 'STOPPED';
        const hasTimeIssue = item.playbackCategory === 'UNVERIFIED';
        const isMotionSchedule = item.playbackCategory === 'MOTION';
        const isScheduledOff = item.recording_state === 'SCHEDULED_OFF';
        const hasGaps = item.gaps_count > 0;

        if (isStopped) {
            row.classList.add('row-stopped');
        }

        const channelCell = document.createElement('td');
        const channelLabel = document.createElement('strong');
        channelLabel.innerText = item.channel || `CH-${item.channel_id}`;
        channelCell.appendChild(channelLabel);

        const nameCell = document.createElement('td');
        const cameraName = document.createElement('strong');
        cameraName.innerText = item.name || `Camera ${item.channel_id}`;
        nameCell.appendChild(cameraName);

        const ipCell = document.createElement('td');
        const ipValue = document.createElement(item.ip && item.ip !== 'N/A' ? 'code' : 'span');
        ipValue.className = item.ip && item.ip !== 'N/A' ? 'ip-value' : 'muted-value';
        ipValue.innerText = item.ip || 'N/A';
        ipCell.appendChild(ipValue);

        const audioCell = document.createElement('td');
        const audioStatus = item.audio_status || 'UNKNOWN';
        const hasAudio = audioStatus === 'ENABLED';
        const audioBadge = document.createElement('span');
        audioBadge.className = `badge ${hasAudio ? 'badge-green' : 'badge-red'}`;
        audioBadge.innerText = hasAudio ? 'Yes' : 'No';
        audioCell.appendChild(audioBadge);

        const footageCell = document.createElement('td');
        const totalHours = Number(item.total_hours);
        const segmentCount = Number(item.segments_count);
        if (hasTimeIssue) {
            footageCell.innerText = 'Unverified';
            footageCell.classList.add('muted-value');
        } else if (Number.isFinite(totalHours) && totalHours > 0) {
            const duration = document.createElement('strong');
            duration.innerText = `${totalHours.toLocaleString(undefined, { maximumFractionDigits: 1 })} hrs`;
            footageCell.appendChild(duration);
            if (Number.isFinite(segmentCount) && segmentCount > 0) {
                const segments = document.createElement('span');
                segments.className = 'range-times';
                segments.innerText = `${segmentCount.toLocaleString()} recorded segment${segmentCount === 1 ? '' : 's'}`;
                footageCell.appendChild(segments);
            }
        } else {
            footageCell.innerText = 'No footage found';
            footageCell.classList.add('no-footage');
        }

        const rangeCell = document.createElement('td');
        const range = item.retention_range && item.retention_range !== 'No Recorded Footage Found'
            ? item.retention_range
            : item.retention_earliest && item.retention_earliest !== 'No Footage'
                ? `${item.retention_earliest} to ${item.retention_latest}`
                : '';
        if (range) {
            const rangeDate = document.createElement('strong');
            rangeDate.innerText = formatProjectDateTime(range);
            rangeCell.appendChild(rangeDate);
            if (item.retention_earliest && item.retention_latest &&
                item.retention_earliest !== 'No Footage') {
                const rangeTimes = document.createElement('span');
                rangeTimes.className = 'range-times';
                rangeTimes.innerText = `${formatProjectDateTime(item.retention_earliest)} → ${formatProjectDateTime(item.retention_latest)}`;
                rangeCell.appendChild(rangeTimes);
            }
        } else {
            rangeCell.innerText = hasTimeIssue ? 'Unverified' : 'No Recorded Footage Found';
        }
        rangeCell.classList.toggle('no-footage', !range);

        const statusCell = document.createElement('td');
        const stateBadge = document.createElement('span');
        stateBadge.className = `badge ${hasTimeIssue ? 'badge-amber' : isStopped ? 'badge-red' : isMotionSchedule ? 'badge-blue' : hasGaps ? 'badge-amber' : 'badge-green'}`;
        stateBadge.innerText = hasTimeIssue
            ? item.recording_schedule_mode === 'UNKNOWN'
                ? 'Recording schedule unavailable'
                : 'Recording time unverified'
            : isStopped
            ? (hasGaps ? `Stopped (${item.gaps_count} Gap${item.gaps_count === 1 ? '' : 's'})` : 'Stopped / Inactive')
            : isMotionSchedule
                ? 'MOTION'
                : isScheduledOff
                    ? 'No recording scheduled in this window'
                    : hasGaps ? `${item.gaps_count} Gap${item.gaps_count === 1 ? '' : 's'} Detected` : 'No Gaps Detected';
        statusCell.appendChild(stateBadge);

        if (hasGaps) {
            const gapHint = document.createElement('span');
            gapHint.className = 'playback-status-detail';
            gapHint.innerText = 'Open View Details for individual gap times.';
            statusCell.appendChild(gapHint);
        } else if (hasTimeIssue) {
            const timeWarning = document.createElement('span');
            timeWarning.className = 'playback-status-detail';
            timeWarning.innerText = item.time_warning ||
                'This camera stays in All Cameras only; gaps cannot be classified until its recording schedule or timestamps can be verified.';
            statusCell.appendChild(timeWarning);
        } else if (isMotionSchedule) {
            const scheduleNote = document.createElement('span');
            scheduleNote.className = 'playback-status-detail';
            scheduleNote.innerText = 'Idle time between motion events is not counted as a recording gap.';
            statusCell.appendChild(scheduleNote);
        } else if (isStopped && !hasGaps) {
            const stoppedReason = document.createElement('span');
            stoppedReason.className = 'playback-status-detail';
            const outageDetails = item.current_outage
                ? ` · No new footage since ${formatProjectDateTime(item.current_outage.start)} (${item.current_outage.duration_str})`
                : '';
            stoppedReason.innerText = `${item.reason || 'Recording has stopped'}${outageDetails}`;
            statusCell.appendChild(stoppedReason);
        }

        const actionCell = document.createElement('td');
        actionCell.className = 'table-action-cell';
        const timelineButton = document.createElement('button');
        timelineButton.className = 'btn-action-small';
        timelineButton.type = 'button';
        timelineButton.innerText = 'View Details';
        timelineButton.addEventListener('click', () => {
            openChannelTimelineModal(item.channel_id, item.name || `Camera ${item.channel_id}`, item.ip || '');
        });
        actionCell.appendChild(timelineButton);

        row.append(channelCell, nameCell, ipCell, audioCell, footageCell, rangeCell, statusCell, actionCell);
        rows.appendChild(row);
    });
    tbody.replaceChildren(rows);
}

// =========================================================================
// Modal: Visual Timeline & Gap Detail Breakdown
// =========================================================================
async function openChannelTimelineModal(channelId, name, ip) {
    const modal = document.getElementById('timelineModal');
    const loading = document.getElementById('modalLoading');
    const dataContainer = document.getElementById('modalData');

    document.getElementById('modalTitle').innerText = `${name} - Recording History & Gaps`;
    document.getElementById('modalSubtitle').innerText = `${activePlaybackUnitIp} | Channel ${channelId} | IP: ${ip || 'N/A'}`;

    modal.classList.remove('hidden');
    loading.classList.remove('hidden');
    dataContainer.classList.add('hidden');

    try {
        const cachedCamera = [
            ...(cachedPlaybackData?.gaps_list || []),
            ...(cachedPlaybackData?.continuous_list || []),
            ...(cachedPlaybackData?.stopped_list || []),
            ...(cachedPlaybackData?.time_issue_list || [])
        ].find(camera => Number(camera.channel_id) === Number(channelId));

        if (cachedCamera && cachedPlaybackData.unit_ip === activePlaybackUnitIp) {
            const hasTimestampsUnverified = cachedCamera.recording_state === 'TIME_UNCERTAIN';
            const hasFootage = Number(cachedCamera.segments_count) > 0;
            const hasGaps = Number(cachedCamera.gaps_count) > 0;
            const isRecordingNow = cachedCamera.is_recording_now === true;
            const recordingStatus = hasTimestampsUnverified
                ? 'TIME_UNCERTAIN'
                : cachedCamera.recording_state === 'MOTION_SCHEDULE'
                    ? 'MOTION_SCHEDULE'
                    : cachedCamera.recording_state === 'SCHEDULED_OFF'
                        ? 'SCHEDULED_OFF'
                : isRecordingNow
                    ? hasGaps ? 'GAPS_DETECTED' : 'CONTINUOUS'
                    : hasFootage ? 'RECORDING_STOPPED' : 'NO_RECORDING';
            const latest = cachedCamera.retention_latest !== 'No Footage'
                ? cachedCamera.retention_latest
                : null;
            const cachedDetails = {
                ...cachedCamera,
                unit_name: cachedPlaybackData.unit_name,
                recording_status: recordingStatus,
                status_label: hasTimestampsUnverified
                    ? cachedCamera.recording_schedule_mode === 'UNKNOWN'
                        ? 'Recording schedule unavailable'
                        : 'Playback timestamps need verification'
                    : recordingStatus === 'MOTION_SCHEDULE'
                        ? 'Motion-triggered recording schedule'
                        : recordingStatus === 'SCHEDULED_OFF'
                            ? 'No recording scheduled during this window'
                    : recordingStatus === 'CONTINUOUS'
                        ? 'No gaps during scheduled continuous recording'
                        : recordingStatus === 'GAPS_DETECTED'
                            ? `Recording Active with ${cachedCamera.gaps_count} scheduled gap(s)`
                            : cachedCamera.reason || (latest
                                ? `Recording Stopped (Last recorded: ${latest})`
                                : 'No Recording Found'),
                status_color: hasTimestampsUnverified
                    ? 'amber'
                    : recordingStatus === 'CONTINUOUS'
                        ? 'green'
                        : recordingStatus === 'GAPS_DETECTED'
                            ? 'amber'
                            : 'red',
                is_recording_now: isRecordingNow,
                earliest: cachedCamera.retention_earliest !== 'No Footage'
                    ? cachedCamera.retention_earliest
                    : null,
                latest,
                total_hours: cachedCamera.total_hours || 0,
                segments_count: cachedCamera.segments_count || 0,
                gaps_count: cachedCamera.gaps_count || 0,
                timeline_blocks: cachedCamera.timeline_blocks || [],
                time_warning: cachedCamera.time_warning || null,
                message: cachedCamera.reason || 'No footage was found in the selected audit window.'
            };
            lastModalPlaybackData = cachedDetails;
            renderModalContent(cachedDetails);
            loading.classList.add('hidden');
            dataContainer.classList.remove('hidden');
            return;
        }

        const resp = await fetch(`/api/playback-status?ip=${encodeURIComponent(activePlaybackUnitIp)}&channel=${channelId}&days=${auditDays}&min_gap=${auditMinGap}`);
        const data = await resp.json();

        if (!resp.ok || data.error) {
            throw new Error(data.error || "Failed to retrieve channel recording data");
        }

        lastModalPlaybackData = data;
        renderModalContent(data);

        loading.classList.add('hidden');
        dataContainer.classList.remove('hidden');

    } catch (err) {
        loading.classList.add('hidden');
        alert("Playback Analysis Error: " + err.message);
        closeTimelineModal();
    }
}

function renderModalContent(data) {
    const banner = document.getElementById('modalStatusBanner');
    const title = document.getElementById('modalStatusTitle');
    const desc = document.getElementById('modalStatusDesc');
    const gapHistory = document.getElementById('modalDayHistoryContainer');
    const continuousCallout = document.getElementById('modalContinuousCallout');
    const stoppedCallout = document.getElementById('modalStoppedCallout');

    // Filter gaps by minimum gap threshold (default 300s / 5 min)
    const allGaps = data.gaps || [];
    const thresholdSec = Number(modalGapThreshold) || 0;
    const filteredGaps = allGaps.filter(gap => {
        if (thresholdSec <= 0) return true;
        const durSec = Number(gap.duration_sec) || 0;
        return durSec >= thresholdSec;
    });

    banner.className = `alert-box ${data.status_color || 'green'}`;
    if (data.recording_status === 'TIME_UNCERTAIN') {
        title.innerText = data.recording_schedule_mode === 'UNKNOWN'
            ? 'Recording schedule unavailable'
            : 'Playback timestamps need verification';
        desc.innerText = data.time_warning || data.clock_warning ||
            'The NVR schedule or timestamps could not be verified for this camera.';
    } else if (data.recording_status === 'CONTINUOUS') {
        title.innerText = 'No gaps during scheduled continuous recording';
        desc.innerText = 'No missing recording segments were found while continuous recording was scheduled.';
    } else if (data.recording_status === 'MOTION_SCHEDULE') {
        title.innerText = 'Motion-triggered recording schedule';
        desc.innerText = 'Recording is event-triggered; idle time between motion events is not a recording gap.';
    } else if (data.recording_status === 'SCHEDULED_OFF') {
        title.innerText = 'No recording scheduled during this window';
        desc.innerText = 'The NVR schedule does not expect continuous recording in the selected interval.';
    } else if (data.recording_status === 'GAPS_DETECTED') {
        title.innerText = `${filteredGaps.length} Scheduled Recording Gap(s)`;
        desc.innerText = 'These intervals overlap scheduled continuous recording but have no matching recording segment in the NVR search.';
    } else if (data.recording_status === 'RECORDING_STOPPED' ||
        data.recording_status === 'NO_RECORDING') {
        title.innerText = formatProjectDateTime(data.status_label || 'Recording Stopped');
        desc.innerText = data.current_outage
            ? `No new footage since ${formatProjectDateTime(data.current_outage.start)} (${data.current_outage.duration_str} so far). Latest footage: ${formatProjectDateTime(data.latest)}.`
            : data.latest
                ? `Latest recorded footage ended at ${formatProjectDateTime(data.latest)}.`
                : formatProjectDateTime(data.message || 'No footage was found in the selected audit window.');
    } else {
        title.innerText = formatProjectDateTime(data.status_label || 'Playback status');
        desc.innerText = formatProjectDateTime(data.message || 'Review the recording details below.');
    }
    if (data.recording_status === 'TIME_UNCERTAIN') {
        desc.innerText += data.recording_schedule_mode === 'UNKNOWN'
            ? " Gap counts are not shown because the NVR did not provide this camera's schedule."
            : ' Recording times are not shown because they could not be verified against the selected audit window.';
    }

    const timestampsUnverified = data.recording_status === 'TIME_UNCERTAIN';
    const availableRange = timestampsUnverified
        ? 'Not verified'
        : data.earliest && data.latest
            ? `${formatProjectDateTime(data.earliest)} → ${formatProjectDateTime(data.latest)}`
            : formatProjectDateTime(data.retention_range || 'No Recorded Footage Found');
    document.getElementById('modalRetentionRange').innerText = availableRange;
    document.getElementById('modalHours').innerText = timestampsUnverified
        ? 'Not verified'
        : `${data.total_hours || 0} hrs`;
    document.getElementById('modalGapsCount').innerText = timestampsUnverified
        ? 'Not verified'
        : `${filteredGaps.length} scheduled gap(s)`;
    document.getElementById('modalRecordingState').innerText =
        formatProjectDateTime(data.status_label || 'No recording data');

    const track = document.getElementById('modalTimelineTrack');
    track.innerHTML = '';
    if (data.recording_status === 'TIME_UNCERTAIN') {
        const seg = document.createElement('div');
        seg.className = 'timeline-block unknown';
        seg.style.left = '0';
        seg.style.width = '100%';
        track.appendChild(seg);
    } else if (data.timeline_blocks && data.timeline_blocks.length > 0) {
        data.timeline_blocks.forEach(blk => {
            const seg = document.createElement('div');
            seg.className = `timeline-block ${blk.type === 'recorded' ? 'recorded' : 'gap'}`;
            seg.style.left = `${Math.max(0, Math.min(100, blk.start_pct || 0))}%`;
            seg.style.width = `${Math.max(0, Math.min(100, blk.width_pct || 0))}%`;
            track.appendChild(seg);
        });
    }

    gapHistory.innerHTML = '';

    // If an active ongoing outage exists, show it prominently at top of modal
    if (data.current_outage) {
        const out = data.current_outage;
        const outCard = document.createElement('div');
        outCard.className = 'day-history-card';
        outCard.style.border = '2px solid #ef4444';
        outCard.style.backgroundColor = '#fef2f2';
        outCard.innerHTML = `
            <div class="day-history-header" style="border-bottom: 1px solid #fecaca; padding-bottom: 6px; margin-bottom: 8px;">
                <div class="day-date-title" style="color: #b91c1c; font-weight: 700; display:flex; align-items:center; gap:6px;">
                    <span class="pulse-dot"></span> ACTIVE RECORDING OUTAGE
                </div>
                <span class="day-gap-count-pill" style="background:#dc2626; color:#fff;">ONGOING</span>
            </div>
            <div class="day-gap-row" style="background:#ffffff; border-color:#fca5a5;">
                <span class="gap-time-pill" style="color:#b91c1c;">Since: ${escapeHtml(formatProjectDateTime(out.start || 'Recent'))}</span>
                <span class="gap-dur-badge" style="background:#fee2e2; color:#b91c1c;">${out.duration_str || 'Ongoing'}</span>
                <span class="gap-reason-text" style="color:#7f1d1d; font-weight:600;">${escapeHtml(out.reason || 'Recording is currently stopped')}</span>
            </div>
        `;
        gapHistory.appendChild(outCard);
    }

    const gapsByDate = new Map();
    filteredGaps.forEach(gap => {
        const key = gap.date_key || gap.date || 'Unknown date';
        if (!gapsByDate.has(key)) gapsByDate.set(key, []);
        gapsByDate.get(key).push(gap);
    });

    if (filteredGaps.length === 0 && !data.current_outage) {
        const emptyMsg = document.createElement('div');
        emptyMsg.className = 'empty-gaps-state';
        emptyMsg.style.padding = '24px';
        emptyMsg.style.textAlign = 'center';
        emptyMsg.style.background = '#f8fafc';
        emptyMsg.style.borderRadius = '8px';
        emptyMsg.style.border = '1px solid #e2e8f0';
        const minLabel = thresholdSec > 0 ? `&ge; ${Math.round(thresholdSec / 60)} minutes` : '';
        emptyMsg.innerHTML = `
            <div style="font-size: 24px; margin-bottom: 6px;">✅</div>
            <strong style="color: #0f172a; font-size: 14px;">No recording gaps ${minLabel} detected</strong>
            <p style="color: #64748b; font-size: 12px; margin: 6px 0 0 0;">Continuous recording is intact in this audit window. Normal 1-2 min file-chunk boundaries are filtered out.</p>
        `;
        gapHistory.appendChild(emptyMsg);
    } else {
        gapsByDate.forEach((gaps, date) => {
            const card = document.createElement('article');
            card.className = 'day-history-card';
            const header = document.createElement('div');
            header.className = 'day-history-header';
            const heading = document.createElement('div');
            heading.className = 'day-date-title';
            heading.innerText = formatProjectDateTime(gaps[0].date || date);
            const count = document.createElement('span');
            count.className = 'day-gap-count-pill';
            count.innerText = `${gaps.length} scheduled gap${gaps.length === 1 ? '' : 's'}`;
            header.append(heading, count);
            const rows = document.createElement('div');
            rows.className = 'day-gaps-items';

            gaps.forEach(gap => {
                const row = document.createElement('div');
                row.className = 'day-gap-row';
                const time = document.createElement('span');
                time.className = 'gap-time-pill';
                time.innerText = `${formatProjectDateTime(gap.start || 'Unknown')} → ${formatProjectDateTime(gap.end || 'Unknown')}`;
                const duration = document.createElement('span');
                duration.className = 'gap-dur-badge';
                duration.innerText = gap.duration_str || 'Duration unavailable';
                row.append(time, duration);

                if (gap.reason) {
                    const reason = document.createElement('span');
                    reason.className = 'gap-reason-text';
                    reason.innerText = gap.reason;
                    row.appendChild(reason);
                }
                rows.appendChild(row);
            });

            card.append(header, rows);
            gapHistory.appendChild(card);
        });
    }

    const hasGaps = Boolean(data.gaps && data.gaps.length);
    continuousCallout.classList.toggle(
        'hidden',
        data.recording_status !== 'CONTINUOUS' || hasGaps
    );
    if (data.recording_status === 'CONTINUOUS') {
        document.getElementById('modalContinuousDesc').innerText =
            `Recording is active. Available footage: ${formatProjectDateTime(data.earliest || 'unknown')} to ${formatProjectDateTime(data.latest || 'unknown')}.`;
    }

    const isStopped = data.recording_status === 'RECORDING_STOPPED' ||
        data.recording_status === 'NO_RECORDING';
    stoppedCallout.classList.toggle('hidden', !isStopped);
    if (isStopped) {
        const outage = data.current_outage;
        document.getElementById('modalStoppedDesc').innerText = outage
            ? `${outage.reason}: no new footage since ${formatProjectDateTime(outage.start)} (${outage.duration_str} so far). Latest footage: ${formatProjectDateTime(data.latest || 'not found')}.`
            : `${formatProjectDateTime(data.message || data.status_label || 'No recent recording found.')} Latest footage: ${formatProjectDateTime(data.latest || 'not found')}.`;
    }
}

function closeTimelineModal() {
    document.getElementById('timelineModal').classList.add('hidden');
}

// =========================================================================
// Desktop & Sound Notifications (Background Alerts)
// =========================================================================
function updateDesktopNotificationStatus() {
    const indicator = document.getElementById('notifStatusIndicator');
    const statusText = document.getElementById('notifStatusText');
    const permissionButton = document.getElementById('notifPermissionBtn');
    if (!indicator || !statusText || !permissionButton) return;

    if (!('Notification' in window)) {
        statusText.innerText = 'Desktop Alerts: UNSUPPORTED';
        indicator.classList.remove('active');
        permissionButton.classList.add('hidden');
        return;
    }

    if (Notification.permission === 'granted') {
        statusText.innerText = 'Desktop Alerts: ON';
        indicator.classList.add('active');
        permissionButton.classList.add('hidden');
    } else if (Notification.permission === 'denied') {
        statusText.innerText = 'Desktop Alerts: BLOCKED';
        indicator.classList.remove('active');
        permissionButton.innerText = 'Check browser permissions';
        permissionButton.classList.remove('hidden');
    } else {
        statusText.innerText = 'Desktop Alerts: PERMISSION NEEDED';
        indicator.classList.remove('active');
        permissionButton.innerText = 'Allow browser alerts';
        permissionButton.classList.remove('hidden');
    }
}

function requestDesktopNotificationPermission() {
    if (!('Notification' in window)) {
        updateDesktopNotificationStatus();
        return;
    }

    if (Notification.permission === 'denied') {
        alert('Desktop alerts are blocked by the browser. Allow notifications for this site in browser site settings.');
        return;
    }

    if (Notification.permission === 'granted') {
        updateDesktopNotificationStatus();
        return;
    }

    Notification.requestPermission().then(permission => {
        updateDesktopNotificationStatus();
        if (permission === 'granted') {
            sendDesktopAlert(
                'Desktop Alerts: ON',
                'Camera health and overview alerts are checked about every 45 seconds while the dashboard is open. Recording alerts are checked after a manual playback audit.'
            );
            triggerChime(true);
        }
    });
}

function sendDesktopAlert(title, body) {
    if (!('Notification' in window) || Notification.permission !== 'granted') {
        return;
    }

    if (Notification.permission === 'granted') {
        try {
            new Notification(title, {
                body: body,
                icon: 'favicon.ico'
            });
        } catch (error) {
            console.error("Notification trigger error:", error);
        }
    }
}

function triggerChime(isPositive = true) {
    try {
        if (!audioCtx) {
            audioCtx = new (window.AudioContext || window.webkitAudioContext)();
        }
        if (audioCtx.state === 'suspended') {
            audioCtx.resume();
        }
        const now = audioCtx.currentTime;
        if (isPositive) {
            const osc = audioCtx.createOscillator();
            const gain = audioCtx.createGain();
            osc.connect(gain);
            gain.connect(audioCtx.destination);
            osc.frequency.setValueAtTime(880, now);
            gain.gain.setValueAtTime(0.2, now);
            gain.gain.exponentialRampToValueAtTime(0.01, now + 0.3);
            osc.start(now);
            osc.stop(now + 0.3);
        } else {
            // Distinct 2-tone alarm for Camera Offline / Playback Stopped
            [0, 0.2].forEach((offset, idx) => {
                const osc = audioCtx.createOscillator();
                const gain = audioCtx.createGain();
                osc.type = 'sawtooth';
                osc.connect(gain);
                gain.connect(audioCtx.destination);
                osc.frequency.setValueAtTime(idx === 0 ? 440 : 330, now + offset);
                gain.gain.setValueAtTime(0.25, now + offset);
                gain.gain.exponentialRampToValueAtTime(0.01, now + offset + 0.16);
                osc.start(now + offset);
                osc.stop(now + offset + 0.16);
            });
        }
    } catch (e) {
        // AudioContext not allowed before user gesture
    }
}

// Camera health polling is independent of playback audits.
setInterval(() => {
    if (activeUnitIp && cachedUpDownData) {
        scanUpDownHealth(activeUnitIp);
    }
}, 45000);

setInterval(loadNvrOverview, 45000);

// =========================================================================
// Copy Report Functions for Sir / Technicians
// =========================================================================
function copyUpDownReport() {
    if (!cachedUpDownData) return;
    const channels = cachedUpDownData.channels || [];
    const offlineList = channels.filter(c => c.status === 'OFFLINE');

    let report = `📋 CCTV HEALTH INSPECTION REPORT\n`;
    report += `Unit: ${cachedUpDownData.name} (${activeUnitIp})\n`;
    report += `Date & Time: ${formatProjectDateTime(new Date())}\n`;
    report += `Total Cameras: ${channels.length} | Online: ${cachedUpDownData.online} | Offline: ${cachedUpDownData.offline}\n`;
    report += `--------------------------------------------------\n`;

    if (offlineList.length === 0) {
        report += `✅ All cameras are UP and functioning normally!\n`;
    } else {
        report += `🔴 DOWN (OFFLINE) CAMERAS LIST:\n`;
        offlineList.forEach((c, idx) => {
            report += `${idx + 1}. [${c.channel}] ${c.name}\n`;
            report += `   IP: ${c.ip} | State: OFFLINE\n`;
            report += `   Reason: ${c.diagnostic}\n`;
        });
    }
    report += `--------------------------------------------------\n`;
    report += `Generated by CCTV Operations Dashboard (Zero-Lockout Safe)`;

    copyTextToClipboard(report, `Copied Health Report for ${cachedUpDownData.name}!`);
}

function copyPlaybackGapReport() {
    if (!cachedPlaybackData) return;
    const data = cachedPlaybackData;
    const auditedCameras = getPlaybackCameraItems(data);
    const gapsList = auditedCameras.filter(
        camera => camera.playbackCategory === 'GAPS'
    );
    const stoppedList = auditedCameras.filter(
        camera => camera.playbackCategory === 'STOPPED'
    );
    const timeIssueList = auditedCameras.filter(
        camera => camera.playbackCategory === 'UNVERIFIED'
    );
    const motionList = auditedCameras.filter(
        camera => camera.playbackCategory === 'MOTION'
    );
    const noGapCount = auditedCameras.filter(
        camera => camera.playbackCategory === 'CONTINUOUS'
    ).length;

    let report = `📼 PLAYBACK RECORDING & GAP AUDIT REPORT\n`;
    report += `Unit: ${data.unit_name} (${data.unit_ip})\n`;
    report += `Audit Date: ${formatProjectDateTime(new Date())}\n`;
    report += `Inspect Window: Last ${auditDays} Days\n`;
    report += `Total Audited: ${data.scanned_count} | No scheduled gaps: ${noGapCount} | Scheduled gaps: ${data.gaps_found_count} | Stopped: ${data.stopped_count} | Motion: ${motionList.length} | Time unverified: ${timeIssueList.length}\n`;
    report += `Note: Gaps are limited to periods when the NVR schedule requires continuous recording.\n`;
    report += `--------------------------------------------------\n`;

    if (gapsList.length > 0) {
        report += `⚠️ CAMERAS WITH POSSIBLE NVR-REPORTED GAPS:\n`;
        gapsList.forEach((c, idx) => {
            report += `${idx + 1}. [${c.channel}] ${c.name} (${c.ip})\n`;
            report += `   Available Range: ${formatProjectDateTime(c.retention_range || 'N/A')}\n`;
            report += `   Total Hours: ${c.total_hours} hrs | Gaps: ${c.gaps_count}\n`;
            if (c.gaps && c.gaps.length > 0) {
                c.gaps.forEach((g, gIdx) => {
                    report += `   • Interval ${gIdx + 1} [${formatProjectDateTime(g.date)}]: ${formatProjectDateTime(g.start)} to ${formatProjectDateTime(g.end)} (${g.duration_str}; ${formatProjectDateTime(g.reason || 'verify in Playback')})\n`;
                });
            }
        });
        report += `--------------------------------------------------\n`;
    }

    if (stoppedList.length > 0) {
        report += `🔴 STOPPED / NO RECORDING CAMERAS:\n`;
        stoppedList.forEach((c, idx) => {
            report += `• [${c.channel}] ${c.name} (${c.ip}) -> ${c.reason}\n`;
            const alreadyListed = gapsList.some(gapCamera => gapCamera.channel_id === c.channel_id);
            if (!alreadyListed && c.gaps && c.gaps.length > 0) {
                c.gaps.forEach((gap, gapIndex) => {
                    report += `   • Interval ${gapIndex + 1} [${formatProjectDateTime(gap.date)}]: ${formatProjectDateTime(gap.start)} to ${formatProjectDateTime(gap.end)} (${gap.duration_str}; ${formatProjectDateTime(gap.reason || 'verify in Playback')})\n`;
                });
            }
        });
        report += `--------------------------------------------------\n`;
    }

    if (timeIssueList.length > 0) {
        report += `⚠️ CAMERAS WITH UNVERIFIED RECORDING STATUS:\n`;
        timeIssueList.forEach(camera => {
            report += `• [${camera.channel}] ${camera.name} (${camera.ip}) -> ${camera.time_warning || camera.reason || 'Playback timestamps could not be verified'}\n`;
        });
        report += `--------------------------------------------------\n`;
    }

    if (motionList.length > 0) {
        report += `🔵 MOTION CAMERAS:\n`;
        motionList.forEach(camera => {
            report += `• [${camera.channel}] ${camera.name} (${camera.ip})\n`;
        });
        report += `--------------------------------------------------\n`;
    }

    if (gapsList.length === 0 && stoppedList.length === 0 &&
        timeIssueList.length === 0 && motionList.length === 0) {
        report += `No gaps were returned by the NVR search. This does not independently confirm full playback continuity.\n`;
        report += `--------------------------------------------------\n`;
    }

    report += `Generated by CCTV Operations Dashboard`;

    copyTextToClipboard(report, `Copied Gap Audit Report for Sir!`);
}

function copySingleCameraGapReport() {
    if (!lastModalPlaybackData) return;
    const d = lastModalPlaybackData;

    let report = `📼 CAMERA PLAYBACK GAP AUDIT\n`;
    report += `Camera: [${d.channel}] ${document.getElementById('modalTitle').innerText}\n`;
    report += `Unit: ${d.unit_name} (${d.ip})\n`;
    report += `Status: ${formatProjectDateTime(d.status_label)}\n`;
    report += `Earliest Footage: ${formatProjectDateTime(d.earliest)}\n`;
    report += `Latest Footage:   ${formatProjectDateTime(d.latest)}\n`;
    report += `Total Retention:  ${d.total_hours} hrs\n`;
    report += `Scheduled recording gaps: ${d.gaps_count}\n`;
    if (d.current_outage) {
        report += `No New Footage Since: ${formatProjectDateTime(d.current_outage.start)} (${d.current_outage.duration_str} so far)\n`;
    }
    report += `--------------------------------------------------\n`;

    if (d.gaps && d.gaps.length > 0) {
        report += `POSSIBLE NVR-REPORTED INTERVALS (verify in Playback):\n`;
        d.gaps.forEach((g, idx) => {
            report += `• Interval #${idx + 1} [${formatProjectDateTime(g.date)}]: ${formatProjectDateTime(g.start)} to ${formatProjectDateTime(g.end)} (${g.duration_str}; ${formatProjectDateTime(g.reason || 'verify in Playback')})\n`;
        });
    } else {
        report += `✅ No gaps during scheduled continuous recording.\n`;
    }

    copyTextToClipboard(report, `Copied Gap Report for Channel ${d.channel_id}!`);
}

function copyTextToClipboard(text, successToastMsg) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
            showToast(successToastMsg);
        }).catch(() => {
            fallbackCopyText(text, successToastMsg);
        });
    } else {
        fallbackCopyText(text, successToastMsg);
    }
}

function fallbackCopyText(text, successToastMsg) {
    const textArea = document.createElement("textarea");
    textArea.value = text;
    textArea.style.position = "fixed";
    textArea.style.left = "-9999px";
    document.body.appendChild(textArea);
    textArea.focus();
    textArea.select();
    try {
        document.execCommand('copy');
        showToast(successToastMsg);
    } catch (err) {
        showToast("Error copying to clipboard.");
    }
    document.body.removeChild(textArea);
}

function showGlobalError(msg) {
    const errorAlert = document.getElementById('globalErrorAlert');
    const errorMsg = document.getElementById('globalErrorMessage');
    if (errorMsg) errorMsg.innerText = msg;
    if (errorAlert) errorAlert.classList.remove('hidden');
}

function showToast(msg) {
    let toast = document.getElementById('toastNotification');
    if (!toast) return;
    toast.innerText = msg;
    toast.classList.remove('hidden');
    setTimeout(() => {
        toast.classList.add('hidden');
    }, 3500);
}
