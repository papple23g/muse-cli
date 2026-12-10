"""Windows command-line entry point for a single operator-selected review chat."""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import getpass
import json
import os
from pathlib import Path
import re
import secrets
import sys
from uuid import UUID
import warnings

from . import __version__, cli, windows_vault


MAX_PROMPT_BYTES = 128 * 1024


class ReviewError(Exception):
    """An operator-facing diagnostic containing no service data."""


def profile_path() -> Path:
    return windows_vault.local_app_data() / "MuseReview" / "profile.dpapi"


@contextmanager
def exclusive_use(path: Path) -> Iterator[None]:
    import msvcrt

    # Windows permits locking a range past EOF and releases it on close or exit.
    lock_path = path.with_suffix(".lock")
    windows_vault.check_local_path(lock_path)
    with lock_path.open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ReviewError("Another review operation is active.") from None
        windows_vault.check_local_path(path)
        yield


def session_header(value: str) -> str:
    # RFC 6265 cookie-octet. A single value cannot introduce another header or cookie.
    if not isinstance(value, str) or not re.fullmatch(r"[\x21\x23-\x2b\x2d-\x3a\x3c-\x5b\x5d-\x7e]{1,8192}", value):
        raise ReviewError("A single valid Muse session value is required.")
    return f"hatch_sess={value}"


def setup(path: Path, thread: UUID) -> None:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ReviewError("Setup requires an interactive Windows terminal.")

    windows_vault.check_local_path(path)
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        value = getpass.getpass("Muse hatch_sess value (hidden): ")
    header = session_header(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_use(path):
        gateway = cli.fresh_gateway(header, cache=False)
        try:
            sessions = gateway.call_json("sessions.list")["sessions"]
            if not any(row.get("session_id") == str(thread) and row.get("is_thread") is True
                       for row in sessions):
                raise ReviewError("Muse did not confirm this UUID as a side chat for this account.")
        finally:
            gateway.close()
        profile = {"version": 2, "thread": str(thread), "node": secrets.token_hex(8), "session": value}
        windows_vault.save_profile(path, json.dumps(profile).encode("utf-8"))
    print(f"Review profile saved for https://muse.ai/thread/{thread}", file=sys.stderr)


def ask(
    path: Path,
    prompt: str,
    wait: int,
) -> int:
    windows_vault.check_local_path(path)
    if not path.is_file():
        raise ReviewError("Set up the Windows review profile first.")
    with exclusive_use(path):
        profile = json.loads(windows_vault.read_profile(path))
        if profile.get("version") != 2:
            raise ReviewError("Rebind this side chat with muse-review setup --thread <UUID>.")
        thread = str(UUID(profile["thread"]))
        session = session_header(profile["session"])
        node = profile["node"]
        if not isinstance(node, str) or not re.fullmatch("[0-9a-f]{16}", node):
            raise ReviewError("The review profile contains an invalid node.")
        args = argparse.Namespace(text=prompt, thread=thread, wait=wait, download=None)
        gateway = cli.fresh_gateway(session, cache=False)
        response = cli.send_connected(args, node, gateway, completed_only=True)
        answer = response.get("reply", {}).get("text")
        if isinstance(answer, str) and answer.strip():
            print(json.dumps({"status": "answered", "thread": thread, "text": answer}))
            return 0
        print(json.dumps({"status": "unconfirmed", "thread": thread}))
        return 4


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__} (review)")
    commands = parser.add_subparsers(dest="command", required=True)
    enroll = commands.add_parser("setup", allow_abbrev=False, help="bind an existing side chat in a local terminal")
    enroll.add_argument("--thread", type=UUID, required=True)
    submit = commands.add_parser("ask", allow_abbrev=False, help="read one UTF-8 review prompt from standard input")
    submit.add_argument("--wait", type=int, default=90, help="reply timeout in seconds (1–600)")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("The review client requires Windows.")
    try:
        if args.command == "setup":
            setup(profile_path(), args.thread)
            return 0
        if not 1 <= args.wait <= 600:
            parser.error("--wait must be between 1 and 600 seconds")
        data = sys.stdin.buffer.read(MAX_PROMPT_BYTES + 1)
        if len(data) > MAX_PROMPT_BYTES:
            parser.error("review input exceeds 128 KiB")
        try:
            prompt = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            parser.error("review input must be UTF-8")
        if not prompt.strip():
            parser.error("a review prompt is required on standard input")
        return ask(profile_path(), prompt, args.wait)
    except ReviewError as error:
        print(str(error), file=sys.stderr)
    except Exception:
        # Upstream exceptions can contain service responses and account details.
        print("Review operation failed. Check the Windows profile and the side chat before retrying.", file=sys.stderr)
    return 2


def platform_main() -> int | None:
    if os.name == "nt":
        return main()
    return cli.main()
