"""Create a stand account from an operator's interactive terminal."""

import argparse
import asyncio
import getpass
import sys
import warnings

from pydantic import ValidationError

from app.api.alpha_http import ApiError
from app.api.v1.auth import Register
from app.api.v1.pg_auth import PgAuth, name_of
from app.domain.exceptions import ConflictError


def create_stand_account_command(args, auth: PgAuth) -> int:
    parser = argparse.ArgumentParser(prog="create-stand-account")
    parser.add_argument("--email", required=True)
    parser.add_argument("--name", required=True)
    options = parser.parse_args(args)
    if auth.config.env != "stand" or not sys.stdin.isatty():
        print("Для создания аккаунта нужен терминал стенда.", file=sys.stderr)
        return 2

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Пароль аккаунта: ")
            repeated = getpass.getpass("Повтори пароль: ")
        if password != repeated:
            print("Пароли не совпадают.", file=sys.stderr)
            return 2
        data = Register(email=options.email, display_name=options.name, password=password)
        email, name = data.email.casefold(), name_of(data.display_name)
        password_hash = asyncio.run(auth.passwords.hash_password(data.password, email, name))
        code = auth.passwords.recovery_code()
        with auth.factory.begin() as uow:
            record = auth.create_account(uow, email, name, password_hash, code)
            uow.audit.add(
                actor_user_id=None,
                workspace_id=record.personal_workspace_id,
                action="auth.account_provisioned",
                target_type="user",
                target_id=record.user.id,
            )
            uow.commit()
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Скрытый ввод пароля прерван или недоступен.", file=sys.stderr)
        return 2
    except ValidationError:
        print("Проверь email и имя аккаунта.", file=sys.stderr)
        return 2
    except ApiError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    except ConflictError:
        print("Аккаунт с таким email уже существует.", file=sys.stderr)
        return 1
    print(f"Аккаунт создан. Код восстановления: {code}")
    return 0
