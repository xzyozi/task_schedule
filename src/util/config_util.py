import json
import os
from pathlib import Path
import re
from typing import Any, Optional

import yaml

from util import logger_util

logger = logger_util.get_logger(__name__)

# Assuming this file is in src/util, the project root is three levels up.
_default_project_root = Path(__file__).parent.parent.parent
PROJECT_ROOT = Path(os.getenv("TASK_SCHEDULER_PROJECT_ROOT", str(_default_project_root)))
CONFIG_PATH = PROJECT_ROOT / "config.yaml"

# Python ジョブの module として、設定に関係なく常に許可するプレフィックス
DEFAULT_ALLOWED_PYTHON_MODULES = ("modules.scheduler.tasks",)


class AppConfig:
    """A singleton-like class to manage application configuration from a YAML file."""

    _instance = None
    _config = None

    def __new__(cls, *args: Any, **kwargs: Any) -> "AppConfig":
        if not cls._instance:
            cls._instance = super(AppConfig, cls).__new__(cls)
        return cls._instance

    def __init__(self, config_path: str | Path = CONFIG_PATH) -> None:
        if self._config is None:
            if not Path(config_path).exists():
                raise FileNotFoundError(f"Configuration file not found at: {config_path}")
            with open(config_path, "r", encoding="utf-8") as f:
                self._config = yaml.safe_load(f)
            self._config = self._replace_env_vars(self._config)

    def _replace_env_vars(self, config_item: Any) -> Any:
        """Recursively replaces ${VAR} or $VAR with environment variable values."""
        if isinstance(config_item, dict):
            return {k: self._replace_env_vars(v) for k, v in config_item.items()}
        elif isinstance(config_item, list):
            return [self._replace_env_vars(i) for i in config_item]
        elif isinstance(config_item, str):
            return re.sub(r"\$\{?([a-zA-Z_][a-zA-Z0-9_]*)\}?", lambda match: os.getenv(match.group(1), ""), config_item)
        else:
            return config_item

    def get(self, key: str, default: Any = None) -> Any:
        """Gets a configuration value using dot notation."""
        keys = key.split(".")
        value = self._config
        for k in keys:
            if isinstance(value, dict):
                value = value.get(k)
            else:
                return default
        return value if value is not None else default

    @property
    def api_scheme(self) -> str:
        return self.get("api.scheme", "http")

    @property
    def api_host(self) -> str:
        return self.get("api.host", "127.0.0.1")

    @property
    def api_port(self) -> int:
        return int(self.get("api.port", 8000))

    @property
    def api_base_url(self) -> str:
        return f"{self.api_scheme}://{self.api_host}:{self.api_port}"

    @property
    def api_key(self) -> Optional[str]:
        """
        APIアクセス用のキー。未設定(空文字)の場合は None を返し、
        呼び出し側で認証を無効化(かつ警告)する判断に使う。
        """
        value = self.get("api.api_key", "")
        return value if value else None

    @property
    def webgui_scheme(self) -> str:
        return self.get("webgui.scheme", "http")

    @property
    def webgui_host(self) -> str:
        return self.get("webgui.host", "127.0.0.1")

    @property
    def webgui_port(self) -> int:
        return int(self.get("webgui.port", 5012))

    @property
    def webgui_base_url(self) -> str:
        return f"{self.webgui_scheme}://{self.webgui_host}:{self.webgui_port}"

    @property
    def internal_api_key(self) -> Optional[str]:
        """
        WebGUIがバックエンドAPI(FastAPI)へアクセスする際に使う内部用APIキー。
        api.api_key と同じ値を共有する。
        """
        return self.api_key

    @property
    def database_url(self) -> str:
        db_url = self.get("core.database_url", "sqlite:///jobs.sqlite")
        if db_url.startswith("sqlite:///"):
            db_file = db_url[len("sqlite:///") :]
            if db_file and not os.path.isabs(db_file) and db_file != ":memory:":
                abs_db_path = (PROJECT_ROOT / db_file).resolve()
                return f"sqlite:///{abs_db_path}"
        return db_url

    @property
    def scheduler_work_dir(self) -> Path:
        path_str = self.get("scheduler.work_dir", "~/.task_schedule/work_list")
        # Expand user home directory and resolve to an absolute path
        resolved_path = Path(path_str).expanduser().resolve()

        # Create the directory if it doesn't exist
        resolved_path.mkdir(parents=True, exist_ok=True)

        return resolved_path

    def resolve_sandboxed_path(self, relative_path: str) -> Optional[Path]:
        """
        scheduler_work_dir を起点に relative_path を解決し、サンドボックス外に
        出ないことを検証したうえで絶対パスを返す。サンドボックス外に解決される
        場合は None を返す。

        単純な '..' や os.path.isabs() のチェックだけでは、Windowsの
        ドライブ相対パス（例: 'D:temp'）のようにチェックを回避しつつ
        別ドライブへ解決されるケースを防げないため、必ず resolve() 後の
        パスが work_dir 配下であることを確認する。
        """
        work_dir = self.scheduler_work_dir
        candidate = work_dir.joinpath(relative_path).resolve()

        if candidate != work_dir and work_dir not in candidate.parents:
            return None

        return candidate

    @property
    def log_file_path(self) -> Path:
        """アプリのログファイルのパス。相対パスはプロジェクトルートを起点にする。"""
        path = Path(self.get("logging.file_path", "log/app.log")).expanduser()
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @property
    def scheduler_timezone(self) -> Optional[str]:
        """既定のタイムゾーンの明示値。未設定ならサーバーのタイムゾーンを使う（TSK-ADR-001 2.7 節）。"""
        value = self.get("scheduler.timezone")
        return str(value) if value else None

    @property
    def scheduler_lock_dir(self) -> Path:
        """スケジューラの多重起動を防ぐロックファイルの置き場所。"""
        path_str = self.get("scheduler.lock_dir", "~/.task_schedule/locks")
        return Path(path_str).expanduser().resolve()

    @property
    def system_jobs_file(self) -> Path:
        """システムジョブを定義する YAML ファイル。相対パスはプロジェクトルートを起点にする。"""
        path = Path(self.get("scheduler.system_jobs_file", "jobs.yaml")).expanduser()
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    @property
    def retry_max_retries(self) -> int:
        """失敗したジョブを再試行する最大回数。既定は 0（再試行しない）。"""
        return max(int(self.get("scheduler.retry.max_retries", 0)), 0)

    @property
    def retry_delay_seconds(self) -> int:
        """失敗してから再試行するまでの秒数。"""
        return max(int(self.get("scheduler.retry.delay_seconds", 30)), 1)

    @property
    def allowed_python_modules(self) -> list[str]:
        """
        Python ジョブに指定できる module の許可リスト（プレフィックスの一覧）。
        既定の modules.scheduler.tasks は常に含め、scheduler.allowed_python_modules の値を追加する。
        """
        configured = self.get("scheduler.allowed_python_modules") or []
        if isinstance(configured, str):
            configured = [configured]
        allowed = list(DEFAULT_ALLOWED_PYTHON_MODULES)
        for entry in configured if isinstance(configured, list) else []:
            prefix = str(entry).strip().strip(".")
            if prefix and prefix not in allowed:
                allowed.append(prefix)
        return allowed

    def is_python_module_allowed(self, module: Any) -> bool:
        """
        module が許可リストに含まれるかを返す。
        許可の判定は「完全一致、またはプレフィックス + '.' で始まる」とし、
        'modules.scheduler.tasks_evil' のような前方一致は許可しない。
        各要素が識別子でない名前（'..'、パス区切り、':' を含むものなど）は、リストに関係なく拒否する。
        """
        if not isinstance(module, str) or not module:
            return False
        if not all(part.isidentifier() for part in module.split(".")):
            return False
        return any(module == prefix or module.startswith(prefix + ".") for prefix in self.allowed_python_modules)

    @property
    def email_config(self) -> dict:
        # 共有の設定 dict に秘密値を書き込まないよう、コピーに設定して返す
        email_conf = dict(self.get("email", {}) or {})
        password = os.getenv("EMAIL_SENDER_PASSWORD")
        if not password and email_conf.get("smtp_server"):
            logger.warning("EMAIL_SENDER_PASSWORD environment variable is not set. Email sending may fail.")
        email_conf["smtp_password"] = password
        return email_conf

    @property
    def task_ui_config(self) -> dict:
        return self.get("task_ui_config", {})


# Create a single, importable instance for the application to use.
config = AppConfig()


def read_jobs_yaml_content() -> str:
    """
    Reads the content of the jobs.yaml file.
    Raises FileNotFoundError if the file does not exist.
    """
    jobs_yaml_path = PROJECT_ROOT / "jobs.yaml"
    if not jobs_yaml_path.exists():
        raise FileNotFoundError(f"File not found: {jobs_yaml_path}")
    with open(jobs_yaml_path, "r", encoding="utf-8") as f:
        content = f.read()
    return content


NOTIFICATION_SETTINGS_FILE = "notification_settings.json"


def get_notification_settings() -> dict:
    """
    Reads the notification settings from a JSON file.
    Returns default settings if the file does not exist.
    Raises an exception if the file exists but cannot be read.
    """
    settings_path = PROJECT_ROOT / NOTIFICATION_SETTINGS_FILE
    if not settings_path.exists():
        return {"email_recipients": "", "webhook_url": ""}
    try:
        with open(settings_path, "r", encoding="utf-8") as f:
            settings = json.load(f)
        return settings
    except Exception as e:
        # Re-raise as a more generic exception or handle as appropriate
        raise IOError(f"Failed to read notification settings from {settings_path}: {e}")


def update_notification_settings(settings: dict) -> None:
    """
    Updates the notification settings in the JSON file.
    Raises an exception if the file cannot be written.
    """
    settings_path = PROJECT_ROOT / NOTIFICATION_SETTINGS_FILE
    try:
        with open(settings_path, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=4)
        logger.info(f"Notification settings successfully updated in {settings_path}")
    except IOError as e:
        logger.error(f"Failed to write notification settings to {settings_path}: {e}", exc_info=True)
        raise
    except Exception as e:
        logger.error(
            f"An unexpected error occurred while writing notification settings to {settings_path}: {e}", exc_info=True
        )
        raise
