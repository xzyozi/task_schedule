from pathlib import Path
import sys

# プロジェクトのルートディレクトリをPythonのパスに追加
# このスクリプトがtoolディレクトリにあることを考慮
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root / "src"))

from core import database
from modules.scheduler import schema_migration, system_jobs

print("Initializing database...")
database.init_db()
print(f"Database engine: {database.engine}")

print("Tables in metadata before create_all:")
for table in database.Base.metadata.tables:
    print(f"- {table}")

# データベーススキーマを再作成（開発環境向け）
# 既存のjobs.sqliteを削除した場合に必要
print("Creating database schema...")
database.Base.metadata.create_all(bind=database.engine)
if database.engine is not None:
    schema_migration.ensure_job_definition_columns(database.engine)
print("Schema creation command executed.")

# jobs.yaml ファイルのパス
jobs_yaml_path = project_root / "jobs.yaml"

if not jobs_yaml_path.exists():
    print(f"Error: jobs.yaml not found at {jobs_yaml_path}")
else:
    # システムジョブとして反映する。スケジューラへの反映は、次の起動時に行われる。
    print(f"Syncing system jobs from {jobs_yaml_path}...")
    system_jobs.sync_system_jobs_from_yaml(jobs_yaml_path)
    print("System job sync complete.")
