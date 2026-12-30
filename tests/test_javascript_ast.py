"""JavaScript extraction and Express workflow regressions."""

import json
from pathlib import Path

import pytest

from agents.design_agent import DesignAgent
from agents.inventory_agent import InventoryAgent
from agents.rule_extraction_agent import RuleExtractionAgent
from core.generation import ServiceAdapter
from core.parser import JavaScriptParser
from core.structured_rules import branch_gaps
from core.workflows import reconstruct


def parse(source, name="sample.js"):
    tree = JavaScriptParser().parse_text(source, name)
    assert not tree["diagnostics"]
    return tree


def role(tree, key):
    return [r for r in tree["rules"] if r["javascript"]["role"] == key]


def test_nested_typescript_branches():
    source = """export function fee(n: number, vip: boolean) {
  if (n > 100) {
    if (vip) return 0;
    else return 1;
  } else if (n === 100) return 2;
  return 3;
}"""
    tree = parse(source, "fees.ts")
    outer, inner, alternative = role(tree, "branch")
    assert outer["condition"] == "n > 100"
    assert outer["provenance"]["line_end"] == 5
    assert outer["branches"][0]["action_ids"] == [inner["id"]]
    assert outer["branches"][1]["action_ids"] == [alternative["id"]]
    assert alternative["branches"][1]["outcome"] == "fallthrough"
    assert "parent_branch_id" not in role(tree, "exit")[-1]
    index = {r["id"]: r for r in tree["rules"]}
    for decision in (outer, inner, alternative):
        for arm in decision["branches"]:
            for rid in arm["action_ids"]:
                assert index[rid]["parent_branch_id"] == arm["id"]
    assert parse(source, "fees.ts")["rules"] == tree["rules"]


def test_switch_default_and_fallthrough():
    tree = parse("function status(x) {switch (x) {case 'a': case 'b': return 1; default: return 0;}}")
    a, b, default = role(tree, "branch")[0]["branches"]
    assert a["implicit"] and a["next_branch_id"] == b["id"]
    assert b["action_ids"] and default["action_ids"]
    assert default["kind"] == "else"


def test_short_circuit_and_try_catch():
    tree = parse("""export async function load(x) {
      try { return (x && await fetch('/ok')) || (x ?? 'none'); }
      catch(e) { throw e; }
      finally { cleanup(); }
    }""")
    decisions = role(tree, "branch")
    assert {d["control"] for d in decisions} == {"try", "&&", "||", "??"}
    assert decisions[0]["branches"][1]["outcome"] == "exception"
    for d in decisions[1:]:
        assert sum(a.get("outcome") == "short_circuit" for a in d["branches"]) == 1


@pytest.mark.parametrize("filename", ["Guard.js", "Guard.jsx", "Guard.tsx"])
def test_jsx_role_guard_redirect_form_and_state(filename):
    tree = parse("""const Guard = () => {
      const [name, setName] = useState("");
      return <Route render={props => loggedIn() && user.role === 1
        ? <form onSubmit={save}><input value={name}/></form>
        : <Redirect to="/signin"/>} />;
    };
    export default Guard;""", filename)
    assert tree["classification"] == "presentation"
    assert {r["control"] for r in role(tree, "branch")} == {"&&", "ternary"}
    assert role(tree, "state")[0]["javascript"]["callee"] == "useState"
    assert role(tree, "form")[0]["javascript"]["props"]["onSubmit"] == "{save}"
    assert role(tree, "navigation")[-1]["javascript"]["tag"] == "Redirect"


def test_mongoose_schema_and_document_mutations():
    tree = parse("""const schema = new mongoose.Schema({
        owner: {type: ObjectId, ref: 'User', required: true},
        state: {type: String, enum: ['open','closed'], default: 'open'}
    }, {timestamps: true});
    schema.pre('save', validate);
    exports.create = async req => {
        const doc = new Order(req.body);
        await doc.save();
        await User.updateOne({}, {$push: {orders: doc.id}});
    };""")
    schema = role(tree, "schema")[0]["javascript"]
    assert schema["fields"]["owner"]["required"] == "true"
    assert schema["fields"]["state"]["enum"] == "['open','closed']"
    assert schema["options"]["timestamps"] == "true"
    assert role(tree, "schema_hook")[0]["javascript"]["event"] == "save"
    save, update = role(tree, "query")
    assert save["javascript"]["model"] == "Order"
    assert update["javascript"]["operations"][0]["operator"] == "$push"


def test_no_execution_no_comment_matches_and_redaction(tmp_path):
    marker = tmp_path / "never"
    tree = parse(f"""require('fs').writeFileSync({json.dumps(str(marker))}, 'oops');
    // router.get('/fake', fake)
    const text = "if (fake) Order.save()";
    braintree.connect({{privateKey: 'example-password'}});
    """)
    assert not marker.exists()
    assert not tree["routes"] and not role(tree, "branch") and not role(tree, "query")
    assert "example-password" not in json.dumps(tree)


def project(tmp_path, files):
    src = tmp_path / "src"
    for name, code in files.items():
        path = src / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(code, encoding="utf-8")
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"legacy": {"language": "MERN", "source_paths": [str(src)]},
                               "output": {"outputs_dir": str(tmp_path / "out")}}))
    inventory = InventoryAgent(cfg).run()
    assert inventory.ok
    return cfg, RuleExtractionAgent(cfg).run()


def test_order_pipeline_with_mount_alias_param_and_mutations(tmp_path):
    cfg, result = project(tmp_path, {
        "app.js": "const orders = require('./routes'); app.use('/api', orders);",
        "routes/index.js": """
          const router = require('express').Router();
          const {auth, getUser, purchases, stock, create: place} = require('../controller');
          router.param('id', getUser);
          router.post('/orders/:id', [auth, purchases], stock, place);
          module.exports = router;
        """,
        "controller.js": """
          const {save} = require('./store');
          exports.auth = (req,res,next) => { if (!req.user) return res.status(401).end(); next(); };
          exports.getUser = (req,res,next) => next();
          exports.purchases = req => User.updateOne({}, {$push: {orders: req.order}});
          exports.stock = req => {
            const ops = req.products.map(p => ({updateOne:{update:{$inc:{stock:-p.count}}}}));
            Product.bulkWrite(ops);
          };
          exports.create = req => save(req.body);
        """,
        "store.js": "export function save(data) { const order = new Order(data); return order.save(); }",
        "client.js": "export const submit = id => fetch(\x60\x24{API}/orders/\x24{id}\x60, {method: 'POST'});",
        "empty.js": "",
        "styles.css": ".cart {}",
    })
    assert result.ok, result.errors
    data = json.loads(Path(result.outputs[0]).read_text())
    assert set(data["classifications"].values()) >= {"asset", "empty", "routing"}
    graph = data["analysis"]
    assert not graph["issues"]
    flow, = graph["workflows"]
    assert flow["trigger"] == {"method": "POST", "path": "/api/orders/:id"}
    assert [s["symbol"] for s in flow["steps"]] == ["getUser", "auth", "purchases", "stock", "create"]
    assert all(step["resolved"] for step in flow["steps"])
    assert [e["method"] for e in flow["side_effects"]] == ["updateOne", "bulkWrite", "save"]
    assert flow["side_effects"][1]["operations"][0]["fields"] == {"stock": "-p.count"}
    assert flow["clients"][0]["owner"] == "submit"
    design = DesignAgent(cfg).run()
    assert json.loads(Path(design.outputs[0]).read_text())["workflows"] == [flow]
    assert not branch_gaps(result.records, {"rule_mappings": design.records})
    with pytest.raises(ValueError, match="JavaScript"):
        ServiceAdapter(design.records).rule(design.records[0])


def test_esm_reexport_nested_mounts_and_inline_callback():
    files = {
        "app.ts": "import v1 from './v1'; app.use('/api', v1);",
        "v1.ts": "import sub from './sub'; router.use('/v1', sub); export default router;",
        "sub.ts": """import {read as get} from './api'; router.get('/items', (r,s,n)=>n(), get);
                     export default router;""",
        "api.ts": "export {list as read} from './controller';",
        "controller.ts": "export function list() { return Item.find(); }",
    }
    trees = JavaScriptParser().parse_many(files)
    flow, = reconstruct(trees.values(), files)["workflows"]
    assert flow["trigger"]["path"] == "/api/v1/items"
    assert flow["steps"][0]["resolved"]
    assert flow["steps"][1]["symbol"] == "list"


def test_missing_local_import_and_handler_become_questions(tmp_path):
    _, result = project(tmp_path, {"routes.js": """
      const {missing} = require('./missing'); router.get('/test', missing);
    """})
    assert result.ok
    assert any("Unresolved import" in q["context"] for q in result.questions)
    assert any("Unresolved handler" in q["context"] for q in result.questions)


def test_parse_diagnostics_block_incomplete_extraction(tmp_path):
    _, result = project(tmp_path, {"bad.js": "exports.save = () => { if (x) return 1;"})
    assert not result.ok
    assert any("bad.js:" in error for error in result.errors)


def test_global_middleware_only_applies_before_mount_and_params_follow_url():
    files = {
        "app.js": """const auth = (r,s,n) => n(); const late = (r,s,n) => n();
          app.use(auth); app.use('/api', require('./routes')); app.use(late);""",
        "routes.js": """const router = require('express').Router();
          router.param('id', (req,res,next) => next());
          router.param('org', (req,res,next) => next());
          router.get('/:org/:id', (req,res) => res.end());
          module.exports = router;""",
    }
    trees = JavaScriptParser().parse_many(files)
    steps = reconstruct(trees.values(), files)["workflows"][0]["steps"]
    assert [s["role"] for s in steps] == ["middleware", "parameter", "parameter", "handler"]
    assert steps[0]["name"] == "auth"
    assert steps[1]["registration_id"] == trees["routes.js"]["routes"][1]["rule_id"]


def test_nested_condition_dependencies_and_ordered_branch_actions():
    tree = parse("if (active && ready) { debit(); log(); return true; } else { refund(); }")
    logical, decision = role(tree, "branch")
    assert decision["javascript"]["condition_rule_ids"] == [logical["id"]]
    index = {r["id"]: r for r in tree["rules"]}
    assert [index[i]["raw_snippet"] for i in decision["branches"][0]["action_ids"]] == [
        "debit();", "log();", "return true;"
    ]


def test_transitive_dependency_change_invalidates_review(tmp_path):
    cfg, result = project(tmp_path, {
        "routes.js": "import {load} from './handler'; router.get('/load', load);",
        "handler.js": "import {fetchAll} from './store'; export const load = () => fetchAll();",
        "store.js": "export const fetchAll = () => Product.find();",
        "other.js": "export const other = () => true;",
    })
    path = Path(result.outputs[0])
    payload = json.loads(path.read_text())
    for r in payload["rules"]:
        r["coverage_status"] = "covered"
    path.write_text(json.dumps(payload))
    (tmp_path / "src/store.js").write_text("export const fetchAll = () => Product.find({active:true});")
    rerun = RuleExtractionAgent(cfg).run()
    for rule in rerun.records:
        name = Path(rule["provenance"]["source_path"]).name
        assert rule["coverage_status"] == ("covered" if name == "other.js" else "pending")


def test_unexported_symbols_never_resolve_as_handlers():
    files = {"routes.js": "import {save} from './store'; router.post('/save', save);",
             "store.js": "function save() { return Item.create(); }"}
    graph = reconstruct(JavaScriptParser().parse_many(files).values(), files)
    assert not graph["workflows"][0]["steps"][0]["resolved"]
    assert graph["issues"]


def test_route_spelling_needs_review_instead_of_silent_normalization():
    files = {"routes.js": "router.get('order/all/:userId', (r,s) => s.end());"}
    graph = reconstruct(JavaScriptParser().parse_many(files).values(), files)
    assert graph["issues"]
    assert graph["workflows"][0]["declared_path"] == "order/all/:userId"
