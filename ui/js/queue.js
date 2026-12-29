// ui/js/queue.js
import { DataTable } from './DataTable.js'
import { escapeHtml, formatDate, formatBytes, getApiKey, consoleDebug } from './utils.js'
import { showToast, confirmAction } from './ui-helpers.js'

import { openModal, closeModal } from './modal.js'

/**
 * Render action buttons for a torrent row.
 * @param {string} hash - Torrent hash.
 * @param {Object} row - Torrent data row.
 * @returns {string} HTML string of action buttons.
 */
function renderActions(hash, row) {
    // Ignored (unmatched) torrents have no *Arr owner, but the user may
    // still want to delete them manually.
    if (!row.arr_name && !row.ignored) return ''
    const isImported = !!row.import_completed_at
    if (row.ignored) {
        return `
            <button class="action-btn claim-grab" data-hash="${escapeHtml(hash)}" title="Claim matching grab" aria-label="Claim matching grab">
                <i class="fas fa-link"></i>
            </button>
            <button class="action-btn delete-torrent" data-hash="${escapeHtml(hash)}" title="Delete torrent" aria-label="Delete torrent">
                <i class="fas fa-trash-alt"></i>
            </button>
        `
    }
    const importBtn = isImported
        ? ''
        : `<button class="action-btn mark-imported" data-hash="${escapeHtml(hash)}" title="Mark as Imported" aria-label="Mark as Imported">
            <i class="fas fa-check-circle"></i>
           </button>`
    return `
        ${importBtn}
        <button class="action-btn delete-torrent" data-hash="${escapeHtml(hash)}" title="Delete torrent" aria-label="Delete torrent">
            <i class="fas fa-trash-alt"></i>
        </button>
        <button class="action-btn blacklist-torrent" data-hash="${escapeHtml(hash)}" title="Blacklist release" aria-label="Blacklist release">
            <i class="fas fa-ban"></i>
        </button>
    `
}

/**
 * Initialise the Queue page with a DataTable and action handlers.
 */
export function initQueuePage() {
    consoleDebug('[Queue] Initialising')

    const selectedHashes = new Set()

    const updateBulkState = () => {
        const count = selectedHashes.size
        const counter = document.getElementById('queueBulkCount')
        if (counter) {
            counter.textContent = `${count} selected`
            counter.style.display = count > 0 ? '' : 'none'
        }
        ;['queueBulkMarkImported', 'queueBulkDelete', 'queueBulkBlacklist', 'queueBulkClear'].forEach((id) => {
            const btn = document.getElementById(id)
            if (btn) { btn.disabled = count === 0; btn.style.display = count > 0 ? '' : 'none' }
        })
        const selectAll = document.querySelector('#queueTableContainer .bulk-select-all')
        if (selectAll) {
            const visible = dt.state.rows.map((r) => r.hash)
            selectAll.checked = visible.length > 0 && visible.every((h) => selectedHashes.has(h))
        }
    }

    const dt = new DataTable({
        containerId: 'queueTableContainer',
        apiPath: '/api/v1/torrents',
        defaultFilters: { status: 'active' },
        filterConfig: { type: 'category' },
        showRefresh: false,
        toolbarHeader: `<div class="bulk-actions" style="display:flex;gap:8px;align-items:center;margin-right:12px;">
            <button id="queueRefreshBtn" class="toolbar-btn"><i class="fas fa-arrows-rotate"></i> Refresh</button>
            <div class="toolbar-separator"></div>
            <button id="queueBulkMarkImported" class="toolbar-btn" disabled style="display:none"><i class="fas fa-check-circle"></i> Mark as Imported</button>
            <button id="queueBulkDelete" class="toolbar-btn" disabled style="display:none"><i class="fas fa-trash-alt"></i> Delete</button>
            <button id="queueBulkBlacklist" class="toolbar-btn" disabled style="display:none"><i class="fas fa-ban"></i> Blacklist</button>
            <button id="queueBulkClear" class="toolbar-btn" disabled style="display:none"><i class="fas fa-xmark"></i> Clear selection</button>
            <span id="queueBulkCount" class="total-records" style="display:none">0 selected</span>
        </div>`,
        columns: [
            {
                key: '_select',
                headerHtml: '<input type="checkbox" class="bulk-select-all" aria-label="Select all on page">',
                visible: true,
                required: true,
                sortable: false,
                width: '30px',
                html: true,
                render: (v, row) => `<input type="checkbox" class="bulk-select-row" data-hash="${escapeHtml(row.hash)}" ${selectedHashes.has(row.hash) ? 'checked' : ''}>`,
            },
            {
                key: 'import_completed_at',
                header: '',
                visible: true,
                required: true,
                sortable: false,
                width: '30px',
                html: true,
                render: (v) => {
                    const downloaded = !!v
                    const icon = downloaded ? 'fa-download' : 'fa-cloud-arrow-down'
                    const title = downloaded ? 'Downloaded' : 'Downloading'
                    return `<i class="fas ${icon}" title="${title}" aria-label="${title}"></i>`
                },
            },
            {
                key: 'name',
                header: 'Name',
                visible: true,
                required: true,
                sortable: true,
                render: escapeHtml,
            },
            {
                key: 'arr_name',
                header: 'ARR',
                visible: true,
                sortable: true,
                chip: true,
                chipClass: (v) => (v ? 'chip-' + v : 'neutral'),
            },
            {
                key: 'category',
                header: 'Category',
                chip: true,
                chipClass: 'neutral',
                visible: true,
                sortable: true,
            },
            {
                key: 'total_size',
                header: 'Size',
                visible: true,
                sortable: true,
                render: formatBytes,
            },
            {
                key: 'state',
                header: 'State',
                visible: true,
                chip: true,
                sortable: false,
                render: (v, row) => (row && row.ignored ? 'Ignored' : (v || 'Active')),
            },
            {
                key: 'added_to_client_at',
                header: 'Added',
                visible: true,
                sortable: true,
                render: formatDate,
            },
            {
                key: 'hash',
                header: 'Actions',
                visible: true,
                required: true,
                sortable: false,
                width: '100px',
                className: 'actions-column',
                html: true,
                render: renderActions,
            },
        ],
        pageSizeKey: 'endarr_queue_pageSize',
        urlSync: true,
        detailModal: {
            title: 'Torrent Details',
            fields: [
                { key: 'name', label: 'Name' },
                { key: 'hash', label: 'Hash' },
                { key: 'category', label: 'Category' },
                { key: 'save_path', label: 'Save Path' },
                { key: 'total_size', label: 'Total Size', render: formatBytes },
                { key: 'added_to_client_at', label: 'Added', render: formatDate },
                { key: 'import_completed_at', label: 'Imported', render: formatDate },
                { key: 'stall_strikes', label: 'Stall Strikes' },
                { key: 'state', label: 'State' },
            ],
        },
    })

    dt.init()

    // Monkeypatch render to keep selection state in sync
    const originalRender = dt._render.bind(dt)
    dt._render = () => {
        originalRender()
        updateBulkState()
    }

    // Selection handlers
    dt.elements.tbody.addEventListener('change', (e) => {
        const cb = e.target.closest('.bulk-select-row')
        if (!cb) return
        const hash = cb.dataset.hash
        if (cb.checked) selectedHashes.add(hash)
        else selectedHashes.delete(hash)
        updateBulkState()
    })
    dt.elements.thead.addEventListener('change', (e) => {
        const cb = e.target.closest('.bulk-select-all')
        if (!cb) return
        if (cb.checked) dt.state.rows.forEach((r) => selectedHashes.add(r.hash))
        else dt.state.rows.forEach((r) => selectedHashes.delete(r.hash))
        dt._render()
        updateBulkState()
    })

    const runBulk = async (endpoint, bodyExtra, label) => {
        const key = getApiKey()
        const hashes = [...selectedHashes]
        if (!hashes.length) return
        const confirmed = await confirmAction('data', `${label} ${hashes.length} selected torrent(s)?`)
        if (!confirmed) return
        try {
            const resp = await fetch(endpoint, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-Api-Key': key },
                body: JSON.stringify({ hashes, ...bodyExtra }),
            })
            if (!resp.ok) {
                const err = await resp.json().catch(() => ({}))
                throw new Error(err.error || 'Failed')
            }
            showToast(`${label} complete`, 'success')
            selectedHashes.clear()
            dt.fetch()
        } catch (err) {
            showToast(`Error: ${err.message}`, 'error')
        }
    }

    document.getElementById('queueBulkMarkImported')?.addEventListener('click', () =>
        runBulk('/api/v1/torrents/batch-import', {}, 'Mark as imported')
    )
    document.getElementById('queueBulkDelete')?.addEventListener('click', () =>
        runBulk('/api/v1/torrents/batch', {}, 'Delete')
    )
    document.getElementById('queueBulkBlacklist')?.addEventListener('click', () =>
        runBulk('/api/v1/torrents/batch-blacklist', {}, 'Blacklist')
    )
    document.getElementById('queueBulkClear')?.addEventListener('click', () => {
        selectedHashes.clear()
        dt._render()
        updateBulkState()
    })
    document.getElementById('queueRefreshBtn')?.addEventListener('click', () => dt.fetch())

    // Delegated action handlers
    dt.elements.tbody.addEventListener('click', async (e) => {
        const key = getApiKey()
        if (!key) return

        const claimBtn = e.target.closest('.claim-grab')
        if (claimBtn) {
            e.stopPropagation()
            const hash = claimBtn.dataset.hash
            const row = dt.state.rows.find((r) => r.hash === hash)
            const category = row ? row.category : null
            const confirmed = await confirmAction('config', 'Claim the matching grab for this torrent?')
            if (!confirmed) return
            try {
                const resp = await fetch(`/api/v1/torrents/${hash}/claim-grab`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Api-Key': key },
                    body: JSON.stringify({ category }),
                })
                if (resp.status === 409) {
                    const err = await resp.json().catch(() => ({}))
                    if (err.candidates && err.candidates.length) {
                        const body = err.candidates
                            .map(
                                (c) =>
                                    `<button class="action-btn claim-candidate" data-hash="${escapeHtml(hash)}" data-grab-id="${c.id}" title="Claim this grab" aria-label="Claim this grab">
                                        <i class="fas fa-link"></i> ${escapeHtml(c.release_title)}${c.arr_name ? ' — ' + escapeHtml(c.arr_name) : ''}
                                     </button><br>`
                            )
                            .join('')
                        openModal({
                            title: 'Choose a matching grab',
                            bodyHtml: body,
                            rightButtons: [{ text: 'Close', class: 'secondary-btn' }],
                        })
                        return
                    }
                    throw new Error(err.error || 'Failed')
                }
                if (!resp.ok) {
                    const err = await resp.json().catch(() => ({}))
                    throw new Error(err.error || 'Failed')
                }
                showToast('Grab claimed', 'success')
                dt.fetch()
            } catch (err) {
                showToast(`Error: ${err.message}`, 'error')
            }
            return
        }

        const importBtn = e.target.closest('.mark-imported')
        if (importBtn) {
            e.stopPropagation()
            const hash = importBtn.dataset.hash
            const confirmed = await confirmAction('config', 'Mark this torrent as imported?')
            if (!confirmed) return
            try {
                const resp = await fetch(`/api/v1/torrents/${hash}/import`, {
                    method: 'POST',
                    headers: { 'X-Api-Key': key },
                })
                if (!resp.ok) throw new Error('Failed')
                showToast('Torrent marked as imported', 'success')
                dt.fetch()
            } catch (err) {
                showToast(`Error: ${err.message}`, 'error')
            }
            return
        }

        const delBtn = e.target.closest('.delete-torrent')
        if (delBtn) {
            e.stopPropagation()
            const hash = delBtn.dataset.hash
            const confirmed = await confirmAction('data', 'Delete this torrent?')
            if (!confirmed) return
            try {
                const resp = await fetch(`/api/v1/torrents/${hash}`, {
                    method: 'DELETE',
                    headers: { 'X-Api-Key': key },
                })
                if (!resp.ok) throw new Error('Failed')
                showToast('Torrent deleted', 'success')
                dt.fetch()
            } catch (err) {
                showToast(`Error: ${err.message}`, 'error')
            }
            return
        }

        const blBtn = e.target.closest('.blacklist-torrent')
        if (blBtn) {
            e.stopPropagation()
            const hash = blBtn.dataset.hash
            const row = dt.state.rows.find((r) => r.hash === hash)
            if (!row) return
            const title = row.name || hash
            const confirmed = await confirmAction('config', `Blacklist "${title}"?`)
            if (!confirmed) return
            try {
                const resp = await fetch('/api/v1/blacklist', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', 'X-Api-Key': key },
                    body: JSON.stringify({ release_title: title, reason: 'manual' }),
                })
                if (!resp.ok) throw new Error('Failed')
                showToast('Release blacklisted', 'success')
            } catch (err) {
                showToast(`Error: ${err.message}`, 'error')
            }
            return
                }
    })

    // Candidate grab picker (when several grabs share one normalised title)
    document.addEventListener('click', async (e) => {
        const candBtn = e.target.closest('.claim-candidate')
        if (!candBtn) return
        e.stopPropagation()
        const hash = candBtn.dataset.hash
        const grabId = parseInt(candBtn.dataset.grabId, 10)
        const key = getApiKey()
        if (!key) return
        closeModal()
        try {
            const resp = await fetch(`/api/v1/torrents/${hash}/claim-grab`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'X-Api-Key': key },
                body: JSON.stringify({ grab_id: grabId, category: (dt.state.rows.find((r) => r.hash === hash) || {}).category }),
            })
            if (!resp.ok) {
                const err = await resp.json().catch(() => ({}))
                throw new Error(err.error || 'Failed')
            }
            showToast('Grab claimed', 'success')
            dt.fetch()
        } catch (err) {
            showToast(`Error: ${err.message}`, 'error')
        }
    })
}
