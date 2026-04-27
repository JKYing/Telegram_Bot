from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable
from urllib.parse import urlencode

import requests
from bs4 import BeautifulSoup


SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)
DEFAULT_KEYWORDS = ["Data Scientist", "Data Analyst"]


@dataclass
class JobPosting:
    keyword: str
    title: str
    company: str
    location: str
    listed_text: str
    listed_date: str
    url: str
    job_id: str


@dataclass
class TelegramConfig:
    bot_token: str
    chat_id: str


TELEGRAM_PAGE_SIZE = 8
BOT_STATE_DIRNAME = "bot_state"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Scrape LinkedIn public job results posted today for selected keywords."
    )
    parser.add_argument(
        "--keywords",
        nargs="+",
        default=DEFAULT_KEYWORDS,
        help="Keywords to search on LinkedIn Jobs.",
    )
    parser.add_argument(
        "--location",
        default="United States",
        help="LinkedIn job location filter.",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=5,
        help="How many pages to request per keyword. LinkedIn public pages usually return 25 jobs per page.",
    )
    parser.add_argument(
        "--delay-seconds",
        type=float,
        default=2.0,
        help="Delay between requests to reduce the chance of rate limiting.",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="Directory to write CSV and JSON files into.",
    )
    parser.add_argument(
        "--date",
        default=date.today().isoformat(),
        help="Target date in YYYY-MM-DD format. Defaults to today's local date.",
    )
    parser.add_argument(
        "--strict-title-match",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Keep only jobs whose title contains the searched keyword phrase.",
    )
    parser.add_argument(
        "--telegram-bot-token",
        default=None,
        help="Telegram bot token. Falls back to config.env if omitted.",
    )
    parser.add_argument(
        "--telegram-chat-id",
        default=None,
        help="Telegram chat id. Falls back to config.env if omitted.",
    )
    parser.add_argument(
        "--send-telegram",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Send a Telegram summary when bot token and chat id are available.",
    )
    return parser.parse_args()


def build_params(keyword: str, location: str, start: int) -> dict[str, str | int]:
    return {
        "keywords": keyword,
        "location": location,
        "f_TPR": "r86400",
        "start": start,
    }


def fetch_results(session: requests.Session, keyword: str, location: str, start: int) -> str:
    response = session.get(
        SEARCH_URL,
        params=build_params(keyword, location, start),
        timeout=30,
    )
    response.raise_for_status()
    return response.text


def clean_text(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.split())


def extract_job_id(card) -> str:
    entity_urn = card.get("data-entity-urn", "")
    if ":" in entity_urn:
        return entity_urn.rsplit(":", 1)[-1]
    return ""


def title_matches_keyword(title: str, keyword: str) -> bool:
    normalized_title = re.sub(r"\s+", " ", title.casefold()).strip()
    normalized_keyword = re.sub(r"\s+", " ", keyword.casefold()).strip()
    return normalized_keyword in normalized_title


def parse_cards(html: str, keyword: str) -> list[JobPosting]:
    soup = BeautifulSoup(html, "html.parser")
    cards = []

    for card in soup.select("div.base-search-card"):
        link = card.select_one("a.base-card__full-link")
        title = clean_text(card.select_one(".base-search-card__title").get_text(" ", strip=True) if card.select_one(".base-search-card__title") else "")
        company = clean_text(card.select_one(".base-search-card__subtitle").get_text(" ", strip=True) if card.select_one(".base-search-card__subtitle") else "")
        location = clean_text(card.select_one(".job-search-card__location").get_text(" ", strip=True) if card.select_one(".job-search-card__location") else "")
        time_node = card.select_one("time")
        listed_text = clean_text(time_node.get_text(" ", strip=True) if time_node else "")
        listed_date = clean_text(time_node.get("datetime") if time_node else "")
        url = clean_text(link.get("href") if link else "")
        cards.append(
            JobPosting(
                keyword=keyword,
                title=title,
                company=company,
                location=location,
                listed_text=listed_text,
                listed_date=listed_date,
                url=url,
                job_id=extract_job_id(card),
            )
        )

    return cards


def filter_jobs(
    jobs: Iterable[JobPosting],
    target_date: str,
    strict_title_match: bool,
) -> list[JobPosting]:
    filtered: list[JobPosting] = []
    seen: set[str] = set()

    for job in jobs:
        unique_key = job.job_id or job.url
        if not unique_key or unique_key in seen:
            continue
        if job.listed_date != target_date:
            continue
        if strict_title_match and not title_matches_keyword(job.title, job.keyword):
            continue
        seen.add(unique_key)
        filtered.append(job)

    return filtered


def scrape_jobs(
    keywords: list[str],
    location: str,
    max_pages: int,
    delay_seconds: float,
    target_date: str,
    strict_title_match: bool,
) -> list[JobPosting]:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})

    collected: list[JobPosting] = []

    for keyword in keywords:
        for page in range(max_pages):
            start = page * 25
            html = fetch_results(session, keyword, location, start)
            jobs = parse_cards(html, keyword)
            if not jobs:
                break

            current_batch = filter_jobs(jobs, target_date, strict_title_match)
            collected.extend(current_batch)

            if page < max_pages - 1:
                time.sleep(delay_seconds)

    return filter_jobs(collected, target_date, strict_title_match=False)


def ensure_output_dir(path: str) -> Path:
    output_dir = Path(path)
    output_dir.mkdir(parents=True, exist_ok=True)
    return output_dir


def clear_previous_outputs(output_dir: Path) -> None:
    for pattern in ("linkedin_jobs_*.csv", "linkedin_jobs_*.json"):
        for file_path in output_dir.glob(pattern):
            file_path.unlink(missing_ok=True)


def ensure_bot_state_dir(project_root: Path) -> Path:
    state_dir = project_root / BOT_STATE_DIRNAME
    state_dir.mkdir(parents=True, exist_ok=True)
    return state_dir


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


def resolve_telegram_config(project_root: Path, args: argparse.Namespace) -> TelegramConfig | None:
    env_values = load_env_file(project_root / "config.env")
    bot_token = args.telegram_bot_token or env_values.get("TELEGRAM_BOT_TOKEN", "")
    chat_id = args.telegram_chat_id or env_values.get("TELEGRAM_CHAT_ID", "")
    if not bot_token or not chat_id:
        return None
    return TelegramConfig(bot_token=bot_token, chat_id=chat_id)


def write_csv(output_path: Path, jobs: list[JobPosting]) -> None:
    with output_path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(asdict(jobs[0]).keys()) if jobs else list(JobPosting.__annotations__.keys()))
        writer.writeheader()
        for job in jobs:
            writer.writerow(asdict(job))


def write_json(output_path: Path, jobs: list[JobPosting], meta: dict[str, object]) -> None:
    payload = {
        "meta": meta,
        "jobs": [asdict(job) for job in jobs],
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def build_output_base(output_dir: Path, target_date: str) -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return output_dir / f"linkedin_jobs_{target_date}_{timestamp}"


def build_telegram_summary_message(
    jobs: list[JobPosting],
    target_date: str,
    location: str,
    csv_path: Path,
) -> str:
    lines = [
        f"LinkedIn jobs update for {target_date}",
        f"Location: {location}",
        f"Jobs found: {len(jobs)}",
        "",
    ]

    if not jobs:
        lines.append("No matching Data Scientist / Data Analyst jobs were found for today.")
    else:
        total_pages = max(1, (len(jobs) + TELEGRAM_PAGE_SIZE - 1) // TELEGRAM_PAGE_SIZE)
        lines.append(f"Telegram pages: {total_pages}")
        lines.append(f"Jobs per page: {TELEGRAM_PAGE_SIZE}")

    lines.extend(["", f"CSV file: {csv_path.name}"])
    return "\n".join(lines)


def build_telegram_state(
    jobs: list[JobPosting],
    target_date: str,
    location: str,
    csv_path: Path,
) -> dict[str, object]:
    return {
        "target_date": target_date,
        "location": location,
        "csv_file": csv_path.name,
        "page_size": TELEGRAM_PAGE_SIZE,
        "jobs": [asdict(job) for job in jobs],
    }


def save_telegram_state(project_root: Path, state: dict[str, object]) -> str:
    state_dir = ensure_bot_state_dir(project_root)
    state_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    state_path = state_dir / f"jobs_{state_id}.json"
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    (state_dir / "latest_state.txt").write_text(state_id, encoding="utf-8")
    return state_id


def load_telegram_state(project_root: Path, state_id: str) -> dict[str, object] | None:
    state_path = ensure_bot_state_dir(project_root) / f"jobs_{state_id}.json"
    if not state_path.exists():
        return None
    return json.loads(state_path.read_text(encoding="utf-8"))


def total_pages_for_jobs(jobs_count: int, page_size: int) -> int:
    return max(1, (jobs_count + page_size - 1) // page_size)


def build_page_callback_data(state_id: str, page_index: int) -> str:
    return f"jobs:{state_id}:{page_index}"


def build_telegram_keyboard(state_id: str, page_index: int, total_pages: int) -> dict[str, object]:
    buttons: list[dict[str, str]] = []
    if page_index > 0:
        buttons.append({"text": "Previous", "callback_data": build_page_callback_data(state_id, page_index - 1)})
    buttons.append({"text": f"{page_index + 1}/{total_pages}", "callback_data": "noop"})
    if page_index < total_pages - 1:
        buttons.append({"text": "Next", "callback_data": build_page_callback_data(state_id, page_index + 1)})
    return {"inline_keyboard": [buttons]}


def render_telegram_jobs_page(state: dict[str, object], state_id: str, page_index: int) -> tuple[str, dict[str, object]]:
    jobs = state.get("jobs", [])
    page_size = int(state.get("page_size", TELEGRAM_PAGE_SIZE))
    total_pages = total_pages_for_jobs(len(jobs), page_size)
    page_index = max(0, min(page_index, total_pages - 1))
    start = page_index * page_size
    end = start + page_size
    page_jobs = jobs[start:end]

    lines = [
        f"LinkedIn jobs for {state.get('target_date', '')}",
        f"Location: {state.get('location', '')}",
        f"Page {page_index + 1}/{total_pages}",
        f"Total jobs: {len(jobs)}",
        "",
    ]

    if not page_jobs:
        lines.append("No jobs available in this page.")
    else:
        for item_index, job in enumerate(page_jobs, start=start + 1):
            lines.append(
                f"{item_index}. {job['title']} | {job['company']} | {job['location']} | {job['listed_text']}"
            )
            lines.append(job["url"])
            lines.append("")

    lines.append(f"CSV file: {state.get('csv_file', '')}")
    return "\n".join(lines).strip(), build_telegram_keyboard(state_id, page_index, total_pages)


def send_telegram_message(config: TelegramConfig, message: str) -> int | None:
    response = requests.post(
        f"https://api.telegram.org/bot{config.bot_token}/sendMessage",
        data={
            "chat_id": config.chat_id,
            "text": message,
            "disable_web_page_preview": "true",
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("result", {}).get("message_id")


def send_telegram_paginated_jobs(
    config: TelegramConfig,
    state: dict[str, object],
    state_id: str,
) -> int | None:
    message, keyboard = render_telegram_jobs_page(state, state_id, page_index=0)
    response = requests.post(
        f"https://api.telegram.org/bot{config.bot_token}/sendMessage",
        data={
            "chat_id": config.chat_id,
            "text": message,
            "disable_web_page_preview": "true",
            "reply_markup": json.dumps(keyboard, ensure_ascii=False),
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("result", {}).get("message_id")


def send_telegram_document(config: TelegramConfig, file_path: Path, caption: str) -> int | None:
    with file_path.open("rb") as handle:
        response = requests.post(
            f"https://api.telegram.org/bot{config.bot_token}/sendDocument",
            data={
                "chat_id": config.chat_id,
                "caption": caption,
                "disable_content_type_detection": "true",
            },
            files={"document": (file_path.name, handle, "text/csv")},
            timeout=60,
        )
    response.raise_for_status()
    return response.json().get("result", {}).get("message_id")


def send_jobs_to_telegram(
    project_root: Path,
    telegram_config: TelegramConfig,
    jobs: list[JobPosting],
    target_date: str,
    location: str,
    csv_path: Path,
) -> list[int]:
    telegram_state = build_telegram_state(
        jobs,
        target_date,
        location,
        csv_path,
    )
    state_id = save_telegram_state(project_root, telegram_state)
    summary_message = build_telegram_summary_message(
        jobs,
        target_date,
        location,
        csv_path,
    )
    message_ids: list[int] = []
    summary_id = send_telegram_message(telegram_config, summary_message)
    if summary_id:
        message_ids.append(summary_id)
    page_id = send_telegram_paginated_jobs(telegram_config, telegram_state, state_id)
    if page_id:
        message_ids.append(page_id)
    document_id = send_telegram_document(
        telegram_config,
        csv_path,
        f"Full LinkedIn jobs CSV for {target_date}",
    )
    if document_id:
        message_ids.append(document_id)
    return message_ids


def run_scrape_workflow(
    *,
    project_root: Path,
    output_dir: Path,
    keywords: list[str],
    location: str,
    max_pages: int,
    delay_seconds: float,
    target_date: str,
    strict_title_match: bool,
) -> tuple[list[JobPosting], Path, Path]:
    clear_previous_outputs(output_dir)
    jobs = scrape_jobs(
        keywords=keywords,
        location=location,
        max_pages=max_pages,
        delay_seconds=delay_seconds,
        target_date=target_date,
        strict_title_match=strict_title_match,
    )

    output_base = build_output_base(output_dir, target_date)
    csv_path = output_base.with_suffix(".csv")
    json_path = output_base.with_suffix(".json")
    meta = {
        "target_date": target_date,
        "keywords": keywords,
        "location": location,
        "max_pages": max_pages,
        "strict_title_match": strict_title_match,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "search_url_example": f"{SEARCH_URL}?{urlencode(build_params(keywords[0], location, 0))}",
    }

    write_csv(csv_path, jobs)
    write_json(json_path, jobs, meta)
    return jobs, csv_path, json_path


def print_summary(jobs: list[JobPosting], csv_path: Path, json_path: Path, target_date: str) -> None:
    print(f"Target date: {target_date}")
    print(f"Jobs found: {len(jobs)}")
    print(f"CSV saved: {csv_path}")
    print(f"JSON saved: {json_path}")

    preview_count = min(10, len(jobs))
    for index, job in enumerate(jobs[:preview_count], start=1):
        print(f"{index}. {job.title} | {job.company} | {job.location} | {job.listed_text}")
        print(f"   {job.url}")


def validate_date(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise SystemExit(f"Invalid --date value '{value}'. Please use YYYY-MM-DD.") from exc


def main() -> int:
    args = parse_args()
    target_date = validate_date(args.date)
    project_root = Path(__file__).resolve().parent
    output_dir = ensure_output_dir(args.output_dir)

    try:
        jobs, csv_path, json_path = run_scrape_workflow(
            project_root=project_root,
            output_dir=output_dir,
            keywords=args.keywords,
            location=args.location,
            max_pages=args.max_pages,
            delay_seconds=args.delay_seconds,
            target_date=target_date,
            strict_title_match=args.strict_title_match,
        )
    except requests.RequestException as exc:
        print(f"Request failed: {exc}", file=sys.stderr)
        return 1
    print_summary(jobs, csv_path, json_path, target_date)

    telegram_config = resolve_telegram_config(project_root, args)
    if args.send_telegram:
        if telegram_config is None:
            print("Telegram skipped: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not configured.")
        else:
            try:
                send_jobs_to_telegram(
                    project_root=project_root,
                    telegram_config=telegram_config,
                    jobs=jobs,
                    target_date=target_date,
                    location=args.location,
                    csv_path=csv_path,
                )
                print("Telegram sent successfully.")
            except requests.RequestException as exc:
                print(f"Telegram send failed: {exc}", file=sys.stderr)
                return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
