"""Checks a use-case YAML against the rules the designer recipe states and that can be decided from the document alone, so a missed rule is reported instead of
trusted. It reads nothing from the platform and writes nothing."""
from __future__ import annotations

import re
from typing import Any

import yaml
from cachetools import TTLCache
from fastmcp import Context

from mcpconfig.config import mcp
from tools.playbook import blueprint_fit, design_store, preflight
from utils import utils
from utils.debug import logger

# Standard Evidence Schema. A fetch rule's evidence starts with FIRST_KEYS and then holds the record fields; a validation rule's evidence (a check, a reconciliation,
# or a SQL rule that sets or keeps verdicts) adds LAST_KEYS after the record fields. Names are case-sensitive and the order is fixed.
FIRST_KEYS = ["System", "Source", "ResourceID", "ResourceName", "ResourceType", "ResourceURL", "ResourceLocation", "ResourceTags"]
LAST_KEYS = ["ValidationStatusCode", "ValidationStatusNotes", "ComplianceStatus", "ComplianceStatusReason", "EvaluatedTime", "UserAction", "ActionStatus", "ActionResponseURL"]
REMEDIATION = ("create_action", "create_workflow")
LINK_RECORDS = "link_evidence_records"
_INPUT_REFERENCE = re.compile(r"\$\{\{\s*inputs\.([A-Za-z_]\w*)\s*\}\}")
_SQL_OPERATION = re.compile(r"INTERVAL|DATE_ADD|DATE_SUB|DATEDIFF|TIMESTAMPDIFF|JULIANDAY|EXTRACT|<=|>=|<>|!=|[=<>+\-*/]", re.I)


def _applied_in_sql(sql: str, name: str) -> bool:
    """True when ${{ inputs.<name> }} takes part in the SQL's logic (a comparison or a date or number calculation) rather than only in message text."""
    token = re.compile(r"\$\{\{\s*inputs\." + re.escape(name) + r"\s*\}\}")
    code = re.sub(r"'((?:[^']|'')*)'", lambda m: m.group(0) if token.fullmatch(m.group(1).strip()) else "''", sql.replace("||", " "))
    for found in token.finditer(code):
        before = code[:found.start()].rsplit(",", 1)[-1].rsplit(";", 1)[-1][-80:]
        after = re.split(r"[,;]", code[found.end():], maxsplit=1)[0][:80]
        if _SQL_OPERATION.search(before) or _SQL_OPERATION.search(after):
            return True
    return False


def _issue(severity: str, check: str, message: str, step: str | None = None) -> dict:
    return {"severity": severity, "check": check, "step": step, "message": message}


def parse(yaml_text: str) -> tuple[Any, dict | None]:
    try:
        return yaml.safe_load(yaml_text), None
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark else ""
        problem = getattr(e, "problem", None) or str(e)
        hint = " A value that contains ': ' or starts with a special character must be in quotes, or written as a block (`>`)." if "mapping values are not allowed" in str(e) or "expected" in problem else ""
        return None, _issue("error", "yaml", f"the text is not valid YAML{where}: {problem}.{hint}")


def _mask(sql: str) -> str:
    """The SQL with comments and quoted text blanked out (same length), so keywords and commas are only found where they mean something."""
    out, i, n = [], 0, len(sql)
    while i < n:
        c = sql[i]
        if sql.startswith("--", i):
            j = sql.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i)); i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(" " * (j - i)); i = j
        elif c in "'\"":
            j = i + 1
            while j < n:
                if sql[j] == c:
                    if j + 1 < n and sql[j + 1] == c:
                        j += 2
                        continue
                    break
                j += 1
            out.append(c + " " * (min(j, n - 1) - i - 1) + (c if j < n else "")); i = min(j + 1, n)
        else:
            out.append(c); i += 1
    return "".join(out)[:n].ljust(n)


def _blank_comments(sql: str) -> str:
    """The SQL with its comments replaced by spaces, leaving quoted text as it is."""
    out, i, n, quote = [], 0, len(sql), None
    while i < n:
        c = sql[i]
        if quote:
            out.append(c)
            if c == quote:
                quote = None
            i += 1
        elif c in "'\"":
            quote = c; out.append(c); i += 1
        elif sql.startswith("--", i):
            j = sql.find("\n", i); j = n if j < 0 else j
            out.append(" " * (j - i)); i = j
        elif sql.startswith("/*", i):
            j = sql.find("*/", i + 2); j = n if j < 0 else j + 2
            out.append(" " * (j - i)); i = j
        else:
            out.append(c); i += 1
    return "".join(out)


def _depths(mask: str) -> list[int]:
    depth, found = 0, []
    for c in mask:
        if c == ")":
            depth -= 1
        found.append(depth)
        if c == "(":
            depth += 1
    return found


_SET_OPERATOR = re.compile(r"\b(UNION|INTERSECT|EXCEPT|MINUS)\b", re.I)
_NOT_AN_ALIAS = {"END", "NULL", "TRUE", "FALSE", "ASC", "DESC", "DAY", "MONTH", "YEAR", "HOUR", "MINUTE", "SECOND"}
_BEFORE_AN_OPERAND = {"AND", "OR", "NOT", "IS", "IN", "LIKE", "ILIKE", "THEN", "ELSE", "WHEN", "BETWEEN", "ON", "CASE", "DISTINCT", "INTERVAL"}
_IDENTIFIER = r"\"[^\"]+\"|`[^`]+`|[A-Za-z_]\w*"


def _unquote(name: str) -> str:
    return name[1:-1] if len(name) > 1 and name[0] in "\"`" and name[-1] == name[0] else name


def _alias_without_as(piece: str) -> str | None:
    """`w.ResourceName ResourceName` or `'x' Source`: an expression followed by a name, with no AS. Not taken for one when the last word is a keyword (END, NULL) or the
    expression ends with an operator or a keyword that expects an operand (`a AND b`, `a + b`)."""
    found = re.fullmatch(rf"(?s)(.*\S)\s+({_IDENTIFIER})", piece)
    if not found:
        return None
    expression, name = found.groups()
    if name.upper() in _NOT_AN_ALIAS or expression[-1] in "+-*/%|&<>=!,(.:":
        return None
    last_word = re.search(r"([A-Za-z_]\w*)$", expression)
    if last_word and last_word.group(1).upper() in _BEFORE_AN_OPERAND:
        return None
    return _unquote(name)


def select_list(sql: str) -> dict:
    """The output columns of the first SELECT of the statement (a UNION takes its column names from its first SELECT; a WITH query's final SELECT is the first one outside the
    parentheses): {"items": [{name, bare, text}], "star": bool, "from": upstream table or None, "setOperation": bool}, or {"error": why} when it cannot be read.
    An item's name is None when no name can be told (an expression with no alias)."""
    sql = _blank_comments(sql)
    mask = _mask(sql)
    depths = _depths(mask)
    selects = [m.start() for m in re.finditer(r"\bSELECT\b", mask, re.I) if depths[m.start()] == 0]
    if not selects:
        return {"error": "no SELECT at the top level"}
    start = selects[0] + len("SELECT")
    from_at = next((m.start() for m in re.finditer(r"\bFROM\b", mask[start:], re.I) if depths[start + m.start()] == 0), None)
    set_at = next((m.start() for m in _SET_OPERATOR.finditer(mask[start:]) if depths[start + m.start()] == 0), None)
    if set_at is not None and (from_at is None or set_at < from_at):
        from_at = None
    end = start + (from_at if from_at is not None else set_at if set_at is not None else len(sql) - start)
    body, body_mask, body_depths = sql[start:end], mask[start:end], depths[start:end]
    body = re.sub(r"^\s*DISTINCT\b", "", body, flags=re.I)
    body_mask = re.sub(r"^\s*DISTINCT\b", lambda m: " " * len(m.group(0)), body_mask, flags=re.I)

    pieces, last = [], 0
    for i, c in enumerate(body_mask):
        if c == "," and body_depths[i] == 0:
            pieces.append(body[last:i]); last = i + 1
    pieces.append(body[last:])

    items, star = [], False
    for piece in (p.strip() for p in pieces):
        if not piece:
            continue
        if re.fullmatch(r"(\w+\.)?\*", piece):
            star = True
            continue
        alias = re.search(rf"\bAS\s+({_IDENTIFIER})\s*$", piece, re.I)
        bare = re.fullmatch(r"(?:\w+\.)?\"?([A-Za-z_]\w*)\"?", piece)
        if alias:
            items.append({"name": _unquote(alias.group(1)), "bare": False, "text": piece})
        elif bare:
            items.append({"name": bare.group(1), "bare": True, "text": piece})
        else:
            items.append({"name": _alias_without_as(piece), "bare": False, "text": piece})
    table = None
    if from_at is not None:
        m = re.match(r"\s*FROM\s+\"?([A-Za-z_]\w*)\"?", sql[end:], re.I)
        table = m.group(1) if m else None
    return {"items": items, "star": star, "from": table, "setOperation": set_at is not None}


def is_validation(names: list[str]) -> bool:
    """True when the columns hold any compliance field (any case): the evidence is then a validation rule's and needs every one of them."""
    lower = {n.lower() for n in names}
    return any(k.lower() in lower for k in LAST_KEYS)


def structure_problems(names: list[str]) -> list[str]:
    """What is wrong with an evidence's column list against the Standard Evidence Schema. A fetch rule's evidence: the eight standard fields first and in order, then the
    record fields. A validation rule's evidence (any compliance field present): the same, followed by the eight compliance fields last and in order, the record fields
    only between them. Names are case-sensitive."""
    problems = []
    if len(set(names)) != len(names):
        problems.append("a column appears twice: " + ", ".join(sorted({n for n in names if names.count(n) > 1})))
    validation = is_validation(names)
    kind = "validation rule" if validation else "fetch rule"
    by_lower = {n.lower(): n for n in names}
    missing, renamed = [], []
    for key in FIRST_KEYS + (LAST_KEYS if validation else []):
        if key not in names:
            wrong = by_lower.get(key.lower())
            (renamed if wrong else missing).append(f"'{wrong}' must be named '{key}'" if wrong else key)
    if renamed:
        problems.append("field names are case-sensitive: " + "; ".join(renamed))
    if missing:
        problems.append(f"mandatory keys of a {kind} evidence missing: " + ", ".join(missing))
    if not missing and not renamed:
        if names[: len(FIRST_KEYS)] != FIRST_KEYS:
            problems.append(f"the first eight columns must be {', '.join(FIRST_KEYS)} in that order; they are {', '.join(names[:len(FIRST_KEYS)])}")
        if validation and names[len(names) - len(LAST_KEYS):] != LAST_KEYS:
            problems.append(f"the last eight columns of a validation rule evidence must be {', '.join(LAST_KEYS)} in that order; they are {', '.join(names[-len(LAST_KEYS):])}")
    return problems


def record_fields(names: list[str]) -> list[str]:
    """The record (requirement-specific) fields of an evidence: after the eight standard fields, and in a validation rule's evidence before the compliance fields."""
    end = len(names) - len(LAST_KEYS) if is_validation(names) else len(names)
    return names[len(FIRST_KEYS):end] if end >= len(FIRST_KEYS) else []


def _steps(doc: Any) -> list[dict]:
    steps = ((doc or {}).get("spec") or {}).get("steps") if isinstance(doc, dict) else None
    return [s for s in steps if isinstance(s, dict)] if isinstance(steps, list) else []


def _texts(value: Any):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


def _upstream_rule(step: dict, by_id: dict[str, dict], evidence: str) -> dict | None:
    """The nearest rule step before `step` that has no SQL (an L1 rule whose README defines its evidence), preferring one that names the evidence."""
    found: list[dict] = []
    seen: set[str] = set()
    queue = list(step.get("prerequisiteSteps") or [])
    while queue:
        sid = queue.pop(0)
        if sid in seen or sid not in by_id:
            continue
        seen.add(sid)
        upstream = by_id[sid]
        if upstream.get("type") == "create_rule" and not isinstance((upstream.get("config") or {}).get("sql"), str):
            found.append(upstream)
        queue.extend(upstream.get("prerequisiteSteps") or [])
    return next((r for r in found if evidence in str(r.get("description") or "")), found[0] if found else None)


def _rule_evidence_issues(step: dict, rule: dict, evidence: str, wanted: list[str], new_rules: list[str]) -> list[dict]:
    issues: list[dict] = []
    sid, description = step.get("id"), str(rule.get("description") or "")
    name = (rule.get("refs") or {}).get("rule") or rule.get("name")
    if evidence not in description:
        issues.append(_issue("warning", "remediation", f"the rule '{name}' is the nearest rule before this step but its description does not name '{evidence}': make sure its README outputs that evidence", sid))
    mine, theirs = (step.get("config") or {}).get("assessmentName"), (rule.get("config") or {}).get("assessmentName")
    if mine and theirs and mine != theirs:
        issues.append(_issue("error", "remediation", f"the step starts on the assessment '{mine}' but '{evidence}' is written in '{theirs}'", sid))
    issues.extend(_rule_column_issues(rule, evidence, wanted, new_rules))
    return issues


def _rule_column_issues(rule: dict, evidence: str, wanted: list[str], new_rules: list[str]) -> list[dict]:
    """The remediation columns a rule without SQL must output: a new rule states them in its description (its only definition), an existing rule's README must have them."""
    description = str(rule.get("description") or "")
    name = (rule.get("refs") or {}).get("rule") or rule.get("name")
    missing = [c for c in wanted if c not in description]
    if missing and name in new_rules:
        return [_issue("error", "remediation-columns", f"'{name}' is a new rule, so its output exists only as its description: state in it that '{evidence}' outputs {', '.join(missing)} at position 9 (after ResourceTags, before ValidationStatusCode)", rule.get("id"))]
    if wanted and name not in new_rules:
        return [_issue("warning", "remediation-columns", f"'{evidence}' comes from the existing rule '{name}': its README must output {', '.join(wanted)} (not checked here)", rule.get("id"))]
    return []


def _record_link_issues(by_id: dict[str, dict], confirmed: bool, existing_controls: dict[str, list[dict]] | None) -> list[dict]:
    """Checks every link_evidence_records step (designer Step 4.5, Y6 check 25): confirmed by the user, one step per assessment, every link joining two different
    controls of that assessment by control number (a quoted string), evidence and column, sequences 1, 2, 3 ..., and, for a control the design creates, a prerequisite
    step that produces its evidence (its rule or SQL rule, or the link_control step into it; a SQL rule's evidenceName must equal the linked evidence)."""
    issues: list[dict] = []
    link_steps = [s for s in by_id.values() if s.get("type") == LINK_RECORDS]

    # Candidate pairs: two controls of one assessment joined by a create_control_dependency (an L1 inventory feeding a check, for example). The user must be asked
    # whether to link their evidence records; the answer is a link step or "none" (record_links_confirmed_by_user).
    def assessment_of(step: dict | None) -> str:
        return str(((step or {}).get("config") or {}).get("assessmentName") or "").strip()

    def number_of(step: dict | None) -> str:
        config = (step or {}).get("config") or {}
        return str(config.get("displayable") or config.get("alias") or "").strip()

    linked = {assessment_of(s) for s in link_steps}
    reported: set[str] = set()
    for dep in by_id.values():
        if dep.get("type") != "create_control_dependency":
            continue
        config = dep.get("config") if isinstance(dep.get("config"), dict) else {}
        source, target = by_id.get(config.get("sourceControl")), by_id.get(config.get("targetControl"))
        assessment = assessment_of(source)
        if not source or not target or not assessment or assessment != assessment_of(target) or assessment in linked or confirmed or assessment in reported:
            continue
        reported.add(assessment)
        issues.append(_issue("error", "record-links", f"'{assessment}' has raw records in control {number_of(source)} that feed the check in control {number_of(target)}: ask the user whether to link their evidence records (Step 4.5; ResourceID ➔ ResourceID when both describe the same resource) and write the link_evidence_records step after the answer; 'none' is also the user's answer (record_links_confirmed_by_user)", dep.get("id")))

    if not link_steps:
        return issues
    if not confirmed:
        issues.append(_issue("error", "record-links", "the design has evidence record links but the user has not confirmed them: ask which links and columns to create (Step 4.5) and write the step after the answer; 'none' is also the user's answer", link_steps[0].get("id")))

    designed: dict[tuple[str, str], dict] = {}
    levels: dict[str, Any] = {}
    for step in by_id.values():
        if step.get("type") != "create_control":
            continue
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        assessment = str(config.get("assessmentName") or "").strip()
        number = str(config.get("displayable") or config.get("alias") or "").strip()
        if assessment and number:
            designed[(assessment, number)] = step
            levels.setdefault(assessment, step.get("level"))
    held = {str(name).strip(): {str(c.get("number", "")).strip() for c in controls if isinstance(c, dict)}
            for name, controls in (existing_controls or {}).items() if isinstance(controls, list)}

    def end_of(sid: str, index: int, side: str, ref: Any) -> dict | None:
        if not isinstance(ref, dict):
            issues.append(_issue("error", "record-links", f"link {index}: {side} must have control, evidence and column", sid))
            return None
        control = ref.get("control")
        if not isinstance(control, str) or not control.strip():
            hint = f": YAML read it as the number {control}, which drops trailing zeros (1.10 becomes 1.1); quote the exact number, for example \"1.10\"" if isinstance(control, (int, float)) and not isinstance(control, bool) else ""
            issues.append(_issue("error", "record-links", f"link {index}: {side}.control must be the control number as a string{hint}", sid))
            return None
        missing = [k for k in ("evidence", "column") if not isinstance(ref.get(k), str) or not ref[k].strip()]
        if missing:
            issues.append(_issue("error", "record-links", f"link {index}: {side} has no {' or '.join(missing)}", sid))
            return None
        return {k: ref[k].strip() for k in ("control", "evidence", "column")}

    seen: dict[str, str] = {}
    for step in link_steps:
        sid = step.get("id")
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        assessment = str(config.get("assessmentName") or "").strip()
        if not assessment:
            issues.append(_issue("error", "record-links", "config.assessmentName is missing", sid))
            continue
        if assessment in seen:
            issues.append(_issue("error", "record-links", f"'{assessment}' already has an evidence record link step ('{seen[assessment]}'): write one step per assessment holding every link, since each save replaces the previous links", sid))
        seen[assessment] = sid
        if not isinstance(step.get("refs"), dict) or "assessment" not in step["refs"]:
            issues.append(_issue("error", "record-links", "refs must have the key 'assessment' (the assessment slug)", sid))
        if levels.get(assessment) and step.get("level") != levels[assessment]:
            issues.append(_issue("error", "record-links", f"the step is {step.get('level')} but the controls of '{assessment}' are {levels[assessment]}: level is the assessment's level", sid))
        links = config.get("links")
        if not isinstance(links, list) or not links:
            issues.append(_issue("error", "record-links", "config.links must list at least one link", sid))
            continue

        prerequisites = [by_id[p] for p in step.get("prerequisiteSteps") or [] if p in by_id]
        pairs: set = set()
        for index, link in enumerate(links, start=1):
            if not isinstance(link, dict):
                issues.append(_issue("error", "record-links", f"link {index} must have sequence, source and target", sid))
                continue
            if link.get("sequence") is not None and link.get("sequence") != index:
                issues.append(_issue("error", "record-links", f"link {index} has sequence {link.get('sequence')}: sequences run 1, 2, 3 ... in list order", sid))
            source, target = end_of(sid, index, "source", link.get("source")), end_of(sid, index, "target", link.get("target"))
            if not source or not target:
                continue
            if source["control"] == target["control"]:
                issues.append(_issue("error", "record-links", f"link {index} joins control {source['control']} to itself: a link joins two different controls of the assessment", sid))
            key = (tuple(source.values()), tuple(target.values()))
            if key in pairs:
                issues.append(_issue("error", "record-links", f"link {index} repeats an earlier link", sid))
            pairs.add(key)

            for side, end in (("source", source), ("target", target)):
                control = designed.get((assessment, end["control"]))
                if control is None:
                    if end["control"] not in held.get(assessment, set()):
                        issues.append(_issue("error", "record-links", f"link {index}: the {side} control {end['control']} is not a control of '{assessment}'. Links never cross assessments: use link_control or a dependency for that", sid))
                    continue
                producers = [p for p in prerequisites
                             if (p.get("type") == "create_rule"
                                 and str((p.get("config") or {}).get("assessmentName") or "").strip() == assessment
                                 and str((p.get("config") or {}).get("displayable") or (p.get("config") or {}).get("alias") or "").strip() == end["control"])
                             or (p.get("type") == "link_control" and (p.get("config") or {}).get("targetControl") == control.get("id"))]
                if not producers:
                    issues.append(_issue("error", "record-links", f"link {index}: prerequisiteSteps has no step that produces the {side} evidence '{end['evidence']}' on control {end['control']} (its rule, its SQL rule or the link_control step into it)", sid))
                    continue
                rules = [p for p in producers if p.get("type") == "create_rule"]
                unnamed = [p for p in rules if not (p.get("config") or {}).get("evidenceName")]
                written = [str((p.get("config") or {}).get("evidenceName")) for p in rules if (p.get("config") or {}).get("evidenceName")]
                if unnamed:
                    names = ", ".join(str((p.get("refs") or {}).get("rule") or p.get("name")) for p in unnamed)
                    issues.append(_issue("error", "record-links", f"link {index}: the rule {names} on control {end['control']} has no config.evidenceName, so the {side} evidence '{end['evidence']}' cannot be matched to it: write the output evidence name exactly as its README names it", sid))
                elif written and end["evidence"] not in written:
                    issues.append(_issue("error", "record-links", f"link {index}: the rule on control {end['control']} writes {', '.join(written)}, not the {side} evidence '{end['evidence']}'", sid))
    return issues


def _metadata_issues(doc: Any, matched_use_case_id: str | None) -> list[dict]:
    """A PARTIAL design is pushed as a new use case next to the one it was matched with: a new id, version 1.0.0, and derivedFrom naming the
    matched use case. Any design: derivedFrom never names the design's own id."""
    issues: list[dict] = []
    meta = (doc.get("metadata") or {}) if isinstance(doc, dict) else {}
    labels = meta.get("labels") if isinstance(meta.get("labels"), dict) else {}
    own, parent = str(meta.get("id") or "").strip(), labels.get("derivedFrom")
    if parent is not None and str(parent).strip() == own:
        issues.append(_issue("error", "metadata", "metadata.labels.derivedFrom names this use case's own id: it names the matched use case"))
    if matched_use_case_id:
        matched = str(matched_use_case_id).strip()
        if own == matched:
            issues.append(_issue("error", "metadata", f"metadata.id is the matched use case's id '{matched}': a PARTIAL design is pushed as a new use case, so give it a new id (uc-<system>-<topic>)"))
        if str(parent or "").strip() != matched:
            issues.append(_issue("error", "metadata", f"metadata.labels.derivedFrom must be the matched use case's id '{matched}' (found {parent!r})"))
        if str(meta.get("version") or "").strip() != "1.0.0":
            issues.append(_issue("error", "metadata", f"metadata.version must be \"1.0.0\" for a new use case (found {meta.get('version')!r})"))
    return issues


def _scope_issues(by_id: dict[str, dict]) -> list[dict]:
    """Every L1 assessment (asset) needs an application scope step: an application alone is never enough to run it.
    The scope names the assessment in config.assessment, binds at least one application step, and every L1 rule that is not SQL lists it in prerequisiteSteps."""
    issues: list[dict] = []
    scopes = {sid: s for sid, s in by_id.items() if s.get("type") == "create_application_scope"}
    for sid, scope in scopes.items():
        apps = [a for a in scope.get("prerequisiteSteps") or [] if (by_id.get(a) or {}).get("type") == "create_application"]
        if not apps:
            issues.append(_issue("error", "application-scope", "the application scope binds no application: list the create_application steps it binds in prerequisiteSteps", sid))
    assessments: dict[str, list[str]] = {}
    for sid, step in by_id.items():
        if step.get("level") != "L1" or step.get("type") not in ("create_control", "create_rule"):
            continue
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        key = (step.get("refs") or {}).get("assessment") or config.get("assessmentName")
        if key:
            assessments.setdefault(str(key), []).append(sid)
    for key, members in assessments.items():
        names = {key} | {str(((by_id[m].get("config") or {}).get("assessmentName"))) for m in members if (by_id[m].get("config") or {}).get("assessmentName")}
        own = [sid for sid, sc in scopes.items() if names & {str((sc.get("config") or {}).get("assessment")), str((sc.get("config") or {}).get("assessmentName"))}]
        if not own:
            issues.append(_issue("error", "application-scope", f"the L1 asset '{key}' has no application scope step: add one create_application_scope with config.assessment '{key}' that binds the applications its rules need (an application alone cannot run the asset)", members[0]))
            continue
        for m in members:
            step = by_id[m]
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            if step.get("type") == "create_rule" and not config.get("sql") and not set(own) & set(step.get("prerequisiteSteps") or []):
                issues.append(_issue("error", "application-scope", f"the L1 rule does not list the application scope of '{key}' ({', '.join(own)}) in prerequisiteSteps", m))
    return issues


STEP_KEYS = ("id", "type", "level", "name", "description", "intentPhrases", "prerequisiteSteps", "refs", "config")


def _shape_issues(doc: Any, steps: list[dict]) -> list[dict]:
    """The keys the playbook catalog requires: the same as the backend's push check, so a YAML that passes here is not refused there for its shape."""
    issues: list[dict] = []
    spec = (doc or {}).get("spec") if isinstance(doc, dict) else None
    intent = (spec or {}).get("intentPhrases") if isinstance(spec, dict) else None
    if not isinstance(intent, dict) or not intent.get("inScope"):
        issues.append(_issue("error", "shape", "spec.intentPhrases.inScope is required (8-20 phrases, Y5): it is what the catalog matches requests against"))
    for s in steps:
        if not isinstance(s, dict):
            continue
        sid = s.get("id") if isinstance(s.get("id"), str) else None
        missing = [k for k in STEP_KEYS if k not in s]
        extra = sorted(set(s) - set(STEP_KEYS))
        if missing:
            issues.append(_issue("error", "shape", f"missing step key(s) {missing}: every step has exactly {', '.join(STEP_KEYS)}", sid))
        if extra:
            issues.append(_issue("error", "shape", f"unknown step key(s) {extra}: every step has exactly {', '.join(STEP_KEYS)}", sid))
        ip = s.get("intentPhrases")
        if "intentPhrases" in s and (not isinstance(ip, dict) or not ip.get("inScope")):
            issues.append(_issue("error", "shape", "intentPhrases.inScope is empty: the first phrase is the step's name (Y5)", sid))
        refs = s.get("refs") if isinstance(s.get("refs"), dict) else {}
        for role, value in refs.items():
            if role == "application" or (role == "workflow" and (value is None or str(value).strip() == "")):
                continue  # an existing application's exact name may hold spaces; a workflow built from scratch keeps refs.workflow empty
            for ref in (value if isinstance(value, list) else [value]):
                text = str(ref).strip() if ref is not None else ""
                if _INPUT_REFERENCE.fullmatch(text):
                    continue
                if not _PLAIN_ID.match(text):
                    hint = f" (for example '{_slug(text)}'); the display name goes in config.assessmentName" if role == "assessment" and text else ""
                    issues.append(_issue("error", "shape", f"refs.{role} {ref!r} must be a plain id (letters, digits, '.', '_', '-'; no spaces){hint}", sid))
    return issues


_PLAIN_ID = re.compile(r"^[A-Za-z0-9._-]+$")


def _slug(name: str) -> str:
    """The kebab-case slug of a display name: 'Okta Users Active Status Compliance' -> 'okta-users-active-status-compliance'."""
    return re.sub(r"-{2,}", "-", re.sub(r"[^a-z0-9]+", "-", name.lower())).strip("-")


def check(doc: Any, remediation_columns: dict[str, list[str]] | None, remediation_confirmed: bool, user_configurable: list[str] | None = None, rule_systems: dict[str, Any] | None = None, new_rules: list[str] | None = None, rule_app_types: dict[str, Any] | None = None, existing_applications: list[Any] | None = None, existing_controls: dict[str, list[dict]] | None = None, record_links_confirmed: bool = False, matched_use_case_id: str | None = None) -> dict:
    issues: list[dict] = _metadata_issues(doc, matched_use_case_id)
    steps = _steps(doc)
    if not steps:
        return {"valid": False, "errors": [_issue("error", "structure", "spec.steps is missing or empty")], "warnings": [], "checked": {"steps": 0}}

    issues.extend(_shape_issues(doc, steps))
    by_id: dict[str, dict] = {}
    for s in steps:
        sid = s.get("id")
        if not isinstance(sid, str) or not sid:
            issues.append(_issue("error", "structure", "a step has no id"))
        elif sid in by_id:
            issues.append(_issue("error", "structure", f"the step id '{sid}' is used twice", sid))
        else:
            by_id[sid] = s
        if not s.get("type"):
            issues.append(_issue("error", "structure", "the step has no type", sid if isinstance(sid, str) else None))
    for s in steps:
        for needed in s.get("prerequisiteSteps") or []:
            if needed not in by_id:
                issues.append(_issue("error", "structure", f"prerequisite '{needed}' is not a step of this use case", s.get("id") if isinstance(s.get("id"), str) else None))

    earlier_application_steps: set[str] = set()
    for step in steps:
        if step.get("type") != "create_application":
            continue
        step_id = step.get("id")
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        if "linkedApplicationSteps" in config:
            links = config["linkedApplicationSteps"]
            prerequisites = step.get("prerequisiteSteps") or []
            if not isinstance(links, list) or any(
                not isinstance(link, str) or link not in earlier_application_steps or link not in prerequisites
                for link in links
            ):
                issues.append(_issue(
                    "error", "application-links",
                    "linkedApplicationSteps must name earlier application steps also listed in prerequisiteSteps",
                    step_id,
                ))
        if isinstance(step_id, str):
            earlier_application_steps.add(step_id)

    producers: dict[str, dict] = {}
    parsed: dict[str, dict] = {}
    for sid, s in by_id.items():
        config = s.get("config") if isinstance(s.get("config"), dict) else {}
        if s.get("type") == "create_rule" and config.get("evidenceName"):
            producers[str(config["evidenceName"])] = s
        if s.get("type") == "create_rule" and isinstance(config.get("sql"), str):
            parsed[sid] = select_list(config["sql"])
        elif s.get("type") == "create_rule" and not config.get("evidenceName"):
            issues.append(_issue("warning", "evidence", "the rule step has no config.evidenceName: write the output evidence name exactly as the rule's README names it, so its evidence is created, linked and remediated under that name", sid))

    remediation_steps = [s for s in by_id.values() if s.get("type") in REMEDIATION]
    anchored = {str((s.get("config") or {}).get("evidenceName")): s for s in remediation_steps if (s.get("config") or {}).get("evidenceName")}

    for sid, result in parsed.items():
        evidence = str(by_id[sid]["config"].get("evidenceName") or sid)
        if "error" in result:
            issues.append(_issue("warning", "evidence", f"the SQL of '{evidence}' could not be read ({result['error']}), so its columns were not checked", sid))
            continue
        if result["star"] and not result["items"]:
            if evidence in anchored:
                issues.append(_issue("error", "evidence", f"'{evidence}' triggers {anchored[evidence]['id']} but its SQL is SELECT *: list every output column, with the required ones at position 9", sid))
            continue
        if result["star"]:
            issues.append(_issue("warning", "evidence", f"the SQL of '{evidence}' mixes * with named columns, so its structure was not checked", sid))
            continue
        unnamed = [i["text"] for i in result["items"] if i["name"] is None]
        if unnamed:
            result["unreadable"] = True
            issues.append(_issue("warning", "evidence", f"'{evidence}': no column name could be told for `{unnamed[0][:80]}`, so its columns were not checked; write `AS <ColumnName>` after it", sid))
            continue
        for problem in structure_problems([i["name"] for i in result["items"]]):
            issues.append(_issue("error", "evidence", f"'{evidence}': {problem}", sid))

    columns = remediation_columns or {}
    for step in remediation_steps:
        sid = step.get("id")
        evidence = (step.get("config") or {}).get("evidenceName")
        if not evidence:
            issues.append(_issue("error", "remediation", "the step has no config.evidenceName (the evidence that triggers it)", sid))
            continue
        evidence = str(evidence)
        producer = producers.get(evidence)
        if producer is None:
            rule_producer = _upstream_rule(step, by_id, evidence)
            if rule_producer is None:
                issues.append(_issue("error", "remediation", f"no rule step before this one writes the evidence '{evidence}': add the rule that produces it (an L1 rule or a SQL rule with config.evidenceName) to its prerequisiteSteps", sid))
            else:
                issues.extend(_rule_evidence_issues(step, rule_producer, evidence, [str(c) for c in columns.get(evidence, [])], new_rules or []))
        elif producer.get("id") not in (step.get("prerequisiteSteps") or []):
            issues.append(_issue("error", "remediation", f"'{producer.get('id')}' writes '{evidence}' but is not in this step's prerequisiteSteps", sid))
        elif producer.get("level") and step.get("level") and producer["level"] != step["level"]:
            issues.append(_issue("warning", "remediation", f"the step is {step['level']} but '{evidence}' is produced at {producer['level']}", sid))
        if producer is not None and not isinstance((producer.get("config") or {}).get("sql"), str):
            # A rule without SQL (an L1 rule that names its evidence in config.evidenceName) defines its columns in its README or, when new, in its description.
            issues.extend(_rule_column_issues(producer, evidence, [str(c) for c in columns.get(evidence, [])], new_rules or []))
        if producer is not None:
            mine, theirs = (step.get("config") or {}).get("assessmentName"), (producer.get("config") or {}).get("assessmentName")
            if mine and theirs and mine != theirs:
                issues.append(_issue("error", "remediation", f"the step starts on the assessment '{mine}' but '{evidence}' is written in '{theirs}': the workflow would never see its evidence", sid))
        if step.get("type") == "create_workflow":
            refs_ = step.get("refs") or {}
            folder = refs_.get("workflow")
            if folder is None or (isinstance(folder, str) and not folder.strip()):
                # Built from scratch: no blueprint, so refs.workflow stays empty and refs.rules names the rules it runs.
                if not refs_.get("rules"):
                    issues.append(_issue("error", "remediation", "a workflow built from scratch keeps refs.workflow empty and must list its planned rules in refs.rules", sid))
            elif not isinstance(folder, str) or re.search(r"\s", folder):
                issues.append(_issue("error", "remediation", "refs.workflow must be the blueprint folder name (a plain id with no spaces), or empty for a workflow built from scratch", sid))
        if evidence not in columns:
            issues.append(_issue("error", "remediation-columns", f"remediation_columns says nothing about '{evidence}': pass the columns its READMEs require, or an empty list after reading them and finding none", sid))
            continue
        wanted = [str(c) for c in columns[evidence]]
        result = parsed.get(producer["id"]) if producer else None
        if not wanted or result is None or "error" in result or result.get("unreadable") or (result["star"] and not result["items"]):
            continue
        names = [i["name"] for i in result["items"]]
        extras = record_fields(names)
        absent = [c for c in wanted if c not in names]
        misplaced = [c for c in wanted if c in names and c not in extras]
        if absent:
            issues.append(_issue("error", "remediation-columns", f"'{evidence}' does not output the required column(s): {', '.join(absent)}", producer["id"]))
        if misplaced:
            issues.append(_issue("error", "remediation-columns", f"the required column(s) {', '.join(misplaced)} of '{evidence}' are not at position 9 (after ResourceTags, before ValidationStatusCode)", producer["id"]))
        upstream = parsed.get(producers[result["from"]]["id"]) if result["from"] in producers else None
        for column in (c for c in wanted if c in extras):
            item = next(i for i in result["items"] if i["name"] == column)
            if not item["bare"]:
                continue
            if upstream and "items" in upstream and not upstream["star"] and column not in [i["name"] for i in upstream["items"]]:
                issues.append(_issue("error", "remediation-columns", f"'{column}' is selected by its bare name but its upstream evidence '{result['from']}' does not have it: select it as an empty literal ('' AS {column}) or take it from a column that exists", producer["id"]))
            elif not upstream:
                issues.append(_issue("warning", "remediation-columns", f"'{column}' is selected by its bare name: the upstream evidence '{result['from']}' must have it, or the SQL fails when the rule runs", producer["id"]))

    declared = set((doc.get("spec") or {}).get("inputs") or {}) if isinstance((doc.get("spec") or {}).get("inputs"), dict) else set()
    used: set[str] = set()
    for step in steps:
        names = {m for text in list(_texts(step.get("config"))) + list(_texts(step.get("refs"))) for m in _INPUT_REFERENCE.findall(text)}
        used |= names
        for name in sorted(names - declared):
            issues.append(_issue("error", "inputs", f"the step uses ${{{{ inputs.{name} }}}} but spec.inputs does not declare '{name}'", step.get("id") if isinstance(step.get("id"), str) else None))
    for name in sorted(declared - used):
        issues.append(_issue("warning", "inputs", f"spec.inputs declares '{name}' but no step uses ${{{{ inputs.{name} }}}}"))
    applied: set[str] = set()
    for step in steps:
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        outside_sql = {k: v for k, v in config.items() if k != "sql"}
        applied |= {m for text in list(_texts(outside_sql)) + list(_texts(step.get("refs"))) for m in _INPUT_REFERENCE.findall(text)}
        if isinstance(config.get("sql"), str):
            applied |= {n for n in _INPUT_REFERENCE.findall(config["sql"]) if _applied_in_sql(config["sql"], n)}
    for name in sorted((declared & used) - applied):
        issues.append(_issue("error", "inputs", f"'{name}' is only used inside message text: no SQL compares or calculates with it, so changing the user's value changes no result. Use it in the logic, for example in a date comparison"))
    for name in user_configurable or []:
        if name not in declared:
            issues.append(_issue("error", "inputs", f"the requirement makes '{name}' configurable by the user, but spec.inputs does not declare it: declare it (type, default, title) and use ${{{{ inputs.{name} }}}} where it applies"))
        elif name not in used:
            issues.append(_issue("error", "inputs", f"'{name}' is declared in spec.inputs but no step uses ${{{{ inputs.{name} }}}}, so the user's value would change nothing"))

    if rule_systems is not None:
        no_system = {"", "nocredapp", "nocred", "none", "no system", "logical"}
        by_assessment: dict[str, dict[str, set[str]]] = {}
        for sid, step in by_id.items():
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            if step.get("type") != "create_rule" or step.get("level") != "L1" or config.get("sql"):
                continue
            rule = (step.get("refs") or {}).get("rule") or step.get("name")
            if rule not in rule_systems:
                issues.append(_issue("error", "l1-systems", f"rule_systems has no entry for the L1 rule '{rule}': pass the system (the product) it reads, such as okta, workday or aws; 'nocredapp' when it needs no application", sid))
                continue
            value = rule_systems[rule]
            kinds = {str(k).strip().lower() for k in (value if isinstance(value, list) else [value])} - no_system
            by_assessment.setdefault(str(config.get("assessmentName")), {}).setdefault(rule, set()).update(kinds)
        for assessment, rules in by_assessment.items():
            systems = sorted(set().union(*rules.values())) if rules else []
            if len(systems) > 1:
                detail = "; ".join(f"{r}: {', '.join(sorted(k)) or 'no system'}" for r, k in sorted(rules.items()))
                issues.append(_issue("error", "l1-systems", f"the L1 assessment '{assessment}' draws from {len(systems)} systems ({', '.join(systems)}): {detail}. An L1 assessment uses one system and one application scope: plan one L1 assessment per system and do the reconciliation at L2"))

    if rule_app_types is not None:
        def norm(value: Any) -> str:
            return re.sub(r"[^a-z0-9]", "", str(value).lower())

        for sid, step in by_id.items():
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            if step.get("type") != "create_rule" or step.get("level") != "L1" or config.get("sql"):
                continue
            rule = (step.get("refs") or {}).get("rule") or step.get("name")
            if rule not in rule_app_types:
                issues.append(_issue("error", "l1-app-types", f"rule_app_types has no entry for the L1 rule '{rule}': pass the application type it runs against (find_rule_by_name `appTypes`, NoCredApp when it needs none)", sid))
                continue
            value = rule_app_types[rule]
            wanted = {norm(v) for v in (value if isinstance(value, list) else [value])}
            keys = {k for k in ((step.get("refs") or {}).get("assessment"), config.get("assessmentName")) if k}
            scopes = [x for x in by_id.values() if x.get("type") == "create_application_scope" and keys & {(x.get("config") or {}).get("assessment"), (x.get("config") or {}).get("assessmentName")}]
            if not scopes:
                issues.append(_issue("warning", "l1-app-types", f"no application scope step names the assessment of the L1 rule '{rule}', so its application type was not checked", sid))
                continue
            held = {norm((by_id[a].get("config") or {}).get("applicationType")) for x in scopes for a in x.get("prerequisiteSteps") or [] if a in by_id and by_id[a].get("type") == "create_application"}
            if not wanted & held:
                names = sorted(str((by_id[a].get("config") or {}).get("applicationType")) for x in scopes for a in x.get("prerequisiteSteps") or [] if a in by_id and by_id[a].get("type") == "create_application")
                issues.append(_issue("error", "l1-app-types", f"the L1 rule '{rule}' runs on {' or '.join(sorted(map(str, value if isinstance(value, list) else [value])))} but the application scope of its assessment holds only: {', '.join(names) or 'no application'}. Add an application of that type to the scope's prerequisiteSteps (a new create_application step when the tenant has none)", sid))

    if existing_applications is not None:
        def norm_type(value: Any) -> str:
            return re.sub(r"[^a-z0-9]", "", str(value or "").lower())

        known: dict[str, str] = {}
        for entry in existing_applications:
            if isinstance(entry, dict):
                known[str(entry.get("name", "")).strip()] = norm_type(entry.get("type"))
            else:
                known[str(entry).strip()] = ""
        for sid, step in by_id.items():
            if step.get("type") != "create_application":
                continue
            reference = (step.get("refs") or {}).get("application") if isinstance(step.get("refs"), dict) else None
            wanted = norm_type((step.get("config") or {}).get("applicationType"))
            if reference:
                name = str(reference).strip()
                if name not in known:
                    issues.append(_issue("error", "applications", f"refs.application '{name}' is not an application of this tenant (existing: {', '.join(sorted(known)) or 'none'}): clear refs so the step creates it", sid))
                elif known[name] and wanted and known[name] != wanted:
                    issues.append(_issue("error", "applications", f"the existing application '{name}' is of type {known[name]} but the step needs {wanted}: reuse an application of the needed type, or create a new one under another name", sid))
            else:
                name = str(step.get("name") or "").strip()
                if name in known:
                    issues.append(_issue("error", "applications", f"the step creates '{name}' but the tenant already has an application with that name" + (f" (type {known[name]})" if known[name] else "") + ": reuse it (set refs.application) when the type is the one needed, otherwise give the new application another name", sid))

    for sid, step in by_id.items():
        if step.get("type") != "create_control_dependency":
            continue
        config = step.get("config") if isinstance(step.get("config"), dict) else {}
        source, target = by_id.get(config.get("sourceControl")), by_id.get(config.get("targetControl"))
        if source is None or target is None:
            issues.append(_issue("error", "dependency", f"the dependency names a control that is not a step of this use case (sourceControl '{config.get('sourceControl')}', targetControl '{config.get('targetControl')}')", sid))
            continue
        a, b = (source.get("config") or {}).get("assessmentName"), (target.get("config") or {}).get("assessmentName")
        if a and b and a != b:
            issues.append(_issue("error", "dependency", f"the dependency feeds '{target.get('name') or config.get('targetControl')}' (assessment '{b}') from '{source.get('name') or config.get('sourceControl')}' (assessment '{a}'): a run executes one assessment, so a rule only receives inputs from controls of its own assessment and this control would never start. Combine data from two assessments with link_control from each into a higher-layer control and a SQL rule over the linked evidence, or fetch both datasets in one assessment", sid))

    if existing_controls is not None:
        for sid, step in by_id.items():
            if step.get("type") != "create_control":
                continue
            config = step.get("config") if isinstance(step.get("config"), dict) else {}
            held = existing_controls.get(config.get("assessmentName"))
            number = str(config.get("displayable") or config.get("alias") or "")
            if not held or not number:
                continue
            by_number = {str(c.get("number")): str(c.get("name")) for c in held if isinstance(c, dict)}
            name = str(step.get("name") or "")
            if number in by_number and by_number[number] != name:
                issues.append(_issue("error", "controls", f"the control '{name}' takes number {number} in the existing assessment '{config.get('assessmentName')}', but that number is held by '{by_number[number]}': use a free number (describe_assessments gives nextFreeNumber) and keep the existing control as it is", sid))
            elif number not in by_number and name in by_number.values():
                issues.append(_issue("warning", "controls", f"a control named '{name}' already exists in '{config.get('assessmentName')}' under another number than {number}: reuse it instead of creating a second one", sid))

    issues.extend(_record_link_issues(by_id, record_links_confirmed, existing_controls))
    issues.extend(_scope_issues(by_id))

    produces_findings = any(re.search(r"NON_COMPLIANT", (s.get("config") or {}).get("sql") or "") for s in by_id.values())
    if (remediation_steps or produces_findings) and not remediation_confirmed:
        issues.append(_issue("error", "remediation-decision", "the user has not confirmed the remediation decision (action, workflow, both or none, and the layer of each): ask it in Questions and write the YAML after the answer; 'none' is also the user's answer"))

    errors = [i for i in issues if i["severity"] == "error"]
    return {
        "valid": not errors,
        "errors": errors,
        "warnings": [i for i in issues if i["severity"] == "warning"],
        "checked": {"steps": len(by_id), "rulesWithSql": len(parsed), "remediationSteps": len(remediation_steps),
                    "recordLinkSteps": sum(1 for s in by_id.values() if s.get("type") == LINK_RECORDS)},
    }


_blueprint_listing_cache: TTLCache[str, list[dict]] = TTLCache(maxsize=256, ttl=600)
_blueprint_listing_refreshed: TTLCache[str, bool] = TTLCache(maxsize=256, ttl=60)


def _workflow_folders(doc: Any) -> set[str]:
    """The blueprint folders the design's workflow steps name in refs.workflow."""
    steps = (doc.get("spec") or {}).get("steps") if isinstance(doc, dict) and isinstance(doc.get("spec"), dict) else None
    return {str(folder) for s in (steps if isinstance(steps, list) else []) if isinstance(s, dict) and s.get("type") == "create_workflow"
            for folder in [(s.get("refs") if isinstance(s.get("refs"), dict) else {}).get("workflow")] if folder}


async def _blueprint_listing(ctx: Context | None, folders: set[str] | None = None) -> list[dict] | None:
    """The workflow blueprints the platform lists (folder, description, hasDefinition), or None when they cannot be read: the check is then skipped.
    A listing that was read is kept per tenant for the cache's ttl; a failure is never kept, nor a listing whose tenant is unknown.
    A kept listing that lacks one of `folders` is read again (at most once a minute per tenant), so a blueprint created since is checked at once."""
    domain = preflight.identity_of(ctx).get("domainName")
    cached = _blueprint_listing_cache.get(domain) if domain else None
    if cached is not None and ((folders or set()) <= {row.get("folder") for row in cached} or domain in _blueprint_listing_refreshed):
        return cached
    if cached is not None:
        _blueprint_listing_refreshed[domain] = True
    try:
        from tools.workflow import blueprint_inspect
        output = await utils.make_API_call_to_CCow_and_get_response("/pc-api/v1/workflows", method="GET", request_body={"fields": "basic"}, ctx=ctx)
        listing = blueprint_inspect.summarize_listing(output, None) if isinstance(output, dict) and "items" in output else None
    except Exception:
        return None
    if not isinstance(listing, list):
        return None
    if domain:
        _blueprint_listing_cache[domain] = listing
    return listing


async def _backend_validation(yaml_text: str, ctx: Context | None) -> dict:
    """Asks the catalog's validate route (the one validate_use_case_yaml and push_use_case use) whether it accepts the YAML. Writes nothing.
    {valid: true|false|None, validation_errors?, problem?}; None when it could not be asked."""
    try:
        import httpx
        from constants import constants
        from tools.playbook import usecase_push as push_logic
        prepared = push_logic.prepare(yaml_text, None)
    except ValueError as e:
        return {"valid": False, "validation_errors": [str(e)]}
    except Exception as e:  # the push module or its settings are not available here
        logger.exception("check_use_case_design could not prepare the backend validation")
        return {"valid": None, "problem": utils.error_message("ask the catalog to validate the use case", e)}

    async def post(payload: dict):
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(utils.host + constants.URL_PLAYBOOK_VALIDATE, json=payload, headers=utils.get_cc_headers(ctx), timeout=60)
        except httpx.HTTPError as e:
            return None, None, f"the catalog could not be reached ({type(e).__name__})"
        try:
            return response.status_code, response.json(), None
        except ValueError:
            return response.status_code, response.text, None

    try:
        return await push_logic.validate(prepared, post)
    except Exception as e:
        logger.exception("check_use_case_design backend validation failed")
        return {"valid": None, "problem": utils.error_message("ask the catalog to validate the use case", e)}


@mcp.tool()
async def check_use_case_design(yaml_text: str, remediation_columns: dict[str, list[str]] | None = None, remediation_confirmed_by_user: bool = False, user_configurable: list[str] | None = None, rule_systems: dict[str, Any] | None = None, new_rules: list[str] | None = None, rule_app_types: dict[str, Any] | None = None, existing_applications: list[Any] | None = None, existing_controls: dict[str, list[dict]] | None = None, record_links_confirmed_by_user: bool = False, matched_use_case_id: str | None = None, ctx: Context | None = None) -> dict:
    """
    Purpose:
        Check a use-case YAML against the designer's own rules before it is returned: that it parses, that every step has an id and valid prerequisites, that every
        evidence SQL follows the Standard Evidence Schema (a fetch rule evidence: System, Source, ResourceID, ResourceName, ResourceType, ResourceURL, ResourceLocation,
        ResourceTags first, then the record fields; a validation rule evidence, i.e. one holding any compliance field: the same, then ValidationStatusCode,
        ValidationStatusNotes, ComplianceStatus, ComplianceStatusReason, EvaluatedTime, UserAction, ActionStatus, ActionResponseURL last; case-sensitive, in order), that
        every step has exactly the catalog's step keys (id, type, level, name, description, intentPhrases, prerequisiteSteps, refs, config) and
        spec.intentPhrases.inScope is filled (as the backend requires on push), that every action or workflow is triggered by an evidence a prerequisite rule writes, that each such evidence outputs the columns its READMEs require at position 9
        (after ResourceTags, before ValidationStatusCode), and that the user's remediation decision was confirmed, and that every value the requirement makes
        user-configurable is declared in spec.inputs and used, and that every evidence record link step (link_evidence_records) was confirmed by the user, is the only
        one for its assessment, and links two different controls of that assessment whose evidences its prerequisite steps produce under the same config.evidenceName.
        It also finds every assessment where one control feeds another through a create_control_dependency (an L1 inventory feeding a check): the user must be asked
        whether to link their evidence records, so such an assessment needs a link step or record_links_confirmed_by_user. Every L1 asset needs its own
        create_application_scope step (config.assessment names it) that binds at least one application step, and every non-SQL L1 rule lists that scope in its
        prerequisiteSteps: an application alone cannot run an asset. Every refs value is a plain id (refs.assessment is the assessment's kebab-case slug, never its
        display name), except refs.application (an existing application's exact name). When all of this passes, it also asks the catalog's own check (the one
        validate_use_case_yaml and push_use_case run) and adds its errors, so a design id is only given to a YAML the catalog accepts; backendValid reports that
        answer (null when the catalog could not be asked). It writes nothing to the platform.

    Inputs:
        yaml_text: the whole use case, as YAML text.
        remediation_columns: {"<evidenceName>": ["<column>", ...]} for the evidence that triggers each action or workflow: the columns its READMEs require, with their exact names.
            An evidence with no required column is given an empty list, and only after its READMEs were read.
        remediation_confirmed_by_user: true only when the user answered the remediation question (including "none") and the layer of each remediation.
        rule_systems: {"<rule name>": "<system the rule reads>"} for every L1 rule step: the product, such as "okta", "workday" or "aws", never the connector type. Two connector types of one product
            (HttpRequest and OktaConnector for Okta) are one system; a rule that needs no application is "nocredapp". An L1 assessment may hold rules of one system only. Pass it every time you write an L1 rule; leave it out only when the use case has no L1 rule.
        rule_app_types: {"<rule name>": "<application type>"} (or a list of acceptable types) for every L1 rule step: the `appTypes` find_rule_by_name returned, `NoCredApp` for a rule that needs no
            application. The application scope of the rule's assessment must hold an application of that type, or the rule has nothing to run against. Leave it out only when the use case has no L1 rule.
        existing_applications: the tenant's applications from preflight_tenant, each as {"name": ..., "type": ...} (an empty list when it has none). Every `refs.application` must be one of them, with
            the type the step needs; a step that creates an application must not reuse the name of an existing one. A name kept from the matched use case that the tenant does not have is an
            application to create, so its `refs` must be empty. Leave it out only when you did not call preflight_tenant.
        existing_controls: {"<assessment name>": [{"number": ..., "name": ...}, ...]} for every existing assessment the design adds controls to: the `controls` describe_assessments returned (parents
            included). A control step whose number is held by a control with another name is an error: take a free number (describe_assessments gives nextFreeNumber). Leave it out only when no
            existing assessment is reused. An evidence record link may name a control listed here.
        new_rules: the names of the rules this use case builds new (no existing rule). A new L1 rule that feeds an action or workflow must state in its description every column that remediation requires, since its
            output is defined only there. Leave it out when no rule is new.
        user_configurable: the names of the values the requirement says the user sets ("user-configured", "user input", a threshold or period they choose), as named in spec.inputs. Each must be
            declared in spec.inputs and used by a step as ${{ inputs.<name> }}; pass an empty list when the requirement names none. Every ${{ inputs.<name> }} in any step must be declared in spec.inputs whatever you pass.
        record_links_confirmed_by_user: true only when the user answered the evidence record link question (including "none"). A link_evidence_records step while this is
            false is an error, and so is an assessment whose controls are joined by a create_control_dependency but that has no link step while this is false.
        matched_use_case_id: PARTIAL only: the metadata.id of the use case the requirement was matched with. The design is pushed as a new use case, so its metadata.id
            must differ from it, metadata.labels.derivedFrom must equal it and metadata.version must be "1.0.0". Leave it out for a Not matched design.

    Returns:
        valid, errors, warnings (each: check, step, message), checked and backendValid (the catalog's answer: true, false, or null when it could not be asked).
        Fix every error and call again; do not return a YAML with errors.
    """
    doc, problem = parse(yaml_text)
    if problem:
        return {"valid": False, "errors": [problem], "warnings": [], "checked": {"steps": 0}}
    result = check(doc, remediation_columns, bool(remediation_confirmed_by_user), user_configurable, rule_systems, new_rules, rule_app_types, existing_applications, existing_controls, bool(record_links_confirmed_by_user), matched_use_case_id)
    folders = _workflow_folders(doc)
    blueprint_errors = blueprint_fit.issues(doc, await _blueprint_listing(ctx, folders)) if folders else []
    if blueprint_errors:
        result["errors"] = list(result["errors"]) + blueprint_errors
        result["valid"] = False
    if result["valid"]:
        # The same check the catalog runs on push, so a design id is only given to a YAML the catalog accepts.
        backend = await _backend_validation(yaml_text, ctx)
        result["backendValid"] = backend.get("valid")
        if backend.get("valid") is False:
            result["errors"] = list(result["errors"]) + [_issue("error", "backend", str(m)) for m in (backend.get("validation_errors") or [backend.get("problem") or "the catalog refused the YAML"])]
            result["valid"] = False
        elif backend.get("valid") is None:
            result["warnings"] = list(result["warnings"]) + [_issue("warning", "backend", f"the catalog's own check could not be asked ({backend.get('problem') or 'no answer'}): call validate_use_case_yaml before the YAML is planned or pushed")]
    if result["valid"]:
        arguments = {"remediation_columns": remediation_columns, "remediation_confirmed_by_user": remediation_confirmed_by_user, "user_configurable": user_configurable,
                     "rule_systems": rule_systems, "new_rules": new_rules, "rule_app_types": rule_app_types, "existing_applications": existing_applications,
                     "existing_controls": existing_controls, "record_links_confirmed_by_user": record_links_confirmed_by_user,
                     "matched_use_case_id": matched_use_case_id}
        did = design_store.save(yaml_text, preflight.identity_of(ctx).get("domainName"), arguments)
        if did:
            result["designId"] = did
            result["stored"] = "This design is stored under designId. Put the id in your answer: whoever reads your answer fetches the design with get_design(designId), so do not paste the YAML."
    return result


@mcp.tool()
async def get_design(design_id: str, step_ids: list[str] | None = None, ctx: Context | None = None) -> dict:
    """
    Purpose:
        Read a design that passed check_use_case_design, by the designId that call returned. Read-only.

    Inputs:
        design_id: the designId.
        step_ids: optional step ids; returns just those steps (and spec.inputs) instead of the whole YAML.

    Returns:
        success, designId, name, outline (every step: id, type, level, name, prerequisiteSteps) and either yaml (the whole design) or steps (the ones asked for, with missing: ids that do not exist).
    """
    return design_store.read(design_id, preflight.identity_of(ctx).get("domainName"), step_ids)