"""Exercise the public CLI and FastMCP tools with local subprocess stubs."""

import asyncio
import subprocess

import pytest
from typer.testing import CliRunner

from gh_pr_reviewer import main, mcp_server, service


@pytest.fixture
def commands(monkeypatch):
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == "claude":
            assert kwargs["input"].endswith("```diff\n+change\n```")
            output = "## Decision\n- Status: Ready"
        else:
            output = {
                ("auth", "status"): "Logged in to github.com account octocat",
                ("api", "user"): "octocat",
                ("pr", "view"): '{"title":"Fix retry"}',
                ("pr", "diff"): "+change",
                ("pr", "review"): "",
            }[tuple(cmd[1:3])]
        return subprocess.CompletedProcess(cmd, 0, stdout=output, stderr="")

    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(subprocess, "run", run)
    return calls


@pytest.mark.parametrize("post", [False, True])
def test_review_pr_authenticates_once(commands, post):
    server = mcp_server.create_server()
    args = {"repo": "owner/repo", "pr_number": 7, "post": post}
    _, result = asyncio.run(server.call_tool("review_pr", args))
    assert result == {
        "repo": "owner/repo", "pr_number": 7, "metadata": {"title": "Fix retry"},
        "provider": "claude", "review": "## Decision\n- Status: Ready", "posted": post,
    }
    assert [cmd[:3] for cmd in commands if cmd[0] == "gh"] == [
        ["gh", "auth", "status"], ["gh", "pr", "view"], ["gh", "pr", "diff"],
    ] + ([["gh", "pr", "review"]] if post else [])
    for cmd in commands:
        if cmd[:2] == ["gh", "pr"]:
            assert cmd[-2:] == ["-R", "owner/repo"]


def test_cli_council_and_post_flags(commands, monkeypatch):
    monkeypatch.setattr(service, "get_available_providers", lambda: ["claude"])
    result = CliRunner().invoke(main.app, ["7", "-R", "owner/repo", "-P", "council", "-p"])
    assert result.exit_code == 0, result.output
    assert commands[-1][:6] == ["gh", "pr", "review", "7", "--comment", "--body"]
    assert "only `claude` was found" in commands[-1][6]
    assert commands[-1][-2:] == ["-R", "owner/repo"]
