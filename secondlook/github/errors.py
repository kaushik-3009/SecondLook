class GitHubError(Exception):
    def __init__(self, status: int, message: str, retry_after: float | None = None):
        super().__init__(f"GitHub {status}: {message}")
        self.status, self.retry_after = status, retry_after
