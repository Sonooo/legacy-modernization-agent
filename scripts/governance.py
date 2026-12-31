"""CLI for enterprise governance, SBOM, signing and redacted audit exports (P18)."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.governance import (  # noqa: E402
    apply_retention_policy,
    build_governance_inventory,
    export_redacted_audit,
    generate_checksums,
    sign_manifest,
    verify_manifest_signature,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("sbom")

    sign = sub.add_parser("sign")
    sign.add_argument("artifacts", nargs="+", type=Path)
    sign.add_argument("--key-env", default="MODERNIZE_SIGNING_KEY")
    sign.add_argument("--out", type=Path, required=True)

    ver = sub.add_parser("verify")
    ver.add_argument("bundle", type=Path)
    ver.add_argument("--key-env", default="MODERNIZE_SIGNING_KEY")

    audit = sub.add_parser("audit-export")
    audit.add_argument("--outputs", type=Path, default=Path("outputs"))
    audit.add_argument("--out", type=Path, required=True)

    ret = sub.add_parser("retention")
    ret.add_argument("--outputs", type=Path, default=Path("outputs"))
    ret.add_argument("--keep-days", type=int, default=30)
    ret.add_argument("--keep-latest", type=int, default=5)

    args = parser.parse_args()
    if args.cmd == "sbom":
        print(json.dumps(build_governance_inventory(Path.cwd()), indent=2))
        return 0
    if args.cmd == "sign":
        key = os.environ[args.key_env]
        manifest = {"checksums": generate_checksums(args.artifacts)}
        sig = sign_manifest(manifest, key)
        args.out.write_text(json.dumps({"manifest": manifest, "signature": sig}, indent=2), encoding="utf-8")
        print(f"Signed {len(manifest['checksums'])} artifact(s) -> {args.out}")
        return 0
    if args.cmd == "verify":
        key = os.environ[args.key_env]
        bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
        ok = verify_manifest_signature(bundle["manifest"], bundle["signature"], key)
        print("SIGNATURE OK" if ok else "SIGNATURE INVALID")
        return 0 if ok else 1
    if args.cmd == "audit-export":
        print(json.dumps(export_redacted_audit(args.outputs, args.out), indent=2))
        return 0
    print(json.dumps(apply_retention_policy(args.outputs, keep_days=args.keep_days, keep_latest=args.keep_latest), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
