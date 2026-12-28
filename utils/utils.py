import json
import os
from typing import Any
import httpx
import traceback
from utils.debug import logger
from constants.constants import headers, host, CCOW_API_TIMEOUT
import constants.error_constants as error_constants
from fastmcp import Context
from mcpconfig.config import get_cc_headers

# from mcpconfig import get_access_token
from mcp.server.auth.middleware.auth_context import get_access_token
from mcptypes.error_type import ErrorVO,ErrorResponseVO,ErrorWorkflowVO, StructuredError
import re


async def make_API_call_to_CCow_and_get_response(uriSuffix: str,method: str,request_body: dict | list | str = None, type: str = "json",return_raw: bool = False, ctx: Context | None = None):
    logger.info(f"uriSuffix: {uriSuffix}, Method: {method}, Type: {type}")
    async with httpx.AsyncClient() as client:
        try:
            requestHeader = get_cc_headers(ctx)

            if type == "yaml":
                requestHeader["Content-Type"] = "application/x-yaml"
            else:
                requestHeader["Content-Type"] = "application/json"

            method = method.upper()
            request_args = {"url": host + uriSuffix, "headers": requestHeader,"timeout": CCOW_API_TIMEOUT}

            if method in ["GET", "DELETE"]:
                if isinstance(request_body, dict):
                    request_args["params"] = request_body
            else:
                if type == "yaml":
                    request_args["data"] = request_body
                else:
                    request_args["json"] = request_body

            response = await client.request(method, **request_args)
            if return_raw:
                if response.status_code == 502:
                    return error_constants.ERROR_BAD_GATEWAY
                return response
            if response.status_code == 502:
                return error_constants.ERROR_BAD_GATEWAY
            if response.status_code < 200 or response.status_code > 299:
                try:
                    error = response.json()
                except ValueError:
                    error = {}
                logger.error("make_API_call_to_CCow_and_get_response unexpected error: {}\n".format(error))
                if not isinstance(error, dict):
                    error = {}
                if "Message" in error and "Description" in error:
                    error_response = ErrorResponseVO(Message=error["Message"], Description=error["Description"])
                elif "ErrorMessage" in error:
                    error_response = ErrorVO(error=error["ErrorMessage"])
                elif "Message" in error and "ErrorDetails" in error:
                    error_response = ErrorWorkflowVO(Message=error["Message"], ErrorDetails=error["ErrorDetails"])
                else:
                    error_response = ErrorVO(error=f"Unexpected response status: {response.status_code}")
                return {**error_response.model_dump(), "statusCode": response.status_code}
            if response.content:
                return response.json()
            else:
                return {}
        except httpx.TimeoutException:
            logger.error(f"make_API_call_to_CCow_and_get_response error: Request timed out after {int(CCOW_API_TIMEOUT) if CCOW_API_TIMEOUT.is_integer() else CCOW_API_TIMEOUT} seconds for uriSuffix: {uriSuffix}")
            return "Facing error : Request timed out."
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("make_API_call_to_CCow_and_get_response error: {}\n".format(e))
            return "Facing error  :  "+str(e)


# Error responses are not always JSON objects (plain text, lists). Reading them safely keeps the
# real status code, where calling response.json() directly raised and was reported as "could not be reached".
def error_body(response) -> dict:
    """The JSON error body of a failed response, or {} when it is not a JSON object."""
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def make_API_call_to_CCow_v2(request_body: dict | str,uriSuffix: str, type: str = "json", ctx: Context | None = None) -> dict[str, Any] | str  :
    logger.info(f"uriSuffix: {uriSuffix}")
    async with httpx.AsyncClient() as client:
        try:
            requestHeader = get_cc_headers(ctx)
            response = None
            if type=="yaml":
                requestHeader["Content-Type"] = "application/x-yaml"
                response = await client.post(host+uriSuffix,data=request_body, headers=requestHeader, timeout=CCOW_API_TIMEOUT)
            else:
                response = await client.post(host+uriSuffix,json=request_body, headers=requestHeader, timeout=CCOW_API_TIMEOUT)
            if response.status_code == 502:
                return error_constants.ERROR_BAD_GATEWAY
            if response.status_code < 200 or response.status_code > 299:
                error = error_body(response)
                logger.error("make_API_call_to_CCow_v2 unexpected status code: {} error: {}\n".format(response.status_code, error))
                # Without a description, fall back to the status (not "Unknown error") so error_message can explain it.
                return {
                    "statusCode": response.status_code,
                    "error": error.get("Description")
                            or error.get("description")
                            or f"Unexpected response status: {response.status_code}",
                }
            return response.json()
        except httpx.TimeoutException:
            logger.error(f"make_API_call_to_CCow_v2 error: Request timed out after {int(CCOW_API_TIMEOUT) if CCOW_API_TIMEOUT.is_integer() else CCOW_API_TIMEOUT} seconds for uriSuffix: {uriSuffix}")
            return "Facing error : Request timed out."
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("make_API_call_to_CCow_v2 error: {}\n".format(e))
            return "Facing error  :  "+str(e)

async def make_API_call_to_CCow(request_body: dict | str,uriSuffix: str, type: str = "json", ctx: Context | None = None) -> dict[str, Any] | str  :
    logger.info(f"uriSuffix: {uriSuffix}")
    async with httpx.AsyncClient() as client:
        try:
            requestHeader = get_cc_headers(ctx)

            response = None
            if type=="yaml":
                requestHeader["Content-Type"] = "application/x-yaml"
                response = await client.post(host+uriSuffix,data=request_body, headers=requestHeader, timeout=CCOW_API_TIMEOUT)
            else:
            # response = await client.post("http://localhost:14600/v1/llm/"+uriSuffix,json=request_body, headers={"Authorization": "db4f39f2-45b1-445c-9b05-5cd4d5f04990"}, timeout=300.0)
                response = await client.post(host+uriSuffix,json=request_body, headers=requestHeader, timeout=CCOW_API_TIMEOUT)
            if response.status_code == 502:
                return error_constants.ERROR_BAD_GATEWAY
            if response.status_code < 200 or response.status_code > 299:
                error = error_body(response)
                logger.error("make_API_call_to_CCow unexpected status code: {} error: {}\n".format(response.status_code, error))
                description = str(error.get("Description") or error.get("description") or "")
                # dashboard.py checks for NO_DATA_FOUND, so this case keeps its old result.
                if "No recent run for ccf plans" in description:
                    return ErrorVO(error="NO_DATA_FOUND").model_dump()
                # Pass on the server's description when there is one, and the status code so error_message can explain it.
                return {**ErrorVO(error=description or f"Unexpected response status: {response.status_code}").model_dump(),
                        "statusCode": response.status_code}
            return response.json()
        except httpx.TimeoutException:
            logger.error(f"make_API_call_to_CCow error: Request timed out after {int(CCOW_API_TIMEOUT) if CCOW_API_TIMEOUT.is_integer() else CCOW_API_TIMEOUT} seconds for uriSuffix: {uriSuffix}")
            return "Facing error : Request timed out."
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("make_API_call_to_CCow error: {}\n".format(e))
            return "Facing error  :  "+str(e)

async def make_GET_API_call_to_CCow(uriSuffix: str,ctx: Context | None = None, query_params: dict | None = None) -> dict[str, Any] | str  :
    logger.info(f"uriSuffix: {uriSuffix}")
    async with httpx.AsyncClient() as client:
        try:
            requestHeader = get_cc_headers(ctx)
            # response = await client.post("http://localhost:14600/v1/llm/"+uriSuffix,json=request_body, headers={"Authorization": "db4f39f2-45b1-445c-9b05-5cd4d5f04990"}, timeout=300.0)
            response = await client.get(host+uriSuffix, headers=requestHeader, timeout=CCOW_API_TIMEOUT, params=query_params)
            if response.status_code == 502:
                return error_constants.ERROR_BAD_GATEWAY
            if response.status_code < 200 or response.status_code > 299:
                # Keep "error" (callers check for it) and the status, and pass on the server's own message so
                # error_message can show it instead of only the status code.
                body = error_body(response)
                logger.error("make_GET_API_call_to_CCow unexpected status: %s %s", response.status_code, body)
                return {
                    "error": body.get("Description") or body.get("description") or body.get("ErrorMessage")
                             or f"Unexpected response status: {response.status_code}",
                    "statusCode": response.status_code,
                    **{key: body[key] for key in ("Message", "Description") if key in body},
                }
            return response.json()
        except httpx.TimeoutException:
            logger.error(f"make_GET_API_call_to_CCow error: Request timed out after {int(CCOW_API_TIMEOUT) if CCOW_API_TIMEOUT.is_integer() else CCOW_API_TIMEOUT} seconds for uriSuffix: {uriSuffix}")
            return "Facing error : Request timed out."
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("make_GET_API_call_to_CCow error: {}\n".format(e))
            return "Facing error  :  "+str(e)

async def make_GET_API_call_to_CCow_With_Payload(uriSuffix: str, payload: dict | None = None, ctx: Context | None = None) -> dict[str, Any] | str  :
    logger.info(f"uriSuffix: {uriSuffix}")
    async with httpx.AsyncClient() as client:
        try:
            requestHeader = get_cc_headers(ctx)
            response = await client.request("GET", host+uriSuffix, content=json.dumps(payload).encode("utf-8"), headers=requestHeader, timeout=CCOW_API_TIMEOUT)
            if response.status_code == 502:
                return error_constants.ERROR_BAD_GATEWAY
            if response.status_code < 200 or response.status_code > 299:
                logger.error("make_GET_API_call_to_CCow unexpected status code: error: {}\n".format(response.json()))
                return ErrorVO(error=f"Unexpected response status: {response.status_code}").model_dump()
            return response.json()
        except httpx.TimeoutException:
            logger.error(f"make_GET_API_call_to_CCow error: Request timed out after {int(CCOW_API_TIMEOUT) if CCOW_API_TIMEOUT.is_integer() else CCOW_API_TIMEOUT} seconds for uriSuffix: {uriSuffix}")
            return "Facing error : Request timed out."
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("make_GET_API_call_to_CCow error: {}\n".format(e))
            return "Facing error  :  "+str(e)
        
def formatChecks (data: dict) -> dict:
    if data is not None and 'items' in data:
        for index, item in enumerate(data["items"]):
            newItem={}
            copyValue(item,newItem,"name")
            copyValue(item,newItem,"description")
            copyValue(item,newItem,"rule")
            copyValue(item,newItem,"activationStatus")
            copyValue(item,newItem,"priority")
            copyValue(item,newItem,"complianceStatus")
            copyValue(item,newItem,"compliancePCT")
            data["items"][index]=newItem
    return data

def formatResources (data: dict, includeChecks: bool) -> dict:
    if data is not None and 'items' in data:
        for index, item in enumerate(data["items"]):
            newItem={}
            copyValue(item,newItem,"name")
            copyValue(item,newItem,"resourceType")
            copyValue(item,newItem,"complianceStatus")
            if includeChecks:
                copyValue(item,newItem,"checks")
            elif 'checks' in item:
                newItem["checksCount"]=len(item["checks"])
            if 'checks' in newItem:
                for ci, cItem in enumerate(newItem["checks"]):
                    newCheckItem={}
                    copyValue(cItem,newCheckItem,"name")
                    copyValue(cItem,newCheckItem,"description")
                    copyValue(cItem,newCheckItem,"resourceComplianceStatus","complianceStatus")
                    copyValue(cItem,newCheckItem,"controlName")
                    copyValue(cItem,newCheckItem,"rule")
                    copyValue(cItem,newCheckItem,"activationStatus")
                    copyValue(cItem,newCheckItem,"priority")
                    newItem["checks"][ci]=newCheckItem
                
            data["items"][index]=newItem
    return data

def trimWorkflowDetails (item: dict, includeSpec: bool=False):
    deleteKey(item,"domainId")
    deleteKey(item,"orgId")
    deleteKey(item,"groupId")
    if not includeSpec:
        deleteKey(item,"spec")
    if "status" in item:
        deleteKey(item["status"],"filePathHash")

def copyValue(src: dict, dest: dict, srcKey: str, destKey: str=""):
    if src is None:
        src= {}
    if dest is None:
        dest= {}
    if destKey=="":
        destKey=srcKey
    if srcKey in src:
        dest[destKey]=src[srcKey]
    return dest

def deleteKey(src: dict,key: str):
    if src is None or str=="":
        logger.debug("delete is empty")
        return
    if key in src:
        del src[key]

def isFileHash(s: str) -> bool:
    return bool(re.fullmatch(r"[a-fA-F0-9]{40}", s.strip()))


def handle_error_response(resp, tool_name: str) -> dict | None:
    """
    Standardizes API error handling.

    Returns:
        None → if response is valid
        dict → standardized error response
    """

    logger.debug(f"{tool_name} response: {resp}")

    # Errors are returned as a readable sentence instead of the raw response, since tools pass this dict straight to the
    # user. Which responses count as errors is unchanged.
    if resp is None:
        return {"success": False, "error": "ComplianceCow returned an empty response."}

    if isinstance(resp, str):
        logger.error(f"{tool_name} resp: {resp}")
        return {"success": False, "error": failure_sentence(resp)}

    if isinstance(resp, dict) and (resp.get("error") or resp.get("Message")):
        logger.error(f"{tool_name} resp: {resp}")
        return {"success": False, "error": failure_sentence(resp)}

    return None

def build_structured_error(resp, tool_name: str) -> StructuredError | None:
    handled = handle_error_response(resp, tool_name)
    if not handled:
        return None

    # The platform's structured error (Message with Description or ErrorDetails) is kept as it is, including when it is
    # nested under "error". Anything else becomes an ErrorVO with the readable sentence from handle_error_response.
    payload = resp.get("error") if isinstance(resp, dict) and isinstance(resp.get("error"), dict) else resp
    if isinstance(payload, dict) and payload.get("Message"):
        if payload.get("Description"):
            return ErrorResponseVO(Message=payload["Message"], Description=payload["Description"])
        if "ErrorDetails" in payload:
            return ErrorWorkflowVO(Message=payload["Message"], ErrorDetails=payload.get("ErrorDetails"))

    return ErrorVO(error=handled["error"])



# Shared helpers that turn a failed ComplianceCow call into a readable message, so tools no longer return raw API
# output, exception text or "Facing internal error".

# Error texts that say nothing useful on their own; error_reason skips them and explains the status code instead.
GENERIC_ERROR_PREFIXES = ("unexpected response status", "http ", "unknown error", "facing internal error")


def error_reason(cause) -> str:
    """Why a ComplianceCow call failed, in plain words, from a failed API response or an exception."""
    if hasattr(cause, "model_dump"):
        cause = cause.model_dump()
    error_vo = getattr(cause, "error_vo", None)
    # Exceptions: use the readable description of a CCowExceptionVO (raised by wsutils); never show other exception text.
    if isinstance(cause, Exception):
        description = getattr(error_vo, "description", None) or getattr(error_vo, "message", None)
        return str(description).rstrip(".") if description else "an unexpected error occurred. Retry, and if it keeps failing check the server logs"
    if cause == error_constants.ERROR_BAD_GATEWAY:
        return "ComplianceCow is temporarily unavailable. Retry after some time"
    # Strings: the API helpers return "Facing error : ..." for timeouts and connection failures.
    if isinstance(cause, str):
        if "timed out" in cause:
            return "the request to ComplianceCow timed out. Retry after some time"
        if not cause.strip() or cause.startswith("Facing error"):
            return "ComplianceCow could not be reached"
        return cause.rstrip(".")
    # Dicts: prefer the server's own message; otherwise explain the status code, found in the dict or in its error text.
    if isinstance(cause, dict):
        for key in ("Description", "description", "ErrorMessage", "error", "Error", "Message", "message"):
            value = cause.get(key)
            if isinstance(value, dict):
                return error_reason(value)
            if isinstance(value, str) and value.strip() and not value.lower().startswith(GENERIC_ERROR_PREFIXES):
                return value.strip().rstrip(".")
        status = cause.get("statusCode") or cause.get("StatusCode") or cause.get("status_code")
        if not status:
            found = re.search(r"(?:status:?|HTTP)\s*(\d{3})", str(cause.get("error") or ""))
            status = int(found.group(1)) if found else None
        if status in (401, 403):
            return "access was denied. Check the ComplianceCow credentials and permissions"
        if status == 404:
            return "the requested resource was not found"
        if status:
            return f"ComplianceCow returned status {status}"
    return "ComplianceCow returned an unexpected response"


def error_message(action: str, cause=None) -> str:
    """A readable error message: what could not be done and why. cause is a failed API response, an exception, or None."""
    return f"Could not {action}: {error_reason(cause)}."


def failure_sentence(cause) -> str:
    """The reason a ComplianceCow call failed as a sentence, for callers that do not name the action."""
    reason = error_reason(cause)
    return f"{reason[:1].upper()}{reason[1:]}."


def tool_annotations(title: str, read_only: bool) -> dict:
    return {
        "title": title,
        "readOnlyHint": read_only,
        "destructiveHint": not read_only,
    }

def require_fields(data: dict, fields: list[str]) -> dict | None:
    """
    Validate required string fields.

    Returns:
        None → if valid
        dict → error response if missing
    """

    for field in fields:
        value = data.get(field)

        if value is None or (isinstance(value, str) and not value.strip()):
            return {
                "success": False,
                "error": f"{field} is required"
            }

    return None
    

def get_bool_env(name: str, default: bool = False) -> bool:
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in ("true", "1", "yes", "y", "on")

# ---------------------------------------------------------------------------
# ComplianceCow UI links: ONE place builds every platform URL, and every tool
# returns it under the SAME two keys, so the model never has to guess a key name
# or format a link itself:
#   uiUrl  - the raw URL (empty string when it cannot be built)
#   uiLink - the same URL as a ready-made markdown link, "[name](url)" (empty
#            string when there is no URL). The model must copy it verbatim.
# ---------------------------------------------------------------------------
UI_URL_KEY = "uiUrl"
UI_LINK_KEY = "uiLink"


def get_ui_base_host() -> str:
    """The platform's UI base URL (no trailing slash, no "/api").

    Replaces the old inline `host.rstrip("/api")`, which is a bug: rstrip takes a CHARACTER SET, so it
    also ate trailing 'a', 'p' or 'i' letters of the host name. `removesuffix` removes the suffix only."""
    return str(host or "").rstrip("/").removesuffix("/api").rstrip("/")


def get_ui_url(ui_path: str) -> str:
    """Absolute UI URL for a path, or "" when the host is unknown.

    It used to fall back to a relative "/ui/..." path, which is not a clickable link for the user, so a
    missing host now yields "" and callers (and `ui_fields`) treat the link as unavailable."""
    base_host = get_ui_base_host()
    if not base_host:
        return ""
    return f"{base_host}/{str(ui_path).lstrip('/')}"


def markdown_link(label: str, url: str) -> str:
    """A markdown hyperlink "[label](url)", or "" when there is no url. Brackets in the label are escaped
    so a resource name can never break the link."""
    if not url:
        return ""
    safe_label = str(label or url).replace("[", "\\[").replace("]", "\\]")
    return f"[{safe_label}]({url})"


def ui_fields(label: str, url: str) -> dict:
    """The standard pair of link fields every tool returns for a platform resource: `uiUrl` and `uiLink`.
    Merge it into a result with `{**result, **utils.ui_fields(name, url)}`."""
    return {UI_URL_KEY: url or "", UI_LINK_KEY: markdown_link(label, url)}


def get_assessment_details_ui_url(assessment_id: str) -> str:
    return get_ui_url(f"ui/assessment-controls/{assessment_id}") if assessment_id else ""


def get_assessment_run_details_ui_url(assessment_run_id: str) -> str:
    return get_ui_url(f"ui/plan-run-details/{assessment_run_id}") if assessment_run_id else ""


def get_workflow_config_ui_url(workflow_id: str) -> str:
    return get_ui_url(f"ui/workflow-config/{workflow_id}") if workflow_id else ""


def get_action_spec_ui_url(spec_id: str) -> str:
    return get_ui_url(f"ui/actions-workflow?type=spec&id={spec_id}") if spec_id else ""


def get_application_ui_url(application_id: str) -> str:
    """Application page in the applications catalog (also where credentials are entered)."""
    return get_ui_url(f"ui/applications-catalog?applicationId={application_id}") if application_id else ""


def get_rule_ui_url(rule_name: str, catalog: str | None = None) -> str:
    """Rule page. `catalog` is the rule's own `catalog` field ("globalcatalog" / "localcatalog"):
      - EXISTING rule -> pass the catalog the rule was fetched from, so the link opens the right copy.
      - NEW rule (just created here) -> leave it empty: a rule made in this environment lives in "localcatalog".
    """
    if not rule_name:
        return ""
    from urllib.parse import quote
    catalog_value = str(catalog or "").strip().lower()
    if catalog_value not in ("globalcatalog", "localcatalog"):
        catalog_value = "localcatalog"
    return get_ui_url(f"ui/create-pc-rule?name={quote(str(rule_name), safe='')}&catalog={catalog_value}")


def get_rules_dashboard_ui_url() -> str:
    return get_ui_url("ui/rules-workflow")


def get_chat_ui_url(session_id: str, session_type: str | None = None) -> str:
    return get_ui_url(f"ui/genai-orchestrator-assistant?chat_id={session_id}&chat_type={session_type or 'orchestrator'}")
