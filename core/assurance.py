"""Application release checks based on paired execution evidence."""
import hashlib
import json
import re
from pathlib import Path


def matches(template, path):
    pattern = "/".join("[^/]+" if part.startswith(":") or part.startswith("[")
                       else re.escape(part) for part in template.split("/"))
    return bool(re.fullmatch(pattern, path))


def witnessed(capability, observation):
    method, template = capability["name"].split(" ", 1)
    return (observation.get("failures") == [] and observation.get("method") == method
            and matches(template, observation["legacy"]["path"])
            and any(matches(target["path"], observation["modern"]["path"])
                    for target in capability["targets"]))


def deployment_evidence(app, config):
    revision = hashlib.sha256(json.dumps(app.get("files", {}), sort_keys=True).encode()).hexdigest()
    result = {"application_sha256": revision}
    try:
        raw = Path(config["application"]["release_evidence"]).read_bytes()
        record = json.loads(raw)
        result["evidence_sha256"] = hashlib.sha256(raw).hexdigest()
        if record["application_sha256"] == revision and record["reviewed_by"].strip():
            for name in ("deployment", "rollback"):
                if record[name]["passed"] is True and record[name]["run_id"].strip():
                    result[name] = record[name]["run_id"]
            result["reviewed_by"] = record["reviewed_by"]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass
    return result


def application_checks(check, data, app, parity, config):
    classes = {str(Path(path)): value for path, value in data.get("classifications", {}).items()}
    sources = data.get("sources", {})
    missing = [p for p in sources if classes.get(str(Path(p))) in
               (None, "unclassified", "unsupported")]
    check("COV-013", "Classified application sources", missing if sources else ["No sources"])

    flows = {f["id"]: f for f in data.get("analysis", {}).get("workflows", [])}
    caps = app.get("capabilities", [])
    gaps = [c["name"] for c in caps if c["status"] != "matched"]
    gaps.extend(sorted(flows.keys() - {c.get("workflow") for c in caps}))
    check("COV-014", "Mapped application capabilities", gaps if caps else ["No capabilities"])

    observed = parity.get("observations", {})
    api, db, roles, pages, integrations = [], [], [], [], []
    if not observed or not config.get("parity", {}).get("end_to_end"):
        api.append("Missing paired execution")
    if not any(v.get("method") == "PAGE" and v.get("assertions") and not v["failures"]
               for v in observed.values()):
        pages.append("Missing passing browser workflow")
    if not any(v.get("method") != "PAGE" and not v["failures"] for v in observed.values()):
        api.append("Missing passing API request")
    links = {}
    for cap in caps:
        name = cap["name"]
        cases = {k: v for k, v in observed.items() if witnessed(cap, v)}
        links[name] = sorted(cases)
        if cap["kind"] == "page":
            if not any(v.get("assertions") for v in cases.values()):
                pages.append(name)
            continue
        passed = [v for v in cases.values() if 200 <= v["legacy"]["status"] < 300]
        denied = [v for v in cases.values() if v["legacy"]["status"] in (401, 403)]
        if not passed:
            api.append(name)
        flow = flows.get(cap.get("workflow"), {})
        protected = (any(t.get("guards") for t in cap["targets"])
                     or any(re.search("auth|admin|role|signedin|permission", step["name"], re.I)
                            for step in flow.get("steps", [])))
        if protected and not any(a.get("role") and b.get("role") and a["role"] != b["role"]
                                 for a in passed for b in denied):
            roles.append(name)
        effects = flow.get("side_effects", [])
        if any(e.get("mutation") for e in effects) or name.split()[0] in {"POST", "PUT", "PATCH", "DELETE"}:
            tables = {c["table"] for v in passed for c in v["changes"]}
            if (not passed or any(not v["changes"] for v in passed + denied)
                    or any(not tables.issubset(c["table"] for c in v["changes"]) for v in denied)
                    or any(c["change"] != "none" for v in denied for c in v["changes"])
                    or (any(e.get("mutation") for e in effects)
                        and not any(c["change"] != "none" and not c.get("integration")
                                    for v in passed for c in v["changes"]))):
                db.append(name)
        for effect in effects:
            if effect.get("role") == "integration" and not any(
                    c.get("integration") == effect["callee"] and c["change"] == "insert"
                    for v in passed for c in v["changes"]):
                integrations.append(name + " " + effect["callee"])

    check("COV-015", "Observed API contracts", api)
    check("COV-016", "Database effects and denied writes", db)
    check("COV-017", "Allowed and denied roles", roles)
    check("COV-018", "Browser workflows with visible assertions", pages)
    check("COV-019", "Simulated integration outbox effects", integrations)
    check("COV-021", "Frontend and backend build and test", [
        side + " " + stage for side in ("frontend", "backend") for stage in ("build", "test")
        if app.get("projects", {}).get(side, {}).get(stage, {}).get("passed") is not True])
    release = deployment_evidence(app, config)
    readiness = [key for key in ("deployment", "rollback") if not release.get(key)]
    if not observed or any(v.get("modern", {}).get("revision") != release["application_sha256"]
                           for v in observed.values()):
        readiness.append("Missing or stale X-Application-SHA256 on paired target")
    check("COV-022", "Reviewed deployment and rollback drills for this build", readiness)
    return {"capability_scenarios": links, "release": release}
