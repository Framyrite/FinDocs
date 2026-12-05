"""Application authentication and an ephemeral repository for Alpha development."""

import asyncio
import hashlib
import hmac
import secrets
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from app.api.alpha_http import ApiError
from app.api.v1.security import ActiveSession
from app.domain.auth import ThrottleState


def now() -> datetime:
    return datetime.now(UTC)


def timestamp(value: datetime) -> str:
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def digest(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


@dataclass(slots=True)
class Account:
    email: str
    display_name: str
    password: str
    recovery: bytes
    id: UUID = field(default_factory=uuid4)
    workspace: UUID = field(default_factory=uuid4)
    created: datetime = field(default_factory=now)

    def view(self) -> dict:
        return {
            "id": self.id,
            "email": self.email,
            "display_name": self.display_name,
            "created_at": timestamp(self.created),
        }


@dataclass(slots=True)
class Session:
    user_id: UUID
    csrf: bytes
    agent: str | None
    id: UUID = field(default_factory=uuid4)
    created: datetime = field(default_factory=now)
    seen: datetime = field(default_factory=now)
    revoked: bool = False

    def expiry(self) -> datetime:
        return min(self.created + timedelta(days=7), self.seen + timedelta(hours=12))


class MemoryAuthRepository:
    def __init__(self) -> None:
        self.accounts: dict[UUID, Account] = {}
        self.emails: dict[str, UUID] = {}
        self.sessions: dict[bytes, Session] = {}
        self.tokens: dict[bytes, tuple[UUID, datetime]] = {}
        self.throttle: dict[tuple[str, str], deque[datetime]] = defaultdict(deque)
        self.login_throttle: dict[tuple[str, str], ThrottleState] = {}

    def login_delay(self, pair_key: str, email: str) -> bool:
        current = now()
        pair = self.login_throttle.get(("pair", pair_key))
        if pair and pair.is_locked(current):
            delay = max(1, int((pair.locked_until - current).total_seconds()))
            raise ApiError(
                429,
                "too_many_requests",
                "Слишком много запросов.",
                headers={"Retry-After": str(delay)},
            )
        state = self.login_throttle.get(("email", email))
        return bool(state and state.is_locked(current))

    def record_login_failure(self, pair_key: str, email: str) -> None:
        current = now()
        for kind, key, threshold, seconds in (
            ("pair", pair_key, 5, 900),
            ("email", email, 20, 3600),
        ):
            state = self.login_throttle.get((kind, key))
            if state and state.is_locked(current):
                continue
            if state is None or state.window_start <= current - timedelta(seconds=seconds):
                start, attempts = current, 1
            else:
                start, attempts = state.window_start, state.attempts + 1
            locked_until = current + timedelta(seconds=seconds) if attempts >= threshold else None
            self.login_throttle[kind, key] = ThrottleState(key, start, attempts, locked_until)

    def hit(self, kind: str, key: str, capacity: int, seconds: int) -> None:
        current = now()
        window = self.throttle[kind, key]
        until = current - timedelta(seconds=seconds)
        while window and window[0] <= until:
            window.popleft()
        if len(window) >= capacity:
            delay = max(1, int((window[0] - until).total_seconds()) + 1)
            raise ApiError(
                429,
                "too_many_requests",
                "Слишком много запросов.",
                headers={"Retry-After": str(delay)},
            )
        window.append(current)

    def revoke(self, user_id: UUID, *, except_token: str | None = None) -> None:
        keep = digest(except_token) if except_token else None
        for key, session in list(self.sessions.items()):
            if session.user_id == user_id and key != keep:
                session.revoked = True


class AuthService:
    def __init__(
        self,
        repo: MemoryAuthRepository,
        concurrency: int,
        *,
        registration_open: bool,
        max_users: int,
        environment: str = "",
        password_blocklist=None,
    ) -> None:
        self.blocklist = frozenset(
            {"passwordpassword", "password123456789", "123456789012345", "qwertyuiopasdfg"}
        )
        self.environment = environment
        if password_blocklist is not None:
            lines = password_blocklist.read_text(encoding="utf-8").splitlines()
            entries = frozenset(line.casefold() for line in lines if line)
            if environment == "stand" and len({line for line in lines if line}) < 100_000:
                raise ValueError("Для stand нужен список минимум из 100 000 паролей.")
            self.blocklist |= entries
        self.repo = repo
        self.registration_open = registration_open
        self.max_users = max_users
        self.hasher = PasswordHasher(memory_cost=19456, time_cost=2, parallelism=1)
        self.slots = asyncio.Semaphore(concurrency)
        self.dummy = self.hasher.hash(secrets.token_urlsafe(32))

    async def _argon(self, function, *args):
        try:
            await asyncio.wait_for(self.slots.acquire(), timeout=5)
        except TimeoutError as exc:
            raise ApiError(
                429, "too_many_requests", "Повтори запрос позже.", headers={"Retry-After": "5"}
            ) from exc
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        task.add_done_callback(lambda _: self.slots.release())
        return await asyncio.shield(task)

    async def verify(self, account: Account | None, password: str) -> str:
        stored = account.password if account else self.dummy
        try:
            await self._argon(self.hasher.verify, stored, password)
        except VerifyMismatchError as exc:
            raise ApiError(401, "invalid_credentials", "Неверный email или пароль.") from exc
        if account is None or account.password != stored:
            raise ApiError(401, "invalid_credentials", "Неверный email или пароль.")
        return stored

    def validate_password(self, password: str, email: str, display_name: str = "") -> None:
        normalized = password.casefold()
        local = email.partition("@")[0]
        expected = (
            email,
            local if len(local) >= 3 else "",
            display_name,
            "findocs",
            self.environment,
        )
        reason = None
        if len(password) < 15:
            reason = "too_short"
        elif len(password) > 128:
            reason = "too_long"
        elif any(value and value.casefold() in normalized for value in expected):
            reason = "contains_personal_data"
        elif normalized in self.blocklist or len(set(password)) == 1:
            reason = "compromised"
        if reason:
            raise ApiError(
                422, "weak_password", "Выбери другой пароль.", details={"reason": reason}
            )

    async def hash_password(self, password: str, email: str, display_name: str = "") -> str:
        self.validate_password(password, email, display_name)
        return await self._argon(self.hasher.hash, password)

    @staticmethod
    def recovery_code() -> str:
        alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
        return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(5))

    async def register(self, email: str, name: str, password: str) -> tuple[Account, str]:
        if not self.registration_open:
            raise ApiError(403, "registration_closed", "Регистрация закрыта.")
        hashed = await self.hash_password(password, email, name)
        if email in self.repo.emails:
            raise ApiError(409, "email_taken", "Этот email уже используется.")
        if len(self.repo.accounts) >= self.max_users:
            raise ApiError(403, "registration_closed", "Достигнут лимит аккаунтов.")
        code = self.recovery_code()
        account = Account(email, name, hashed, digest(code))
        self.repo.accounts[account.id] = account
        self.repo.emails[email] = account.id
        return account, code

    def new_session(self, account: Account, old: str | None, agent: str | None):
        previous = self.repo.sessions.get(digest(old)) if old else None
        if previous is not None:
            previous.revoked = True
        sessions = [
            (key, session)
            for key, session in self.repo.sessions.items()
            if session.user_id == account.id and not session.revoked and session.expiry() > now()
        ]
        if len(sessions) >= 50:
            min(sessions, key=lambda item: (item[1].created, item[1].id))[1].revoked = True
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        session = Session(account.id, digest(csrf), agent[:256] if agent else None)
        self.repo.sessions[digest(token)] = session
        return token, csrf, session

    async def resolve(self, token: str) -> ActiveSession | None:
        session = self.repo.sessions.get(digest(token))
        current = now()
        if session is None or session.user_id not in self.repo.accounts:
            return None
        if session.revoked or session.expiry() <= current:
            raise ApiError(401, "session_expired", "Войди снова.")
        if current - session.seen >= timedelta(minutes=5):
            session.seen = current
        return ActiveSession(session.user_id, session.csrf)

    def issue_recovery(self, email: str, code: str) -> str:
        self.repo.hit("recovery", email, 5, 86400)
        account = self.repo.accounts.get(self.repo.emails.get(email))
        if account is None or not hmac.compare_digest(
            account.recovery, digest(code.strip().upper())
        ):
            raise ApiError(400, "invalid_recovery_code", "Неверный код восстановления.")
        self.repo.throttle.pop(("recovery", email), None)
        for key, (user_id, _) in list(self.repo.tokens.items()):
            if user_id == account.id:
                del self.repo.tokens[key]
        token = secrets.token_urlsafe(32)
        self.repo.tokens[digest(token)] = account.id, now() + timedelta(minutes=30)
        return token

    async def reset(self, token: str, password: str) -> str:
        key = digest(token)
        record = self.repo.tokens.get(key)
        if record is None or record[1] <= now():
            raise ApiError(400, "invalid_or_expired_token", "Ссылка недействительна.")
        account = self.repo.accounts[record[0]]
        hashed = await self.hash_password(password, account.email, account.display_name)
        if self.repo.tokens.get(key) != record or record[1] <= now():
            raise ApiError(400, "invalid_or_expired_token", "Ссылка недействительна.")
        del self.repo.tokens[key]
        code = self.recovery_code()
        account.password, account.recovery = hashed, digest(code)
        self.repo.revoke(account.id)
        return code
