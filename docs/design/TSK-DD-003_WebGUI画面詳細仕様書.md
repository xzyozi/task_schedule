# WebGUI 画面詳細仕様書 (TSK-DD-003)

## 1. 概要とアーキテクチャ

本ドキュメントは、タスクスケジューラ WebGUI の詳細画面仕様、フロントエンド JS モジュール動作仕様、API 通信仕様、および UI インタラクション基準を定義します。

### 1.1 アーキテクチャ概要
- **バックエンド**: FastAPI (`src/main.py`) による単一プロセス構成（WebGUI HTML/Jinja2 テンプレート + REST API を同一ポート `8000` で提供）。
- **フロントエンド**: Bootstrap 5 + Vanilla JS (ES Modules) による SPA 風リアルタイム可視化インターフェース。
- **通信方式**: `fetch` API による非同期 JSON 通信。`api_config.js` を介して動的に `API_BASE_URL` を解決。

---

## 2. 画面構造とコンポーネント詳細

### 2.1 画面一覧とパス

| 画面名 | パス | 対応Jinja2テンプレート | 主なJSモジュール | 概要 |
| :--- | :--- | :--- | :--- | :--- |
| **ダッシュボード** | `/` | `index.html` | `script.js`, `timeline.js`, `api_config.js` | 全体サマリー、ジョブ一覧、タイムライン表示 |
| **ジョブ管理** | `/jobs` | `jobs.html` | `jobs.js`, `api_config.js` | 登録ジョブ一覧、フィルタリング、一括操作、新規作成 |
| **ジョブ詳細** | `/jobs/{job_id}` | `job_detail.html` | `job_detail.js`, `api_config.js` | 個別ジョブ定義確認、実行履歴、ログ表示 |
| **ワークフロー管理** | `/workflows` | `workflows.html` | `workflows.js`, `api_config.js` | ワークフロー一覧、新規登録 |
| **ワークフロー詳細** | `/workflows/{workflow_id}` | `workflow_detail.html` | `workflow_detail.js`, `api_config.js` | ワークフロー構成ステップ、依存関係表示、ログ |
| **実行ログ** | `/logs` | `logs.html` | `logs.js`, `api_config.js` | システム全体の実行ログ検索・フィルター |
| **設定** | `/settings` | `settings.html` | `settings.js`, `api_config.js` | 通知設定の編集・保存、現在の設定の表示（読み取り専用） |

---

## 3. 画面詳細仕様

### 3.1 ダッシュボード画面 (`/`)
- **SSR 初回レンダリング**:
  - FastAPI ルーティング (`router.py`) の `index` エンドポイントが Jinja2 テンプレートコンテキストに `summary` (`total_jobs`, `running_jobs`, `successful_runs`, `failed_runs`) を渡して初回レンダリング。
- **SSR 初期値と JS ポーリングの同期挙動**:
  - 初回アクセス時は SSR により即座に HTML カードへ初期値が埋め込まれ、DOM の空白表示やちらつきを防止する。
  - DOM 構築完了 (`DOMContentLoaded`) 後、`script.js` が非同期で `/api/dashboard/summary` を取得し、以降 5 秒周期の `setInterval` ポーリングで最新状態に更新・同期する。
  - API 通信エラー時は、過去値の誤表示を防ぐためサマリー数値を `N/A` へ安全に切替表示する。
- **サマリーカード**:
  - `Total Jobs` (青), `Running Jobs` (シアン), `Successful Runs` (緑), `Failed Runs` (赤) の 4 カードを配置。
  - フロントエンド JS (`script.js`) により `/api/dashboard/summary` から 5 秒間隔のポーリングでデータ動的更新。
- **タイムライン表示 (`timeline.js`)**:
  - `vis-timeline` (vis.js) ライブラリを使用。
  - **日時範囲**: 過去 1 日前 (`vis.moment().add(-1, 'day')`) から 未来 3 日後 (`vis.moment().add(3, 'day')`)。
  - **ズーム制御**: `zoomMin: 10分`, `zoomMax: 3ヶ月`, `editable: false`。
  - **グループ表示**: 単体ジョブ (`Job: {groupId}`), ワークフロー (`WF: {wfName}`) ごとに並べて可視化。
  - `/api/timeline-items` から取得し `timeline.fit()` で自動スケール。
- **統合ジョブテーブル**:
  - `/api/unified-jobs` から取得。単体ジョブとワークフローを一覧表示。
  - 各行に `Run` (即時実行), `Pause` (一時停止), `Resume` (再開) アクションボタンを配置。

### 3.2 ジョブ管理画面 (`/jobs`)
- **検索・フィルタリング**:
  - ジョブ名・IDでのテキスト検索インプット。
  - ステータス（`enabled`, `disabled`, `paused`）ドロップダウンフィルター。
- **一括操作機能**:
  - テーブル全選択/個別選択チェックボックス。
  - 選択した複数ジョブに対する「一括有効化」「一括一時停止」「一括削除」アクション。
- **新規ジョブ作成モーダル**:
  - `id`, `name`, `func`, `trigger_type` (cron/interval), `cron_expression`, `interval_seconds` フォーム入力。
  - バリデーションエラー時はモーダル内にインライン警告を表示。

### 3.3 設定画面 (`/settings`)
- **方針**: 設定画面から YAML は編集しない。YAML（`jobs.yaml`）は起動時にだけ反映する（TSK-ADR-001）。設定画面で行うのは、次の2つだけである。
- **通知設定**（`#notification-form`）:
  - 通知先メールアドレス（`#email-recipients`、複数はカンマ区切り）と Webhook URL（`#webhook-url`）を入力し、`保存` ボタンで保存する。
  - 画面を開いたとき、`GET /api/config/notification-settings` で現在の値を取得して入力欄に入れる。
  - 保存時は `POST /api/config/notification-settings` に `email_recipients` と `webhook_url` を送る。成功したら、同じ API で読み直して入力欄へ反映し、「保存しました。」と表示する。失敗したら赤字で「保存に失敗しました。」と表示する。
  - Webhook URL にはトークンが含まれることがあるため、入力欄は `type="password"` とし、値を画面に出さない。
- **現在の設定（読み取り専用）**（`#config-overview`）:
  - `GET /api/config/overview` から、起動時に決めた既定のタイムゾーン（`default_timezone`）、システムジョブの YAML ファイルのパス（`system_jobs_file`）とファイルの有無（`system_jobs_file_exists`）を取得して表示する。
  - この API は秘密情報（API キー、DB の接続文字列、メールの認証情報など）を返さない。返すキーは上記の3つだけである。
  - 「YAML の変更は、サーバーを再起動したときに反映される」旨の説明を画面に示す。
- **対象外**: YAML の編集・保存・ダウンロード、スケジューラ全体の一時停止・再開、API キーの入力（API キーを設定しない、`127.0.0.1` 限定の運用とする）。

---

## 4. フロントエンド JS モジュール・通信仕様

### 4.1 JS モジュール構成と役割

```
src/webgui/static/
├── api_config.js      # 動的コンフィグ取得, API_BASE_URL 管理, escapeHtml(XSS対策)
├── script.js          # ダッシュボードサマリー & ジョブ一覧制御
├── jobs.js            # ジョブ一覧・検索・一括操作制御
├── job_detail.js      # 個別ジョブ詳細・ログ表示
├── workflows.js       # ワークフロー一覧制御
├── workflow_detail.js # ワークフローステップ可視化・ログ
├── logs.js            # ログ検索・フィルタリング
├── settings.js        # 通知設定の編集・保存 & 現在の設定の表示
├── timeline.js        # vis.js タイムラインレンダリング
└── style.css          # カスタムスタイル
```

### 4.2 API 通信とエラーハンドリング仕様
- **XSS 対策方針**:
  - 動的にテーブルや HTML 要素へ文字列を挿入する際は、必ず `api_config.js` 内の `escapeHtml()` を通してエスケープ処理を行う。
- **エラー時のリカバリ挙動**:
  - **4xx/5xx エラー**: コンソールエラーログ出力に加え、ユーザー向けに `alert` または UI 上の赤文字警告を表示。
  - **ネットワーク接続断**: 自動ポーリング時、カード等の数値を `N/A` 表示に変更し、接続復旧時に自動復帰。

---

## 5. UI インタラクション & デザイン標準

- **レスポンシブデザイン**: Bootstrap 5 のブレイクポイント（`col-md-*`, `col-lg-*`）を使用し、モバイル/デスクトップ双方に対応。
- **ステータスバッジ規格**:
  - 有効 (`bg-success`), 無効 (`bg-secondary`), 一時停止 (`bg-warning`), 実行中 (`bg-info`), 失敗 (`bg-danger`)。
- **ボタン共通仕様**:
  - アクションボタンは原則として `.btn-sm` を使用。
  - 破壊的変更（削除等）はダイアログによる事前確認を必須とする。

---

## 6. まとめ

本詳細仕様書に基づき、FastAPI によるサーバーサイドレンダリング (SSR) と Vanilla JS によるフロントエンド動的非同期通信を統一ルールで構築・保守します。
