import logging
from typing import Any


# @task は付けない。@task は位置引数を渡さないため、jobs.yaml から args で宛先を渡す使い方と両立しない。
def send_daily_report(email: str, **kwargs: Any) -> None:
    logging.info(f"Sending daily report to {email}.")
