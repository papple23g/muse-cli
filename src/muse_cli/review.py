"""Windows command-line entry point for a single operator-selected review chat."""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import sys
from uuid import UUID

from . import __version__, cli, windows_vault
from .gateway import parse_cookie_text


MAX_PROMPT_BYTES = 128 * 1024


class ReviewError(Exception):
    """An operator-facing diagnostic containing no service data."""


def profile_path() -> Path:
    location = os.environ.get("LOCALAPPDATA")
    if not location or not Path(location).is_absolute():
        raise ReviewError("LOCALAPPDATA is unavailable.")
    return Path(location) / "MuseReview" / "profile.dpapi"


@contextmanager
def exclusive_use(path: Path) -> Iterator[None]:
    import msvcrt

    # Windows permits locking a range past EOF and releases it on close or exit.
    with path.with_suffix(".lock").open("a+b") as handle:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise ReviewError("Another review operation is active.") from None
        yield


def setup(path: Path, thread: UUID) -> None:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ReviewError("Setup requires an interactive Windows terminal.")

    def save(jar: str) -> None:
        profile = {"thread": str(thread), "node": secrets.token_hex(8), "session": jar}
        windows_vault.save_profile(path, json.dumps(profile).encode("utf-8"))

    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_use(path):
        # The existing explicit Firefox choice never falls back to remote debugging.
        cli.cmd_auth_export(argparse.Namespace(browser="firefox"), protected_sink=save)
    print(f"Review profile saved for https://muse.ai/thread/{thread}", file=sys.stderr)


def ask(
    path: Path,
    prompt: str,
    wait: int,
) -> int:
    if not path.is_file():
        raise ReviewError("Set up the Windows review profile first.")
    with exclusive_use(path):
        profile = json.loads(windows_vault.read_profile(path))
        thread = str(UUID(profile["thread"]))
        session = parse_cookie_text(profile["session"], "protected review profile")
        gateway = cli.fresh_gateway(session, cache=False)
        args = argparse.Namespace(text=prompt, thread=thread, wait=wait, download=None)
        response = cli.send_connected(args, profile["node"], gateway, completed_only=True)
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
    enroll = commands.add_parser("setup", help="bind an existing side chat in a local terminal")
    enroll.add_argument("--thread", type=UUID, required=True)
    submit = commands.add_parser("ask", help="read one UTF-8 review prompt from standard input")
    submit.add_argument("--wait", type=int, default=90, help="reply timeout in seconds (1–600)")
    args = parser.parse_args(argv)
    if os.name != "nt":
        parser.error("The review client requires Windows.")
    try:
        path = profile_path()
        if args.command == "setup":
            setup(path, args.thread)
            return 0
        if not 1 <= args.wait <= 600:
            parser.error("--wait must be between 1 and 600 seconds")
        data = sys.stdin.buffer.read(MAX_PROMPT_BYTES + 1)
        if len(data) > MAX_PROMPT_BYTES:
            parser.error("review input exceeds 128 KiB")
        prompt = data.decode("utf-8-sig")
        if not prompt.strip():
            parser.error("a review prompt is required on standard input")
        return ask(path, prompt, args.wait)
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
