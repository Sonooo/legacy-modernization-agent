// Parse in-memory inputs only. Never load or execute legacy modules.
const ts = require("typescript");
const crypto = require("node:crypto");
const fs = require("node:fs");

function analyze({path, text}) {
  const kind = /\.tsx$/i.test(path) ? ts.ScriptKind.TSX :
    /\.[cm]?ts$/i.test(path) ? ts.ScriptKind.TS : ts.ScriptKind.JSX;
  const file = ts.createSourceFile(path, text, ts.ScriptTarget.Latest, true, kind);
  const line = pos => file.getLineAndCharacterOfPosition(pos).line + 1;
  const span = n => ({line_start: line(n.getStart(file)), line_end: line(Math.max(n.getStart(file), n.end - 1))});
  const raw = n => n ? n.getText(file) : "";
  const key = n => n && (ts.isStringLiteralLike(n) || ts.isIdentifier(n)) ? n.text : raw(n);
  const safe = value => value.replace(/(['"]?(?:privateKey|publicKey|merchantId|password|secret|apiKey|accessToken|clientSecret)['"]?\s*[:=]\s*)(["'\x60])(?:\\.|(?!\2)[^\\])*\2/gi, '$1"[redacted]"');
  const source = n => safe(raw(n));
  const objects = [], rules = [], imports = [], exports = {}, routes = [], calls = [];
  const diagnostics = file.parseDiagnostics.map(d => ({
    line: line(d.start || 0), message: ts.flattenDiagnosticMessageText(d.messageText, " ")
  }));
  const routers = new Set(["app", "router"]);
  const models = new Map(), variables = new Map(), inline = new Map();
  const functions = new Map(), ids = new Set();
  let jsx = false;
  function object(n, name, type) {
    objects.push({name, type, ...span(n), source_path: path});
  }
  function rule(n, ctx, type, role, details = {}, name = ctx.owner) {
    const snippet = source(n);
    const seed = [path, n.getStart(file), type, role, snippet].join(":");
    const id = "RULE-" + crypto.createHash("sha256").update(seed).digest("hex").slice(0, 16);
    if (ids.has(id)) throw Error("Duplicate rule at " + path + ":" + span(n).line_start);
    ids.add(id);
    const r = {id, type, description: role + (name ? " in " + name : ""),
      raw_snippet: snippet, provenance: {source_path: path, source_type: "code", ...span(n),
        object_name: name || null, object_type: role},
      javascript: {owner: ctx.owner, role, ...details}};
    if (ctx.arm) {
      ctx.arm.action_ids.push(id);
      r.parent_branch_id = ctx.arm.id;
    }
    rules.push(r);
    return r;
  }

  function binding(specifier, local, imported, n) {
    imports.push({specifier, local, imported, ...span(n)});
  }
  function exported(n) {
    return n.modifiers?.some(m => m.kind === ts.SyntaxKind.ExportKeyword);
  }
  function declare(n, name, value) {
    if (!name || !value) return;
    variables.set(name, value);
    if (ts.isFunctionLike(value)) {
      functions.set(value, name);
      object(n, name, /^[A-Z]/.test(name) ? "component" : "handler");
    }
    if (ts.isNewExpression(value)) models.set(name, raw(value.expression));
    if (ts.isCallExpression(value)) {
      const callee = raw(value.expression);
      if (["express", "Router", "express.Router"].includes(callee) || callee.endsWith(".Router")) routers.add(name);
      if (callee.endsWith(".model")) object(n, key(value.arguments[0]), "model");
    }
  }
  function declarations(n) {
    if (ts.isImportDeclaration(n)) {
      const c = n.importClause, spec = key(n.moduleSpecifier);
      if (!c) binding(spec, "", "", n);
      if (c?.name) binding(spec, key(c.name), "default", n);
      const names = c?.namedBindings;
      if (names && ts.isNamespaceImport(names)) binding(spec, key(names.name), "*", n);
      for (const e of names?.elements || []) binding(spec, key(e.name), key(e.propertyName || e.name), n);
    }
    if (ts.isVariableDeclaration(n)) {
      const v = n.initializer;
      if (ts.isIdentifier(n.name)) {
        declare(n, key(n.name), v);
        if (exported(n.parent.parent)) exports[key(n.name)] = key(n.name);
      }
      const req = v && ts.isPropertyAccessExpression(v) ? v.expression : v;
      if (req && ts.isCallExpression(req) && raw(req.expression) === "require" && req.arguments[0]) {
        const spec = key(req.arguments[0]);
        if (ts.isIdentifier(n.name)) binding(spec, key(n.name), req === v ? "default" : key(v.name), n);
        for (const e of n.name.elements || []) binding(spec, key(e.name), key(e.propertyName || e.name), n);
      }
    }
    if (ts.isFunctionDeclaration(n)) {
      const name = key(n.name) || "default";
      declare(n, name, n);
      if (exported(n)) exports[n.modifiers.some(m => m.kind === ts.SyntaxKind.DefaultKeyword) ? "default" : name] = name;
    }
    if (ts.isExportAssignment(n)) {
      exports.default = ts.isIdentifier(n.expression) ? key(n.expression) : "default";
      if (!ts.isIdentifier(n.expression)) declare(n, "default", n.expression);
    }
    if (ts.isExportDeclaration(n)) {
      for (const e of n.exportClause?.elements || []) {
        const local = key(e.propertyName || e.name);
        exports[key(e.name)] = local;
        if (n.moduleSpecifier) binding(key(n.moduleSpecifier), local, local, n);
      }
    }
    if (ts.isBinaryExpression(n) && n.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
      const left = raw(n.left), v = n.right;
      const match = /^(?:module\.)?exports\.(\w+)$/.exec(left);
      if (match || left === "module.exports") {
        const name = match?.[1] || "default";
        if (ts.isObjectLiteralExpression(v) && !match) {
          for (const p of v.properties) {
            if (!p.name) continue;
            const local = key(p.name);
            exports[local] = p.initializer && ts.isIdentifier(p.initializer) ? key(p.initializer) : local;
            declare(p, local, p.initializer || p);
          }
        } else {
          exports[name] = ts.isIdentifier(v) ? key(v) : name;
          if (!ts.isIdentifier(v)) declare(n, name, v);
        }
      }
    }
    ts.forEachChild(n, declarations);
  }
  declarations(file);

  function decision(n, ctx, control, test, parts) {
    const start = rules.length;
    if (control !== "try") visit(test, ctx);
    const dependencies = rules.slice(start)
      .filter(r => r.parent_branch_id === ctx.arm?.id)
      .map(r => r.id);
    const d = rule(n, ctx, "decision", "branch", {condition_rule_ids: dependencies});
    d.control = control;
    d.condition = control === "try" ? "success" : source(test);
    d.branches = [];
    for (const [kind, condition, body, outcome, anchor] of parts) {
      const arm = {id: d.id + ":" + (d.branches.length + 1), kind, condition,
        action_ids: [], implicit: !body.length, ...span(anchor || body[0] || n)};
      if (body.length) arm.line_end = span(body.at(-1)).line_end;
      if (outcome) arm.outcome = outcome;
      d.branches.push(arm);
      const statements = body.flatMap(child => ts.isBlock(child) && child.statements.length
        ? [...child.statements] : [child]);
      for (const child of statements) {
        const nested = {...ctx, arm};
        const before = arm.action_ids.length;
        visit(child, nested);
        if (arm.action_ids.length === before) {
          const empty = ts.isEmptyStatement(child) || (ts.isBlock(child) && !child.statements.length);
          if (empty) {
            arm.implicit = true;
            arm.outcome = "no_op";
          } else rule(child, nested, "process", "action");
        }
      }
    }
    return d;
  }
  function properties(obj) {
    if (!obj || !ts.isObjectLiteralExpression(obj)) return {};
    return Object.fromEntries(obj.properties.filter(p => p.name).map(p => [
      key(p.name), p.initializer && ts.isObjectLiteralExpression(p.initializer)
        ? properties(p.initializer) : source(p.initializer || p)
    ]));
  }
  function handlers(nodes) {
    return nodes.flatMap(n => {
      if (ts.isArrayLiteralExpression(n)) return handlers(n.elements);
      if (ts.isFunctionLike(n)) {
        const name = "inline@" + n.getStart(file);
        inline.set(n, name);
        return [name];
      }
      if (ts.isCallExpression(n) && raw(n.expression) === "require" && n.arguments.length) {
        const alias = "mount@" + n.getStart(file);
        binding(key(n.arguments[0]), alias, "default", n);
        return [alias];
      }
      return [source(n)];
    });
  }
  const dbOps = new Set(["find","findById","findOne","findOneAndUpdate","findByIdAndUpdate",
    "findByIdAndDelete","updateMany","updateOne","deleteOne","deleteMany","remove","save",
    "create","insertMany","aggregate","bulkWrite","countDocuments","findOneAndDelete"]);
  function call(n, ctx) {
    const callee = raw(n.expression), args = n.arguments;
    const obj = raw(n.expression.expression), method = key(n.expression.name);
    const chain = ts.isPropertyAccessExpression(n.expression) && ts.isCallExpression(n.expression.expression)
      ? n.expression.expression : null;
    const chained = chain && raw(chain.expression).endsWith(".route");
    if ((routers.has(obj) || chained) && /^(get|post|put|delete|patch|use|param|all|options|head)$/.test(method)) {
      const first = chained ? chain.arguments[0] : args[0];
      const literal = first && ts.isStringLiteralLike(first);
      const address = literal ? key(first) : method === "use" ? "" : source(first);
      const steps = handlers([...args].slice(chained || (!literal && method === "use") ? 0 : 1));
      const name = method.toUpperCase() + " " + address;
      const details = {method: method.toUpperCase(), path: address, handlers: steps,
        router: chained ? raw(chain.expression.expression) : obj};
      object(n, name, "route");
      const r = rule(n, ctx, "process", "route", details, name);
      routes.push({...details, rule_id: r.id, position: n.getStart(file), ...span(n)});
      if (!literal && method !== "use") diagnostics.push({line: span(n).line_start, message: "Dynamic route path needs review"});
      return;
    }
    if (callee === "require") return;
    if (ts.isPropertyAccessExpression(n.expression) && ["pre", "post"].includes(method)
        && /schema$/i.test(obj)) rule(n, ctx, "process", "schema_hook", {method, event: key(args[0])});
    if (dbOps.has(method) && (models.has(obj) || /^[A-Z]/.test(obj) || method === "save")) {
      const operations = [];
      function collect(node) {
        if (ts.isPropertyAssignment(node) && key(node.name).startsWith("$")) {
          operations.push({operator: key(node.name), fields: properties(node.initializer), ...span(node)});
        }
        ts.forEachChild(node, collect);
      }
      for (const arg of args) collect(ts.isIdentifier(arg) && variables.has(key(arg)) ? variables.get(key(arg)) : arg);
      const model = models.get(obj) || obj;
      rule(n, ctx, "data_access", "query", {model, method, operations,
        mutation: !["find","findById","findOne","aggregate","countDocuments"].includes(method)});
    } else if (callee === "fetch" || /^axios(?:\.|$)/.test(callee)) {
      const options = properties(args[1]);
      rule(n, ctx, "process", "api", {url: source(args[0]),
        method: (options.method || (method || "GET")).replace(/['"]/g, "").toUpperCase()});
    } else if (/^(check|body|param|validationResult|expressJwt|jwt\.|bcrypt\.)/.test(callee)) {
      rule(n, ctx, "process", "validation", {callee});
    } else if (/^(gateway\.|braintree\.|transporter\.|nodemailer\.|sendEmail)/.test(callee)) {
      rule(n, ctx, "process", "integration", {callee});
    } else if (/^(?:React\.)?use[A-Z]/.test(callee) || /^(?:localStorage|sessionStorage)\./.test(callee)) {
      rule(n, ctx, "process", "state", {callee});
    } else if (/^(next|res\.)/.test(callee) && !["status","cookie"].includes(method)) {
      rule(n, ctx, "process", "response", {callee});
    } else if (["catch", "then", "finally"].includes(method)) {
      rule(n, ctx, "process", "continuation", {method});
    }
    if (imports.some(i => i.local === callee.split(".")[0]) || functionsHas(callee)) {
      calls.push({owner: ctx.owner, callee, ...span(n)});
    }
  }
  function functionsHas(name) {
    return functions.has(variables.get(name));
  }
  function visit(n, ctx) {
    if (!n) return;
    if (ts.isFunctionLike(n)) {
      const owner = inline.get(n) || functions.get(n);
      if (owner) {
        ctx = {...ctx, owner};
        rule(n, ctx, "process", /^[A-Z]/.test(owner) ? "component" : "handler",
          {parameters: n.parameters.map(p => source(p.name)),
           async: !!n.modifiers?.some(m => m.kind === ts.SyntaxKind.AsyncKeyword)});
      }
    }
    if (ts.isIfStatement(n) || ts.isConditionalExpression(n)) {
      const ternary = ts.isConditionalExpression(n);
      const test = ternary ? n.condition : n.expression;
      const yes = ternary ? n.whenTrue : n.thenStatement;
      const no = ternary ? n.whenFalse : n.elseStatement;
      decision(n, ctx, ternary ? "ternary" : "if", test, [
        ["then", source(test), [yes]], ["else", null, no ? [no] : [], no ? null : "fallthrough"]
      ]);
      return;
    }
    if (ts.isSwitchStatement(n)) {
      const clauses = n.caseBlock.clauses;
      const arms = clauses.map((c, i) => {
        const last = c.statements.at(-1);
        const terminal = last && (ts.isReturnStatement(last) || ts.isThrowStatement(last)
          || ts.isBreakStatement(last) || ts.isContinueStatement(last));
        return [c.expression ? "case" : "else", c.expression ? source(c.expression) : null,
          c.statements, terminal ? null : i + 1 < clauses.length ? "fallthrough" : "exit", c];
      });
      if (!arms.some(a => a[0] === "else")) arms.push(["else", null, [], "fallthrough"]);
      const r = decision(n, ctx, "switch", n.expression, arms);
      for (const [i, arm] of r.branches.entries()) {
        if (arm.outcome === "fallthrough" && i + 1 < clauses.length) arm.next_branch_id = r.branches[i+1].id;
      }
      return;
    }
    if (ts.isBinaryExpression(n)) {
      const op = raw(n.operatorToken);
      if (["&&", "||", "??"].includes(op)) {
        const condition = source(n.left);
        const take = ["then", condition, [n.right]];
        const skip = ["else", null, [], "short_circuit"];
        if (op !== "&&") {
          take[0] = "else"; take[1] = null;
          skip[0] = "then"; skip[1] = condition;
        }
        decision(n, ctx, op, n.left, op === "&&" ? [take,skip] : [skip,take]);
        return;
      }
      if (["=", "+=", "-=", "*=", "/="].includes(op)) {
        const exportName = /^(?:module\.)?exports\.(\w+)$/.exec(raw(n.left));
        if (exportName) ctx = {...ctx, owner: exportName[1]};
        else if (raw(n.left) !== "module.exports") {
          rule(n, ctx, "calculation", "assignment", {target: source(n.left), operator: op, expression: source(n.right)});
        }
      }
    }
    if (ts.isTryStatement(n)) {
      let attempt;
      if (n.catchClause) attempt = decision(n, ctx, "try", n.tryBlock, [
        ["then", "success", [n.tryBlock]], ["else", null, [n.catchClause.block], "exception"]
      ]);
      else visit(n.tryBlock, ctx);
      if (n.finallyBlock) {
        const cleanup = rule(n.finallyBlock, ctx, "process", "finally");
        if (attempt) attempt.javascript.finally_id = cleanup.id;
        visit(n.finallyBlock, ctx);
      }
      return;
    }
    if (ts.isForOfStatement(n) || ts.isForInStatement(n)) {
      decision(n, ctx, ts.isForOfStatement(n) ? "for_of" : "for_in", n.expression, [
        ["then", source(n.expression), [n.statement], "repeat"], ["else", null, [], "exit"]
      ]);
      return;
    }
    if (ts.isVariableDeclaration(n) && n.initializer && ts.isBinaryExpression(n.initializer)
        && ["+", "-", "/", "*", "%", "**"].includes(raw(n.initializer.operatorToken))) {
      rule(n, ctx, "calculation", "calculation", {target: source(n.name), expression: source(n.initializer)});
    }
    if (ts.isCallExpression(n)) call(n, ctx);
    if ((ts.isNewExpression(n) || ts.isCallExpression(n)) && /^(?:mongoose\.)?Schema$/.test(raw(n.expression))) {
      const name = key(n.parent.name) || ctx.owner;
      object(n, name, "schema");
      rule(n, ctx, "data_access", "schema", {fields: properties(n.arguments?.[0]),
        options: properties(n.arguments?.[1])}, name);
    }
    if (ts.isPropertyAccessExpression(n) && raw(n.expression) === "process.env") {
      rule(n, ctx, "constant", "env", {variable: key(n.name)});
    }
    if (ts.isForStatement(n) || ts.isWhileStatement(n) || ts.isDoStatement(n)) {
      const test = n.condition || n.expression;
      if (test) {
        if (n.initializer) visit(n.initializer, ctx);
        const loop = decision(n, ctx, ts.isDoStatement(n) ? "do_while" : "loop", test, [
          ["then", source(test), [n.statement], "repeat"], ["else", null, [], "exit"]
        ]);
        if (ts.isDoStatement(n)) loop.javascript.minimum_iterations = 1;
        if (n.incrementor) visit(n.incrementor, {...ctx, arm: loop.branches[0]});
        return;
      }
    }
    if (ts.isReturnStatement(n) || ts.isThrowStatement(n) || ts.isBreakStatement(n)
        || ts.isContinueStatement(n)) {
      rule(n, ctx, "process", "exit", {outcome: ts.tokenToString(n.getFirstToken().kind)});
    }
    if (ts.isJsxOpeningElement(n) || ts.isJsxSelfClosingElement(n)) {
      jsx = true;
      const tag = raw(n.tagName);
      const props = Object.fromEntries(n.attributes.properties.filter(p => p.name).map(p =>
        [key(p.name), p.initializer ? source(p.initializer) : "true"]));
      if (/Route$/.test(tag) || tag === "Redirect" || tag === "Navigate") {
        rule(n, ctx, "process", "navigation", {tag, props});
      } else if (["form", "input", "select", "textarea", "button"].includes(tag) ||
                 Object.keys(props).some(k => /^on[A-Z]/.test(k))) {
        rule(n, ctx, "process", "form", {tag, props});
      }
      if (/^[A-Z]/.test(tag)) calls.push({owner: ctx.owner, callee: tag, ...span(n)});
    }
    ts.forEachChild(n, child => { visit(child, ctx); });
  }
  visit(file, {owner: null});
  const classification = diagnostics.length ? "unsupported" : !file.statements.length ? "empty" :
    routes.length ? "routing" :
    rules.some(r => r.javascript.role === "schema") ? "model" :
    jsx ? "presentation" : rules.length ? "logic" :
    imports.length || Object.keys(exports).length ? "module" : "unclassified";
  return {path, objects, rules, imports, exports, routes, calls, diagnostics, classification};
}

const inputs = JSON.parse(fs.readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(inputs.map(analyze)));
