"""TDIA connector Action: pack the checked-out code, send it to TDIA, report the result.

Standard library only, and no TDIA engine code: the scan runs on TDIA's servers (DEC-201).
The packing follows the TDIA folder upload exactly (DEC-180): the folders the server lists
in `GET /api/v1/scans/sources` are left out wherever they appear, `.git` is not sent, and
the file count, unpacked size and archive size limits come from the same response.
"""

from __future__ import annotations

import io
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
import uuid
import zipfile

SEVERITIES = ["critical", "high", "medium", "low"]
TERMINAL = {"complete", "partial", "failed"}
MARKER = "<!-- tdia-scan-report -->"
USER_AGENT = "tdia-action/1"
POLL_SECONDS = 15
DEFAULT_URL = "https://tdia.athenaworks.com"


class ActionError(Exception):
    """Stops the Action with a message for the job log."""


class HttpError(ActionError):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip() or default


def call(method: str, url: str, *, token: str, body: bytes | None = None, ctype: str | None = None,
         service: str = "TDIA"):
    """One HTTP request. Every failure becomes an ActionError with a readable message."""
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", USER_AGENT)
    if ctype:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode(errors="replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("detail", detail) if isinstance(parsed, dict) else detail
        except ValueError:
            pass
        if not isinstance(detail, str):
            detail = json.dumps(detail)
        if detail.lstrip().startswith("<"):
            raise HttpError(exc.code, f"{url.split('/api/')[0]} answered {exc.code} with a web page, "
                            "not the TDIA API. Check the tdia-url input.") from None
        raise HttpError(exc.code, f"{service} answered {exc.code}: {detail.strip()[:500]}") from None
    except (urllib.error.URLError, socket.timeout, ConnectionError) as exc:
        reason = getattr(exc, "reason", exc)
        raise ActionError(f"Could not reach {service} at {url.split('/api/')[0]}: {reason}.") from None
    try:
        return json.loads(raw) if raw else {}
    except ValueError:
        raise ActionError(f"{service} sent an answer that is not JSON. Check the tdia-url input.") from None


def pack(root: str, upload: dict) -> tuple[bytes, list[dict], int, int]:
    """Zip the workspace the way the TDIA folder upload does.

    A folder named in `excluded_dirs` is left out wherever it appears and recorded under
    its outermost path with its file count. `.git` is never sent and, as in the browser,
    not listed (it has its own control there). Symbolic links are not sent: the server
    refuses them, and following one could send a file from outside the repository.
    Returns (archive, excluded folders, files sent, symbolic links left out).
    """
    skip = set(upload.get("excluded_dirs") or [])
    max_files = int(upload.get("max_files") or 50000)
    max_unpacked = int(float(upload.get("max_unpacked_mb") or 2048) * 1024 * 1024)
    max_archive = int(float(upload.get("max_upload_mb") or 200) * 1024 * 1024)

    files: list[tuple[str, str]] = []
    excluded: dict[str, int] = {}
    links = 0
    unpacked = 0
    for here, dirs, names in os.walk(root):
        rel_here = os.path.relpath(here, root)
        kept = []
        for d in sorted(dirs):
            full = os.path.join(here, d)
            path = d if rel_here == "." else f"{rel_here}/{d}".replace(os.sep, "/")
            if os.path.islink(full):
                links += 1
            elif d == ".git":
                continue
            elif d in skip:
                excluded[path] = sum(len(f) for _, _, f in os.walk(full))
            else:
                kept.append(d)
        dirs[:] = kept
        for name in sorted(names):
            full = os.path.join(here, name)
            if os.path.islink(full):
                links += 1
                continue
            if not os.path.isfile(full):
                continue
            files.append((full, os.path.relpath(full, root).replace(os.sep, "/")))
            unpacked += os.path.getsize(full)

    if not files:
        raise ActionError(
            "Nothing is left to scan after leaving out the excluded folders. "
            "Did the workflow run actions/checkout first?"
        )
    if len(files) > max_files:
        raise ActionError(
            f"This repository has {len(files):,} files after leaving out the excluded folders. "
            f"The limit is {max_files:,}."
        )
    if unpacked > max_unpacked:
        raise ActionError(
            f"This repository is {mb(unpacked)} after leaving out the excluded folders. "
            f"The limit is {mb(max_unpacked)}."
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for full, arcname in files:
            zf.write(full, arcname)
            if buf.tell() > max_archive:
                raise ActionError(f"The compressed repository is over the {mb(max_archive)} upload limit.")
    archive = buf.getvalue()
    if len(archive) > max_archive:
        raise ActionError(f"The compressed repository is over the {mb(max_archive)} upload limit.")
    by_size = sorted(excluded.items(), key=lambda kv: (-kv[1], kv[0]))
    return archive, [{"path": p, "file_count": n} for p, n in by_size], len(files), links


def mb(n: float) -> str:
    return f"{n / (1024 * 1024):.0f} MB"


def multipart(fields: dict[str, str], archive: bytes) -> tuple[bytes, str]:
    boundary = uuid.uuid4().hex
    parts = []
    for k, v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="archive"; filename="repo.zip"\r\n'
        "Content-Type: application/zip\r\n\r\n".encode()
        + archive
        + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def write_output(name: str, value) -> None:
    path = env("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def summary_text(scan_url: str, state: str, total: int, by_sev: dict[str, int],
                 sha: str = "", llm_note: str = "") -> str:
    rows = "\n".join(f"| {s.capitalize()} | {by_sev.get(s, 0)} |" for s in SEVERITIES)
    commit = f" for commit `{sha[:7]}`" if sha else ""
    lines = [
        MARKER,
        "### TDIA technical debt scan",
        "",
        f"**{total} findings**{commit}.",
        "",
        "| Severity | Findings |",
        "|---|---|",
        rows,
        "",
    ]
    if state == "partial":
        lines += ["Some checks did not finish, so this result may be incomplete.", ""]
    if llm_note:
        lines += [llm_note, ""]
    lines.append(f"[Open the full report in TDIA]({scan_url})")
    return "\n".join(lines) + "\n"


def llm_note(report: dict) -> str:
    mode = report.get("llm_mode") or "full"
    if mode == "full":
        return ""
    if mode == "not_configured":
        return ("The AI review did not run, because this workspace has no Anthropic key. "
                "Only the static checks ran.")
    if mode == "static_by_choice":
        return "The AI review is switched off for this workspace. Only the static checks ran."
    reason = report.get("llm_degraded_reason")
    return f"The AI review did not fully run{': ' + reason if reason else ''}."


def commit_sha() -> str:
    """The commit people pushed. On a pull request GITHUB_SHA is GitHub's temporary merge commit,
    which nobody recognizes, so the pull request's head commit is used instead."""
    event_path = env("GITHUB_EVENT_PATH")
    if event_path and os.path.exists(event_path):
        try:
            with open(event_path, encoding="utf-8") as fh:
                head = ((json.load(fh).get("pull_request") or {}).get("head") or {}).get("sha")
            if head:
                return str(head)
        except (OSError, ValueError, AttributeError):
            pass
    return env("GITHUB_SHA")


def post_pr_comment(body: str) -> None:
    """Post or update the one TDIA comment on the pull request. Never fails the job."""
    token = env("TDIA_GITHUB_TOKEN")
    event_path = env("GITHUB_EVENT_PATH")
    repo = env("GITHUB_REPOSITORY")
    if not (token and event_path and repo and os.path.exists(event_path)):
        return
    with open(event_path, encoding="utf-8") as fh:
        event = json.load(fh)
    number = (event.get("pull_request") or {}).get("number")
    if not number:
        return
    api_base = env("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    api = f"{api_base}/repos/{repo}/issues/{number}/comments"
    try:
        comments = call("GET", f"{api}?per_page=100", token=token, service="GitHub")
        mine = next((c for c in comments if MARKER in (c.get("body") or "")), None)
        payload = json.dumps({"body": body}).encode()
        if mine:
            call("PATCH", mine["url"], token=token, body=payload, ctype="application/json", service="GitHub")
        else:
            call("POST", api, token=token, body=payload, ctype="application/json", service="GitHub")
    except ActionError as exc:
        print(
            f"::warning::The pull request comment was not posted ({exc}). "
            "The workflow needs 'pull-requests: write'; pull requests from forks never have it."
        )


def wait_for_scan(base: str, key: str, scan_id: str, wait_minutes: float) -> dict:
    """Poll the scan until it ends. Network hiccups and server errors are retried until the deadline."""
    deadline = time.time() + wait_minutes * 60
    status: dict = {}
    said_paused = False
    while True:
        try:
            status = call("GET", f"{base}/api/v1/scans/{scan_id}", token=key)
        except HttpError as exc:
            if exc.code < 500 and exc.code != 429:
                raise
            print(f"Still waiting ({exc}).")
        except ActionError as exc:
            print(f"Still waiting ({exc}).")
        state = status.get("state")
        if state in TERMINAL:
            return status
        if state == "paused" and not said_paused:
            print("The scan is paused in TDIA and waits for someone to resume it.")
            said_paused = True
        if time.time() + POLL_SECONDS > deadline:
            raise ActionError(f"The scan did not finish within {wait_minutes:g} minutes.")
        time.sleep(POLL_SECONDS)


def failure_sentence(status: dict) -> str:
    """Why the scan failed, from the fields TDIA resolves for that (DEC-171)."""
    if status.get("failure_code") == "scan_stopped_by_user":
        return "The scan was stopped in TDIA."
    why = (status.get("failure_message") or "").strip().rstrip(".")
    text = f"The scan failed: {why}." if why else "The scan failed."
    remedy = (status.get("failure_remedy") or "").strip()
    return f"{text} {remedy}" if remedy else text


def run() -> int:
    key = env("TDIA_API_KEY")
    base = env("TDIA_URL", DEFAULT_URL).rstrip("/")
    if not key.startswith("tdia_"):
        raise ActionError(
            "The api-key input is missing or is not a TDIA API key (it starts with tdia_). "
            "Pull requests from forks do not receive repository secrets."
        )
    fail_on = env("TDIA_FAIL_ON").lower()
    if fail_on and fail_on not in SEVERITIES:
        raise ActionError(f"fail-on-severity must be one of {', '.join(SEVERITIES)}, or empty.")
    try:
        wait_minutes = float(env("TDIA_WAIT_MINUTES", "30"))
    except ValueError:
        raise ActionError("wait-minutes must be a number.") from None
    root = env("GITHUB_WORKSPACE", os.getcwd())
    repo_name = env("GITHUB_REPOSITORY", os.path.basename(os.path.abspath(root))).split("/")[-1] or "repository"

    try:
        upload = call("GET", f"{base}/api/v1/scans/sources", token=key).get("upload") or {}
    except HttpError as exc:
        if exc.code == 404:
            raise ActionError(f"{exc} Check the tdia-url input.") from None
        raise
    archive, excluded, file_count, links = pack(root, upload)
    left_out = ", ".join(f"{e['path']} ({e['file_count']})" for e in excluded) or "nothing"
    size = f"{len(archive) / 1024:.0f} KB" if len(archive) < 1024 * 1024 else mb(len(archive))
    print(f"Packed {file_count} files ({size} compressed). Left out: {left_out}.")
    if links:
        print(f"{links} symbolic link(s) were not sent.")

    body, ctype = multipart(
        {"folder_name": repo_name, "include_git": "false", "excluded": json.dumps(excluded)}, archive
    )
    created = call("POST", f"{base}/api/v1/scans/upload", token=key, body=body, ctype=ctype)
    scan_id = created.get("scan_id")
    if not scan_id:
        raise ActionError(f"TDIA did not start a scan: {json.dumps(created)[:300]}")
    scan_url = f"{base}/scans/{scan_id}/monitor"
    print(f"TDIA scan started: {scan_url}")
    write_output("scan-url", scan_url)

    try:
        status = wait_for_scan(base, key, scan_id, wait_minutes)
    except ActionError as exc:
        raise ActionError(f"{exc} See {scan_url}") from None
    state = status.get("state")
    if state == "failed":
        raise ActionError(f"{failure_sentence(status)} See {scan_url}")

    report = call("GET", f"{base}/api/v1/scans/{scan_id}/report", token=key)
    summary = report.get("summary") or {}
    by_sev = {str(k).lower(): int(v) for k, v in (summary.get("findings_by_severity") or {}).items()}
    total = int(summary.get("total_findings") or 0)
    write_output("findings", total)
    write_output("critical", by_sev.get("critical", 0))
    write_output("high", by_sev.get("high", 0))

    text = summary_text(scan_url, state, total, by_sev, commit_sha(), llm_note(report))
    if env("GITHUB_STEP_SUMMARY"):
        with open(env("GITHUB_STEP_SUMMARY"), "a", encoding="utf-8") as fh:
            fh.write(text)
    print(text.replace(MARKER + "\n", ""))
    if env("TDIA_PR_COMMENT", "true").lower() == "true":
        post_pr_comment(text)

    if fail_on:
        at_or_above = SEVERITIES[: SEVERITIES.index(fail_on) + 1]
        hits = sum(by_sev.get(s, 0) for s in at_or_above)
        if hits:
            print(f"::error::{hits} finding(s) at or above {fail_on}. See {scan_url}")
            return 1
    return 0


def main() -> None:
    try:
        code = run()
    except ActionError as exc:
        print(f"::error::{exc}")
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
