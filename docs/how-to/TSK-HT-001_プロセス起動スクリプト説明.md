# プロセス起動スクリプト (`scripts/*.bat`) の説明

このドキュメントでは、プロジェクトで使用される `scripts/` ディレクトリ配下の主要な `.bat` ファイルについて説明します。
WebGUI は FastAPI アプリケーション (`src/main.py`) へ統合されたため、1つのプロセス起動でスケジューラバックエンドと WebGUI の両方が起動します。

## 1. `scripts/start_dev.bat`

**目的**: 開発環境用にタスクスケジューラアプリケーション（FastAPI + WebGUI統合版）を起動します。

**設定・挙動**:
* 仮想環境（`.venv\Scripts\activate.bat` または `venv\Scripts\activate.bat`）を自動検知してアクティベートします。
* `PYTHONPATH` に `src` ディレクトリを追加します。
* `PYTHONDONTWRITEBYTECODE=1` および `python -B src/main.py --reload` により、`.pyc` ファイルを生成せずにアプリケーションを実行します。
* 開発用のため、ファイルの変更を検知して自動で再起動します（`--reload`）。通常の運用では `--reload` を付けずに起動します（TSK-OP-001 セットアップガイドの 5 章）。
* 以前あった `scripts/start_debug.bat` は、`start_dev.bat` とほぼ同じ内容だったため削除しました。

**使用方法**:
```cmd
scripts\start_dev.bat
```
起動完了後、ブラウザから `http://127.0.0.1:8000` にアクセスして WebGUI を利用できます。

---


**補足**:
* これらの `.bat` ファイルは Windows 環境での使用を想定しています。
* `uv` 環境（`.venv`）および従来の `venv` の両方に対応しています。
* システムジョブはプロジェクトルートの `jobs.yaml` で定義し、起動時に反映されます（TSK-FT-002 カスタムジョブ登録機能の 3 章）。