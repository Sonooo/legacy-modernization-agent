"""CLI for guided business review (P15).

Examples:
    python scripts/business_review.py list --unresolved
    python scripts/business_review.py show RULE-12345678
    python scripts/business_review.py answer Q-12345678 --answer "Yes" --by "SME" --revision <rev>
    python scripts/business_review.py map RULE-12345678 --equivalent "OrdersService" --by "Lead" --revision <rev>
    python scripts/business_review.py deprecate RULE-12345678 --reason "Dead branch" --evidence "ticket-42" --by "Lead" --revision <rev>
    python scripts/business_review.py approve --by "Sponsor" --role approver
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.business_review import BusinessReviewStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default="project.config.json")
    sub = parser.add_subparsers(dest="command", required=True)

    ls = sub.add_parser("list")
    ls.add_argument("--query", default="")
    ls.add_argument("--module", default=None)
    ls.add_argument("--type", dest="rule_type", default=None)
    ls.add_argument("--status", dest="review_status", default=None)
    ls.add_argument("--unresolved", action="store_true")

    show = sub.add_parser("show")
    show.add_argument("rule_id")

    impact = sub.add_parser("impact")
    impact.add_argument("rule_id")

    ans = sub.add_parser("answer")
    ans.add_argument("question_id")
    ans.add_argument("--answer", required=True)
    ans.add_argument("--by", required=True)
    ans.add_argument("--role", default="reviewer")
    ans.add_argument("--revision", required=True)

    mp = sub.add_parser("map")
    mp.add_argument("rule_id")
    mp.add_argument("--equivalent", required=True)
    mp.add_argument("--layer", default=None)
    mp.add_argument("--by", required=True)
    mp.add_argument("--role", default="reviewer")
    mp.add_argument("--revision", required=True)

    dep = sub.add_parser("deprecate")
    dep.add_argument("rule_id")
    dep.add_argument("--reason", required=True)
    dep.add_argument("--evidence", required=True)
    dep.add_argument("--by", required=True)
    dep.add_argument("--role", default="reviewer")
    dep.add_argument("--revision", required=True)

    app = sub.add_parser("approve")
    app.add_argument("--by", required=True)
    app.add_argument("--role", default="approver")
    app.add_argument("--notes", default="")

    args = parser.parse_args()
    store = BusinessReviewStore(config_path=args.config)

    if args.command == "list":
        out = store.list_items(
            query=args.query, module=args.module, rule_type=args.rule_type,
            review_status=args.review_status, unresolved=True if args.unresolved else None,
        )
    elif args.command == "show":
        out = store.get_rule_detail(args.rule_id)
    elif args.command == "impact":
        out = store.compute_impact(args.rule_id)
    elif args.command == "answer":
        out = store.answer_question(
            args.question_id, args.answer, reviewer=args.by, role=args.role, expected_revision=args.revision
        )
    elif args.command == "map":
        out = store.update_mapping(
            args.rule_id, args.equivalent, reviewer=args.by, role=args.role,
            expected_revision=args.revision, modern_layer=args.layer,
        )
    elif args.command == "deprecate":
        out = store.deprecate_rule(
            args.rule_id, args.reason, reviewer=args.by, role=args.role,
            expected_revision=args.revision, evidence=args.evidence,
        )
    else:
        out = store.approve_plan(approver=args.by, role=args.role, notes=args.notes)

    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
