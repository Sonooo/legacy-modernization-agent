"""Structured decisions, calculations and evidence across pipeline stages."""

import json
from pathlib import Path

import pytest

from agents.build_agent import exports_symbol
from agents.design_agent import DesignAgent
from agents.rule_extraction_agent import RuleExtractionAgent
from core.structured_rules import branch_gaps


def extract(text, sql=True):
    artifact = {"path": "sample.sql" if sql else "sample.cbl",
                "type": "db_script" if sql else "code"}
    return RuleExtractionAgent()._extract_rules_from_text(text, artifact)["rules"]


@pytest.mark.parametrize("sql", [True, False])
def test_order_rule_captures_rate_and_both_outcomes(sql):
    path = "examples/db/VALIDATE_ORDER.sql" if sql else "examples/ORDER-VALIDATION.cbl"
    text = Path(path).read_text()
    rules = extract(text, sql)
    index = {rule["id"]: rule for rule in rules}
    assert len(index) == len(rules) == 7
    assert [r["id"] for r in extract(text, sql)] == list(index)
    assert any(r.get("expression") == "0.10" for r in rules)
    decision = next(r for r in rules if "branches" in r)
    assert "10000" in decision["condition"]
    assert decision["provenance"]["line_end"] == (14 if sql else 22)
    yes, no = decision["branches"]
    assert [yes["kind"], no["kind"]] == ["then", "else"]
    for arm in (yes, no):
        assert len(arm["action_ids"]) == 2
        for rid in arm["action_ids"]:
            assert index[rid]["parent_branch_id"] == arm["id"]
    eligible, discounted = [index[i] for i in yes["action_ids"]]
    assert eligible["expression"] == "'Y'"
    assert discounted["expression"] == ("p_order_amount * (1 - v_discount_rate)" if sql
                                        else "WS-ORDER-AMOUNT * (1 - WS-DISCOUNT-RATE)")
    assert [index[i]["expression"] for i in no["action_ids"]] == [
        "'N'", "p_order_amount" if sql else "WS-ORDER-AMOUNT"
    ]


def test_nested_sql_elsif_comments_and_multiline_assignment():
    rules = extract("""CREATE PROCEDURE P IS
BEGIN
  -- IF ignored THEN
  IF x > 0 THEN
    IF flag = 1 THEN val := 'ELSE; END IF'; END IF;
  ELSIF x = 0 THEN
    val := ROUND(
      base * 0.10, 2);
  ELSE /* IF invalid THEN */ val := 0;
  END IF;
END P;""")
    outer, inner = [r for r in rules if r["type"] == "db_decision"]
    first, middle, last = outer["branches"]
    assert first["action_ids"] == [inner["id"]]
    assert middle["kind"] == "elsif" and middle["condition"] == "x = 0"
    assert inner["branches"][1]["implicit"]
    assert inner["branches"][1]["outcome"] == "fallthrough"
    assert rules[3]["expression"] == "'ELSE; END IF'"
    calc = next(r for r in rules if r["id"] in middle["action_ids"])
    assert calc["provenance"]["line_start"] == 7
    assert calc["provenance"]["line_end"] == 8
    assert calc["expression"] == "ROUND(\n      base * 0.10, 2)"
    assert last["action_ids"] == [rules[-1]["id"]]


@pytest.mark.parametrize("sql, text", [
    (True, """CREATE PROCEDURE P IS
BEGIN
  CASE tier
    WHEN 1 THEN amount := 10;
    WHEN 2 THEN amount := 20;
    ELSE amount := 0;
  END CASE;
END P;"""),
    (False, """EVALUATE tier
WHEN 1
 MOVE 10 TO amount
WHEN 2
 MOVE 20 TO amount
WHEN OTHER
 MOVE 0 TO amount
END-EVALUATE."""),
])
def test_selection_preserves_order_and_default(sql, text):
    rules = extract(text, sql)
    decision = next(r for r in rules if "branches" in r)
    assert decision["condition"] == "tier"
    assert [arm["condition"] for arm in decision["branches"]] == ["1", "2", None]
    assert [r["expression"] for r in rules if "target" in r] == ["10", "20", "0"]


def test_cobol_inline_nested_if_and_implicit_path():
    rules = extract("""IF A > 0
 IF B = 1 MOVE 'ELSE' TO FLAG ELSE MOVE 'N' TO FLAG END-IF
END-IF.""", False)
    outer, inner, yes, no = rules
    assert outer["branches"][0]["action_ids"] == [inner["id"]]
    assert outer["branches"][1]["implicit"]
    assert inner["condition"] == "B = 1"
    assert [b["action_ids"] for b in inner["branches"]] == [[yes["id"]], [no["id"]]]
    assert yes["expression"] == "'ELSE'"


def test_unclosed_conditional_requires_review():
    rules = extract("CREATE PROCEDURE P IS BEGIN IF flag THEN value := 1; END P;")
    assert rules[1]["review_reason"] == "Incomplete conditional block"


def test_design_lost_action_is_a_gap():
    rules = extract("IF X MOVE 1 TO Y ELSE MOVE 2 TO Y END-IF.", False)
    design = json.loads(json.dumps({"rule_mappings": [
        DesignAgent()._map_rule_to_modern(r, {}) for r in rules
    ]}))
    assert not branch_gaps(rules, design)
    design["rule_mappings"][0]["logic"]["branches"][1]["action_ids"].clear()
    assert branch_gaps(rules, design) == [rules[0]["id"]]


def test_reviews_survive_unrelated_file_changes(tmp_path):
    sources = [tmp_path / f"{n}.cbl" for n in range(2)]
    for source in sources:
        source.write_text("MOVE 10 TO VALUE-X.\n*> TODO verify amount")
    inventory = tmp_path / "inventory.json"
    inventory.write_text(json.dumps({"artefacts": [
        {"path": str(p), "type": "code"} for p in sources
    ]}))
    agent = RuleExtractionAgent()
    agent.outputs_root = tmp_path
    result = agent.run(inventory=inventory)
    for name, key, changes in [
        ("rules", "rules", {"coverage_status": "covered", "modern_equivalent": "pricing"}),
        ("business_questions", "questions", {"status": "answered", "answer": "confirmed"}),
    ]:
        path = tmp_path / "rules" / (name + ".json")
        payload = json.loads(path.read_text())
        for item in payload[key]:
            item.update(changes)
        path.write_text(json.dumps(payload))
    sources[1].write_text("MOVE 20 TO VALUE-X.\n*> TODO verify amount")
    result = agent.run(inventory=inventory)
    assert [r["coverage_status"] for r in result.records] == ["covered", "pending"]
    assert result.records[0]["modern_equivalent"] == "pricing"
    assert result.questions[0]["answer"] == "confirmed"
    assert result.questions[1]["status"] == "open"


def test_identical_inline_actions_retain_distinct_links():
    rules = extract("BEGIN IF x THEN n := 1; ELSE n := 1; END IF; END;")
    decision, yes, no = rules
    assert yes["id"] != no["id"]
    assert [arm["action_ids"] for arm in decision["branches"]] == [[yes["id"]], [no["id"]]]


def test_sql_assignment_with_case_expression_is_not_split():
    rules = extract("SET total = CASE WHEN qty > 0 THEN qty * price ELSE 0 END;")
    assert len(rules) == 1
    assert rules[0]["target"] == "total"
    assert rules[0]["expression"] == "CASE WHEN qty > 0 THEN qty * price ELSE 0 END"


def test_named_export_cannot_be_satisfied_by_a_comment():
    assert exports_symbol("export const RULE_a = () => 1;", "RULE_a")
    assert exports_symbol("export async function RULE_a() {}", "RULE_a")
    assert not exports_symbol("/* export const RULE_a = () => 1; */", "RULE_a")
    assert not exports_symbol("export const RULE_ab = () => 1;", "RULE_a")
