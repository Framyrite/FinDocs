from __future__ import annotations

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parent.parent
OPENAPI_PATH = ROOT / "docs" / "mvp2.0" / "openapi.yaml"
FIXTURES_DIR = ROOT / "qa" / "contracts" / "fixtures"

# Схемы, падающие на текущем openapi.yaml из-за allOf поверх additionalProperties: false.
# После contract-change PR с правкой openapi.yaml strict=True напомнит убрать этот список.
KNOWN_OPENAPI_ALLOF_BUGS = {
    "register_response.json",
    "source_detail.json",
}


def _build_format_checker():
    fc = copy.deepcopy(Draft202012Validator.FORMAT_CHECKER)

    @fc.checks("date-time")
    def _check_datetime(val: object) -> bool:
        if not isinstance(val, str):
            return True
        datetime.fromisoformat(val.replace("Z", "+00:00"))
        return True

    return fc


def _load_manifest() -> dict[str, str]:
    manifest_path = FIXTURES_DIR / "schemas.json"
    assert manifest_path.exists(), f"Missing {manifest_path}"
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def test_fixtures_manifest_complete() -> None:
    manifest = _load_manifest()
    json_files = {p.name for p in FIXTURES_DIR.glob("*.json") if p.name != "schemas.json"}
    assert set(manifest.keys()) == json_files, (
        f"schemas.json mismatch: extra={set(manifest) - json_files}, "
        f"missing={json_files - set(manifest)}"
    )


_REGISTRY = Registry().with_resource(
    "urn:findocs:openapi",
    DRAFT202012.create_resource(yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))),
)
_FORMAT_CHECKER = _build_format_checker()
_MANIFEST = _load_manifest()

_PARAMS = [
    pytest.param(
        fname,
        schema_name,
        id=fname,
        marks=(
            pytest.mark.xfail(
                strict=True,
                reason="Known openapi.yaml allOf + additionalProperties: false; remove after contract-change PR",
            )
            if fname in KNOWN_OPENAPI_ALLOF_BUGS
            else ()
        ),
    )
    for fname, schema_name in sorted(_MANIFEST.items())
]


@pytest.mark.parametrize(("filename", "schema_name"), _PARAMS)
def test_contract_fixture_matches_openapi(filename: str, schema_name: str) -> None:
    payload = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
    validator = Draft202012Validator(
        {"$ref": f"urn:findocs:openapi#/components/schemas/{schema_name}"},
        registry=_REGISTRY,
        format_checker=_FORMAT_CHECKER,
    )
    errors = [f"{list(err.path)}: {err.message}" for err in validator.iter_errors(payload)]
    assert not errors, f"{filename} ({schema_name}) failed validation: {errors}"
