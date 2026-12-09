import { fetchConfig, getApiBaseUrl } from './api_config.js';

// 設定画面は、通知設定の編集・保存と、現在の設定の表示（読み取り専用）だけを行う。
// YAML は起動時にだけ反映するため、画面からは編集しない（TSK-ADR-001）。

function showStatus(element, message, isError) {
    element.textContent = message;
    element.style.color = isError ? 'red' : 'green';
}

async function requestJson(url, options) {
    const response = await fetch(url, options);
    if (!response.ok) {
        throw new Error(`HTTP error! status: ${response.status}`);
    }
    return response.json();
}

document.addEventListener('DOMContentLoaded', async function() {
    await fetchConfig();
    const base = getApiBaseUrl();

    // --- 現在の設定（読み取り専用） ---
    const overviewStatus = document.getElementById('config-overview-status');

    async function loadOverview() {
        try {
            const data = await requestJson(`${base}/api/config/overview`);
            document.getElementById('config-default-timezone').textContent = data.default_timezone;
            document.getElementById('config-system-jobs-file').textContent = data.system_jobs_file;
            document.getElementById('config-system-jobs-file-exists').textContent =
                data.system_jobs_file_exists ? 'あり' : 'なし';
        } catch (error) {
            console.error('Error loading current configuration:', error);
            showStatus(overviewStatus, '現在の設定を取得できませんでした。', true);
        }
    }

    // --- 通知設定 ---
    const form = document.getElementById('notification-form');
    const recipientsInput = document.getElementById('email-recipients');
    const webhookInput = document.getElementById('webhook-url');
    const notificationStatus = document.getElementById('notification-status');

    async function loadNotificationSettings() {
        const data = await requestJson(`${base}/api/config/notification-settings`);
        recipientsInput.value = data.email_recipients || '';
        webhookInput.value = data.webhook_url || '';
    }

    form.addEventListener('submit', async function(event) {
        event.preventDefault();
        try {
            await requestJson(`${base}/api/config/notification-settings`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    email_recipients: recipientsInput.value.trim(),
                    webhook_url: webhookInput.value.trim()
                })
            });
            // 保存できたことを、読み直した値で確かめる
            await loadNotificationSettings();
            showStatus(notificationStatus, '保存しました。', false);
        } catch (error) {
            console.error('Error saving notification settings:', error);
            showStatus(notificationStatus, '保存に失敗しました。', true);
        }
    });

    try {
        await loadNotificationSettings();
    } catch (error) {
        console.error('Error loading notification settings:', error);
        showStatus(notificationStatus, '通知設定を取得できませんでした。', true);
    }
    await loadOverview();
});
