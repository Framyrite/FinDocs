#!/usr/bin/env python3
"""Сверка реализованного API FinDocs с контрактом docs/mvp2.0/openapi.yaml с учётом инкрементов.

Что проверяет (mvp2.0_contracts.md §1):
  1. Каждая операция приложения под --app-prefix описана в контракте (нет недокументированных маршрутов).
  2. Все операции завершённых инкрементов (x-increment ≤ --require-through) реализованы.
     Операции текущего и следующих инкрементов могут отсутствовать — CI не падает, печатается список.
  3. Для реализованных операций совпадают operationId, набор path/query-параметров и их обязательность,
     обязательность тела запроса и его media type, коды успешных ответов приложения входят в контракт.
  4. Пишет --out: контракт, сокращённый до реализованных операций. На нём CI запускает
     `oasdiff breaking` (контракт → приложение) и `schemathesis` (ответы сервера против контракта).

Пример (CI):
  python -c "import json; from app.main import create_app; print(json.dumps(create_app().openapi()))" > /tmp/app.json
  python scripts/check_openapi_contract.py --contract docs/mvp2.0/openapi.yaml --app-spec /tmp/app.json \
      --require-through "$CONTRACT_REQUIRED_INCREMENT" --out /tmp/contract.implemented.yaml
  oasdiff breaking /tmp/contract.implemented.yaml /tmp/app.json --fail-on ERR

Код возврата: 0 — расхождений нет, 1 — есть расхождения, 2 — ошибка входных данных.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path

import yaml

METHODS = ("get", "post", "put", "patch", "delete")
INCREMENTS = ("alpha", "beta", "gamma")


def load(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)


def operations(spec: dict, prefix: str = "") -> dict[tuple[str, str], dict]:
    result = {}
    for raw_path, item in (spec.get("paths") or {}).items():
        if prefix:
            if not raw_path.startswith(prefix):
                continue  # маршруты вне /api (legacy MVP 1.0, docs) контрактом v1 не покрываются
            path = raw_path[len(prefix) :] or "/"
        else:
            path = raw_path
        common = item.get("parameters", [])
        for method in METHODS:
            if method in item:
                op = dict(item[method])
                op["_params"] = common + op.get("parameters", [])
                result[(method, path)] = op
    return result


def resolve(spec: dict, obj: dict) -> dict:
    while isinstance(obj, dict) and "$ref" in obj:
        node = spec
        for part in obj["$ref"].lstrip("#/").split("/"):
            node = node[part]
        obj = node
    return obj


def param_set(spec: dict, op: dict) -> set[tuple[str, str, bool]]:
    out = set()
    for p in op["_params"]:
        p = resolve(spec, p)
        if p.get("in") in ("path", "query"):
            out.add((p["in"], p["name"], bool(p.get("required", False))))
    return out


def body_signature(spec: dict, op: dict) -> tuple[bool, frozenset[str]] | None:
    body = op.get("requestBody")
    if body is None:
        return None
    body = resolve(spec, body)
    return bool(body.get("required", False)), frozenset((body.get("content") or {}).keys())


def success_codes(op: dict) -> set[str]:
    return {code for code in (op.get("responses") or {}) if code.startswith("2")}


def _infer_const_types(node: object) -> None:
    if isinstance(node, dict):
        if "const" in node and "type" not in node:
            val = node["const"]
            if isinstance(val, bool):
                node["type"] = "boolean"
            elif isinstance(val, int):
                node["type"] = "integer"
            elif isinstance(val, float):
                node["type"] = "number"
            elif isinstance(val, str):
                node["type"] = "string"
        for v in node.values():
            _infer_const_types(v)
    elif isinstance(node, list):
        for item in node:
            _infer_const_types(item)


def _flatten_path_parameters(spec: dict) -> None:
    # oasdiff 1.11 compares operation parameters and misses inherited declarations.
    for item in spec["paths"].values():
        common = item.pop("parameters", [])
        for method in set(item) & set(METHODS):
            op = item[method]
            by_key = {}
            for param in common + op.get("parameters", []):
                resolved = resolve(spec, param)
                by_key[resolved["in"], resolved["name"]] = param
            if by_key:
                op["parameters"] = list(by_key.values())


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--contract", type=Path, required=True)
    ap.add_argument("--app-spec", type=Path, required=True, help="JSON/YAML из app.openapi()")
    ap.add_argument(
        "--app-prefix",
        default="/api",
        help="префикс маршрутов приложения = servers[0].url контракта",
    )
    ap.add_argument(
        "--require-through",
        default="none",
        choices=("none",) + INCREMENTS,
        help="последний ЗАВЕРШЁННЫЙ инкремент: его операции обязаны быть реализованы",
    )
    ap.add_argument(
        "--out", type=Path, help="куда записать контракт, сокращённый до реализованных операций"
    )
    ap.add_argument("--app-out", type=Path, help="app-spec без --app-prefix для oasdiff")
    args = ap.parse_args()

    try:
        contract, app = load(args.contract), load(args.app_spec)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"ERROR: не удалось прочитать спецификации: {exc}", file=sys.stderr)
        return 2

    c_ops = operations(contract)
    a_ops = operations(app, args.app_prefix)
    required_rank = -1 if args.require_through == "none" else INCREMENTS.index(args.require_through)
    errors: list[str] = []
    pending: list[str] = []

    for key in sorted(a_ops.keys() - c_ops.keys(), key=lambda k: (k[1], k[0])):
        errors.append(
            f"недокументированная операция приложения: {key[0].upper()} {args.app_prefix}{key[1]}"
        )

    for key, op in sorted(c_ops.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        label = f"{key[0].upper()} {key[1]} ({op.get('operationId')})"
        increment = op.get("x-increment")
        if increment not in INCREMENTS:
            errors.append(f"в контракте нет корректного x-increment: {label}")
            continue
        if key not in a_ops:
            if INCREMENTS.index(increment) <= required_rank:
                errors.append(
                    f"не реализована операция завершённого инкремента {increment}: {label}"
                )
            else:
                pending.append(f"{increment}: {label}")
            continue
        app_op = a_ops[key]
        if app_op.get("operationId") != op.get("operationId"):
            errors.append(
                f"operationId: контракт {op.get('operationId')!r}, приложение {app_op.get('operationId')!r} — {label}"
            )
        cp, ap_ = param_set(contract, op), param_set(app, app_op)
        if cp != ap_:
            errors.append(
                f"параметры {label}: только в контракте {sorted(cp - ap_)}, только в приложении {sorted(ap_ - cp)}"
            )
        cb, ab = body_signature(contract, op), body_signature(app, app_op)
        if cb != ab:
            errors.append(f"тело запроса {label}: контракт {cb}, приложение {ab}")
        extra = success_codes(app_op) - success_codes(op)
        if extra:
            errors.append(f"успешные коды {label} отсутствуют в контракте: {sorted(extra)}")

    if args.out:
        implemented = copy.deepcopy(contract)
        _infer_const_types(implemented)
        _flatten_path_parameters(implemented)
        for path in list(implemented["paths"]):
            item = implemented["paths"][path]
            for method in METHODS:
                if method in item and (method, path) not in a_ops:
                    del item[method]
            if not any(m in item for m in METHODS):
                del implemented["paths"][path]
        args.out.write_text(
            yaml.safe_dump(implemented, allow_unicode=True, sort_keys=False), encoding="utf-8"
        )

    if args.app_out:
        normalized_app = copy.deepcopy(app)
        norm_paths: dict[str, dict] = {}
        for raw_path, item in (normalized_app.get("paths") or {}).items():
            if args.app_prefix:
                if not raw_path.startswith(args.app_prefix):
                    continue
                path = raw_path[len(args.app_prefix) :] or "/"
            else:
                path = raw_path
            norm_paths[path] = item
        normalized_app["paths"] = norm_paths
        _flatten_path_parameters(normalized_app)
        _infer_const_types(normalized_app)
        if args.app_prefix:
            normalized_app["servers"] = [{"url": args.app_prefix}]
        args.app_out.write_text(
            json.dumps(normalized_app, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(
        f"контракт: {len(c_ops)} операций; реализовано: {len(c_ops.keys() & a_ops.keys())}; "
        f"обязательны по --require-through={args.require_through}"
    )
    if pending:
        print(f"ещё не реализованы (допустимо, инкремент не завершён): {len(pending)}")
        for line in pending:
            print(f"  - {line}")
    for line in errors:
        print(f"FAIL {line}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
