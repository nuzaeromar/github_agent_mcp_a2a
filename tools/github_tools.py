"""
tools/github_tools.py
GitHub REST API client — invoked by the MCP server, not the LLM.
All write operations are gated by DRY_RUN.
"""
import requests
from typing import Any, Dict, List, Optional

GITHUB_API = "https://api.github.com"


class GitHubClient:
    def __init__(self, token: str, owner: str, repo: str, dry_run: bool = True):
        self.token   = token
        self.owner   = owner
        self.repo    = repo
        self.dry_run = dry_run
        self.headers = {
            "Authorization":        f"Bearer {token}",
            "Accept":               "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    def _url(self, path: str) -> str:
        return f"{GITHUB_API}/repos/{self.owner}/{self.repo}{path}"

    def _get(self, path: str, params: Optional[dict] = None) -> Any:
        r = requests.get(self._url(path), headers=self.headers, params=params, timeout=15)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, data: dict) -> Any:
        r = requests.post(self._url(path), headers=self.headers, json=data, timeout=15)
        r.raise_for_status()
        return r.json()

    def _patch(self, path: str, data: dict) -> Any:
        r = requests.patch(self._url(path), headers=self.headers, json=data, timeout=15)
        r.raise_for_status()
        return r.json()

    # ── Read ───────────────────────────────────────────────────────────────────

    def get_issue(self, number: int) -> dict:
        return self._get(f"/issues/{number}")

    def get_pr(self, number: int) -> dict:
        return self._get(f"/pulls/{number}")

    def list_issues(self, state: str = "open", limit: int = 10) -> List[dict]:
        return self._get("/issues", {"state": state, "per_page": limit}) or []

    def list_prs(self, state: str = "open", limit: int = 10) -> List[dict]:
        return self._get("/pulls", {"state": state, "per_page": limit}) or []

    def get_repo_info(self) -> dict:
        r = requests.get(f"{GITHUB_API}/repos/{self.owner}/{self.repo}",
                         headers=self.headers, timeout=10)
        r.raise_for_status()
        return r.json()

    # ── Write ──────────────────────────────────────────────────────────────────

    def create_issue(self, title: str, body: str,
                     labels: Optional[List[str]] = None) -> dict:
        if self.dry_run:
            return {"html_url": "[DRY RUN — issue not created]", "number": 0}
        payload: Dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        return self._post("/issues", payload)

    def create_pr(self, title: str, body: str, head: str,
                  base: str = "main", labels: Optional[List[str]] = None) -> dict:
        if self.dry_run:
            return {"html_url": "[DRY RUN — PR not created]", "number": 0}
        payload: Dict[str, Any] = {"title": title, "body": body,
                                   "head": head, "base": base}
        result = self._post("/pulls", payload)
        if labels and result.get("number"):
            self._post(f"/issues/{result['number']}/labels", {"labels": labels})
        return result

    def update_issue(self, number: int, title: str, body: str) -> dict:
        if self.dry_run:
            return {"html_url": "[DRY RUN — issue not updated]", "number": number}
        return self._patch(f"/issues/{number}", {"title": title, "body": body})

    def update_pr(self, number: int, title: str, body: str) -> dict:
        if self.dry_run:
            return {"html_url": "[DRY RUN — PR not updated]", "number": number}
        return self._patch(f"/pulls/{number}", {"title": title, "body": body})

    # ── Helpers ────────────────────────────────────────────────────────────────

    def is_configured(self) -> bool:
        return bool(self.token and self.owner and self.repo)

    def check_connection(self) -> bool:
        try:
            self.get_repo_info()
            return True
        except Exception:
            return False
