"""Command-line GitHub PR reviewer."""

from __future__ import annotations

import shutil
import subprocess
from enum import Enum

import typer
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel

if __package__:
    from gh_pr_reviewer import service
else:
    import service  # Direct script launch.


app = typer.Typer(
    name="pr-reviewer",
    help="AI-powered GitHub PR reviewer using Claude/Antigravity/Codex CLI + GitHub CLI.",
    add_completion=False,
    rich_markup_mode="rich",
)
console = Console(stderr=True)


class Provider(str, Enum):
    claude = "claude"
    antigravity = "antigravity"
    codex = "codex"
    council = "council"


def run_gh_login() -> bool:
    console.print(
        Panel(
            "[bold cyan]Starting GitHub authentication…[/bold cyan]\n\n"
            "Follow the prompts below to sign in.",
            title="🔑  GitHub Sign-In",
        )
    )
    try:
        result = subprocess.run(["gh", "auth", "login"], timeout=300)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False


def ensure_gh_auth() -> str:
    if not shutil.which("gh"):
        console.print(
            Panel(
                "[bold red]GitHub CLI (`gh`) not found.[/bold red]\n\n"
                "Install it from [link=https://cli.github.com]https://cli.github.com[/link]",
                title="⚠️  Missing dependency",
            )
        )
        raise typer.Exit(code=1)

    is_authed, info = service.gh_auth_status()
    if is_authed:
        username = service.get_gh_username() or info
        console.print(f"[green]✔ Signed in as[/green] [bold]{username}[/bold]")
        return username

    console.print(
        Panel(
            "[yellow]You're not signed in to GitHub.[/yellow]\n\n"
            f"[dim]{info}[/dim]",
            title="🔑  Auth required",
        )
    )

    if not typer.confirm("Sign in now?", default=True):
        console.print("[dim]Skipped login. Some features won't work.[/dim]")
        raise typer.Exit(code=1)
    if not run_gh_login():
        console.print("[bold red]Login failed or was cancelled.[/bold red]")
        raise typer.Exit(code=1)
    username = service.get_gh_username() or "authenticated"
    console.print(f"\n[green]✔ Signed in as[/green] [bold]{username}[/bold]")
    return username


def fetch_diff(pr_number: int, repo: str | None = None) -> str:
    """Fetch the unified diff for a Pull Request via `gh pr diff`."""
    target = f" from {repo}" if repo else ""
    console.print(f"[cyan]Fetching diff for PR #{pr_number}{target}…[/cyan]")
    ok, diff = service.fetch_pr_diff(pr_number, repo, timeout=60)
    if not ok:
        console.print(Panel(diff, title="⚠️  GitHub CLI error"))
        raise typer.Exit(code=1)
    if not diff:
        console.print("[yellow]Warning:[/yellow] The diff is empty — the PR may have no file changes.")
    return diff


def analyze_diff(diff_text: str, provider: Provider) -> str:
    if provider == Provider.council:
        console.print("[cyan]Running Council Review mode…[/cyan]")
    else:
        console.print(f"[cyan]Analysing diff with {provider.value}…[/cyan]")
    result = service.generate_review(diff_text, provider.value, progress=console.print)
    if not result["success"]:
        console.print(Panel(result["error"], title="⚠️  AI CLI error"))
        raise typer.Exit(code=1)
    return result["review"]


def post_review(pr_number: int, review_body: str, repo: str | None = None) -> None:
    """Post the review as a comment on the PR via `gh pr review`."""
    target = f" on {repo}" if repo else ""
    console.print(f"[cyan]Posting review to PR #{pr_number}{target}…[/cyan]")
    result = service.post_review(repo, pr_number, review_body, timeout=60)
    if not result["success"]:
        console.print(Panel(result["error"], title="⚠️  GitHub CLI error"))
        raise typer.Exit(code=1)
    console.print("[bold green]✔ Review posted successfully![/bold green]")


@app.command()
def review(
    pr_number: int = typer.Argument(
        ...,
        help="The number of the Pull Request to review.",
        min=1,
    ),
    repo: str = typer.Option(
        None,
        "--repo",
        "-R",
        help="Target repo as owner/repo (e.g. 'facebook/react'). Uses local git remote if omitted.",
    ),
    provider: Provider = typer.Option(
        Provider.claude,
        "--provider",
        "-P",
        help="Which AI CLI to use for the review.",
    ),
    post: bool = typer.Option(
        False,
        "--post",
        "-p",
        help="Post the review as a comment on the PR.",
    ),
) -> None:
    """
    🔍 Review a GitHub Pull Request with AI.

    Fetches the diff using the GitHub CLI, analyses it with Claude,
    Antigravity, or Codex, and optionally posts the review back to the PR.
    """
    ensure_gh_auth()
    console.print()

    diff_text = fetch_diff(pr_number, repo=repo)

    review_text = analyze_diff(diff_text, provider)

    title_suffix = f" @ {repo}" if repo else ""
    console.print()
    console.print(
        Panel(
            Markdown(review_text),
            title=f"[bold]AI Review — PR #{pr_number}{title_suffix} ({provider.value})[/bold]",
            border_style="green",
            padding=(1, 2),
        )
    )

    if post:
        post_review(pr_number, review_text, repo=repo)
    else:
        console.print(
            "\n[dim]Tip: re-run with [bold]--post[/bold] to submit this review to GitHub.[/dim]"
        )


if __name__ == "__main__":
    app()
