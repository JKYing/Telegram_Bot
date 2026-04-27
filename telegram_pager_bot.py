from __future__ import annotations

import json
import logging
import os
import platform
import re
import socket
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests
from openai import OpenAI
from openai import AuthenticationError as OpenAIAuthenticationError

from linkedin_jobs_scraper import (
    BOT_STATE_DIRNAME,
    DEFAULT_KEYWORDS,
    TelegramConfig,
    ensure_output_dir,
    load_env_file,
    load_telegram_state,
    render_telegram_jobs_page,
    run_scrape_workflow,
    send_jobs_to_telegram,
)


POLL_TIMEOUT_SECONDS = 30
LOG_DIRNAME = "logs"
LOG_FILENAME = "telegram_pager.log"
PENDING_FILENAME = "pending_actions.json"
TRANSCRIPT_FILENAME = "transcript.json"
SETTINGS_FILENAME = "settings.json"
MAX_OUTPUT_CHARS = 3000
MAX_CONTEXT_ENTRIES = 12
MAX_SEND_PATHS = 3
DEFAULT_MODEL = "gpt-5.2"
DEFAULT_WORKDIR = "D:\\"
MAX_COMMANDS = 4
DIRECT_TEXT_EXTENSIONS = {
    ".txt",
    ".md",
    ".py",
    ".json",
    ".csv",
    ".log",
    ".ps1",
    ".bat",
    ".cmd",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".xml",
    ".html",
    ".css",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
}
DISALLOWED_PATTERNS = (
    "format ",
    "shutdown",
    "stop-computer",
    "restart-computer",
    "remove-item c:\\",
    "remove-item d:\\",
    "del /f /s /q c:\\",
    "del /f /s /q d:\\",
    "rmdir /s /q c:\\",
    "rmdir /s /q d:\\",
)


@dataclass
class BotRuntimeConfig:
    telegram_bot_token: str
    telegram_chat_id: str
    openai_api_key: str
    openai_model: str
    openai_base_url: str
    default_workdir: str


@dataclass
class PlannedCommand:
    command: str
    workdir: str
    reason: str


@dataclass
class PlannedAction:
    action_id: str
    created_at: str
    user_request: str
    summary: str
    risk: str
    requires_confirmation: bool
    commands: list[PlannedCommand]
    send_paths: list[str]
    notes: str


@dataclass
class TranscriptEntry:
    role: str
    text: str
    message_id: int | None
    created_at: str


def ensure_log_dir(project_root: Path) -> Path:
    log_dir = project_root / LOG_DIRNAME
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def configure_logging(project_root: Path) -> Path:
    log_path = ensure_log_dir(project_root) / LOG_FILENAME
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
        force=True,
    )
    return log_path


def state_dir(project_root: Path) -> Path:
    path = project_root / BOT_STATE_DIRNAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def offset_file(project_root: Path) -> Path:
    return state_dir(project_root) / "telegram_offset.txt"


def pending_actions_file(project_root: Path) -> Path:
    return state_dir(project_root) / PENDING_FILENAME


def transcript_file(project_root: Path) -> Path:
    return state_dir(project_root) / TRANSCRIPT_FILENAME


def settings_file(project_root: Path) -> Path:
    return state_dir(project_root) / SETTINGS_FILENAME


def resolve_runtime_config(project_root: Path) -> BotRuntimeConfig:
    env_values = load_env_file(project_root / "config.env")
    bot_token = env_values.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = env_values.get("TELEGRAM_CHAT_ID", "")
    openai_api_key = env_values.get("OPENAI_API_KEY", "") or os.environ.get("OPENAI_API_KEY", "")
    openai_model = env_values.get("OPENAI_MODEL", DEFAULT_MODEL)
    openai_base_url = env_values.get("OPENAI_BASE_URL", "").strip()
    default_workdir = env_values.get("DEFAULT_WORKDIR", DEFAULT_WORKDIR)
    if not bot_token or not chat_id:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID in config.env.")
    if not openai_api_key:
        raise SystemExit("Missing OPENAI_API_KEY in config.env or environment.")
    return BotRuntimeConfig(
        telegram_bot_token=bot_token,
        telegram_chat_id=chat_id,
        openai_api_key=openai_api_key,
        openai_model=openai_model,
        openai_base_url=openai_base_url,
        default_workdir=default_workdir,
    )


def load_offset(project_root: Path) -> int | None:
    path = offset_file(project_root)
    if not path.exists():
        return None
    value = path.read_text(encoding="utf-8").strip()
    return int(value) if value else None


def save_offset(project_root: Path, offset: int) -> None:
    offset_file(project_root).write_text(str(offset), encoding="utf-8")


def load_pending_actions(project_root: Path) -> dict[str, dict[str, Any]]:
    path = pending_actions_file(project_root)
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def save_pending_actions(project_root: Path, actions: dict[str, dict[str, Any]]) -> None:
    pending_actions_file(project_root).write_text(
        json.dumps(actions, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def load_transcript(project_root: Path) -> list[dict[str, Any]]:
    path = transcript_file(project_root)
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def save_transcript(project_root: Path, entries: list[dict[str, Any]]) -> None:
    transcript_file(project_root).write_text(
        json.dumps(entries, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def record_transcript_entry(
    project_root: Path,
    role: str,
    text: str,
    message_id: int | None,
) -> None:
    entries = load_transcript(project_root)
    entries.append(
        asdict(
            TranscriptEntry(
                role=role,
                text=text,
                message_id=message_id,
                created_at=datetime.now().isoformat(timespec="seconds"),
            )
        )
    )
    save_transcript(project_root, entries)


def load_settings(project_root: Path) -> dict[str, Any]:
    path = settings_file(project_root)
    if not path.exists():
        return {"auto_execute_max_risk": "off"}
    settings = json.loads(path.read_text(encoding="utf-8"))
    if "auto_execute_max_risk" not in settings:
        settings["auto_execute_max_risk"] = "low" if settings.get("auto_execute_low_risk") else "off"
    return settings


def save_settings(project_root: Path, settings: dict[str, Any]) -> None:
    settings_file(project_root).write_text(
        json.dumps(settings, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def recent_context_text(project_root: Path, limit: int = MAX_CONTEXT_ENTRIES) -> str:
    entries = load_transcript(project_root)[-limit:]
    if not entries:
        return "No recent conversation context."
    lines: list[str] = []
    for entry in entries:
        lines.append(f"{entry['role']}: {entry['text']}")
    return "\n".join(lines)


def telegram_api(
    config: TelegramConfig,
    method: str,
    *,
    data: dict[str, object] | None = None,
) -> dict[str, Any]:
    response = requests.post(
        f"https://api.telegram.org/bot{config.bot_token}/{method}",
        data=data,
        timeout=POLL_TIMEOUT_SECONDS + 10,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error on {method}: {payload}")
    return payload


def get_updates(config: TelegramConfig, offset: int | None) -> list[dict[str, Any]]:
    data: dict[str, object] = {"timeout": POLL_TIMEOUT_SECONDS}
    if offset is not None:
        data["offset"] = offset
    payload = telegram_api(config, "getUpdates", data=data)
    return payload.get("result", [])


def answer_callback(config: TelegramConfig, callback_query_id: str, text: str = "") -> None:
    data: dict[str, object] = {"callback_query_id": callback_query_id}
    if text:
        data["text"] = text
    telegram_api(config, "answerCallbackQuery", data=data)


def edit_jobs_message(
    config: TelegramConfig,
    chat_id: int,
    message_id: int,
    text: str,
    keyboard: dict[str, object],
) -> None:
    telegram_api(
        config,
        "editMessageText",
        data={
            "chat_id": str(chat_id),
            "message_id": str(message_id),
            "text": text,
            "disable_web_page_preview": "true",
            "reply_markup": json.dumps(keyboard, ensure_ascii=False),
        },
    )


def send_text_message(
    config: TelegramConfig,
    chat_id: int | str,
    text: str,
    reply_markup: dict[str, object] | None = None,
) -> None:
    data: dict[str, object] = {
        "chat_id": str(chat_id),
        "text": text,
        "disable_web_page_preview": "true",
    }
    if reply_markup is not None:
        data["reply_markup"] = json.dumps(reply_markup, ensure_ascii=False)
    payload = telegram_api(config, "sendMessage", data=data)
    return payload.get("result", {}).get("message_id")


def send_document(config: TelegramConfig, chat_id: int | str, file_path: Path, caption: str = "") -> int | None:
    with file_path.open("rb") as handle:
        response = requests.post(
            f"https://api.telegram.org/bot{config.bot_token}/sendDocument",
            data={"chat_id": str(chat_id), "caption": caption},
            files={"document": (file_path.name, handle)},
            timeout=POLL_TIMEOUT_SECONDS + 10,
        )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error on sendDocument: {payload}")
    return payload.get("result", {}).get("message_id")


def delete_message(config: TelegramConfig, chat_id: int | str, message_id: int) -> bool:
    try:
        telegram_api(
            config,
            "deleteMessage",
            data={"chat_id": str(chat_id), "message_id": str(message_id)},
        )
        return True
    except Exception:
        logging.exception("Failed to delete message_id=%s", message_id)
        return False


def parse_callback_data(value: str) -> tuple[str, str, int] | None:
    parts = value.split(":")
    if len(parts) != 3:
        return None
    return parts[0], parts[1], int(parts[2])


def handle_callback_query(project_root: Path, config: TelegramConfig, callback_query: dict[str, Any]) -> None:
    callback_id = callback_query["id"]
    data = callback_query.get("data", "")

    if data == "noop":
        logging.info("Ignoring noop callback.")
        answer_callback(config, callback_id)
        return

    parsed = parse_callback_data(data)
    if parsed is None:
        logging.warning("Unknown callback action: %s", data)
        answer_callback(config, callback_id, "Unknown action.")
        return

    message = callback_query.get("message", {})
    chat = message.get("chat", {})
    message_id = message.get("message_id")
    chat_id = chat.get("id")

    if message_id is None or chat_id is None:
        logging.warning("Missing message context in callback query.")
        answer_callback(config, callback_id, "Missing message context.")
        return

    kind, state_id, page_index = parsed
    if kind == "jobs":
        state = load_telegram_state(project_root, state_id)
        if state is None:
            logging.warning("State file missing for callback: %s", state_id)
            answer_callback(config, callback_id, "This job list has expired. Run the scraper again.")
            return
        text, keyboard = render_telegram_jobs_page(state, state_id, page_index)
        try:
            edit_jobs_message(config, chat_id, message_id, text, keyboard)
            logging.info("Updated jobs page to state=%s page=%s chat=%s message=%s", state_id, page_index, chat_id, message_id)
        except RuntimeError as exc:
            if "message is not modified" not in str(exc):
                raise
        answer_callback(config, callback_id)
        return

    if kind == "help":
        text, keyboard = render_help_page(page_index)
        try:
            edit_jobs_message(config, chat_id, message_id, text, keyboard)
        except RuntimeError as exc:
            if "message is not modified" not in str(exc):
                raise
        answer_callback(config, callback_id)
        return

    logging.warning("Unknown callback kind: %s", kind)
    answer_callback(config, callback_id, "Unknown action.")


def normalize_message_text(message: dict[str, Any]) -> str:
    return (message.get("text") or "").strip()


def normalize_command_text(text: str) -> str:
    return text.strip().casefold()


def is_job_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"job", "/job", "/job@getjobusbot"}


def is_start_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"/start", "/start@getjobusbot", "/help", "/help@getjobusbot", "help", "menu", "/menu"}


def is_indeed_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"indeed", "/indeed", "/indeed@getjobusbot"}


def is_pending_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"pending", "/pending", "/pending@getjobusbot"}


def is_auto_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"auto", "/auto", "/auto@getjobusbot"}


def is_auto_on_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"auto on", "/auto on", "/auto_on", "/auto_on@getjobusbot"}


def is_auto_low_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"auto low", "/auto low", "/auto_low", "/auto_low@getjobusbot"}


def is_auto_medium_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"auto medium", "/auto medium", "/auto_medium", "/auto_medium@getjobusbot"}


def is_auto_off_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"auto off", "/auto off", "/auto_off", "/auto_off@getjobusbot"}


def is_delete_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"delete", "/delete", "/delete@getjobusbot"}


def is_memory_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized in {"memory", "/memory", "/memory@getjobusbot"}


def is_send_command(text: str) -> bool:
    normalized = normalize_command_text(text)
    return normalized.startswith("/send ") or normalized.startswith("send ")


def is_confirm_command(text: str) -> bool:
    return normalize_command_text(text).startswith("/confirm")


def is_cancel_command(text: str) -> bool:
    return normalize_command_text(text).startswith("/cancel")


def parse_prefixed_argument(text: str, *prefixes: str) -> str | None:
    stripped = text.strip()
    normalized = stripped.casefold()
    for prefix in prefixes:
        lowered_prefix = prefix.casefold()
        if normalized == lowered_prefix:
            return ""
        if normalized.startswith(lowered_prefix + " "):
            return stripped[len(prefix):].strip()
    return None


def parse_ls_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "ls", "/ls", "/ls@getjobusbot", "列表", "目录")


def parse_read_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "read", "/read", "/read@getjobusbot", "读取", "查看文件")


def parse_latest_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "latest", "/latest", "/latest@getjobusbot", "最新文件")


def parse_findfile_pattern(text: str) -> str | None:
    return parse_prefixed_argument(text, "findfile", "/findfile", "/findfile@getjobusbot", "找文件", "查找文件")


def parse_clipboard_command(text: str) -> bool:
    return normalize_command_text(text) in {"clipboard", "/clipboard", "/clipboard@getjobusbot", "剪贴板"}


def parse_sysinfo_command(text: str) -> bool:
    return normalize_command_text(text) in {"sysinfo", "/sysinfo", "/sysinfo@getjobusbot", "系统信息", "status", "/status"}


def parse_processes_command(text: str) -> bool:
    return normalize_command_text(text) in {"ps", "/ps", "/ps@getjobusbot", "processes", "/processes", "进程"}


def parse_screenshot_command(text: str) -> bool:
    return normalize_command_text(text) in {"screenshot", "/screenshot", "/screenshot@getjobusbot", "截图", "screen"}


def parse_kill_target(text: str) -> str | None:
    return parse_prefixed_argument(text, "kill", "/kill", "/kill@getjobusbot", "结束进程", "kill pid")


def parse_tail_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "tail", "/tail", "/tail@getjobusbot")


def parse_open_target(text: str) -> str | None:
    return parse_prefixed_argument(text, "open", "/open", "/open@getjobusbot")


def parse_zip_target(text: str) -> str | None:
    return parse_prefixed_argument(text, "zip", "/zip", "/zip@getjobusbot")


def parse_download_request(text: str) -> str | None:
    return parse_prefixed_argument(text, "download", "/download", "/download@getjobusbot")


def parse_pwd_command(text: str) -> bool:
    return normalize_command_text(text) in {"pwd", "/pwd", "/pwd@getjobusbot", "whereami"}


def parse_tree_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "tree", "/tree", "/tree@getjobusbot")


def parse_mkdir_path(text: str) -> str | None:
    return parse_prefixed_argument(text, "mkdir", "/mkdir", "/mkdir@getjobusbot")


def tokenize_command_payload(text: str) -> list[str]:
    matches = re.findall(r'"([^"]+)"|(\S+)', text)
    tokens: list[str] = []
    for quoted, plain in matches:
        tokens.append(quoted or plain)
    return tokens


def parse_two_path_command(text: str, *prefixes: str) -> tuple[str, str] | None:
    payload = parse_prefixed_argument(text, *prefixes)
    if payload is None:
        return None
    parts = tokenize_command_payload(payload)
    if len(parts) != 2:
        return "", ""
    return parts[0], parts[1]


def parse_copy_args(text: str) -> tuple[str, str] | None:
    return parse_two_path_command(text, "copy", "/copy", "/copy@getjobusbot")


def parse_move_args(text: str) -> tuple[str, str] | None:
    return parse_two_path_command(text, "move", "/move", "/move@getjobusbot")


def parse_rename_args(text: str) -> tuple[str, str] | None:
    return parse_two_path_command(text, "rename", "/rename", "/rename@getjobusbot", "ren", "/ren")


def build_indeed_search_url(keyword: str, location: str = "United States") -> str:
    return "https://www.indeed.com/jobs?" + urlencode(
        {
            "q": keyword,
            "l": location,
            "fromage": "1",
            "sort": "date",
        }
    )


def build_indeed_links_message() -> str:
    data_scientist_url = build_indeed_search_url("Data Scientist")
    data_analyst_url = build_indeed_search_url("Data Analyst")
    return "\n".join(
        [
            "Indeed links for the latest 24-hour jobs in the United States:",
            "",
            "Data Scientist",
            data_scientist_url,
            "",
            "Data Analyst",
            data_analyst_url,
        ]
    )


def help_pages() -> list[str]:
    return [
        "\n".join(
            [
                "GetjobUSBot help 1/3",
                "",
                "job or /job",
                "Fetch today's LinkedIn Data Scientist and Data Analyst jobs.",
                "",
                "indeed or /indeed",
                "Get Indeed search links filtered to the latest 24 hours.",
                "",
                "help or menu",
                "Open this paged help panel.",
                "",
                "/pending",
                "Show waiting actions.",
                "",
                "/confirm <id>",
                "Execute a pending action.",
                "",
                "/cancel <id>",
                "Discard a pending action.",
                "",
                "auto / auto low / auto on / auto medium / auto off",
                "Manage auto-execution for low or medium risk actions.",
            ]
        ),
        "\n".join(
            [
                "GetjobUSBot help 2/3",
                "",
                "pwd / tree <path>",
                "Show the default workdir or a folder tree.",
                "",
                "send <path>",
                "Send a local file from this computer to Telegram.",
                "",
                "ls <path>",
                "List files in a folder.",
                "",
                "read <path>",
                "Preview the first 120 lines of a text file.",
                "",
                "latest <path>",
                "Show the newest files in a folder.",
                "",
                "findfile <name>",
                "Search your user folders for a file name.",
                "",
                "tail <path>",
                "Read the last 80 lines of a text file.",
                "",
                "mkdir <path>",
                "Create a directory immediately.",
                "",
                "open <url-or-path>",
                "Open a URL, file, or folder on this PC.",
            ]
        ),
        "\n".join(
            [
                "GetjobUSBot help 3/3",
                "",
                "screenshot",
                "Capture the current screen and send it back.",
                "",
                "clipboard",
                "Read the current clipboard text.",
                "",
                "sysinfo",
                "Show computer name, user, Windows version, uptime, and IPv4 addresses.",
                "",
                "ps",
                "Show the top processes by CPU time.",
                "",
                "kill <pid>",
                "Queue a process-kill action that still requires /confirm.",
                "",
                'copy "src" "dst" / move "src" "dst"',
                "Queue file copy or move actions.",
                "",
                'rename "target" "new-name"',
                "Queue a rename action.",
                "",
                "zip <path>",
                "Queue a compressed archive action for a file or folder.",
                "",
                "download <url> [dest]",
                "Queue a download action that writes a file locally.",
                "",
                "memory / delete / natural language",
                "Export memory, clean tracked messages, or ask for a planned computer task.",
            ]
        ),
    ]


def build_help_keyboard(page_index: int, total_pages: int) -> dict[str, object]:
    buttons: list[dict[str, str]] = []
    if page_index > 0:
        buttons.append({"text": "Previous", "callback_data": f"help:menu:{page_index - 1}"})
    buttons.append({"text": f"{page_index + 1}/{total_pages}", "callback_data": "noop"})
    if page_index < total_pages - 1:
        buttons.append({"text": "Next", "callback_data": f"help:menu:{page_index + 1}"})
    return {"inline_keyboard": [buttons]}


def render_help_page(page_index: int = 0) -> tuple[str, dict[str, object]]:
    pages = help_pages()
    clamped = max(0, min(page_index, len(pages) - 1))
    return pages[clamped], build_help_keyboard(clamped, len(pages))


def risk_rank(risk: str) -> int:
    order = {"off": -1, "low": 0, "medium": 1, "high": 2}
    return order.get(risk.casefold(), 99)


def auto_execute_limit(settings: dict[str, Any]) -> str:
    return str(settings.get("auto_execute_max_risk", "off")).casefold()


def can_auto_execute(settings: dict[str, Any], risk: str) -> bool:
    return risk_rank(risk) <= risk_rank(auto_execute_limit(settings))


def format_help_text() -> str:
    return "\n\n".join(help_pages())
    return "\n".join(
        [
            "GetjobUSBot commands:",
            "",
            "job or /job",
            "Fetch today's LinkedIn Data Scientist and Data Analyst jobs.",
            "",
            "indeed or /indeed",
            "Get Indeed search links filtered to the latest 24 hours.",
            "",
            "You can also send a natural-language computer task.",
            "I will turn it into a local execution plan and wait for your confirmation.",
            "",
            "/pending",
            "Show waiting actions.",
            "",
            "/confirm <id>",
            "Execute a pending action.",
            "",
            "/cancel <id>",
            "Discard a pending action.",
            "",
            "auto / auto on / auto off",
            "Manage auto-execution for low-risk actions.",
            "",
            "memory or /memory",
            "Save tracked chat history to a Markdown file and send it back.",
            "",
            "send <path> or /send <path>",
            "Send a local file from this computer to Telegram.",
            "",
            "ls <path>",
            "List files in a folder. Example: ls D:\\New project",
            "",
            "read <path>",
            "Preview the first 120 lines of a text file.",
            "",
            "latest <path>",
            "Show the newest files in a folder.",
            "",
            "findfile <name>",
            "Search your user folders for a file name. Example: findfile 中英文简历.pdf",
            "",
            "screenshot",
            "Capture the current screen and send it back.",
            "",
            "clipboard",
            "Read the current clipboard text.",
            "",
            "sysinfo",
            "Show computer name, user, Windows version, uptime, and IPv4 addresses.",
            "",
            "ps",
            "Show the top processes by CPU time.",
            "",
            "kill <pid>",
            "Queue a process-kill action that still requires /confirm.",
            "",
            "delete or /delete",
            "Delete tracked Telegram messages and clear local chat memory.",
        ]
    )


def parse_command_id(text: str) -> str | None:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 2:
        return parts[1].strip()
    return None


def parse_send_path(text: str) -> str | None:
    parts = text.strip().split(maxsplit=1)
    if len(parts) == 2:
        return parts[1].strip().strip('"')
    return None


def truncate_text(value: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    if len(value) <= limit:
        return value
    return value[: limit - 40] + "\n\n[output truncated]"


def extract_json_object(raw_text: str) -> dict[str, Any]:
    stripped = raw_text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", stripped, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def command_is_disallowed(command: str) -> bool:
    lower = command.casefold()
    return any(pattern in lower for pattern in DISALLOWED_PATTERNS)


def resolve_local_path(runtime_config: BotRuntimeConfig, raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return Path(runtime_config.default_workdir) / path


def user_requested_file_delivery(text: str) -> bool:
    lowered = text.casefold()
    keywords = ["发给我", "发送给我", "传给我", "send me", "send it", "upload"]
    return any(keyword in lowered for keyword in keywords)


def extract_existing_paths_from_text(raw_text: str) -> list[str]:
    candidates: list[str] = []
    pattern = re.compile(r"[A-Za-z]:\\[^\r\n]+")
    for match in pattern.findall(raw_text):
        candidate = match.strip().strip('"')
        if Path(candidate).exists() and Path(candidate).is_file() and candidate not in candidates:
            candidates.append(candidate)
        if len(candidates) >= MAX_SEND_PATHS:
            break
    return candidates


def user_requested_file_delivery(text: str) -> bool:
    lowered = text.casefold()
    keywords = ["send me", "send it", "upload", "attach", "send back", "share with me"]
    return any(keyword in lowered for keyword in keywords)


def request_mentions_specific_file(text: str) -> bool:
    return bool(re.search(r"\.(pdf|doc|docx|png|jpg|jpeg|webp|csv|json|txt|md|zip)\b", text, re.IGNORECASE))


def powershell_literal(value: str) -> str:
    return value.replace("'", "''")


def quote_path(path: Path | str) -> str:
    return powershell_literal(str(path))


def is_text_previewable(path: Path) -> bool:
    return path.suffix.casefold() in DIRECT_TEXT_EXTENSIONS


def format_command_results(title: str, results: list[dict[str, Any]]) -> str:
    lines = [title, "", "Command results:"]
    for item in results:
        lines.append(f"- exit={item['returncode']} | {item['command']}")
        if item["stdout"]:
            lines.append(f"stdout:\n{item['stdout']}")
        if item["stderr"]:
            lines.append(f"stderr:\n{item['stderr']}")
    return truncate_text("\n".join(lines), 3500)


def send_and_record(project_root: Path, config: TelegramConfig, chat_id: int, text: str) -> None:
    message_id = send_text_message(config, chat_id, text)
    record_transcript_entry(project_root, "assistant", text, message_id)


def enqueue_action(project_root: Path, config: TelegramConfig, chat_id: int, action: PlannedAction) -> None:
    actions = load_pending_actions(project_root)
    actions[action.action_id] = {
        **asdict(action),
        "commands": [asdict(command) for command in action.commands],
    }
    save_pending_actions(project_root, actions)
    send_and_record(project_root, config, chat_id, format_pending_action(action))


def run_direct_commands(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    chat_id: int,
    title: str,
    commands: list[PlannedCommand],
    send_paths: list[str] | None = None,
) -> None:
    results: list[dict[str, Any]] = []
    for command in commands:
        result = run_powershell(command)
        results.append(result)
        if result["returncode"] != 0:
            break
    send_and_record(project_root, config, chat_id, format_command_results(title, results))
    for raw_path in send_paths or []:
        send_local_file(project_root, config, runtime_config, chat_id, raw_path)


def build_ls_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand]]:
    target_path = resolve_local_path(runtime_config, raw_path or runtime_config.default_workdir)
    command = PlannedCommand(
        command=(
            f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
            f"Get-ChildItem -LiteralPath '{quote_path(target_path)}' -Force | "
            "Sort-Object @{Expression='PSIsContainer';Descending=$true}, Name | "
            "Select-Object -First 60 Mode,Length,LastWriteTime,Name | "
            "Format-Table -AutoSize | Out-String -Width 220 "
            f"}} else {{ Write-Error 'Path not found: {quote_path(target_path)}' }}"
        ),
        workdir=str(target_path if target_path.is_dir() else target_path.parent),
        reason=f"List files in {target_path}.",
    )
    return f"Folder listing for {target_path}", [command]


def build_read_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand], list[str]]:
    target_path = resolve_local_path(runtime_config, raw_path)
    if target_path.exists() and target_path.is_file() and not is_text_previewable(target_path):
        return (f"{target_path.name} is not a text file preview. Sending it instead.", [], [str(target_path)])
    command = PlannedCommand(
        command=(
            f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
            f"Get-Content -LiteralPath '{quote_path(target_path)}' -TotalCount 120 "
            f"}} else {{ Write-Error 'File not found: {quote_path(target_path)}' }}"
        ),
        workdir=str(target_path.parent),
        reason=f"Preview the first lines of {target_path}.",
    )
    return f"File preview for {target_path}", [command], []


def build_latest_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand]]:
    target_path = resolve_local_path(runtime_config, raw_path or runtime_config.default_workdir)
    command = PlannedCommand(
        command=(
            f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
            f"Get-ChildItem -LiteralPath '{quote_path(target_path)}' -File -Recurse -ErrorAction SilentlyContinue | "
            "Sort-Object LastWriteTime -Descending | "
            "Select-Object -First 20 FullName,Length,LastWriteTime | "
            "Format-Table -AutoSize | Out-String -Width 220 "
            f"}} else {{ Write-Error 'Path not found: {quote_path(target_path)}' }}"
        ),
        workdir=str(target_path if target_path.is_dir() else target_path.parent),
        reason=f"Find newest files under {target_path}.",
    )
    return f"Latest files under {target_path}", [command]


def build_findfile_commands(pattern: str) -> tuple[str, list[PlannedCommand]]:
    search_roots = [Path.home()]
    default_drive_root = Path(DEFAULT_WORKDIR)
    if default_drive_root.exists() and default_drive_root not in search_roots:
        search_roots.append(default_drive_root)
    commands: list[PlannedCommand] = []
    for root in search_roots:
        commands.append(
            PlannedCommand(
                command=(
                    f"Get-ChildItem -Path '{quote_path(root)}' -File -Filter '{powershell_literal(pattern)}' "
                    "-Recurse -ErrorAction SilentlyContinue | "
                    "Select-Object -First 20 -ExpandProperty FullName"
                ),
                workdir=str(root),
                reason=f"Search for {pattern} under {root}.",
            )
        )
    return f"Search results for {pattern}", commands


def build_clipboard_commands(runtime_config: BotRuntimeConfig) -> tuple[str, list[PlannedCommand]]:
    return (
        "Clipboard contents",
        [
            PlannedCommand(
                command="Get-Clipboard -Raw",
                workdir=runtime_config.default_workdir,
                reason="Read clipboard text.",
            )
        ],
    )


def build_sysinfo_message() -> str:
    return (
        f"Computer: {socket.gethostname()}\n"
        f"User: {os.environ.get('USERNAME', 'unknown')}\n"
        f"System: {platform.system()} {platform.release()}\n"
        f"Version: {platform.version()}"
    )


def build_sysinfo_commands(runtime_config: BotRuntimeConfig) -> tuple[str, list[PlannedCommand]]:
    return (
        f"System information\n\n{build_sysinfo_message()}",
        [
            PlannedCommand(
                command=(
                    "$os = Get-CimInstance Win32_OperatingSystem; "
                    "$uptime = (Get-Date) - $os.LastBootUpTime; "
                    "$ips = Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | "
                    "Where-Object { $_.IPAddress -notlike '169.254*' -and $_.IPAddress -ne '127.0.0.1' } | "
                    "Select-Object -ExpandProperty IPAddress; "
                    "\"Last boot: $($os.LastBootUpTime)`nUptime: $([int]$uptime.TotalHours)h $($uptime.Minutes)m`nIPv4: $($ips -join ', ')\""
                ),
                workdir=runtime_config.default_workdir,
                reason="Collect local Windows status.",
            )
        ],
    )


def build_processes_commands(runtime_config: BotRuntimeConfig) -> tuple[str, list[PlannedCommand]]:
    return (
        "Top processes by CPU time",
        [
            PlannedCommand(
                command=(
                    "Get-Process | Sort-Object CPU -Descending | "
                    "Select-Object -First 20 ProcessName,Id,CPU,WS | "
                    "Format-Table -AutoSize | Out-String -Width 220"
                ),
                workdir=runtime_config.default_workdir,
                reason="List active processes.",
            )
        ],
    )


def next_screenshot_path(project_root: Path) -> Path:
    screenshot_dir = state_dir(project_root) / "screenshots"
    screenshot_dir.mkdir(parents=True, exist_ok=True)
    return screenshot_dir / f"screenshot_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"


def build_screenshot_commands(project_root: Path, runtime_config: BotRuntimeConfig) -> tuple[str, list[PlannedCommand], list[str]]:
    output_path = next_screenshot_path(project_root)
    command = PlannedCommand(
        command=(
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen; "
            "$bitmap = New-Object System.Drawing.Bitmap $bounds.Width, $bounds.Height; "
            "$graphics = [System.Drawing.Graphics]::FromImage($bitmap); "
            "$graphics.CopyFromScreen($bounds.X, $bounds.Y, 0, 0, $bitmap.Size); "
            f"$bitmap.Save('{quote_path(output_path)}', [System.Drawing.Imaging.ImageFormat]::Png); "
            "$graphics.Dispose(); "
            "$bitmap.Dispose(); "
            f"Write-Output '{quote_path(output_path)}'"
        ),
        workdir=runtime_config.default_workdir,
        reason="Capture the current screen.",
    )
    return ("Screenshot captured", [command], [str(output_path)])


def build_kill_action(pid_text: str) -> PlannedAction:
    pid = int(pid_text)
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Kill process {pid}",
        summary=f"Stop process {pid}",
        risk="high",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=f"Stop-Process -Id {pid} -Force",
                workdir=DEFAULT_WORKDIR,
                reason=f"Terminate process {pid}.",
            )
        ],
        send_paths=[],
        notes="This can close apps immediately. Confirm only if you are sure.",
    )


def build_tail_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand]]:
    target_path = resolve_local_path(runtime_config, raw_path)
    command = PlannedCommand(
        command=(
            f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
            f"Get-Content -LiteralPath '{quote_path(target_path)}' -Tail 80 "
            f"}} else {{ Write-Error 'File not found: {quote_path(target_path)}' }}"
        ),
        workdir=str(target_path.parent),
        reason=f"Read the last lines of {target_path}.",
    )
    return f"Tail of {target_path}", [command]


def build_open_commands(runtime_config: BotRuntimeConfig, target: str) -> tuple[str, list[PlannedCommand]]:
    if re.match(r"^https?://", target, re.IGNORECASE):
        command_text = f"Start-Process '{powershell_literal(target)}'"
        workdir = runtime_config.default_workdir
    else:
        resolved = resolve_local_path(runtime_config, target)
        command_text = f"Start-Process -LiteralPath '{quote_path(resolved)}'"
        workdir = str(resolved.parent if resolved.suffix else resolved)
    return (
        f"Opening {target}",
        [PlannedCommand(command=command_text, workdir=workdir, reason=f"Open {target}.")],
    )


def zip_output_path(target_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = target_path.name or target_path.drive.replace(":", "")
    return state_dir(target_path.parent if target_path.exists() else Path(DEFAULT_WORKDIR)) / f"{base_name}_{stamp}.zip"


def build_zip_action(project_root: Path, runtime_config: BotRuntimeConfig, raw_path: str) -> PlannedAction:
    target_path = resolve_local_path(runtime_config, raw_path)
    output_dir = state_dir(project_root) / "archives"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"{target_path.stem or target_path.name}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Zip {target_path}",
        summary=f"Compress {target_path.name} into a zip archive",
        risk="medium",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=(
                    f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
                    f"Compress-Archive -LiteralPath '{quote_path(target_path)}' -DestinationPath '{quote_path(output_path)}' -Force; "
                    f"Write-Output '{quote_path(output_path)}' "
                    f"}} else {{ Write-Error 'Path not found: {quote_path(target_path)}' }}"
                ),
                workdir=str(target_path.parent if target_path.parent else Path(DEFAULT_WORKDIR)),
                reason=f"Compress {target_path} into an archive.",
            )
        ],
        send_paths=[str(output_path)],
        notes="This writes a new archive file locally and then sends it back to Telegram.",
    )


def build_download_action(runtime_config: BotRuntimeConfig, request_text: str) -> PlannedAction:
    parts = request_text.split(maxsplit=1)
    url = parts[0].strip()
    destination = parts[1].strip() if len(parts) == 2 else ""
    if not re.match(r"^https?://", url, re.IGNORECASE):
        raise ValueError("Download URL must start with http:// or https://")
    target_path = resolve_local_path(runtime_config, destination) if destination else Path(runtime_config.default_workdir) / Path(url.split("/")[-1].split("?")[0] or "download.bin")
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Download {url}",
        summary=f"Download a file from {url}",
        risk="medium",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=(
                    f"Invoke-WebRequest -Uri '{powershell_literal(url)}' -OutFile '{quote_path(target_path)}'"
                ),
                workdir=str(target_path.parent),
                reason=f"Download {url} to {target_path}.",
            )
        ],
        send_paths=[str(target_path)],
        notes="This downloads a remote file onto this PC and then sends it back to Telegram.",
    )


def build_pwd_message(runtime_config: BotRuntimeConfig) -> str:
    return f"Default working directory: {runtime_config.default_workdir}"


def build_tree_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand]]:
    target_path = resolve_local_path(runtime_config, raw_path or runtime_config.default_workdir)
    command = PlannedCommand(
        command=(
            f"if (Test-Path -LiteralPath '{quote_path(target_path)}') {{ "
            f"tree '{quote_path(target_path)}' /F | Out-String -Width 220 "
            f"}} else {{ Write-Error 'Path not found: {quote_path(target_path)}' }}"
        ),
        workdir=str(target_path if target_path.is_dir() else target_path.parent),
        reason=f"Show directory tree for {target_path}.",
    )
    return f"Directory tree for {target_path}", [command]


def build_mkdir_commands(runtime_config: BotRuntimeConfig, raw_path: str) -> tuple[str, list[PlannedCommand]]:
    target_path = resolve_local_path(runtime_config, raw_path)
    command = PlannedCommand(
        command=(
            f"New-Item -ItemType Directory -Path '{quote_path(target_path)}' -Force | "
            "Select-Object FullName | Format-Table -HideTableHeaders | Out-String -Width 220"
        ),
        workdir=str(target_path.parent),
        reason=f"Create directory {target_path}.",
    )
    return f"Created directory {target_path}", [command]


def build_copy_action(runtime_config: BotRuntimeConfig, source: str, destination: str) -> PlannedAction:
    source_path = resolve_local_path(runtime_config, source)
    destination_path = resolve_local_path(runtime_config, destination)
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Copy {source_path} to {destination_path}",
        summary=f"Copy {source_path.name} to {destination_path}",
        risk="medium",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=f"Copy-Item -LiteralPath '{quote_path(source_path)}' -Destination '{quote_path(destination_path)}' -Recurse -Force",
                workdir=str(source_path.parent),
                reason=f"Copy {source_path} to {destination_path}.",
            )
        ],
        send_paths=[],
        notes="This copies files on the local machine.",
    )


def build_move_action(runtime_config: BotRuntimeConfig, source: str, destination: str) -> PlannedAction:
    source_path = resolve_local_path(runtime_config, source)
    destination_path = resolve_local_path(runtime_config, destination)
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Move {source_path} to {destination_path}",
        summary=f"Move {source_path.name} to {destination_path}",
        risk="high",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=f"Move-Item -LiteralPath '{quote_path(source_path)}' -Destination '{quote_path(destination_path)}' -Force",
                workdir=str(source_path.parent),
                reason=f"Move {source_path} to {destination_path}.",
            )
        ],
        send_paths=[],
        notes="This changes local files in place.",
    )


def build_rename_action(runtime_config: BotRuntimeConfig, target: str, new_name: str) -> PlannedAction:
    target_path = resolve_local_path(runtime_config, target)
    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=f"Rename {target_path} to {new_name}",
        summary=f"Rename {target_path.name} to {new_name}",
        risk="medium",
        requires_confirmation=True,
        commands=[
            PlannedCommand(
                command=f"Rename-Item -LiteralPath '{quote_path(target_path)}' -NewName '{powershell_literal(new_name)}' -Force",
                workdir=str(target_path.parent),
                reason=f"Rename {target_path} to {new_name}.",
            )
        ],
        send_paths=[],
        notes="This renames a local file or folder.",
    )


def send_local_file(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    chat_id: int,
    raw_path: str,
) -> None:
    target_path = resolve_local_path(runtime_config, raw_path)
    if not target_path.exists() or not target_path.is_file():
        final_text = f"File not found: {target_path}"
        message_id = send_text_message(config, chat_id, final_text)
        record_transcript_entry(project_root, "assistant", final_text, message_id)
        return
    message_id = send_document(config, chat_id, target_path, caption=f"Sent file: {target_path.name}")
    record_transcript_entry(project_root, "assistant", f"[sent file] {target_path}", message_id)


def make_openai_client(runtime_config: BotRuntimeConfig) -> OpenAI:
    client_kwargs: dict[str, str] = {"api_key": runtime_config.openai_api_key}
    if runtime_config.openai_base_url:
        client_kwargs["base_url"] = runtime_config.openai_base_url
    return OpenAI(**client_kwargs)


def plan_action(client: OpenAI, runtime_config: BotRuntimeConfig, project_root: Path, user_request: str) -> PlannedAction:
    system_prompt = f"""
You are a local computer operations planner for Windows PowerShell.
Turn the user's request into a cautious execution plan.
The Telegram user may speak casually in Chinese or English, for example:
- "打开 D盘的新项目"
- "下载这个链接到 D盘 output 里"
- "把桌面上的中英文简历.pdf 发给我"
- "帮我看看 logs 里最新的报错"
- "新建一个 demo 文件夹"
- "把 A 复制到 B"

Rules:
- Reply with JSON only.
- Schema:
  {{
    "mode": "answer_only" | "command_plan",
    "summary": string,
    "answer": string,
    "risk": "low" | "medium" | "high",
    "requires_confirmation": true,
    "notes": string,
    "commands": [
      {{
        "command": string,
        "workdir": string,
        "reason": string
      }}
    ],
    "send_paths": [string]
  }}
- Use at most {MAX_COMMANDS} commands.
- Assume the default working directory is {runtime_config.default_workdir}.
- Use PowerShell-native commands when possible.
- If the request is just a question, use mode "answer_only" and put the response in "answer".
- If the request implies changing files, running programs, installing packages, or anything system-affecting, use mode "command_plan".
- Use send_paths only for explicit local files that should be sent back to the Telegram user after execution.
- send_paths should contain concrete file paths, at most {MAX_SEND_PATHS}.
- Common assistant-style requests such as open/download/send/find/read/list/copy/move/rename/zip should be translated into direct local commands when possible.
- If the user asks to send a local file back to Telegram, prefer planning the file search/open steps and include the exact file in send_paths whenever you can infer it.
- Low risk means read-only inspection. Medium risk means controlled local changes like downloads, opening apps, creating folders, copying, renaming, zipping, or moving a file. High risk means destructive or app-killing changes.
- Plans may later auto-run depending on local settings, so classify risk carefully.
- Do not use destructive whole-system commands.
- Keep commands single-step and readable.
""".strip()

    response = client.responses.create(
        model=runtime_config.openai_model,
        input=(
            f"{system_prompt}\n\n"
            f"Recent context:\n{recent_context_text(project_root)}\n\n"
            f"User request:\n{user_request}"
        ),
    )
    payload = extract_json_object(response.output_text)

    if payload.get("mode") == "answer_only":
        return PlannedAction(
            action_id="",
            created_at="",
            user_request=user_request,
            summary=payload.get("summary") or "Answer",
            risk=payload.get("risk") or "low",
            requires_confirmation=False,
            commands=[],
            send_paths=[],
            notes=payload.get("answer") or payload.get("notes") or "",
        )

    commands: list[PlannedCommand] = []
    for item in payload.get("commands", [])[:MAX_COMMANDS]:
        command = PlannedCommand(
            command=str(item.get("command", "")).strip(),
            workdir=str(item.get("workdir", "")).strip() or runtime_config.default_workdir,
            reason=str(item.get("reason", "")).strip() or "Execute requested task.",
        )
        if command.command:
            commands.append(command)

    for command in commands:
        if command_is_disallowed(command.command):
            raise RuntimeError(f"Planner proposed a blocked command: {command.command}")

    send_paths = [str(item).strip() for item in payload.get("send_paths", [])[:MAX_SEND_PATHS] if str(item).strip()]

    return PlannedAction(
        action_id=uuid.uuid4().hex[:8],
        created_at=datetime.now().isoformat(timespec="seconds"),
        user_request=user_request,
        summary=str(payload.get("summary", "Planned action")).strip(),
        risk=str(payload.get("risk", "medium")).strip(),
        requires_confirmation=True,
        commands=commands,
        send_paths=send_paths,
        notes=str(payload.get("notes", "")).strip(),
    )


def format_pending_action(action: PlannedAction) -> str:
    lines = [
        f"Action ID: {action.action_id}",
        f"Summary: {action.summary}",
        f"Risk: {action.risk}",
        f"Requested at: {action.created_at}",
        "",
        "Planned commands:",
    ]
    for index, command in enumerate(action.commands, start=1):
        lines.append(f"{index}. {command.reason}")
        lines.append(f"   workdir: {command.workdir}")
        lines.append(f"   {command.command}")
    if action.send_paths:
        lines.extend(["", "Files to send after execution:"])
        for path in action.send_paths:
            lines.append(f"- {path}")
    if action.notes:
        lines.extend(["", f"Notes: {action.notes}"])
    lines.extend(
        [
            "",
            f"Reply with /confirm {action.action_id} to run this.",
            f"Reply with /cancel {action.action_id} to discard it.",
        ]
    )
    return "\n".join(lines)


def run_powershell(command: PlannedCommand) -> dict[str, Any]:
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", command.command],
        cwd=command.workdir,
        capture_output=True,
        text=True,
        timeout=300,
    )
    return {
        "command": command.command,
        "workdir": command.workdir,
        "returncode": completed.returncode,
        "stdout": truncate_text(completed.stdout),
        "stderr": truncate_text(completed.stderr),
    }


def summarize_execution(
    client: OpenAI,
    runtime_config: BotRuntimeConfig,
    user_request: str,
    results: list[dict[str, Any]],
) -> str:
    payload = json.dumps(results, ensure_ascii=False)
    response = client.responses.create(
        model=runtime_config.openai_model,
        input=(
            "Summarize these local command results for the Telegram user. "
            "Be concise, mention failures clearly, and include the most relevant output only.\n\n"
            f"Original request:\n{user_request}\n\nResults JSON:\n{payload}"
        ),
    )
    return response.output_text.strip()


def resolve_action_id(text: str, actions: dict[str, dict[str, Any]]) -> str | None:
    explicit = parse_command_id(text)
    if explicit:
        return explicit if explicit in actions else None
    if len(actions) == 1:
        return next(iter(actions))
    return None


def handle_pending(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    actions = load_pending_actions(project_root)
    if not actions:
        send_text_message(config, chat_id, "No pending actions.")
        return
    lines = ["Pending actions:"]
    for action_id, item in actions.items():
        lines.append(f"- {action_id} | {item['summary']} | risk={item['risk']}")
    message_id = send_text_message(config, chat_id, "\n".join(lines))
    record_transcript_entry(project_root, "assistant", "\n".join(lines), message_id)


def handle_auto_status(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    settings = load_settings(project_root)
    level = auto_execute_limit(settings)
    if level == "medium":
        status_text = "Auto execution is ON for low- and medium-risk plans. High-risk plans still require /confirm."
    elif level == "low":
        status_text = "Auto execution is ON for low-risk plans only."
    else:
        status_text = "Auto execution is OFF. All actions require /confirm."
    message_id = send_text_message(config, chat_id, status_text)
    record_transcript_entry(project_root, "assistant", status_text, message_id)


def handle_auto_on(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    settings = load_settings(project_root)
    settings["auto_execute_max_risk"] = "medium"
    save_settings(project_root, settings)
    final_text = "Auto execution is now ON for low- and medium-risk plans."
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)


def handle_auto_low(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    settings = load_settings(project_root)
    settings["auto_execute_max_risk"] = "low"
    save_settings(project_root, settings)
    final_text = "Auto execution is now limited to low-risk plans."
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)


def handle_auto_medium(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    settings = load_settings(project_root)
    settings["auto_execute_max_risk"] = "medium"
    save_settings(project_root, settings)
    final_text = "Auto execution is now enabled for low- and medium-risk plans."
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)


def handle_auto_off(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    settings = load_settings(project_root)
    settings["auto_execute_max_risk"] = "off"
    save_settings(project_root, settings)
    final_text = "Auto execution is now OFF."
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)


def handle_ls(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands = build_ls_commands(runtime_config, raw_path)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_read(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands, send_paths = build_read_commands(runtime_config, raw_path)
    if commands:
        run_direct_commands(project_root, config, runtime_config, chat_id, title, commands, send_paths)
        return
    send_and_record(project_root, config, chat_id, title)
    for path in send_paths:
        send_local_file(project_root, config, runtime_config, chat_id, path)


def handle_latest(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands = build_latest_commands(runtime_config, raw_path)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_findfile(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, pattern: str) -> None:
    title, commands = build_findfile_commands(pattern)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_clipboard(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int) -> None:
    title, commands = build_clipboard_commands(runtime_config)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_sysinfo(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int) -> None:
    title, commands = build_sysinfo_commands(runtime_config)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_processes(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int) -> None:
    title, commands = build_processes_commands(runtime_config)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_screenshot(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int) -> None:
    title, commands, send_paths = build_screenshot_commands(project_root, runtime_config)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands, send_paths)


def handle_kill(project_root: Path, config: TelegramConfig, chat_id: int, pid_text: str) -> None:
    try:
        action = build_kill_action(pid_text)
    except ValueError:
        send_and_record(project_root, config, chat_id, "Usage: kill <pid>")
        return
    enqueue_action(project_root, config, chat_id, action)


def handle_tail(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands = build_tail_commands(runtime_config, raw_path)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_open(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, target: str) -> None:
    title, commands = build_open_commands(runtime_config, target)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_zip(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    action = build_zip_action(project_root, runtime_config, raw_path)
    enqueue_action(project_root, config, chat_id, action)


def handle_download(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, request_text: str) -> None:
    try:
        action = build_download_action(runtime_config, request_text)
    except ValueError as exc:
        send_and_record(project_root, config, chat_id, str(exc))
        return
    enqueue_action(project_root, config, chat_id, action)


def handle_pwd(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int) -> None:
    send_and_record(project_root, config, chat_id, build_pwd_message(runtime_config))


def handle_tree(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands = build_tree_commands(runtime_config, raw_path)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_mkdir(project_root: Path, config: TelegramConfig, runtime_config: BotRuntimeConfig, chat_id: int, raw_path: str) -> None:
    title, commands = build_mkdir_commands(runtime_config, raw_path)
    run_direct_commands(project_root, config, runtime_config, chat_id, title, commands)


def handle_copy(project_root: Path, config: TelegramConfig, chat_id: int, runtime_config: BotRuntimeConfig, source: str, destination: str) -> None:
    enqueue_action(project_root, config, chat_id, build_copy_action(runtime_config, source, destination))


def handle_move(project_root: Path, config: TelegramConfig, chat_id: int, runtime_config: BotRuntimeConfig, source: str, destination: str) -> None:
    enqueue_action(project_root, config, chat_id, build_move_action(runtime_config, source, destination))


def handle_rename(project_root: Path, config: TelegramConfig, chat_id: int, runtime_config: BotRuntimeConfig, target: str, new_name: str) -> None:
    enqueue_action(project_root, config, chat_id, build_rename_action(runtime_config, target, new_name))


def handle_confirm(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    client: OpenAI,
    chat_id: int,
    text: str,
) -> None:
    actions = load_pending_actions(project_root)
    action_id = resolve_action_id(text, actions)
    if not action_id:
        send_text_message(config, chat_id, "No matching pending action. Use /pending to see available IDs.")
        return

    raw_action = actions.pop(action_id)
    save_pending_actions(project_root, actions)
    action = PlannedAction(
        action_id=raw_action["action_id"],
        created_at=raw_action["created_at"],
        user_request=raw_action["user_request"],
        summary=raw_action["summary"],
        risk=raw_action["risk"],
        requires_confirmation=raw_action["requires_confirmation"],
        commands=[PlannedCommand(**item) for item in raw_action["commands"]],
        send_paths=raw_action.get("send_paths", []),
        notes=raw_action["notes"],
    )

    message_id = send_text_message(config, chat_id, f"Executing action {action.action_id} now.")
    record_transcript_entry(project_root, "assistant", f"Executing action {action.action_id} now.", message_id)
    logging.info("Executing action %s", action.action_id)
    results: list[dict[str, Any]] = []
    for command in action.commands:
        result = run_powershell(command)
        results.append(result)
        if result["returncode"] != 0:
            break

    summary = summarize_execution(client, runtime_config, action.user_request, results)
    lines = [summary, "", "Command results:"]
    for item in results:
        lines.append(f"- exit={item['returncode']} | {item['command']}")
        if item["stdout"]:
            lines.append(f"stdout:\n{item['stdout']}")
        if item["stderr"]:
            lines.append(f"stderr:\n{item['stderr']}")
    final_text = truncate_text("\n".join(lines), 3500)
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)
    send_paths = list(action.send_paths)
    if not send_paths and (
        user_requested_file_delivery(action.user_request)
        or request_mentions_specific_file(action.user_request)
    ):
        combined_output = "\n".join(
            f"{item['stdout']}\n{item['stderr']}" for item in results if item.get("stdout") or item.get("stderr")
        )
        send_paths = extract_existing_paths_from_text(combined_output)
    for raw_path in send_paths:
        send_local_file(project_root, config, runtime_config, chat_id, raw_path)


def handle_cancel(project_root: Path, config: TelegramConfig, chat_id: int, text: str) -> None:
    actions = load_pending_actions(project_root)
    action_id = resolve_action_id(text, actions)
    if not action_id:
        send_text_message(config, chat_id, "No matching pending action. Use /pending to see available IDs.")
        return
    actions.pop(action_id, None)
    save_pending_actions(project_root, actions)
    final_text = f"Cancelled action {action_id}."
    message_id = send_text_message(config, chat_id, final_text)
    record_transcript_entry(project_root, "assistant", final_text, message_id)


def build_memory_markdown(entries: list[dict[str, Any]]) -> str:
    lines = ["# Telegram Bot Memory", ""]
    for entry in entries:
        lines.append(f"## {entry['role'].title()} | {entry['created_at']}")
        lines.append("")
        lines.append(entry["text"])
        lines.append("")
    return "\n".join(lines)


def handle_memory(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    entries = load_transcript(project_root)
    if not entries:
        message_id = send_text_message(config, chat_id, "No tracked conversation history yet.")
        record_transcript_entry(project_root, "assistant", "No tracked conversation history yet.", message_id)
        return

    memory_dir = state_dir(project_root) / "memories"
    memory_dir.mkdir(parents=True, exist_ok=True)
    memory_path = memory_dir / f"memory_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    memory_path.write_text(build_memory_markdown(entries), encoding="utf-8")
    caption = f"Saved memory: {memory_path.name}"
    message_id = send_document(config, chat_id, memory_path, caption=caption)
    record_transcript_entry(project_root, "assistant", f"[memory document] {memory_path}", message_id)


def handle_delete(project_root: Path, config: TelegramConfig, chat_id: int) -> None:
    entries = load_transcript(project_root)
    deleted_count = 0
    for entry in reversed(entries):
        message_id = entry.get("message_id")
        if message_id:
            if delete_message(config, chat_id, int(message_id)):
                deleted_count += 1

    save_transcript(project_root, [])
    save_pending_actions(project_root, {})
    logging.info("Cleared transcript and pending actions. Deleted %s tracked messages.", deleted_count)
    send_text_message(config, chat_id, f"Delete finished. Removed {deleted_count} tracked message(s).")


def handle_natural_language_request(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    client: OpenAI,
    chat_id: int,
    text: str,
) -> None:
    planning_text = "Planning your request now."
    message_id = send_text_message(config, chat_id, planning_text)
    record_transcript_entry(project_root, "assistant", planning_text, message_id)
    try:
        action = plan_action(client, runtime_config, project_root, text)
    except OpenAIAuthenticationError:
        final_text = "OpenAI API key is invalid. Please update OPENAI_API_KEY in config.env, then try again."
        message_id = send_text_message(config, chat_id, final_text)
        record_transcript_entry(project_root, "assistant", final_text, message_id)
        logging.exception("Invalid OpenAI API key.")
        return
    if not action.requires_confirmation and not action.commands:
        final_text = action.notes or action.summary
        message_id = send_text_message(config, chat_id, final_text)
        record_transcript_entry(project_root, "assistant", final_text, message_id)
        return

    settings = load_settings(project_root)
    if can_auto_execute(settings, action.risk):
        auto_text = (
            f"Auto execution is enabled for {auto_execute_limit(settings)} risk or below. Running action now.\n"
            f"Summary: {action.summary}"
        )
        message_id = send_text_message(config, chat_id, auto_text)
        record_transcript_entry(project_root, "assistant", auto_text, message_id)
        temp_actions = {
            action.action_id: {
                **asdict(action),
                "commands": [asdict(command) for command in action.commands],
            }
        }
        save_pending_actions(project_root, temp_actions)
        handle_confirm(project_root, config, runtime_config, client, chat_id, f"/confirm {action.action_id}")
        return

    actions = load_pending_actions(project_root)
    actions[action.action_id] = {
        **asdict(action),
        "commands": [asdict(command) for command in action.commands],
    }
    save_pending_actions(project_root, actions)
    action_text = format_pending_action(action)
    message_id = send_text_message(config, chat_id, action_text)
    record_transcript_entry(project_root, "assistant", action_text, message_id)


def handle_message(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    client: OpenAI,
    message: dict[str, Any],
) -> None:
    chat = message.get("chat", {})
    chat_id = chat.get("id")
    if chat_id is None or str(chat_id) != config.chat_id:
        return

    text = normalize_message_text(message)
    record_transcript_entry(project_root, "user", text, message.get("message_id"))
    logging.info("Received message chat=%s text=%s", chat_id, text)
    if is_start_command(text):
        help_text, keyboard = render_help_page(0)
        message_id = send_text_message(config, chat_id, help_text, reply_markup=keyboard)
        record_transcript_entry(project_root, "assistant", help_text, message_id)
        return

    if is_indeed_command(text):
        indeed_text = build_indeed_links_message()
        message_id = send_text_message(config, chat_id, indeed_text)
        record_transcript_entry(project_root, "assistant", indeed_text, message_id)
        logging.info("Sent Indeed links to chat=%s", chat_id)
        return

    if is_auto_on_command(text):
        handle_auto_on(project_root, config, chat_id)
        return

    if is_auto_low_command(text):
        handle_auto_low(project_root, config, chat_id)
        return

    if is_auto_medium_command(text):
        handle_auto_medium(project_root, config, chat_id)
        return

    if is_auto_off_command(text):
        handle_auto_off(project_root, config, chat_id)
        return

    if is_auto_command(text):
        handle_auto_status(project_root, config, chat_id)
        return

    if is_memory_command(text):
        handle_memory(project_root, config, chat_id)
        return

    ls_path = parse_ls_path(text)
    if ls_path is not None:
        handle_ls(project_root, config, runtime_config, chat_id, ls_path)
        return

    read_path = parse_read_path(text)
    if read_path is not None:
        if not read_path:
            send_and_record(project_root, config, chat_id, "Usage: read <path>")
            return
        handle_read(project_root, config, runtime_config, chat_id, read_path)
        return

    latest_path = parse_latest_path(text)
    if latest_path is not None:
        handle_latest(project_root, config, runtime_config, chat_id, latest_path)
        return

    findfile_pattern = parse_findfile_pattern(text)
    if findfile_pattern is not None:
        if not findfile_pattern:
            send_and_record(project_root, config, chat_id, "Usage: findfile <name>")
            return
        handle_findfile(project_root, config, runtime_config, chat_id, findfile_pattern)
        return

    if parse_clipboard_command(text):
        handle_clipboard(project_root, config, runtime_config, chat_id)
        return

    if parse_sysinfo_command(text):
        handle_sysinfo(project_root, config, runtime_config, chat_id)
        return

    if parse_processes_command(text):
        handle_processes(project_root, config, runtime_config, chat_id)
        return

    if parse_pwd_command(text):
        handle_pwd(project_root, config, runtime_config, chat_id)
        return

    tree_path = parse_tree_path(text)
    if tree_path is not None:
        handle_tree(project_root, config, runtime_config, chat_id, tree_path)
        return

    mkdir_path = parse_mkdir_path(text)
    if mkdir_path is not None:
        if not mkdir_path:
            send_and_record(project_root, config, chat_id, "Usage: mkdir <path>")
            return
        handle_mkdir(project_root, config, runtime_config, chat_id, mkdir_path)
        return

    if parse_screenshot_command(text):
        handle_screenshot(project_root, config, runtime_config, chat_id)
        return

    tail_path = parse_tail_path(text)
    if tail_path is not None:
        if not tail_path:
            send_and_record(project_root, config, chat_id, "Usage: tail <path>")
            return
        handle_tail(project_root, config, runtime_config, chat_id, tail_path)
        return

    open_target = parse_open_target(text)
    if open_target is not None:
        if not open_target:
            send_and_record(project_root, config, chat_id, "Usage: open <url-or-path>")
            return
        handle_open(project_root, config, runtime_config, chat_id, open_target)
        return

    zip_target = parse_zip_target(text)
    if zip_target is not None:
        if not zip_target:
            send_and_record(project_root, config, chat_id, "Usage: zip <path>")
            return
        handle_zip(project_root, config, runtime_config, chat_id, zip_target)
        return

    download_request = parse_download_request(text)
    if download_request is not None:
        if not download_request:
            send_and_record(project_root, config, chat_id, "Usage: download <url> [destination]")
            return
        handle_download(project_root, config, runtime_config, chat_id, download_request)
        return

    copy_args = parse_copy_args(text)
    if copy_args is not None:
        source, destination = copy_args
        if not source or not destination:
            send_and_record(project_root, config, chat_id, 'Usage: copy "source" "destination"')
            return
        handle_copy(project_root, config, chat_id, runtime_config, source, destination)
        return

    move_args = parse_move_args(text)
    if move_args is not None:
        source, destination = move_args
        if not source or not destination:
            send_and_record(project_root, config, chat_id, 'Usage: move "source" "destination"')
            return
        handle_move(project_root, config, chat_id, runtime_config, source, destination)
        return

    rename_args = parse_rename_args(text)
    if rename_args is not None:
        target, new_name = rename_args
        if not target or not new_name:
            send_and_record(project_root, config, chat_id, 'Usage: rename "target" "new-name"')
            return
        handle_rename(project_root, config, chat_id, runtime_config, target, new_name)
        return

    kill_target = parse_kill_target(text)
    if kill_target is not None:
        if not kill_target:
            send_and_record(project_root, config, chat_id, "Usage: kill <pid>")
            return
        handle_kill(project_root, config, chat_id, kill_target)
        return

    if is_send_command(text):
        raw_path = parse_send_path(text)
        if raw_path:
            send_local_file(project_root, config, runtime_config, chat_id, raw_path)
        else:
            final_text = "Usage: send <full-or-relative-file-path>"
            message_id = send_text_message(config, chat_id, final_text)
            record_transcript_entry(project_root, "assistant", final_text, message_id)
        return

    if is_delete_command(text):
        handle_delete(project_root, config, chat_id)
        return

    if is_job_command(text):
        status_text = "Fetching today's jobs. This may take around 10-30 seconds."
        message_id = send_text_message(config, chat_id, status_text)
        record_transcript_entry(project_root, "assistant", status_text, message_id)
        output_dir = ensure_output_dir(str(project_root / "output"))
        reply_config = TelegramConfig(bot_token=config.bot_token, chat_id=str(chat_id))

        try:
            jobs, csv_path, _ = run_scrape_workflow(
                project_root=project_root,
                output_dir=output_dir,
                keywords=DEFAULT_KEYWORDS,
                location="United States",
                max_pages=5,
                delay_seconds=2.0,
                target_date=date.today().isoformat(),
                strict_title_match=True,
            )
            message_ids = send_jobs_to_telegram(
                project_root=project_root,
                telegram_config=reply_config,
                jobs=jobs,
                target_date=date.today().isoformat(),
                location="United States",
                csv_path=csv_path,
            )
            record_transcript_entry(project_root, "assistant", "[linkedin jobs summary]", message_ids[0] if len(message_ids) > 0 else None)
            record_transcript_entry(project_root, "assistant", "[linkedin jobs page 1]", message_ids[1] if len(message_ids) > 1 else None)
            record_transcript_entry(project_root, "assistant", f"[linkedin jobs csv] {csv_path.name}", message_ids[2] if len(message_ids) > 2 else None)
            logging.info("Sent LinkedIn jobs to chat=%s count=%s", chat_id, len(jobs))
        except requests.RequestException as exc:
            logging.exception("Job fetch failed for chat=%s", chat_id)
            final_text = f"Job fetch failed: {exc}"
            message_id = send_text_message(config, chat_id, final_text)
            record_transcript_entry(project_root, "assistant", final_text, message_id)
        return

    if is_pending_command(text):
        handle_pending(project_root, config, chat_id)
        return

    if is_confirm_command(text):
        handle_confirm(project_root, config, runtime_config, client, chat_id, text)
        return

    if is_cancel_command(text):
        handle_cancel(project_root, config, chat_id, text)
        return

    handle_natural_language_request(project_root, config, runtime_config, client, chat_id, text)


def handle_update(
    project_root: Path,
    config: TelegramConfig,
    runtime_config: BotRuntimeConfig,
    client: OpenAI,
    update: dict[str, Any],
) -> None:
    message = update.get("message")
    if message:
        handle_message(project_root, config, runtime_config, client, message)

    callback_query = update.get("callback_query")
    if callback_query:
        handle_callback_query(project_root, config, callback_query)


def main() -> int:
    project_root = Path(__file__).resolve().parent
    log_path = configure_logging(project_root)
    runtime_config = resolve_runtime_config(project_root)
    config = TelegramConfig(
        bot_token=runtime_config.telegram_bot_token,
        chat_id=runtime_config.telegram_chat_id,
    )
    client = make_openai_client(runtime_config)
    logging.info("Telegram pager bot is running. Log file: %s", log_path)

    offset = load_offset(project_root)
    while True:
        try:
            updates = get_updates(config, offset)
            if updates:
                logging.info("Received %s Telegram update(s).", len(updates))
            for update in updates:
                offset = update["update_id"] + 1
                handle_update(project_root, config, runtime_config, client, update)
            if offset is not None:
                save_offset(project_root, offset)
        except requests.RequestException:
            logging.exception("Network error while polling Telegram.")
            time.sleep(5)
        except Exception:
            logging.exception("Bot error.")
            time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
