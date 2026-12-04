"""service 層が送出する例外。HTTP のステータスへの変換は router 層で行う（TSK-BD-002）。"""


class WorkflowNameConflictError(Exception):
    """同じ名前のワークフローが既に存在する。"""

    def __init__(self, name: str) -> None:
        super().__init__(f"Workflow with name '{name}' already exists.")
        self.name = name
