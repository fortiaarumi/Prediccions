"""Dry-run or explicitly apply a source-independent validated quote snapshot."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapters.quote_refresh import atomic_write_json, file_sha256, prepare_refresh


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", required=True, help="Validated quote snapshot JSON")
    parser.add_argument("--target-data", default="web/data/data.json", help="PPL export JSON to refresh")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--dry-run", action="store_true", help="Report planned changes without writing")
    action.add_argument("--apply", action="store_true", help="Atomically write an eligible current snapshot")
    args = parser.parse_args(argv)

    target = Path(args.target_data)
    try:
        expected_digest = file_sha256(target)
        source_data = json.loads(target.read_text(encoding="utf-8"))
        snapshot = json.loads(Path(args.snapshot).read_text(encoding="utf-8"))
        proposed, plan = prepare_refresh(source_data, snapshot)
        plan["target_data"] = str(target.resolve())
        plan["target_sha256"] = expected_digest
        plan["write_requested"] = bool(args.apply)
        if args.apply:
            if not plan["publishable_if_applied"] or not plan["updated_matches"]:
                print(json.dumps(plan, ensure_ascii=False, indent=2))
                return 3
            atomic_write_json(target, proposed, expected_digest)
            plan["writes_performed"] = True
            plan["changes"]["writes_performed"] = True
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
