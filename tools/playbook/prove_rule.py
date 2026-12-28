"""Runs a rule once and judges it by what every task wrote to its log: a task is marked completed even when it logged an error, so status alone proves nothing."""
from __future__ import annotations

import asyncio
import csv
import datetime as dt
import io
import json
import re
import time
from typing import Any, Callable
from uuid import UUID

from fastmcp import Context

from constants import constants
from mcpconfig.config import mcp
from tools.playbook import verify_run
from utils import assistant as assistant_utils
from utils import utils, wsutils

NO_APPLICATION = {"nocredapp", "nocred", ""}

# Standard Evidence Schema. A fetch rule starts with STANDARD_FIELDS and then the record fields; a validation rule adds
# COMPLIANCE_FIELDS after the record fields. Names are case-sensitive and the order is fixed.
STANDARD_FIELDS = ["System", "Source", "ResourceID", "ResourceName", "ResourceType", "ResourceURL", "ResourceLocation", "ResourceTags"]
COMPLIANCE_FIELDS = ["ValidationStatusCode", "ValidationStatusNotes", "ComplianceStatus", "ComplianceStatusReason",
                     "EvaluatedTime", "UserAction", "ActionStatus", "ActionResponseURL"]
NOT_EVIDENCE = {"LogFile", "CompliancePCT_", "ComplianceStatus_"}


def _norm(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def input_payload(structure: dict) -> list[dict]:
    """The rule's inputs as execute-rule wants them: every field of the definition, the value taken from its default and copied into defaultValue."""
    meta = ((structure.get("spec") or {}).get("inputsMeta__")) or []
    return [{**m, "value": m.get("defaultValue"), "defaultValue": m.get("defaultValue")} for m in meta if isinstance(m, dict)]


def application_needs(structure: dict) -> dict[str, dict]:
    """{application type tag: the appTags of the first task that needs it}, leaving out the tasks that need no application."""
    needs: dict[str, dict] = {}
    for task in ((structure.get("spec") or {}).get("tasks")) or []:
        tags = task.get("appTags") if isinstance(task, dict) else None
        types = (tags or {}).get("appType") or []
        tag = str(types[0]) if types else ""
        if _norm(tag) not in NO_APPLICATION and tag not in needs:
            needs[tag] = tags
    return needs


def _wanted(chosen: Any) -> list[str]:
    """The applications the caller named, as a list of ids or names (a mapping contributes its values)."""
    if isinstance(chosen, dict):
        chosen = list(chosen.values())
    return [str(c).strip() for c in (chosen or []) if str(c).strip()]


def pick_applications(needs: dict[str, dict], tenant_apps: list[dict], chosen: Any = None) -> tuple[list[dict], list[str], dict[str, list[str]]]:
    """The applications to run with, the application types for which the tenant has no validated application, and the types for which it has several
    and the caller has not said which: a guess between two applications would prove the rule against the wrong system."""
    wanted = _wanted(chosen)
    picked, missing, ambiguous = [], [], {}
    for tag, tags in needs.items():
        candidates = [a for a in tenant_apps if _norm(str(a.get("appType", "")).split("::")[0]) == _norm(tag) and a.get("isValidated")]
        named = [a for a in candidates if a.get("id") in wanted or a.get("credentialName") in wanted]
        if named:
            candidates = named[:1]
        if not candidates:
            missing.append(tag)
        elif len(candidates) > 1:
            ambiguous[tag] = [str(a.get("credentialName")) for a in candidates]
        else:
            app = candidates[0]
            picked.append({"applicationType": str(app.get("appType", "")).split("::")[0], "applicationId": app.get("id"), "appTags": tags, "name": app.get("credentialName")})
    return picked, missing, ambiguous


def unvalidated_applications(types: list[str], tenant_apps: list[dict]) -> dict[str, list[dict]]:
    """{application type: [{name, id}]} for the tenant's applications of each type whose credentials are not validated: the ones the user can
    finish (enter or fix the credentials) so the rule can be proven."""
    found: dict[str, list[dict]] = {}
    for tag in types:
        rows = [{"name": a.get("credentialName"), "id": a.get("id")} for a in tenant_apps
                if _norm(str(a.get("appType", "")).split("::")[0]) == _norm(tag) and not a.get("isValidated")]
        if rows:
            found[tag] = rows
    return found


def log_records(display_content: Any) -> list[dict]:
    """The records of a task's log, from the text the file reader returns."""
    if isinstance(display_content, list):
        return [r for r in display_content if isinstance(r, dict)]
    if isinstance(display_content, str):
        try:
            value = json.loads(display_content)
        except ValueError:
            return []
        return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []
    return []


def file_columns(display_content: Any, fmt: str) -> list[str] | None:
    """The column names of an output file, in file order, from the text the file reader returns; None when they cannot be read."""
    records = log_records(display_content) if fmt in ("json", "parquet", "") else []
    if records:
        return [str(k) for k in records[0].keys()]
    if fmt in ("csv", "tsv") and isinstance(display_content, str) and display_content.strip():
        header = next(csv.reader(io.StringIO(display_content.lstrip("﻿")), delimiter="\t" if fmt == "tsv" else ","), None)
        return [h.strip() for h in header] if header else None
    if isinstance(display_content, list) and display_content and isinstance(display_content[0], list):
        return [str(h).strip() for h in display_content[0]]
    return None


def evidence_outputs(structure: dict) -> list[tuple[str, str, str]]:
    """(rule output, task alias, task output) for each evidence output the ioMap maps out of the rule: every '*.Output.X' except
    LogFile, CompliancePCT_, ComplianceStatus_ and ExtendedData_*, which are not standard evidence."""
    found = []
    for entry in ((structure.get("spec") or {}).get("ioMap")) or []:
        text = str(entry).strip().strip("'\"")
        match = re.match(r"^\*\.Output\.([^:=\s]+)\s*:=\s*([^.\s]+)\.Output\.(\S+)$", text)
        if match and match.group(1) not in NOT_EVIDENCE and not match.group(1).startswith("ExtendedData_"):
            found.append((match.group(1), match.group(2), match.group(3)))
    return found


def schema_findings(columns: list[str]) -> tuple[str, list[str]]:
    """The rule type the columns show (FETCH or VALIDATION) and every way they break the Standard Evidence Schema."""
    lower = {c.lower(): c for c in columns}
    validation = any(f.lower() in lower for f in COMPLIANCE_FIELDS)
    required = STANDARD_FIELDS + (COMPLIANCE_FIELDS if validation else [])
    findings = []
    for field in required:
        if field not in columns:
            wrong = lower.get(field.lower())
            findings.append(f"'{wrong}' must be named '{field}' (field names are case-sensitive)" if wrong else f"missing standard field '{field}'")
    if not findings:
        if columns[:len(STANDARD_FIELDS)] != STANDARD_FIELDS:
            findings.append("the first columns must be, in this order: " + ", ".join(STANDARD_FIELDS) + "; found: " + ", ".join(columns[:len(STANDARD_FIELDS)]))
        if validation and columns[-len(COMPLIANCE_FIELDS):] != COMPLIANCE_FIELDS:
            findings.append("the last columns must be, in this order: " + ", ".join(COMPLIANCE_FIELDS) + "; found: " + ", ".join(columns[-len(COMPLIANCE_FIELDS):]))
    return ("VALIDATION" if validation else "FETCH"), findings


def check_schema(structure: dict, tasks: list[dict]) -> tuple[list[dict], list[str]]:
    """Check every evidence output of the run against the Standard Evidence Schema: (results, warnings).
    Each result is {output, ruleType, columns, findings}; an output whose columns cannot be read becomes a warning, not a failure."""
    results, warnings = [], []
    alias_to_task = {t.get("alias"): t.get("name") for t in ((structure.get("spec") or {}).get("tasks")) or [] if isinstance(t, dict)}
    evidence = evidence_outputs(structure)
    if not evidence:
        return [], ["the rule maps no evidence output (a '*.Output.<Name>' other than LogFile, CompliancePCT_, ComplianceStatus_ and ExtendedData_*), so the Standard Evidence Schema was not checked"]
    for rule_output, alias, task_output in evidence:
        lines = [t for t in tasks if t["name"] == alias] or [t for t in tasks if t["name"] == alias_to_task.get(alias)]
        produced = [o for t in lines for o in t.get("outputs", []) if o["name"] == task_output]
        if not produced:
            warnings.append(f"the evidence output '{rule_output}' ({alias}.{task_output}) was not found in the run, so its schema was not checked")
            continue
        columns = produced[-1].get("columns")
        if not columns:
            warnings.append(f"the columns of the evidence output '{rule_output}' could not be read (no records or an unreadable format), so its schema was not checked")
            continue
        rule_type, findings = schema_findings(columns)
        results.append({"output": rule_output, "ruleType": rule_type, "columns": columns, "findings": findings})
    return results, warnings


def judge(status: str | None, tasks: list[dict], schema: list[dict] | None = None, schema_warnings: list[str] | None = None) -> dict:
    """tasks: in execution order, each {name, status, errors: [messages], outputs: [{name, rows}]}. The first error is the cause: what fails after it is a consequence of it.
    schema: the Standard Evidence Schema results of the evidence outputs; a broken schema fails a run that had no task error."""
    failing = [t for t in tasks if t.get("errors") or str(t.get("status", "")).upper() == "ERROR"]
    if status and status.upper() == "ERROR" and not failing:
        return {"verdict": "FAIL", "firstError": {"task": None, "message": "the execution ended in ERROR without a task error", "kind": "RULE_ERROR", "fix": "open the execution in the platform"}, "consequences": []}
    if not failing:
        broken = [r for r in (schema or []) if r["findings"]]
        if broken:
            first = broken[0]
            return {"verdict": "FAIL",
                    "firstError": {"task": None, "output": first["output"], "message": "; ".join(first["findings"]), "kind": "EVIDENCE_SCHEMA",
                                   "fix": f"map the {first['ruleType'].lower()} rule fields of the Standard Evidence Schema, by exact name and in order, in the Transformation task that produces this output, then publish again"},
                    "consequences": [{"output": r["output"], "message": "; ".join(r["findings"])} for r in broken[1:]],
                    "schemaFindings": [{"output": r["output"], "ruleType": r["ruleType"], "findings": r["findings"]} for r in broken]}
        empty = [o["name"] for t in tasks for o in t.get("outputs", []) if o.get("rows") == 0 or o.get("sizeKb") == 0]
        hollow = [o["name"] for t in tasks for o in t.get("outputs", []) if (o.get("emptyShare") or 0) > 0.5]
        warnings = (["ran without errors but produced no rows: " + ", ".join(empty)] if empty else []) + (["the rows are mostly empty (the source may have returned nothing and the rule made a placeholder row): " + ", ".join(hollow)] if hollow else []) + list(schema_warnings or [])
        return {"verdict": "PASS", "firstError": None, "consequences": [], **({"warning": "; ".join(warnings)} if warnings else {})}
    first = failing[0]
    message = (first.get("errors") or [first.get("error") or "the task failed"])[0]
    kind, fix = verify_run.classify_log_error(str(message))
    consequences = [{"task": t["name"], "message": (t.get("errors") or [""])[0]} for t in failing[1:]]
    return {"verdict": "FAIL", "firstError": {"task": first["name"], "message": message, "kind": kind, "fix": fix}, "consequences": consequences}


async def prove( rule_name: str, chosen: Any, wait_seconds: int, adapters: dict | None = None, samples: int = 3, main_application_id: str | None = None, ctx: Context | None = None) -> dict:
    """The tool's logic. `adapters` replaces the platform calls in tests."""
    from tools.rules import rules as rules_module

    def sync(fn: Callable, *args: Any) -> Any:
        return asyncio.to_thread(fn, *args)

    async def tenant_apps() -> list[dict]:
        result = await utils.make_GET_API_call_to_CCow(constants.URL_CREATE_APPLICATION, ctx=ctx, query_params={"page": 1, "page_size": 200})
        return (result or {}).get("items", []) if isinstance(result, dict) else []

    def read_structure() -> dict | None:
        response = wsutils.get(path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES), params={"name": rule_name}, header=wsutils.create_header(ctx))
        for item in (response.get("items") if isinstance(response, dict) else None) or []:
            if isinstance(item, dict) and (item.get("meta") or {}).get("name") == rule_name:
                return item
        return None

    async def execute(payload: dict) -> Any:
        return await sync(lambda: wsutils.post(path=wsutils.build_api_url(endpoint=constants.URL_EXECUTE_RULE), data=json.dumps(payload), header=wsutils.create_header(ctx)))

    a = {
        "structure": lambda: sync(read_structure),
        "apps": tenant_apps,
        "execute": execute,
        "progress": lambda execution_id: sync(rules_module.fetch_execution_progress, rule_name, execution_id, ctx),
        "file": lambda url: sync(rules_module.fetch_output_file, url, ctx),
        **(adapters or {}),
    }
    structure = await a["structure"]()
    if not isinstance(structure, dict) or not (structure.get("spec") or {}):
        return {"success": False, "rule": rule_name, "verdict": "NOT_FOUND", "error": f"The rule '{rule_name}' could not be read from the tenant.",
                "fix": "check that the rule is published in this tenant under exactly this name (check_rule_publish_status), publish it again if not, then prove it again"}

    if main_application_id:
        catalog = {app["id"]: app for app in await a["apps"]() if app.get("id")}
        try:
            if main_application_id not in catalog:
                catalog.update(await assistant_utils.get_application_credentials_by_ids([main_application_id], ctx))
            main_application = catalog.get(main_application_id) or {}
            reference_ids = main_application.get("referencedCredentialIds") or []
            missing_ids = [application_id for application_id in reference_ids if application_id not in catalog]
            catalog.update(await assistant_utils.get_application_credentials_by_ids(missing_ids, ctx))
        except LookupError:
            return {
                "success": False,
                "rule": rule_name,
                "verdict": "NEEDS_APPLICATION",
                "error": "Could not read the main application or its linked applications.",
            }

        tasks = assistant_utils.rule_application_requirements(structure)
        resolved = assistant_utils.resolve_application_bindings(tasks, catalog, [main_application_id])
        if not resolved.get("ready"):
            return {
                "success": True,
                "rule": rule_name,
                "verdict": "NEEDS_APPLICATION",
                "applicationBindings": resolved,
            }
        applications = []
        for task in resolved["tasks"]:
            application = task.get("application")
            if application is None:
                continue
            entry = {
                "applicationId": application["applicationId"],
                "name": application["credentialName"],
                "applicationType": application["applicationType"].split("::", 1)[0],
                "appTags": task["appTags"],
            }
            if entry not in applications:
                applications.append(entry)
        missing, ambiguous, tenant = [], {}, []
    else:
        needs = application_needs(structure)
        tenant = await a["apps"]()
        applications, missing, ambiguous = pick_applications(needs, tenant, chosen)
    if ambiguous:
        return {"success": True, "rule": rule_name, "verdict": "NEEDS_CHOICE", "candidates": ambiguous,
                "fix": "several validated applications fit: call again with `applications` naming the one the rule is for (its name or id), for example the application the design names for it"}
    if missing:
        waiting = unvalidated_applications(missing, tenant)
        return {"success": True, "rule": rule_name, "verdict": "NEEDS_APPLICATION", "missingApplicationTypes": missing,
                **({"unvalidatedApplications": waiting} if waiting else {}),
                "fix": "the tenant has no validated application of " + ", ".join(missing) + ": "
                       + ("enter or fix the credentials of one of the unvalidatedApplications in the platform" if waiting else "create the application and enter its credentials in the platform")
                       + ", then prove the rule again"}

    today = dt.date.today().isoformat()
    started = await a["execute"]({"fromDate": today, "toDate": today, "ruleName": rule_name, "ruleInputs": input_payload(structure), "applications": applications})
    execution_id = (started or {}).get("id") if isinstance(started, dict) else None
    if not execution_id:
        return {"success": False, "rule": rule_name, "verdict": "FAIL", "error": f"The execution could not be started: {started}",
                "firstError": {"task": None, "message": f"the execution could not be started: {started}", "kind": "START_FAILED",
                               "fix": "read the message: a rule input the platform rejects is corrected in the rule; an application the platform rejects is a credentials matter for the user"}}

    deadline = time.monotonic() + wait_seconds
    progress: dict = {}
    while True:
        progress = await a["progress"](execution_id)
        if isinstance(progress, dict) and progress.get("continue_polling") is False:
            break
        if time.monotonic() >= deadline:
            return {"success": True, "rule": rule_name, "verdict": "TIMEOUT", "executionId": execution_id, "error": f"The execution had not finished after {wait_seconds} seconds.",
                    "fix": ("prove it again once with a longer wait_seconds (up to 600)" if wait_seconds < 600
                            else "it did not finish within the longest wait: ask the user whether to wait longer or go on with the rule unproven")}
        await asyncio.sleep(0 if adapters else 3)

    tasks: list[dict] = []
    for line in progress.get("display_lines") or []:
        if not isinstance(line, dict) or not line.get("task_name"):
            continue
        errors, outputs = [], []
        for name, url in (line.get("outputs") or {}).items():
            read = await a["file"](url)
            read = read if isinstance(read, dict) else {}
            fmt = str(read.get("file_format") or "").lower()
            records = log_records(read.get("display_content")) if fmt in ("json", "") else []
            if name == "LogFile":
                errors += [str(r["Error"]) for r in records if r.get("Error")]
            else:
                rows = len(records) if fmt == "json" else None
                outputs.append({"name": name, "format": fmt or None, "sizeKb": read.get("file_size_kb"), "rows": rows, "columns": file_columns(read.get("display_content"), fmt), **({"sample": records[:samples], "emptyShare": verify_run.empty_share(records[:samples])} if samples and records else {})})
        if line.get("error"):
            errors.append(str(line["error"]))
        tasks.append({"name": line["task_name"], "status": line.get("status"), "errors": errors, "outputs": outputs})
    schema, schema_warnings = check_schema(structure, tasks)
    return {"success": True, "rule": rule_name, "executionId": execution_id, "status": progress.get("status"), "applications": [x["name"] for x in applications], "tasks": tasks,
            "evidenceSchema": [{"output": r["output"], "ruleType": r["ruleType"], "valid": not r["findings"]} for r in schema], **judge(progress.get("status"), tasks, schema, schema_warnings)}


@mcp.tool()
async def prove_rule(
    rule_name: str,
    applications: list[str] | dict[str, str] | None = None,
    wait_seconds: int = 120,
    main_application_id: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Purpose:
        Run a rule once and say whether it works. A rule can be created without error and still fail when run, and the engine marks a task completed even when it wrote an error to its log, so this reads
        the log of every task in order: the FIRST error is the cause, and what fails after it is only a consequence. It runs the rule for real against the tenant's validated applications (reads data;
        the rule is not attached to anything and nothing is changed). Use it on every rule you build before relying on it.
        It also checks the columns of every evidence output (each '*.Output.<Name>' in the ioMap except LogFile, CompliancePCT_,
        ComplianceStatus_ and ExtendedData_*) against the Standard Evidence Schema, by exact name and order:
          - Fetch rule: System, Source, ResourceID, ResourceName, ResourceType, ResourceURL, ResourceLocation, ResourceTags,
            then the actual record fields.
          - Validation rule (any compliance field present): the fetch rule fields, the record fields, then ValidationStatusCode,
            ValidationStatusNotes, ComplianceStatus, ComplianceStatusReason, EvaluatedTime, UserAction, ActionStatus, ActionResponseURL.
        A run without task errors whose evidence breaks the schema is a FAIL with firstError.kind EVIDENCE_SCHEMA.

    Inputs:
        rule_name: the rule, as published in the tenant.
        applications: the applications to run with, as a list of names or ids (the application the rule is for). Needed only when the tenant has several validated applications of a type the rule
            needs (a generic HTTP rule fits every HttpRequest application): the tool never guesses between them. With one validated application of a type, it is used.
        wait_seconds: how long to wait for the execution (default 120).
        main_application_id: the verified main application for a linked rule. The proof resolves later tasks through that instance's saved links.

    Returns:
        verdict: PASS, FAIL, NEEDS_APPLICATION (no validated application of a type the rule needs; unvalidatedApplications names the tenant's applications of that
        type whose credentials are not validated yet, by name and id, so the person can be sent to them), NEEDS_CHOICE (several do: candidates lists them), NOT_FOUND or TIMEOUT. With a run: tasks (name, status, errors, outputs with row counts and a sample),
        firstError (task, message, kind, fix), consequences (the later errors) and, for a PASS with an empty output, a warning.
        evidenceSchema: for each evidence output, its rule type (FETCH or VALIDATION), whether it is valid, and its columns in file
        order (the real header of the evidence the run wrote). The rule's README documents its evidence schema from these columns. On an EVIDENCE_SCHEMA
        failure, schemaFindings lists every broken output and what is wrong (missing or wrongly cased fields, wrong order).
        An evidence output whose columns cannot be read is reported as a warning, not checked.
    """
    if main_application_id:
        try:
            main_application_id = str(UUID(main_application_id))
        except ValueError:
            return {
                "success": False,
                "verdict": "NEEDS_APPLICATION",
                "error": "Provide a valid main application ID.",
            }
    return await prove(
        rule_name, applications, max(10, min(int(wait_seconds), 600)),
        main_application_id=main_application_id, ctx=ctx,
    )
