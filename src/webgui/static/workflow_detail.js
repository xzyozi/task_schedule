import { fetchConfig, getApiBaseUrl, escapeHtml } from './api_config.js'; // Add this import

document.addEventListener('DOMContentLoaded', async function () {
    // Remove: const API_BASE_URL = 'http://127.0.0.1:8000'; // This will be relative to the current host, or can be set explicitly if needed.

    await fetchConfig(); // Fetch config first

    const workflowId = document.getElementById('workflow-id-hidden').value;

    // Log Display Elements
    const logDisplaySection = document.getElementById('log-display-section');
    const logDetailIdSpan = document.getElementById('log-detail-id');
    const logStdoutCode = document.getElementById('log-stdout');
    const logStderrCode = document.getElementById('log-stderr');
    const copyLogBtn = document.getElementById('copy-log-btn');

    function fetchWorkflowDetails() {
        fetch(`${getApiBaseUrl()}/api/workflows/${workflowId}`) // Use getApiBaseUrl()
            .then(response => response.json())
            .then(workflow => {
                document.getElementById('workflow-name').textContent = workflow.name;
                document.getElementById('workflow-description').textContent = workflow.description || '';
                document.getElementById('workflow-schedule').textContent = workflow.schedule || 'N/A';
                document.getElementById('workflow-timezone').textContent = workflow.timezone || 'N/A';
                document.getElementById('workflow-status').innerHTML = `<span class="badge bg-${workflow.is_enabled ? 'success' : 'secondary'}">${workflow.is_enabled ? '有効' : '無効'}</span>`;

                const stepsBody = document.getElementById('workflow-steps-body');
                stepsBody.innerHTML = '';
                workflow.steps.sort((a, b) => a.step_order - b.step_order).forEach(step => {
                    const row = document.createElement('tr');
                    const params = step.task_parameters || {};
                    let target = '';
                    if (params.task_type === 'python') {
                        target = `${params.module}:${params.function}`;
                    } else if (params.task_type === 'shell') {
                        target = params.command;
                    } else if (params.task_type === 'email') {
                        target = `To: ${params.to_email}`;
                    }
                    row.innerHTML = `
                        <td>${escapeHtml(step.step_order)}</td>
                        <td>${escapeHtml(step.name)}</td>
                        <td><span class="badge bg-info">${escapeHtml(params.task_type)}</span></td>
                        <td><code>${escapeHtml(target)}</code></td>
                    `;
                    stepsBody.appendChild(row);
                });

                const runsBody = document.getElementById('workflow-runs-body');
                runsBody.innerHTML = '';
                workflow.runs.sort((a, b) => new Date(b.start_time) - new Date(a.start_time)).forEach(run => {
                    const row = document.createElement('tr');
                    row.innerHTML = `
                        <td>${escapeHtml(run.id)}</td>
                        <td><span class="badge bg-${run.status === 'COMPLETED' ? 'success' : run.status === 'FAILED' ? 'danger' : 'warning'}">${escapeHtml(run.status)}</span></td>
                        <td>${new Date(run.start_time).toLocaleString()}</td>
                        <td>${run.end_time ? new Date(run.end_time).toLocaleString() : 'N/A'}</td>
                        <td><button class="btn btn-sm btn-primary btn-view-run-logs" data-run-id="${escapeHtml(run.id)}">ログ表示</button></td>
                    `;
                    runsBody.appendChild(row);
                });
            })
            .catch(error => console.error('Error fetching workflow details:', error));
    }

    // Event listener for "ログ表示" buttons
    document.getElementById('workflow-runs-body').addEventListener('click', function (event) {
        if (event.target.classList.contains('btn-view-run-logs')) {
            const runId = event.target.dataset.runId;
            fetch(`${getApiBaseUrl()}/api/workflow-runs/${runId}/logs`) // Use getApiBaseUrl()
                .then(response => response.json())
                .then(logs => {
                    let combinedStdout = '';
                    let combinedStderr = '';

                    if (Array.isArray(logs)) {
                        logs.forEach(log => {
                            const statusBadge = log.status === 'COMPLETED' ? '✅' : log.status === 'FAILED' ? '❌' : '⏳';
                            const header = `${statusBadge} [${new Date(log.start_time).toLocaleString()}] Step: ${log.command}\n`;
                            combinedStdout += header + (log.stdout || '(なし)') + '\n---\n';
                            combinedStderr += header + (log.stderr || '(なし)') + '\n---\n';
                        });
                    } else {
                        console.error('API returned non-array data for logs:', logs);
                        combinedStdout = 'ログデータの形式が不正です。';
                        combinedStderr = 'ログデータの形式が不正です。';
                    }

                    logDetailIdSpan.textContent = runId;
                    logStdoutCode.textContent = combinedStdout;
                    logStderrCode.textContent = combinedStderr;
                    logDisplaySection.style.display = 'block';

                    // Scroll to log section
                    logDisplaySection.scrollIntoView({ behavior: 'smooth' });
                })
                .catch(error => {
                    console.error('Error fetching run logs:', error);
                    alert('実行ログの取得に失敗しました。');
                });
        }
    });

    copyLogBtn.addEventListener('click', function () {
        const activeTabPane = document.querySelector('.tab-pane.fade.show.active pre code');
        if (!activeTabPane) return;

        const textToCopy = activeTabPane.textContent;

        if (navigator.clipboard) {
            navigator.clipboard.writeText(textToCopy).then(function () {
                alert('ログがクリップボードにコピーされました。');
            }, function (err) {
                console.error('ログのコピーに失敗しました: ', err);
                alert('ログのコピーに失敗しました。');
            });
        } else {
            // Fallback for older browsers
            const textArea = document.createElement("textarea");
            textArea.value = textToCopy;
            textArea.style.position = "fixed"; // Avoid scrolling to bottom
            textArea.style.left = "-9999px"; // Hide from view
            document.body.appendChild(textArea);
            textArea.focus();
            textArea.select();
            try {
                document.execCommand('copy');
                alert('ログがクリップボードにコピーされました。');
            } catch (err) {
                console.error('ログのコピーに失敗しました: ', err);
                alert('ログのコピーに失敗しました。');
            }
            document.body.removeChild(textArea);
        }
    });

    fetchWorkflowDetails();
});
