import tempfile
import unittest
from pathlib import Path

from linkedin_jobs_scraper import (
    TELEGRAM_PAGE_SIZE,
    build_telegram_keyboard,
    build_telegram_state,
    clear_previous_outputs,
    filter_jobs,
    parse_cards,
    render_telegram_jobs_page,
    title_matches_keyword,
)
from telegram_pager_bot import (
    auto_execute_limit,
    build_help_keyboard,
    build_kill_action,
    build_memory_markdown,
    build_indeed_links_message,
    build_sysinfo_message,
    can_auto_execute,
    command_is_disallowed,
    extract_json_object,
    format_help_text,
    help_pages,
    is_auto_command,
    is_auto_low_command,
    is_auto_medium_command,
    is_auto_off_command,
    is_auto_on_command,
    is_confirm_command,
    is_delete_command,
    is_indeed_command,
    is_job_command,
    is_memory_command,
    is_pending_command,
    is_send_command,
    parse_send_path,
    is_start_command,
    parse_clipboard_command,
    parse_findfile_pattern,
    parse_kill_target,
    parse_latest_path,
    parse_ls_path,
    parse_mkdir_path,
    parse_open_target,
    parse_copy_args,
    parse_move_args,
    parse_pwd_command,
    parse_processes_command,
    parse_read_path,
    parse_rename_args,
    parse_screenshot_command,
    parse_sysinfo_command,
    parse_tail_path,
    parse_tree_path,
    parse_zip_target,
    parse_download_request,
    render_help_page,
    resolve_action_id,
    risk_rank,
)


HTML = """
<li>
  <div class="base-search-card" data-entity-urn="urn:li:jobPosting:123">
    <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/123"></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">Senior Data Scientist</h3>
      <h4 class="base-search-card__subtitle">Example Corp</h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">New York, NY</span>
        <time class="job-search-card__listdate--new" datetime="2026-04-13">2 hours ago</time>
      </div>
    </div>
  </div>
</li>
<li>
  <div class="base-search-card" data-entity-urn="urn:li:jobPosting:456">
    <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/456"></a>
    <div class="base-search-card__info">
      <h3 class="base-search-card__title">Machine Learning Engineer</h3>
      <h4 class="base-search-card__subtitle">Other Corp</h4>
      <div class="base-search-card__metadata">
        <span class="job-search-card__location">Boston, MA</span>
        <time class="job-search-card__listdate--new" datetime="2026-04-13">1 hour ago</time>
      </div>
    </div>
  </div>
</li>
"""


class ScraperTests(unittest.TestCase):
    def test_parse_cards_extracts_fields(self):
        jobs = parse_cards(HTML, "Data Scientist")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].title, "Senior Data Scientist")
        self.assertEqual(jobs[0].company, "Example Corp")
        self.assertEqual(jobs[0].listed_date, "2026-04-13")
        self.assertEqual(jobs[0].job_id, "123")

    def test_title_matching(self):
        self.assertTrue(title_matches_keyword("Senior Data Scientist", "Data Scientist"))
        self.assertFalse(title_matches_keyword("Machine Learning Engineer", "Data Scientist"))

    def test_filter_jobs_respects_date_and_title(self):
        jobs = parse_cards(HTML, "Data Scientist")
        filtered = filter_jobs(jobs, "2026-04-13", strict_title_match=True)
        self.assertEqual(len(filtered), 1)
        self.assertEqual(filtered[0].job_id, "123")

    def test_keyboard_shows_next_button_on_first_page(self):
        keyboard = build_telegram_keyboard("state123", 0, 3)
        texts = [button["text"] for button in keyboard["inline_keyboard"][0]]
        self.assertEqual(texts, ["1/3", "Next"])

    def test_render_jobs_page_contains_page_metadata(self):
        jobs = parse_cards(HTML, "Data Scientist") * (TELEGRAM_PAGE_SIZE // 2 + 1)
        state = build_telegram_state(jobs, "2026-04-13", "United States", __import__("pathlib").Path("jobs.csv"))
        text, keyboard = render_telegram_jobs_page(state, "state123", 0)
        self.assertIn("Page 1/", text)
        self.assertIn("Total jobs:", text)
        self.assertEqual(keyboard["inline_keyboard"][0][-1]["text"], "Next")

    def test_clear_previous_outputs_only_removes_job_exports(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            (tmp_path / "linkedin_jobs_old.csv").write_text("csv", encoding="utf-8")
            (tmp_path / "linkedin_jobs_old.json").write_text("json", encoding="utf-8")
            (tmp_path / "keep.txt").write_text("keep", encoding="utf-8")
            clear_previous_outputs(tmp_path)
            self.assertFalse((tmp_path / "linkedin_jobs_old.csv").exists())
            self.assertFalse((tmp_path / "linkedin_jobs_old.json").exists())
            self.assertTrue((tmp_path / "keep.txt").exists())

    def test_bot_command_recognition(self):
        self.assertTrue(is_job_command("job"))
        self.assertTrue(is_job_command("/job"))
        self.assertTrue(is_start_command("/start"))
        self.assertTrue(is_start_command("menu"))
        self.assertTrue(is_indeed_command("indeed"))
        self.assertTrue(is_pending_command("/pending"))
        self.assertTrue(is_confirm_command("/confirm abc12345"))
        self.assertTrue(is_memory_command("/memory"))
        self.assertTrue(is_delete_command("delete"))
        self.assertTrue(is_auto_command("/auto"))
        self.assertTrue(is_auto_on_command("auto on"))
        self.assertTrue(is_auto_low_command("auto low"))
        self.assertTrue(is_auto_medium_command("auto medium"))
        self.assertTrue(is_auto_off_command("/auto off"))
        self.assertTrue(is_send_command("send D:\\file.txt"))
        self.assertFalse(is_job_command("jobs"))

    def test_indeed_links_message_contains_filters(self):
        message = build_indeed_links_message()
        self.assertIn("fromage=1", message)
        self.assertIn("sort=date", message)
        self.assertIn("Data Scientist", message)
        self.assertIn("Data Analyst", message)

    def test_extract_json_object(self):
        payload = extract_json_object('```json\n{"mode":"answer_only","answer":"ok"}\n```')
        self.assertEqual(payload["mode"], "answer_only")

    def test_command_blocklist(self):
        self.assertTrue(command_is_disallowed("shutdown /s /t 0"))
        self.assertFalse(command_is_disallowed("Get-ChildItem D:\\"))

    def test_resolve_action_id(self):
        actions = {"abc12345": {"summary": "x", "risk": "low"}}
        self.assertEqual(resolve_action_id("/confirm", actions), "abc12345")
        self.assertEqual(resolve_action_id("/confirm abc12345", actions), "abc12345")

    def test_help_text(self):
        self.assertIn("/confirm <id>", format_help_text())
        self.assertIn("screenshot", format_help_text())
        self.assertIn("findfile <name>", format_help_text())
        self.assertEqual(len(help_pages()), 3)

    def test_build_memory_markdown(self):
        markdown = build_memory_markdown(
            [
                {"role": "user", "text": "hello", "message_id": 1, "created_at": "2026-04-13T16:00:00"},
                {"role": "assistant", "text": "hi", "message_id": 2, "created_at": "2026-04-13T16:00:01"},
            ]
        )
        self.assertIn("# Telegram Bot Memory", markdown)
        self.assertIn("hello", markdown)
        self.assertIn("hi", markdown)

    def test_parse_send_path(self):
        self.assertEqual(parse_send_path("send D:\\demo.txt"), "D:\\demo.txt")

    def test_explicit_remote_command_parsers(self):
        self.assertEqual(parse_ls_path("ls D:\\New project"), "D:\\New project")
        self.assertEqual(parse_read_path("read D:\\New project\\README.md"), "D:\\New project\\README.md")
        self.assertEqual(parse_latest_path("latest D:\\New project\\output"), "D:\\New project\\output")
        self.assertEqual(parse_tail_path("tail D:\\New project\\logs\\telegram_pager.log"), "D:\\New project\\logs\\telegram_pager.log")
        self.assertEqual(parse_tree_path("tree D:\\New project"), "D:\\New project")
        self.assertEqual(parse_mkdir_path("mkdir D:\\New project\\tmp"), "D:\\New project\\tmp")
        self.assertEqual(parse_open_target("open https://example.com"), "https://example.com")
        self.assertEqual(parse_zip_target("zip D:\\New project\\output"), "D:\\New project\\output")
        self.assertEqual(parse_download_request("download https://example.com/file.txt D:\\Downloads\\file.txt"), "https://example.com/file.txt D:\\Downloads\\file.txt")
        self.assertEqual(parse_copy_args('copy "D:\\a.txt" "D:\\b.txt"'), ("D:\\a.txt", "D:\\b.txt"))
        self.assertEqual(parse_move_args('move "D:\\a.txt" "D:\\b.txt"'), ("D:\\a.txt", "D:\\b.txt"))
        self.assertEqual(parse_rename_args('rename "D:\\a.txt" "b.txt"'), ("D:\\a.txt", "b.txt"))
        self.assertTrue(parse_pwd_command("pwd"))
        self.assertEqual(parse_findfile_pattern("findfile 中英文简历.pdf"), "中英文简历.pdf")
        self.assertTrue(parse_clipboard_command("clipboard"))
        self.assertTrue(parse_sysinfo_command("系统信息"))
        self.assertTrue(parse_processes_command("ps"))
        self.assertTrue(parse_screenshot_command("截图"))
        self.assertEqual(parse_kill_target("kill 1234"), "1234")

    def test_build_kill_action_requires_confirmation(self):
        action = build_kill_action("4321")
        self.assertEqual(action.risk, "high")
        self.assertTrue(action.requires_confirmation)
        self.assertIn("4321", action.commands[0].command)

    def test_build_sysinfo_message(self):
        message = build_sysinfo_message()
        self.assertIn("Computer:", message)
        self.assertIn("System:", message)

    def test_help_page_rendering(self):
        text, keyboard = render_help_page(1)
        self.assertIn("GetjobUSBot help 2/3", text)
        texts = [button["text"] for button in keyboard["inline_keyboard"][0]]
        self.assertEqual(texts, ["Previous", "2/3", "Next"])

    def test_help_keyboard_first_page(self):
        keyboard = build_help_keyboard(0, 3)
        texts = [button["text"] for button in keyboard["inline_keyboard"][0]]
        self.assertEqual(texts, ["1/3", "Next"])

    def test_auto_execute_risk_threshold(self):
        settings = {"auto_execute_max_risk": "medium"}
        self.assertEqual(auto_execute_limit(settings), "medium")
        self.assertTrue(can_auto_execute(settings, "low"))
        self.assertTrue(can_auto_execute(settings, "medium"))
        self.assertFalse(can_auto_execute(settings, "high"))
        self.assertLess(risk_rank("low"), risk_rank("medium"))


if __name__ == "__main__":
    unittest.main()
