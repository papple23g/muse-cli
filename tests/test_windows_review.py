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

    def enroll_fixture(self) -> None:
        jar = [{"name": "hatch_sess", "value": "SYNTHETIC_ONLY", "domain": ".muse.ai"}]
        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stderr, "isatty", return_value=True),
            patch.object(cli, "CONFIG_DIR", str(self.root / "legacy")),
            patch.object(cli.browsers, "read_cookies", return_value=(jar, "fixture")),
            patch.object(cli, "_browser_cookies", side_effect=AssertionError("unexpected fallback")),
        ):
            review.setup(self.path, self.thread)

    def test_profile_is_only_ciphertext_and_another_process_can_read_it(self) -> None:
        self.enroll_fixture()
        self.assertFalse((self.root / "legacy").exists())
        self.assertEqual({p.suffix for p in self.path.parent.iterdir()}, {".lock", ".dpapi"})
        self.assertNotIn(b"SYNTHETIC_ONLY", self.path.read_bytes())
        result = subprocess.run(
            [sys.executable, "-c",
             "import json,sys; from pathlib import Path; from muse_cli.windows_vault import read_profile; "
             "print(json.loads(read_profile(Path(sys.argv[1])))['thread'])", str(self.path)],
            capture_output=True, text=True, check=True,
        )
        self.assertEqual(result.stdout.strip(), str(self.thread))
        old_blob = self.path.read_bytes()
        with patch.object(windows_vault.os, "replace", side_effect=OSError("fixture")):
            with self.assertRaises(OSError):
                windows_vault.save_profile(self.path, b"replacement")
        self.assertEqual(self.path.read_bytes(), old_blob)
        self.assertEqual(len(list(self.path.parent.iterdir())), 2)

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
        with (
            patch.object(cli, "fresh_gateway"),
            patch.object(cli, "send_connected", return_value={"sent": True}) as send,
            redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(review.ask(self.path, "fixture", 1), 4)
        self.assertEqual(json.loads(output.getvalue())["status"], "unconfirmed")
        send.assert_called_once()

    def test_rejected_commands_do_not_open_profile(self) -> None:
        for args in (["raw"], ["approvals"], ["tui"], ["update"], ["ask", "--download", "."],
                     ["ask", "--thread", str(uuid4())], ["ask", "--wait", "0"]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), patch.object(review, "ask") as ask:
                with self.assertRaises(SystemExit):
                    review.main(args)
                ask.assert_not_called()

    def test_unattended_setup_never_reads_browser(self) -> None:
        with patch.object(sys.stdin, "isatty", return_value=False), patch.object(cli, "cmd_auth_export") as export:
            with self.assertRaises(review.ReviewError):
                review.setup(self.path, self.thread)
            export.assert_not_called()

    def test_errors_from_service_do_not_leak_into_output(self) -> None:
        stdin = io.TextIOWrapper(io.BytesIO(b"fixture"))
        with (
            patch.object(sys, "stdin", stdin), patch.object(review, "ask", side_effect=RuntimeError("PRIVATE")),
            redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()) as diagnostic,
        ):
            self.assertEqual(review.main(["ask"]), 2)
        self.assertNotIn("PRIVATE", output.getvalue() + diagnostic.getvalue())
