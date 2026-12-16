"""Phase 0 — MCP connectivity checks for Divar MCP and Google's Gmail MCP.

For each server the script records, in reports/phase-0/phase-0-mcp-checks.csv:
  1. initialize     -> reachability, server name/version, protocol version, latency
  2. tools_list     -> available tools and their read-only / destructive hints
  3. auth_probe     -> whether the server advertises OAuth (RFC 9728 metadata) and its scopes
  4. oauth_scope    -> (Gmail only) log in and verify the token holds ONLY gmail.drafts.create
  5. smoke_call     -> one minimal, non-destructive real tool call

On any failure the raw server response (HTTP status, key headers, body / JSON-RPC
error / tool error text) is printed in full and stored in the CSV `error_response` column.

Usage:
  uv run scripts/check_mcp_servers.py --server divar
  uv run scripts/check_mcp_servers.py --server gmail
  uv run scripts/check_mcp_servers.py --server all
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
import httpx2
from dotenv import load_dotenv
from mcp import types
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

# ─────────────────────────────────────────────
# 1. Config & server profiles
# ─────────────────────────────────────────────
PROJECT_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT_ROOT / ".env")

REPORT_CSV = PROJECT_ROOT / "reports" / "phase-0" / "phase-0-mcp-checks.csv"
CLIENT_INFO = types.Implementation(name="gold-fx-phase0-check", version="0.1.0")
REQUEST_TIMEOUT_S = 30.0
CSV_CELL_LIMIT = 4000

GMAIL_DRAFT_SCOPE = "https://www.googleapis.com/auth/gmail.drafts.create"


def _env_path(name: str, default: str) -> Path:
    """Resolve a path from .env (relative paths are relative to the project root)."""
    path = Path(os.getenv(name, default))
    return path if path.is_absolute() else PROJECT_ROOT / path


def _find_gmail_client_file() -> Path:
    """GMAIL_OAUTH_CLIENT_FILE from .env, else the single client_secret_*.json in secrets/."""
    if os.getenv("GMAIL_OAUTH_CLIENT_FILE"):
        return _env_path("GMAIL_OAUTH_CLIENT_FILE", "")
    matches = sorted((PROJECT_ROOT / "secrets").glob("client_secret_*.json"))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected exactly one secrets/client_secret_*.json, found {len(matches)}. "
            "Set GMAIL_OAUTH_CLIENT_FILE in .env."
        )
    return matches[0]


@dataclass(frozen=True)
class ServerProfile:
    key: str
    url: str
    auth: str  # "none" | "google_oauth"
    smoke_tool: str
    smoke_args: dict[str, Any]
    validate: Callable[[types.CallToolResult], tuple[bool, str]]


# ─────────────────────────────────────────────
# 5. Result validation (referenced by the profiles)
# ─────────────────────────────────────────────
# Iranian mobile numbers in Latin or Persian digits, not embedded in longer digit runs
PHONE_PATTERN = re.compile(r"(?<![\d۰-۹])(?:(?:\+98|0098|0)?9\d{9}|(?:\+۹۸|۰۰۹۸|۰)?۹[۰-۹]{9})(?![\d۰-۹])")


def _result_text(result: types.CallToolResult) -> str:
    parts = [c.text for c in result.content if isinstance(c, types.TextContent)]
    if result.structured_content:
        parts.append(json.dumps(result.structured_content, ensure_ascii=False))
    return "\n".join(parts)


def validate_divar(result: types.CallToolResult) -> tuple[bool, str]:
    text = _result_text(result)
    if not text.strip():
        return False, "empty result"
    if PHONE_PATTERN.search(text):
        return False, "phone-number-like string found in result (must never be returned)"
    try:
        items = json.loads(text).get("items", [])
    except (json.JSONDecodeError, AttributeError):
        return False, "result is not the expected JSON object with 'items'"
    if not items:
        return False, "no listings returned"
    ad = items[0]
    if not str(ad.get("url", "")).startswith("https://divar.ir/v/") or "price_toman" not in ad:
        return False, "first listing lacks url or price_toman field"
    return True, (f"url={ad['url']}; asking_price_toman={ad['price_toman']}; "
                  f"placeholder={ad.get('price_is_placeholder')}; no_phone=yes")


def validate_gmail_draft(result: types.CallToolResult) -> tuple[bool, str]:
    data = result.structured_content or {}
    if not data:
        try:
            data = json.loads(_result_text(result))
        except json.JSONDecodeError:
            data = {}
    draft_id = data.get("id")
    if not draft_id:
        return False, "no draft id in result"
    return True, f"draft_id={draft_id}; delete it manually in Gmail (token cannot delete)"


PROFILES: dict[str, ServerProfile] = {
    "divar": ServerProfile(
        key="divar",
        url=os.getenv("DIVAR_MCP_URL", "https://divar-mcp.mmdju2.workers.dev/mcp"),
        auth="none",
        smoke_tool="search_ads",
        smoke_args={"query": "دستبند طلا", "city": "tehran", "limit": 1},
        validate=validate_divar,
    ),
    "gmail": ServerProfile(
        key="gmail",
        url=os.getenv("GMAIL_MCP_URL", "https://gmailmcp.googleapis.com/mcp/v1"),
        auth="google_oauth",
        smoke_tool="create_draft",
        smoke_args={
            "subject": "[phase0-check] Gmail MCP draft test",
            "body": "Automated Phase 0 connectivity check (draft creation only). Safe to delete.",
        },
        validate=validate_gmail_draft,
    ),
}


# ─────────────────────────────────────────────
# 2. HTTP capture — keeps the last raw server response for error reporting
# ─────────────────────────────────────────────
@dataclass
class HttpCapture:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: str = ""

    KEEP_HEADERS = ("content-type", "www-authenticate", "retry-after", "mcp-session-id")

    async def on_response(self, response: httpx2.Response) -> None:
        self.status = response.status_code
        self.headers = {k: v for k, v in response.headers.items() if k.lower() in self.KEEP_HEADERS}
        self.body = ""
        if response.status_code >= 400:
            await response.aread()
            self.body = response.text

    def reset(self) -> None:
        self.status, self.headers, self.body = None, {}, ""

    def describe(self) -> str:
        parts = [f"HTTP {self.status}"] if self.status else []
        parts += [f"{k}: {v}" for k, v in self.headers.items()]
        if self.body:
            parts.append(self.body)
        return "\n".join(parts)


# ─────────────────────────────────────────────
# 6. Reporting
# ─────────────────────────────────────────────
CSV_COLUMNS = [
    "run_id", "check_date_utc", "server", "endpoint", "transport", "step", "status",
    "http_status", "latency_ms", "server_version", "protocol_version", "tool_count",
    "tools", "auth_required", "scopes", "result_summary", "error_response",
]


@dataclass
class StepResult:
    step: str
    status: str  # pass | fail | skipped
    http_status: int | None = None
    latency_ms: int | None = None
    values: dict[str, Any] = field(default_factory=dict)
    error_response: str = ""


class Report:
    def __init__(self, profile: ServerProfile, run_id: str) -> None:
        self.profile = profile
        self.run_id = run_id
        self.rows: list[StepResult] = []

    def add(self, result: StepResult) -> StepResult:
        self.rows.append(result)
        icon = {"pass": "OK  ", "fail": "FAIL", "skipped": "SKIP"}[result.status]
        latency = f"{result.latency_ms} ms" if result.latency_ms is not None else ""
        detail = result.values.get("result_summary") or result.values.get("server_version") or ""
        print(f"  [{icon}] {result.step:<12} {latency:>9}  {detail}")
        if result.error_response:
            print("  ── server response ──────────────────────────")
            print("  " + result.error_response.replace("\n", "\n  "))
            print("  ─────────────────────────────────────────────")
        return result

    def skip_rest(self, steps: list[str], reason: str) -> None:
        for step in steps:
            self.add(StepResult(step, "skipped", values={"result_summary": reason}))

    def write_csv(self) -> None:
        REPORT_CSV.parent.mkdir(parents=True, exist_ok=True)
        new_file = not REPORT_CSV.exists()
        now = datetime.now(UTC).isoformat(timespec="seconds")
        with REPORT_CSV.open("a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
            if new_file:
                writer.writeheader()
            for r in self.rows:
                writer.writerow({
                    "run_id": self.run_id,
                    "check_date_utc": now,
                    "server": self.profile.key,
                    "endpoint": self.profile.url,
                    "transport": "streamable-http",
                    "step": r.step,
                    "status": r.status,
                    "http_status": r.http_status or "",
                    "latency_ms": r.latency_ms if r.latency_ms is not None else "",
                    **{k: r.values.get(k, "") for k in CSV_COLUMNS[9:16]},
                    "error_response": r.error_response[:CSV_CELL_LIMIT],
                })


# ─────────────────────────────────────────────
# 3. MCP checks
# ─────────────────────────────────────────────
STEPS = ["initialize", "tools_list", "auth_probe", "oauth_scope", "smoke_call"]


def _leaf_exception(exc: BaseException) -> BaseException:
    """Unwrap ExceptionGroups raised by the SDK's task groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _error_text(exc: BaseException, capture: HttpCapture) -> str:
    exc = _leaf_exception(exc)
    if isinstance(exc, MCPError):
        detail = f"JSON-RPC error {exc.code}: {exc.message}"
        if exc.data is not None:
            detail += f"\ndata: {json.dumps(exc.data, ensure_ascii=False, default=str)}"
    else:
        detail = f"{type(exc).__name__}: {exc}"
    raw = capture.describe()
    return f"{detail}\n{raw}" if raw else detail


async def timed_step(
    step: str, capture: HttpCapture, action: Callable[[], Awaitable[dict[str, Any]]]
) -> StepResult:
    """Run one check; on success return its values, on failure the raw server response."""
    capture.reset()
    start = time.perf_counter()
    try:
        values = await action()
        status = "fail" if values.pop("_failed", False) else "pass"
        error = values.pop("_error_response", "")
    except Exception as exc:  # noqa: BLE001 — every failure must be recorded, not raised
        values, status, error = {}, "fail", _error_text(exc, capture)
    latency = round((time.perf_counter() - start) * 1000)
    return StepResult(step, status, capture.status, latency, values, error)


async def check_initialize(session: ClientSession) -> dict[str, Any]:
    init = await session.initialize()
    return {
        "server_version": f"{init.server_info.name} {init.server_info.version}",
        "protocol_version": init.protocol_version,
        "result_summary": "reachable",
    }


async def check_tools_list(session: ClientSession, profile: ServerProfile) -> dict[str, Any]:
    tools = (await session.list_tools()).tools
    labels = []
    for tool in tools:
        hints = tool.annotations
        kind = "ro" if hints and hints.read_only_hint else ("destructive" if hints and hints.destructive_hint else "write")
        labels.append(f"{tool.name}({kind})")
    found = any(t.name == profile.smoke_tool for t in tools)
    values = {"tool_count": len(tools), "tools": "; ".join(labels),
              "result_summary": f"smoke tool '{profile.smoke_tool}' {'found' if found else 'MISSING'}"}
    if not found:
        values["_failed"] = True
    return values


async def check_auth_metadata(client: httpx2.AsyncClient, profile: ServerProfile) -> dict[str, Any]:
    """RFC 9728: GET /.well-known/oauth-protected-resource<endpoint-path>."""
    parts = urlsplit(profile.url)
    meta_url = f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{parts.path}"
    response = await client.get(meta_url)
    if response.status_code == 404:
        return {"auth_required": "no (no OAuth metadata)", "result_summary": "no RFC 9728 metadata"}
    if response.status_code != 200:
        return {"_failed": True, "_error_response": f"HTTP {response.status_code}\n{response.text}"}
    meta = response.json()
    servers = ", ".join(meta.get("authorization_servers", []))
    return {
        "auth_required": f"yes (OAuth 2.0 via {servers})",
        "scopes": f"supported: {len(meta.get('scopes_supported', []))} scopes",
        "result_summary": "OAuth protected resource",
    }


# ─────────────────────────────────────────────
# 4. Gmail OAuth (least privilege: gmail.drafts.create only)
# ─────────────────────────────────────────────
def load_or_login_gmail_credentials():  # -> google.oauth2.credentials.Credentials
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow

    token_file = _env_path("GMAIL_TOKEN_FILE", "secrets/gmail-token.json")
    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), [GMAIL_DRAFT_SCOPE])
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
    if not creds or not creds.valid:
        flow = InstalledAppFlow.from_client_secrets_file(str(_find_gmail_client_file()), [GMAIL_DRAFT_SCOPE])
        print("  Opening browser for Google login (scope: gmail.drafts.create only)...")
        creds = flow.run_local_server(port=0, open_browser=True)
    token_file.parent.mkdir(parents=True, exist_ok=True)
    token_file.write_text(creds.to_json(), encoding="utf-8")
    token_file.chmod(0o600)
    return creds


async def check_gmail_scope(session_client: httpx2.AsyncClient) -> dict[str, Any]:
    """Log in, ask Google which scopes the token really has, and refuse anything broader."""
    creds = await anyio.to_thread.run_sync(load_or_login_gmail_credentials)
    async with httpx2.AsyncClient(timeout=REQUEST_TIMEOUT_S) as plain:  # no capture: URL holds the token
        info = await plain.post("https://oauth2.googleapis.com/tokeninfo", data={"access_token": creds.token})
    if info.status_code != 200:
        return {"_failed": True, "_error_response": f"tokeninfo HTTP {info.status_code}\n{info.text}"}
    granted = set(info.json().get("scope", "").split())
    values = {"auth_required": "yes", "scopes": "granted: " + " ".join(sorted(granted))}
    if granted != {GMAIL_DRAFT_SCOPE}:
        values |= {"_failed": True, "result_summary": "token scope broader/different than drafts.create — stopped",
                   "_error_response": "Expected only gmail.drafts.create. Revoke access at "
                                     "https://myaccount.google.com/permissions, delete the token file, re-run."}
        return values
    session_client.headers["Authorization"] = f"Bearer {creds.token}"
    values["result_summary"] = "least-privilege scope verified"
    return values


async def run_smoke_call(session: ClientSession, profile: ServerProfile) -> dict[str, Any]:
    result = await session.call_tool(profile.smoke_tool, profile.smoke_args)
    if result.is_error:
        return {"_failed": True, "result_summary": f"{profile.smoke_tool} returned isError",
                "_error_response": _result_text(result)}
    ok, summary = profile.validate(result)
    values = {"result_summary": f"{profile.smoke_tool}: {summary}"}
    if not ok:
        values |= {"_failed": True, "_error_response": _result_text(result)}
    return values


async def check_server(profile: ServerProfile, run_id: str) -> bool:
    print(f"\n== {profile.key}  ({profile.url})")
    report = Report(profile, run_id)
    capture = HttpCapture()
    client = httpx2.AsyncClient(
        timeout=httpx2.Timeout(REQUEST_TIMEOUT_S), event_hooks={"response": [capture.on_response]}
    )
    try:
        async with (client,
                    streamable_http_client(profile.url, http_client=client) as (read, write),
                    ClientSession(read, write, read_timeout_seconds=REQUEST_TIMEOUT_S,
                                  client_info=CLIENT_INFO) as session):
                if report.add(await timed_step("initialize", capture, lambda: check_initialize(session))).status != "pass":
                    report.skip_rest(STEPS[1:], "initialize failed")
                    return False
                report.add(await timed_step("tools_list", capture, lambda: check_tools_list(session, profile)))
                report.add(await timed_step("auth_probe", capture, lambda: check_auth_metadata(client, profile)))

                if profile.auth == "google_oauth":
                    scope = report.add(await timed_step("oauth_scope", capture, lambda: check_gmail_scope(client)))
                    if scope.status != "pass":
                        report.skip_rest(["smoke_call"], "oauth_scope failed — no tool called")
                        return False
                else:
                    report.add(StepResult("oauth_scope", "skipped", values={"result_summary": "server needs no auth"}))

                report.add(await timed_step("smoke_call", capture, lambda: run_smoke_call(session, profile)))
    except Exception as exc:  # noqa: BLE001 — connection-level failure (DNS, TLS, transport)
        done = {r.step for r in report.rows}
        report.add(StepResult("connection", "fail", capture.status, error_response=_error_text(exc, capture)))
        report.skip_rest([s for s in STEPS if s not in done], "connection failed")
    finally:
        # Ctrl+C / cancellation is not an Exception: still mark the steps that never ran
        done = {r.step for r in report.rows}
        if missing := [s for s in STEPS if s not in done]:
            report.skip_rest(missing, "run interrupted before this step")
        report.write_csv()
    return all(r.status != "fail" for r in report.rows)


# ─────────────────────────────────────────────
# 7. CLI
# ─────────────────────────────────────────────
def main() -> int:
    parser = argparse.ArgumentParser(description="Phase 0 MCP connectivity checks")
    parser.add_argument("--server", choices=[*PROFILES, "all"], default="all")
    args = parser.parse_args()

    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    keys = list(PROFILES) if args.server == "all" else [args.server]
    results = {key: anyio.run(check_server, PROFILES[key], run_id) for key in keys}

    print(f"\nResults appended to {REPORT_CSV.relative_to(PROJECT_ROOT)} (run_id={run_id})")
    for key, ok in results.items():
        print(f"  {key}: {'PASS' if ok else 'FAIL'}")
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
