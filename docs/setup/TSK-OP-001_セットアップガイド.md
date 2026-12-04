# Setup Guide

This document outlines the steps to set up and run the application from a fresh clone of the repository.

## 1. Clone the Repository

First, clone the repository to your local machine using git.

```bash
git clone <repository_url>
cd task_schedule
```

## 2. Create and Activate a Virtual Environment

It is recommended to use `uv` (or standard `venv`) to manage dependencies.

```bash
# Using uv (Recommended)
uv sync

# Or using standard venv
python -m venv .venv
# On Windows
.\.venv\Scripts\activate
# On macOS/Linux
# source .venv/bin/activate
```

## 3. Install Dependencies

Install the required Python packages using `pip` or `uv`. The dependencies are listed in `pyproject.toml`.

```bash
pip install -e .[dev]
```
Or with `uv`:
```bash
uv sync --extra dev
```

## 4. Run the Application

The scheduler backend and Web GUI are integrated into a single FastAPI application.

```bash
set PYTHONPATH=./src
python src/main.py
```
Or with `uv`:
```bash
uv run python src/main.py
```

Alternatively, you can use the provided batch script on Windows:

```bash
scripts\start_dev.bat
```

Once running, access the Web GUI by navigating to `http://127.0.0.1:8000` in your web browser.

## 5. Development and Normal Operation

The scheduler runs inside the web server process (TSK-ADR-001). Follow these rules so that jobs are not run twice or interrupted.

|                                                       | Development                                                                  | Normal operation                                                  |
| :---------------------------------------------------- | :--------------------------------------------------------------------------- | :---------------------------------------------------------------- |
| Command                                               | `python src/main.py --reload` (`scripts\start_dev.bat`)                      | `python src/main.py` or `task-scheduler`                          |
| Auto-reload on file changes                           | Enabled. Each restart stops the scheduler, and running jobs are not recorded | Disabled. Restart the server to apply code or `jobs.yaml` changes |
| Log file (`logging.file_path`, default `log/app.log`) | Not written. Logs go to the console only                                     | Written with rotation (5 MB x 5 files)                            |
| Number of server processes                            | 1                                                                            | 1. Do not use multiple uvicorn workers                            |

- **Only one scheduler per database.** At startup, the server locks a file in `scheduler.lock_dir` (default `~/.task_schedule/locks`). If another server is already running against the same database on this machine, the second one stops with an error. This does not protect against servers on other machines that share one PostgreSQL database.
- **System jobs (`jobs.yaml`)** are applied at startup. Jobs removed from the file are deleted from the database on the next startup. See TSK-FT-002, chapter 3.
- **Default timezone** for new jobs is decided once at startup: `scheduler.timezone` in `config.yaml` if set, otherwise the server's timezone. CI and containers usually run in UTC, so set `scheduler.timezone` explicitly there.
- **Stopping the server.** Stop it with Ctrl+C. Jobs whose scheduled time passed while the server was stopped run at most once after the next startup, if they are within `misfire_grace_time`.
