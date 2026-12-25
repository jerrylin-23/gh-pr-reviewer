"""GitHub access, review providers, and Council Mode for all entry points."""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable

_USER_BINS = [os.path.expanduser(path) for path in ("~/.local/bin", "~/bin", "~/.cargo/bin")]
_NODE_BINS = [os.path.expanduser(path) for path in ("~/.npm-global/bin", "~/node_modules/.bin")]
_SYSTEM_BINS = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
COMMON_CLI_DIRS = [*_USER_BINS, *_NODE_BINS, *_SYSTEM_BINS]


def inject_common_paths() -> None:
    """GUI launches use system binaries before user-installed Node tools."""
    paths = os.environ.get("PATH", "").split(os.pathsep)
    common_dirs = [*_USER_BINS, *_SYSTEM_BINS, "/usr/sbin", "/sbin", *_NODE_BINS]
    missing = [path for path in common_dirs if path not in paths and os.path.isdir(path)]
    if missing:
        os.environ["PATH"] = os.pathsep.join([*paths, *missing])


def resolve_executable(executable: str) -> str | None:
    """Resolve CLI paths from GUI apps that do not inherit the user's shell PATH."""
    resolved = shutil.which(executable)
    if resolved:
        return resolved

    for directory in COMMON_CLI_DIRS:
        candidate = os.path.join(directory, executable)
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate

    try:
        result = subprocess.run(
            ["/bin/zsh", "-lc", f"command -v {shlex.quote(executable)}"],
            capture_output=True, text=True, timeout=5,
        )
        if result.returncode == 0:
            candidate = result.stdout.strip().partition("\n")[0]
            if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None

    return None


# ─── Auth / GitHub Helpers ──────────────────────────────────────────────────


def _gh() -> str:
    return resolve_executable("gh") or "gh"


def run_gh(args: list[str], repo: str | None = None, *, timeout: int = 120) -> tuple[bool, str]:
    """Run a `gh` CLI command. Returns (success, output_or_error)."""
    cmd = [_gh(), *args]
    if repo:
        cmd.extend(["-R", repo])
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=timeout,
        )
        return True, result.stdout.strip()
    except FileNotFoundError:
        return False, (
            "GitHub CLI (gh) not found.\n"
            "Install: https://cli.github.com\n"
            "Then run: gh auth login"
        )
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip() if exc.stderr else "No details."
        return False, f"gh failed (exit {exc.returncode}):\n{stderr}"
    except subprocess.TimeoutExpired:
        return False, f"gh command timed out ({timeout}s). Check your connection."


def gh_auth_status(gh: str = "gh") -> tuple[bool, str]:
    """Check credentials without requesting the GitHub user profile."""
    try:
        result = subprocess.run([gh, "auth", "status"], capture_output=True, text=True, timeout=10)
    except FileNotFoundError:
        return False, "gh CLI not installed"
    except subprocess.TimeoutExpired:
        return False, "Auth check timed out"

    output = result.stdout + result.stderr
    if result.returncode:
        return False, output.strip()
    account = re.search(r"Logged in to .*? account (\S+)", output)
    return True, account.group(1).strip("()") if account else "authenticated"


def get_gh_username(gh: str = "gh") -> str | None:
    try:
        result = subprocess.run(
            [gh, "api", "user", "--jq", ".login"],
            capture_output=True, text=True, check=True, timeout=10,
        )
        return result.stdout.strip() or None
    except (FileNotFoundError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None


def check_gh_auth(gh: str | None = None) -> tuple[bool, str]:
    gh = gh or _gh()
    ok, info = gh_auth_status(gh)
    if not ok:
        return False, info
    return True, get_gh_username(gh) or "authenticated"


def run_gh_login() -> tuple[bool, str]:
    """Open login in a terminal so the user can see the one-time code."""
    gh = resolve_executable("gh")
    if not gh:
        return False, "GitHub CLI (gh) not installed. See https://cli.github.com"

    try:
        if sys.platform == "darwin":
            script = (
                'tell application "Terminal"\n'
                "  activate\n"
                f'  do script "{gh} auth login --web"\n'
                "end tell"
            )
            subprocess.Popen(["osascript", "-e", script])
        else:
            subprocess.Popen([gh, "auth", "login", "--web"])
        return False, (
            "Opened the GitHub sign-in flow in a terminal. Complete it there — "
            "this window will update automatically once you're signed in."
        )
    except Exception as exc:
        return False, f"Could not launch GitHub login: {exc}"


def _gh_list(args: list[str], fields: str, limit: int, timeout: int) -> list[dict]:
    ok, output = run_gh([*args, "--json", fields, "--limit", str(limit)], timeout=timeout)
    if not ok:
        return []
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        return []


def _repo_names(args: list[str], field: str, limit: int, timeout: int) -> list[str]:
    try:
        return [repo[field] for repo in _gh_list(args, field, limit, timeout)]
    except KeyError:
        return []


def fetch_user_repos(limit: int = 200) -> list[str]:
    return _repo_names(["repo", "list"], "nameWithOwner", limit, timeout=30)


def search_repos(query: str, limit: int = 10) -> list[str]:
    if not query or len(query.strip()) < 2:
        return []
    return _repo_names(["search", "repos", query.strip()], "fullName", limit, timeout=15)


def fetch_open_prs(repo: str, limit: int = 30, *, include_branch: bool = False) -> list[dict]:
    fields = "number,title,author,headRefName" if include_branch else "number,title,author"
    return _gh_list(["pr", "list", "-R", repo, "--state", "open"], fields, limit, timeout=20)


def fetch_pr_diff(pr_number: int | str, repo: str | None = None, *, timeout: int = 120) -> tuple[bool, str]:
    return run_gh(["pr", "diff", str(pr_number)], repo, timeout=timeout)


def fetch_pr_metadata(pr_number: int | str, repo: str | None = None) -> tuple[bool, dict | str]:
    """Fetch PR metadata via `gh pr view`."""
    ok, out = run_gh(
        ["pr", "view", str(pr_number),
         "--json", "title,author,additions,deletions,changedFiles,url,state,headRefName,baseRefName"],
        repo=repo,
    )
    if not ok:
        return False, out
    try:
        return True, json.loads(out)
    except json.JSONDecodeError:
        return False, "Failed to parse PR metadata."


def fetch_pr_details(repo: str, pr_num: int | str) -> dict:
    """Fetch metadata and diff for one PR. Returns the desktop payload shape."""
    ok_diff, diff = fetch_pr_diff(pr_num, repo)
    if not ok_diff:
        return {"success": False, "error": diff}

    ok_meta, meta = fetch_pr_metadata(pr_num, repo)
    if not ok_meta or not isinstance(meta, dict):
        meta = {"title": f"PR #{pr_num}", "author": {"login": "unknown"}}

    return {
        "success": True,
        "metadata": {
            "title": meta.get("title", ""),
            "author": meta.get("author", {}).get("login", ""),
            "additions": meta.get("additions", 0),
            "deletions": meta.get("deletions", 0),
            "changedFiles": meta.get("changedFiles", 0),
            "url": meta.get("url", ""),
            "state": meta.get("state", ""),
            "headRefName": meta.get("headRefName", ""),
            "baseRefName": meta.get("baseRefName", ""),
            "diff": diff,
        },
    }


# ─── AI Helper ──────────────────────────────────────────────────────────────

REVIEW_PROMPT = """\
You are a senior software engineer reviewing a GitHub pull request.

Review the unified diff and produce a concise, findings-first code review.
Focus on real defects, regressions, security issues, data-loss risks, broken
edge cases, and maintainability problems that would matter before merging.
Prioritize source-code changes. Treat generated snapshots, lockfiles, build
artifacts, vendored files, and golden-output updates as supporting evidence
unless they reveal an actual source bug.

Important operating rule:
- Do not inspect the local workspace.
- Do not run shell commands.
- Do not use tools, request permissions, or access the network.
- Review only the diff text included in this prompt. If context is missing,
  mention the uncertainty in Summary instead of asking for permissions.

Output Markdown in exactly this shape:

## Decision
- Status: `Ready` / `Needs changes` / `Blocked`
- Risk: `Low` / `Medium` / `High`
- Main reason: one sentence.

## Findings
Use one subsection per issue:

### [P0/P1/P2/P3] Short actionable title
- File: `path/to/file`
- Evidence: What changed in the diff that proves this.
- Impact: What breaks or gets riskier.
- Fix: Smallest practical fix.

## Summary
2-3 sentences on what changed and any residual risk. Mention test gaps only if
they matter.

Rules:
- Put findings first. If there are no substantive issues, write
  "No blocking issues found" under Findings and keep the rest brief.
- Do not invent problems. Tie every finding to evidence in the diff.
- Avoid generic praise, style nits, and broad best-practice advice.
- Do not paste large chunks of the diff back to the user.
- Prefer actionable feedback over commentary.
- Keep each finding readable by a busy developer in under 8 lines.

Here is the Pull Request diff to review:

"""

SUPPORTED_PROVIDERS = {
    "claude": {
        "label": "Claude CLI",
        "command": ["claude", "--print", "--output-format", "text"],
    },
    "antigravity": {
        "label": "Antigravity CLI",
        # `agy --print` takes the prompt as its value, so it never reads stdin.
        "command": ["agy", "--print-timeout", "5m", "--print"],
        "prompt_via": "arg",
    },
    "codex": {
        "label": "Codex CLI",
        "command": [
            "codex", "exec",
            "--skip-git-repo-check",
            "--sandbox", "read-only",
            "-c", "approval_policy=\"never\"",
            "--ephemeral",
            "--ignore-rules",
            "--color", "never",
            "-",
        ],
    },
}

#: Provider values the desktop surfaces accept, including the synthetic
#: `council` fan-out provider.
VALID_PROVIDER_VALUES = set(SUPPORTED_PROVIDERS) | {"council"}


def get_available_providers() -> list[str]:
    """Detect which local AI CLI tools are installed and available in the PATH."""
    available = []
    for provider, config in SUPPORTED_PROVIDERS.items():
        executable = config["command"][0]
        if resolve_executable(executable) is not None:
            available.append(provider)
    return available


def get_provider_options() -> list[dict]:
    """Return provider options that should be shown in the GUI."""
    available = get_available_providers()
    options = []
    if len(available) > 1:
        options.append({"value": "council", "label": "Council Mode"})
    options.extend(
        {"value": provider, "label": SUPPORTED_PROVIDERS[provider]["label"]}
        for provider in available
    )
    return options


COUNCIL_PROMPT = """\
You are the Moderator of the AI Code Review Council.
Below are code reviews generated by different AI agents for the same pull request diff.
Some installed agents may have failed due to quota, usage limits, auth, or
timeouts. Ignore failed agents and synthesize only the successful reviews below.
Do not inspect files, run commands, use tools, request permissions, or access
the network. Synthesize only the review text below.

Your task is to produce one concise, high-quality review:
- Preserve the same Decision, Findings, and Summary sections.
- Put actionable findings first inside Findings.
- Keep only issues backed by the diff or by a strong consensus across agents.
- Deduplicate repeated findings.
- Drop generic praise, style-only nits, and speculative advice.
- If the successful reviewers found no substantive issues, say
  "No blocking issues found" and keep the summary brief.

Format the output in clean Markdown with:
## Decision
## Findings
### [P0/P1/P2/P3] Short actionable title
## Summary

Here are the reviews from the council members:
"""


def _review_prompt(diff_text: str) -> str:
    return f"{REVIEW_PROMPT}```diff\n{diff_text}\n```"


def call_ai_cli(provider: str, diff_text: str, wrap: bool = True) -> tuple[bool, str]:
    """Use wrap=False when the caller supplies a complete prompt."""
    if provider not in SUPPORTED_PROVIDERS:
        return False, (
            f"{provider} is not configured as a supported non-interactive provider.\n"
            "Use Claude, Antigravity, or Codex, or add a provider-specific command adapter first."
        )

    configured_cmd = SUPPORTED_PROVIDERS[provider]["command"]
    executable = resolve_executable(configured_cmd[0])
    if not executable:
        return False, f"{provider} CLI not found. Expected executable: {configured_cmd[0]}"
    cmd = [executable, *configured_cmd[1:]]

    full_prompt = _review_prompt(diff_text) if wrap else diff_text
    if SUPPORTED_PROVIDERS[provider].get("prompt_via") == "arg":
        cmd.append(full_prompt)
        stdin_text = None
    else:
        stdin_text = full_prompt

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, check=True, timeout=300,
            input=stdin_text,
        )
        output = result.stdout.strip()
        if not output:
            return False, f"{provider} returned an empty response."
        output = extract_review_markdown(output)
        if looks_like_raw_diff(output):
            return False, (
                f"{provider} returned raw diff text instead of a review. "
                "Try another provider or reduce the PR size."
            )
        return True, output
    except FileNotFoundError:
        hint = (
            "Install Claude Code: https://docs.anthropic.com/en/docs/claude-code"
            if provider == "claude"
            else "Make sure the CLI tool is installed and in your PATH."
        )
        return False, f"{provider} CLI not found.\n{hint}"
    except OSError as exc:
        return False, f"{provider} failed to start: {exc}"
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip() if exc.stderr else "No details."
        return False, f"{provider} failed (exit {exc.returncode}):\n{stderr}"
    except subprocess.TimeoutExpired:
        return False, f"{provider} timed out (5 min). The diff may be too large."


def extract_review_markdown(output: str) -> str:
    """Trim provider progress chatter before the structured review."""
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line.strip() in {"## Decision", "## Findings", "# Decision", "# Findings"}:
            lines = lines[index:]
            break

    for index, line in enumerate(lines):
        if line.strip().lower() == "tokens used":
            lines = lines[:index]
            break

    return "\n".join(lines).strip()


def looks_like_raw_diff(output: str) -> bool:
    """Detect provider failures that echo the input diff back to the UI."""
    if output.lstrip().startswith("diff --git"):
        return True
    if "## Findings" in output or "## Decision" in output:
        return False

    markers = 0
    for line in output.splitlines():
        if line.startswith(("diff --git", "@@", "+++ ", "--- ")):
            markers += 1
            if markers == 5:
                return True
    return False


def summarize_provider_error(error: str) -> str:
    """Compress verbose CLI failures into useful council-mode skip reasons."""
    text = error.lower()
    if any(token in text for token in ("quota", "usage limit", "rate limit", "maxed")):
        return "quota or usage limit"
    if any(token in text for token in ("permission", "approval", "operation not permitted")):
        return "permission or sandbox issue"
    if "not found" in text or "expected executable" in text:
        return "not found"
    if "timed out" in text or "timeout" in text:
        return "timeout"
    if "raw diff" in text:
        return "returned raw diff"
    return error.strip()[:90].partition("\n")[0] or "unknown error"


def format_skipped_providers(failed: dict[str, str]) -> str:
    return ", ".join(
        f"`{name}` ({summarize_provider_error(error)})"
        for name, error in failed.items()
    )


def _skipped_list(failed: dict[str, str]) -> list[dict[str, str]]:
    """Machine-readable version of ``format_skipped_providers``."""
    return [
        {"provider": name, "reason": summarize_provider_error(error)}
        for name, error in failed.items()
    ]


def generate_review(diff_text: str, provider: str, *, progress: Callable[[str], None] | None = None) -> dict:
    available = get_available_providers() if provider == "council" else [provider]
    if not available:
        return {
            "success": False,
            "error": "No supported AI CLIs (claude, agy, codex) found in your PATH.",
        }

    if len(available) == 1:
        single = available[0]
        if progress and provider == "council":
            progress(f"Only {single} CLI is installed. Running single review.")
        ok, review = call_ai_cli(single, diff_text)
        if not ok:
            return {"success": False, "error": review}
        if provider == "council":
            review = (
                f"> **Note:** Council Mode requested, but only `{single}` "
                "was found. Running single review.\n\n"
            ) + review
        return {
            "success": True,
            "review": review,
            "provider": provider,
            "participants": available,
            "moderator": None,
            "skipped": [],
        }

    if progress:
        progress(f"Invoking council members in parallel: {', '.join(available)}…")
    reviews: dict[str, str] = {}
    failed: dict[str, str] = {}
    prompt = _review_prompt(diff_text)
    with concurrent.futures.ThreadPoolExecutor() as executor:
        futures = {executor.submit(call_ai_cli, p, prompt, wrap=False): p for p in available}
        for future in concurrent.futures.as_completed(futures):
            name = futures[future]
            try:
                ok, text = future.result()
            except Exception as exc:
                ok, text = False, str(exc)
            if ok:
                reviews[name] = text
                if progress:
                    progress(f"✔ Reviewer {name} completed successfully.")
            else:
                failed[name] = text
                if progress:
                    progress(f"✗ Reviewer {name} failed: {text}")

    skipped = _skipped_list(failed)
    if not reviews:
        return {
            "success": False,
            "error": "All council reviewers failed to generate reviews.",
            "skipped": skipped,
        }

    moderator = None
    skipped_text = format_skipped_providers(failed)
    if len(reviews) == 1:
        name, text = next(iter(reviews.items()))
        review = f"> **Council Mode:** only `{name}` succeeded. Skipped providers: {skipped_text}.\n\n{text}"
    else:
        candidate = next(p for p in available if p in reviews)
        if progress:
            progress(f"Synthesizing reviews using {candidate} as Moderator…")
        synthesis_input = COUNCIL_PROMPT + "\n\n" + "".join(
            f"### Reviewer: {p}\n\n{r}\n\n---\n\n" for p, r in reviews.items()
        )
        try:
            ok, text = call_ai_cli(candidate, synthesis_input, wrap=False)
        except Exception as exc:
            ok, text = False, str(exc)
        note = f"> Skipped providers: {skipped_text}\n\n" if failed else ""
        if ok:
            moderator = candidate
            participants = ", ".join(f"`{p}`" for p in reviews)
            review = (
                "> **Council Review Consensus**\n"
                f"> Generated by: {participants} | Synthesized by: `{moderator}`\n\n"
                f"{note}{text}"
            )
        else:
            if progress:
                progress(f"Warning: Synthesis failed ({text}). Appending individual reviews.")
            review = "> **Note:** Synthesis failed. Appending individual reviews:\n\n" + note
            review += "".join(f"## Reviewer: {p}\n\n{r}\n\n" for p, r in reviews.items())

    return {
        "success": True,
        "review": review,
        "provider": provider,
        "participants": list(reviews),
        "moderator": moderator,
        "skipped": skipped,
    }


def post_review(repo: str | None, pr_num: int | str, review_text: str, *, timeout: int = 120) -> dict:
    """Post a review body to GitHub as a PR comment."""
    ok, result = run_gh(
        ["pr", "review", str(pr_num), "--comment", "--body", review_text],
        repo=repo, timeout=timeout,
    )
    if ok:
        return {"success": True}
    return {"success": False, "error": result}


# ─── Structured review model ────────────────────────────────────────────────

_DECISION_FIELDS = {
    "status": "status",
    "risk": "risk",
    "main reason": "main_reason",
}

_WRAPPED_FIELDS = {"evidence", "impact", "fix"}

_HEADING_RE = re.compile(r"^(#{1,4})\s+(.*)$")
_FIELD_RE = re.compile(r"^[-*]\s*\*{0,2}([A-Za-z ]{2,20})\*{0,2}\s*:\s*(.*)$")
_PRIORITY_RE = re.compile(r"^\[?\s*(P[0-3])\s*\]?\s*[-–—:]?\s*(.*)$", re.IGNORECASE)
_FILE_LINE_RE = re.compile(r"^(?P<path>[^\s:]+?)\s*[:#]L?(?P<line>\d+)\s*$")


def _clean_inline(value: str) -> str:
    """Strip Markdown emphasis and code ticks from a short field value."""
    text = value.strip()
    for _ in range(4):
        stripped = text.strip("*").strip("`").strip()
        if stripped == text:
            break
        text = stripped
    return text


def parse_review_markdown(markdown: str) -> dict | None:
    """Return None for unstructured reviews so the UI can render Markdown."""
    if not markdown:
        return None

    decision: dict[str, str | None] = {"status": None, "risk": None, "main_reason": None}
    findings: list[dict] = []
    summary_lines: list[str] = []

    section: str | None = None
    current: dict | None = None
    continuation: list[str] | None = None

    for line in markdown.splitlines():
        heading = _HEADING_RE.match(line)
        if heading:
            level = len(heading.group(1))
            title = heading.group(2).strip()
            lowered = title.lower()
            if level <= 2 and lowered in {"decision", "findings", "summary"}:
                section = lowered
                current = None
                continuation = None
                continue
            if section == "findings" and level >= 3:
                priority_match = _PRIORITY_RE.match(title)
                if priority_match:
                    priority = priority_match.group(1).upper()
                    finding_title = _clean_inline(priority_match.group(2)) or title
                else:
                    priority = None
                    finding_title = _clean_inline(title)
                current = {
                    "priority": priority,
                    "title": finding_title,
                    "file": None,
                    "line": None,
                    "evidence": None,
                    "impact": None,
                    "fix": None,
                }
                findings.append(current)
                continuation = None
                continue
            # Any other heading ends the tracked sections.
            section = None
            current = None
            continuation = None
            continue

        if section == "decision":
            field = _FIELD_RE.match(line)
            if field:
                key = field.group(1).strip().lower()
                if key in _DECISION_FIELDS:
                    decision[_DECISION_FIELDS[key]] = _clean_inline(field.group(2))
            continue

        if section == "findings" and current is not None:
            field = _FIELD_RE.match(line)
            if field:
                key = field.group(1).strip().lower()
                continuation = None
                value = _clean_inline(field.group(2))
                if key == "file":
                    file_line = _FILE_LINE_RE.match(value)
                    if file_line:
                        current["file"] = file_line.group("path")
                        current["line"] = int(file_line.group("line"))
                    else:
                        current["file"] = value
                elif key == "line":
                    digits = re.search(r"\d+", value)
                    current["line"] = int(digits.group()) if digits else None
                elif key in _WRAPPED_FIELDS:
                    continuation = [value]
                    current[key] = continuation
            elif continuation is not None and line.startswith((" ", "\t")) and line.strip():
                continuation.append(line.strip())
            continue

        if section == "summary":
            summary_lines.append(line)

    for finding in findings:
        for key in _WRAPPED_FIELDS:
            if finding[key] is not None:
                finding[key] = " ".join(finding[key]).strip()

    summary = "\n".join(summary_lines).strip() or None

    if decision["status"] is None and not findings and summary is None:
        return None

    return {
        "decision": decision,
        "findings": findings,
        "summary": summary,
    }


# ─── MCP configuration ──────────────────────────────────────────────────────

MCP_CONFIG_PATH = os.path.expanduser(
    "~/Library/Application Support/Claude/claude_desktop_config.json"
)


def check_mcp_config() -> dict:
    """Check if MCP server is configured in Claude Desktop config."""
    config_path = MCP_CONFIG_PATH
    if not os.path.exists(config_path):
        return {"configured": False, "exists": False, "path": config_path}

    try:
        with open(config_path, "r", encoding="utf-8") as f:
            config = json.load(f)

        mcp_servers = config.get("mcpServers", {})
        if "gh-pr-reviewer" in mcp_servers:
            server_config = mcp_servers["gh-pr-reviewer"]
            command_path = server_config.get("command", "")
            return {
                "configured": bool(command_path),
                "exists": True,
                "path": config_path,
                "command": command_path,
            }
        return {"configured": False, "exists": True, "path": config_path}
    except Exception as e:
        return {"configured": False, "exists": True, "path": config_path, "error": str(e)}


def setup_mcp_config() -> dict:
    """Auto-configure the MCP server inside the user's Claude Desktop config."""
    config_path = MCP_CONFIG_PATH
    config_dir = os.path.dirname(config_path)

    # Prefer the repo-local editable install, but fall back to a globally
    # installed `pr-reviewer-mcp` (e.g. pipx / packaged app) since `.venv`
    # does not exist relative to a packaged bundle's resources.
    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    venv_executable = os.path.join(project_dir, ".venv", "bin", "pr-reviewer-mcp")

    if os.path.exists(venv_executable):
        mcp_executable = venv_executable
    else:
        mcp_executable = resolve_executable("pr-reviewer-mcp")

    if not mcp_executable:
        return {
            "success": False,
            "error": (
                "Could not locate the `pr-reviewer-mcp` executable. Install it "
                "with `pip install -e .` (creating .venv/bin/pr-reviewer-mcp) or "
                "ensure `pr-reviewer-mcp` is on your PATH."
            ),
        }

    try:
        if os.path.exists(config_path):
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    config = json.load(f)
            except Exception:
                config = {}
        else:
            config = {}

        if "mcpServers" not in config:
            config["mcpServers"] = {}

        config["mcpServers"]["gh-pr-reviewer"] = {"command": mcp_executable}

        os.makedirs(config_dir, exist_ok=True)

        with open(config_path, "w", encoding="utf-8") as f:
            json.dump(config, f, indent=2)

        return {"success": True, "path": config_path, "command": mcp_executable}
    except Exception as e:
        return {"success": False, "error": f"Failed to write configuration: {str(e)}"}
