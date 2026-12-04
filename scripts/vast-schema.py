#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = ["vastdb==2.5.0", "pyarrow==23.0.1"]
# ///
"""List and create VAST DB schemas for ichthyolith-db, by hand.

The service's `init` creates tables but never a schema, so each schema is
created once with this script before the service first runs against it.
There is no delete command on purpose.

Credentials come from an s3cmd-style config file (`access_key`, `secret_key`,
`host_base`, `use_https`) and are never printed.

    scripts/vast-schema.py list
    scripts/vast-schema.py create ichthyolith-improv          # asks to confirm
    scripts/vast-schema.py create ichthyolith-improv-dev --yes
    scripts/vast-schema.py tables ichthyolith-improv-dev

Options: --s3cfg PATH (default ~/s3cfg/sa-paleofishes.s3cfg, or $VAST_S3CFG),
--bucket NAME (default paleofishes-db), --endpoint URL (default: the s3cfg
host_base). The endpoint resolves only on the WHOI network or VPN.
On NixOS, run inside `nix develop` so pyarrow finds libstdc++ and zlib.
"""

import argparse
import configparser
import os
import sys

DEFAULT_S3CFG = "~/s3cfg/sa-paleofishes.s3cfg"
DEFAULT_BUCKET = "paleofishes-db"


def load_s3cfg(path: str) -> tuple[str, str, str]:
    cp = configparser.ConfigParser(interpolation=None)
    if not cp.read(os.path.expanduser(path)):
        sys.exit(f"cannot read s3cfg file {path}")
    sec = cp["default"]
    host = sec.get("host_base", "").strip()
    use_https = sec.get("use_https", "False").strip().lower() in ("true", "1", "yes")
    if host and "://" not in host:
        host = ("https://" if use_https else "http://") + host
    try:
        return host, sec["access_key"].strip(), sec["secret_key"].strip()
    except KeyError as missing:
        sys.exit(f"s3cfg file {path} has no {missing} in [default]")


def schema_names(session, bucket: str) -> list[str]:
    with session.transaction() as tx:
        return sorted(s.name for s in tx.bucket(bucket).schemas())


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--s3cfg", default=os.environ.get("VAST_S3CFG", DEFAULT_S3CFG))
    ap.add_argument("--bucket", default=DEFAULT_BUCKET)
    ap.add_argument("--endpoint", help="override the s3cfg host_base")
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="list the bucket's schemas")
    create = sub.add_parser("create", help="create a schema if it does not exist")
    create.add_argument("schema")
    create.add_argument("--yes", action="store_true", help="do not ask to confirm")
    tables = sub.add_parser("tables", help="list a schema's tables")
    tables.add_argument("schema")
    args = ap.parse_args()

    import vastdb  # imported late so --help works without the dependency

    endpoint, access, secret = load_s3cfg(args.s3cfg)
    endpoint = args.endpoint or endpoint
    print(f"endpoint {endpoint}, bucket {args.bucket}")
    session = vastdb.connect(endpoint=endpoint, access=access, secret=secret)

    if args.command == "list":
        for name in schema_names(session, args.bucket):
            print(name)
    elif args.command == "tables":
        if args.schema not in schema_names(session, args.bucket):
            sys.exit(f"schema {args.schema!r} does not exist")
        with session.transaction() as tx:
            for t in sorted(tx.bucket(args.bucket).schema(args.schema).tables(), key=lambda t: t.name):
                print(t.name)
    elif args.command == "create":
        if args.schema in schema_names(session, args.bucket):
            print(f"schema {args.schema!r} already exists; nothing to do")
            return
        if not args.yes:
            answer = input(f"create schema {args.schema!r} in bucket {args.bucket!r}? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                sys.exit("not created")
        with session.transaction() as tx:
            tx.bucket(args.bucket).create_schema(args.schema)
        if args.schema not in schema_names(session, args.bucket):
            sys.exit(f"schema {args.schema!r} was not created")
        print(f"created schema {args.schema!r}")


if __name__ == "__main__":
    main()
