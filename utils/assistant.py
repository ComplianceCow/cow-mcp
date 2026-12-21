import asyncio
import traceback
import base64
import json
import re
import secrets
import string
from http import HTTPStatus
from typing import Any, Dict, List, Optional, Tuple, Union

from uuid import UUID

from fastmcp import Context
from constants import constants
from utils import utils
from utils.debug import logger


def sanitize(text: str) -> str:
    """Sanitize string by replacing non-alphanumeric characters with hyphens and stripping excess hyphens."""
    if not text:
        return ""
    sanitized = re.sub(r"[^a-zA-Z0-9]+", "-", str(text).strip())
    return sanitized.strip("-")


def generate_random_alphanumeric_string(length: int = 6) -> str:
    """Generate a random alphanumeric string of given length."""
    chars = string.ascii_letters + string.digits
    return "".join(secrets.choice(chars) for _ in range(length))


def construct_assistant_rule(
    evidence_names: List[Dict[str, str]],
    plan_name: str,
    plan_id: str,
    plan_control_displayable: str,
    rule_name: str = "",
    meaningful_name: str = "",
) -> Dict[str, Any]:
    """Construct rule dictionary payload based on inputs.

    Args:
        evidence_names: List of evidence objects/dicts, each containing evidenceName and columnName.
        plan_name: Name of the plan (plan.Name).
        plan_id: ID of the plan (plan.ID).
        plan_control_displayable: Displayable control name (planControl.Displayable).
        rule_name: Optional explicit rule name. If empty, auto-generated using formula.
        meaningful_name: Optional meaningful name (25-35 characters) for the rule.

    Returns:
        Dictionary representation of the constructed rule payload.
    """
    evidence_items: List[Tuple[str, str]] = [
        (
            str(getattr(item, "evidenceName", None) or (item.get("evidenceName", "") if isinstance(item, dict) else "")).strip(),
            str(getattr(item, "columnName", None) or (item.get("columnName", "") if isinstance(item, dict) else "")).strip(),
        )
        for item in (evidence_names or [])
        if (getattr(item, "evidenceName", None) or (item.get("evidenceName") if isinstance(item, dict) else None))
    ]

    if not rule_name or not str(rule_name).strip():
        random_str = generate_random_alphanumeric_string(6)
        rule_name = f"{sanitize(meaningful_name or plan_name)}ctl{sanitize(plan_control_displayable)}A{sanitize(plan_id)}{random_str}".replace("-", "")
    else:
        rule_name = str(rule_name).strip()

    n = len(evidence_items)
    minio_file_path = "<<MINIO_FILE_PATH>>"
    task_name = "FilterServiceNowEvidenceV2"
    task_purpose = "FilterServiceNowEvidence"
    task_description = "FilterServiceNowEvidence"

    # Construct spec.inputs
    inputs: Dict[str, Any] = {"EntityFilter": {}}
    for ev, col in evidence_items:
        inputs[ev] = minio_file_path
        inputs[f"{ev}_columnname"] = col

    # Construct spec.inputsMeta__
    inputs_meta: List[Dict[str, Any]] = [
        {
            "name": "EntityFilter",
            "dataType": "JSON",
            "repeated": False,
            "defaultValue": [],
            "allowedValues": [],
            "showField": True,
            "required": True,
        }
    ]
    for ev, col in evidence_items:
        inputs_meta.append(
            {
                "name": ev,
                "dataType": "FILE",
                "repeated": False,
                "defaultValue": minio_file_path,
                "allowedValues": [],
                "showField": True,
                "required": False,
            }
        )
        inputs_meta.append(
            {
                "name": f"{ev}_columnname",
                "dataType": "STRING",
                "repeated": False,
                "defaultValue": col,
                "allowedValues": [],
                "showField": True,
                "required": False,
            }
        )

    # Construct spec.outputsMeta__
    outputs_meta: List[Dict[str, Any]] = []
    for ev, _ in evidence_items:
        outputs_meta.append(
            {
                "name": f"{ev}_filtered",
                "dataType": "FILE",
                "description": f"{ev}_filtered",
                "repeated": False,
                "allowedValues": [],
                "defaultValue": minio_file_path,
                "showField": True,
                "required": True,
            }
        )

    # Construct spec.tasks
    tasks: List[Dict[str, Any]] = []
    for i in range(1, n + 1):
        tasks.append(
            {
                "name": task_name,
                "alias": f"t{i}",
                "type": "task",
                "appTags": {
                    "appType": ["nocredapp"],
                    "environment": ["logical"],
                    "execlevel": ["app"],
                },
                "purpose": task_purpose,
                "description": task_description,
            }
        )

    # Construct spec.ioMap
    io_map: List[str] = []
    # 1. EntityFilter input mapping for tasks t1 .. tn
    for i in range(1, n + 1):
        io_map.append(f"t{i}.Input.EntityFilter:=*.Input.EntityFilter")

    # 2. Evidence input mapping for tasks t1 .. tn
    for i, (ev, _) in enumerate(evidence_items, 1):
        io_map.append(f"t{i}.Input.EvidenceFile:=*.Input.{ev}")
        io_map.append(f"t{i}.Input.EntityNameColumn:=*.Input.{ev}_columnname")

    # 3. Output filtered mapping for evidences (FilteredEvidenceFile)
    for i, (ev, _) in enumerate(evidence_items, 1):
        io_map.append(f"*.Output.{ev}_filtered:=t{i}.Output.FilteredEvidenceFile")

    # 4. Final compliance status & log mappings from tn (last task)
    if n > 0:
        last_task_alias = f"t{n}"
        io_map.append(f"*.Output.CompliancePCT_:={last_task_alias}.Output.CompliancePCT_")
        io_map.append(f"*.Output.ComplianceStatus_:={last_task_alias}.Output.ComplianceStatus_")
        io_map.append(f"*.Output.LogFile:={last_task_alias}.Output.LogFile")

    # Assemble complete rule payload structure
    rule_dict: Dict[str, Any] = {
        "apiVersion": "rule.policycow.live/v1alpha1",
        "kind": "rule",
        "meta": {
            "name": rule_name,
            "purpose": rule_name,
            "description": rule_name,
            "labels": {
                "appType": ["nocredapp"],
                "environment": ["logical"],
                "execlevel": ["app"],
            },
        },
        "spec": {
            "inputs": inputs,
            "inputsMeta__": inputs_meta,
            "outputsMeta__": outputs_meta,
            "tasks": tasks,
            "ioMap": io_map,
        },
    }

    return rule_dict


async def get_assessment_details_api(assessment_id: str, ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Fetch assessment basic details by assessment ID."""
    url = f"{constants.URL_PLANS}/{assessment_id}?fields=basic"
    logger.info(f"get_assessment_details_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    logger.info(f"get_assessment_details_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def get_control_details_api(control_id: str, ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Fetch control basic details by control ID."""
    url = f"{constants.URL_PLAN_CONTROLS}/{control_id}?fields=basic"
    logger.info(f"get_control_details_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    logger.info(f"get_control_details_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def create_rule_api(rule_payload: Union[Dict[str, Any], str], type: str = "yaml", ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Create a new rule via CCow API."""
    url = constants.URL_FETCH_RULES  # /pc-api/v1/rules
    payload_str = json.dumps(rule_payload, indent=2) if isinstance(rule_payload, dict) else str(rule_payload)
    logger.info(f"create_rule_api: POST {url} (type={type})\nPayload:\n{payload_str}")
    resp = await utils.make_API_call_to_CCow(rule_payload, url, type=type, ctx=ctx)
    logger.info(f"create_rule_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp



async def publish_rule_api(rule_name: str, cc_rule_name: Optional[str] = None, ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Publish a rule via CCow API."""
    url = constants.URL_PUBLISH_RULE 
    payload = {
        "ruleName": rule_name,
        "ccRuleName": cc_rule_name or rule_name,
    }
    logger.info(f"publish_rule_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow(payload, url, type="json", ctx=ctx)
    logger.info(f"publish_rule_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def link_rule_to_control_api(control_id: str, rule_id: str,  create_evidence: bool = True, create_input: bool = False, evidence_weight: float = None,  ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Link a published rule to a plan control."""
    url = f"{constants.URL_PLAN_CONTROLS}/{control_id}/link-rule"
    payload = {
        "ruleId": rule_id,
        "createEvidence": create_evidence,
        "addAsAssessmentUserInput": create_input,
    }

    if evidence_weight is not None:
        payload["evidenceWeight"] = evidence_weight
    logger.info(f"link_rule_to_control_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow_and_get_response(url,"POST",payload, ctx=ctx)
    logger.info(f"link_rule_to_control_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def get_sample_data_api(
    evidence_id: str,
    entity_filter: Any = "",
    ctx: Optional[Context] = None
) -> Union[Dict[str, Any], str]:
    """Fetch sample data for an evidence: POST /v1/getsampledata"""
    url = constants.URL_GET_SAMPLE_DATA
    payload = {
        "EntityFilter": entity_filter if entity_filter is not None else "",
        "evidenceId": evidence_id,
    }
    logger.info(f"get_sample_data_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2) if isinstance(payload, (dict, list)) else payload}")
    resp = await utils.make_API_call_to_CCow(payload, url, type="json", ctx=ctx)
    logger.info(f"get_sample_data_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def get_evidence_data(
    target_evidence_id: str,
    limit: Optional[int] = 3,
    return_all: bool = False,
    ctx: Optional[Context] = None
) -> Dict[str, Any]:
    """Fetch evidence data for a given target evidence ID.

    Args:
        target_evidence_id: The ID of the evidence to fetch.
        limit: Optional maximum number of evidence items to return (default: 3). If None or <= 0, returns all items.
        return_all: If True, returns all records without applying any limit.
        ctx: Optional MCP Context.

    Returns:
        Dict containing list of sample items or an error dictionary.
    """
    try:
        if not target_evidence_id:
            return {"error": "No matching evidence found"}

        data_payload = {
            "evidenceID": target_evidence_id,
            "templateType": "evidence",
            "status": ["active"],
            "returnFormat": "json",
            "isSrcFetchCall": True,
            "isUserPriority": True,
            "considerFileSizeRestriction": True,
            "viewEvidenceFlow": True
        }
        output = await utils.make_API_call_to_CCow(data_payload, constants.URL_DATAHANDLER_FETCH_DATA, ctx=ctx)
        logger.debug("output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))

        if isinstance(output, str) or (isinstance(output, dict) and "error" in output):
            logger.error("get_sample_evidence_records fetch_evidence_records error: {}\n".format(output))
            return {"error": utils.error_message(f"fetch the data of evidence {target_evidence_id}", output)}

        if isinstance(output, dict) and output.get("Message") == "CANNOT_FIND_THE_FILE":
            return {"error": f"Evidence {target_evidence_id} has no data file yet."}

        if not isinstance(output, dict) or "fileBytes" not in output:
            return {"error": f"Evidence {target_evidence_id} has no records to display."}

        decoded_bytes = base64.b64decode(output["fileBytes"])
        decoded_string = decoded_bytes.decode('utf-8')
        obj_list = json.loads(decoded_string)

        sample_items = []
        if isinstance(obj_list, list):
            for item in obj_list:
                if not isinstance(item, dict):
                    continue
                if "id" not in item:
                    continue
                new_item = {k: v for k, v in item.items() if not k.endswith("__") and k != "id"}
                sample_items.append(new_item)
                if not return_all and limit is not None and limit > 0 and len(sample_items) == limit:
                    break

        return {"items": sample_items}

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("get_evidence_data exception: {}\n".format(e))
        return {"error": utils.error_message(f"fetch the data of evidence {target_evidence_id}", e)}


async def get_control_details_with_displayable_api(displayable: str, plan_id: Optional[str],plan_name:Optional[str], ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    if not plan_id and not plan_name:
        return {"error":"Either plan_id or plan_name must be provided."}

    if not plan_id and plan_name:
        plan_resp = get_assessment_details_api_with_name(plan_name,ctx=ctx)
        plan_id = (plan_resp.get("items") or [{}])[0].get("id")

    if not plan_id:
        return {"error": f"Assessment '{plan_name}' was not found."}
    
    url = f"{constants.URL_PLAN_CONTROLS}?fields=basic&plan_id={plan_id}&displayable={displayable}"
    logger.info(f"get_control_details_with_displayable_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    logger.info(f"get_control_details_with_displayable_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def get_assessment_details_api_with_name(assessmentName: str, ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Fetch assessment details by assessment ID."""
    url = f"{constants.URL_PLANS}?fields=basic&name={assessmentName}"
    logger.info(f"get_assessment_details_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    logger.info(f"get_assessment_details_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def fetch_all_assets_api(ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Fetch all assets"""
    url = constants.URL_ASSETS
    logger.info(f"fetch_all_assets_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    return resp


async def create_asset_api(asset_name: str, appScopeId: str | None = "", ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Create a new asset asset"""
    payload = {
        "name": str(asset_name).strip(),
        "categoryName": "Integrations",
        "type": "integration",
        "configId": appScopeId,
        "status": "active",
        "linkToDefaultCCFPlan": {},
    }
    url = constants.URL_PLANS
    logger.info(f"create_asset_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow_and_get_response(url, "POST", payload, ctx=ctx)
    logger.info(f"create_asset_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


def find_scope_item(response, item_id: str) -> dict | None:
    if not isinstance(response, dict) or not isinstance(response.get("items"), list):
        raise ValueError(f"The lookup for {item_id} returned an invalid response. Retry the lookup.")
    for item in response["items"]:
        if isinstance(item, dict) and item.get("id") == item_id:
            return item
    return None


async def get_application_scope(scope_id: str, ctx: Context | None) -> dict:
    logger.debug("Looking up application scope %s", scope_id)
    output = await utils.make_GET_API_call_to_CCow(
        constants.URL_CONFIGURATION, ctx=ctx, query_params={"id": scope_id},
    )
    if isinstance(output, dict) and output.get("statusCode") == HTTPStatus.NOT_FOUND:
        raise LookupError(f"Application scope {scope_id} was not found in this tenant. Check the scope ID and your access.")
    if utils.handle_error_response(output, "get_application_scope"):
        raise ValueError(f"Could not load application scope {scope_id}. Check your access or try again.")
    scope = find_scope_item(output, scope_id)
    if scope is None:
        raise LookupError(f"Application scope {scope_id} was not found in this tenant. Check the scope ID and your access.")
    return scope


def get_scope_application_ids(scope: dict) -> list[str]:
    value = scope.get("credentialRef")
    if value is None:
        return []
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError("The platform returned an invalid application list. Check the scope in the platform before continuing.")
    return value


def rule_application_requirements(rule: dict) -> list[dict]:
    tasks = (rule.get("spec") or {}).get("tasks", rule.get("tasks")) or []
    return [
        {
            "task": task.get("alias") or task.get("aliasref") or task.get("name") or f"Task {index}",
            "appTags": task.get("appTags") or {},
        }
        for index, task in enumerate(tasks, 1)
    ]


def task_requires_application_credentials(task: dict) -> bool:
    return any(value.lower() != "nocredapp" for value in task["appTags"].get("appType", []) if value)


def application_matches_tags(application: dict, tags: dict) -> bool:
    application_tags = application.get("othersTags") or {}
    return all(
        not values or set(values).intersection(application_tags.get(key) or [])
        for key, values in tags.items()
    )


def resolve_application_bindings(
    tasks: list[dict],
    catalog: dict[str, dict],
    scope_ids: list[str] | None = None,
) -> dict:
    if not tasks or not any(map(task_requires_application_credentials, tasks)):
        return {"status": "no_credentialed_tasks", "tasks": tasks}
    if not task_requires_application_credentials(tasks[0]):
        return {"status": "no_credentialed_first_task", "tasks": tasks}

    main_tags = tasks[0]["appTags"]
    scope_apps = catalog.values() if scope_ids is None else (
        catalog[application_id] for application_id in scope_ids if application_id in catalog
    )
    candidates = [app for app in scope_apps if application_matches_tags(app, main_tags)]
    if len(candidates) != 1:
        return {
            "status": "ambiguous_main" if candidates else "missing_main",
            "tasks": tasks,
            "mainCandidates": [application_binding_summary(app) for app in candidates],
            "catalogCandidates": [
                application_binding_summary(app) for app in catalog.values() if application_matches_tags(app, main_tags)
            ],
        }

    main_application = candidates[0]
    main_id = main_application["id"]
    reference_ids = list(dict.fromkeys(main_application.get("referencedCredentialIds") or []))
    linked_apps = [catalog[key] for key in reference_ids if key in catalog and key != main_id]
    task_applications = [main_application, *linked_apps]
    results = [{**tasks[0], "status": "main", "application": application_binding_summary(main_application)}]
    for task in tasks[1:]:
        if not task_requires_application_credentials(task):
            results.append({**task, "status": "no_credentials"})
            continue
        task_tags = task["appTags"]
        matches = [app for app in task_applications if application_matches_tags(app, task_tags)]
        if len(matches) == 1:
            application = matches[0]
            results.append({
                **task,
                "status": "main" if application is main_application else "linked",
                "application": application_binding_summary(application),
            })
        else:
            results.append({
                **task,
                "status": "ambiguous_link" if matches else "missing_link",
                "candidates": [
                    application_binding_summary(app) for app in catalog.values() if application_matches_tags(app, task_tags)
                ],
            })

    missing_ids = [application_id for application_id in reference_ids if application_id not in catalog]
    configured = not missing_ids and all(task["status"] in {"main", "linked", "no_credentials"} for task in results)
    validated = configured and all(task.get("application", {}).get("isValidated", True) for task in results)
    return {
        "status": "resolved" if configured else "unresolved_links",
        "ready": validated,
        "mainApplication": application_binding_summary(main_application),
        "scopeApplicationIds": [main_id],
        "missingReferencedApplicationIds": missing_ids,
        "tasks": results,
    }


def application_binding_summary(application: dict) -> dict:
    return {
        "applicationId": application["id"],
        "credentialName": application.get("credentialName"),
        "applicationType": application.get("appType"),
        "othersTags": application.get("othersTags") or {},
        "referencedCredentialIds": application.get("referencedCredentialIds") or [],
        "isValidated": bool(application.get("isValidated")),
    }


async def get_application_credentials_by_ids(ids: list[str], ctx: Context | None) -> dict[str, dict]:
    credentials = {}
    page_size = 50
    for start in range(0, len(ids), page_size):
        batch_ids = ids[start:start + page_size]
        response = await utils.make_GET_API_call_to_CCow(
            constants.URL_CREATE_APPLICATION,
            ctx=ctx,
            query_params={"ids": batch_ids, "page_size": len(batch_ids)},
        )
        if not isinstance(response, dict) or "error" in response:
            raise LookupError("Could not load saved applications.")
        credentials.update({
            item["id"]: item for item in response.get("items", []) if item.get("id") in batch_ids
        })
    return credentials


async def get_assessment_default_scope(assessment_id: str, ctx: Context | None) -> dict:
    try:
        assessment_id = str(UUID(assessment_id))
    except (ValueError, TypeError, AttributeError):
        return {"success": False, "status": "invalid_request", "error": "Provide a valid assessment ID from the assessment list."}
    logger.debug("Looking up the default application scope for assessment %s", assessment_id)
    plan = await utils.make_GET_API_call_to_CCow(f"{constants.URL_PLANS}/{assessment_id}", ctx=ctx)
    if not isinstance(plan, dict) or plan.get("id") != assessment_id:
        status_code = plan.get("statusCode") if isinstance(plan, dict) else None
        logger.warning("Assessment lookup failed: assessment_id=%s status_code=%s", assessment_id, status_code)
        message = f"Could not look up assessment {assessment_id}. Check your access or try again."
        if status_code == HTTPStatus.NOT_FOUND:
            message = f"No assessment exists with ID {assessment_id}."
        return {
            "success": False,
            "status": "lookup_failed",
            "assessment_id": assessment_id,
            "error": message,
        }
    scope_id = plan.get("configId")
    if scope_id in (None, ""):
        logger.debug("Assessment %s has no default application scope", assessment_id)
        return {
            "success": True,
            "status": "unbound",
            "assessment_id": assessment_id,
            "scope_id": None,
            "application_ids": [],
        }
    try:
        scope_id = str(UUID(scope_id))
        scope = await get_application_scope(scope_id, ctx)
        application_ids = get_scope_application_ids(scope)
    except LookupError as error:
        logger.warning("Default scope lookup found no match: assessment_id=%s scope_id=%s", assessment_id, scope_id)
        return {
            "success": False,
            "status": "stale_scope",
            "error": str(error),
            "assessment_id": assessment_id,
            "scope_id": scope_id,
        }
    except (ValueError, TypeError, AttributeError) as error:
        logger.warning("Default scope lookup failed: assessment_id=%s scope_id=%s error=%s", assessment_id, scope_id, error)
        return {
            "success": False,
            "status": "lookup_failed",
            "error": str(error),
            "assessment_id": assessment_id,
        }
    logger.debug(
        "Found default scope: assessment_id=%s scope_id=%s application_count=%s",
        assessment_id, scope_id, len(application_ids),
    )
    return {
        "success": True,
        "status": "bound",
        "assessment_id": assessment_id,
        "scope_id": scope_id,
        "scope_name": scope.get("name"),
        "application_ids": application_ids,
    }


async def reconcile_assessment_scope_binding(
    assessment_id: str,
    scope_id: str,
    apply: bool,
    ctx: Context | None,
) -> dict:
    try:
        scope_id = str(UUID(scope_id))
    except (ValueError, TypeError, AttributeError):
        return {
            "success": False,
            "status": "invalid_request",
            "error": "Provide a valid application scope ID from the scope list.",
        }

    binding = await get_assessment_default_scope(assessment_id, ctx)
    if not binding["success"] and binding["status"] != "stale_scope":
        return binding
    if binding["success"] and binding["scope_id"] == scope_id:
        return binding

    assessment_id = binding["assessment_id"]
    current_scope_id = binding["scope_id"]
    if not apply:
        return {
            "success": False,
            "status": "binding_required",
            "error": (
                f"The saved default scope is {current_scope_id or 'unset'}. "
                f"The requested scope is {scope_id}. Set apply=True to save the change."
            ),
            "assessment_id": assessment_id,
            "scope_id": current_scope_id,
            "expected_scope_id": scope_id,
        }

    try:
        await get_application_scope(scope_id, ctx)
    except (LookupError, ValueError) as error:
        return {
            "success": False,
            "status": "scope_lookup_failed",
            "error": str(error),
            "assessment_id": assessment_id,
            "scope_id": scope_id,
        }

    logger.info(
        "Changing default application scope: assessment_id=%s current_scope_id=%s scope_id=%s",
        assessment_id, current_scope_id, scope_id,
    )
    patch = [{"op": "add", "path": "/configId", "value": scope_id}]
    output = await utils.make_API_call_to_CCow_and_get_response(
        f"{constants.URL_PLANS}/{assessment_id}", "PATCH", patch, ctx=ctx,
    )
    if isinstance(output, dict) and utils.handle_error_response(output, "reconcile_assessment_scope_binding"):
        logger.warning(
            "Default scope PATCH failed: assessment_id=%s scope_id=%s status_code=%s",
            assessment_id, scope_id, output.get("statusCode"),
        )
        return {
            "success": False,
            "status": "binding_update_failed",
            "error": f"Could not set application scope {scope_id} as the default for assessment {assessment_id}.",
            "assessment_id": assessment_id,
            "scope_id": scope_id,
        }

    saved_binding = await get_assessment_default_scope(assessment_id, ctx)
    if not saved_binding["success"] or saved_binding["scope_id"] != scope_id:
        logger.warning(
            "Default scope change unverified: assessment_id=%s expected_scope_id=%s saved_scope_id=%s",
            assessment_id, scope_id, saved_binding.get("scope_id"),
        )
        return {
            "success": False,
            "status": "binding_update_unverified",
            "error": f"Could not verify application scope {scope_id} as the saved default. Check the assessment before retrying.",
            "assessment_id": assessment_id,
            "scope_id": saved_binding.get("scope_id"),
            "expected_scope_id": scope_id,
        }

    logger.info("Default application scope verified: assessment_id=%s scope_id=%s", assessment_id, scope_id)
    saved_binding["binding_updated"] = True
    return saved_binding


async def update_application_scope_applications(
    scope_id: str,
    add_application_ids: list[str] | None,
    remove_application_ids: list[str] | None,
    apply: bool,
    ctx: Context | None,
) -> dict:
    try:
        scope_id = str(UUID(scope_id))
        additions = [str(UUID(application_id)) for application_id in add_application_ids or []]
        removals = {str(UUID(application_id)) for application_id in remove_application_ids or []}
    except (ValueError, TypeError, AttributeError):
        return {
            "success": False,
            "status": "invalid_request",
            "error": "Use the scope ID from the application scope list and application IDs from the application list.",
        }
    if removals.intersection(additions):
        return {
            "success": False,
            "status": "invalid_request",
            "error": "An application ID cannot be both added and removed.",
        }

    try:
        scope = await get_application_scope(scope_id, ctx)
        current_ids = get_scope_application_ids(scope)
    except LookupError as error:
        return {
            "success": False,
            "status": "scope_not_found",
            "error": str(error),
            "scope_id": scope_id,
        }
    except (ValueError, TypeError) as error:
        return {
            "success": False,
            "status": "lookup_failed",
            "error": str(error),
            "scope_id": scope_id,
        }

    requested_ids = dict.fromkeys(current_ids + additions)
    desired_ids = [application_id for application_id in requested_ids if application_id not in removals]
    added_ids = [application_id for application_id in desired_ids if application_id not in current_ids]
    removed_ids = [application_id for application_id in dict.fromkeys(current_ids) if application_id in removals]
    result = {
        "scope_id": scope_id,
        "scope_name": scope.get("name"),
        "application_ids": desired_ids,
        "added_application_ids": added_ids,
        "removed_application_ids": removed_ids,
    }
    if current_ids == desired_ids:
        logger.debug("Applications already match the request: scope_id=%s application_count=%s", scope_id, len(current_ids))
        return {"success": True, "status": "unchanged", "verified": True, **result}

    lookups = [
        utils.make_GET_API_call_to_CCow(
            constants.URL_CREATE_APPLICATION, ctx=ctx, query_params={"id": application_id},
        )
        for application_id in added_ids
    ]
    try:
        applications = await asyncio.gather(*lookups)
        for application_id, response in zip(added_ids, applications):
            if find_scope_item(response, application_id) is None:
                return {
                    "success": False,
                    "status": "application_not_found",
                    "error": f"Application {application_id} was not found in this tenant. Check the application ID and your access.",
                }
    except (ValueError, TypeError) as error:
        return {
            "success": False,
            "status": "lookup_failed",
            "error": str(error),
            "scope_id": scope_id,
        }

    if not apply:
        logger.debug("Previewed scope update: scope_id=%s additions=%s removals=%s", scope_id, len(added_ids), len(removed_ids))
        return {"success": True, "status": "preview", **result}

    logger.info(
        "Updating application scope: scope_id=%s current_count=%s additions=%s removals=%s",
        scope_id, len(current_ids), len(added_ids), len(removed_ids),
    )
    patch = [{"op": "replace", "path": "/credentialRef", "value": desired_ids}]
    output = await utils.make_API_call_to_CCow_and_get_response(
        f"{constants.URL_CONFIGURATION}/{scope_id}", "PATCH", patch, ctx=ctx,
    )
    if isinstance(output, dict) and output.get("statusCode"):
        status_code = output["statusCode"]
        logger.warning("Application scope PATCH failed: scope_id=%s status_code=%s", scope_id, status_code)
        if status_code in (HTTPStatus.CONFLICT, HTTPStatus.PRECONDITION_FAILED):
            return {
                "success": False,
                "status": "conflict",
                "error": "The applications in the scope changed. Preview the current scope before retrying.",
            }
        return {
            "success": False,
            "status": "update_failed",
            "error": f"Could not update application scope {scope_id}. Check write access and the requested applications.",
        }

    if not isinstance(output, dict):
        logger.warning("Application scope PATCH returned no result: scope_id=%s. Checking saved applications.", scope_id)
    try:
        saved_scope = await get_application_scope(scope_id, ctx)
        saved_ids = get_scope_application_ids(saved_scope)
    except (LookupError, ValueError, TypeError) as error:
        logger.warning("Application scope read-back failed: scope_id=%s error=%s", scope_id, error)
        return {
            "success": False,
            "status": "unverified",
            "error": f"Could not verify application scope {scope_id} after the update. Check the saved application list before retrying. {error}",
            "scope_id": scope_id,
        }

    if len(saved_ids) != len(desired_ids) or set(saved_ids) != set(desired_ids):
        logger.warning(
            "Saved scope applications differ from the request: scope_id=%s expected_count=%s saved_count=%s",
            scope_id, len(desired_ids), len(saved_ids),
        )
        return {
            "success": False,
            "status": "unverified",
            "error": "The saved applications differ from the requested applications. Inspect it before retrying.",
            "scope_id": scope_id,
            "application_ids": saved_ids,
        }
    logger.info("Application scope update verified: scope_id=%s application_count=%s", scope_id, len(saved_ids))
    result["application_ids"] = saved_ids
    return {"success": True, "status": "updated", "verified": True, **result}


async def get_plan_controls_api(
    plan_id: str,
    displayable: Optional[str] = None,
    page_size: int = 1000,
    ctx: Optional[Context] = None
) -> Union[Dict[str, Any], str]:
    """Fetch controls for a assessment, optionally filtered by displayable"""
    query = f"?fields=basic&plan_id={plan_id}&page=1&page_size={page_size}"
    if displayable:
        query += f"&displayable={displayable}"
    url = f"{constants.URL_PLAN_CONTROLS}{query}"
    logger.info(f"get_plan_controls_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    logger.info(f"get_plan_controls_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def create_plan_control_api(payload: Dict[str, Any], ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Create a plan control"""
    url = constants.URL_PLAN_CONTROLS
    logger.info(f"create_plan_control_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow_and_get_response(url, "POST", payload, ctx=ctx)
    logger.info(f"create_plan_control_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp

async def create_evidence_template_api(control_id: str,payload: Dict[str, Any], ctx: Optional[Context] = None) -> Union[Dict[str, Any], str]:
    """Create an evidence template"""
    url = constants.URL_PLAN_CONTROLS + f"/{control_id}/evidences"
    logger.info(f"create_evidence_template_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow_and_get_response(url, "POST", payload, ctx=ctx)
    logger.info(f"create_evidence_template_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp



async def link_control_api(
    asset_leaf_control_id: str,
    target_control_id: str,
    ctx: Optional[Context] = None
) -> Union[Dict[str, Any], str]:
    """Link an L1 leaf control to an L2 target control"""
    url = constants.URL_LINK_CONTROL
    payload = [
        {
            "sourcePlan": {"controlId": str(asset_leaf_control_id).strip()},
            "targetPlan": {"controlId": str(target_control_id).strip()},
            "userGenerated": True,
            "propagate": "evidence",
            "propagateToSource": "none",
            "nonReportable": True,
        }
    ]
    logger.info(f"link_control_api: POST {url}\nPayload:\n{json.dumps(payload, indent=2)}")
    resp = await utils.make_API_call_to_CCow_and_get_response(url, "POST", payload, ctx=ctx)
    logger.info(f"link_control_api response:\n{json.dumps(resp, indent=2) if isinstance(resp, (dict, list)) else resp}")
    return resp


async def fetch_all_assessments_api(
    name_contains: Optional[str] = None,
    category_id: Optional[str] = None,
    category_name_contains: Optional[str] = None,
    page_size: int = 1000,
    ctx: Optional[Context] = None
) -> Union[Dict[str, Any], str]:
    """Fetch assessments"""
    query = f"?fields=basic&page=1&page_size={page_size}"
    if name_contains:
        query += f"&name_contains={name_contains}"
    if category_id:
        query += f"&category_id={category_id}"
    if category_name_contains:
        query += f"&category_name_contains={category_name_contains}"
    url = f"{constants.URL_PLANS}{query}"
    logger.info(f"fetch_all_assessments_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    return resp


async def fetch_control_links_api(
    source_plan_id: Optional[str] = None,
    source_plan_control_id: Optional[str] = None,
    target_plan_id: Optional[str] = None,
    target_plan_control_id: Optional[str] = None,
    ctx: Optional[Context] = None
) -> Union[Dict[str, Any], str]:
    """Fetch control links"""
    params = []
    if source_plan_id:
        params.append(f"source_plan_id={str(source_plan_id).strip()}")
    if source_plan_control_id:
        params.append(f"source_plan_control_id={str(source_plan_control_id).strip()}")
    if target_plan_id:
        params.append(f"target_plan_id={str(target_plan_id).strip()}")
    if target_plan_control_id:
        params.append(f"target_plan_control_id={str(target_plan_control_id).strip()}")
    query_str = f"?{'&'.join(params)}" if params else ""
    url = f"{constants.URL_LINK_PLAN_CONTROLS}{query_str}"
    logger.info(f"fetch_control_links_api: GET {url}")
    resp = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
    return resp