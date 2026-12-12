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
                error = response.json()
                logger.error("make_API_call_to_CCow_v2 unexpected status code: error: {}\n".format(error))
                return {
                    "statusCode": response.status_code,
                    "error": error.get("Description")
                            or error.get("description")
                            or "Unknown error",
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
                error = response.json()
                logger.error("make_API_call_to_CCow unexpected status code: error: {}\n".format(error))
                if (("Description" in error and "No recent run for ccf plans" in error["Description"])
                    or ( "description" in error  and "No recent run for ccf plans" in error["description"])):
                    return ErrorVO(error="NO_DATA_FOUND").model_dump()
                return ErrorVO(error=f"Unexpected response status: {response.status_code}").model_dump()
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
                logger.error("make_GET_API_call_to_CCow unexpected status: %s", response.status_code)
                return {
                    "error": f"Unexpected response status: {response.status_code}",
                    "statusCode": response.status_code,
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

    if resp is None:
        msg = "Empty response"
        return {"success": False, "error": msg}

    if isinstance(resp, str):
        logger.error(f"{tool_name} resp: {resp}")
        return {"success": False, "error": resp}

    if isinstance(resp, dict):

        if resp.get("error"):
            return {"success": False, "error": resp.get("error")}

        if resp.get("Message"):
            return {"success": False, "error": resp}

    return None

def build_structured_error(resp, tool_name: str) -> StructuredError | None:
    handled = handle_error_response(resp, tool_name)
    if not handled:
        return None

    payload = handled.get("error")

    if isinstance(payload, dict):
        if "Message" in payload and "Description" in payload:
            return ErrorResponseVO(
                Message=payload.get("Message", ""),
                Description=payload.get("Description", ""),
            )

        if "Message" in payload and "ErrorDetails" in payload:
            return ErrorWorkflowVO(
                Message=payload.get("Message", ""),
                ErrorDetails=payload.get("ErrorDetails"),
            )

        if "error" in payload:
            return ErrorVO(error=payload.get("error", ""))

        return ErrorVO(error=str(payload))

    return ErrorVO(error=str(payload))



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

def get_ui_url(ui_path: str) -> str:
    base_host = host

    base_host = base_host.rstrip("/").removesuffix("/api")
    ui_path = ui_path.lstrip("/")

    return f"{base_host}/{ui_path}" if base_host else f"/{ui_path}"


def get_assessment_details_ui_url(assessment_id: str) -> str:
    return get_ui_url(f"ui/assessment-controls/{assessment_id}")

def get_assessment_run_details_ui_url(assessment_run_id: str) -> str:
    return get_ui_url(f"ui/plan-run-details/{assessment_run_id}")

def get_workflow_config_ui_url(workflow_id: str) -> str:
    return get_ui_url(f"ui/workflow-config/{workflow_id}")


def get_action_spec_ui_url(spec_id: str) -> str:
    return get_ui_url(f"ui/actions-workflow?type=spec&id={spec_id}")
