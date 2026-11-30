from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Literal

import yaml
from fastapi import APIRouter, FastAPI
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_openapi_contract.py"
CONTRACT = ROOT / "docs" / "mvp2.0" / "openapi.yaml"


class HealthOut(BaseModel):
    status: Literal["ok"]


class ReadyChecksOut(BaseModel):
    db: str
    migrations: str
    storage: str
    llm: str


class ReadyOut(BaseModel):
    status: str
    checks: ReadyChecksOut


def test_check_openapi_contract_strips_api_prefix(tmp_path: Path) -> None:
    app = FastAPI()
    api = APIRouter(prefix="/api")

    @api.get("/health", operation_id="getHealth", response_model=HealthOut)
    def get_health() -> HealthOut:
        return HealthOut(status="ok")

    @api.get("/ready", operation_id="getReady", response_model=ReadyOut)
    def get_ready() -> ReadyOut:
        return ReadyOut(
            status="ok",
            checks=ReadyChecksOut(db="ok", migrations="ok", storage="ok", llm="ok"),
        )

    app.include_router(api)

    app_spec = tmp_path / "app.json"
    impl_out = tmp_path / "contract.implemented.yaml"
    app_out = tmp_path / "app.normalized.json"
    app_spec.write_text(json.dumps(app.openapi()), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--contract",
            str(CONTRACT),
            "--app-spec",
            str(app_spec),
            "--out",
            str(impl_out),
            "--app-out",
            str(app_out),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr

    impl = yaml.safe_load(impl_out.read_text(encoding="utf-8"))
    norm = json.loads(app_out.read_text(encoding="utf-8"))
    assert set(impl["paths"].keys()) == {"/health", "/ready"}
    assert set(norm["paths"].keys()) == {"/health", "/ready"}
    assert norm["servers"] == [{"url": "/api"}]
