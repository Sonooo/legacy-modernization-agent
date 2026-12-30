"""Render the reviewed scalar resources as a Nest/Mongoose and Next workspace."""

from __future__ import annotations

import json
from pathlib import Path
import re

TEMPLATES = Path(__file__).with_name("app_templates")


def template(name):
    return (TEMPLATES / name).read_text(encoding="utf-8")


def resources(config, rules):
    schemas = {r["provenance"]["object_name"]: r for r in rules
               if r.get("javascript", {}).get("role") == "schema"}
    result = []
    for item in config.get("resources", []):
        name, path = item["name"], item["path"]
        if not re.fullmatch("[A-Z][A-Za-z0-9]*", name) or not re.fullmatch("[a-z][a-z0-9-]*", path):
            raise ValueError("Use a PascalCase resource and a lowercase URL segment")
        if any(r["name"].lower() == name.lower() or r["path"] == path for r in result):
            raise ValueError("Duplicate resource name or path")
        schema = schemas.get(item.get("schema"))
        if "schema" in item and not schema:
            raise ValueError(f"Unknown source schema for {name}")
        selected = item.get("fields")
        if schema:
            if not isinstance(selected, list):
                raise ValueError("Specify a list of reviewed source fields")
            selected = {k: schema["javascript"]["fields"][k] for k in selected}
        if not isinstance(selected, dict) or not selected:
            raise ValueError("Select at least one field")
        fields = {}
        for key, options in selected.items():
            if (not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*", key)
                    or key in {"constructor", "prototype", "id", "createdAt", "updatedAt"}):
                raise ValueError(f"Invalid field name {key}")
            if isinstance(options, str):
                options = {"type": options}
            if set(options) - {"type", "required", "maxlength", "trim", "unique", "default"}:
                raise ValueError(f"Unsupported constraints for {name}.{key}")
            kind = options["type"]
            if kind not in {"String", "Number", "Boolean"}:
                raise ValueError(f"Unsupported type for {name}.{key}")
            values = {}
            for flag in ("required", "trim", "unique"):
                value = options.get(flag, False)
                if str(value).lower() not in ("true", "false"):
                    raise ValueError(f"Unsupported {flag} for {key}")
                values[flag] = str(value).lower() == "true"
            length = int(options.get("maxlength", 4096))
            if length < 1:
                raise ValueError("Invalid maximum length")
            fields[key] = dict(type=kind, maxlength=length, **values)
            if "default" in options:
                default = options["default"]
                if schema:
                    default = json.loads(default)
                if type(default) not in {"Number": (float, int), "String": (str,), "Boolean": (bool,)}[kind]:
                    raise ValueError(f"Unsupported default for {key}")
                fields[key]["default"] = default
        result.append({"name": name, "path": path, "fields": fields,
                       "schema_rule": schema["id"] if schema else None})
    return result


def package(side):
    api = side == "backend"
    deps = ({
        "@nestjs/common": "10.4.22", "@nestjs/core": "10.4.22",
        "@nestjs/mongoose": "10.1.0", "@nestjs/platform-express": "10.4.22",
        "mongoose": "8.24.15", "reflect-metadata": "0.2.2", "rxjs": "7.8.2",
    } if api else {"next": "14.2.35", "react": "18.3.1", "react-dom": "18.3.1"})
    scripts = ({"build": "tsc -p tsconfig.json", "start": "node dist/main.js",
                "test": "node --test smoke.test.cjs"} if api else
               {"test": "node --test smoke.test.cjs", "dev": "next dev -H 127.0.0.1", "build": "next build", "start": "next start -H 127.0.0.1"})
    dev = {"typescript": "5.9.3", "@types/node": "20.19.43"}
    if not api:
        dev["@types/react"] = "18.3.33"
    return json.dumps({"name": f"modernized-{side}", "private": True, "scripts": scripts,
                       "dependencies": deps, "devDependencies": dev}, indent=2) + "\n"


def render(items):
    if not items:
        raise ValueError("Generation requires reviewed application.resources")
    result = {}
    for side in ("backend", "frontend"):
        result[side + "/package.json"] = package(side)
        result[side + "/package-lock.json"] = template(side + "-lock.json")
        options = {"target": "ES2022", "strict": True, "skipLibCheck": True}
        if side == "backend":
            options.update(module="commonjs", outDir="dist", rootDir="src",
                           emitDecoratorMetadata=True, experimentalDecorators=True)
        else:
            options.update(module="esnext", moduleResolution="bundler", jsx="preserve", noEmit=True,
                           isolatedModules=True, esModuleInterop=True, resolveJsonModule=True,
                           plugins=[{"name": "next"}], lib=["dom", "dom.iterable", "esnext"])
        result[side + "/tsconfig.json"] = json.dumps(
            {"compilerOptions": options, "include": ["src/**/*"]}, indent=2) + "\n"

    imports, modules, links = [], [], []
    tests = ["const test = require('node:test');", "const assert = require('node:assert/strict');"]
    for item in items:
        name, path, fields = item["name"], item["path"], item["fields"]
        schema = []
        for key, field in fields.items():
            options = {k: v for k, v in field.items() if k != "type"}
            if field["type"] != "String":
                options.pop("trim")
                options.pop("maxlength")
            schema.append(key + ": { type: " + field["type"] + ", " + json.dumps(options)[1:])
        result[f"backend/src/{path}.module.ts"] = (
            template("resource.ts").replace("__NAME__", name).replace("__PATH__", path)
            .replace("__SCHEMA__", "{\n  " + ",\n  ".join(schema) + "\n}")
            .replace("__FIELDS__", json.dumps(fields, indent=2)))
        imports.append(f"import {{ {name}Module }} from './{path}.module';")
        modules.append(name + "Module")
        links.append(f'<a href="/{path}">{path}</a>')
        sample = {k: {"String": "x", "Number": 1, "Boolean": True}[v["type"]] for k, v in fields.items()}
        tests.append(f"""test('{name} input contract', () => {{
  const {{ {name}Service }} = require('./dist/{path}.module.js');
  const service = new {name}Service({{create: values => values}});
  const valid = {json.dumps(sample)};
  assert.deepEqual(service.create(valid), valid);
  assert.throws(() => service.create({{...valid, _unexpected: 1}}));
}});""")
        tests.append(template("http-test.cjs").replace("__PATH__", path)
                     .replace("__NAME__", name).replace("__SAMPLE__", json.dumps(sample)))
        result[f"frontend/src/app/{path}/page.tsx"] = (
            "import { Resource } from '../resource';\n"
            f'export default function Page() {{ return <Resource name="{name}" path="{path}" '
            'fields={' + json.dumps(fields) + '} />; }\n')
    result["backend/src/main.ts"] = template("main.ts").replace(
        "__IMPORTS__", "\n".join(imports)).replace("__MODULES__", ", ".join(modules))
    result["backend/smoke.test.cjs"] = "\n".join(tests) + "\n"
    result["frontend/smoke.test.cjs"] = """const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
for (const path of __PATHS__) test(path + ' compiled form', () => {
  const html = fs.readFileSync('.next/server/app/' + path + '.html', 'utf8');
  assert.ok(html.includes('href="/' + path + '"'));
  assert.match(html, /<form[ >]/);
  assert.match(html, /<button[^>]*>Refresh<[/]button>/);
});
""".replace("__PATHS__", json.dumps([item["path"] for item in items]))
    result["frontend/next.config.mjs"] = "export default { experimental: { cpus: 2 } };\n"
    result["frontend/src/app/layout.tsx"] = """import './site.css';
export default function Layout({children}: {children: React.ReactNode}) {
  return <html lang="en"><body><nav><strong>Records</strong>__LINKS__</nav>{children}</body></html>;
}
""".replace("__LINKS__", "\n".join(links))
    result["frontend/src/app/page.tsx"] = "export { default } from './" + items[0]["path"] + "/page';\n"
    for name in ("resource.tsx", "site.css", "client.ts"):
        result["frontend/src/app/" + name] = template(name)
    result["README.md"] = """# Local record workspace

Install Node 20+ and start a local MongoDB. In backend/ and frontend/ separately run
npm install, npm run build and npm start. Visit http://localhost:3000.
Run npm test in both projects after compilation. The default database is modernization_local.
Set DATABASE, FRONTEND_URL and NEXT_PUBLIC_API_URL before building to override local defaults.
This local CRUD application has no user authentication. Do not expose it publicly.
"""
    result[".gitignore"] = "node_modules/\n.next/\ndist/\n.env*\n"
    return result
