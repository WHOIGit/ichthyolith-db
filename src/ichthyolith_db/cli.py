"""CLI entry point for ``ichthyolith-db``: ``init`` and ``model`` subcommands."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Sequence

from ichthyolith_db.client import IchthyolithImprovClient
from ichthyolith_db.records import ModelRegistration, ModelTask


def _sha256_and_size(path: Path) -> tuple[str, int]:
    if not path.is_file():
        raise ValueError(f"model file does not exist or is a directory: {path}")
    h = hashlib.sha256()
    size = 0
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest(), size


def _cmd_init(_args: argparse.Namespace) -> int:
    try:
        from ichthyolith_db.service.app import load_ichthyolith_config
        from ichthyolith_db.service.init import init_catalogue
    except ImportError as exc:
        print(
            f"error: service dependencies are required for `ichthyolith-db init` ({exc}). "
            "Install with `ichthyolith-db[service]`.",
            file=sys.stderr,
        )
        return 1

    try:
        config = load_ichthyolith_config(include_storage=False)
        summary = init_catalogue(config)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Initialized ichthyolith-db: "
        f"{summary['instruments_seeded']} instruments, "
        f"{summary['imaging_configurations_seeded']} imaging configurations, "
        f"{len(summary['columnar_tables'])} columnar tables "
        f"({', '.join(summary['columnar_tables'])})."
    )
    return 0


def _cmd_model_register(args: argparse.Namespace) -> int:
    sha256 = args.sha256
    size_bytes = args.size_bytes
    name = args.name
    if args.file is not None:
        p = Path(args.file)
        computed_sha, computed_size = _sha256_and_size(p)
        if sha256 is not None and sha256 != computed_sha:
            print(
                f"error: --sha256 {sha256} does not match file digest {computed_sha}",
                file=sys.stderr,
            )
            return 1
        sha256 = computed_sha
        size_bytes = computed_size if size_bytes is None else size_bytes
        name = name or p.name

    if not name or not sha256 or size_bytes is None:
        print(
            "error: supply either --file PATH or all of --name, --sha256, and --size-bytes",
            file=sys.stderr,
        )
        return 1

    reg = ModelRegistration(
        name=name,
        sha256=sha256,
        size_bytes=size_bytes,
        s3_key=args.s3_key,
        task=ModelTask(args.task),
        framework=args.framework,
        notes=args.notes,
    )
    with IchthyolithImprovClient(base_url=args.url, token=args.token) as client:
        rec = client.register_model(reg)
    print(json.dumps(rec.model_dump(mode="json"), indent=2))
    return 0


def _cmd_model_retire(args: argparse.Namespace) -> int:
    with IchthyolithImprovClient(base_url=args.url, token=args.token) as client:
        rec = client.retire_model(args.sha256)
    print(json.dumps(rec.model_dump(mode="json"), indent=2))
    return 0


def _cmd_model_list(args: argparse.Namespace) -> int:
    with IchthyolithImprovClient(base_url=args.url, token=args.token) as client:
        rows = client.list_models(task=args.task, include_retired=args.include_retired)
    print(json.dumps([r.model_dump(mode="json") for r in rows], indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="ichthyolith-db",
        description="Ichthyolith catalogue service provisioning and model management CLI.",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser(
        "init",
        help="Run OLTP migrations, seed calibration data, and create columnar tables.",
    )
    p_init.set_defaults(func=_cmd_init)

    p_model = sub.add_parser("model", help="Manage registered ML models via the service API.")
    p_model.add_argument("--url", default=None, help="Service URL (default: ICHTHYOLITH_DB_URL)")
    p_model.add_argument("--token", default=None, help="Bearer token (default: ICHTHYOLITH_DB_TOKEN)")
    model_sub = p_model.add_subparsers(dest="model_command", required=True)

    p_reg = model_sub.add_parser("register", help="Register a single-file ML model.")
    p_reg.add_argument("--file", default=None, help="Local model file to hash and measure.")
    p_reg.add_argument("--name", default=None, help="Model file name (defaults to --file basename).")
    p_reg.add_argument("--sha256", default=None, help="SHA-256 hex digest.")
    p_reg.add_argument("--size-bytes", type=int, default=None, help="File size in bytes.")
    p_reg.add_argument("--s3-key", required=True, help="Relative S3 key (e.g. models/yolo26s.pt).")
    p_reg.add_argument(
        "--task",
        required=True,
        choices=[t.value for t in ModelTask],
        help="Model task.",
    )
    p_reg.add_argument("--framework", required=True, help="Framework (e.g. ultralytics, sam2).")
    p_reg.add_argument("--notes", default=None, help="Optional notes.")
    p_reg.set_defaults(func=_cmd_model_register)

    p_retire = model_sub.add_parser("retire", help="Mark a registered model as retired.")
    p_retire.add_argument("sha256", help="SHA-256 digest of the model to retire.")
    p_retire.set_defaults(func=_cmd_model_retire)

    p_list = model_sub.add_parser("list", help="List registered models.")
    p_list.add_argument("--task", choices=[t.value for t in ModelTask], default=None)
    p_list.add_argument("--include-retired", action="store_true")
    p_list.set_defaults(func=_cmd_model_list)

    return ap


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        code = args.func(args)
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(1)
    sys.exit(code)


if __name__ == "__main__":
    main()
