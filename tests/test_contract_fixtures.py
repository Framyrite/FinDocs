from __future__ import annotations

import copy
import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from referencing import Registry
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parent.parent
OPENAPI_PATH = ROOT / "docs" / "mvp2.0" / "openapi.yaml"
FIXTURES_DIR = ROOT / "qa" / "contracts" / "fixtures"


def _load_registry() -> Registry:
    spec = yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))
    # OpenAPI 3.1 / Draft 2020-12: allOf поверх схем с additionalProperties: false
    # отклоняет поля дочерней схемы; объединяем для проверки фикстур до contract-change PR.
    patched = copy.deepcopy(spec)
    schemas = patched["components"]["schemas"]
    for child_name, base_name in (
        ("RegisterResponse", "AuthResponse"),
        ("SourceDetail", "Source"),
    ):
        base = copy.deepcopy(schemas[base_name])
        extra = schemas[child_name]["allOf"][1]
        schemas[child_name] = {
            "type": "object",
            "additionalProperties": False,
            "required": list(base.get("required", [])) + list(extra.get("required", [])),
            "properties": {**base.get("properties", {}), **extra.get("properties", {})},
        }
    return Registry().with_resource("urn:findocs:openapi", DRAFT202012.create_resource(patched))


def test_contract_fixtures_match_openapi() -> None:
    manifest_path = FIXTURES_DIR / "schemas.json"
    assert manifest_path.exists(), f"Missing {manifest_path}"
    manifest: dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8"))

    json_files = {p.name for p in FIXTURES_DIR.glob("*.json") if p.name != "schemas.json"}
    assert set(manifest.keys()) == json_files, (
        f"schemas.json mismatch: extra={set(manifest) - json_files}, "
        f"missing={json_files - set(manifest)}"
    )

    registry = _load_registry()
    for filename, schema_name in sorted(manifest.items()):
        payload = json.loads((FIXTURES_DIR / filename).read_text(encoding="utf-8"))
        validator = Draft202012Validator(
            {"$ref": f"urn:findocs:openapi#/components/schemas/{schema_name}"},
            registry=registry,
        )
        errors = [f"{list(err.path)}: {err.message}" for err in validator.iter_errors(payload)]
        assert not errors, f"{filename} ({schema_name}) failed validation: {errors}"
