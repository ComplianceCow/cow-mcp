"""The tools that check and push a use-case YAML into the Playbook graph. The rules are in usecase_push.py.

Pushing writes to a catalog every tenant shares, so neither tool is registered unless PLAYBOOK_PUSH_ENABLED is set, and only a recipe written
for a person who approves each push should list push_use_case among its tools. validate_use_case_yaml writes nothing.
"""
from __future__ import annotations

import os
from typing import Any

import httpx
from fastmcp import Context

from constants import constants
from mcpconfig.config import mcp
from tools.playbook import design_store, preflight
from tools.playbook import usecase_push as push_logic
from utils import utils

TIMEOUT = float(os.environ.get("PLAYBOOK_PUSH_TIMEOUT", "120") or 120)


def enabled() -> bool:
    return os.environ.get("PLAYBOOK_PUSH_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}


def _poster(ctx: Context | None, route: str, transport: httpx.AsyncBaseTransport | None = None) -> push_logic.Post:
    """Sends the request with the caller's own credentials and keeps the status and the whole body: the shared helper keeps only a
    description of an error, and a validation answer is a list."""
    async def post(payload: dict) -> tuple[int | None, Any, str | None]:
        try:
            async with httpx.AsyncClient(transport=transport) as client:
                response = await client.post(utils.host + route, json=payload, headers=utils.get_cc_headers(ctx), timeout=TIMEOUT)
        except httpx.TimeoutException:
            return None, None, f"the backend did not answer within {int(TIMEOUT)} seconds, so it is not known what it concluded"
        except httpx.HTTPError as e:
            return None, None, f"the backend could not be reached ({type(e).__name__}), so nothing was sent through"
        try:
            return response.status_code, response.json(), None
        except ValueError:
            return response.status_code, response.text, None
    return post


@mcp.tool()
async def validate_use_case_yaml(yaml_text: str | None = None, source_name: str | None = None, design_id: str | None = None, ctx: Context | None = None) -> dict:
    """
    Purpose:
        Ask the backend whether a use-case YAML is valid. It writes nothing, and can be called as often as you like while you write the YAML.
        check_use_case_design already asks the backend (its backendValid); call this one when that was null, or for a YAML not checked there.
        Step types the catalog accepts: create_application, create_application_scope, create_control, create_rule, create_control_dependency,
        link_control, link_evidence_records (evidence record links: one step per assessment), create_action, create_workflow, create_report.

    Inputs:
        yaml_text: the WHOLE use case, as YAML text: apiVersion, kind: UseCase, metadata and spec with all its steps. Never a part of it
            (only the steps, only one step, or the root without steps). Leave it out and give design_id to check a stored design.
        design_id: the designId a valid check_use_case_design returned; used when yaml_text is left out. Do not paste the YAML when you have the id.
        source_name: the file name it would be recorded under, such as "servicenow.yaml". Left out, it is the use case's id plus .yaml.

    Returns:
        {valid: true} when the backend accepts it. {valid: false, validation_errors, error_count, problem} when it does not: fix every listed
        error and call again. A document that is not a whole use case (no kind, no steps ...) is valid: false with the reason, without asking
        the backend. {valid: null, problem} when the backend could not be asked or answered in a form not known: that is not a yes.
    """
    yaml_text, missing = _yaml_of(yaml_text, design_id, ctx)
    if missing:
        return {"valid": False, "validation_errors": [missing], "error_count": 1, "problem": missing}
    try:
        prepared = push_logic.prepare(yaml_text, source_name)
    except ValueError as e:
        return {"valid": False, "validation_errors": [str(e)], "error_count": 1,
                "problem": f"{e}. Pass the whole use case (apiVersion, kind: UseCase, metadata, spec with every step), or its design_id."}
    checked = await push_logic.validate(prepared, _poster(ctx, constants.URL_PLAYBOOK_VALIDATE))
    return {**push_logic.summary(prepared), **checked}


def _yaml_of(yaml_text: str | None, design_id: str | None, ctx: Context | None) -> tuple[str | None, str | None]:
    """The YAML to use: the text given, or the design stored under design_id. (yaml, None), or (None, why) when there is neither."""
    if yaml_text not in (None, ""):
        return yaml_text, None
    if not design_id:
        return None, "Give yaml_text (the whole use case) or a design_id from a valid check_use_case_design call."
    stored = design_store.load(design_id, preflight.identity_of(ctx).get("domainName"))
    if stored is None:
        return None, f"No stored design '{design_id}' for this tenant: give yaml_text, or the designId of a valid check_use_case_design call."
    return stored[0], None


@mcp.tool()
async def push_use_case(
    yaml_text: str | None = None,
    source_name: str | None = None,
    replace: bool = False,
    approval: str | None = None,
    design_id: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Purpose:
        Push a use-case YAML into the Playbook catalog. The catalog is shared by every tenant, so this is done only with a person's approval
        of exactly what is pushed.

    How to call it, always in two steps:
        1. Call it with the YAML and NO approval. Nothing is written. The backend checks the document and you get a preview: the id, version,
           name, lifecycle, how many steps of each type, and, only if the document is valid, an `approval` code. Show the preview to the person
           and ask whether to push it. A document that is not valid gets its errors and no approval code: fix them and start again.
        2. Only if they say yes, call it again with the same yaml_text, source_name and replace, and the `approval` from the preview. A YAML
           that changed after the preview needs a new preview and a new yes.
        When the person already approved pushing exactly this design before step 1 (for example an orchestrator asked them "Shall I push this
        use case to the playbook catalog?" for the agreed design and they said yes, and gave you its design_id), that yes is the approval: call
        step 1, and if it returns an approval code, call step 2 at once without asking again. The approval code still makes sure that exactly
        the previewed document is written.

    Inputs:
        yaml_text: the whole use case, as YAML text. Leave it out and give design_id to push a design stored by check_use_case_design, unchanged.
        design_id: the designId a valid check_use_case_design returned; used when yaml_text is left out. Do not paste the YAML when you have the id.
        source_name: the file name to record it under, such as "servicenow.yaml". Left out, it is the use case's id plus .yaml.
        replace: true only when the person has agreed to overwrite a version that is already in the catalog.
        approval: the code from the preview. Without it nothing is written.

    Returns:
        Step 1: {pushed: false, valid, needs_approval, preview fields, approval?, validation_errors?}.
        Step 2: {pushed, unchanged?, problem?, validation_errors?, conflict?, loaded?, backend}. `pushed` is true when the backend says it wrote
        the document, or (with unchanged: true) that exactly this document is already in the catalog. A conflict means this id and version are
        already in the catalog with other content: do not retry with replace unless the person agrees to overwrite it.
    """
    yaml_text, missing = _yaml_of(yaml_text, design_id, ctx)
    if missing:
        return {"pushed": False, "problem": missing}
    try:
        prepared = push_logic.prepare(yaml_text, source_name, replace)
    except ValueError as e:
        return {"pushed": False, "valid": False, "validation_errors": [str(e)],
                "problem": f"{e}. Push the whole use case (apiVersion, kind: UseCase, metadata, spec with every step), or give its design_id."}
    if approval is None:
        return await push_logic.review(prepared, _poster(ctx, constants.URL_PLAYBOOK_VALIDATE))
    return await push_logic.push(prepared, approval, _poster(ctx, constants.URL_PLAYBOOK_LOAD))