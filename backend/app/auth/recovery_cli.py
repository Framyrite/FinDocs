"""Input and output for the Alpha administrator password-reset command."""

import argparse
import getpass
from collections.abc import Callable, Sequence
from typing import TextIO

from app.api.alpha_http import ApiError


def reset_password_command(
    args: Sequence[str],
    *,
    issue_recovery: Callable[[str, str], str],
    env: str,
    stdin: TextIO,
    stdout: TextIO,
    stderr: TextIO,
) -> int:
    """Issue a one-time link via an injected recovery service."""
    parser = argparse.ArgumentParser(prog="reset-password")
    parser.add_argument("--email", required=True)
    parser.add_argument("--recovery-code-stdin", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args(args)

    if options.recovery_code_stdin:
        if env != "test":
            print("Ввод из stdin доступен только в test.", file=stderr)
            return 2
        recovery_code = stdin.readline().rstrip("\r\n")
    else:
        if not stdin.isatty():
            print("Для ввода кода восстановления нужен терминал.", file=stderr)
            return 2
        recovery_code = getpass.getpass("Код восстановления: ", stream=stderr)

    try:
        token = issue_recovery(options.email.strip().casefold(), recovery_code)
    except ApiError as exc:
        print(exc.message, file=stderr)
        return 1
    print(f"/set-password#token={token}", file=stdout)
    return 0
