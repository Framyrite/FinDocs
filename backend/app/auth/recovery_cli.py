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
    audit_refusal: Callable[[], None] | None = None,
) -> int:
    """Issue a one-time link via an injected recovery service."""
    parser = argparse.ArgumentParser(prog="reset-password")
    parser.add_argument("--email", required=True)
    parser.add_argument("--recovery-code-stdin", action="store_true", help=argparse.SUPPRESS)
    options = parser.parse_args(args)

    def refuse(message: str, exit_code: int) -> int:
        if audit_refusal is not None:
            audit_refusal()
        print(message, file=stderr)
        return exit_code

    if options.recovery_code_stdin:
        if env != "test":
            return refuse("Ввод из stdin доступен только в test.", 2)
        recovery_code = stdin.readline().rstrip("\r\n")
    else:
        if not stdin.isatty():
            return refuse("Для ввода кода восстановления нужен терминал.", 2)
        try:
            recovery_code = getpass.getpass("Код восстановления: ", stream=stderr)
        except (EOFError, KeyboardInterrupt):
            return refuse("Ввод кода восстановления прерван.", 2)

    if not recovery_code.strip():
        return refuse("Требуется код восстановления.", 1)

    try:
        token = issue_recovery(options.email.strip().casefold(), recovery_code)
    except ApiError as exc:
        return refuse(exc.message, 1)
    print(f"/set-password#token={token}", file=stdout)
    return 0
