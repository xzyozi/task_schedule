# Resilient Task Scheduler

A resilient, persistent, and manageable task scheduling service designed for production environments. This project evolves a simple task scheduler into a robust, API-driven service with a web-based management UI.

As described in the design documentation, this system is built to be a stateful, observable, and flexible scheduler, moving beyond the limitations of simple in-process schedulers.

## Features

*   **Resilient & Persistent**: Powered by `APScheduler` with a `SQLAlchemyJobStore` backend (SQLite, PostgreSQL), ensuring jobs and schedules persist across application restarts and crashes.
*   **System Jobs (`jobs.yaml`)**: Define jobs that must always run in a human-readable `jobs.yaml` file. They are applied to the database at startup (added, updated, and removed to match the file) and shown in the GUI as system jobs, which can only be paused and resumed. Restart the server to apply changes to `jobs.yaml`. Jobs created from the GUI or API are stored in the database.
*   **Per-Job Updates**: Creating, editing, pausing, or deleting a job affects only that job. The next run times and paused state of all other jobs are kept, including across restarts.
*   **Web-based GUI**: A comprehensive web interface for managing and monitoring the scheduler, including:
    *   A dashboard with system status and a job timeline.
    *   A job management view to list, filter, create, pause, resume, and manually trigger jobs.
    *   Detailed job history and log views (`stdout`/`stderr`).
*   **REST API Control**: A FastAPI-based REST API provides full programmatic control over the scheduler, allowing for integration with other systems.
*   **Extensible Job Types**: Natively supports scheduling both Python functions and any external command or script (e.g., shell scripts, batch files).
*   **Advanced Scheduling**: Supports cron-based, interval-based, and date-based scheduling with fine-grained control over execution (e.g., `max_instances`, `coalesce`, `misfire_grace_time`).

## Technology Stack

*   **Backend**: Python 3.8+
*   **Scheduling**: APScheduler
*   **API**: FastAPI
*   **Web GUI**: FastAPI + Jinja2 (Bootstrap 5), served by the same process as the API
*   **Database/ORM**: SQLAlchemy (with support for SQLite, PostgreSQL)
*   **Configuration**: PyYAML for `jobs.yaml`, Pydantic for validation
*   **File Monitoring**: Watchdog
*   **Platform**: OS-independent. CI runs on Ubuntu, and the project is also used on Windows.

## Getting Started

### 1. Installation

Clone the repository and install the project and its dependencies. This project uses `pyproject.toml` for packaging.

```bash
git clone <repository-url>
cd task_schedule
pip install .
```

For development, you can install the optional development dependencies:
```bash
pip install .[dev]
```

### 2. Running the Application

The application is packaged as a command-line script. Once installed, you can start the scheduler and the web API/GUI with a single command:

```bash
task-scheduler
```

By default, this will start the FastAPI server on `http://localhost:8000`. The web GUI is served by the same server at `http://localhost:8000/`. The server binds to `127.0.0.1` by default; use `--host` to change it (set `API_KEY` before exposing it to a network) and `--reload` for development auto-reload.

## Usage

### Defining Jobs in `jobs.yaml`

Jobs are defined as a list of job objects in the `jobs.yaml` file in the project root. They are applied to the database when the server starts, as system jobs. `job_type` (`python`, `shell`, or `email`) is required. If `trigger.timezone` is omitted, the default timezone decided at startup is used. See `docs/features/TSK-FT-002_カスタムジョブ登録機能.md`, chapter 3, for all fields.

**Example: Python Function Job**
This job runs a Python function every 5 minutes.

```yaml
- id: 'api_health_check'
  job_type: 'python'
  func: 'modules.scheduler.tasks.monitoring:check_api_status'
  description: 'Checks the health of the main API endpoint every 5 minutes.'
  is_enabled: true
  trigger:
    type: 'interval'
    minutes: 5
  kwargs:
    api_endpoint: 'http://127.0.0.1:8000/'
```

**Example: Shell Command Job**
This job runs a command on a cron schedule. `cwd` is a relative path inside the scheduler's work directory.

```yaml
- id: 'daily_backup'
  job_type: 'shell'
  command: 'backup.bat'
  cwd: 'backup'
  description: 'Runs the daily backup script.'
  is_enabled: true
  trigger:
    type: 'cron'
    hour: '2'
    minute: '30'
```

### Using the Web Interface

The web interface provides a user-friendly way to interact with the scheduler. Navigate to the GUI's URL in your browser to:
- View the status of all jobs.
- Manually trigger, pause, or resume jobs.
- Create new jobs using a guided form.
- View the execution history and logs for any job.

## Project Structure

- `jobs.yaml`: The main configuration file for defining jobs.
- `pyproject.toml`: Project definition, dependencies, and packaging information.
- `src/`: Main application source code.
  - `src/core/`: Core components like database configuration and CRUD operations.
  - `src/modules/scheduler/`: The main APScheduler logic, including the job loader, router, and tasks.
  - `src/webgui/`: The Jinja2/Bootstrap web interface (integrated into the FastAPI app).
- `docs/`: Project design and architecture documents.
- `test/`: Test files.
