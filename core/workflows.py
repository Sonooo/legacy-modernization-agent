"""Resolve static module edges and reconstruct Express request pipelines."""

from __future__ import annotations

from collections import defaultdict
import hashlib
from pathlib import Path
import re


def client_links(modules, method, endpoint, route_path):
    """Match HTTP method and normalized path, retaining how the link was inferred."""
    def normalize(value):
        return re.sub(r":\w+|\$\{[^}]+\}", ":param", value.rstrip("/"))

    for path, tree in modules.items():
        for rule in tree["rules"]:
            js = rule["javascript"]
            if js["role"] != "api" or js["method"] != method:
                continue
            url = js["url"].strip("'\"\x60").split("?")[0]
            relative = re.sub(r"^\$\{(?:API|BASE_URL|API_URL)\}", "", url)
            expected = route_path if relative != url else endpoint
            if normalize(relative) == normalize(expected):
                yield {"source": path, "rule_id": rule["id"], "owner": js["owner"],
                       "match": "base_variable" if relative != url else "literal"}


def reconstruct(trees, paths):
    modules = {tree["path"]: tree for tree in trees}
    files = {Path(p).resolve(): p for p in paths}
    dependencies, workflows, issues, calls = [], [], [], []
    imports = defaultdict(dict)
    owners = defaultdict(list)
    routes = []
    link_calls = defaultdict(list)
    mounts = defaultdict(list)
    mounted = set()

    def warn(path, item, message):
        issues.append({"path": path, "line": item["line_start"], "message": message})

    for path, tree in modules.items():
        for rule in tree["rules"]:
            owners[path, rule["javascript"]["owner"]].append(rule)
        for item in tree["imports"]:
            spec = item["specifier"]
            target = None
            if spec.startswith("."):
                base = (Path(path).parent / spec).resolve()
                candidates = [base]
                for suffix in (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".mts", ".cts", ".json"):
                    candidates.extend([Path(str(base) + suffix), base / ("index" + suffix)])
                target = next((files[p] for p in candidates if p in files), None)
                if not target:
                    warn(path, item, f"Unresolved import {spec}")
            edge = {"source": path, "target": target, "external": not spec.startswith("."), **item}
            dependencies.append(edge)
            if item["local"]:
                imports[path][item["local"]] = edge
        routes.extend((path, route) for route in tree["routes"])

    def resolve(path, name, seen=None):
        seen = set() if seen is None else seen
        if (path, name) in seen:
            return path, name
        seen.add((path, name))
        root, _, member = name.partition(".")
        edge = imports[path].get(root)
        if not edge:
            return path, name
        target = edge["target"]
        if not target:
            return None, name
        lookup = member or edge["imported"]
        local = modules.get(target, {}).get("exports", {}).get(lookup)
        if not local:
            return None, name
        return resolve(target, local, seen)

    for path, tree in modules.items():
        for call in tree["calls"]:
            target, owner = resolve(path, call["callee"])
            calls.append({"source": path, **call, "target": target, "symbol": owner})
            if target and (target, owner) in owners and (path, call["owner"]) != (target, owner):
                link_calls[path, call["owner"]].append((target, owner))

    for path, route in routes:
        if route["method"] != "USE":
            continue
        for i, name in enumerate(route["handlers"]):
            target, router = resolve(path, name)
            if (target, router) != (path, route["router"]) and any(
                p == target and r["router"] == router for p, r in routes
            ):
                mounts[target, router].append((path, route, i))
                mounted.add(route["rule_id"])

    def preceding(path, route):
        steps = []
        for src, earlier in routes:
            if (src != path or earlier["router"] != route["router"]
                    or earlier["method"] != "USE" or earlier["rule_id"] in mounted
                    or earlier["position"] >= route["position"]):
                continue
            prefix = earlier["path"].rstrip("/")
            if prefix and not (route["path"] == prefix or route["path"].startswith(prefix + "/")):
                continue
            for name in earlier["handlers"]:
                steps.append((path, name, "middleware", earlier["rule_id"]))
        return steps

    def prefixes(path, router, seen):
        if (path, router) in seen:
            return
        parents = mounts[path, router]
        if not parents:
            yield "", [], []
        for parent, mount, i in parents:
            for prefix, steps, mounts_used in prefixes(parent, mount["router"], seen | {(path, router)}):
                yield prefix + mount["path"].rstrip("/"), steps + preceding(parent, mount) + [
                    (parent, handler, "middleware", mount["rule_id"]) for handler in mount["handlers"][:i]
                ], mounts_used + [mount["rule_id"]]

    def linked_rules(path, owner, seen):
        if (path, owner) in seen:
            return []
        seen.add((path, owner))
        rules = list(owners.get((path, owner), []))
        for target, symbol in link_calls[path, owner]:
            rules.extend(linked_rules(target, symbol, seen))
        return rules

    for path, route in routes:
        if route["method"] in {"USE", "PARAM"}:
            continue
        if not route["path"].startswith("/"):
            warn(path, route, "Confirm route without leading slash: " + route["path"])
        if re.search(r"[^/]:\w+", route["path"]):
            warn(path, route, "Confirm embedded route parameter: " + route["path"])
        candidates = list(prefixes(path, route["router"], set()))
        if not candidates:
            warn(path, route, "Cyclic router mounts require review")
        for prefix, chain, mount_ids in candidates:
            endpoint = prefix + "/" + route["path"].lstrip("/")
            chain.extend(preceding(path, route))
            for param in re.findall(r":(\w+)", route["path"]):
                for src, earlier in routes:
                    if (src == path and earlier["router"] == route["router"]
                            and earlier["method"] == "PARAM" and earlier["path"] == param):
                        chain.extend((path, name, "parameter", earlier["rule_id"])
                                     for name in earlier["handlers"])
            for i, name in enumerate(route["handlers"]):
                chain.append((path, name, "handler" if i == len(route["handlers"]) - 1 else "middleware",
                              route["rule_id"]))
            steps, effects = [], []
            for src, name, role, registration in chain:
                target, owner = resolve(src, name)
                linked = linked_rules(target, owner, set())
                ids = [rule["id"] for rule in linked]
                if not ids and "(" in name:
                    ids = [r["id"] for r in modules[src]["rules"] if r["javascript"]["role"] == "validation"
                           and route["line_start"] <= r["provenance"]["line_start"] <= route["line_end"]
                           and r["raw_snippet"] in name]
                if not ids and role == "middleware" and "(" in name:
                    ids = [registration]
                    role = "factory"
                if not ids:
                    warn(path, route, f"Unresolved {role} {name} for {endpoint}")
                steps.append({"name": name, "role": role, "source": target, "symbol": owner,
                              "registration_id": registration, "rule_ids": ids, "resolved": bool(ids)})
                for rule in linked:
                    js = rule["javascript"]
                    if js.get("mutation") or js["role"] == "integration":
                        effects.append({"rule_id": rule["id"], "step": name, **js})
            scope = hashlib.sha256("|".join(mount_ids).encode()).hexdigest()[:12]
            workflows.append({"id": route["rule_id"] + ":" + scope, "mount_ids": mount_ids,
                              "clients": list(client_links(modules, route["method"], endpoint, route["path"])),
                              "trigger": {"method": route["method"], "path": endpoint},
                              "declared_path": route["path"],
                              "source": path, "route_id": route["rule_id"],
                              "steps": steps, "side_effects": effects})
    return {"dependencies": dependencies, "calls": calls, "workflows": workflows, "issues": issues}
