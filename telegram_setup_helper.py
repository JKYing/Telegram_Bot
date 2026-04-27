from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests


def load_env_file(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}

    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Help inspect Telegram bot info and recent chat updates."
    )
    parser.add_argument(
        "--bot-token",
        default=None,
        help="Telegram bot token. Falls back to config.env if omitted.",
    )
    parser.add_argument(
        "--mode",
        choices=["me", "updates"],
        default="updates",
        help="Use 'me' to verify the bot token, or 'updates' to find chat ids from recent messages.",
    )
    return parser.parse_args()


def resolve_bot_token(project_root: Path, cli_value: str | None) -> str:
    if cli_value:
        return cli_value
    env_values = load_env_file(project_root / "config.env")
    token = env_values.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise SystemExit("Missing TELEGRAM_BOT_TOKEN. Put it in config.env or pass --bot-token.")
    return token


def call_api(bot_token: str, method: str) -> dict:
    response = requests.get(
        f"https://api.telegram.org/bot{bot_token}/{method}",
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise SystemExit(f"Telegram API error: {payload}")
    return payload


def print_me(payload: dict) -> None:
    result = payload["result"]
    print("Bot token works.")
    print(f"Bot id: {result.get('id')}")
    print(f"Bot name: {result.get('first_name')}")
    print(f"Bot username: @{result.get('username')}")


def print_updates(payload: dict) -> None:
    results = payload.get("result", [])
    if not results:
        print("No recent updates found.")
        print("Open Telegram, search for your bot, press Start, and send it a message like hi.")
        print("Then run this helper again.")
        return

    print(f"Recent updates found: {len(results)}")
    print("")

    for index, item in enumerate(results, start=1):
        message = item.get("message") or item.get("channel_post") or {}
        chat = message.get("chat") or {}
        user = message.get("from") or {}
        text = message.get("text", "")
        print(f"{index}. chat_id: {chat.get('id')}")
        print(f"   chat_type: {chat.get('type')}")
        print(f"   chat_title: {chat.get('title') or chat.get('username') or chat.get('first_name')}")
        if user:
            print(f"   from: {user.get('first_name')} (@{user.get('username')})")
        if text:
            print(f"   message: {text}")
        print("")

    print("Use the chat_id you want in config.env as TELEGRAM_CHAT_ID.")


def main() -> int:
    args = parse_args()
    project_root = Path(__file__).resolve().parent
    bot_token = resolve_bot_token(project_root, args.bot_token)

    method = "getMe" if args.mode == "me" else "getUpdates"
    try:
        payload = call_api(bot_token, method)
    except requests.RequestException as exc:
        print(f"Request failed: {exc}", file=sys.stderr)
        return 1

    if args.mode == "me":
        print_me(payload)
    else:
        print_updates(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
