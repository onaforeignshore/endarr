// ui/js/logs.js
import { showToast, confirmAction } from './ui-helpers.js'
import { escapeHtml, formatBytes, formatDate, getApiKey, consoleDebug } from './utils.js'

/**
 * Initialise the Logs page: display log files with download/clear options.
 * @returns {Promise<void>}
 */
export async function initLogsPage() {
    consoleDebug('[Logs] Initialising')

    const tbody = document.getElementById('logsTableBody')
    const refreshBtn = document.getElementById('refreshLogsBtn')
    const clearBtn = document.getElementById('clearLogsBtn')

    /**
     * Load and render the list of log files.
     */
    async function loadLogs() {
        const key = getApiKey()
        if (!key) {
            tbody.innerHTML = '<tr><td colspan="4">No API key</td></tr>'
            return
        }
        try {
            const resp = await fetch('/api/v1/logs', { headers: { 'X-Api-Key': key } })
            if (!resp.ok) throw new Error('Failed to fetch log list')
            const data = await resp.json()
            if (!data.files || data.files.length === 0) {
                tbody.innerHTML = '<tr><td colspan="4">No log files found</td></tr>'
                return
            }
            tbody.innerHTML = data.files.map(file => `
                <tr role="row">
                    <td role="cell">${escapeHtml(file.name)}</td>
                    <td role="cell">${formatBytes(file.size)}</td>
                    <td role="cell">${formatDate(file.last_modified)}</td>
                    <td role="cell">
                        <button type="button" class="action-btn download-log-btn" data-file="${encodeURIComponent(file.name)}" title="Download log file">
                            <i class="fas fa-download" aria-hidden="true"></i> Download
                        </button>
                    </td>
                </tr>
            `).join('')

            tbody.querySelectorAll('.download-log-btn').forEach(btn => {
                btn.addEventListener('click', async () => {
                    const fileName = decodeURIComponent(btn.dataset.file)
                    try {
                        const resp = await fetch(`/api/v1/logs/download?file=${encodeURIComponent(fileName)}`, {
                            headers: { 'X-Api-Key': key },
                        })
                        if (!resp.ok) throw new Error('Download failed')
                        const blob = await resp.blob()
                        const url = URL.createObjectURL(blob)
                        const a = document.createElement('a')
                        a.href = url
                        a.download = fileName
                        document.body.appendChild(a)
                        a.click()
                        a.remove()
                        URL.revokeObjectURL(url)
                    } catch (err) {
                        showToast(`Error: ${err.message}`, 'error')
                    }
                })
            })
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="4">Error: ${err.message}</td></tr>`
        }
    }

    refreshBtn?.addEventListener('click', loadLogs)

    clearBtn?.addEventListener('click', async () => {
        const key = getApiKey()
        if (!key) return
        if (!(await confirmAction('config', 'Clear all log files?'))) return
        try {
            const resp = await fetch('/api/v1/logs', {
                method: 'DELETE',
                headers: { 'X-Api-Key': key },
            })
            if (!resp.ok) throw new Error('Failed to clear logs')
            showToast('Logs cleared', 'success')
            await loadLogs()
        } catch (err) {
            showToast(`Error: ${err.message}`, 'error')
        }
    })

    await loadLogs()
}