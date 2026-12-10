from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from muse_cli import cli, review, windows_vault


@unittest.skipUnless(os.name == "nt", "exercises Windows DPAPI and file locking")
class WindowsReviewTest(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.path = self.root / "MuseReview" / "profile.dpapi"
        self.thread = uuid4()
        self.source_env = {
            **os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "src"),
            "MUSE_CLI_DEMO": "0",
        }
        browser = patch.object(cli.browsers, "read_cookies", side_effect=AssertionError("browser accessed"))
        browser.start()
        self.addCleanup(browser.stop)

    def enroll_fixture(self, *, gateway: MagicMock | None = None) -> None:
        if gateway is None:
            gateway = MagicMock()
            gateway.call_json.return_value = {
                "sessions": [{"session_id": str(self.thread), "is_thread": True}]
            }
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stderr, "isatty", return_value=True),
            patch.object(review.getpass, "getpass", return_value="SYNTHETIC_ONLY"),
            patch.object(cli, "fresh_gateway", return_value=gateway) as connect,
            patch.object(cli, "CONFIG_DIR", str(self.root / "legacy")),
            patch.object(cli, "cmd_auth_export", side_effect=AssertionError("browser export")),
        ):
            review.setup(self.path, self.thread)
        connect.assert_called_once_with("hatch_sess=SYNTHETIC_ONLY", cache=False)
        gateway.call_json.assert_called_once_with("sessions.list")
        gateway._open.assert_not_called()
        gateway.close.assert_called_once()

    def test_profile_is_only_ciphertext_and_another_process_can_read_it(self) -> None:
        self.enroll_fixture()
        self.assertFalse((self.root / "legacy").exists())
        self.assertEqual({p.suffix for p in self.path.parent.iterdir()}, {".lock", ".dpapi"})
        self.assertNotIn(b"SYNTHETIC_ONLY", self.path.read_bytes())
        result = subprocess.run(
            [sys.executable, "-c",
             "import json,sys; from pathlib import Path; from muse_cli.windows_vault import read_profile; "
             "print(json.loads(read_profile(Path(sys.argv[1])))['thread'])", str(self.path)],
            capture_output=True, text=True, check=True, env=self.source_env,
        )
        self.assertEqual(result.stdout.strip(), str(self.thread))
        old_blob = self.path.read_bytes()
        with patch.object(windows_vault.os, "replace", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                windows_vault.save_profile(self.path, b"replacement")
        self.assertEqual(self.path.read_bytes(), old_blob)
        self.assertEqual(len(list(self.path.parent.iterdir())), 2)

    def test_profile_location_does_not_follow_caller_localappdata(self) -> None:
        expected = review.profile_path()
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.root)}):
            self.assertEqual(review.profile_path(), expected)
        self.assertEqual(expected.parent.parent, windows_vault._user_profile_directory() / "AppData" / "Local")

    def test_redirected_profile_fails_before_io(self) -> None:
        with patch.object(windows_vault, "_user_profile_directory", return_value=self.root):
            with self.assertRaises(OSError):
                review.profile_path()
        with self.assertRaises(OSError):
            windows_vault.check_local_path(Path(r"\\invalid.example\fixture\profile.dpapi"))

    def test_directory_junction_rejected(self) -> None:
        target = self.root / "fixture"
        target.mkdir()
        junction = self.path.parent
        subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(junction), str(target)],
                       check=True, capture_output=True)
        try:
            with self.assertRaises(OSError):
                windows_vault.check_local_path(self.path)
            self.assertEqual(list(target.iterdir()), [])
        finally:
            junction.rmdir()

    def test_enrollment_failures_preserve_previous_profile(self) -> None:
        self.enroll_fixture()
        original = self.path.read_bytes()
        for result in (
            {"sessions": []}, {"sessions": [{"session_id": str(uuid4()), "is_thread": True}]},
            {"sessions": [{"session_id": str(self.thread), "is_thread": False}]},
            {"sessions": [{"session_id": str(self.thread), "is_thread": "false"}]},
            RuntimeError("fixture service failure"),
        ):
            gateway = MagicMock()
            if isinstance(result, Exception):
                gateway.call_json.side_effect = result
            else:
                gateway.call_json.return_value = result
            with self.subTest(result=result), self.assertRaises((RuntimeError, review.ReviewError)):
                self.enroll_fixture(gateway=gateway)
            self.assertEqual(self.path.read_bytes(), original)
            gateway._open.assert_not_called()
            gateway.close.assert_called_once()

    def test_only_one_session_value_accepted(self) -> None:
        for value in ("", "value; other=value", "value\nnext", "a" * 8193):
            with self.subTest(length=len(value)), self.assertRaises(review.ReviewError):
                review.session_header(value)

    def test_unverified_or_invalid_profile_rejected_before_connect(self) -> None:
        self.enroll_fixture()
        profile = json.loads(windows_vault.read_profile(self.path))
        for field in ("version", "node", "session", "thread"):
            damaged = dict(profile)
            damaged[field] = ""
            windows_vault.save_profile(self.path, json.dumps(damaged).encode())
            with self.subTest(field=field), patch.object(cli, "fresh_gateway") as connect:
                with self.assertRaises((ValueError, review.ReviewError)):
                    review.ask(self.path, "test", 1)
                connect.assert_not_called()

    def test_plaintext_and_corruption_fail_before_network(self) -> None:
        self.enroll_fixture()
        original = self.path.read_bytes()
        for invalid in [b'{"session":"SYNTHETIC_ONLY"}', original[:-8]]:
            with self.subTest(size=len(invalid)), patch.object(cli, "fresh_gateway") as connect:
                self.path.write_bytes(invalid)
                with self.assertRaises(OSError):
                    review.ask(self.path, "test", 1)
                connect.assert_not_called()

    def test_concurrent_request_refused_and_lock_released(self) -> None:
        self.enroll_fixture()
        with review.exclusive_use(self.path), self.assertRaises(review.ReviewError):
            with review.exclusive_use(self.path):
                self.fail("a second worker acquired the lock")
        with review.exclusive_use(self.path):
            pass

    def test_review_sends_only_to_bound_chat_without_token_cache(self) -> None:
        self.enroll_fixture()
        gateway = MagicMock()
        event = {"seq": 2, "event_name": "message.assistant",
                 "payload": {"role": "assistant", "display_text": "fixture reply",
                             "status": "completed", "reply_to_message_id": "user-1"}}
        partial = {**event, "seq": 1, "payload": {**event["payload"], "status": "in_progress",
                                                  "display_text": "partial"}}
        gateway.call_json.side_effect = [{"chat_events": []}, {"chat_events": [partial, event]}]
        with (
            patch.object(cli, "fetch_session_info", return_value={"vm_id": "fixture"}),
            patch.object(cli, "fetch_access_token", return_value="synthetic-access"),
            patch.object(cli, "fetch_hatch_token", return_value="synthetic-gateway"),
            patch.object(cli, "Gateway", return_value=gateway),
            patch.object(cli, "_cached_tokens", side_effect=AssertionError("cache read")),
            patch.object(cli, "_save_tokens", side_effect=AssertionError("cache write")),
            patch.object(cli, "load_config", side_effect=AssertionError("legacy configuration")),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(review.ask(self.path, "review this diff", 1), 0)
        self.assertEqual(json.loads(output.getvalue()), {
            "thread": str(self.thread), "status": "answered", "text": "fixture reply",
        })
        gateway._open.assert_called_once()
        self.assertEqual(gateway._open.call_args.args, ("chat.stream",))
        self.assertEqual(gateway._open.call_args.kwargs["body"]["session_id"], str(self.thread))
        self.assertEqual(gateway._open.call_args.kwargs["body"]["capabilities"], {})
        for call in gateway.call_json.call_args_list:
            self.assertEqual(call.args, ("chat.history",))
            self.assertEqual(call.kwargs["body"]["session_id"], str(self.thread))
        gateway.close.assert_called_once()

    def test_timeout_has_no_answer_and_never_resends(self) -> None:
        self.enroll_fixture()
        gateway = MagicMock()
        gateway.call_json.return_value = {"chat_events": []}
        with (
            patch.object(cli, "fresh_gateway", return_value=gateway),
            patch.object(cli.time, "time", side_effect=[0, 0.2, 1.2]),
            patch.object(cli.time, "sleep"),
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(review.ask(self.path, "fixture", 1), 4)
        self.assertEqual(json.loads(output.getvalue())["status"], "unconfirmed")
        gateway._open.assert_called_once()
        self.assertEqual(gateway._open.call_args.args, ("chat.stream",))
        self.assertEqual(gateway.call_json.call_count, 2)
        gateway.close.assert_called_once()

    def test_rejected_commands_do_not_open_profile(self) -> None:
        for args in (["raw"], ["approvals"], ["tui"], ["update"], ["ask", "--download", "."],
                     ["ask", "--thread", str(uuid4())], ["ask", "--wait", "0"],
                     ["ask", "--wa", "2"], ["setup", "--thr", str(self.thread)]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), patch.object(review, "profile_path") as path:
                with self.assertRaises(SystemExit):
                    review.main(args)
                path.assert_not_called()

    def test_prompt_input_boundaries_before_profile_access(self) -> None:
        for data in (b" ", b"\xff", b"x" * (review.MAX_PROMPT_BYTES + 1)):
            with (
                self.subTest(length=len(data)), patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(data))),
                patch.object(review, "profile_path") as locate, redirect_stderr(io.StringIO()),
            ):
                with self.assertRaises(SystemExit):
                    review.main(["ask"])
                locate.assert_not_called()
        with (
            patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"x" * review.MAX_PROMPT_BYTES))),
            patch.object(review, "profile_path", return_value=self.path),
            patch.object(review, "ask", return_value=4) as send,
        ):
            self.assertEqual(review.main(["ask"]), 4)
            send.assert_called_once_with(self.path, "x" * review.MAX_PROMPT_BYTES, 90)

    def test_module_entry_points_enforce_windows_commands(self) -> None:
        for module, args, diagnostic in (
            ("muse_cli", ["raw"], "invalid choice"),
            ("muse_cli.cli", ["raw"], "invalid choice"),
            ("muse_cli.bridge", [], "general UI bridge is disabled"),
        ):
            with self.subTest(module=module):
                run = subprocess.run([sys.executable, "-m", module, *args], input="", text=True,
                                     capture_output=True, timeout=15, env=self.source_env)
                self.assertEqual(run.returncode, 2, run.stderr)
                self.assertIn(diagnostic, run.stderr)

    def test_unattended_setup_never_reads_browser(self) -> None:
        with patch.object(sys.stdin, "isatty", return_value=False), patch.object(cli, "cmd_auth_export") as export:
            with self.assertRaises(review.ReviewError):
                review.setup(self.path, self.thread)
            export.assert_not_called()

    def test_errors_from_service_do_not_leak_into_output(self) -> None:
        stdin = io.TextIOWrapper(io.BytesIO(b"fixture"))
        with (
            patch.object(sys, "stdin", stdin), patch.object(review, "ask", side_effect=RuntimeError("PRIVATE")),
            patch.object(review, "profile_path", return_value=self.path),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as diagnostic,
        ):
            self.assertEqual(review.main(["ask"]), 2)
        self.assertNotIn("PRIVATE", output.getvalue() + diagnostic.getvalue())
