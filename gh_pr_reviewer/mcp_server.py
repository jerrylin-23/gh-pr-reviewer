"""FastMCP tools for the shared GitHub review service."""

from __future__ import annotations

import json
import shutil
import subprocess
from typing import Any

from gh_pr_reviewer import service


def _load_fastmcp():
    try:
        from mcp.server.fastmcp import FastMCP
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "The MCP Python package is not installed. Run `pip install -e .` "
            "from the gh-pr-reviewer repo, or install `mcp>=1.0.0` in the "
            "environment that launches `pr-reviewer-mcp`."
        ) from exc
    return FastMCP


def _require_auth() -> None:
    if not shutil.which("gh"):
        raise RuntimeError("GitHub CLI `gh` is not installed. Install it, then run `gh auth login`.")

    is_authed, info = service.gh_auth_status()
    if not is_authed:
        raise RuntimeError(f"GitHub CLI is not authenticated. Run `gh auth login`. Details: {info}")


def _unwrap(result: tuple[bool, Any]) -> Any:
    ok, value = result
    if not ok:
        raise RuntimeError(value)
    return value


def _post(repo: str, pr_number: int, body: str) -> None:
    result = service.post_review(repo, pr_number, body)
    if not result["success"]:
        raise RuntimeError(result["error"])


def _review(repo: str, pr_number: int, provider: str) -> dict[str, Any]:
    if provider not in service.VALID_PROVIDER_VALUES:
        valid = ", ".join(sorted(service.VALID_PROVIDER_VALUES))
        raise ValueError(f"Unknown provider `{provider}`. Expected one of: {valid}.")
    diff = _unwrap(service.fetch_pr_diff(pr_number, repo))
    result = service.generate_review(diff, provider)
    if not result["success"]:
        raise RuntimeError("Review generation failed with exit code 1.")
    return {
        "repo": repo,
        "pr_number": pr_number,
        "provider": provider,
        "review": result["review"],
        "posted": False,
    }


def create_server():
    FastMCP = _load_fastmcp()
    server = FastMCP("gh-pr-reviewer")

    @server.tool()
    def github_auth_status() -> dict[str, Any]:
        """Return whether the GitHub CLI is installed and authenticated."""
        if not shutil.which("gh"):
            return {
                "installed": False,
                "authenticated": False,
                "username": None,
                "message": "GitHub CLI `gh` is not installed.",
            }

        is_authed, info = service.gh_auth_status()
        return {
            "installed": True,
            "authenticated": is_authed,
            "username": service.get_gh_username() if is_authed else None,
            "message": info,
        }

    @server.tool()
    def list_available_providers() -> list[str]:
        """List local AI providers that gh-pr-reviewer can invoke."""
        return service.get_available_providers()

    @server.tool()
    def list_open_prs(repo: str, limit: int = 20) -> list[dict[str, Any]]:
        """List open pull requests for a repository such as `owner/repo`."""
        _require_auth()
        args = [
            "pr", "list", "--state", "open",
            "--json", "number,title,author,headRefName,baseRefName,updatedAt,url",
            "--limit", str(limit),
        ]
        output = _unwrap(service.run_gh(args, repo))
        try:
            return json.loads(output)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"`gh {' '.join(args)}` returned invalid JSON.") from exc

    @server.tool()
    def fetch_pr_metadata(repo: str, pr_number: int) -> dict[str, Any]:
        """Fetch structured pull request metadata for `repo` and `pr_number`."""
        _require_auth()
        return _unwrap(service.fetch_pr_metadata(pr_number, repo))

    @server.tool()
    def fetch_pr_diff(repo: str, pr_number: int) -> str:
        """Fetch the unified diff for a pull request."""
        _require_auth()
        return _unwrap(service.fetch_pr_diff(pr_number, repo))

    @server.tool()
    def generate_pr_review(repo: str, pr_number: int, provider: str = "claude") -> dict[str, Any]:
        """Generate a Markdown review for a pull request without posting it."""
        _require_auth()
        return _review(repo, pr_number, provider)

    @server.tool()
    def post_pr_review(repo: str, pr_number: int, body: str) -> dict[str, Any]:
        """Post an existing review body as a GitHub PR review comment."""
        _require_auth()
        _post(repo, pr_number, body)
        return {
            "repo": repo,
            "pr_number": pr_number,
            "posted": True,
        }

    @server.tool()
    def review_pr(repo: str, pr_number: int, provider: str = "claude", post: bool = False) -> dict[str, Any]:
        """Fetch metadata and diff, generate a Markdown review, and optionally post it."""
        _require_auth()
        metadata = _unwrap(service.fetch_pr_metadata(pr_number, repo))
        result = _review(repo, pr_number, provider)
        if post:
            _post(repo, pr_number, result["review"])
        return {**result, "metadata": metadata, "posted": post}

    @server.tool()
    def open_in_desktop_gui(repo: str, pr_number: int) -> dict[str, Any]:
        """Launch the desktop GUI app and load the specific repository and PR on startup."""
        import sys
        import os

        project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        app_bundle = os.path.join(project_dir, "dist", "PRReviewer.app")

        if os.path.exists(app_bundle) and sys.platform == "darwin":
            # A new LaunchServices instance receives the PR arguments and bundle icon.
            cmd = ["open", "-n", app_bundle, "--args", "--repo", repo, "--pr", str(pr_number)]
        else:
            python_exe = sys.executable or os.path.join(project_dir, ".venv", "bin", "python")
            gui_script = os.path.join(project_dir, "gh_pr_reviewer", "gui.py")
            cmd = [python_exe, gui_script, "--repo", repo, "--pr", str(pr_number)]

        try:
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return {
                "success": True,
                "message": f"Successfully launched GUI for {repo} PR #{pr_number} using command: {' '.join(cmd)}"
            }
        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to launch GUI: {str(e)}"
            }

    return server


def run() -> None:
    create_server().run()


if __name__ == "__main__":
    run()
