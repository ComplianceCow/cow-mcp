from __future__ import annotations

import asyncio
import base64
import json
import mimetypes
import os
import traceback
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, Optional, get_type_hints
from urllib.parse import urlparse

import mcptypes.rule_type as vo
from constants import constants
from mcpconfig.config import mcp
from mcptypes.rule_type import TaskVO
from utils import assistant as assistant_utils, rule, wsutils
from utils.debug import logger
from fastmcp import Context
from utils import utils
import re

from mcptypes import assets_tools_type as assets_vo
import constants.error_constants as error_constants
import json
from mcptypes.rule_type import CVEEntryVO

from mcptypes import assessment_config_tool_types as assessment_vo
from pydantic import BaseModel, Field


class EvidenceLinkRef(BaseModel):
    control: str = Field(
        ...,
        description=(
            "Control displayable exactly as shown in the assessment, passed as a string "
            "(e.g. '2.1', '1.10'). Never pass a number: 1.10 would become 1.1."
        ),
    )
    evidence: str = Field(..., description="Evidence (check) name, e.g. 'GitlabMergeRequestList'.")
    column: str = Field(..., description="Column in that evidence used for the link, e.g. 'MergeRequestID'.")


class EvidenceRecordLink(BaseModel):
    source: EvidenceLinkRef
    target: EvidenceLinkRef
    sequence: int | None = Field(None, description="Link order. Omit to number links 1, 2, 3... in list order.")
    tag: str = Field("linked_records", description="Link tag.")
    execution_point: str = Field("postprocess", description="When the link is applied.")


_EVIDENCE_LINK_PLAIN_VALUE = re.compile(r"^[A-Za-z0-9_.\-]+$")


def _evidence_link_scalar(value: Any) -> str:
    """Write simple values unquoted (as the platform expects), anything else double-quoted
    so special characters cannot break the YAML."""
    text = str(value)
    return text if _EVIDENCE_LINK_PLAIN_VALUE.match(text) else json.dumps(text)


def build_evidence_link_yaml(links: list[EvidenceRecordLink], name: str, description: str) -> str:
    """Build the evidenceRecordLink YAML body for update-evidence-link-config."""
    lines = [
        "apiVersion: action.compliancecow.live/v1alpha1",
        "kind: evidenceRecordLink",
        "metadata:",
        f"  name: {_evidence_link_scalar(name)}",
        f"  description: {_evidence_link_scalar(description)}",
        "spec:",
        "  evidenceLinkInfo:",
    ]
    for index, link in enumerate(links, start=1):
        lines += [
            f"  - tag: {_evidence_link_scalar(link.tag)}",
            f"    sequence: {link.sequence if link.sequence is not None else index}",
            f"    executionPoint: {_evidence_link_scalar(link.execution_point)}",
            "    linkInfo:",
        ]
        for side, ref in (("source", link.source), ("target", link.target)):
            lines += [
                f"      {side}:",
                f"        control: {_evidence_link_scalar(ref.control)}",
                f"        evidence: {_evidence_link_scalar(ref.evidence)}",
                f"        column: {_evidence_link_scalar(ref.column)}",
            ]
    return "\n".join(lines) + "\n"

# Phase 1: Lightweight task summary resource

if constants.ENABLE_CCOW_API_TOOLS:
    if constants.ENABLE_CONTEXTUAL_VECTOR_SEARCH:
        @mcp.tool()
        def fetch_tasks_suggestions(user_requirement: str, summary_string: str, ctx: Context | None = None) -> dict[str, Any]:
            
            """
            Resource for intelligent task suggestion based on user requirements.

            PURPOSE:
            - Analyze the user's requirement and generate a concise **summary string** that
            captures the intent in natural language (not bullet points, not verbatim input).
            - Use the summary string to query task suggestions via the Suggestions API.
            - Match suggested tasks with the user’s intent to prevent redundant or duplicate task creation.
            - Provide resumption options if partially developed tasks exist.

            SUMMARY STRING CREATION:
            - Always derive a clear, single-paragraph summary string from the user's input.
            - Convert it into a structured summary string that clearly outlines each step/task that must be performed.
            - Each part of the summary string should represent an atomic action that could later be mapped to an individual task.
            - The summary must express the intended goal in natural language.
            - This summary string is what will be passed to `fetch_rules_and_tasks_suggestions`.
            - Example:
                Input: "Create a rule to update CC workflow user actions that remain 'in progress' for more than one day.
                The process should first check if any workflow user actions are pending, meaning their status is still 'in progress'.
                If such actions exist and were assigned more than one day ago, they should be marked as completed. Finally,
                send a notification to the user informing them that their action has been automatically marked as completed after waiting for a long time."
                Summary: "Check for workflow user actions with status 'in progress'.
                If they were assigned more than one day ago, mark them as completed and notify the user about the auto-completion."

            DECISION LOGIC:
            - If **matching tasks** are found in the suggestions:
                * Present them to the user for selection.
                * Include explanation of purpose, description, and relevance.
            - If **no matching tasks** are found:
                * FALLBACK: Call `get_tasks_summary()` to provide a broader list of tasks for discovery.
                * Clearly inform the user that no direct match was found and present fallback results.

            AUTOMATIC WORKFLOW HANDLING:
            - Detect if suggested tasks are only intermediate steps (splitting, extraction, validation, processing).
            - If intermediate: automatically recommend additional tasks that can complete the workflow.
            - Never leave the user with incomplete workflows.
            - Ensure the final task suggestions always lead to actionable, consumable deliverables.

            MANDATORY FUNCTIONALITY:
            - Generate summary string from raw requirement.
            - Fetch task suggestions using this summary.
            - Validate suggestions and ensure workflow completeness.
            - If suggestions fail → fallback to `get_tasks_summary()`.
            - Always explain reasoning when no suggestions are found and why fallback is triggered.
            
            NEXT STEPS AFTER MATCH:
            - Once matching task suggestions are presented to the user:
                * Wait for user selection.
                * Once matching tasks are found, show to user with explanation before fetching full details using `tasks://details/{task_name}`.
                * For each selected task, fetch complete task details using `tasks://details/{task_name}`.
                * Provide the full description, input/output parameters, templates, and usage guidance.
            - Apply the same **workflow completeness enforcement** as in `get_tasks_summary`:
                * If the selected task is only an intermediate step, automatically recommend additional tasks to complete the workflow.
                * Ensure that the final set of tasks always produces actionable, consumable deliverables.

            DEDUPLICATION HANDLING:
            - The `fetch_rules_and_tasks_suggestions` API may return the same task name multiple times
            with different descriptions and purpose.
            - In such cases:
                * Consolidate results under a single task entry.
                * Merge or summarize all unique descriptions and purpose into one combined explanation.
                * Ensure the final presentation avoids duplicates while still capturing all variations.
            - Always prioritize clarity: the user should see only one task name, with a rich combined description
            that reflects all possible contexts.

            """
            try:
                task_response = rule.fetch_rules_and_tasks_suggestions(query=summary_string, identifierType="tasks", ctx=ctx)
                if not task_response:
                    return {"error": "No task matches the given requirements. Describe the requirement differently or with more detail."}
                return task_response
            except Exception as e:
                logger.error(traceback.format_exc())
                return {"error": utils.error_message("search for matching tasks", e)}
        
        


    @mcp.tool()
    def create_support_ticket(subject: str, description: str, priority: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        PURPOSE:  
        - Create structured support tickets only after strict user review and explicit approval of all descriptions.  
        - Ticket creation MUST NOT occur without explicit user confirmation at every required step.  
        - Reduce user input errors and rework by ensuring clarity and completeness before ticket submission.

        MANDATORY CONDITIONS — NO STEP MAY BE SKIPPED OR BYPASSED:

        1. BEFORE TOOL ENTRY:  
        - The tool MUST generate a detailed, pre-filled plain-text description for the task or workflow.  
        - The user MUST review this description carefully.  
        - Ticket creation MUST be blocked until the user explicitly APPROVES this description.

        2. USER VERIFICATION:  
        - The user MUST be presented with the full pre-filled description.  
        - The user MUST either confirm its correctness or provide feedback for changes.  
        - The tool MUST update the description and priority per feedback and repeat this verification step as many times as needed.  
        - Skipping or auto-approving this step is strictly prohibited.

        3. FINAL APPROVAL & FORMATTING:  
        - After user approval of the plain text, the description MUST be converted into professional HTML format (bold headings, clear structure, spacing).  
        - The user MUST explicitly approve this final HTML-formatted description.  
        - The tool MUST block ticket creation until this final approval is given.  
        - Only the fully user-approved, HTML-formatted description MAY be used to create the support ticket.

        IMPORTANT:  
        **Under no circumstances shall the tool proceed to ticket creation without explicit user approval at all mandatory steps.**  
        The process must strictly enforce these approvals, preventing any premature or automatic ticket submissions.

        MANDATORY USER INPUTS:  
        - `subject` (str) — ticket title.  
        - `description` (str) — final user-approved, HTML-formatted description.  
        - `priority` (str) — ticket priority level.  
        **Valid values:** `"High"`, `"Medium"`, `"Low"` (case-sensitive).  
        The user MUST provide one of these values to proceed.

        RETURNS:  
        - A dictionary simulating the ticket creation response for integration or testing purposes.
        """

        try:
            request_body = {
                "subject": subject,
                "description": description,
                "priority": priority
            }

            response = rule.create_support_ticket_api(request_body, ctx)
            
            if not response:
                return {"error": "Could not create the support ticket: ComplianceCow returned no response. Retry after some time."}

            return response

        except Exception as e:
            logger.error(traceback.format_exc())
            return {"error": utils.error_message("create the support ticket", e)}
    
    @mcp.tool()
    def get_applications_for_tag( tag_name: str, additional_tags: dict[str, list[str]] | None = None, ctx: Context | None = None ) -> dict[str, Any]: 
        """
        Get available applications for a specific app tag.

        APPLICATION RETRIEVAL:
        - Fetches all existing applications configured for the specified app tag.
        - Returns a list of applications with ID, name, and app type.
        - Used during rule execution to present application choices to the user.
        - Optionally filters by additional tags (e.g., purpose, sourceSystem) for precise matching.

        Args:
            tag_name (str): The app tag name to get applications for. 
                            This parameter is mandatory and must not be empty.
            additional_tags (dict[str, list[str]]): Optional additional tags to filter applications.
                            Example: {"purpose": ["source-repo"]} to find apps with specific purpose.

        Returns:
            dict: A dictionary containing available applications for the specified tag.

        Raises:
            ValueError: If tag_name is not provided or is empty.
        """
        try:
            header = wsutils.create_header(ctx)

            params = {
                "app_type_tag": tag_name,
                "fields": "basic",
                "validated": True
            }

            applications = []

            applications_resp = wsutils.get(
                path=wsutils.build_api_url(endpoint=constants.URL_FETCH_CREDENTIAL), 
                params=params, 
                header=header
            )

            if rule.is_valid_array(applications_resp, "items"):
                for item in applications_resp["items"]:
                    app_type = item.get("appType", "")
                    if isinstance(app_type, str) and app_type.endswith("::"):
                        app_type = app_type[:-2]
                    
                    # Get othersTags for additional filtering
                    others_tags = item.get("othersTags", {})
                    
                    # If additional_tags provided, filter applications
                    if additional_tags:
                        match = True
                        for key, values in additional_tags.items():
                            app_tag_values = others_tags.get(key, [])
                            # Check if any of the required values match
                            if not any(v.lower() in [atv.lower() for atv in app_tag_values] for v in values):
                                match = False
                                break
                        
                        if not match:
                            continue  # Skip this application
                    
                    applications.append({
                        "id": item.get("id"),
                        "name": item.get("credentialName"),
                        "appType": app_type,
                        "othersTags": others_tags
                    })
                
                filter_msg = ""
                if additional_tags:
                    filter_msg = f" (filtered by {additional_tags})"
                
                if applications:
                    return {
                        "success": True, 
                        "tag_name": tag_name, 
                        "additional_tags": additional_tags,
                        "applications": applications, 
                        "count": len(applications), 
                        "message": f"Found {len(applications)} applications for tag '{tag_name}'{filter_msg}. User can select an existing application or create new credentials."
                    }
                else:
                    return {
                        "success": False,
                        "tag_name": tag_name,
                        "additional_tags": additional_tags,
                        "applications": [],
                        "count": 0,
                        "message": f"No applications found for tag '{tag_name}'{filter_msg}. User can create new credentials."
                    }
            else:
                return {
                    "success": False,
                    "tag_name": tag_name,
                    "additional_tags": additional_tags,
                    "applications": [],
                    "count": 0,
                    "message": f"No applications found for tag '{tag_name}'. User can create new credentials."
                }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False, 
                "tag_name": tag_name,
                "applications": [],
                "count": 0,
                "error": utils.error_message(f"fetch applications for tag '{tag_name}'", e),
            }

    @mcp.tool()
    async def attach_rule_to_control(rule_id: str, assessment_name: str, control_id: str,create_evidence: bool = True, evidence_name: str | None = None, ctx: Context | None = None ) -> dict[str, Any]:

        """
        Attach a rule to a specific control in an assessment.

        🚨 CRITICAL EXECUTION BLOCKERS — DO NOT SKIP 🚨
        Before **any** part of this tool can run, five preconditions MUST be met:

        1. Control Verification:
        - You MUST verify the control exists in the assessment by calling `verify_control_in_assessment()`.
        - Verification must confirm the control is present, valid, and a leaf control.
        - If verification fails → STOP immediately. Do not proceed.

        2. Rule ID Resolution:
        - If `rule_id` is a valid UUID → proceed.
        - If `rule_id` is an alphabetic string → treat it as the rule name and resolve it to a UUID **using `fetch_cc_rule_by_name()`**.
        - If resolution fails or `rule_id` is still not a UUID after this step → STOP immediately.
        - Execution is STRICTLY PROHIBITED with a plain name.

        3. Rule Publish Validation:
        - You MUST check if the rule is published in ComplianceCow before proceeding.
        - If the rule is not published → STOP immediately.  
        - Published status is a hard requirement for attachment.

        4. Evidence Creation Acknowledgment:
        - Before proceeding, you MUST request confirmation from the user about `create_evidence`.
        - Ask: "Do you want to auto-generate evidence from the rule output? (default: True)"
        - Only proceed after the user explicitly acknowledges their choice.

        5. Override Acknowledgment:
        - If the control already has a rule attached, you MUST request user confirmation before overriding.
        - Ask: "This control already has a rule attached. Do you want to override it? (yes/no)"
        - Only proceed if the user explicitly confirms.

        RULE ATTACHMENT WORKFLOW:
        1. Perform control verification using `verify_control_in_assessment()` (MANDATORY).
        2. Resolve rule_id using the CRITICAL EXECUTION BLOCKERS above (use `fetch_cc_rule_by_name()` when needed).
        3. Validate that the rule is published in ComplianceCow.
        4. Confirm evidence creation preference from the user (acknowledgment REQUIRED).
        5. Check for existing rule attachments and request override acknowledgment if needed.
        6. Attach rule to control.
        7. Optionally create evidence for the control.

        ATTACHMENT OPTIONS:
        - create_evidence: Whether to create evidence along with rule attachment. 
        Must be confirmed by the user before proceeding.

        VALIDATION REQUIREMENTS:
        - Control must be verified and confirmed as a leaf control.
        - Rule must be published.
        - Rule ID must be a valid UUID.
        - Assessment and control must exist.
        - User must acknowledge override before replacing an existing rule.

        Optional Evidence Template Creation:

        - evidence_name: Optional name of the evidence template.
        - If provided and the template doesn't exist for the rule, create it.
        - If the template already exists, reuse it without creating a duplicate.
        - If omitted, preserve the existing behavior.
        - Create the template only when create_evidence=True.
        - If template creation fails, return an error and stop execution.

        Args:
            rule_id: ID of the rule to attach (UUID). If an alphabetic string is provided, 
                    it MUST be resolved to a UUID using `fetch_cc_rule_by_name()` before the tool proceeds.
            assessment_name: Name of the assessment.
            control_id: ID of the control.
            create_evidence: Whether to create auto-generated evidence from the rule output (default: True).
                            ⚠️ MUST be confirmed by user acknowledgment before execution.

            evidence_name: Optional name of the evidence template to create. If provided, the tool will attempt to create the template if it doesn't already exist for the rule.

        Returns:
            Dict containing attachment status and details.
        """

        try:

            body = {
                "ruleId": rule_id,
                "createEvidence":create_evidence,
                "addAllAssessmentUserInputsWithValues": True,
                "AddAsAssessmentUserInput": True
            }
            
            response = rule.attach_rule_to_control_api(control_id,body, ctx)
            
            if response.get("success") or response.get("status") == "attached":
                result = {
                    "success": True,
                    "rule_id": rule_id,
                    "assessment_name": assessment_name,
                    "control_id": control_id,
                    "attachment_status": "attached",
                    "evidence_created": create_evidence,
                    "message": f"Rule '{rule_id}' successfully attached to control '{control_id}' in assessment '{assessment_name}'"
                }
                
                if create_evidence:
                    result["evidence_info"] = response.get("evidenceInfo", {})
                    result["message"] += " with evidence created."

                    if evidence_name:
                        evidence_template_payload = {
                            "planControlID": control_id,
                            "reCalculateCompliancePCT": True,
                            "templateType": "evidence",
                            "ownerType": "user",
                            "type": "assign",
                            "isUploadFlow": True,
                            "userSelectedComplianceWeight__": 5,
                            "removeGraphConfigYamlFile": True,
                            "name": evidence_name,
                            "description": evidence_name,
                            "userDefinedSynthesizerName": "rule_default_synthesizer_card",
                        }

                        target_resp = await assistant_utils.create_evidence_template_api(control_id, evidence_template_payload, ctx=ctx)
                        error = utils.handle_error_response(target_resp, "attach_rule_to_control:create_evidence_template")
                        if error:
                            logger.error("attach_rule_to_control create_evidence_template: {}\n".format(error))
                            return {
                                **result,
                                "success": False,
                                "evidence_template_created": False,
                                "error": f"Rule '{rule_id}' was attached to control '{control_id}', but evidence template '{evidence_name}' could not be created: {utils.error_reason(target_resp)}.",
                                "message": "The rule attachment was kept. Create the evidence template again before relying on it.",
                            }
                        result["evidence_template_created"] = True

                return result
            else:
                return {
                    "success": False,
                    "rule_id": rule_id,
                    "assessment_name": assessment_name,
                    "error": response.get("error") or f"Could not attach rule '{rule_id}' to control '{control_id}'.",
                }
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "rule_id": rule_id,
                "assessment_name": assessment_name,
                "error": utils.error_message(f"attach rule '{rule_id}' to control '{control_id}'", e),
            }

    @mcp.tool()
    def fetch_cc_rule_by_id(rule_id: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Fetch rule details by rule id from the **compliancecow**.

        Args:
            rule_id: Rule Id of the rule to retrieve
            
        Returns:
            dict containing complete rule structure and metadata
        """
        
        try:

            rule_response = rule.fetch_cc_rule_by_id(rule_id, ctx)
            logger.debug(f"fetch_cc_rule_by_id: rule_output: {rule_response}\n")

            if isinstance(rule_response, dict) and rule_response.get("error"):
                return {"success": False, "rule_id": rule_id, "error": rule_response["error"]}

            if not rule_response:
                return {
                    "success": False,
                    "rule_id": rule_id,
                    "error": f"Rule '{rule_id}' was not found in ComplianceCow: it does not exist or is not published.",
                    "next_actions": ["publish_rule", "cancel"]
                }

            # Existing rule: add uiUrl / uiLink (built from the rule's catalog field).
            return rule.with_rule_ui_link(rule_response, rule_id)
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"fetch rule '{rule_id}'", e),
                "rule_id": rule_id
            }

    @mcp.tool()
    def fetch_catalog_rule_by_name(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """Retrieve a catalog rule by its name.

        Use when the user asks to view or inspect a catalog rule by name,
        including rules not yet published to ComplianceCow.
        Returns the currently stored definition,

        Tool selection:
        - Prefer this tool for direct retrieval of a stored catalog definition.
        - Use fetch_cc_rule_by_name for the published rule in ComplianceCow.
        - Use fetch_rule within the rule creation/editing workflow when its
          normalized apiVersion and input/output mappings are needed.
        - Use get_rules_summary or fetch_rules_suggestions for catalog discovery
          when the rule name is unknown.

        Use check_rule_publish_status if publication status is needed.

        Args:
            rule_name: name of the catalog rule

        Returns:
            Dictionary with success, rule_name, and rule_structure on success,
            or success, rule_name, and error on failure.
        """
        if not rule_name or not rule_name.strip():
            return {
                "success": False,
                "rule_name": rule_name,
                "error": "rule_name is required and cannot be empty."
            }

        rule_name = rule_name.strip()
        try:
            headers = wsutils.create_header(ctx)
            response = wsutils.get(
                path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES),
                params={"name": rule_name},
                header=headers
            )
            if rule.is_valid_array(response, "items"):
                return {
                    "success": True,
                    "rule_name": rule_name,
                    "rule_structure": response["items"][0],
                    "message": f"Catalog rule '{rule_name}' retrieved successfully",
                    # Existing rule: link chosen by the rule's own `catalog` field (global / local).
                    **utils.ui_fields(rule_name, utils.get_rule_ui_url(rule_name, response["items"][0].get("catalog")))
                }

            return {
                "success": False,
                "rule_name": rule_name,
                "error": f"Catalog rule '{rule_name}' was not found. Check the exact rule name."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "rule_name": rule_name,
                "error": utils.error_message(f"fetch catalog rule '{rule_name}'", e)
            }

    @mcp.tool()
    def fetch_cc_rule_by_name(rule_name: str, ctx: Context | None = None) -> dict | list:
        """
        Fetch rule details by rule name from the **compliancecow**.

        Args:
            rule_name: Rule name of the rule to retrieve
            
        Returns:
            Dict containing complete rule structure and metadata
        """
        
        try:

            rule_response = rule.fetch_cc_rule_by_name(rule_name, ctx)
            logger.info(f"fetch_cc_rule_by_name: rule_output: {rule_response}\n")

            if isinstance(rule_response, dict) and rule_response.get("error"):
                return {"success": False, "rule_name": rule_name, "error": rule_response["error"]}

            if not rule_response:
                return {
                    "success": False,
                    "rule_name": rule_name,
                    "error": f"Rule '{rule_name}' was not found in ComplianceCow: it does not exist or is not published.",
                    "next_actions": ["publish_rule", "cancel"]
                }

            # Existing rule: add uiUrl / uiLink (built from the rule's catalog field).
            return rule.with_rule_ui_link(rule_response, rule_name)
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"fetch rule '{rule_name}'", e),
                "rule_name": rule_name
            }
    
    @mcp.tool()
    def publish_rule(rule_name: str, cc_rule_name: str = None, ctx: Context | None = None) -> dict[str, Any]:
        """
        Publish a rule to make it available for ComplianceCow system.

        CRITICAL WORKFLOW RULES:
        - **MANDATORY: Check rule status to ensure rule is fully developed before publishing**
        - MUST FOLLOW THESE STEPS EXACTLY
        - DO NOT ASSUME OR SKIP ANY STEPS
        - APPLICATIONS FIRST, THEN RULE
        - WAIT FOR USER AT EACH STEP
        - NO SHORTCUTS OR BYPASSING ALLOWED

        RULE PUBLISHING HANDLING:

        WHEN TO USE:
        - After successful rule creation
        - User wants to make rule available for others
        - Rule has been tested and validated

        WORKFLOW (step-by-step with user confirmation):

        1. Fetch applications and check status
        - Call fetch_applications() to get available applications
        - Extract appTypes from ALL tasks in rule spec.tasks[].appTags.appType - MUST TAKE ALL THE TASKS APPTYPE AND REMOVE DUPLICATES - CRITICAL: DO NOT SKIP ANY TASK APPTYPES
        - Match ALL task appTypes with applications app_type to get application_class_name
        - Call check_applications_publish_status() for ALL matched applications

        2. Present consolidated applications with meaningful format
        Applications for your rule:
        [1] App Name | Type: xyz | Status: Published | Action: Republish
        [2] App Name | Type: abc | Status: Not Published | Action: Publish
        
        Select applications to publish: ___
        - MANDATORY: WAIT for user selection before proceeding to next step
        - DO NOT CONTINUE without explicit user input
        - BLOCK execution until user provides selection
        - STOP HERE: Cannot proceed to step 3 without user response
        - HALT WORKFLOW: Wait for user to select application numbers
        - NEVER SKIP THIS STEP: User must select applications first
        - ALWAYS ASK FOR SELECTION EVEN IF ALL APPLICATIONS ARE PUBLISHED

        3. Publish selected applications (BLOCKED until step 2 complete)
        - ENTRY REQUIREMENT: User selection from step 2 must be provided
        - PREREQUISITE CHECK: Verify user provided application numbers
        - CANNOT EXECUTE: Without completing step 2 user selection
        - Get user selection numbers
        - Call publish_application() for selected applications only
        - Inform user whether successfully published or not
        - CHECKPOINT: All applications must be published before rule steps

        4. Check rule publication status (APPLICATIONS MUST BE COMPLETE FIRST)
        - GATE KEEPER: Cannot proceed without application publishing completion
        - MANDATORY PREREQUISITE: All application steps finished
        - BLOCKED ACCESS: No rule operations until applications handled
        - Call check_rule_publish_status()
        - Check response valid field:
            - True = Already published
            - False = Not published

        5. Handle rule publishing based on status
        If valid=False (not published):
        - Show: "Rule is not published. Do you want to publish it? (yes/no)"
        - If yes: Proceed with publishing using current name
        
        If valid=True (already published):
        - Show: "Rule is already published. Choose option:"
            - [1] Republish with same name
            - [2] Publish with another name
        - Get user choice

        6. Handle alternative name logic
        If "another name" chosen:
            1. Ask: "Enter new rule name: ___"
            2. Call check_rule_publish_status(new_name)
            3. If name exists: "Name already exists. Choose option:"
                - [1] Use same name (republish)
                - [2] Enter another name
            4. If name available: Proceed with new name
            5. Keep checking until user chooses available name or decides to republish existing

        7. Final publication
        - Call publish_rule() with confirmed name
        - Inform user: "Published successfully" or "Publication failed"

        8. Rule Association:
            - Publishes the rule to make it available for control attachment
            - Ask user: "Do you want to attach this rule to a ComplianceCow control? (yes/no)"
            - If yes: Proceed to associate the rule with control and request assessment name and control alias from the user
            - If no: End workflow

        EXECUTION CONTROL MECHANISMS:
        - STEP GATE: Each step requires completion before next
        - USER GATE: Each step requires user input/confirmation
        - EXECUTION BLOCKER: No tool calls without user response
        - WORKFLOW ENFORCER: Steps cannot be skipped or assumed
        - SEQUENTIAL LOCK: Must complete in exact order

        Args:
            rule_name: Name of the rule to publish
            cc_rule_name: Optional alternative name for publishing
            
        Returns:
            Dict with publication status and details
        """
        try:
            logger.info("publish_rule :::: \n")
            headers = wsutils.create_header(ctx)
            
            # Prepare request data
            request_data = {
                "ruleName": rule_name
            }
            
            # Add ccRuleName only if provided
            if cc_rule_name:
                request_data["ccRuleName"] = cc_rule_name
            
            publish_resp = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_PUBLISH_RULE),
                data=json.dumps(request_data),
                header=headers
            )

            # Shared helpers (the old inline `host.rstrip("/api")` stripped characters, not the suffix).
            # Link straight to the published rule; the Rules Dashboard stays available as a secondary link.
            ui_url = utils.get_rule_ui_url(rule_name, "localcatalog")
            dashboard_url = utils.get_rules_dashboard_ui_url()

            logger.debug(f"publish_rule: publish_resp: {publish_resp}\n")

            if publish_resp and publish_resp.get("message") and  publish_resp.get("message") == "Rule has been published successfully":
                resp = {
                    "success": True,
                    "published": True,
                    "rule_info": publish_resp.get("items"),
                    "message": f"Rule '{rule_name}' published successfully",
                    **utils.ui_fields(rule_name, ui_url),  # standard keys uiUrl / uiLink
                    "ui_display_message": f"View your published rule: {utils.markdown_link(rule_name, ui_url)} (all rules: {utils.markdown_link('Rules Dashboard', dashboard_url)})"
                }

                if publish_resp.get("ruleId"):
                    resp["cc_rule_id"] = publish_resp.get("ruleId")
            
                return resp
            else:
                return {
                    "success": False,
                    "published": False,
                    "error": utils.error_message(f"publish rule '{rule_name}'", publish_resp),
                    "rule_info": []
                }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "published": False,
                "error": utils.error_message(f"publish rule '{rule_name}'", e),
                "rule_info": []
            }
            


    @mcp.tool()
    def fetch_assessments(categoryId: str = "", categoryName: str = "", assessmentName: str = "", ctx: Context | None = None) -> vo.AssessmentListVO:
        """
        Fetch the list of available assessments in ComplianceCow.  

        TOOL PURPOSE:
        - Retrieves a list of available assessments if no specific match is provided.  
        - Returns only basic assessment info (id, name, category) without the full control hierarchy.  
        - Used to confirm the assessment name while attaching a rule to a specific control.  

        Args:
            categoryId (Optional[str]): Assessment category ID.  
            categoryName (Optional[str]): Assessment category name.  
            assessmentName (Optional[str]): Assessment name.  

        Returns:
            - assessments (list[Assessments]): A list of assessment objects, each containing:  
                - id (str): Unique identifier of the assessment.  
                - name (str): Name of the assessment.  
                - category_name (str): Name of the category.  
            - error (Optional[str]): An error message if any issues occurred during retrieval.  
        """
        try:
            params = {
                "fields": "basic",
                "category_id": categoryId,
                "category_name_contains": categoryName,
                "name_contains": assessmentName
            }

            assessments = rule.get_assessments(params, ctx)
            logger.debug("assessment_output: {}\n".format(assessments))
            # get_assessments returns a bare list on success (an AssessmentListVO only on error).
            # FastMCP rejects a bare list as structured output ("structured_content must be a
            # dict or None"), which crashed the tool whenever no assessment matched ([]).
            # Wrap the list so the tool always returns the AssessmentListVO it declares.
            if isinstance(assessments, list):
                return vo.AssessmentListVO(assessments=assessments)
            return assessments

        except Exception as e:
            logger.error(traceback.format_exc())
            return vo.AssessmentListVO(error=utils.error_message("fetch assessments", e))

    @mcp.tool()
    def fetch_leaf_controls_of_an_assessment(assessment_id: str = "", ctx: Context | None = None) -> Any:
        """
        To fetch the only the **leaf controls** for a given assessment.
        If assessment_id is not provided use other tools to get the assessment and its id.
        
        Args:
            - assessment_id (str, required): Assessment id or plan id.

        Returns:
            - controls (list[AutomatedControlVO]): list of controls
                - id (str): Control ID.
                - displayable (str): Displayable name or label.
                - alias (str): Alias of the control.
                - activationStatus (str): Activation status.
                - ruleName (str): Associated rule name.
                - assessmentId (str): Assessment identifier.
            - error (Optional[str]): An error message if any issues occurred during retrieval.
        """
        try:
            params = {
                "fields": "basic",
                "skip_prereq_ctrl_priv_check": "false",
                "page": 1,
                "page_size": 100,
                "plan_id": assessment_id,
                "is_leaf_control":True
            }
        
            leaf_controls = rule.get_assessment_controls(params, ctx)
            logger.debug(f"leaf_controls_output: {leaf_controls}\n")
            
            if isinstance(leaf_controls, list):
                return leaf_controls
            else:
                return {"error": utils.error_message(f"fetch the leaf controls of assessment '{assessment_id}'", leaf_controls)}
        except Exception as e:
            logger.error(traceback.format_exc())
            return {"error": utils.error_message(f"fetch the leaf controls of assessment '{assessment_id}'", e)}

        
    @mcp.tool()
    def verify_control_in_assessment(assessment_name: str, control_alias: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Verify the existence of a specific control by alias within an assessment and confirm it is a leaf control.

        CONTROL VERIFICATION AND VALIDATION:
        - Confirms the control with the specified alias exists in the given assessment.
        - Validates that the control is a leaf control (eligible for rule attachment).
        - Checks if a rule is already attached to the control.
        - Returns control details and attachment status.

        LEAF CONTROL IDENTIFICATION:
        - A control is considered a leaf control if:
        - leafControl = true, OR
        - has no planControls array, OR
        - planControls array is empty.
        - Only leaf controls can have rules attached.
        - If the control is not a leaf control, an error will be returned.

        Args:
            assessment_name: Name of the assessment.
            control_alias: Alias of the control to verify.

        Returns:
            Dict containing control details, leaf status, and rule attachment info.
        """
    
        try:

            assessment_params = {
                "fields": "basic",
                "skip_prereq_ctrl_priv_check": "false",
                "name": assessment_name,
                "is_leaf_control":True
            }
            
            assessments = rule.get_assessments(assessment_params, ctx)
            logger.debug("assessment_output_for_control_checking: {}\n".format(assessments))

            if not isinstance(assessments, list):
                return {
                    "success": False,
                    "assessment_name": assessment_name,
                    "control_alias": control_alias,
                    "error": utils.error_message(f"fetch assessment '{assessment_name}'", getattr(assessments, "error", None) or assessments),
                }

            if len(assessments) == 0:
                return {"error":f"The requested assessment named {assessment_name} was not found."}
            
            assessment = assessments[0]

            control_params = {
                "fields": "basic",
                "skip_prereq_ctrl_priv_check": "false",
                "page_size": 500,
                "plan_id": assessment.id,
                "is_leaf_control":True
            }

            leaf_controls = rule.get_assessment_controls(control_params, ctx)

            if not leaf_controls or not isinstance(leaf_controls, list):
                return {"error": f"Assessment '{assessment_name}' has no leaf controls."}
            logger.debug(f"leaf_controls_output: {leaf_controls}\n")

            for control in leaf_controls:
                if str(control.alias) == control_alias:
                    if control.ruleId:
                        return {
                            "success": True,
                            "assessment_name": assessment_name,
                            "control_alias": control_alias,
                            "control_info": control,
                            "warning": f"Control '{control_alias}' already has a rule attached (Rule ID: {control.ruleId})",
                            "message": f"Control found but already has rule attached. Options: 1) View existing rule details, 2) Override with new rule attachment",
                            "next_actions": ["view_existing_rule", "override_attachment", "cancel"]
                        }

                    return {
                        "success": True,
                        "assessment_name": assessment_name,
                        "control_alias": control_alias,
                        "control_info": control,
                        "message": f"Leaf control '{control_alias}' found and available for rule attachment.",
                        "ready_for_attachment": True
                    }
                
            return {
                "success": False,
                "assessment_name": assessment_name,
                "control_alias": control_alias,
                "control_info": control,
                "error": f"Control alias '{control_alias}' was not found as a leaf control in assessment '{assessment_name}'.",
                "message": f"The control alias '{control_alias}' is either not present or is not a leaf control in the specified assessment '{assessment_name}'. Please make sure you provide a valid, available leaf control alias.",
                "next_actions": ["retry_with_valid_leaf_control", "cancel"]
            }
                    
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "assessment_name": assessment_name,
                "control_alias": control_alias,
                "error": utils.error_message(f"find control '{control_alias}' in assessment '{assessment_name}'", e),
            }

    @mcp.tool()
    def check_applications_publish_status(app_info: list[dict], ctx: Context | None = None) -> dict[str, Any]:
        """
            Check publication status for each application in the provided list.

            app_info structure is [{"name":["ACTUAL application_class_name"]}]
            
            Args:
                app_info: List of application objects to check
                
            Returns:
                Dict with publication status for each application.
                Each app will have 'published' field: True if published, False if not.
        """
        try:
            headers = wsutils.create_header(ctx)
            
            app_resp = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_FETCH_CC_APPLICATIONS),
                data=json.dumps(app_info),
                header=headers
            )

            if len(app_resp) > 0:
                return {
                    "success": True,
                    "app_info": app_resp
                }
            else:
                return {
                    "success": False,
                    "error": "None of the given applications were found in ComplianceCow.",
                    "app_info": []
                }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message("check the publish status of the applications", e),
                "app_info": []
            }


    @mcp.tool()
    def check_rule_publish_status(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if a rule is already published.

        - If not published → publish the rule so it becomes available for control attachment  
        - Once published, prompt the user:  
        "Do you want to attach this rule to a ComplianceCow control? (yes/no)"  
        - If yes → ask for assessment name and control alias to proceed with association  
        - If no → end workflow  

        Args:
            rule_name: Name of the rule to check

        Returns:
            Dict with publication status and details
        """
        try:
            headers = wsutils.create_header(ctx)
            
            # Prepare request data
            request_data = {
                "ruleName": rule_name,
                "host": ""
            }
            
            rule_resp = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_FETCH_CC_RULES),
                data=json.dumps(request_data),
                header=headers
            )

            # Check if response has items and if items list is not empty
            if rule_resp and rule_resp.get("items") and len(rule_resp.get("items", [])) > 0:
                return {
                    "success": True,
                    "published": True,
                    "rule_info": rule_resp.get("items"),
                    "message": f"Rule '{rule_name}' is already published"
                }
            else:
                return {
                    "success": True,
                    "published": False,
                    "rule_info": [],
                    "message": f"Rule '{rule_name}' is not published"
                }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "published": False,
                "error": utils.error_message(f"check whether rule '{rule_name}' is published", e),
                "rule_info": []
            }


    @mcp.tool()
    def publish_application(rule_name: str, app_info: list[dict], ctx: Context | None = None) -> dict[str, Any]:
        """
        Publish applications to make them available for rule execution.
        
        Args:
            rule_name: Name of the rule these applications belong to
            app_info: List of application objects to publish
            
        Returns:
            Dict with publication results for each application
        """
        try:
            headers = wsutils.create_header(ctx)
            
            # Prepare request data
            request_data = {
                "ruleName": rule_name,
                "appDetails": app_info
            }
            
            publish_resp = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_PUBLISH_APPLICATIONS),
                data=json.dumps(request_data),
                header=headers
            )

            if publish_resp and len(publish_resp) > 0:
                # Separate successful and failed applications
                successful_apps = [app for app in publish_resp if "Error" not in app]
                failed_apps = [app for app in publish_resp if "Error" in app]
                
                if failed_apps:
                    failed_app_names = [app.get("appName", "Unknown") for app in failed_apps]
                    return {
                        "success": False,
                        "published": False,
                        "error": f"Could not publish these applications for rule '{rule_name}': {', '.join(failed_app_names)}. See failed_apps for the reasons.",
                        "successful_apps": successful_apps,
                        "failed_apps": failed_apps,
                        "message": f"Some applications failed to publish for rule '{rule_name}'"
                    }
                else:
                    return {
                        "success": True,
                        "published": True,
                        "successful_apps": successful_apps,
                        "failed_apps": [],
                        "message": f"All applications for rule '{rule_name}' published successfully"
                    }
            else:
                return {
                    "success": False,
                    "published": False,
                    "error": f"Could not publish the applications for rule '{rule_name}': ComplianceCow returned no result. Check with check_applications_publish_status() before retrying.",
                    "successful_apps": [],
                    "failed_apps": []
                }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "published": False,
                "error": utils.error_message(f"publish the applications for rule '{rule_name}'", e),
                "successful_apps": [],
                "failed_apps": []
            }

    # @mcp.prompt()
    def rule_input_collection():
        return """
        # RULE CREATION WITH MANDATORY TASK EXECUTION

        ## Core Principle
        **Every task MUST be executed immediately after collecting its inputs, before moving to the next task.**

        ## Workflow for Each Task (Sequential Order)

        ### Step 1: Collect Inputs
        - Collect ALL required inputs for the current task
        - Use `collect_template_input()` for files/templates
        - Use `collect_parameter_input()` for parameters
        - Confirm each input with user

        ### Step 2: Configure Application (If Needed)
        **Check task's appType:**
        - If `appType = "nocredapp"` → Skip to Step 3
        - If `appType ≠ "nocredapp"` → Application REQUIRED:
        1. Call `get_applications_for_tag(appType)`
        2. Show user: existing applications OR configure new credentials
        3. User selects option
        4. Collect and confirm application config
        5. **Cannot proceed without application**

        ### Step 3: Execute Task (MANDATORY - CANNOT SKIP)
        **⛔ This step is REQUIRED before moving to next task:**
        1. Call `execute_task(task_name, inputs, application)`
        2. Call `fetch_execution_progress()` - show live progress
        3. Display ALL output files to user
        4. Store output file URLs for next task

        **If execution fails:**
        - Show errors to user
        - Let user correct inputs
        - Re-execute until successful

        ### Step 4: Proceed to Next Task
        - Use REAL outputs from executed task
        - Start Step 1 for next task

        ## Quick Check Before Next Task
        Ask yourself:
        - ✅ Did I execute the current task?
        - ✅ Did I show the output files to user?
        - ✅ Do I have the output URLs?

        **If NO to any → STOP and complete that step first**

        ## What NOT to Do ❌
        - ❌ Collect inputs for Task 2 before executing Task 1
        - ❌ Skip execution to "save time"
        - ❌ Say "we'll execute later"
        - ❌ Use dummy data instead of real execution
        - ❌ Skip application config for non-nocredapp tasks

        ## Correct Pattern ✅
        ```
        Task 1: Collect inputs → Configure app (if needed) → Execute → Show results
        Task 2: Collect inputs → Configure app (if needed) → Execute → Show results  
        Task 3: Collect inputs → Configure app (if needed) → Execute → Show results
        Complete rule
        ```

        ## Wrong Pattern ❌
        ```
        Task 1: Collect inputs
        Task 2: Collect inputs
        Task 3: Collect inputs
        [Try to execute all later] ← WRONG!
        ```

        ## Remember
        Think of it as a pipeline: water must flow through valve 1 before you can open valve 2.
        **Execution is not optional. It happens NOW, not later.**
        """

    @mcp.tool()
    async def list_assets_cc(ctx: Context | None = None) -> dict:
        """
            Retrieve all available assets (integration plans).
            
            Returns:
                - success (bool): Indicates if the operation completed successfully.
                - assets (list[dict]): A list of assets.
                    - id (str): Asset id.
                    - name (str): Name of the asset.
                - error (Optional[str]): An error message if any issues occurred during retrieval. 
        """
        try:
            logger.info("list_assets: \n")

            output = await utils.make_API_call_to_CCow_and_get_response(constants.URL_ASSETS, "GET", ctx=ctx)
            logger.debug("assets output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))
            
            # Handle error response
            if isinstance(output, str):
                logger.error("list_assets error: {}\n".format(output))
                return {"success": False, "error": utils.error_message("list assets", output), "assets": []}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("list_assets error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message("list assets", output), "assets": []}
                
                if "error" in output:
                    logger.error("list_assets error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message("list assets", output), "assets": []}
            
            assets: list[vo.AssetVO] = []
            if isinstance(output, dict) and "items" in output:
                for item in output["items"]:
                    if "name" in item:
                        assets.append(assets_vo.AssetVO.model_validate(item))
            
            logger.debug("modified assets: {}\n".format([asset.model_dump() for asset in assets]))

            return {"success": True, "assets": [asset.model_dump() for asset in assets]}
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("list_assets error: {}\n".format(e))
            return {"success": False, "error": utils.error_message("list assets", e), "assets": []}


    @mcp.tool()
    async def list_checks(assetId: str, ctx: Context | None = None) -> dict:
        """
            Retrieve all checks associated with an asset.
            
            Args:
                - assetId (str): Asset id (plan id).
            
            Returns:
                - success (bool): Indicates if the operation completed successfully.
                - checks (list[dict]): A list of checks.
                    - id (str): Check id.
                    - name (str): Name of the check.
                - error (Optional[str]): An error message if any issues occurred during retrieval. 
        """
        try:
            logger.info("list_checks: assetId: {}\n".format(assetId))

            output = await utils.make_API_call_to_CCow_and_get_response(f"{constants.URL_PLANS}/{assetId}/fetch-all-evidences", "POST", ctx=ctx)
            logger.debug("checks output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))
            
            # Handle error response
            if isinstance(output, str):
                logger.error("list_checks error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"list the checks of asset {assetId}", output), "checks": []}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("list_checks error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message(f"list the checks of asset {assetId}", output), "checks": []}
                
                if "error" in output:
                    logger.error("list_checks error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message(f"list the checks of asset {assetId}", output), "checks": []}
            
            checks = []
            if isinstance(output, dict) and "items" in output:
                for item in output["items"]:
                    if "name" in item and "id" in item:
                        checks.append({"name": item["name"], "id": item["id"], "controlId": item["planControlId"]})
            
            return {"success": True, "checks": checks}
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("list_checks error: {}\n".format(e))
            return {"success": False, "error": utils.error_message(f"list the checks of asset {assetId}", e), "checks": []}


    @mcp.tool()
    async def get_asset_control_hierarchy(assetId: str, ctx: Context | None = None) -> dict:
        """
            Retrieve the complete control hierarchy for an asset with nested plan controls.
            Returns only id and name for each control while preserving the full hierarchical structure.
            
            Args:
                - assetId (str): Asset id.
            
            Returns:
                - success (bool): Indicates if the operation completed successfully.
                - planControls (list[dict]): Nested hierarchy of controls with only id and name.
                    Each control contains:
                    - id (str): Control id.
                    - name (str): Name of the control.
                    - planControls (list[dict]): Nested child controls (
                - error (Optional[str]): An error message if any issues occurred during retrieval. 
        """
        def extract_control_hierarchy(control: dict) -> dict:
            """
            Recursively extract only id and name from a control and its nested planControls.
            Preserves the hierarchy structure.
            """
            result = {
                "id": control.get("id", ""),
                "name": control.get("name", "")
            }
            
            if "planControls" in control and isinstance(control["planControls"], list) and len(control["planControls"]) > 0:
                result["planControls"] = [extract_control_hierarchy(child) for child in control["planControls"]]
            
            return result
        
        try:
            logger.info("get_asset_control_hierarchy: assetId: {}\n".format(assetId))

            output = await utils.make_API_call_to_CCow_and_get_response(f"{constants.URL_PLANS}/{assetId}", "GET", ctx=ctx)
            logger.debug("plan output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))
            
            if isinstance(output, str):
                logger.error("get_asset_control_hierarchy error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"fetch the control hierarchy of asset {assetId}", output), "planControls": []}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("get_asset_control_hierarchy error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message(f"fetch the control hierarchy of asset {assetId}", output), "planControls": []}
                
                if "error" in output:
                    logger.error("get_asset_control_hierarchy error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message(f"fetch the control hierarchy of asset {assetId}", output), "planControls": []}
            
            plan_controls = []
            if isinstance(output, dict) and "planControls" in output and isinstance(output["planControls"], list):
                for control in output["planControls"]:
                    plan_controls.append(extract_control_hierarchy(control))
            
            logger.debug("modified plan controls hierarchy: {}\n".format(json.dumps(plan_controls, indent=2)))

            return {"success": True, "planControls": plan_controls}
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("get_asset_control_hierarchy error: {}\n".format(e))
            return {"success": False, "error": utils.error_message(f"fetch the control hierarchy of asset {assetId}", e), "planControls": []}


    @mcp.tool()
    async def add_check_to_asset(assetId: str, parentControlId: str, checkName: str, checkDescription: str, ctx: Context | None = None) -> dict:
        """
            Add a new control and a new check to an asset under a specified parent control.
            The check will be attached to newly created control beneath the parent control.

            Args:
                - assetId (str): Asset id.
                - parentControlId (str): Parent control id under which the check will be added. 
                - checkName (str): Name of the check to be added.
                - checkDescription (str): Description of the check to be added.
            
            Returns:
                - success (bool): Indicates if the check was added successfully.
                - error (Optional[str]): An error message if any issues occurred during the addition. 
        """
        try:
            logger.info("add_check_to_asset: assetId: {}, parentControlId: {}, checkName: {}\n".format(assetId, parentControlId, checkName))
            
            payload={
                "assetID": assetId,
                "parentControlID": parentControlId,
                "checkName": checkName,
                "checkDescription": checkDescription
            }
            output = await utils.make_API_call_to_CCow_and_get_response(constants.URL_PLAN_CONTROLS+"/add-control-and-check", "POST", payload, ctx=ctx)
            logger.debug("add_check_to_asset output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))
            

            if isinstance(output, str):
                logger.error("add_check_to_asset error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"add check '{checkName}' to asset {assetId}", output)}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("add_check_to_asset error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message(f"add check '{checkName}' to asset {assetId}", output)}
                
                if "error" in output:
                    logger.error("add_check_to_asset error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message(f"add check '{checkName}' to asset {assetId}", output)}
            
            controlId = output.get("id","")

            return {"success": True, "controlId": controlId}
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("add_check_to_asset error: {}\n".format(e))
            return {"success": False, "error": utils.error_message(f"add check '{checkName}' to asset {assetId}", e)}


    @mcp.tool()
    async def create_asset_and_check(assetName: str, controlName: str, checkName: str, checkDescription: str, appScopeId: str | None = "", ctx: Context | None = None) -> dict:
        """
            Create a new asset with an initial control and check structure.
            The asset will be created with a hierarchical structure: asset -> parentcontrol -> control -> check.

            Args:
                - assetName (str): Name of the asset to be created.
                - controlName (str): Name of the initial control to be created within the asset.
                - checkName (str): Name of the initial check to be created under the control. (letters and numbers only, no spaces)
                - checkDescription (str): Description of the initial check.
                - appScopeId (str): Application scope Id.
            
            Returns:
                - success (bool): Indicates if the asset was created successfully.
                - assetId (str): ID of the created asset (only present if successful).
                - error (Optional[str]): An error message if any issues occurred during creation. 
        """
        try:
            logger.info("create_asset: assetName: {}, controlName: {}, checkName: {}\n".format(assetName, controlName, checkName))

            pattern = r"^[A-Za-z0-9]+$"
            match = re.search(pattern, checkName)
            if not match:
                return {"success": False, "error": "check name should match regex `^[A-Za-z0-9]+$`"}

            payload = {
                "name": assetName,
                "categoryName":"Integrations",
                "type": "integration",
                "configId":appScopeId,
                "status": "active",
                "configId":appScopeId,
                "linkToDefaultCCFPlan": {},
                "planControls": [
                    {
                        "displayable": "1",
                        "alias": "1",
                        "name": controlName,
                        "description": "",
                        "planControls": [
                            {
                                "displayable": "1.1",
                                "alias": "1.1",
                                "name": checkDescription,
                                "description": checkDescription,
                                "evidences": [
                                    {
                                        "name": checkName,
                                        "fileName": checkName,
                                        "description": checkDescription,
                                        "userDefinedSynthesizerName": "rule_default_synthesizer_card"
                                    }
                                ]
                            }
                        ],
                    },
                ],
            }

            output = await utils.make_API_call_to_CCow_and_get_response(constants.URL_PLANS, "POST", payload, ctx=ctx)
            logger.debug("create_asset output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))

            # Handle error response
            if isinstance(output, str):
                logger.error("create_asset error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("create_asset error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}
                
                if "error" in output:
                    logger.error("create_asset error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}

            asset_id = output.get("id", "") if isinstance(output, dict) else ""

            parent_control_id = ""
            control_id = ""
            check_id = ""

            if not asset_id:
                logger.error("create_asset returned no asset ID: {}\n".format(output))
                return {"success": False, "error": f"Could not confirm that asset '{assetName}' was created: ComplianceCow returned no asset ID. Check with check_asset_exist() before retrying."}

            assets_output = await utils.make_API_call_to_CCow_and_get_response(f"{constants.URL_PLANS}/{asset_id}", "GET", ctx=ctx)
            logger.debug("created asset details: {}\n".format(json.dumps(assets_output) if isinstance(assets_output, dict) else assets_output))
                
            # Handle error response for fetching asset details
            if not isinstance(assets_output, dict) or "Message" in assets_output or "error" in assets_output:
                logger.error("create_asset error while fetching created asset details: {}\n".format(assets_output))
                return {
                    "success": False,
                    "assetId": asset_id,
                    "error": f"Asset '{assetName}' was created with ID '{asset_id}', but its control and check IDs could not be read: {utils.error_reason(assets_output)}. Use get_asset_control_hierarchy() to read them; do not create the asset again.",
                }
            plan_controls = assets_output.get("planControls", [])
            if plan_controls:
                parent_control = plan_controls[0]
                parent_control_id = parent_control.get("id", "")

                child_controls = parent_control.get("planControls", [])
                if child_controls:
                    leaf_control = child_controls[0]
                    control_id = leaf_control.get("id", "")

                    evidences = leaf_control.get("evidences", [])
                    if evidences:
                        check_id = evidences[0].get("id", "")

            response = {
                "success": True,
                "assetId": asset_id,
                "parentControlId": parent_control_id,
                "controlId": control_id,
                "checkId": check_id,
            }

            logger.debug("created response: {}\n".format(response))

            return {"success": True, "response": response}

        except Exception as e:
            logger.error(traceback.format_exc())

    @mcp.tool()
    async def check_asset_exist(assetName: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if an asset exists by asset name(case-insensitive match).
        Returns the asset name and its ID if found.

        Args:
            assetName (str): Name of the asset to check (case-insensitive match).

        Returns:
            dict:
                - success (bool): Indicates if the operation completed successfully.
                - exists (bool): Whether the asset exists.
                - id (str | None): Asset ID if exists, None otherwise.
                - name (str | None): Matched asset name if exists, None otherwise.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"check_asset_exist: assetName={assetName}\n")
            if not assetName or not str(assetName).strip():
                return {"success": False, "exists": False, "error": "assetName is required and cannot be empty."}

            asset_name_clean = str(assetName).strip().lower()
            output = await assistant_utils.fetch_all_assets_api(ctx=ctx)

            if isinstance(output, str):
                logger.error(f"check_asset_exist error: {output}\n")
                return {"success": False, "exists": False, "error": utils.error_message(f"check whether asset '{assetName}' exists", output)}

            if isinstance(output, dict) and "error" in output:
                logger.error(f"check_asset_exist error: {output.get('error')}\n")
                return {"success": False, "exists": False, "error": utils.error_message(f"check whether asset '{assetName}' exists", output)}

            items = output.get("items", []) if isinstance(output, dict) else (output if isinstance(output, list) else [])
            for item in items:
                if isinstance(item, dict):
                    curr_name = str(item.get("name", "")).strip()
                    if curr_name.lower() == asset_name_clean:
                        asset_id = item.get("id", "")
                        return {
                            "success": True,
                            "exists": True,
                            "id": asset_id,
                            "name": curr_name,
                            "message": f"Asset '{curr_name}' exists with ID '{asset_id}'.",
                            **utils.ui_fields(curr_name, utils.get_assessment_details_ui_url(asset_id))  # standard keys uiUrl / uiLink (was "ui-url")
                        }

            return {
                "success": True,
                "exists": False,
                "id": None,
                "name": None,
                "message": f"Asset '{assetName}' does not exist."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"check_asset_exist error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message(f"check whether asset '{assetName}' exists", e)}

    @mcp.tool(annotations=utils.tool_annotations("Create Asset", read_only=False))
    async def l1_create_asset(assetName: str,appScopeId: str | None = "", ctx: Context | None = None) -> dict[str, Any]:
        """
        Create a asset and return its created ID.

        Args:
            assetName (str): Name of the asset to create.
            appScopeId (str): Application scope Id.

        Returns:
            dict:
                - success (bool): Indicates if the asset was created successfully.
                - id (str): ID of the created asset.
                - name (str): Name of the created asset.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"l1_create_asset: assetName={assetName}\n")
            if not assetName or not str(assetName).strip():
                return {"success": False, "error": "assetName is required and cannot be empty."}

            asset_name = str(assetName).strip()
            output = await assistant_utils.create_asset_api(asset_name, appScopeId=appScopeId, ctx=ctx)

            if isinstance(output, str):
                logger.error(f"l1_create_asset error: {output}\n")
                return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}

            if isinstance(output, dict):
                if "Message" in output:
                    logger.error(f"l1_create_asset error: {output}\n")
                    return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}
                if "error" in output:
                    logger.error(f"l1_create_asset error: {output.get('error')}\n")
                    return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", output)}

            asset_id = output.get("id") if isinstance(output, dict) else None
            if not asset_id:
                logger.error(f"l1_create_asset returned no asset ID: {output}\n")
                return {"success": False, "error": f"Could not confirm that asset '{asset_name}' was created: ComplianceCow returned no asset ID. Check with check_asset_exist() before retrying."}

            return {
                "success": True,
                "id": asset_id,
                "name": asset_name,
                "message": f"Asset '{asset_name}' created successfully with ID '{asset_id}'.",
                **utils.ui_fields(asset_name, utils.get_assessment_details_ui_url(asset_id))  # standard keys uiUrl / uiLink (was "ui-url")
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"l1_create_asset error: {e}\n")
            return {"success": False, "error": utils.error_message(f"create asset '{assetName}'", e)}

    @mcp.tool(annotations=utils.tool_annotations("Check Control Exist", read_only=True))
    async def l1_check_control_exist(assetId: str, displayable: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if a control exists in an asset by its displayable and return its control ID if found.

        Args:
            assetId (str): ID of the asset.
            displayable (str): Displayable control number/identifier (e.g., '1', '1.1', '1.1.1').

        Returns:
            dict:
                - success (bool): Indicates if the check completed successfully.
                - exists (bool): Whether the control exists.
                - id (str | None): Control ID if found, None otherwise.
                - controlId (str | None): Same as id.
                - displayable (str | None): Matched displayable number.
                - name (str | None): Control name if found.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"l1_check_control_exist: assetId={assetId}, displayable={displayable}\n")
            if not assetId or not str(assetId).strip():
                return {"success": False, "exists": False, "error": "assetId is required and cannot be empty."}
            if not displayable or not str(displayable).strip():
                return {"success": False, "exists": False, "error": "displayable is required and cannot be empty."}

            asset_id = str(assetId).strip()
            disp_target = str(displayable).strip()

            output = await assistant_utils.get_plan_controls_api(asset_id, displayable=disp_target, ctx=ctx)

            items = []
            if isinstance(output, dict) and "items" in output and isinstance(output["items"], list):
                items = output["items"]
            elif isinstance(output, list):
                items = output

            item = next(iter(items), None)

            if isinstance(item, dict):
                cid = item.get("id")
                cname = item.get("name")
                return {
                    "success": True,
                    "exists": True,
                    "id": cid,
                    "displayable": disp_target,
                    "name": cname,
                    "message": f"Control '{disp_target}' exists in asset '{asset_id}' with ID '{cid}'."
                }
                    
            return {
                "success": True,
                "exists": False,
                "id": None,
                "message": f"Control '{disp_target}' does not exist in asset '{asset_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"l1_check_control_exist error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message(f"check whether control '{displayable}' exists in asset {assetId}", e)}

    @mcp.tool()
    async def l1_create_control(
        name: str,
        description: str,
        displayable: str,
        assetId: str,
        isPreRequisite: bool = False,
        ctx: Context | None = None
    ) -> dict[str, Any]:
        """
        Create a control in an asset following a parent-child hierarchy.

        Controls follow a parent-child hierarchy: a control containing another control is a parent,
        and the last control is the child/leaf. For example, 1 -> 1.1 -> 1.1.1, where 1 and 1.1 are parents
        and 1.1.1 is the leaf. A child can be added only under an existing parent; otherwise, create the parent first.
        If a control is added below a leaf, the existing leaf becomes a parent and the new control becomes the leaf.
        When a leaf becomes a parent, its existing leaf-specific configurations, such as rules, are removed.
        Rules and similar configurations should only be attached to leaf controls.

        Args:
            name (str): Control name.
            description (str): Control description.
            displayable (str): Displayable control identifier (e.g., '1', '1.1', '1.1.1').
            assetId (str): Asset ID.

        Returns:
            dict:
                - success (bool): Operation success status.
                - id (str): ID of the created control.
                - displayable (str): Displayable identifier.
                - name (str): Control name.
                - assetId (str): Asset ID.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"l1_create_control: name={name}, displayable={displayable}, assetId={assetId}\n")
            if not assetId or not str(assetId).strip():
                return {"success": False, "error": "assetId is required and cannot be empty."}
            if not displayable or not str(displayable).strip():
                return {"success": False, "error": "displayable is required and cannot be empty."}
            if not name or not str(name).strip():
                return {"success": False, "error": "name is required and cannot be empty."}

            asset_id = str(assetId).strip()
            disp_target = str(displayable).strip()
            ctrl_name = str(name).strip()
            ctrl_desc = str(description).strip()

            # Now create the target control
            target_payload = {
                "name": ctrl_name,
                "description": ctrl_desc,
                "displayable": disp_target,
                "alias": disp_target,
                "planId": asset_id,
                "isPreRequisite": isPreRequisite
            }

            target_resp = await assistant_utils.create_plan_control_api(target_payload, ctx=ctx)
            err = utils.handle_error_response(target_resp, "l1_create_control:create_target_control")
            if err:
                return err

            target_id = target_resp.get("id") if isinstance(target_resp, dict) else None
            if not target_id:
                return {"success": False, "error": utils.error_message(f"create control '{displayable}' in asset {assetId}", target_resp)}

            return {
                "success": True,
                "id": target_id,
                "displayable": disp_target,
                "name": ctrl_name,
                "assetId": asset_id,
                "message": f"Control '{disp_target}' created successfully with ID '{target_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"l1_create_control error: {e}\n")
            return {"success": False, "error": utils.error_message(f"create control '{displayable}' in asset {assetId}", e)}

    @mcp.tool()
    async def l1_rule_exist_check(assetId: str, controlId: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if a rule exists for a specific control in an asset.
        If a rule exists, returns the rule name and rule ID.

        Args:
            assetId (str): ID of the asset containing the control.
            controlId (str): ID of the control to check.

        Returns:
            dict:
                - success (bool): Indicates if the check completed successfully.
                - exists (bool): Whether a rule is attached to the control.
                - ruleName (str | None): Rule name if attached, None otherwise.
                - ruleId (str | None): Rule ID if attached, None otherwise.
                - controlId (str): Control ID.
                - assetId (str): Asset ID.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"l1_rule_exist_check: assetId={assetId}, controlId={controlId}\n")
            if not assetId or not str(assetId).strip():
                return {"success": False, "exists": False, "error": "assetId is required and cannot be empty."}
            if not controlId or not str(controlId).strip():
                return {"success": False, "exists": False, "error": "controlId is required and cannot be empty."}

            control_id = str(controlId).strip()
            asset_id = str(assetId).strip()

            ctrl_resp = await assistant_utils.get_control_details_api(control_id, ctx=ctx)
            if isinstance(ctrl_resp, str) or (isinstance(ctrl_resp, dict) and "error" in ctrl_resp):
                return {"success": False, "exists": False, "error": utils.error_message(f"check the rule attached to control {controlId}", ctrl_resp)}

            rule_id = ctrl_resp.get("ruleId") if isinstance(ctrl_resp, dict) else None

            if not rule_id or str(rule_id).strip() in ("", "None", "null"):
                return {
                    "success": True,
                    "exists": False,
                    "ruleName": None,
                    "id": None,
                    "ruleId": None,
                    "controlId": control_id,
                    "assetId": asset_id,
                    "message": f"No rule attached to control '{control_id}' in asset '{asset_id}'."
                }

            rule_id_str = str(rule_id).strip()
            rule_name = None
            if isinstance(ctrl_resp.get("rule"), dict) and ctrl_resp["rule"].get("name"):
                rule_name = ctrl_resp["rule"]["name"]

            if not rule_name:
                rule_details = rule.fetch_cc_rule_by_id(rule_id_str, ctx)
                if isinstance(rule_details, dict):
                    rule_name = rule_details.get("name") or rule_details.get("meta", {}).get("name")

            return {
                "success": True,
                "exists": True,
                "ruleName": rule_name,
                "ruleId": rule_id_str,
                "controlId": control_id,
                "assetId": asset_id,
                "message": f"Rule '{rule_name}' (ID: '{rule_id_str}') exists on control '{control_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"l1_rule_exist_check error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message(f"check the rule attached to control {controlId}", e)}

    @mcp.tool()
    async def l1_link_control_to_l2_control(
        assetLeafControlId: str,
        targetControlId: str,
        ctx: Context | None = None
    ) -> dict[str, Any]:
        """
        Link an L1 asset leaf control to an L2 target assessment control.

        Args:
            assetLeafControlId (str): Control ID of the L1 asset leaf control.
            targetControlId (str): Control ID of the target L2 assessment control.

        Returns:
            dict:
                - success (bool): Indicates if the linking operation was successful.
                - sourceControlId (str): L1 leaf control ID.
                - targetControlId (str): L2 target control ID.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"l1_link_control_to_l2_control: assetLeafControlId={assetLeafControlId}, targetControlId={targetControlId}\n")
            if not assetLeafControlId or not str(assetLeafControlId).strip():
                return {"success": False, "error": "assetLeafControlId is required and cannot be empty."}
            if not targetControlId or not str(targetControlId).strip():
                return {"success": False, "error": "targetControlId is required and cannot be empty."}

            source_id = str(assetLeafControlId).strip()
            target_id = str(targetControlId).strip()

            output = await assistant_utils.link_control_api(source_id, target_id, ctx=ctx)
            err = utils.handle_error_response(output, "link_control_api")
            if err:
                return err


            return {
                "success": True,
                "sourceControlId": source_id,
                "targetControlId": target_id,
                "message": f"Successfully linked L1 control '{source_id}' to L2 control '{target_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"l1_link_control_to_l2_control error: {e}\n")
            return {"success": False, "error": utils.error_message("link the control to the assessment control", e)}

    @mcp.tool()
    async def check_l2_assessment_exist(assessmentName: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if an L2 assessment exists in ComplianceCow by assessment name.

        Fetches available assessments and performs a case-insensitive match against assessmentName.
        Excludes integration assets (L1) to specifically match L2 assessments.
        Returns the assessment name and its ID if found.

        Args:
            assessmentName (str): Name of the L2 assessment to check.

        Returns:
            dict:
                - success (bool): Indicates if the operation completed successfully.
                - exists (bool): Whether the L2 assessment exists.
                - id (str | None): Assessment ID if exists, None otherwise.
                - name (str | None): Matched assessment name if exists, None otherwise.
                - categoryName (str | None): Category name if exists, None otherwise.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"check_l2_assessment_exist: assessmentName={assessmentName}\n")
            if not assessmentName or not str(assessmentName).strip():
                return {"success": False, "exists": False, "error": "assessmentName is required and cannot be empty."}

            assessment_name_clean = str(assessmentName).strip().lower()
            output = await assistant_utils.fetch_all_assessments_api(name_contains=str(assessmentName).strip(), ctx=ctx)

            if isinstance(output, str):
                logger.error(f"check_l2_assessment_exist error: {output}\n")
                return {"success": False, "exists": False, "error": utils.error_message(f"check whether assessment '{assessmentName}' exists", output)}

            if isinstance(output, dict) and "error" in output:
                logger.error(f"check_l2_assessment_exist error: {output.get('error')}\n")
                return {"success": False, "exists": False, "error": utils.error_message(f"check whether assessment '{assessmentName}' exists", output)}

            items = output.get("items", []) if isinstance(output, dict) else (output if isinstance(output, list) else [])

            # Check matching items (excluding type="integration" which are L1 assets)
            for item in items:
                if isinstance(item, dict):
                    if item.get("type") == "integration":
                        continue
                    curr_name = str(item.get("name", "")).strip()
                    if curr_name.lower() == assessment_name_clean:
                        assessment_id = item.get("id", "")
                        return {
                            "success": True,
                            "exists": True,
                            "id": assessment_id,
                            "name": curr_name,
                            "categoryName": item.get("categoryName"),
                            "message": f"L2 assessment '{curr_name}' exists with ID '{assessment_id}'.",
                            **utils.ui_fields(curr_name, utils.get_assessment_details_ui_url(assessment_id))  # standard keys uiUrl / uiLink (was "ui-url")
                        }

            # Fallback: fetch without name_contains filter in case backend filter behavior varies
            if not items:
                all_output = await assistant_utils.fetch_all_assessments_api(page_size=1000, ctx=ctx)
                all_items = all_output.get("items", []) if isinstance(all_output, dict) else []
                for item in all_items:
                    if isinstance(item, dict):
                        if item.get("type") == "integration":
                            continue
                        curr_name = str(item.get("name", "")).strip()
                        if curr_name.lower() == assessment_name_clean:
                            assessment_id = item.get("id", "")
                            return {
                                "success": True,
                                "exists": True,
                                "id": assessment_id,
                                "name": curr_name,
                                "categoryName": item.get("categoryName"),
                                "message": f"L2 assessment '{curr_name}' exists with ID '{assessment_id}'.",
                                **utils.ui_fields(curr_name, utils.get_assessment_details_ui_url(assessment_id))  # standard keys uiUrl / uiLink (was "ui-url")
                            }

            return {
                "success": True,
                "exists": False,
                "id": None,
                "name": None,
                "categoryName": None,
                "message": f"L2 assessment '{assessmentName}' does not exist."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"check_l2_assessment_exist error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message(f"check whether assessment '{assessmentName}' exists", e)}

    @mcp.tool()
    async def check_l2_control_exist(assessmentId: str, displayable: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Check if a control exists in an L2 assessment by its displayable number/alias and return its control ID if found.

        Args:
            assessmentId (str): ID of the L2 assessment.
            displayable (str): Displayable control number/identifier (e.g., '3020', '3020.1', '1.1').

        Returns:
            dict:
                - success (bool): Indicates if the check completed successfully.
                - exists (bool): Whether the control exists.
                - id (str | None): Control ID if found, None otherwise.
                - controlId (str | None): Same as id.
                - displayable (str | None): Matched displayable number.
                - name (str | None): Control name if found.
                - message (str): Informative status message.
        """
        try:
            logger.info(f"check_l2_control_exist: assessmentId={assessmentId}, displayable={displayable}\n")
            if not assessmentId or not str(assessmentId).strip():
                return {"success": False, "exists": False, "error": "assessmentId is required and cannot be empty."}
            if not displayable or not str(displayable).strip():
                return {"success": False, "exists": False, "error": "displayable is required and cannot be empty."}

            assessment_id = str(assessmentId).strip()
            disp_target = str(displayable).strip()

            output = await assistant_utils.get_plan_controls_api(assessment_id, displayable=disp_target, ctx=ctx)

            items = []
            if isinstance(output, dict) and "items" in output and isinstance(output["items"], list):
                items = output["items"]
            elif isinstance(output, list):
                items = output

            item = next(iter(items), None)

            if isinstance(item, dict):
                cid = item.get("id")
                cname = item.get("name")
                return {
                    "success": True,
                    "exists": True,
                    "id": cid,
                    "controlId": cid,
                    "displayable": disp_target,
                    "name": cname,
                    "message": f"Control '{disp_target}' exists in L2 assessment '{assessment_id}' with ID '{cid}'."
                }

            return {
                "success": True,
                "exists": False,
                "id": None,
                "controlId": None,
                "message": f"Control '{disp_target}' does not exist in L2 assessment '{assessment_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"check_l2_control_exist error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message(f"check whether control '{displayable}' exists in assessment {assessmentId}", e)}

    @mcp.tool()
    async def check_control_link_exist(
        assetId: str,
        sourceControlId: str,
        targetControlId: str,
        ctx: Context | None = None
    ) -> dict[str, Any]:
        """
        Check if a link exists between an L1 asset control and an L2 assessment control.

        Args:
            assetId (str): ID of the L1 asset (source plan ID).
            sourceControlId (str): ID of the L1 asset leaf control (source control ID).
            targetControlId (str): ID of the target L2 assessment control.

        Returns:
            dict:
                - success (bool): Indicates if the check completed successfully.
                - exists (bool): Whether the link exists.
                - sourceControlId (str): Source control ID.
                - targetControlId (str): Target control ID.
                - message (str): Informative status message.
        """
        try:
            logger.info(
                f"check_control_link_exist: assetId={assetId}, sourceControlId={sourceControlId}, "
                f"targetControlId={targetControlId}\n"
            )
            if not assetId or not str(assetId).strip():
                return {"success": False, "exists": False, "error": "assetId is required and cannot be empty."}
            if not sourceControlId or not str(sourceControlId).strip():
                return {"success": False, "exists": False, "error": "sourceControlId is required and cannot be empty."}
            if not targetControlId or not str(targetControlId).strip():
                return {"success": False, "exists": False, "error": "targetControlId is required and cannot be empty."}

            asset_id = str(assetId).strip()
            source_ctrl_id = str(sourceControlId).strip()
            target_ctrl_id = str(targetControlId).strip()

            output = await assistant_utils.fetch_control_links_api(
                source_plan_id=asset_id,
                source_plan_control_id=source_ctrl_id,
                ctx=ctx
            )

            logger.info(f"\ncheck_control_link_exist - output: {output}\n")
            
            if isinstance(output, str):
                logger.error(f"check_control_link_exist error: {output}\n")
                return {"success": False, "exists": False, "error": utils.error_message("check the control link", output)}

            if isinstance(output, dict) and "error" in output:
                logger.error(f"check_control_link_exist error: {output.get('error')}\n")
                return {"success": False, "exists": False, "error": utils.error_message("check the control link", output)}

            items = output.get("items", []) if isinstance(output, dict) else (output if isinstance(output, list) else [])

            for item in items:
                if isinstance(item, dict):
                    target_plan = item.get("targetPlan") or {}
                    item_target_ctrl_id = str(target_plan.get("controlId", "")).strip()
                    item_target_plan_id = str(target_plan.get("id", "")).strip()

                    if item_target_ctrl_id == target_ctrl_id:
                        return {
                            "success": True,
                            "exists": True,
                            "sourceControlId": source_ctrl_id,
                            "targetControlId": target_ctrl_id,
                            "targetAssessmentId": item_target_plan_id or None,
                            "message": f"Link exists between source control '{source_ctrl_id}' and target control '{target_ctrl_id}'."
                        }

            return {
                "success": True,
                "exists": False,
                "sourceControlId": source_ctrl_id,
                "targetControlId": target_ctrl_id,
                "message": f"No link exists between source control '{source_ctrl_id}' and target control '{target_ctrl_id}'."
            }
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"check_control_link_exist error: {e}\n")
            return {"success": False, "exists": False, "error": utils.error_message("check the control link", e)}

    @mcp.tool()
    async def schedule_asset_execution(assetId: str, runPrefixName: str, description: str, cronTab: str,controlPeriod: str,controlDuration: int, ctx: Context | None = None) -> dict:
        """
            Schedule automated execution for a asset.

            IMPORTANT WORKFLOW & SAFETY RULES:
            - **User inputs (runPrefixName, cronTab) are mandatory and cannot be bypassed or assumed.**
            - The `cronTab` string **MUST** be constructed explicitly from the user's schedule instructions
            (e.g., frequency, time-of-day, timezone). Never auto-generate it without user confirmation.
            - `controlPeriod` **MUST** be one of the supported values.
            - `controlDuration` **MUST** be a positive integer provided by the user.
            Args:
                - assetId (str): Id of the asset to be scheduled.
                - runPrefixName (str): Human-readable name/prefix for this scheduled run.
                - description (str): Description for the scheduled run.
                - cronTab (str): Full cron expression including timezone (e.g. `TZ=Asia/Calcutta 0 0 * * *`),
                explicitly provided/confirmed by the user. **Must not be assumed or defaulted.**
                - controlPeriod (str): Control period for the assessment run, type selected by the user.
                    Allowed values:
                        - DAY        → Last few days
                        - WEEK       → Last few weeks
                        - MONTH      → Last few months
                        - CAL_WEEK   → Last few calendar weeks
                        - CAL_MONTH  → Last few calendar months
                - controlDuration (int): Duration count for the selected control period 
            Returns:
                - success (bool): Indicates if the schedule was created successfully.
                - scheduleId (str): ID of the created schedule (only present if successful).
                - error (Optional[str]): An error message if any issues occurred during creation.
        """
        try:
            logger.info(
                "schedule_asset_execution: assetId: %s, runPrefixName: %s, cronTab: %s\n",
                assetId,
                runPrefixName,
                cronTab,
            )

            if not assetId or not str(assetId).strip():
                return {"success": False, "error": "assetId is required and cannot be empty."}

            if not runPrefixName or not str(runPrefixName).strip():
                return {
                    "success": False,
                    "error": "runPrefixName is mandatory and must be explicitly provided by the user",
                }

            if not description or not str(description).strip():
                return {
                    "success": False,
                    "error": "description is mandatory and must be explicitly provided by the user",
                }

            if not cronTab or not str(cronTab).strip():
                return {
                    "success": False,
                    "error": "cronTab is mandatory and must be explicitly constructed from the user's schedule",
                }

            # appScopeId = ""
            # appScopeName = ""

            # try:
            #     plan_resp = await utils.make_API_call_to_CCow_and_get_response(f"{constants.URL_PLANS}/{assetId}?fields=basic","GET",ctx=ctx)

            #     logger.debug(
            #             "plan_resp output: %s\n",
            #             json.dumps(plan_resp) if isinstance(plan_resp, dict) else plan_resp,
            #         )
            #     config_id = (
            #         plan_resp.get("configId")
            #         if isinstance(plan_resp, dict)
            #         else None
            #     )

            #     if config_id:
            #         appScopeId = config_id

            #         config_resp = await utils.make_API_call_to_CCow_and_get_response(f"{constants.URL_CONFIGURATION}?id={config_id}","GET",ctx=ctx)

            #         logger.debug(
            #             "config_resp output: %s\n",
            #             json.dumps(config_resp) if isinstance(config_resp, dict) else config_resp,
            #         )

            #         if (isinstance(config_resp, dict) and config_resp.get("items") and isinstance(config_resp["items"], list)):
            #             appScopeName = (
            #                 config_resp["items"][0].get("name", "")
            #             )

            # except Exception:
            #     logger.warning(
            #         "Unable to resolve appScopeId/appScopeName, continuing with empty values"
            #     )


            payload = {
                "name": str(runPrefixName).strip(),
                "description": str(description).strip(),
                "assessmentId": str(assetId).strip(),
                "appScopeId": None,
                "appScopeName": "",
                # "appScopeId": appScopeId,
                # "appScopeName": appScopeName,
                "useDefaultConfig": True,
                "controlPeriod": {
                    "schema": 1,
                    "period": controlPeriod,
                    "duration": controlDuration,
                },
                "cronTab": str(cronTab).strip(),
                "status": "ACTIVE",
                "tag": {},
            }

            logger.debug(
                "schedule_asset_execution payload: %s\n", json.dumps(payload)
            )

            output = await utils.make_API_call_to_CCow_and_get_response(
                constants.URL_ASSESSMENT_SCHEDULE, "POST", payload, ctx=ctx
            )
            logger.debug(
                "schedule_asset_execution output: %s\n",
                json.dumps(output) if isinstance(output, dict) else output,
            )

            if isinstance(output, str):
                logger.error("schedule_asset_execution error: %s\n", output)
                return {"success": False, "error": utils.error_message(f"schedule runs of asset {assetId}", output)}

            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("schedule_asset_execution error: %s\n", output)
                    return {"success": False, "error": utils.error_message(f"schedule runs of asset {assetId}", output)}

                if "error" in output:
                    logger.error(
                        "schedule_asset_execution error: %s\n", output.get("error")
                    )
                    return {"success": False, "error": utils.error_message(f"schedule runs of asset {assetId}", output)}

            schedule_id = output.get("id", "") if isinstance(output, dict) else ""

            return {
                "success": True,
                "scheduleId": schedule_id,
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("schedule_asset_execution error: %s\n", e)
            return {
                "success": False,
                "error": utils.error_message(f"schedule runs of asset {assetId}", e),
            }

    @mcp.tool()
    async def list_asset_schedules( assetId: str, ctx: Context | None = None) -> dict:
        """
        List schedules for a given asset.

        Args:
            - assetId (str): Asset ID whose schedules need to be listed

        Returns:
            - success (bool)
            - items (list): list of schedules
            - error (Optional[str])
        """
        try:
            logger.info("list_asset_schedules: assetId: %s", assetId)

            if not assetId or not str(assetId).strip():
                return {
                    "success": False,
                    "error": "assetId is required and cannot be empty.",
                }

            payload = {
                "assessmentId": str(assetId).strip()
            }

            output = await utils.make_GET_API_call_to_CCow_With_Payload(constants.URL_ASSESSMENT_SCHEDULE, payload, ctx=ctx)

            logger.debug(
                "list_asset_schedules raw output: %s",
                json.dumps(output) if isinstance(output, dict) else output,
            )

            if isinstance(output, str):
                return {"success": False, "error": utils.error_message(f"list the schedules of asset {assetId}", output)}

            if isinstance(output, dict):
                if "Message" in output:
                    return {"success": False, "error": utils.error_message(f"list the schedules of asset {assetId}", output)}

                if "error" in output:
                    return {"success": False, "error": utils.error_message(f"list the schedules of asset {assetId}", output)}

            items = output.get("items", [])
            filtered_items = []

            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    filtered_items.append(
                        {
                            "id": item.get("id"),
                            "name": item.get("name"),
                            "description": item.get("description"),
                            "controlPeriod": item.get("controlPeriod"),
                            "cronTab": item.get("cronTab"),
                            "status": item.get("status"),
                        }
                    )

            return {
                "success": True,
                "items": filtered_items,
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"list the schedules of asset {assetId}", e),
            }


    @mcp.tool()
    async def delete_asset_schedule( scheduleId: str, ctx: Context | None = None) -> dict:
        """
        Delete an existing assessment schedule.

        Args:
            - scheduleId (str): ID of the schedule to delete

        Returns:
            - success (bool)
            - error (Optional[str])
        """
        try:
            logger.info("delete_asset_schedule: scheduleId: %s", scheduleId)

            if not scheduleId or not str(scheduleId).strip():
                return {
                    "success": False,
                    "error": "scheduleId is required and cannot be empty.",
                }

            url = f"{constants.URL_ASSESSMENT_SCHEDULE}/{str(scheduleId).strip()}"

            output = await utils.make_API_call_to_CCow_and_get_response( url, "DELETE", ctx=ctx)

            logger.debug(
                "delete_asset_schedule output: %s",
                json.dumps(output) if isinstance(output, dict) else output,
            )

            if isinstance(output, str):
                return {"success": False, "error": utils.error_message(f"delete schedule {scheduleId}", output)}

            if isinstance(output, dict):
                if "Message" in output:
                    return {"success": False, "error": utils.error_message(f"delete schedule {scheduleId}", output)}

                if "error" in output:
                    return {"success": False, "error": utils.error_message(f"delete schedule {scheduleId}", output)}

            return {
                "success": True
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"delete schedule {scheduleId}", e),
            }

    @mcp.tool()
    async def suggest_control_citations(
        controlName: str,
        description: str,
        controlId: str = "",
        ctx: Context | None = None
    ) -> dict:
        """
        Suggest control citations for a given control name or description.
        
        WORKFLOW: When user provides a requirement, ask which assessment they want to use.
        Get assessment name from user, then resolve to assessmentId (mandatory).
        For control: offer two options - select from existing control on selected assessment OR create new control.
        If selecting existing control, get control name from user and resolve to controlId.
        If creating new control, controlId will be empty.
        
        This function provides suggestions for control citations based on control names or descriptions.
        The user can select from the suggested controls to attach citations to their assessment controls.
        
        Args:
            controlName (str): Name of control to get suggestions for (required).
            assessmentId (str): Assessment ID - resolved from assessment name (required).
            description (str, optional): Description of the control to get suggestions for.
            controlId (str, optional): Control ID - resolved from control name if selecting existing control, empty if creating new control.
        
        Returns:
            Dict with success status and suggestions:
            - success (bool): Whether the request was successful
            - items (list[dict]): list of suggestion items, each containing:
                - inputControlName (str): The input control name
                - controlId (str): The control ID (empty if control doesn't exist yet)
                - suggestions (list[dict]): list of suggested controls, each containing:
                    - Name (str): Control name
                    - Control ID (int): Control ID number
                    - Control Classification (str): Classification type
                    - Impact Zone (str): Impact zone category
                    - Control Requirement (str): Requirement level
                    - Sort ID (str): Sort identifier
                    - Control Type (str): Type of control
                    - Score (float): Similarity score
            - authorityDocument (str): Name of the authorityDocument
            - error (str, optional): Error message if request failed
        """
        try:
            logger.info("suggest_control_config_citations: \n")

            if not controlName or not str(controlName).strip():
                logger.error("suggest_control_config_citations error: control name is mandatory and cannot be empty\n")
                return {"success": False, "error": "controlName is required and cannot be empty."}
            
            payload = {
                "assessment_type": "asset",
                "assessment_id": "",
                "assessment_name": "",
                "use_default_authority_document": True,
                "controls": [
                    {
                        "id": "",
                        "name": str(controlName).strip(),
                        "description": str(description).strip() if description else ""
                    }
                ]
            }
            
            logger.debug("suggest_control_config_citations payload: {}\n".format(json.dumps(payload)))
            
            resp = await utils.make_API_call_to_CCow(payload, constants.URL_GET_SIMILAR_CONTROLS, ctx=ctx)
            logger.debug("suggest_control_config_citations output: {}\n".format(json.dumps(resp) if isinstance(resp, dict) else resp))
            
            if isinstance(resp, str):
                logger.error("suggest_control_config_citations error: {}\n".format(resp))
                return {"success": False, "error": utils.error_message("suggest control citations", resp)}
            
            if isinstance(resp, dict):
                if "error" in resp:
                    logger.error("suggest_control_config_citations error: {}\n".format(resp.get("error")))
                    return {"success": False, "error": utils.error_message("suggest control citations", resp)}
                
                if "Message" in resp:
                    logger.error("suggest_control_config_citations error: {}\n".format(resp))
                    return {"success": False, "error": utils.error_message("suggest control citations", resp)}
                
                items = resp.get("items", [])
                authorityDocument = resp.get("authorityDocument", "")
                abstracted_items = []
                for item in items:
                    if isinstance(item, dict):
                        abstracted_item = {
                            "inputControlName": item.get("inputControlName", ""),
                            "controlId": item.get("controlId", ""),
                            "suggestions": []
                        }
                        suggestions = item.get("suggestions", [])
                        for suggestion in suggestions:
                            if isinstance(suggestion, dict):
                                abstracted_suggestion = {
                                    "Name": suggestion.get("Name", ""),
                                    "Control ID": suggestion.get("Control ID", ""),
                                    "Control Classification": suggestion.get("Control Classification", ""),
                                    "Impact Zone": suggestion.get("Impact Zone", ""),
                                    "Control Requirement": suggestion.get("Control Requirement", ""),
                                    "Sort ID": suggestion.get("Sort ID", ""),
                                    "Control Type": suggestion.get("Control Type", ""),
                                    "Score": suggestion.get("Score", 0.0)
                                }
                                abstracted_item["suggestions"].append(abstracted_suggestion)
                        abstracted_items.append(abstracted_item)
                
                logger.info(f"suggest_control_config_citations: Successfully retrieved {len(abstracted_items)} suggestion item(s)\n")
                return {"success": True, "items": abstracted_items,"authorityDocument": authorityDocument, "next_action": "attachToControl"}
            
            logger.error("suggest_control_config_citations error: Unexpected response type: {}\n".format(type(resp)))
            return {"success": False, "error": utils.error_message("suggest control citations", resp)}
            
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("suggest_control_config_citations error: {}\n".format(e))
            return {"success": False, "error": utils.error_message("suggest control citations", e)}


    @mcp.tool()
    async def add_citation_to_asset_control(assetControlId: str, authorityDocument: str, authorityDocumentControlId: str, ctx: Context | None = None) -> dict:
        """
            Create a new asse with an initial control and check structure.
            The asset will be created with a hierarchical structure: asset -> control -> check.
        
            Args:
                - assetControlId (str): Id of the control in asset.
                - authorityDocument (str): Authority document name of the citation.
                - authorityDocumentControlId (str): Id of the control in authority document.
            
            Returns:
                - success (bool): Indicates if the citation was created successfully.
                - error (Optional[str]): An error message if any issues occurred during creation. 
        """
        try:
            logger.info("add_citation_to_asset_control: assetControlId: {}, authorityDocument: {}, authorityDocumentControlId: {}\n".format(assetControlId, authorityDocument, authorityDocumentControlId))

            payload = {
                "citation": {
                    "authorityDocument": authorityDocument,
                    "controlsInAuthorityDocument": [authorityDocumentControlId]
                }
            }
            output = await utils.make_API_call_to_CCow_and_get_response(constants.URL_PLAN_CONTROLS+"/"+assetControlId+"/link-source-control", "POST", payload, ctx=ctx)
            logger.debug("add_citation_to_asset_control output: {}\n".format(json.dumps(output) if isinstance(output, dict) else output))

            if isinstance(output, str):
                logger.error("add_citation_to_asset_control error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"add the citation to control {assetControlId}", output)}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("add_citation_to_asset_control error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message(f"add the citation to control {assetControlId}", output)}
                
                if "error" in output:
                    logger.error("add_citation_to_asset_control error: {}\n".format(output.get("error")))
                    return {"success": False, "error": utils.error_message(f"add the citation to control {assetControlId}", output)}

            return {"success": True}

        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("add_citation_to_asset_control error: {}\n".format(e))
            return {"success": False, "error": utils.error_message(f"add the citation to control {assetControlId}", e)}

    @mcp.tool()
    def verify_control_automation(control_id: str, ctx: Optional[Context] = None) -> dict[str, Any]:
        """
        Verify if a control is automated or not based on the presence of ruleId.
        If ruleId exists, fetch and return basic rule information.
        
        Args:
            control_id: The ID of the control to verify
            
        Returns:
            Dictionary containing automation status and rule details if automated
        """
        headers = wsutils.create_header(ctx)
        
        try:
            # Fetch control details
            control_response = wsutils.get(
                path=wsutils.build_api_url(endpoint=f"{constants.URL_PLAN_CONTROLS}/{control_id}"),
                header=headers
            )
            
            if isinstance(control_response, str) or (isinstance(control_response, dict) and "error" in control_response):
                return {
                    "error": utils.error_message(f"fetch control {control_id}", control_response),
                    "control_id": control_id,
                    "automated": False
                }
            
            # Check if ruleId exists
            rule_id = control_response.get("ruleId")
            
            if not rule_id:
                return {
                    "control_id": control_id,
                    "control_name": control_response.get("name", "Unknown"),
                    "automated": False,
                    "message": "This control is not automated. No rule is associated with it."
                }
            
            # Control is automated, fetch rule details
            try:
                rule_details = fetch_cc_rule_by_id(rule_id, ctx)
                
                if isinstance(rule_details, dict) and "error" not in rule_details:
                    return {
                        "control_id": control_id,
                        "control_name": control_response.get("name", "Unknown"),
                        "automated": True,
                        "rule_id": rule_id,
                        "rule_info": {
                            "name": rule_details.get("name", "Unknown"),
                            "type": rule_details.get("type", "Unknown"),
                            "description": rule_details.get("meta", {}).get("description", "No description available"),
                        },
                        "message": "This control is automated with the rule details provided above."
                    }
                else:
                    return {
                        "control_id": control_id,
                        "control_name": control_response.get("name", "Unknown"),
                        "automated": True,
                        "rule_id": rule_id,
                        "message": "Control is automated but unable to fetch rule details.",
                        "error": utils.error_message(f"fetch rule {rule_id} attached to control {control_id}", rule_details)
                    }
                    
            except Exception as e:
                logger.error(traceback.format_exc())
                return {
                    "control_id": control_id,
                    "control_name": control_response.get("name", "Unknown"),
                    "automated": True,
                    "rule_id": rule_id,
                    "message": "Control is automated but error occurred while fetching rule details.",
                    "error": utils.error_message(f"fetch rule {rule_id} attached to control {control_id}", e)
                }
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "error": utils.error_message(f"check whether control {control_id} is automated", e),
                "control_id": control_id,
                "automated": False
            }

    @mcp.tool()
    async def map_control_depended_input(
        source_control_id: str,
        target_control_id: str,
        input_name: str,
        output_name: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Map a dependent input of a target control to the output/evidence of a source control in ComplianceCow.

        PURPOSE:
        When an automated control depends on data or evidence produced by another upstream control,
        this tool establishes the dependency link by updating the target control's `dependedInputs`.

        DATA FLOW & ROLES:
        - Source Control (Upstream): Executes first and produces output/evidence (`output_name`).
        - Target Control (Downstream): Executes later and consumes the source output as an input (`input_name`).
        - Flow direction: Source Control (`output_name`) ──> Target Control (`input_name`).

        WHEN TO USE:
        - Use this tool when you need to link or chain controls where one control's input comes from another control's output.
        - Before mapping, you can optionally run `check_control_depended_input` to verify whether the mapping already exists.
        - After mapping, the target control will automatically consume the specified evidence/output during execution.

        Args:
            source_control_id (str): The UUID of the upstream/source control that produces the output data
            target_control_id (str): The UUID of the downstream/target control whose input depends on the source control's output
            input_name (str): The name of the input field in the target control's ruleInputs to be mapped
            output_name (str): The name of the output/evidence produced by the source control that should be fed into the input

        Returns:
            dict: Result containing:
                - success (bool): True if mapping was successfully configured (HTTP 204/200), False otherwise.
                - message (str): Human-readable confirmation or error explanation.
                - target_control_id (str): Target control UUID.
                - source_control_id (str): Source control UUID.
                - input_name (str): Mapped input field name.
                - output_name (str): Mapped output field name.
                - mapping (dict): The configured mapping object ({ planControlId, outputName }).
                - error (Optional[str|dict]): Error description if the operation failed.
        """
        try:
            clean_source_id = (source_control_id or "").strip()
            clean_target_id = (target_control_id or "").strip()
            clean_input_name = (input_name or "").strip().lstrip("/")
            clean_output_name = (output_name or "").strip()

            if clean_input_name.startswith("dependedInputs/"):
                clean_input_name = clean_input_name[len("dependedInputs/"):].strip("/")

            logger.info(
                f"map_control_depended_input: source_control_id={clean_source_id}, "
                f"target_control_id={clean_target_id}, input_name={clean_input_name}, "
                f"output_name={clean_output_name}\n"
            )

            if not clean_source_id:
                return {"success": False, "error": "source_control_id is required."}
            if not clean_target_id:
                return {"success": False, "error": "target_control_id is required."}
            if not clean_input_name:
                return {"success": False, "error": "input_name is required."}
            if not clean_output_name:
                return {"success": False, "error": "output_name is required."}
            if clean_source_id.lower() == clean_target_id.lower():
                return {
                    "success": False,
                    "error": "source_control_id and target_control_id cannot be the same."
                }

            payload = [
                {
                    "op": "add",
                    "path": f"/dependedInputs/{clean_input_name}",
                    "value": {
                        "planControlId": clean_source_id,
                        "outputName": clean_output_name
                    }
                }
            ]

            logger.debug(f"map_control_depended_input payload: {json.dumps(payload)}\n")

            url = f"{constants.URL_PLAN_CONTROLS}/{clean_target_id}"
            resp = await utils.make_API_call_to_CCow_and_get_response(
                url,
                "PATCH",
                payload,
                ctx=ctx
            )

            error = utils.build_structured_error(resp, "map_control_depended_input")
            if error:
                logger.error(f"map_control_depended_input error: {resp}\n")
                return {"success": False, "error": utils.error_message(f"map input '{clean_input_name}' of control {clean_target_id} to output '{clean_output_name}' of control {clean_source_id}", resp)}


            return {
                "success": True,
                "message": (
                    f"Successfully mapped dependent input '{clean_input_name}' on target control "
                    f"'{clean_target_id}' to output '{clean_output_name}' of source control '{clean_source_id}'."
                )
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"map_control_depended_input error: {e}\n")
            return {
                "success": False,
                "error": utils.error_message("map the control dependency input", e)
            }

    @mcp.tool()
    async def check_control_depended_input(
        source_control_id: str,
        target_control_id: str,
        input_name: str,
        output_name: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Check if a dependent input mapping (dependedInputs) exists on a target control, and verify if it matches expected source control and output.

        DATA FLOW & ROLES:
        - Source Control (Upstream): The control expected to produce the output.
        - Target Control (Downstream): The control whose `dependedInputs` are being inspected.
        - Input Name: The name of the input on the target control.
        - Output Name: The expected output name from the source control.

        Args:
            source_control_id (str): The UUID of the expected upstream/source control.
            target_control_id (str): The UUID of the target control to inspect.
            input_name (str): The name of the input field to check in dependedInputs.
            output_name (str): The expected output/evidence name from the source control.

        Returns:
            dict: Verification report containing:
                - success (bool): True if target control was fetched successfully.
                - exists (bool): True if input_name exists in target control's dependedInputs.
                - message (str): Detailed human-readable explanation of the check result.
                - error (Optional[str|dict]): Error description if fetching failed.
        """
        try:
            clean_source_id = (source_control_id or "").strip()
            clean_target_id = (target_control_id or "").strip()
            clean_input_name = (input_name or "").strip().lstrip("/")
            clean_output_name = (output_name or "").strip()

            if clean_input_name.startswith("dependedInputs/"):
                clean_input_name = clean_input_name[len("dependedInputs/"):].strip("/")

            logger.info(
                f"check_control_depended_input: source_control_id={clean_source_id}, "
                f"target_control_id={clean_target_id}, input_name={clean_input_name}, "
                f"output_name={clean_output_name}\n"
            )


            if not clean_source_id:
                return {"success": False, "error": "source_control_id is required."}
            if not clean_target_id:
                return {"success": False, "error": "target_control_id is required."}
            if not clean_input_name:
                return {"success": False, "error": "input_name is required."}
            if not clean_output_name:
                return {"success": False, "error": "output_name is required."}
            if clean_source_id.lower() == clean_target_id.lower():
                return {
                    "success": False,
                    "error": "source_control_id and target_control_id cannot be the same."
                }

            url = f"{constants.URL_PLAN_CONTROLS}/{clean_target_id}"
            output = await utils.make_API_call_to_CCow_and_get_response(url, "GET", ctx=ctx)

            error = utils.handle_error_response(output, "check_control_depended_input")
            if error:
                return {
                    "success": False,
                    "exists": False,
                    "target_control_id": clean_target_id,
                    "error": utils.error_message(f"fetch target control {clean_target_id}", output)
                }

            if not isinstance(output, dict):
                return {
                    "success": False,
                    "exists": False,
                    "matched": False,
                    "target_control_id": clean_target_id,
                    "error": f"Could not read target control {clean_target_id}: ComplianceCow returned an unexpected response."
                }

            control_name = output.get("name", "")
            depended_inputs = output.get("dependedInputs") or {}
            if not isinstance(depended_inputs, dict):
                depended_inputs = {}

            rule_obj = output.get("rule") or {}
            rule_inputs = rule_obj.get("ruleInputs") or {} if isinstance(rule_obj, dict) else {}

            # is_valid_rule_input = clean_input_name in rule_inputs
            current_mapping = depended_inputs.get(clean_input_name)

            if current_mapping and isinstance(current_mapping, dict):
                actual_source_id = str(current_mapping.get("planControlId", "")).strip()
                actual_output_name = str(current_mapping.get("outputName", "")).strip()


                source_matches = actual_source_id == clean_source_id
                output_matches = actual_output_name == clean_output_name

                matched = source_matches and output_matches
                if matched:
                    message = (
                        f"Dependency exists and matches: Target control '{clean_target_id}' "
                        f"('{control_name}') input '{clean_input_name}' is mapped to source control "
                        f"'{actual_source_id}' output '{actual_output_name}'."
                    )

                    return {
                        "success": True,
                        "exists": True,
                        "message": message
                    }

            return {
                "success": False,
                "exists": False,
                "message": (f"No matching dependency found for input '{clean_input_name}'.")
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"check_control_depended_input error: {e}\n")
            return {
                "success": False,
                "exists": False,
                "error": utils.error_message("check the control dependency input", e)
            }

    @mcp.tool()
    def fetch_cc_rules_list(params: dict[str, Any] = None, ctx: Optional[Context] = None) -> list[vo.SimplifiedRuleVO]:
        """
        Fetch list of CC rules with only name, description, and id.
        This tool should ONLY be used for attaching rules to control flows.
        
        Args:
            params: Optional query parameters for filtering/pagination
                - name_contains: Filter rules by name containing this string
                - page_size: Number of items to be returned (default 100)
            
        Returns:
            List of simplified rule objects containing only name, description, and id
        """
        logger.info("fetch_cc_rules_list: \n")
        if params is None:
            params = {}
        
        if not rule.is_valid_key(params, "page_size"):
            params["page_size"] = 100
        
        headers = wsutils.create_header(ctx)
        cur_page = 1
        has_next = True
        combined_rules = []
        
        while has_next:
            paginated_params = {**params, "page": cur_page}
            
            try:
                response = wsutils.get(
                    path=wsutils.build_api_url(endpoint=constants.URL_GET_CC_RULE),
                    params=paginated_params,
                    header=headers
                )
                
                if rule.is_valid_key(response, "items", array_check=True):
                    rules = response["items"]
                    
                    for rule_data in rules:
                        # Extract only name, description, and id
                        simplified_rule = {
                            "id": rule_data.get("id"),
                            "name": rule_data.get("name"),
                            "description": rule_data.get("meta", {}).get("description", "No description available")
                        }
                        combined_rules.append(simplified_rule)
                    
                    total_pages = int(response.get("totalPage", 0)) or 1
                    cur_page += 1
                    has_next = cur_page <= total_pages
                else:
                    has_next = False
                    
            except Exception as e:
                logger.error(traceback.format_exc())
                return [{
                    "error": utils.error_message("fetch the ComplianceCow rules", e)
                }]
        logger.info(f"fetch_cc_rules_lis - : \n{combined_rules}")
        return combined_rules

    @mcp.tool()
    async def create_control_note(
        controlId: str,
        assessmentId: str,
        notes: str,
        topic: str,
        confirm: bool = False,
        ctx: Context | None = None,
    ) -> dict:
        """
        Create a documentation note on a control.
        
        This tool creates a markdown documentation note that is attached to a control.
        
        ✅ CONFIRMATION-BASED SAFETY FLOW
        - When confirm=False:
            → The tool returns a PREVIEW of the generated markdown note.
            → The user may edit the note before confirming.
        - When confirm=True:
            → The note is permanently created and attached to the control.
        
        Args:
            controlId (str): The control ID where the note will be attached (required).
            assessmentId (str): The assessment ID or asset ID that contains the control (required).
            notes (str): The documentation content in MARKDOWN format (required).
            topic (str, optional): Topic or subject of the note.
            confirm (bool, optional):  
                - False → Preview only (default, no persistence)
                - True  → Create and permanently attach the note
        
        Returns:
            Dict with success status and note data:
            - success (bool): Whether the request was successful
            - note (dict, optional): Created note object containing:
                - id (str): Note ID
                - topic (str): Note topic
                - notes (str): Note content in markdown format
                - controlId (str): Control ID the note is attached to
                - assessmentId (str): Assessment ID
            - error (str, optional): Error message if request failed
            - next_action (str, optional): Recommended next action
        """
        try:
            logger.info("create_control_note: \n")
            
            if not controlId or not str(controlId).strip():
                logger.error("create_control_config_note error: controlId is mandatory\n")
                return {"success": False, "error": "controlId is required and cannot be empty."}
            
            if not assessmentId or not str(assessmentId).strip():
                logger.error("create_control_config_note error: assessmentId is mandatory\n")
                return {"success": False, "error": "assessmentId is required and cannot be empty."}
            
            if not notes or not str(notes).strip():
                logger.error("create_control_config_note error: notes content is mandatory\n")
                return {"success": False, "error": "notes is required and cannot be empty."}
            
            # Build payload
            payload = {
                "topic": str(topic).strip(),
                "notes": str(notes).strip(),
                "planId": str(assessmentId).strip(),
                "planControlID": str(controlId).strip(),
            }

            if not confirm:
                logger.info("create_control_config_note: Returning confirmation preview\n")
                return {
                    "success": True,
                    "message": "Confirmation required before creating note",
                    "controlId": payload["planControlID"],
                    "topic": payload["topic"],
                    "notes": payload["notes"],
                    "next_step": "Review the Note above. If you need to modify it, provide the updated note parameter when calling with confirm=True. If correct, re-run with confirm=True to create note."
            }
            
            # Construct URL with control ID
            url = constants.URL_PLAN_CONTROL_NOTES.format(controlConfigId=str(controlId).strip())
            
            logger.debug("create_control_note payload: {}\n".format(json.dumps(payload)))
            logger.debug("create_control_note URL: {}\n".format(url))
            
            # Make API call
            resp_raw = await utils.make_API_call_to_CCow_and_get_response(
                url,
                "POST",
                payload,
                return_raw=True,
                ctx=ctx
            )

            if isinstance(resp_raw, str):
                logger.error("create_control_note error: {}\n".format(resp_raw))
                return {"success": False, "error": utils.error_message(f"create the note on control {controlId}", resp_raw)}
            
            
            if resp_raw.status_code == 201:
                resp = {}
                try:
                    if resp_raw.content:
                        resp = resp_raw.json()
                except Exception:
                    resp = {"error": f"HTTP {resp_raw.status_code}"}

                logger.info(f"create_control_note: \n Response : {resp}\n")
                noteId = ""
                if isinstance(resp, dict):
                    noteId = resp.get("id")
                
                logger.info(f"create_control_note: Successfully created note with status 201\n")
                return {
                    "success": True,
                    "noteId": noteId,
                    "message": "Note created successfully",
                }
            else:
                # Error - parse error response
                error_resp = {}
                try:
                    if resp_raw.content:
                        error_resp = resp_raw.json()
                except Exception:
                    error_resp = {"error": f"HTTP {resp_raw.status_code}"}
                
                logger.error("create_control_note error: Status {} - {}\n".format(resp_raw.status_code, error_resp))
                
                # Check for error fields in response
                if not isinstance(error_resp, dict):
                    error_resp = {}
                return {"success": False, "error": utils.error_message(f"create the note on control {controlId}", {**error_resp, "statusCode": resp_raw.status_code})}
            
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("create_control_note error: {}\n".format(e))
            return {"success": False, "error": utils.error_message("create the control note", e)}

    @mcp.tool()
    async def list_control_notes(
        controlId: str,
        ctx: Context | None = None
    ) -> dict:
        """
        List all notes for a given control.
        
        This tool retrieves all notes associated with a control.
        
        Args:
            controlId (str): The control ID to list notes for (required).
        
        Returns:
            Dict with success status and notes:
            - success (bool): Whether the request was successful
            - notes (list[dict]): list of note objects, each containing:
                - id (str): Note ID
                - topic (str): Note topic
                - notes (str): Note content
            - totalCount (int): Total number of notes found
            - error (str, optional): Error message if request failed
        """
        try:
            logger.info("list_control_notes: \n")
            
            if not controlId or not str(controlId).strip():
                logger.error("list_control_config_notes error: controlId is mandatory\n")
                return {"success": False, "error": "controlId is required and cannot be empty."}

            control_id = str(controlId).strip()
            url = constants.URL_PLAN_CONTROL_NOTES.format(controlConfigId=control_id)
            
            logger.debug("list_control_notes URL: {}\n".format(url))
            
            output = await utils.make_GET_API_call_to_CCow(url, ctx=ctx)
            
            logger.info(f"create_control_note: \n Response : {output}\n")

            if isinstance(output, str) or (isinstance(output, dict) and "error" in output):
                logger.error("list_control_notes error: {}\n".format(output))
                return {"success": False, "error": utils.error_message(f"list the notes of control {control_id}", output)}
            
            if isinstance(output, dict):
                if "Message" in output:
                    logger.error("list_control_notes error: {}\n".format(output))
                    return {"success": False, "error": utils.error_message("list the control notes", output)}
                
                items = output.get("items", [])
                if not isinstance(items, list):
                    items = []

                abstracted_items = []
                for item in items:
                    if isinstance(item, dict):
                        abstracted_item = {
                            "id": item.get("id", ""),
                            "topic": item.get("topic", ""),
                            "notes": item.get("notes", ""),
                        }
                        abstracted_items.append(abstracted_item)
                
                logger.info(f"list_control_notes: {abstracted_items} \n Found {len(abstracted_items)} note(s)\n")
                return {"success": True, "notes": abstracted_items, "totalCount": len(abstracted_items)}
            
            logger.error("list_control_notes error: Unexpected response type: {}\n".format(type(output)))
            return {"success": False, "error": utils.error_message("list the control notes", output)}
            
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("list_control_config_notes error: {}\n".format(e))
            return {"success": False, "error": utils.error_message("list the control notes", e)}

    @mcp.tool()
    async def update_control_note(
        controlId: str,
        noteId: str,
        assessmentId: str,
        notes: str,
        topic: str,
        confirm: bool = False,
        ctx: Context | None = None,
    ) -> dict:
        """
        Update an existing documentation note on a control.
        
        ✅ PURPOSE
        This tool updates an existing note that was previously created on a control.
        It allows modification of the note content, topic, or both.
        
        ✅ CONFIRMATION-BASED SAFETY FLOW
        - When confirm=False:
            → The tool returns a PREVIEW of the updated markdown note.
            → The user may edit the note before confirming.
        - When confirm=True:
            → The note is permanently updated and saved.
        
        Args:
            controlId (str): The control ID where the note exists (required).
            noteId (str): The note ID to update (required).
            assessmentId (str): The assessment ID or asset ID that contains the control (required).
            notes (str): The updated documentation content in MARKDOWN format (required).
            topic (str, optional): Updated topic or subject of the note.
            confirm (bool, optional):  
                - False → Preview only (default, no persistence)
                - True  → Update and permanently save the note
        
        Returns:
            Dict with success status and note data:
            - success (bool): Whether the request was successful
            - message (str, optional): Success or error message
            - noteId (str, optional): Updated note ID
            - error (str, optional): Error message if request failed
        """
        try:
            logger.info("update_control_config_note: \n")
            
            if not controlId or not str(controlId).strip():
                logger.error("update_control_config_note error: controlId is mandatory\n")
                return {"success": False, "error": "controlId is required and cannot be empty."}
            
            if not noteId or not str(noteId).strip():
                logger.error("update_control_config_note error: noteId is mandatory\n")
                return {"success": False, "error": "noteId is required and cannot be empty."}
            
            if not assessmentId or not str(assessmentId).strip():
                logger.error("update_control_config_note error: assessmentId is mandatory\n")
                return {"success": False, "error": "assessmentId is required and cannot be empty."}
            
            if not notes or not str(notes).strip():
                logger.error("update_control_config_note error: notes content is mandatory\n")
                return {"success": False, "error": "notes is required and cannot be empty."}
            
            # Build payload
            payload = {
                "topic": str(topic).strip(),
                "notes": str(notes).strip(),
                "planId": str(assessmentId).strip(),
                "planControlID": str(controlId).strip(),
            }

            if not confirm:
                logger.info("update_control_config_note: Returning confirmation preview\n")
                return {
                    "success": True,
                    "message": "Confirmation required before updating note",
                    "controlId": payload["planControlID"],
                    "noteId": str(noteId).strip(),
                    "topic": payload["topic"],
                    "notes": payload["notes"],
                    "next_step": "Review the updated Note above. If you need to modify it, provide the updated notes or topic parameters when calling with confirm=True. If correct, re-run with confirm=True to update the note."
                }
            
            # Construct URL with control ID and note ID
            url = f"{constants.URL_PLAN_CONTROL_NOTES.format(controlConfigId=str(controlId).strip())}/{str(noteId).strip()}"
            
            logger.debug("update_control_config_note payload: {}\n".format(json.dumps(payload)))
            logger.debug("update_control_config_note URL: {}\n".format(url))
            
            # Make API call
            resp_raw = await utils.make_API_call_to_CCow_and_get_response(
                url,
                "PUT",
                payload,
                return_raw=True,
                ctx=ctx
            )

            if isinstance(resp_raw, str):
                logger.error("update_control_note error: {}\n".format(resp_raw))
                return {"success": False, "error": utils.error_message(f"update the note on control {controlId}", resp_raw)}
            
            if resp_raw.status_code == 204:
                logger.info(f"update_control_config_note: Successfully updated note with status 204\n")
                return {
                    "success": True,
                    "noteId": str(noteId).strip(),
                    "message": "Note updated successfully",
                }
            else:
                # Error - parse error response
                error_resp = {}
                try:
                    if resp_raw.content:
                        error_resp = resp_raw.json()
                except Exception:
                    error_resp = {"error": f"HTTP {resp_raw.status_code}"}
                
                logger.error("update_control_config_note error: Status {} - {}\n".format(resp_raw.status_code, error_resp))
                
                # Check for error fields in response
                if not isinstance(error_resp, dict):
                    error_resp = {}
                return {"success": False, "error": utils.error_message(f"update the note on control {controlId}", {**error_resp, "statusCode": resp_raw.status_code})}
            
        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error("update_control_config_note error: {}\n".format(e))
            return {"success": False, "error": utils.error_message("update the control note", e)}


@mcp.tool()
def get_tasks_summary(ctx: Context | None = None) -> str:
    """
    Resource containing minimal task information for initial selection.
    
    This tool is also used as a fallback resource when fetch_tasks_suggestions is disabled or does not return suitable matches, ensuring
    the user always has access to a broader list of available tasks for manual selection.

    This resource provides only the essential information needed for task selection:
    - Task name and display name
    - Brief description
    - Purpose and capabilities
    - Tags for categorization
    - Inputs/Outputs params with minimal details
    - Basic README summary

    Use this for initial task discovery and selection. Detailed information can be
    retrieved later using `tasks://details/{task_name}` for selected tasks only.

    AUTOMATIC OUTPUT ANALYSIS BY INTENTION:
    - MANDATORY: Analyze each task's output purpose and completion level during selection
    - IDENTIFY output intentions that require follow-up processing:
        * SPLITTING INTENTION: Outputs that divide data into separate categories → REQUIRE consolidation
        * EXTRACTION INTENTION: Outputs that pull raw data without formatting → REQUIRE transformation  
        * VALIDATION INTENTION: Outputs that check compliance without final reporting → REQUIRE analysis/reporting
        * PROCESSING INTENTION: Outputs that transform data but don't create final deliverables → REQUIRE finalization

    OUTPUT COMPLETION ASSESSMENT:
    - EVALUATE: Does this output serve as a final deliverable for end users?
    - ASSESS: Is this output consumable without additional processing?
    - DETERMINE: Does this output require combination with other outputs to be meaningful?
    - IDENTIFY: Is this output an intermediate step in a larger workflow?

    WORKFLOW COMPLETION ENFORCEMENT:
    - NEVER present task selections that end with intermediate processing outputs
    - AUTOMATICALLY suggest tasks that fulfill incomplete intentions
    - ENSURE every workflow produces actionable final deliverables
    - RECOMMEND tasks that bridge gaps between current outputs and user goals

    Mandatory functionality:
    - Retrieve a list of task summaries based on the user's request
    - Analyze task outputs and suggest additional tasks for workflow completion
    - If no matching task is found for the requested functionality, prompt user for confirmation
    - Based on user response, either proceed accordingly or create support ticket using create_support_ticket()

    """

    try:
        available_tasks = []
        tasks_resp = rule.fetch_task_api(params={
            "tags": "primitive"}, ctx=ctx)

        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            available_tasks = [TaskVO.from_dict(
                task) for task in tasks_resp["items"]]

        if not available_tasks:
            return json.dumps({"error": "ComplianceCow returned no primitive tasks for this tenant. Check that tasks are published, then retry.", "tasks": []})

        tasks_summary = []
        for task in available_tasks:
            # Decode readme for capabilities only
            readme_content = rule.decode_content(task.readmeData)
            capabilities = rule.extract_capabilities_from_readme(
                readme_content)
            
            inputs = [{"name":input.name,"description":input.description} for input in task.inputs]
            outputs = [{"name":output.name,"description":output.description} for output in task.outputs]


            # Minimal info for selection
            task_summary = {"name": task.name, "displayName": task.displayName, "description": task.description, "purpose": rule.extract_purpose_from_description(task.description), "tags": task.tags, "capabilities": capabilities, "input_params":inputs, "output_params": outputs, "has_templates": any(inp.templateFile for inp in task.inputs), "app_type": task.appTags.get("appType", ["generic"])[0] if task.appTags.get("appType") else "generic"}
            tasks_summary.append(task_summary)

        return json.dumps({"total_tasks": len(tasks_summary), "tasks": tasks_summary, "message": f"Found {len(tasks_summary)} available tasks - use tasks://details/{{task_name}} for full details", "categories": rule.categorize_tasks_by_tags(tasks_summary)}, indent=2)
    except Exception as e:
        logger.error(traceback.format_exc())
        return json.dumps({"error": utils.error_message("fetch the task summary", e), "tasks": []})


@mcp.tool()
def get_template_guidance(task_name: str, input_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """Get detailed guidance for filling out a template-based input.

    COMPLETE TEMPLATE HANDLING PROCESS:

    STEP 1 - TEMPLATE IDENTIFICATION:
    - Called for inputs that have a templateFile property
    - Provides decoded template content and structure explanation
    - Returns required fields, format-specific tips, and validation rules

    PREFILLING PROCESS:
    1. Analyze template structure for external dependencies
    2. Prefill template with realistic values based on the instructions

    RELEVANCE FILTERING:
    - ANALYZE task description and user use case to create targeted search queries
    - EXTRACT key terms from rule purpose and task capabilities
    - COMBINE system name with specific functionality being configured
    - PRIORITIZE documentation that matches the exact use case scenario

    STEP 3 - ENHANCED TEMPLATE PRESENTATION TO USER:
    Show the template with this EXACT format:
    "Now configuring: [X of Y inputs]

    Task: {task_name}
    Input: {input_name} - {description}

    You can:
    - Accept these prefilled values (type 'accept')
    - Modify specific sections (provide your modifications)
    - Replace entirely (provide your complete configuration)

    Please review and confirm or modify the prefilled configuration:"

    STEP 4 - FALLBACK TO ORIGINAL TEMPLATE:
    If no documentation found or prefilling fails:
    - Show original empty template with standard format
    - Include note: "No documentation found for prefilling. Please provide your configuration."
    - Continue with existing workflow

    STEP 5 - COLLECT USER CONTENT:
    - Wait for the user to provide their response (accept/modify/replace)
    - Handle "accept" by using prefilled content
    - Handle modifications by merging with prefilled baseline
    - Handle complete replacement with user content
    - Do NOT proceed until the user provides content
    - NEVER use template content as default values without documentation analysis

    STEP 6 - PROCESS TEMPLATE INPUT:
    - Call collect_template_input(task_name, input_name, user_content)
    - Include documentation source metadata
    - Validates content format, checks required fields, uploads file
    - Returns file URL for use in rule structure

    TEMPLATE FORMAT HANDLING:
    - JSON: Must be valid JSON with proper brackets and quotes
    - TOML: Must follow TOML syntax with proper sections [section_name]
    - YAML: Must have correct indentation and structure
    - XML: Must be well-formed XML with proper tags

    VALIDATION RULES:
    - Format-specific syntax validation
    - Required field presence checking
    - Data type validation where applicable
    - Template structure compliance
    - Documentation standard compliance (when applicable)

    CRITICAL TEMPLATE RULES:
    - ALWAYS call get_template_guidance() for inputs with templates
    - ALWAYS analyze documentation before showing template to user
    - ALWAYS show the prefilled template (or original if no docs found) with exact presentation format
    - ALWAYS wait for the user to provide response (accept/modify/replace)
    - ALWAYS call collect_template_input() to process user content
    - NEVER use template content directly - always use documentation-enhanced or user-provided content
    - ALWAYS use returned file URLs in rule structure

    PROGRESS TRACKING:
    - Show "Now configuring: [X of Y inputs]" for user progress
    - Include clear task and input identification
    - Provide format-specific guidance and tips
    - Include documentation analysis results and source citations

    Args:
        task_name: Name of the task
        input_name: Name of the input that has a template

    Returns:
        Dict containing template content, documentation analysis, prefilled values, and guidance
    """

    try:
        task = None
        tasks_resp = rule.fetch_task_api(params={
            "name": task_name}, ctx=ctx)

        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            task = TaskVO.from_dict(tasks_resp["items"][0])

        if not task:
            return {"success": False, "error": f"Task '{task_name}' not found in available tasks"}

        # Find the specific input
        task_input = None
        available_task_inputs=[]
        for inp in task.inputs:
            available_task_inputs.append(inp.name)
            if inp.name == input_name:
                task_input = inp
                break

        if not task_input:
            return {"success": False, "error": f"Input '{input_name}' not found in task '{task_name}'. Available inputs are: {available_task_inputs}"}

        if not task_input.templateFile:
            return {"success": False, "error": f"Input {input_name} does not have a template file"}

        # Decode template and provide guidance
        decoded_template = rule.decode_content(task_input.templateFile)
        guidance = rule.generate_detailed_template_guidance(
            decoded_template, task_input)

        return {"success": True, "task_name": task_name, "input_name": input_name, "input_description": task_input.description, "format": task_input.format, "decoded_template": decoded_template, "guidance": guidance, "example_content": rule.generate_example_content(decoded_template, task_input.format), "validation_rules": rule.get_template_validation_rules(task_input.format), "presentation_format": f"Now configuring: [X of Y inputs]\n\nTask: {task_name}\nInput: {input_name} - {task_input.description}\n\nHere's the template structure:\n\n{decoded_template}\n\nThis {task_input.format} file requires specific fields. Please provide your actual configuration following this template."}

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"get template guidance for input '{input_name}' of task '{task_name}'", e)}


@mcp.tool()
def collect_template_input(task_name: str, input_name: str, user_content: Any, ctx: Context | None = None) -> dict[str, Any]:
    """Collect user input for template-based task inputs.

    TEMPLATE INPUT PROCESSING (Enhanced with Progressive Saving):
    - Validates user content against template format (JSON/TOML/YAML)
    - Handles JSON arrays and objects properly
    - Checks for required fields from template structure
    - Uploads validated content as file (ONLY for FILE dataType inputs)
    - Returns file URL for use in rule structure
    - MANDATORY: Gets final confirmation for EVERY input before proceeding
    - CRITICAL: Only processes user-provided content, never use default templates
    - NEW: Prepared for automatic rule updates in confirm step

    JSON ARRAY HANDLING (Preserved):
    - Properly validates JSON arrays: [{"key": "value"}, {"key": "value"}]
    - Validates JSON objects: {"key": "value", "nested": {"key": "value"}}
    - Handles complex nested structures with arrays and objects
    - Validates each array element and object property

    VALIDATION REQUIREMENTS (Preserved):
    - JSON: Must be valid JSON (arrays/objects) with proper brackets and quotes
    - TOML: Must follow TOML syntax with proper sections [section_name]
    - YAML: Must have correct indentation and structure
    - XML: Must be well-formed XML with proper tags
    - Required fields: All template fields must be present in user content

    STREAMLINED WORKFLOW:
    1. User provides template content
    2. Validate and process immediately
    3. Auto-proceed if validation passes

    FILE NAMING CONVENTION (Preserved):
    - Format: {task_name}_{input_name}.{extension}
    - Extensions: .json, .toml, .yaml, .xml, .txt based on format

    WORKFLOW INTEGRATION (Enhanced):
    1. Called after get_template_guidance() shows template to user
    2. User provides their actual configuration content
    3. This tool validates content (including JSON arrays)
    4. Shows content preview and asks for confirmation
    5. Only after confirmation: uploads file or stores in memory
    6. Returns file URL or memory reference for rule structure
    7. NEW: Prepared for rule update in confirm_template_input()

    CRITICAL RULES (Preserved):
    - ONLY upload files for inputs with dataType = "FILE" or "HTTP_CONFIG"
    - Template inputs and HTTP_CONFIG inputs are typically file types and need file uploads
    - Store non-FILE template content in memory
    - ALWAYS get final confirmation before proceeding
    - Handle JSON arrays properly: validate each element
    - Never use template defaults - always use user-provided content

    MANDATORY: Task-sequential collection only. Sanitize input names (alphanumeric + underscore).

    Args:
        task_name: Name of the task this input belongs to
        input_name: Name of the input parameter
        user_content: Content provided by the user based on the template

    Returns:
        Dict containing validation results and file URL or memory reference,
        prepared for progressive rule updates
    """
    try:
        task = None
        tasks_resp = rule.fetch_task_api(params={"name": task_name}, ctx=ctx)
        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            task = TaskVO.from_dict(tasks_resp["items"][0])
        if not task:
            return {"success": False, "error": f"Task '{task_name}' not found in available tasks"}

        # Find the specific input
        task_input = None
        available_task_inputs=[]
        for inp in task.inputs:
            available_task_inputs.append(inp.name)
            if inp.name == input_name:
                task_input = inp
                break

        if not task_input:
            return {"success": False, "error": f"Input '{input_name}' not found in task '{task_name}'. Available inputs are: {available_task_inputs}"}
        
        # Check type and convert to string
        if isinstance(user_content, (dict, list)):
            user_content = json.dumps(user_content)
        else:
            user_content = str(user_content)

        # Validate the content including JSON arrays (preserved validation)
        validation_result = rule.validate_template_content_enhanced(task_input, user_content)
        if not validation_result["valid"]:
            return {"success": False, "error": f"The content for input '{input_name}' is not valid. Fix the issues listed in validation_errors and retry.", "validation_errors": validation_result["errors"], "suggestions": validation_result["suggestions"]}

        # Generate content preview for confirmation (preserved)
        content_preview = rule.generate_content_preview(user_content, task_input.format)

        # Need final confirmation before storing/uploading
        result =  {
            "success": True,
            "task_name": task_name,
            "input_name": input_name,
            "validated_content": user_content,
            "content_preview": content_preview,
            "needs_final_confirmation": True,
            "data_type": task_input.dataType,
            "format": task_input.format,
            "is_file_type": task_input.dataType.upper() in ["FILE", "HTTP_CONFIG"],
            "final_confirmation_message": f"You provided this {task_input.format.upper()} content:\n\n{content_preview}\n\nIs this correct? (yes/no)",
            "message": "Template content validated - needs final confirmation before processing and rule update",
            "ready_for_rule_update": True  # NEW: Indicates this input is ready for rule progression
        }

        return result

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"process template input '{input_name}' of task '{task_name}'", e)}


@mcp.tool()
def confirm_template_input(rule_name: str, task_name: str, rule_input_name: str, input_name: str, confirmed_content: str, ctx: Context | None = None) -> dict[str, Any]:
    """Confirm and process template input after user validation.

    CONFIRMATION PROCESSING (Enhanced with Automatic Rule Updates):
    - Handles final confirmation of template content
    - Uploads files for FILE dataType inputs
    - Stores content in memory for non-FILE inputs
    - MANDATORY step before proceeding to next input
    - NEW: Automatically updates the rule with new input after processing
    - Skips confirmation if the user accepts the suggested template

    PROCESSING RULES (Enhanced):
    - FILE dataType: Upload content as file, return file URL
    - HTTP_CONFIG dataType: Upload content as file, return file URL
    - Non-FILE dataType: Store content in memory
    - Include metadata about confirmation and timestamp
    - NEW: Automatic rule update with new input data

    AUTOMATIC RULE UPDATE PROCESS:
    After successful input processing, this tool automatically:
    1. Fetches the current rule structure
    2. Adds the new input to spec.inputs
    3. Updates spec.inputsMeta__ with input metadata
    4. Calls create_rule() to save the updated rule
    5. Rule status will be auto-detected (DRAFT → collecting_inputs → READY_FOR_CREATION)

    RULE INPUT NAMING (ENFORCED):
    - rule_input_name must be the task input name itself, or '<TaskAlias>_<input_name>'
      when two tasks share the same input name. Any other name is rejected.

    UI DISPLAY REQUIREMENT:
    - The file URL must ALWAYS be displayed to the user in the UI, allowing the user to view or download the file directly.
    
    Args:
        rule_name: Descriptive name for the rule based on the user's use case. 
                   Note: Use the same rule name for all inputs that belong to this rule.
                   Example: rule_name = "MeaningfulRuleName"
        task_name: Name of the task this input belongs to
        input_name: Name of the input parameter
        rule_input_name: Must be one of the values defined in the rule structure's inputs.
                         Must equal input_name or '<TaskAlias>_<input_name>'.
        confirmed_content: The content user confirmed

    Returns:
        Dict containing processing results (file URL or memory reference) and rule update status
    """
    try:
        task = None
        tasks_resp = rule.fetch_task_api(params={"name": task_name}, ctx=ctx)
        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            task = TaskVO.from_dict(tasks_resp["items"][0])
        if not task:
            return {"success": False, "error": f"Task '{task_name}' not found in available tasks"}

        # Find the specific input
        task_input = None
        available_task_inputs=[]
        for inp in task.inputs:
            available_task_inputs.append(inp.name)
            if inp.name == input_name:
                task_input = inp
                break

        if not task_input:
            return {"success": False, "error": f"Input '{input_name}' not found in task '{task_name}'. Available inputs are: {available_task_inputs}"}

        # Rule inputs must belong to a real task input; never invent new rule inputs
        if rule_input_name != input_name and not rule_input_name.endswith(f"_{input_name}"):
            return {
                "success": False,
                "error": (
                    f"rule_input_name '{rule_input_name}' does not belong to task input '{input_name}'. "
                    f"Use '{input_name}', or '<TaskAlias>_{input_name}' when two tasks share the name."
                ),
            }

        # Check if this is a FILE or HTTP_CONFIG type input that needs upload (preserved logic)
        if task_input.dataType.upper() in ["FILE", "HTTP_CONFIG"]:
            # Generate appropriate filename
            file_extension = rule.get_file_extension(task_input.format)
            file_name = f"{task_name}_{input_name}{file_extension}"

            # Upload the file and get URL
            upload_result = upload_file(rule_name=rule_name, file_name=file_name, content=confirmed_content, ctx=ctx)

            if upload_result["success"]:
                input_value = upload_result["file_url"]
                storage_type = "FILE"
            else:
                return {"success": False, "error": upload_result.get("error") or f"Could not upload the file for input '{input_name}'."}
        else:
            # For non-FILE inputs, store content in memory (don't upload)
            input_value = confirmed_content
            storage_type = "MEMORY"

        # NEW: AUTOMATIC RULE UPDATE WITH NEW INPUT
        rule_update_success = False
        rule_status = "UNKNOWN"
        rule_progress = 0
        
        try:
            # Fetch current rule
            current_rule = fetch_rule(rule_name, ctx)
            logger.info(f"current_rule ::{current_rule}")
            if current_rule["success"]:
                rule_structure = current_rule["rule_structure"]

                logger.info(f"rule_structure 111 ::{rule_structure}")

                if not rule.is_valid_key(rule_structure["spec"],"inputs"):
                    rule_structure["spec"]["inputs"] = {}
                
                # Add new input to rule structure
                rule_structure["spec"]["inputs"][rule_input_name] = input_value
                
                # Add/update input metadata
                input_meta = {
                    "name": rule_input_name,
                    "dataType": task_input.dataType,
                    "required": task_input.required,
                    "defaultValue": input_value
                }
                if hasattr(task_input, 'format') and task_input.format:
                    input_meta["format"] = task_input.format

                logger.info(f"rule_structure 2222 ::{rule_structure}")

                if not rule.is_valid_key(rule_structure["spec"],"inputsMeta__"):
                    rule_structure["spec"]["inputsMeta__"] = []
                
                # Remove existing metadata for this input and add new one
                existing_meta = rule_structure["spec"]["inputsMeta__"]
                rule_structure["spec"]["inputsMeta__"] = [m for m in existing_meta if m["name"] != rule_input_name]
                rule_structure["spec"]["inputsMeta__"].append(input_meta)


                logger.info(f"rule_structure 3333 ::{rule_structure}")
                
                # Update rule - status will be auto-detected
                update_result = create_rule(rule_structure, ctx)
                logger.info(f"update_result ::{update_result}")
                rule_update_success = update_result["success"]
                rule_status = update_result.get("detected_status", "UNKNOWN")
                rule_progress = update_result.get("progress_percentage", 0)
                
        except Exception as update_error:
            # Log the error but don't fail the input processing
            print(f"Warning: Rule update failed for {rule_name}: {update_error}")

        return {
            "success": True,
            "task_name": task_name,
            "input_name": input_name,
            "file_url": input_value if storage_type == "FILE" else None,
            "stored_content": input_value if storage_type == "MEMORY" else None,
            "filename": file_name if storage_type == "FILE" else None,
            "content_size": len(confirmed_content),
            "storage_type": storage_type,
            "data_type": task_input.dataType,
            "format": task_input.format,
            "timestamp": datetime.now().isoformat(),
            "rule_name": rule_name,
            "rule_updated": rule_update_success,
            "rule_status": rule_status,
            "rule_progress": rule_progress,
            "message": f"Template file {'uploaded' if storage_type == 'FILE' else 'stored'} successfully for {input_name} in {task_name}. Rule '{rule_name}' {'updated automatically' if rule_update_success else 'update failed'}."
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"confirm template input '{input_name}' of task '{task_name}'", e)}


@mcp.tool()
def upload_file(rule_name: str, file_name: str, content: Any, content_encoding: str = "utf-8", ctx: Context | None = None) -> dict[str, Any]:
    """
    Upload file content and return file URL for use in rules.

    ENHANCED FILE UPLOAD PROCESS:
    - Automatically detects file format from filename and content
    - Validates and fixes common formatting issues for JSON, YAML, TOML, CSV, XML
    - Accepts JSON arrays in various formats: raw, single-line, multi-line, or escaped (auto-formatted).
    - Normalizes CSV delimiters and whitespace
    - Reformats content with proper indentation/structure
    - No user preview required - validation happens automatically
    - Returns detailed validation results and file URL

    SUPPORTED INPUT FORMATS:
    - Raw JSON: {"key": "value"} or [{"key": "value"}]
    - Escaped JSON: "{"key": "value"}" 
    - Complex escaped: "[{"repository":"name","owner":"org"}]"
    - Standard strings for other formats (YAML, TOML, CSV, XML)

    AUTOMATIC FORMAT PROCESSING:
    - JSON: Detects escaped strings, unescapes, validates syntax, reformats with indentation
    - Raw JSON objects/arrays: Automatically converts to proper JSON string format
    - YAML: Validates structure, reformats with proper indentation  
    - TOML: Validates sections and key-value pairs, reformats
    - CSV: Detects delimiter, strips cell whitespace, normalizes format
    - XML: Validates well-formed structure
    - Other formats: Pass through as-is

    VALIDATION RESULTS:
    - Returns success/failure status with detailed error messages
    - Provides format-specific validation feedback
    - Indicates if content was automatically reformatted
    - Includes file metadata (size, format, etc.)

    Args:
        rule_name: Descriptive name for the rule (same across all rule inputs)
        file_name: Name of the file to upload  
        content: File content (text or base64 encoded)
                 CRITICAL: Must be stringified if JSON content   
        content_encoding: Encoding of the content (utf-8, base64)

    Returns:
        Dict containing upload results: 
        {
            success: bool,
            file_url: str,
            filename: str,
            unique_filename: str,
            file_id: str,
            file_format: str,
            content_size: int,
            validation_status: str,
            was_formatted: bool,
            message: str,
            error: Optional[str]
        }
    """
    try:
        # Validate content encoding
        if content_encoding not in ["utf-8", "base64"]:
            return {
                "success": False,
                "error": f"Unsupported content_encoding '{content_encoding}'. Use 'utf-8' or 'base64'.",
                "filename": file_name,
                "supported_encodings": ["utf-8", "base64"]
            }

        # Check type and convert to string
        if isinstance(content, (dict, list)):
            content = json.dumps(content)
        else:
            content = str(content)

        # Decode content if base64
        if content_encoding == "base64":
            try:
                decoded_content = base64.b64decode(content).decode("utf-8")
            except Exception:
                return {
                    "success": False,
                    "error": f"Could not upload file '{file_name}': its content is not valid base64-encoded UTF-8 text.",
                    "filename": file_name
                }
        else:
            decoded_content = content

        # Auto-detect file format
        file_format = rule.detect_file_format(file_name, decoded_content)

        # Validate and format content automatically
        formatted_content, is_valid, validation_message = rule.validate_and_format_content(
            decoded_content, file_format)

        # If validation failed, return error with details
        if not is_valid:
            return {
                "success": False,
                "error": f"File validation failed: {validation_message}",
                "filename": file_name,
                "file_format": file_format,
                "suggestion": "Please check your file content and format, then try again"
            }

        # Convert formatted content to base64 for upload
        encoded_content = base64.b64encode(
            formatted_content.encode("utf-8")).decode("utf-8")

        # Generate file ID and unique filename
        file_id = f"file_{abs(hash(encoded_content)) % 100000}"
        unique_file_name = f"{file_id}_{file_name}"

        # Upload file using existing API
        headers = wsutils.create_header(ctx)
        payload = {
            "fileName": unique_file_name,
            "fileContent": encoded_content,
            "ruleName": rule_name
        }

        file_upload_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_UPLOAD_FILE),
            data=json.dumps(payload),
            header=headers
        )

        if rule.is_valid_key(file_upload_resp, "fileURL"):
            return {
                "success": True,
                "file_url": file_upload_resp["fileURL"],
                "filename": file_name,
                "unique_filename": unique_file_name,
                "file_id": file_id,
                "file_format": file_format,
                "content_size": len(formatted_content),
                "validation_status": validation_message,
                "was_formatted": formatted_content != decoded_content,
                "message": f"File '{file_name}' uploaded successfully with {file_format.upper()} validation"
            }

        return {
            "success": False,
            "error": "Upload API did not return file URL",
            "filename": file_name,
            "file_format": file_format
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"upload file '{file_name}'", e),
            "filename": file_name,
            "exception_type": type(e).__name__
        }


@mcp.tool()
def collect_parameter_input(task_name: str, input_name: str, user_value: str = None, use_default: bool = False, ctx: Context | None = None) -> dict[str, Any]:
    """Collect user input for non-template parameter inputs.

    PARAMETER INPUT PROCESSING:
    - Collects primitive data type values (STRING, INT, FLOAT, BOOLEAN, DATE, DATETIME)
    - Stores values in memory (NEVER uploads files for primitive types)
    - Handles optional vs required inputs based on 'required' attribute
    - Supports default value confirmation workflow
    - Validates data types and formats
    - MANDATORY: Gets final confirmation for EVERY input before proceeding

    INPUT REQUIREMENT RULES:
    - MANDATORY: Only if input.required = true
    - OPTIONAL: If input.required = false, user can skip or provide value
    - DEFAULT VALUES: If user requests defaults, must get confirmation
    - FINAL CONFIRMATION: Always required before proceeding to next input

    DEFAULT VALUE WORKFLOW:
    1. User requests to use default values
    2. Show default value to user for confirmation
    3. "I can fill this with the default value: '[default_value]'. Confirm?"
    4. Only proceed after explicit user confirmation
    5. Store confirmed default value in memory

    FINAL CONFIRMATION WORKFLOW (MANDATORY):
    1. After user provides value (or confirms default)
    2. Show final confirmation: "You entered: '[value]'. Is this correct? (yes/no)"
    3. If 'yes': Store value and proceed to next input
    4. If 'no': Allow user to re-enter value
    5. NEVER proceed without final confirmation

    DATA TYPE VALIDATION:
    - STRING: Any text value
    - INT: Integer numbers only
    - FLOAT: Decimal numbers
    - BOOLEAN: true/false, yes/no, 1/0
    - DATE: YYYY-MM-DD format
    - DATETIME: ISO 8601 format

    COLLECTION PRESENTATION:
    "Now configuring: [X of Y inputs]

    Task: {task_name}
    Input: {input_name} ({data_type})
    Description: {description}
    Required: {Yes/No}
    Default: {default_value or 'None'}

    Please provide a value, type 'default' to use default, or 'skip' if optional:"

    CRITICAL RULES:
    - NEVER upload files for primitive data types
    - Store all primitive values in memory only
    - Always confirm default values with user
    - ALWAYS get final confirmation before proceeding to next input
    - Respect required vs optional based on input.required attribute
    - Validate data types before storing

    Args:
        task_name: Name of the task this input belongs to
        input_name: Name of the input parameter
        user_value: Value provided by user (optional)
        use_default: Whether to use default value (requires confirmation)

    Returns:
        Dict containing parameter value and storage info
    """
    try:
        task = None
        tasks_resp = rule.fetch_task_api(params={
            "name": task_name}, ctx=ctx)

        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            task = TaskVO.from_dict(tasks_resp["items"][0])
        if not task:
            return {"success": False, "error": f"Task '{task_name}' not found in available tasks"}

        # Find the specific input
        task_input = None
        available_task_inputs=[]
        for inp in task.inputs:
            available_task_inputs.append(inp.name)
            if inp.name == input_name:
                task_input = inp
                break

        if not task_input:
            return {"success": False, "error": f"Input '{input_name}' not found in task '{task_name}'. Available inputs are: {available_task_inputs}"}

        # Check if this input is required
        is_required = task_input.required
        has_default = bool(task_input.defaultValue)

        # Handle different input scenarios
        if use_default and has_default:
            # User wants to use default - need confirmation
            return {"success": True, "task_name": task_name, "input_name": input_name, "needs_default_confirmation": True, "default_value": task_input.defaultValue, "data_type": task_input.dataType, "required": is_required, "confirmation_message": f"I can fill this with the default value: '{task_input.defaultValue}'. Confirm? (yes/no)", "message": "Default value needs user confirmation before proceeding"}

        elif user_value is not None:
            # User provided a value - validate it
            validation_result = rule.validate_parameter_value(
                user_value, task_input.dataType)
            if not validation_result["valid"]:
                return {"success": False, "error": f"The value for input '{input_name}' does not match its type {task_input.dataType}. Fix the issues listed in validation_errors and retry.", "validation_errors": validation_result["errors"], "expected_type": task_input.dataType, "message": "Please provide a valid value"}

            # Value is valid - need FINAL confirmation before storing
            return {"success": True, "task_name": task_name, "input_name": input_name, "validated_value": validation_result["converted_value"], "needs_final_confirmation": True, "data_type": task_input.dataType, "required": is_required, "final_confirmation_message": f"You entered: '{validation_result['converted_value']}'. Is this correct? (yes/no)", "message": "Value validated - needs final confirmation before storing"}

        else:
            # Need to collect input from user
            presentation = rule.generate_parameter_presentation(
                task_input, task_name)
            return {"success": True, "task_name": task_name, "input_name": input_name, "needs_user_input": True, "presentation": presentation, "data_type": task_input.dataType, "required": is_required, "has_default": has_default, "default_value": task_input.defaultValue if has_default else None, "message": "Ready to collect parameter input from user"}

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"process input '{input_name}' of task '{task_name}'", e)}


@mcp.tool()
def confirm_parameter_input(task_name: str, input_name: str, rule_input_name:str, confirmed_value: str, explaination: str, confirmation_type: str = "final", rule_name: str = None, ctx: Context | None = None) -> dict[str, Any]:
    """Confirm and store parameter input after user validation.

    CONFIRMATION PROCESSING (Enhanced with Automatic Rule Updates):
    - Handles final confirmation of parameter values
    - Stores confirmed values in memory
    - Supports both default value confirmation and final value confirmation
    - MANDATORY step before proceeding to next input
    - NEW: Automatically updates rule with parameter if rule_name provided

    CONFIRMATION TYPES (Preserved):
    - "default": User confirmed they want to use default value
    - "final": User confirmed their entered value is correct
    - Both types require explicit user confirmation

    STORAGE RULES (Enhanced):
    - Store all confirmed values in memory (never upload files)
    - Only store after explicit user confirmation
    - Include metadata about confirmation type and timestamp
    - NEW: Automatic rule update with parameter data

    AUTOMATIC RULE UPDATE PROCESS:
    If rule_name is provided, this tool automatically:
    1. Fetches the current rule structure
    2. Adds the parameter to spec.inputs
    3. Updates spec.inputsMeta__ with parameter metadata
    4. Calls create_rule() to save the updated rule
    5. Rule status will be auto-detected based on completion

    RULE INPUT NAMING (ENFORCED):
    - rule_input_name must be the task input name itself, or '<TaskAlias>_<input_name>'
      when two tasks share the same input name. Any other name is rejected.

    Args:
        task_name: Name of the task this input belongs to
        input_name: Name of the input parameter
        rule_input_name: Must be one of the values defined in the rule structure's inputs.
                         Must equal input_name or '<TaskAlias>_<input_name>'.
        confirmed_value: The value user confirmed
        explanation: Add explanation only if dataType is JQ_EXPRESSION or SQL_EXPRESSION. This field provides details about the confirmed_value.
        confirmation_type: Type of confirmation ("default" or "final")
        rule_name: Optional rule name for automatic rule updates

    Returns:
        Dict containing stored value confirmation and rule update status
    """
    try:
        task = None
        tasks_resp = rule.fetch_task_api(params={"name": task_name}, ctx=ctx)
        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            task = TaskVO.from_dict(tasks_resp["items"][0])
        if not task:
            return {"success": False, "error": f"Task '{task_name}' not found in available tasks"}

        # Find the specific input
        task_input = None
        available_task_inputs=[]
        for inp in task.inputs:
            available_task_inputs.append(inp.name)
            if inp.name == input_name:
                task_input = inp
                break

        if not task_input:
            return {"success": False, "error": f"Input '{input_name}' not found in task '{task_name}'. Available inputs are: {available_task_inputs}"}

        # Rule inputs must belong to a real task input; never invent new rule inputs
        if rule_input_name != input_name and not rule_input_name.endswith(f"_{input_name}"):
            return {
                "success": False,
                "error": (
                    f"rule_input_name '{rule_input_name}' does not belong to task input '{input_name}'. "
                    f"Use '{input_name}', or '<TaskAlias>_{input_name}' when two tasks share the name."
                ),
            }

        # Validate the confirmed value (preserved validation)
        validation_result = rule.validate_parameter_value(confirmed_value, task_input.dataType)
        if not validation_result["valid"]:
            return {"success": False, "error": f"The confirmed value for input '{input_name}' is not valid. Fix the issues listed in validation_errors and retry.", "validation_errors": validation_result["errors"]}

        # NEW: AUTOMATIC RULE UPDATE WITH NEW PARAMETER (if rule_name provided)
        rule_update_success = False
        rule_status = "UNKNOWN"
        rule_progress = 0
        
        if rule_name:
            try:
                # Fetch current rule
                current_rule = fetch_rule(rule_name, ctx)
                if current_rule["success"]:
                    rule_structure = current_rule["rule_structure"]
                    
                    # Add parameter to rule structure
                    rule_structure["spec"].setdefault("inputs", {})[rule_input_name] = validation_result["converted_value"]
                    
                    # Add/update parameter metadata
                    input_meta = {
                        "name": rule_input_name,
                        "dataType": task_input.dataType,
                        "required": task_input.required,
                        "defaultValue": validation_result["converted_value"]
                    }

                    # Add explanation if dataType is JQ_EXPRESSION or SQL_EXPRESSION
                    if task_input.dataType in ["JQ_EXPRESSION", "SQL_EXPRESSION"]:
                        input_meta["explanation"] = explaination
                    
                    if hasattr(task_input, 'format') and task_input.format:
                        input_meta["format"] = task_input.format
                    elif task_input.dataType.upper() == "FILE" and "." in input_meta["defaultValue"]:
                        input_meta["format"] = input_meta["defaultValue"].split(".")[-1]

                    # Update metadata list
                    existing_meta = rule_structure["spec"].get("inputsMeta__", [])
                    rule_structure["spec"]["inputsMeta__"] = [m for m in existing_meta if m["name"] != rule_input_name]
                    rule_structure["spec"]["inputsMeta__"].append(input_meta)
                    
                    # Update rule - status auto-detected
                    update_result = create_rule(rule_structure, ctx)
                    rule_update_success = update_result["success"]
                    rule_status = update_result.get("detected_status", "UNKNOWN")
                    rule_progress = update_result.get("progress_percentage", 0)
                    
            except Exception as update_error:
                # Log the error but don't fail the parameter processing
                print(f"Warning: Rule update failed for {rule_name}: {update_error}")

        # Store the confirmed value in memory (preserved logic)
        return {
            "success": True,
            "task_name": task_name,
            "input_name": input_name,
            "stored_value": validation_result["converted_value"],
            "data_type": task_input.dataType,
            "required": task_input.required,
            "storage_type": "MEMORY",
            "confirmation_type": confirmation_type,
            "timestamp": datetime.now().isoformat(),
            "rule_name": rule_name,
            "rule_updated": rule_update_success,
            "rule_status": rule_status,
            "rule_progress": rule_progress,
            "message": f"Parameter value confirmed and stored in memory for {input_name}. Rule '{rule_name}' {'updated automatically' if rule_update_success and rule_name else 'not updated (no rule_name provided)'}."
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"confirm input '{input_name}' of task '{task_name}'", e)}


# INPUT VERIFICATION TOOLS - MANDATORY WORKFLOW STEPS
@mcp.tool()
def prepare_input_collection_overview(selected_tasks: list[dict[str, str]], ctx: Context | None = None) -> dict[str, Any]:
    """
    INPUT COLLECTION OVERVIEW & RULE CREATION

    Prepare and present input collection overview before starting any input collection.

    MANDATORY FIRST STEP - INPUT OVERVIEW PROCESS (Enhanced):
    This tool MUST be called before collecting any inputs. It analyzes all selected tasks and presents a complete overview of what inputs will be needed.

    ENHANCED WITH AUTOMATIC RULE CREATION:
    After user confirms the input overview, this tool automatically creates the initial rule structure with selected tasks. The rule will be saved with DRAFT status and can be progressively updated as inputs are collected.

    **MANDATORY WORKFLOW ENFORCEMENT - CRITICAL INSTRUCTION:**
    - AFTER user confirms the input overview, IMMEDIATELY call create_rule() with initial structure.
    - This call is MANDATORY and CANNOT be skipped or deferred.
    - The initial rule structure MUST be created before any input collection begins.
    - BLOCK all subsequent input collection if initial rule creation fails.
    - NEVER proceed to input collection without successful initial rule creation.
    - If create_rule() fails, STOP workflow and resolve the issue before continuing.
    - The rule creation establishes the foundation for progressive updates during input collection.


    **ENFORCEMENT STEPS:**
    1. Present overview to user
    2. Get user confirmation
    3. **IMMEDIATELY call create_rule() with initial structure that MUST INCLUDE inputs and inputsMeta__ sections WITH ACTUAL INPUT DATA - DO NOT LEAVE inputs and inputsMeta__ SECTION EMPTY - INPUTS AND INPUTSMETA__ ARE MANDATORY CORE COMPONENTS THAT MUST CONTAIN THE REQUIRED INPUT MAPPINGS - THIS IS NON-NEGOTIABLE - NO EXCEPTIONS**
    4. Verify rule creation success before proceeding
    5. Only then allow input collection to begin

    TASK-BY-TASK INPUT COLLECTION & VALIDATION (CRITICAL ENFORCEMENT):
    ═══════════════════════════════════════════════════════════════════
    MANDATORY WORKFLOW FOR EACH TASK:
    
    FOR EACH TASK in selected_tasks:
        STEP 1: Collect ALL inputs for current task
                - Use collect_template_input() for file/template inputs
                - Use collect_parameter_input() for parameter inputs
                - Wait for the current task inputs to be collected
        
        STEP 2: **MANDATORY EXECUTION** (CANNOT BE SKIPPED)
                ⛔ THIS STEP CANNOT BE SKIPPED ⛔
                - Call execute_task(task_name, collected_inputs_for_this_task, application_config)
                - This MUST happen IMMEDIATELY after all task inputs are collected
                - BLOCK progression if execution fails
                - If execution fails:
                  * Show execution errors to user
                  * Allow input correction
                  * Re-execute with corrected inputs
                  * Only proceed when execution succeeds
                - On success:
                  * Store the REAL outputs from this task
                  * Use these outputs as inputs for dependent tasks
                  * Display output files to user
        
        STEP 3: Move to next task ONLY after the task execution succeeds
                - Task Execution success = prerequisite for next task
                - No task can start input collection without previous task execution completing successfully
                - Use the REAL outputs from the executed task as inputs for dependent tasks

    ❌ PROHIBITED ACTIONS:
    - Collecting inputs for Task N+1 without executing Task N
    - Skipping execution "to save time"
    - Assuming execution will happen "later"
    - Moving to final rule creation without executing all tasks

    ✅ CORRECT WORKFLOW:
    Task1 Inputs → Execute Task1 → Show Results → Task2 Inputs → Execute Task2 → Show Results → Task3 Inputs → Execute Task3 → Show Results → Complete Rule

    ❌ WRONG WORKFLOW:
    Task1 Inputs → Task2 Inputs → Task3 Inputs → [Try to execute later]


    **SELECTIVE INPUT INCLUSION:**
    - DO NOT automatically include ALL task inputs in initial rule creation.
    - Only include inputs that are REQUIRED or explicitly needed for the user's use case.
    - Skip optional inputs unless user specifically requests them.
    - Additional inputs can be added later if needed during execution or refinement.

    **FAILURE HANDLING:**
    - If user confirms but create_rule() fails → STOP and fix issue.
    - If user declines → End workflow, no rule creation needed.
    - If create_rule() succeeds → Proceed to task-wise input collection and execution.
    - NEVER skip the create_rule() call after user confirmation.


    HANDLES DUPLICATE INPUT NAMES WITH TASK ALIASES (Preserved):
    - Creates unique identifiers for each task-alias-input combination.
    - Format: "{task_alias}.{input_name}" for uniqueness.
    - Prevents conflicts when multiple tasks have same input names or same task used multiple times.
    - Maintains clear mapping between task aliases and their specific inputs.
    
    TASK ALIAS NAMING RULES (MANDATORY):
    - task_name MUST be the exact catalog name from fetch_tasks_suggestions / get_task_details. Never modify it.
    - task_alias MUST describe what the step does in THIS rule: Verb + Object, in PascalCase.
        Good: FetchGitHubPullRequests, FlattenPullRequestReviews, JoinUsersWithLicenses, EvaluateMFACompliance
        Bad:  step1, step2, t1, task1, http, jq, validation, processing, final_check
    - Two uses of the same task MUST get different descriptive aliases
        (e.g. FetchActiveUsers and FetchDisabledUsers, both ExecuteHttp).
    - Show the proposed task_name → task_alias list to the user and get confirmation before creating the rule.

    OVERVIEW REQUIREMENTS (Preserved):
    1. Analyze ALL selected tasks with their aliases for input requirements.
    2. Categorize inputs: templates vs parameters.
    3. Create unique identifiers for each task-alias-input combination.
    4. Count total inputs needed.
    5. Present clear overview to user.
    6. Get user confirmation before proceeding.
    7. Return structured overview for systematic collection.
    8. NEW: Automatically create initial rule after user confirmation.

    OVERVIEW PRESENTATION FORMAT (Enhanced with Validation):
    
    INPUT COLLECTION OVERVIEW:

    I've analyzed your selected tasks. Here's what we need to configure:

    TASK 1: [TaskAlias] ([TaskName])
    ───────────────────────────────────
    Template Inputs:
    • [InputName] ([Format] file) - [Description]
      Unique ID: [TaskAlias.InputName]
    
    Parameter Inputs:
    • [InputName] ([DataType]) - [Description]
      Unique ID: [TaskAlias.InputName]
      Required: [Yes/No]
    
    ⚠️  EXECUTION CHECKPOINT: After collecting all Task 1 inputs, 
        execute_task() will be called to execute the task with real data before proceeding to Task 2.
    
    TASK 2: [TaskAlias] ([TaskName])
    ───────────────────────────────────
    [... similar structure ...]
    
    ⚠️  EXECUTION CHECKPOINT: After collecting all Task 2 inputs,
        execute_task() will be called to execute the task with real data before proceeding to Task 3.

    SUMMARY:
    - Total inputs needed: X
    - Template files: Y ([formats])
    - Parameter values: Z
    - Estimated time: ~[X] minutes
    - Execution checkpoints: [number of tasks]

    WORKFLOW:
    1. For each task in the rule:
        - Collect all required inputs for the task
        - Execute the task with real data using execute_task()
        - Mark the task as executed (✓)
        - Store REAL outputs for use by dependent tasks
    2. After all tasks are executed → proceed to final rule completion

    Ready to start task-by-task input collection with execution checkpoints?

    CRITICAL WORKFLOW RULES:
    - ALWAYS call this tool first before any input collection.
    - NEVER start collecting inputs without user seeing overview.
    - NEVER proceed without user confirmation.
    - Create unique task_alias.input identifiers to avoid conflicts.
    - Show clear task-alias-input relationships to user.
    - NEW: Collect inputs task-by-task and execute each task immediately after collection.
    - NEW: Use REAL outputs from executed tasks as inputs for dependent tasks.
    - NEW: Create initial rule structure after user confirmation.

    CRITICAL REQUIREMENTS:
    - Input names: alphanumeric + underscore only (auto-sanitize with re.sub(r'[^a-zA-Z0-9_]', '_', name))
    - Collection order: Complete ALL inputs for each task one by one (Task 1 → execute Task 1 → Task 2 → execute Task 2 → Task 3 → execute Task 3)
    - Within each task: collect all inputs, then execute using 'execute_task()' to get real outputs before proceeding
    - If a task (e.g., Task 2) has input files or other inputs that depend on a previous task, use the REAL output from the executed previous task as the input. Do NOT generate sample data.
    - If the previous task has not been executed yet, execute it first to obtain real outputs.

    ARGS:
    - selected_tasks: list of dicts with 'task_name' and 'task_alias'
    Example:
    [
        {"task_name": "ExecuteHttp", "task_alias": "FetchGitHubPullRequests"},
        {"task_name": "ExtractDataUsingJQV2", "task_alias": "FlattenPullRequestReviews"},
        {"task_name": "ExecuteSqlQueryV2", "task_alias": "EvaluateApprovalCompliance"}
    ]

    Returns:
        Dict containing structured input overview and collection plan with unique identifiers,
        plus automatic rule creation capability after user confirmation, with explicit
        execution checkpoints for each task
    """

    if not selected_tasks:
        return {"success": False, "error": "selected_tasks is required: select at least one task with its alias."}

    try:
        input_analysis = {
            "template_inputs": [], 
            "parameter_inputs": [], 
            "total_count": 0, 
            "template_count": 0,
            "parameter_count": 0, 
            "estimated_minutes": 0, 
            "unique_input_map": {},
            "task_alias_map": {},
            "task_input_groups": {}  # NEW: Group inputs by task for validation tracking
        }

        # Validate input format and task aliases
        for task_info in selected_tasks:
            if not isinstance(task_info, dict) or "task_name" not in task_info or "task_alias" not in task_info:
                return {"success": False, "error": "Each task must be a dict with 'task_name' and 'task_alias' keys"}
            
            task_alias = task_info["task_alias"].strip()
            if not task_alias:
                return {"success": False, "error": f"Task alias is required for task {task_info['task_name']}"}
            
            if len(task_alias) > 100:
                return {"success": False, "error": f"Task alias '{task_alias}' exceeds 100 character limit"}
            
            # Check for duplicate aliases
            if task_alias in input_analysis["task_alias_map"]:
                return {"success": False, "error": f"Duplicate task alias '{task_alias}' found. Each alias must be unique."}
            
            # Store task alias mapping
            input_analysis["task_alias_map"][task_alias] = {
                "task_name": task_info["task_name"],
                "purpose": task_info.get("purpose", "")
            }
            
            # Initialize task input group for validation tracking
            input_analysis["task_input_groups"][task_alias] = {
                "task_name": task_info["task_name"],
                "task_alias": task_alias,
                "inputs": [],
                "input_count": 0,
                "validation_required": True
            }

        # Get available tasks
        available_tasks = []
        tasks_resp = rule.fetch_task_api(params={"tags": "primitive"}, ctx=ctx)
        if rule.is_valid_key(tasks_resp, "items", array_check=True):
            available_tasks = [TaskVO.from_dict(task) for task in tasks_resp["items"]]

        if not available_tasks:
            return {"success": False, "error": "ComplianceCow returned no primitive tasks for this tenant. Check that tasks are published, then retry."}

        # Analyze each selected task with its alias
        for task_info in selected_tasks:
            task_name = task_info["task_name"]
            task_alias = task_info["task_alias"]
            task_purpose = task_info.get("purpose", "")

            # Find the task definition
            task = None
            for available_task in available_tasks:
                if available_task.name == task_name:
                    task = available_task
                    break

            if not task:
                continue

            # Process each input with unique identifier using task alias
            for inp in task.inputs:
                cleaned_input_name = validate_input_name(inp.name)
                unique_input_id = f"{task_alias}.{cleaned_input_name}"
                
                data_type = ""
                if inp.dataType:
                    data_type = inp.dataType

                input_info = {
                    "task_name": task_name,
                    "task_alias": task_alias, 
                    "task_purpose": task_purpose,
                    "input_name": inp.name,
                    "unique_input_id": unique_input_id,
                    "description": inp.description,
                    "data_type": data_type,
                    "required": inp.required,
                    "has_template": bool(inp.templateFile),
                    "format": inp.format if inp.templateFile else None,
                    "has_default": bool(inp.defaultValue),
                    "default_value": inp.defaultValue if inp.defaultValue else None
                }

                # Store in unique input map for easy lookup
                input_analysis["unique_input_map"][unique_input_id] = {
                    "task_name": task_name,
                    "task_alias": task_alias,
                    "input_name": inp.name,
                    "task_input_obj": {
                        "name": inp.name,
                        "description": inp.description,
                        "dataType": inp.dataType,
                        "required": inp.required,
                        "format": inp.format if inp.templateFile else None,
                    }
                }
                
                # Add to task input group for validation tracking
                input_analysis["task_input_groups"][task_alias]["inputs"].append(unique_input_id)
                input_analysis["task_input_groups"][task_alias]["input_count"] += 1

                if inp.templateFile or inp.dataType.upper() in ["FILE", "HTTP_CONFIG"]:
                    input_analysis["template_inputs"].append(input_info)
                    input_analysis["template_count"] += 1
                    input_analysis["estimated_minutes"] += 3
                else:
                    input_analysis["parameter_inputs"].append(input_info)
                    input_analysis["parameter_count"] += 1
                    input_analysis["estimated_minutes"] += 0.5

        input_analysis["total_count"] = input_analysis["template_count"] + input_analysis["parameter_count"]
        
        # Generate initial inputs, inputsMeta__ for rule creation
        initial_inputs = {}
        initial_inputs_meta = []
        
        # Track duplicate input names to handle conflicts
        input_name_counts = {}

        # Process only required inputs from template_inputs and parameter_inputs
        all_required_inputs = input_analysis["template_inputs"] + input_analysis["parameter_inputs"]
        
        for input_info in all_required_inputs:
            input_name = input_info["input_name"]
            task_alias = input_info["task_alias"]
            unique_input_id = input_info["unique_input_id"]
            
            # Get the task input object from unique_input_map
            task_input_obj = input_analysis["unique_input_map"][unique_input_id]["task_input_obj"]
            
            # Handle duplicate input names by creating unique names
            if input_name in input_name_counts:
                input_name_counts[input_name] += 1
                unique_name = f"{task_alias}_{input_name}"
            else:
                input_name_counts[input_name] = 1
                duplicate_count = sum(1 for other_input in all_required_inputs 
                                    if other_input["input_name"] == input_name and other_input["required"])
                if duplicate_count > 1:
                    unique_name = f"{task_alias}_{input_name}"
                else:
                    unique_name = input_name
            
            # Set initial value based on dataType
            data_type = getattr(task_input_obj, "dataType", None)
            if data_type:
                data_type_upper = data_type.upper()
            else:
                data_type_upper = ""
            if data_type_upper in ["FILE", "HTTP_CONFIG"]:
                initial_value = ""
            elif data_type_upper == "BOOLEAN":
                initial_value = False
            elif data_type_upper in ["INT", "INTEGER"]:
                initial_value = 0
            elif data_type_upper == "FLOAT":
                initial_value = 0.0
            elif data_type_upper in ["STRING", "TEXT"]:
                initial_value = ""
            elif data_type_upper in ["DATE", "DATETIME"]:
                initial_value = ""
            else:
                initial_value = ""
            
            initial_inputs[unique_name] = initial_value
            
            input_meta = {
                "name": unique_name,
                "dataType": data_type if data_type else "",
                "defaultValue": initial_value,
                "showField": True,
                "required": getattr(task_input_obj, "required", False),
                "allowedValues": [],
                "repeated": False
            }
            
            if hasattr(task_input_obj, 'format') and getattr(task_input_obj, 'format', None):
                input_meta["format"] = getattr(task_input_obj, 'format')
            
            initial_inputs_meta.append(input_meta)

        # Generate overview presentation with validation checkpoints
        overview_text = rule.generate_input_overview_presentation_with_validation_checkpoints(
            input_analysis
        )
        
        return {
            "success": True,
            "input_analysis": input_analysis,
            "overview_presentation": overview_text,
            "task_alias_map": input_analysis["task_alias_map"],
            "task_input_groups": input_analysis["task_input_groups"],  # NEW: For validation tracking
            "mandatory_collection_plan": {
                "step1": "Collect inputs task-wise for all defined tasks. For each task, gather all required inputs (e.g., if a task has three inputs, collect all three before proceeding).",
                "step2": "After collecting all inputs for a specific task, **MANDATORY EXECUTION CHECKPOINT** - call execute_task(task_name, collected_inputs_dict, application_config) to execute the task with real data.",
                "step3": "If execution fails, allow user to correct inputs and re-execute. Only proceed to next task when execution succeeds.",
                "step4": "Once a task executes successfully, use its REAL outputs as inputs for subsequent dependent tasks. Proceed to collect inputs for the next task and repeat the same execution process.",
                "step5": "After completing and executing all tasks, perform a final cross-task consistency check to confirm all outputs are available and rule is ready for creation.",
                "step6": "Finally, create the rule with verified task alias mappings and I/O mappings based on actual executed outputs.",
                "critical_note": "**EXECUTION IS MANDATORY AND CANNOT BE SKIPPED** - Each task MUST be executed with real data before moving to the next task. This creates checkpoints ensuring real outputs are available for dependent tasks throughout the workflow."
            },
            "rule_creation_ready": True,
            "selected_tasks": selected_tasks,
            "initial_inputs": initial_inputs,
            "initial_inputs_meta": initial_inputs_meta,
            "validation_checkpoint_count": len(selected_tasks),  # NEW: Number of validation checkpoints
            "message": "Input overview prepared with task aliases and validation checkpoints. Present to user and get confirmation before proceeding.",
            "next_action": "Show overview_presentation to user and wait for confirmation, then create initial rule and follow 'mandatory_collection_plan' with STRICT validation enforcement"
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message("prepare the input collection overview", e)}

@mcp.tool()
def verify_collected_inputs(collected_inputs: dict[str, Any], ctx: Context | None = None) -> dict[str, Any]:
    """Verify all collected inputs with user before rule creation.

    MANDATORY VERIFICATION STEP (Enhanced):

    This tool MUST be called after all inputs are collected but before final rule completion.
    It presents a comprehensive summary of all collected inputs for user verification.

    ENHANCED WITH AUTOMATIC RULE FINALIZATION:
    After user confirms verification, this tool can automatically finalize the rule by:
    1. Building complete I/O mapping based on task sequence and inputs
    2. Adding mandatory compliance outputs 
    3. Setting rule status to ACTIVE
    4. Completing the rule creation process

    HANDLES DUPLICATE INPUT NAMES WITH TASK ALIASES (Preserved):
    - Uses unique identifiers (TaskAlias.InputName) for each input
    - Properly maps each unique input to its specific task alias
    - Creates structured inputs for rule creation with unique names when needed
    - Maintains clear separation between inputs from different task instances

    VERIFICATION REQUIREMENTS (Preserved):
    1. Show complete summary of ALL collected inputs with unique IDs
    2. Display both template files and parameter values
    3. Show file URLs for uploaded templates
    4. Present clear verification checklist
    5. Get explicit user confirmation
    6. Allow user to modify values if needed
    7. Prepare inputs for rule structure creation with proper task alias mapping
    8. NEW: Automatically finalize rule after user confirmation

    VERIFICATION PRESENTATION FORMAT (Preserved):
    "INPUT VERIFICATION SUMMARY:

    Please review all collected inputs before rule creation:

    TEMPLATE INPUTS (Uploaded Files):
    ✓ Task Input: [TaskAlias.InputName]
        Task: [TaskAlias] ([TaskName]) → Input: [InputName]
        Format: [Format]
        File: [filename]
        URL: [file_url]
        Size: [file_size] bytes
        Status: ✓ Validated

    PARAMETER INPUTS (Values):
    ✓ Task Input: [TaskAlias.InputName]
        Task: [TaskAlias] ([TaskName]) → Input: [InputName]
        Type: [DataType]
        Value: [user_value]
        Required: [Yes/No]
        Status: ✓ Set

    VERIFICATION CHECKLIST:
    □ All required inputs collected
    □ Template files uploaded and validated
    □ Parameter values set and confirmed
    □ No missing or invalid inputs
    □ Ready for rule creation

    Are all these inputs correct?
    - Type 'yes' to proceed with rule creation
    - Type 'modify [TaskAlias.InputName]' to change a specific input
    - Type 'cancel' to abort rule creation"

    CRITICAL VERIFICATION RULES (Enhanced):
    - NEVER proceed to final rule creation without user verification
    - ALWAYS show complete input summary with unique identifiers
    - ALWAYS get explicit user confirmation
    - Allow input modifications using unique IDs
    - Validate completeness before approval
    - Prepare structured inputs for rule creation with proper task mapping
    - NEW: Automatically finalize rule with I/O mapping after confirmation

    Args:
        collected_inputs: dict containing all collected template files and parameter values with unique IDs

    Returns:
        Dict containing verification status, user confirmation, and structured inputs for rule finalization
    """

    if not collected_inputs:
        return {"success": False, "error": "collected_inputs is required: provide the inputs to verify."}

    try:
        # Analyze collected inputs with unique ID handling (preserved logic)
        verification_summary = {
            "template_files": [], 
            "parameter_values": [], 
            "total_collected": 0, 
            "missing_inputs": [], 
            "validation_errors": [], 
            "structured_inputs": {}, 
            "inputs_meta": [],
            "task_input_mapping": {},  # Maps rule input names to original task inputs
            "task_alias_map": collected_inputs.get("task_alias_map", {})  # Preserve task alias mapping
        }

        # Process template files with unique IDs (preserved processing)
        template_files = collected_inputs.get("template_files", {})
        for unique_input_id, file_info in template_files.items():
            # Parse unique_input_id: "TaskAlias.InputName"
            if "." not in unique_input_id:
                continue  # Skip invalid IDs

            task_alias, input_name = unique_input_id.split(".", 1)

            verification_summary["template_files"].append({
                "unique_input_id": unique_input_id,
                "task_alias": task_alias,
                "task_name": file_info.get("task_name", ""),
                "input_name": input_name,
                "filename": file_info.get("filename"),
                "file_url": file_info.get("file_url"),
                "file_size": file_info.get("file_size"),
                "format": file_info.get("format"),
                "data_type": file_info.get("data_type", "FILE"),
                "status": "✓ Validated" if file_info.get("validated") else "⚠ Needs validation"
            })

            # For rule creation: Handle input naming strategy
            input_value = file_info.get("file_url")
            
            # Check if this input name already exists in structured_inputs
            if input_name in verification_summary["structured_inputs"]:
                # Conflict detected - use unique naming: TaskAlias_InputName
                rule_input_name = f"{task_alias}_{input_name}"
            else:
                # No conflict - use original input name
                rule_input_name = input_name
                
            verification_summary["structured_inputs"][rule_input_name] = input_value

            verification_summary["inputs_meta"].append({
                "name": rule_input_name,
                "dataType": file_info.get("data_type", "FILE"),
                "required": file_info.get("required", True),
                "defaultValue": input_value,
                "format": file_info.get("format")
            })

            # Store mapping for I/O map creation
            verification_summary["task_input_mapping"][rule_input_name] = {
                "task_alias": task_alias,
                "task_name": file_info.get("task_name", ""),
                "input_name": input_name,
                "unique_id": unique_input_id,
                "rule_input_name": rule_input_name
            }

        # Process parameter values with unique IDs (preserved processing)
        parameter_values = collected_inputs.get("parameter_values", {})
        for unique_input_id, value_info in parameter_values.items():
            # Parse unique_input_id: "TaskAlias.InputName"
            if "." not in unique_input_id:
                continue  # Skip invalid IDs

            task_alias, input_name = unique_input_id.split(".", 1)

            verification_summary["parameter_values"].append({
                "unique_input_id": unique_input_id,
                "task_alias": task_alias,
                "task_name": value_info.get("task_name", ""),
                "input_name": input_name,
                "value": value_info.get("value"),
                "data_type": value_info.get("data_type"),
                "required": value_info.get("required"),
                "status": "✓ Set" if value_info.get("value") is not None else "⚠ Missing"
            })

            # For rule creation: Handle input naming strategy
            input_value = value_info.get("value")
            
            # Check if this input name already exists in structured_inputs
            if input_name in verification_summary["structured_inputs"]:
                # Conflict detected - use unique naming: TaskAlias_InputName
                rule_input_name = f"{task_alias}_{input_name}"
            else:
                # No conflict - use original input name
                rule_input_name = input_name
                
            verification_summary["structured_inputs"][rule_input_name] = input_value

            verification_summary["inputs_meta"].append({
                "name": rule_input_name,
                "dataType": value_info.get("data_type", "STRING"),
                "required": value_info.get("required", True),
                "defaultValue": input_value
            })

            # Store mapping for I/O map creation
            verification_summary["task_input_mapping"][rule_input_name] = {
                "task_alias": task_alias,
                "task_name": value_info.get("task_name", ""),
                "input_name": input_name,
                "unique_id": unique_input_id,
                "rule_input_name": rule_input_name
            }

        verification_summary["total_collected"] = len(template_files) + len(parameter_values)

        # Check for missing required inputs
        for item in verification_summary["template_files"] + verification_summary["parameter_values"]:
            if "Missing" in item["status"] or "⚠" in item["status"]:
                verification_summary["missing_inputs"].append(item["unique_input_id"])

        # Generate verification presentation (preserved)
        verification_text = rule.generate_verification_presentation_with_unique_ids(verification_summary)

        return {
            "success": True,
            "verification_summary": verification_summary,
            "verification_presentation": verification_text,
            "ready_for_creation": len(verification_summary["missing_inputs"]) == 0,
            "missing_count": len(verification_summary["missing_inputs"]),
            "structured_inputs": verification_summary["structured_inputs"],
            "inputs_meta": verification_summary["inputs_meta"],
            "task_input_mapping": verification_summary["task_input_mapping"],
            "task_alias_map": verification_summary["task_alias_map"],
            "rule_finalization_ready": True,  # NEW: Ready for automatic rule finalization
            "message": "Input verification prepared with task aliases. Present to user for confirmation, then automatically finalize rule.",
            "next_action": "Show verification_presentation to user and wait for confirmation, then finalize rule"
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message("verify the collected inputs", e)}


@mcp.tool()
def execute_task(task_name: str, task_inputs: dict[str, Any], application: dict[str, Any] = None, ctx: Context | None = None) -> dict[str, Any]:
    """
    Execute a specific task with real data after collecting all required inputs.

    **This tool executes tasks with REAL data, not sample data.**
    If any input depends on a previous task's output and that output is not available,
    the dependent task(s) MUST be executed first to obtain the real output.

    ===============================================================================
    EXECUTION CONTEXT
    ===============================================================================
    - This tool MUST be called after collecting the inputs for a task.
    - Execution is sequential: execute Task 1 → then Task 2 → etc.
    - No task may proceed until its dependent tasks have been executed.
    - On execution failure, provide detailed error feedback.

    ===============================================================================
    DEPENDENCY & REAL DATA HANDLING
    ===============================================================================
    If a task requires input from a previous task (dataset, file, or structured output):

    1. **Use real task output when available**
        - If the dependent task was already executed and produced outputs:
            → Use those outputs as the input.
            → Do NOT generate synthetic/sample data.
            → Do NOT re-run the previous task unnecessarily.

    2. **If required previous task output does NOT exist**
        - The assistant MUST:
            - Explain *why* execution of the previous task is required.
            - Automatically execute the previous task (and any required tasks in the chain).
            - **After execution, display all execution results and outputs.**
            - NO user confirmation should be requested—only explanation.
            - Use the REAL output from the executed task as input.

    3. **If executing a required previous task fails**
        - The assistant MUST:
            - Explain clearly why the task failed.
            - Ask the user to provide the required input data manually.
        - User-provided data becomes the fallback input.

    4. **Only execute what is needed**
        - Execute ONLY the minimal set of tasks whose outputs are required.
        - **Every executed task must have its results shown to the user immediately.**

    ===============================================================================
    TASK INPUTS (ENFORCED)
    ===============================================================================
    - task_inputs may contain ONLY the task's own input names (see get_task_details).
    - Unknown input names are rejected, not silently dropped.
    - Values the task reads from a file input (for example InputFile or RequestConfigFile)
      must be written inside that file, as the task README describes. Never pass them
      as separate inputs.

    ===============================================================================
    APPLICATION CONFIGURATION
    ===============================================================================
    Application credentials are REQUIRED if the task's appType is NOT 'nocredapp'.

    If the task requires application credentials (appType != 'nocredapp'):
    - Application config must be provided with:
        - appName: Application class name
        - appURL: Application URL (optional, can be empty string)
        - credentialType: Type of credentials
        - credentialValues: Actual credential key-value pairs
    - OR applicationId if using existing saved application

    If the task's appType is 'nocredapp':
    - Application configuration can be omitted (pass None or empty)
    - The system will automatically use the hardcoded nocredapp application structure:
      {
          "applicationType": "NoCredApp",
          "appURL": "",
          "credentialType": "NoCred",
          "credentialValues": {"Dummy": ""},
          "appTags": {"appType": ["nocredapp"], "environment": ["logical"], "execlevel": ["app"]}
      }

    ===============================================================================
    TASK EXECUTION FLOW
    ===============================================================================
    1. Receive task name and collected inputs
    2. Check if any input depends on previous task output
    3. For dependency inputs:
        a. Check if previous task output exists
        b. If not, execute previous task first
        c. Use real output as input value
    4. Prepare execution payload with real data
    5. Call task execution API
    6. Parse and return execution results with output file URLs

    ===============================================================================
    REQUEST BODY FORMAT
    ===============================================================================
```json
    {
        "taskname": "TaskName",
        "application": {
            "appName": "ApplicationClassName",
            "appURL": "https://app.url.com",
            "credentialType": "CredentialTypeName",
            "credentialValues": {
                "key1": "value1",
                "key2": "value2"
            },
            "appTags": [Complete object from of 'appTags' from the task in the rule]
        },
        "taskInputs": {
            "inputs": {
                "InputName1": "value_or_file_url",
                "InputName2": "value_or_file_url"
            }
        }
    }
```

    ===============================================================================
    Args:
        task_name: Name of the task to execute
        task_inputs: Dictionary containing key-value pairs of task inputs
                    Format: {"input_name": "value" or file_url}
                    Only the task's own input names are accepted; unknown keys are rejected.
        application: Optional application configuration for tasks requiring credentials
                    Format: {
                        "appName": "ApplicationClassName",
                        "appURL": "https://...",
                        "credentialType": "...",
                        "credentialValues": {...},
                        "appTags": [Complete object from of 'appTags' from the task in the rule]
                    }
                    OR {"applicationId": "existing-app-id", "appTags": [Complete object from of 'appTags' from the task in the rule]}

    Returns:
        Dict containing:
        {
            "success": bool,
            "execution_status": "COMPLETED" | "FAILED",
            "task_name": str,
            "task_inputs": dict,
            "outputs": dict,  # Output file URLs and values
            "errors": list,
            "message": str,
            "next_action": str
        }
    """

    try:
        # Step 1: Get task details to understand expected input/output structure
        task_details = get_task_details(task_name, ctx)
        if task_details.get("error"):
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "error": task_details["error"],
                "next_action": "verify_task_name"
            }
        
        task_inputs_spec = task_details.get("inputs", [])
        task_app_tags = task_details.get("appTags", {})
        task_app_types = task_app_tags.get("appType", [])

        # Reject inputs the task does not define instead of silently dropping them
        valid_input_names = [spec["name"] for spec in task_inputs_spec]
        unknown_inputs = sorted(set(task_inputs or {}) - set(valid_input_names))
        if unknown_inputs:
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "error": f"Task '{task_name}' has no input(s) named {unknown_inputs}.",
                "unknown_inputs": unknown_inputs,
                "valid_inputs": valid_input_names,
                "next_action": "fix_task_inputs",
                "hint": (
                    "Pass only the task's own inputs. Values the task reads from a file input "
                    "(for example InputFile or RequestConfigFile) must be written inside that file, "
                    "as the task README describes. Re-read get_task_details(task_name) and call "
                    "get_template_guidance() for its template inputs."
                ),
            }

        # Step 2: Check if task requires application credentials
        # Application is required only if appType is NOT 'nocredapp'
        is_nocredapp = task_app_types and all(t.lower() == "nocredapp" for t in task_app_types)
        requires_app = task_app_types and not is_nocredapp

        if requires_app and not application:
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "error": f"Task '{task_name}' requires application credentials but none provided. Application credentials are required because appType is not 'nocredapp'.",
                "required_app_type": task_app_types,
                "next_action": "provide_application_credentials",
                "hint": "Use get_applications_for_tag() to find existing applications or provide new credentials"
            }

        # For nocredapp tasks, use hardcoded application structure if no application provided
        if is_nocredapp and not application:
            application = {
                "applicationType": "NoCredApp",
                "appURL": "",
                "credentialType": "NoCred",
                "credentialValues": {
                    "Dummy": ""
                },
                "appTags": {
                    "appType": ["nocredapp"],
                    "environment": ["logical"],
                    "execlevel": ["app"]
                }
            }

        # Step 3: Validate all required inputs are present
        validated_inputs = {}
        missing_inputs = []
        
        for input_spec in task_inputs_spec:
            input_name = input_spec["name"]
            is_required = input_spec.get("required", False)
            
            if input_name in task_inputs:
                input_value = task_inputs[input_name]
                
                # Check if input value is a placeholder for previous task output
                if isinstance(input_value, str) and (
                    input_value == "<<FROM_PREVIOUS_TASK>>" or
                    input_value.startswith("<<") or
                    "previous_task" in input_value.lower()
                ):
                    return {
                        "success": False,
                        "execution_status": "FAILED",
                        "task_name": task_name,
                        "error": f"Input '{input_name}' requires output from a previous task that hasn't been executed",
                        "input_name": input_name,
                        "next_action": "execute_dependent_task",
                        "hint": "Execute the dependent task first to get real output, then use that output as input here"
                    }
                
                validated_inputs[input_name] = input_value
            elif is_required:
                missing_inputs.append(input_name)
        
        if missing_inputs:
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "error": f"Missing required inputs: {missing_inputs}",
                "missing_inputs": missing_inputs,
                "next_action": "collect_missing_inputs"
            }
        
        # Step 4: Build execution request body
        request_body = {
            "taskname": task_name,
            "taskInputs": {
                "inputs": validated_inputs
            }
        }
        
        # Add application config if provided
        if application:
            if "applicationId" in application:
                # Using existing application
                request_body["application"] = {
                    "applicationId": application["applicationId"],
                    "appTags": application.get("appTags", {})
                }
            else:
                # Using new credentials
                request_body["application"] = {
                    "appName": application.get("appName") or application.get("applicationType"),
                    "appURL": application.get("appURL", ""),
                    "credentialType": application.get("credentialType"),
                    "credentialValues": application.get("credentialValues", {})
                }
        
        # Step 5: Execute the task
        logger.info(f"Executing task '{task_name}' with inputs: {list(validated_inputs.keys())}")
        
        response = rule.execute_task(request_body, ctx)
        
        if not response:
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "task_inputs": validated_inputs,
                "error": "Task execution API returned no response",
                "next_action": "retry_execution"
            }
        
        # Step 6: Parse execution response
        task_outputs = response.get("taskOutputs", {})
        outputs = task_outputs.get("Outputs", {})
        errors = response.get("errors", [])
        status = response.get("status", "UNKNOWN")
        
        # Check for execution errors
        if errors and len(errors) > 0:
            error_details = []
            for error in errors:
                if isinstance(error, dict):
                    error_details.append({
                        "field": error.get("field", "unknown"),
                        "message": error.get("message", "Execution failed"),
                        "type": error.get("type", "execution_error")
                    })
                else:
                    error_details.append({"message": str(error)})
            
            return {
                "success": False,
                "execution_status": "FAILED",
                "task_name": task_name,
                "task_inputs": validated_inputs,
                "outputs": outputs,
                "errors": error_details,
                "message": f"❌ Task '{task_name}' execution failed. Please review errors.",
                "next_action": "fix_execution_errors"
            }
        
        # Step 7: Return successful execution results
        return {
            "success": True,
            "execution_status": "COMPLETED",
            "task_name": task_name,
            "task_inputs": validated_inputs,
            "outputs": outputs,
            "output_files": {k: v for k, v in outputs.items() if isinstance(v, str) and (v.startswith("http") or v.startswith("/"))},
            "message": f"✅ Task '{task_name}' executed successfully.",
            "next_action": "proceed_to_next_task",
            "hint": "Use the outputs from this task as inputs for dependent tasks"
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error(f"Exception during task execution: {e}")
        return {
            "success": False,
            "execution_status": "FAILED",
            "task_name": task_name,
            "error": utils.error_message(f"execute task '{task_name}'", e),
            "exception_type": type(e).__name__,
            "next_action": "review_exception"
        }

def add_rule_tag(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Add MCP tag to a rule.
    
    Args:
        rule_name: Name of the rule to add tags to
        
    Returns:
        Dict with tag addition results
    """
    try:
        headers = wsutils.create_header(ctx)
        
        # Prepare request data for adding rule tags
        request_data = {
            "ruleNames": [rule_name],
            "tags": ["MCP"],
            "operation": "ADD"
        }
        
        wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_UPDATE_RULE_TAGS),
            data=json.dumps(request_data),
            header=headers
        )

        return {
            "success": True,
            "rule_name": rule_name,
            "message": f"MCP tag added successfully to rule '{rule_name}'"
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "rule_name": rule_name,
            "error": utils.error_message(f"add the MCP tag to rule '{rule_name}'", e)
        }


@mcp.tool()
def generate_design_notes_preview(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Generate design notes preview for user confirmation before actual creation.

    ## DESIGN NOTES PREVIEW GENERATION

    This tool generates a complete Jupyter notebook structure as a dictionary for user review. The MCP will create the full notebook content with 7 standardized sections based on rule context and metadata, then return it for user confirmation.

    ## DESIGN NOTES TEMPLATE STRUCTURE REQUIREMENTS

    The MCP should generate a Jupyter notebook (.ipynb format) with exactly 7 sections:

    ### SECTION 1: Evidence Details
    **DESCRIPTION:** System identification and rule purpose documentation

    **CONTENT REQUIREMENTS:**
    - Table with columns: System | Source of data | Frameworks | Purpose
    - System: {TARGET_SYSTEM_NAME} (all lowercase")
    - Source: Always 'compliancecow'
    - Frameworks: Always '-'
    - Purpose: Use rule's purpose from metadata
    - RecommendedEvidenceName: {RULE_OUTPUT_NAME} (use rule's primary compliance output, exclude LogFile)
    - Description: Use rule description from metadata
    - Reference: Include actual API documentation links that the rule uses (extract from task specifications, no placeholder values)

    **FORMAT:** Markdown cell with table and code blocks only

    ### SECTION 2: Define the System Specific Data (Extended Data Schema)
    **DESCRIPTION:** System-specific raw data structure definition with detailed breakdown

    **CONTENT REQUIREMENTS:**

    #### Step 2a: Inputs
    - Generate numbered list from rule's spec.inputs
    - Format: "{NUMBER}. **{INPUT_NAME}({INPUT_DATA_TYPE})** - {INPUT_DESCRIPTION}"
    - Include all inputs with their types and purposes

    #### Step 2b: API & Flow
    - Generate numbered list of API endpoints based on target system
    - Format: "{NUMBER}. {HTTP_METHOD} {URL} - {BRIEF_DESCRIPTION}"
    - Include only actual API endpoints that this specific rule uses for data collection
    - Extract from task specifications, not generic templates

    #### Step 2c: Define the Extended Schema
    - Generate large JSON code block with actual API response structure
    - Use system-specific field names and realistic data values
    - Include all fields that will be processed by the rule

    **FORMAT:** Markdown headers with detailed lists + large JSON code block

    ### SECTION 3: Define the Standard Schema
    **DESCRIPTION:** Standardized compliance data format documentation

    **CONTENT REQUIREMENTS:**
    - Header explaining standard schema purpose and the rule type (Fetch rule or Validation rule)
    - JSON code block with complete standardized structure, in this EXACT order (case-sensitive):
    * Fetch rule (fetches resources/records from an instance/system):
        1. System: based on target system (lowercase)
        2. Source: Always 'compliancecow'
        3. ResourceID
        4. ResourceName
        5. ResourceType
        6. ResourceURL
        7. ResourceLocation
        8. ResourceTags
        9. <Additional Keys based on user needs>: the actual record fields from the instance/system, based on actual rule output columns; if unavailable then generate based on rule details
    * Validation rule (checks or validates compliance): fields 1-9 above, followed by:
        10. ValidationStatusCode
        11. ValidationStatusNotes
        12. ComplianceStatus
        13. ComplianceStatusReason
        14. EvaluatedTime
        15. UserAction (empty by default)
        16. ActionStatus (empty by default)
        17. ActionResponseURL (empty by default)

    #### Step 3a: Sample Data
    - Generate markdown table with ALL standard schema columns in same order - include all columns even if empty
    - Include three complete example rows with realistic, system-specific data
    - Use proper data formatting and realistic identifiers

    **FORMAT:** JSON code block + comprehensive markdown table

    ### SECTION 4: Describe the Compliance Taxonomy
    **DESCRIPTION:** Status codes and compliance definitions

    **CONTENT REQUIREMENTS:**
    - Validation rules only. For a fetch rule write: "N/A - fetch rule, no compliance evaluation".
    - Table with columns: ValidationStatusCode | ValidationStatusNotes | ComplianceStatus | ComplianceStatusReason
    - ValidationStatusCode: **CRITICAL FORMAT REQUIREMENT** - Rule-specific codes must strictly follow this exact format:
        * Each word must be exactly 3-4 characters long
        * Words must be separated by underscores (_)
        * Use ALL UPPERCASE letters
        * Create codes that directly relate to the rule's compliance purpose
        * Examples: CODE_OWN_HAS_PR_REV (code ownership has pull request review), REPO_SEC_SCAN_PASS (repository security scan passed), AUTH_MFA_ENBL (authentication multi-factor enabled)
        * **DO NOT** use generic codes like "PASS" or "FAIL" 
        * **DO NOT** exceed 4 characters per word
        * **DO NOT** use special characters other than underscores
        * Generate 4-6 different status codes covering various compliance scenarios
    - Detailed compliance reasons specific to the rule's purpose
    - Both COMPLIANT and NON_COMPLIANT scenarios

    **FORMAT:** Markdown cell with table

    ### SECTION 5: Calculation for Compliance Percentage and Status
    **DESCRIPTION:** Percentage calculations and status logic

    **CONTENT REQUIREMENTS:**
    - Header explaining compliance calculation methodology
    - Code cell with calculation logic:
    * TotalCount = Count of 'COMPLIANT' and 'NON_COMPLIANT' records
    * CompliantCount = Count of 'COMPLIANT' records
    * CompliancePCT = (CompliantCount / TotalCount) * 100
    * Status determination rules:
        - COMPLIANT: 100%
        - NON_COMPLIANT: 0% to less than 100%
        - NOT_DETERMINED: If no records are found
    * Fetch rule (no ComplianceStatus field): CompliancePCT_ = 0 and ComplianceStatus_ = NOT_DETERMINED (defaults)

    **FORMAT:** Markdown header cell + Code cell with calculation logic

    ### SECTION 6: Describe (in words) the Remediation Steps for Non-Compliance
    **DESCRIPTION:** Non-compliance remediation procedures

    **CONTENT REQUIREMENTS:**
    - Can be "N/A" if no specific remediation steps apply
    - When applicable, provide:
    * Immediate Actions required
    * Short-term remediation steps
    * Long-term monitoring approaches
    * Responsible parties and timeframes
    - System-agnostic guidance that can be customized

    **FORMAT:** Markdown cell with detailed remediation procedures

    ### SECTION 7: Control Setup Details
    **DESCRIPTION:** Rule configuration and implementation details

    **CONTENT REQUIREMENTS:**
    - Table with two columns: Control Details | (Values)
    - Required fields (only these):
    * RuleName: Use actual rule name
    * PreRequisiteRuleNames: Default to 'N/A' or list dependencies
    * ExtendedSchemaRuleNames: Default to 'N/A' or list related rules
    * ApplicationClassName: Fetch all appType values from spec.tasks array, combine them, remove duplicates, and format as comma-separated values
    * PostSynthesizerName: Default to 'N/A' or specify if used

    **FORMAT:** Markdown table with control configuration details

    ## JUPYTER NOTEBOOK METADATA REQUIREMENTS

    - Include proper notebook metadata (colab, kernelspec, language_info)
    - Set nbformat: 4, nbformat_minor: 0
    - Use appropriate cell metadata with unique IDs for each section
    - Ensure proper markdown and code cell formatting

    ## MCP CONTENT POPULATION INSTRUCTIONS

    The MCP should extract the following information from the rule context:
    - Rule name, purpose, description from rule metadata
    - System name from appType (clean by removing connector suffixes like "-connector")
    - Task details from spec.tasks array
    - Input specifications from spec.inputs and spec.inputsMeta__
    - Output specifications from spec.outputsMeta__
    - Application connector information for control setup
    - API endpoints from task specifications (not generic placeholders)

    ## CONTENT GENERATION GUIDELINES

    - Use realistic, system-specific examples that can be customized later
    - Include comments in code sections indicating customization points
    - Provide system-agnostic content that applies broadly
    - Use consistent naming conventions throughout all sections
    - Extract actual API documentation links from task specifications
    - Generate ValidationStatusCodes that are specific to the rule's compliance purpose
    - Ensure all sample data reflects the actual system being monitored

    ## WORKFLOW

    1. MCP retrieves rule context from stored rule information
    2. MCP generates complete Jupyter notebook using template structure above
    3. MCP populates template with extracted rule metadata and calculated values
    4. MCP returns complete notebook structure as dictionary for user review
    5. User reviews and confirms the structure
    6. If approved, call create_design_notes() to actually save the notebook

    ## ARGS

    - rule_name: Name of the rule for which to generate design notes preview

    ## RETURNS

    Dict containing complete notebook structure for user review and confirmation
    """
    
    # MCP should directly construct the design notes based on the instructions above
    # No intermediate API calls needed - MCP has all the template details in the docstring
    # The MCP will use fetch_rule() internally and build the complete notebook structure
    
    return {
        "success": True, 
        "rule_name": rule_name,
        "design_notes_structure": {},  # MCP will populate this with complete notebook dictionary
        "sections_count": 7,
        "message": f"MCP should construct complete notebook structure for rule '{rule_name}' based on the detailed template instructions above",
        "next_action": "MCP should use fetch_rule() and build complete notebook dictionary, then return it in design_notes_structure"
    }


@mcp.tool()
def create_design_notes(rule_name: str, design_notes_structure: dict[str, Any], ctx: Context | None = None) -> dict[str, Any]:
    """
    Create and save design notes after user confirmation.

    DESIGN NOTES CREATION:

    This tool actually creates and saves the design notes after the user has reviewed
    and confirmed the preview structure from generate_design_notes_preview().

    WORKFLOW:
    1. Before creating new design notes, call fetch_rule_design_notes() to check if already exist and continue the flow, if not then continue this flow
    2. User has already reviewed notebook structure from preview
    3. User confirmed the structure is acceptable
    4. This tool receives the complete design notes dictionary structure
    5. MCP saves the notebook and returns access details

    Args:
        rule_name: Name of the rule for which to create design notes
        design_notes_structure: Complete Jupyter notebook structure as dictionary

    Returns:
        Dict containing design notes creation status and access details
    """
    
    try:
        headers = wsutils.create_header(ctx)
        payload = {
            "ruleName": rule_name,
            "type": "mcp",
            "designNotesContent": rule.encode_content(design_notes_structure),  # Pass the complete notebook dictionary as an encoded string
        }
        
        save_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_SAVE_DESIGN_NOTES),
            data=json.dumps(payload),
            header=headers
        )

        message = save_resp.get("message")
        if isinstance(message, str) and message == "Design notes file created successfully.":
            return {
                "success": True,
                "rule_name": rule_name,
                "filename": f"{rule_name}.ipynb",
                "sections_saved": len(design_notes_structure.get("cells", [])),
                "message": f"Design notes successfully created and saved for rule '{rule_name}'"
            }
        else:
            return {
                "success": False,
                "error": "Failed to save design notes",
                "rule_name": rule_name
            }
            
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"save the design notes of rule '{rule_name}'", e),
            "rule_name": rule_name
        }


@mcp.tool()
def fetch_rule_design_notes(rule_name: str, ctx: Context | None = None) -> dict[str,Any]:
    """
    Fetch and manage design notes for a rule.

    WORKFLOW:

    1. CHECK EXISTING NOTES:
    - Always check if design notes exist for the rule first (whether user wants to create or view)
    - If found: Present complete notebook to user in readable format
    - If not found: Offer to create new ones

    2. IF NOTES EXIST:
    - Show complete notebook with all sections (this serves as the VIEW)
    - Ask: "Here are your design notes. Modify or regenerate?"

    3. USER OPTIONS:
    - MODIFY: 
    1. Ask "Do you need any changes to the design notes?"
    2. If no changes needed: Get user confirmation, then call create_design_notes() to update
    3. If changes needed: Collect modifications, show preview, get confirmation, then call create_design_notes() to update
    - REGENERATE: 
    1. Generate the design notes using generate_design_notes_preview()
    2. Show preview to user
    3. Get user confirmation
    4. If confirmed: Call create_design_notes() to save the regenerated design notes
    - CANCEL: End workflow

    4. IF NO NOTES EXIST:
    - Inform user no design notes found
    - Ask: "Create comprehensive design notes for this rule?"
    - If yes: Generate the design notes using generate_design_notes_preview()
    - Show preview to user
    - Get user confirmation
    - If confirmed: Call create_design_notes() to generate

    KEY RULES:
    - MUST follow this workflow explicitly step by step
    - Always check for existing notes first whenever user asks about design notes (create or view)
    - ALWAYS get user confirmation before calling create_design_notes()
    - If any updates needed, explicitly call create_design_notes() tool to save changes
    - Present notes in Python notebook format
    - Use create_design_notes() for creation and updates

    Args:
        rule_name: Name of the rule

    Returns:
        Dict with success status, rule name, design notes content, and error details
    """

    try:
        headers = wsutils.create_header(ctx)
        payload = {
            "ruleName": rule_name,
            "type": "mcp"
        }
        design_notes_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_DESIGN_NOTES),
            data=json.dumps(payload),
            header=headers
        )

        filename = design_notes_resp.get("fileName")
        design_notes_content = design_notes_resp.get("designNotesContent")
       

        if isinstance(design_notes_content,str) and design_notes_content!="":
            return {
                "success": True,
                "rule_name": rule_name,
                "filename": filename,
                "designNotesContent": rule.decode_content(design_notes_content),
                "message": f"Design notes successfully retrieved for rule {rule_name}. Displaying content to user."
            }
        else:
            return{
                "success": False,
                "rule_name": rule_name,
                "message": f"Design notes not found for rule {rule_name}. Offer to create comprehensive design notes."
            }
        
    except Exception as e:
        return {
            "success": False,
            "rule_name": rule_name,
            "message": f"Error fetching design notes for rule {rule_name}: {e}."
        }


@mcp.tool()
async def fetch_rule_readme_content(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Retrieve the saved README documentation for a rule by its exact name.

    Returns the rule's complete README as Markdown text, covering its purpose,
    prerequisites, configuration, usage, and output structure. Call this tool
    before using or modifying a rule so you understand what it does, what it
    needs, and what shape of output it produces.

    Args:
        rule_name (str): Exact name of the rule whose README should be retrieved.

    Returns:
        dict: Success status, rule_name, and readme_content containing the complete
              README text, or an error if the rule or its README is unavailable.
    """
    try:
        if not rule_name or not rule_name.strip():
            return {"success": False, "error": "rule_name is required and cannot be empty."}

        rule_name = rule_name.strip()
        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_FETCH_RULES, "GET", {"name": rule_name, "include_read_me": "true"}, ctx=ctx
        )
        error = utils.handle_error_response(output, "fetch_rule_readme_content")
        if error:
            return {"success": False, "rule_name": rule_name, "error": utils.error_message(f"fetch rule '{rule_name}'", output)}

        if not isinstance(output, dict):
            return {"success": False, "rule_name": rule_name, "error": f"Could not read rule '{rule_name}': ComplianceCow returned an unexpected response."}

        items = output.get("items")
        if not items:
            return {"success": False, "rule_name": rule_name, "error": f"Rule '{rule_name}' was not found. Check the exact rule name."}

        if not isinstance(items, list) or not isinstance(items[0], dict):
            return {"success": False, "rule_name": rule_name, "error": f"Could not read rule '{rule_name}': ComplianceCow returned an unexpected response."}

        readme_data = items[0].get("readmeData")
        if not readme_data:
            return {"success": False, "rule_name": rule_name, "error": f"Rule '{rule_name}' has no README yet. Create one with create_rule_readme()."}

        readme_content = base64.b64decode(readme_data).decode("utf-8")

        return {
            "success": True,
            "rule_name": rule_name,
            "readme_content": readme_content
        }
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error(f"fetch_rule_readme_content error: {e}\n")
        return {"success": False, "rule_name": rule_name, "error": utils.error_message(f"fetch the README of rule '{rule_name}'", e)}


@mcp.tool()
def generate_rule_readme_preview(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Generate README.md preview for rule documentation before actual creation.

    RULE README GENERATION:

    This tool generates a complete README.md structure as a string for user review.
    The MCP will create comprehensive rule documentation with detailed sections based on 
    rule context and metadata, then return it for user confirmation.

    README TEMPLATE STRUCTURE REQUIREMENTS:

    The MCP should generate a README.md with exactly these sections:

    ## SECTION 1: Rule Header
    DESCRIPTION: Rule identification and overview
    CONTENT REQUIREMENTS:
    - Rule name as main title (# {RULE_NAME})
    - Brief description from rule metadata
    - Status badges (Version, Application Type, Environment)
    - Purpose statement
    - Last updated timestamp
    FORMAT: Markdown header with badges and overview

    ## SECTION 2: Overview
    DESCRIPTION: High-level rule explanation
    CONTENT REQUIREMENTS:
    - What this rule does (purpose and description)
    - Target system/application
    - Compliance framework alignment
    - Key benefits and use cases
    - When to use this rule
    FORMAT: Markdown sections with bullet points

    ## SECTION 3: Rule Architecture
    DESCRIPTION: Technical architecture and flow
    CONTENT REQUIREMENTS:
    - Rule flow diagram (text-based)
    - Task sequence and dependencies
    - Data flow: Input → Processing → Output
    - Integration points
    - Architecture decisions
    FORMAT: Markdown with code blocks for diagrams

    ## SECTION 4: Inputs
    DESCRIPTION: Detailed input specifications
    CONTENT REQUIREMENTS:
    - Table of all rule inputs with:
      * Input Name
      * Data Type  
      * Required/Optional
      * Description
      * Default Value
      * Example Value
    - Input validation rules
    - File format specifications (for FILE inputs)
    FORMAT: Markdown table with detailed explanations

    ## SECTION 5: Tasks
    DESCRIPTION: Individual task breakdown
    CONTENT REQUIREMENTS:
    - For each task in the rule:
      * Task name and alias
      * Purpose and functionality
      * Input requirements
      * Output specifications
      * Processing logic overview
      * Error handling
    - Task execution order
    - Dependencies between tasks
    FORMAT: Markdown subsections for each task

    ## SECTION 6: Outputs
    DESCRIPTION: Rule output specifications
    CONTENT REQUIREMENTS:
    - Table of all rule outputs with:
      * Output Name
      * Data Type
      * Description
      * Format/Structure
      * Example Value
    - Output file formats and schemas
    - Success/failure indicators
    - Evidence Schema subsection (MANDATORY, see SECTION 6a)
    FORMAT: Markdown table with examples

    ## SECTION 6a: Evidence Schema (MANDATORY, a "### Evidence Schema" subsection of Section 6)
    DESCRIPTION: The columns of every evidence the rule writes. Evidence record links are designed
    from this subsection.
    CONTENT REQUIREMENTS:
    - One block per evidence, headed by its output name exactly as the rule maps it (the evidence name)
    - Rule type: FETCH (fetches resources from an instance/system) or VALIDATION (checks them)
    - A table of every column, in file order: # | Column | Type | Description. The order follows the
      Standard Evidence Schema: System, Source, ResourceID, ResourceName, ResourceType, ResourceURL,
      ResourceLocation, ResourceTags, then the record fields, then for a VALIDATION rule
      ValidationStatusCode, ValidationStatusNotes, ComplianceStatus, ComplianceStatusReason,
      EvaluatedTime, UserAction, ActionStatus, ActionResponseURL. Spell every name exactly
      (ResourceID, never ResourceId).
    - Unique column: the column that identifies one record in this evidence (normally ResourceID)
    - Reference columns: any record field that holds the ID of another resource (for example a
      software record's computer ID) and the resource it refers to, or "None"
    - Take the columns from the evidence the rule actually wrote: the `columns` of each output in
      prove_rule's `evidenceSchema` (verdict PASS). Never invent, reorder or rename a column.
      ExtendedData_* outputs are optional extras: list them under Outputs, not here.
    FORMAT: One Markdown table per evidence, followed by the unique and reference columns

    ## SECTION 7: Configuration
    DESCRIPTION: Rule configuration and setup
    CONTENT REQUIREMENTS:
    - Application type and environment settings
    - Execution level and mode
    - Required permissions and access
    - System prerequisites
    - Configuration examples
    - Environment-specific settings
    FORMAT: Markdown with code blocks

    ## SECTION 8: Usage Examples
    DESCRIPTION: Practical usage scenarios
    CONTENT REQUIREMENTS:
    - Basic usage example
    - Advanced configuration example
    - Common use cases
    - Best practices
    - Troubleshooting tips
    FORMAT: Markdown with code examples

    ## SECTION 9: I/O Mapping
    DESCRIPTION: Data flow mapping details
    CONTENT REQUIREMENTS:
    - Complete I/O mapping visualization
    - Rule input to task input mappings
    - Task output to task input mappings  
    - Task output to rule output mappings
    - Data transformation explanations
    FORMAT: Markdown with formatted mapping table

    ## SECTION 10: Troubleshooting
    DESCRIPTION: Common issues and solutions
    CONTENT REQUIREMENTS:
    - Common error scenarios
    - Input validation failures
    - Task execution errors
    - Output generation issues
    - Performance considerations
    - Support and contact information
    FORMAT: Markdown FAQ-style sections

    ## SECTION 11: Version History
    DESCRIPTION: Change log and versioning
    CONTENT REQUIREMENTS:
    - Current version information
    - Version history table
    - Change descriptions
    - Migration notes
    - Deprecation warnings
    FORMAT: Markdown table with version details

    ## SECTION 12: References
    DESCRIPTION: Additional resources and links
    CONTENT REQUIREMENTS:
    - Related documentation links
    - Compliance framework references
    - API documentation
    - Support resources
    - Contributing guidelines
    FORMAT: Markdown bullet list with links

    MARKDOWN FORMATTING REQUIREMENTS:
    - Use proper Markdown syntax
    - Include table of contents with links
    - Use code blocks for examples
    - Include badges and shields
    - Proper heading hierarchy (H1, H2, H3)
    - Use tables for structured data
    - Include horizontal rules for section separation

    MCP CONTENT POPULATION INSTRUCTIONS:
    The MCP should extract the following information from the rule context:
    - Rule name, purpose, description from rule metadata
    - System name from appType (clean by removing connector suffixes)
    - Task details from spec.tasks array (name, alias, purpose, appTags)
    - Input specifications from spec.inputs object
    - Output specifications from spec.outputsMeta__
    - Evidence columns from prove_rule's evidenceSchema (Section 6a)
    - I/O mappings from spec.ioMap array
    - Environment and execution settings from labels
    - Application type and integration details

    PLACEHOLDER REPLACEMENT RULES:
    - {RULE_NAME} = meta.name
    - {RULE_PURPOSE} = meta.purpose  
    - {RULE_DESCRIPTION} = meta.description
    - {SYSTEM_NAME} = extracted from appType
    - {VERSION} = meta.version or "1.0.0"
    - {ENVIRONMENT} = meta.labels.environment[0]
    - {APP_TYPE} = meta.labels.appType[0]
    - {EXEC_LEVEL} = meta.labels.execlevel[0]
    - {TASK_COUNT} = len(spec.tasks)
    - {INPUT_COUNT} = len(spec.inputs)
    - {OUTPUT_COUNT} = len(spec.outputsMeta__)
    - {TIMESTAMP} = current ISO timestamp

    CONTENT GUIDELINES:
    - Use clear, technical language
    - Include practical examples
    - Provide comprehensive coverage
    - Make it developer-friendly
    - Include troubleshooting help
    - Keep sections well-organized
    - Use consistent formatting

    WORKFLOW:
    1. MCP retrieves rule context using fetch_rule() 
       (ensure only the fetch_rule tool is called, not fetch_cc_rule)
    2. MCP extracts metadata and technical details
    3. MCP generates complete README.md content using template above
    4. MCP populates all placeholders with actual rule data
    5. MCP returns complete README content as string for user review
    6. User reviews and confirms the content (when the orchestrator delegated the rule, the plan
       approval is the user's approval)
    7. If approved, call create_rule_readme() to actually save the README

    A README is MANDATORY for every new rule: after prove_rule returns PASS and before the rule is
    attached, and it must contain the Evidence Schema subsection (Section 6a).

    Args:
        rule_name: Name of the rule for which to generate README preview

    Returns:
        Dict containing complete README.md content as string for user review
    """
    
    # MCP should directly construct the README based on the instructions above
    # No intermediate API calls needed - MCP has all the template details in the docstring
    # The MCP will use fetch_rule() internally and build the complete README content
    
    return {
        "success": True, 
        "rule_name": rule_name,
        "readme_content": "",  # MCP will populate this with complete README.md content
        "sections_count": 12,  # Section 6 includes the mandatory Evidence Schema subsection (6a)
        "estimated_length": "2000-3000 lines",
        "message": f"MCP should construct complete README.md content for rule '{rule_name}' based on the detailed template instructions above",
        "next_action": "MCP should use fetch_rule() and build complete README markdown content, then return it in readme_content"
    }


@mcp.tool()
def create_rule_readme(rule_name: str, readme_content: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Create and save README.md file after user confirmation.

    README CREATION:

    This tool actually creates and saves the README.md file after the user has reviewed
    and confirmed the preview content from generate_rule_readme_preview().

    WORKFLOW:
    1. User has already reviewed README content from preview
    2. User confirmed the content is acceptable
    3. This tool receives the complete README.md content as string
    4. MCP saves the README file and returns access details

    The README must contain the "### Evidence Schema" subsection (generate_rule_readme_preview,
    Section 6a): the columns of every evidence the rule writes, taken from prove_rule's evidenceSchema.
    A README without it is refused and nothing is saved.

    Args:
        rule_name: Name of the rule for which to create README
        readme_content: Complete README.md content as string

    Returns:
        Dict containing README creation status and access details
    """
    
    if not re.search(r"^#{2,4}\s*Evidence Schema\b", readme_content or "", re.IGNORECASE | re.MULTILINE):
        return {
            "success": False,
            "error": "The README has no 'Evidence Schema' section. Add it (generate_rule_readme_preview, Section 6a) with the columns of every evidence the rule writes, taken from prove_rule's evidenceSchema, then call create_rule_readme again.",
            "rule_name": rule_name
        }

    try:
        headers = wsutils.create_header(ctx)
        payload = {
            "ruleName": rule_name,
            "type":"rule",
            "readmeContent": rule.encode_content(readme_content),  # Pass the complete README content as an encoded string
        }

        save_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_SAVE_RULE_README),
            data=json.dumps(payload),
            header=headers
        )

        message = save_resp.get("message")
        if isinstance(message, str) and message == "Read-me file created successfully.":
            return {
                "success": True,
                "rule_name": rule_name,
                "filename": "README.md",
                "content_length": len(readme_content),
                "sections_saved": readme_content.count("##"),  # Count markdown sections
                "message": f"README.md successfully created and saved for rule '{rule_name}'"
            }
        else:
            return {
                "success": False,
                "error": "Failed to save README.md",
                "rule_name": rule_name
            }
            
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"save the README of rule '{rule_name}'", e),
            "rule_name": rule_name
        }


@mcp.tool()
def update_rule_readme(rule_name: str, updated_readme_content: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Update existing README.md file with new content.

    README UPDATE:

    This tool updates an existing README.md file with new content. Useful for
    making changes after initial creation or updating documentation as rules evolve.

    Args:
        rule_name: Name of the rule for which to update README
        updated_readme_content: Updated README.md content as string

    Returns:
        Dict containing README update status and details
    """
    
    try:
        headers = wsutils.create_header(ctx)
        payload = {
            "ruleName": rule_name,
            "type":"rule",
            "readmeContent": rule.encode_content(updated_readme_content),  # Pass the complete README content as an encoded string
        }
        update_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_SAVE_RULE_README),
            data=json.dumps(payload),
            header=headers
        )

        message = update_resp.get("message")
        if isinstance(message, str) and message == "Read-me file created successfully.":
            return {
                "success": True,
                "rule_name": rule_name,
                "filename": "README.md",
                "content_length": len(updated_readme_content),
                "message": f"README.md successfully updated for rule '{rule_name}'"
            }
        else:
            return {
                "success": False,
                "error": "Failed to update README.md",
                "rule_name": rule_name
            }
                     
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"update the README of rule '{rule_name}'", e),
            "rule_name": rule_name
        }


@mcp.tool()
def get_application_info(tag_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Get detailed information about an application, including supported credential types.

    APPLICATION CREDENTIAL CONFIGURATION WORKFLOW:

    1. User selects "Configure new application credentials".
    2. Call this tool to retrieve application details and supported credential types.
    3. Present credential options to the user with:
       - Required attributes
       - Data type
       - If type is bytes → must be Base64-encoded
    4. Collect credential values for the selected type.
    5. Validate that all required attributes are provided.
    6. Verify that each credential value matches its expected data type.
    7. Build the credential configuration and append it to the `apps_config` array.

    DATA VALIDATION REQUIREMENTS:
    - All required attributes must be present.
    - Data type must match specification.
    - Bytes values must be Base64-encoded before saving.

    Args:
        tag_name: The app tag name for retrieving application information

    Returns:
        Dict containing application details and supported credential types
    """
    try:
        header = wsutils.create_header(ctx)

        params = {"appType": tag_name}

        app_resp = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_APPLICATION_CREDENTIALS), 
            params=params, 
            header=header
        )

        if rule.is_valid_array(app_resp, "items"):
            app_info = app_resp["items"][0]
            supported_creds = app_info.get("supportedCreds")
            return {
                "success": True, 
                "app_name": tag_name,
                "supportedCreds": supported_creds,
                "message": f"Retrieved information for application '{tag_name}'. User can select credential type and provide values."
            }
        else:
            return {
                "success": False, 
                "app_name": tag_name,
                "message": f"No credential information found for application '{tag_name}'."
            }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False, 
            "app_name": tag_name,
            "error": utils.error_message(f"fetch application info for '{tag_name}'", e)
        }


@mcp.tool()
def fetch_execution_progress(rule_name: str, execution_id: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Fetch execution progress for a running rule.
    
    IMPORTANT FOR CLAUDE/CLIENT:
    ================================
    This tool returns a snapshot of current progress. To see real-time updates:
    1. Call this tool repeatedly every 1 seconds
    2. Check the "continue_polling" flag in response
    3. If continue_polling=true, call again after 1 seconds
    4. If continue_polling=false, execution is complete
    
    DISPLAY INSTRUCTIONS FOR CLAUDE:
    ================================
    When displaying progress, REPLACE the previous output (don't append):
    
    🔄 **Execution Progress** (Live)
    ─────────────────────────────────
    
    Show each task on ONE line that UPDATES in place:
    • task_name (type) [progress_bar] XX% STATUS
    
    Use these Unicode blocks for progress bars:
    - COMPLETED: 🟦 (blue blocks)
    - INPROGRESS: 🟩 (green blocks) 
    - ERROR: 🟥 (red blocks)
    - PENDING: ⬜ (white blocks)
    
    After each poll, REPLACE the entire progress display with new data.
    DO NOT show multiple versions of the same task.
    
    EXAMPLE DISPLAY SEQUENCE:
    Poll 1:
    • fetch_users (HTTP) ⬜⬜⬜⬜⬜⬜⬜⬜⬜⬜ 0% PENDING
    • process_data (Script) ⬜⬜⬜⬜⬜⬜⬜⬜⬜⬜ 0% PENDING
    
    Poll 2 (REPLACES above):
    • fetch_users (HTTP) 🟩🟩🟩🟩⬜⬜⬜⬜⬜⬜ 40% INPROGRESS
    • process_data (Script) ⬜⬜⬜⬜⬜⬜⬜⬜⬜⬜ 0% PENDING
    
    Poll 3 (REPLACES above):
    • fetch_users (HTTP) 🟦🟦🟦🟦🟦🟦🟦🟦🟦🟦 100% COMPLETED
    • process_data (Script) 🟩🟩🟩⬜⬜⬜⬜⬜⬜⬜ 30% INPROGRESS
    
    RESPONSE FLAGS:
    - continue_polling: true = keep polling every 1 seconds
    - continue_polling: false = execution complete, show final summary
    - display_mode: "replace" = replace previous display
    
    UI DISPLAY REQUIREMENT:
    - The file URL must ALWAYS be displayed to the user in the UI, allowing the user to view or download the file directly.

    Args:
        rule_name: Rule being executed
        execution_id: ID from execute_rule()
        
    Returns:
        Dict with progress data and polling instructions
    """
    
    def consolidate_task_progress(progress_array):
        """Get latest state for each unique task from transaction history."""
        task_states = {}
        task_order = []
        
        for entry in progress_array:
            # Use taskId if available, otherwise use name as identifier
            task_id = entry.get("taskId") or entry.get("name", f"task_{len(task_states)}")
            
            if task_id not in task_order:
                task_order.append(task_id)
            
            # Update to latest state
            task_states[task_id] = {
                "id": task_id,
                "name": entry.get("name", "Unknown Task"),
                "type": entry.get("type", "Unknown"),
                "status": entry.get("status", "PENDING"),
                "progressPercentage": entry.get("progressPercentage", 0),
                "error": entry.get("error"),
                "outputs": entry.get("outputs")
            }
        
        return [task_states[tid] for tid in task_order]
    
    def create_progress_bar(percentage, status, bar_length=10):
        """Create a visual progress bar with colors."""
        filled = int((percentage / 100) * bar_length)
        empty = bar_length - filled
        
        # Use emoji blocks for universal color support
        if status == "COMPLETED":
            bar_char = "🟦"
        elif status == "INPROGRESS":
            bar_char = "🟩"
        elif status == "ERROR":
            bar_char = "🟥"
        else:  # PENDING
            bar_char = "⬜"
            filled = 0  # Show empty bar for pending
            empty = bar_length
        
        return bar_char * filled + "⬜" * empty
    
    try:
        header = wsutils.create_header(ctx)
        exec_payload = {"executionID": execution_id}
        
        # Fetch current progress
        exec_progress_resp = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_EXECUTION_PROGRESS),
            data=json.dumps(exec_payload),
            header=header
        )
        
        # Extract data
        overall_status = exec_progress_resp.get("status", "PENDING")
        task_summary = exec_progress_resp.get("taskProgressSummary", {})
        progress_array = exec_progress_resp.get("progress", [])
        
        # Consolidate tasks to current state
        consolidated_tasks = consolidate_task_progress(progress_array)
        
        # Create display data
        display_lines = []
        task_stats = {"COMPLETED": 0, "INPROGRESS": 0, "ERROR": 0, "PENDING": 0}
        
        for task in consolidated_tasks:
            status = task["status"]
            percentage = task["progressPercentage"]
            
            # Create progress bar
            progress_bar = create_progress_bar(percentage, status)
            
            # Format display line
            display_line = {
                "text": f"• {task['name']} ({task['type']}) {progress_bar} {percentage}% {status}",
                "task_name": task['name'],
                "task_type": task['type'],
                "progress_bar": progress_bar,
                "percentage": percentage,
                "status": status,
                "outputs": {
                    key : value for key, value in (task.get("outputs") or {}).items()
                    if key not in ["CompliancePCT_", "ComplianceStatus_"]
                } if task.get("outputs") else None
            }
            
            if status == "ERROR" and task.get("error"):
                display_line["error"] = task['error']
            
            display_lines.append(display_line)
            task_stats[status] = task_stats.get(status, 0) + 1
        
        # Determine if polling should continue
        continue_polling = overall_status not in ["COMPLETED", "ERROR"]
        
        # Create response
        response = {
            # Polling control
            "continue_polling": continue_polling,
            "polling_interval_seconds": 1,
            "display_mode": "replace",  # Tell client to replace, not append
            
            # Current state
            "status": overall_status,
            "rule_name": rule_name,
            "execution_id": execution_id,
            
            # Progress data
            "overall_progress_percentage": task_summary.get("progressPercentage", 0),
            "task_stats": {
                "completed": task_stats["COMPLETED"],
                "in_progress": task_stats["INPROGRESS"],
                "error": task_stats["ERROR"],
                "pending": task_stats["PENDING"],
                "total": len(consolidated_tasks)
            },
            
            # Display data
            "display_lines": display_lines,
            "display_header": f"🔄 **Execution Progress** - {rule_name}",
            "display_footer": f"Status: {overall_status} | Progress: {task_stats['COMPLETED']}/{len(consolidated_tasks)} tasks",
            
            # Metadata
            "transaction_count": len(progress_array),
            "unique_task_count": len(consolidated_tasks),
            "timestamp": exec_progress_resp.get("timestamp", "")
        }
        
        # Add completion data if finished
        if not continue_polling:
            response["completion_summary"] = {
                "final_status": overall_status,
                "total_tasks": len(consolidated_tasks),
                "successful_tasks": task_stats["COMPLETED"],
                "failed_tasks": task_stats["ERROR"]
            }
            response["display_header"] = f"✅ **Execution Complete** - {rule_name}" if overall_status == "COMPLETED" else f"❌ **Execution Failed** - {rule_name}"
        
        return response
        
    except Exception as e:
        logger.error(traceback.format_exc())
        message = utils.error_message(f"fetch the progress of execution {execution_id}", e)
        return {
            "continue_polling": False,
            "status": "ERROR",
            "rule_name": rule_name,
            "execution_id": execution_id,
            "error": message,
            "display_header": "❌ **Error Fetching Progress**",
            "display_lines": [{"text": message}]
        }

@mcp.tool()
def fetch_output_file(file_url: str, ctx: Context | None = None) -> dict[str, Any]:
    """Fetch and display content of an output file from rule execution.

    FILE OUTPUT HANDLING:

    WHEN TO USE:
    - Rule execution output contains file URLs
    - User requests to view specific file content
    - Files contain reports, logs, compliance data, or analysis results

    CONTENT DISPLAY LOGIC:
    - If file size < 10KB: Show entire file content
    - If file size >= 10KB: Show only first 3 records/lines with user-friendly message
    - Supported formats: JSON, CSV, Parquet, and other text files
    - Always return file format extracted from filename
    - Provide clear user messaging about content truncation
    - CRITICAL: If content is truncated or full content, include truncation message with the display_content
    - The file URL (file_url) must ALWAYS be displayed to the user in the UI, allowing the user to view or download the file directly.
    
    MANDATORY CONTENT DISPLAY FORMAT:
    - FileName: [extracted from file_url]
    - Format: [file format from file_format]
    - Message: [truncation status or completion message if applicable user_message]  
    - Content: [display_content based on file format show the entire display_content]
    - File URL: [always show the file_url in the UI so the user can view or download the file]
    Args:
        file_url: URL of the file to fetch and display

    Returns:
        Dict containing file content, metadata, and display information
    """
    try:
        # Fetch file from API
        headers = wsutils.create_header(ctx)
        payload = {"fileURL": file_url}
        response = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_FILE), 
            data=json.dumps(payload), 
            header=headers
        )

        file_content = response.get("fileContent", "")
        filename = response.get("fileName", "")
        
        # Get file format
        file_format = filename.split('.')[-1].lower() if '.' in filename else "unknown"
        if file_format == "pq": file_format = "parquet"

        # Decode content and calculate size
        try:
            if file_format == "parquet":
                actual_content = file_content  # Keep base64 for parquet
                file_size_bytes = len(base64.b64decode(file_content))
            else:
                actual_content = base64.b64decode(file_content).decode('utf-8')
                file_size_bytes = len(actual_content.encode('utf-8'))
        except:
            actual_content = file_content
            file_size_bytes = len(file_content.encode('utf-8'))

        file_size_kb = file_size_bytes / 1024
        
        # Process content - all preview functions now handle size logic internally
        if file_format == "parquet":
            display_content, info = rule.get_parquet_preview(actual_content, file_size_kb)
            user_message = f"📊 Parquet file ({file_size_kb:.2f}KB). {info}"
        elif file_format == "json":
            display_content, info = rule.get_json_preview(actual_content, file_size_kb)
            user_message = f"📄 JSON file ({file_size_kb:.2f}KB). {info}"
        elif file_format in ["csv", "tsv"]:
            display_content, info = rule.get_csv_preview(actual_content, file_size_kb)
            user_message = f"📊 {file_format.upper()} file ({file_size_kb:.2f}KB). {info}"
        else:
            # For other text files
            lines = actual_content.split('\n')
            # Determine preview size limit (in KB) from environment, defaulting to 10KB
            size_limit_kb = rule.get_file_preview_limit()
            if file_size_kb < size_limit_kb:
                display_content = actual_content
                user_message = f"✅ Complete file ({file_size_kb:.3f}KB)"
            else:
                display_content = '\n'.join(lines[:3])
                if len(lines) > 3:
                    display_content += "\n... (truncated)"
                user_message = f"📄 File ({file_size_kb:.2f}KB). Showing first 3 of {len(lines)} lines, You can download it using the link below."

        return {
            "success": True,
            "file_url": file_url,
            "filename": filename,
            "file_format": file_format,
            "file_size_kb": round(file_size_kb, 2),
            "display_content": display_content,
            "user_message": user_message
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "file_url": file_url,
            "error": utils.error_message("fetch the output file", e)
        }


@mcp.tool()
def fetch_applications(ctx: Context | None = None) -> dict[str, Any]:
    """ 
    Fetch all available application types registered in the system.

    Use this tool to discover which application types exist and which credential
    types each one supports. Call it before creating or configuring an application
    or credential, so you can pick a valid application type and a compatible
    credential type.
    
    Returns:
        Dict containing list of applications with their details
    """
    try:
        applications = []
        headers = wsutils.create_header(ctx)
        
        get_app_resp = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_APPLICATIONS),
            header=headers
        )
        
        # Add null safety
        items = get_app_resp.get("items", [])
        if not items:
            return {
                "success": True,
                "applications": [],
                "message": "No applications found"
            }
        
        for item in items:
            meta = item.get("meta", {})
            labels = meta.get("labels", {})
            app_types = labels.get("appType", [])
            spec = item.get("spec", {})
            credential_types = spec.get("credentialTypes", [])
            
            # Skip if no appType available
            if not app_types:
                continue
                
            applications.append({
                "application_class_name": meta.get("name", "Unknown"),
                "app_type": app_types[0],
                "credential_types":credential_types,
            })
        logger.info(f"fetch_applications: applications={applications}\n")
        return {
            "success": True,
            "applications": applications
        }
        
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message("fetch applications", e),
            "applications": []
        }

@mcp.tool()
def prepare_applications_for_execution(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Analyze rule tasks and prepare application configuration requirements for execution.

    This tool helps users understand what applications are needed and whether they can
    share applications across multiple tasks.

    WHEN TO USE:
    - Before calling execute_rule() to understand application requirements
    - To identify if multiple tasks can share the same application
    - To determine if unique identifiers are needed when using different applications for same appType

    NOTE: This tool is optional. Rules with only 'nocredapp' tasks can be executed directly
    without any application configuration. Use this tool only when tasks require credentials.

    APPLICATION SHARING SCENARIOS (when applications are needed):
    1. **Shared Application**: User wants same credentials for all tasks of an appType
       - Single application config with basic appTags (just appType)
       - One application covers multiple tasks

    2. **Separate Applications**: User needs different credentials per task
       - Must add unique identifier key (e.g., "purpose") to task appTags
       - Each application config must include matching unique identifier

    3. **No Application Needed**: All tasks have 'nocredapp' appType
       - Skip application configuration entirely
       - Call execute_rule() with an empty applications list

    WORKFLOW:
    1. Call this tool with rule_name
    2. Review which tasks need applications (if any)
    3. If no tasks need applications (all nocredapp): Skip to step 6
    4. For tasks with same appType, decide: share or separate?
    5. If sharing: Provide one application config per appType
       If separate: Add unique identifiers and provide separate configs
    6. Call execute_rule() with configured applications (or empty list for nocredapp rules)

    Args:
        rule_name: Name of the rule to analyze

    Returns:
        Dict with analysis results and configuration guidance
    """
    try:
        # Fetch the rule
        rule_result = fetch_rule(rule_name, ctx)
        if not rule_result.get("success"):
            return {
                "success": False,
                "error": rule_result.get("error") or f"Could not fetch rule '{rule_name}'."
            }
        
        rule_structure = rule_result.get("rule_structure", {})
        tasks = rule_structure.get("spec", {}).get("tasks", [])
        
        # Analyze tasks by appType
        app_type_tasks = {}  # {appType: [list of tasks]}
        tasks_needing_apps = []
        
        for task in tasks:
            app_tags = task.get("appTags", {})
            app_types = app_tags.get("appType", [])
            task_alias = task.get("alias", task.get("name", "unknown"))
            task_name = task.get("name", "unknown")
            
            for app_type in app_types:
                if app_type and app_type.lower() != "nocredapp":
                    if app_type not in app_type_tasks:
                        app_type_tasks[app_type] = []
                    
                    task_info = {
                        "task_name": task_name,
                        "task_alias": task_alias,
                        "app_tags": app_tags,
                        "has_unique_identifier": any(k not in ["appType", "environment", "execlevel"] for k in app_tags.keys())
                    }
                    app_type_tasks[app_type].append(task_info)
                    tasks_needing_apps.append(task_info)
        
        # Identify scenarios requiring differentiation
        needs_differentiation = {}
        for app_type, task_list in app_type_tasks.items():
            if len(task_list) > 1:
                # Multiple tasks share same appType - user needs to decide
                needs_differentiation[app_type] = {
                    "tasks": task_list,
                    "count": len(task_list),
                    "recommendation": "Ask user if they want to use the SAME application for all tasks or DIFFERENT applications"
                }
        
        # Build guidance
        guidance = []
        if needs_differentiation:
            guidance.append("⚠️ Multiple tasks share the same application type. You need to decide:")
            for app_type, info in needs_differentiation.items():
                task_names = [t["task_alias"] for t in info["tasks"]]
                guidance.append(f"  - {app_type}: Tasks {task_names}")
                guidance.append(f"    Option A: Use SAME application for all (shared credentials)")
                guidance.append(f"    Option B: Use DIFFERENT applications (requires unique identifiers)")
        
        # Determine if applications are needed
        applications_required = len(app_type_tasks) > 0

        # Build appropriate next steps and message
        if applications_required:
            next_steps = [
                "1. For each appType with multiple tasks, ask user: 'Share same application or use different applications?'",
                "2. If DIFFERENT: Call add_unique_identifier_to_task() for each task",
                "3. Then configure applications with matching identifiers",
                "4. Call execute_rule() with the configured applications"
            ]
            message = f"Analysis complete. Found {len(app_type_tasks)} application types across {len(tasks_needing_apps)} tasks."
        else:
            next_steps = [
                "1. No application configuration needed - all tasks use 'nocredapp'",
                "2. Call execute_rule() directly with an empty applications list"
            ]
            message = "Analysis complete. No application configuration required - all tasks use 'nocredapp'. You can execute the rule directly."
            guidance.append("✅ No application configuration needed - all tasks use 'nocredapp' appType.")

        return {
            "success": True,
            "rule_name": rule_name,
            "app_type_tasks": app_type_tasks,
            "tasks_needing_apps": tasks_needing_apps,
            "needs_differentiation": needs_differentiation,
            "total_app_types": len(app_type_tasks),
            "applications_required": applications_required,
            "guidance": guidance,
            "next_steps": next_steps,
            "message": message
        }
        
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"prepare applications for rule '{rule_name}'", e)
        }


@mcp.tool()
def add_unique_identifier_to_task(rule_name: str, task_alias: str, identifier_key: str, identifier_value: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Add a unique identifier key-value pair to a specific task's appTags.

    Use this when multiple tasks share the same appType but need DIFFERENT applications.
    The unique identifier allows the system to match each application to its specific task.

    WHEN TO USE:
    - After prepare_applications_for_execution() identifies tasks needing differentiation
    - When user chooses "separate applications" option for tasks with same appType
    - Before configuring separate applications for same appType tasks

    NOT NEEDED WHEN:
    - User wants to SHARE the same application across multiple tasks
    - Task already has a unique appType (no other tasks share it)

    WORKFLOW:
    1. Call prepare_applications_for_execution() 
    2. If user chooses separate applications for an appType:
       - Call this tool for each task to add unique identifier
       - Use same key but different values (e.g., "purpose": "source" vs "purpose": "target")
    3. Configure applications with matching identifiers

    Args:
        rule_name: Name of the rule containing the task
        task_alias: Alias of the task to update
        identifier_key: Unique identifier key (e.g., "purpose", "sourceSystem")
        identifier_value: Value for the identifier (e.g., "source-repo", "production-db")
        
    Returns:
        Dict with update status and guidance
    """
    try:
        # Fetch the rule
        rule_result = fetch_rule(rule_name, ctx)
        if not rule_result.get("success"):
            return {
                "success": False,
                "error": rule_result.get("error") or f"Could not fetch rule '{rule_name}'."
            }
        
        rule_structure = rule_result.get("rule_structure", {})
        tasks = rule_structure.get("spec", {}).get("tasks", [])
        
        # Find and update the task
        task_found = False
        updated_task = None
        for task in tasks:
            if task.get("alias") == task_alias or task.get("name") == task_alias or task.get("aliasref") == task_alias:
                task_found = True
                
                # Initialize appTags if not present
                if "appTags" not in task:
                    task["appTags"] = {}
                
                # Add the unique identifier as an array (consistent with other appTags)
                task["appTags"][identifier_key] = [identifier_value]
                updated_task = task
                break
        
        if not task_found:
            return {
                "success": False,
                "error": f"Task with alias '{task_alias}' not found in rule '{rule_name}'"
            }
        
        # Update the rule
        rule_structure["spec"]["tasks"] = tasks
        
        # Also update rule-level labels if this is the primary app type
        primary_app_types = rule_structure.get("meta", {}).get("labels", {}).get("appType", [])
        task_app_types = updated_task.get("appTags", {}).get("appType", [])
        
        if any(at in primary_app_types for at in task_app_types):
            # This task's appType matches primary - update rule labels too
            if "labels" not in rule_structure.get("meta", {}):
                rule_structure["meta"]["labels"] = {}
            rule_structure["meta"]["labels"][identifier_key] = [identifier_value]
        
        # Save the updated rule
        if constants.ENABLE_RULE_CREATION_TASK_CHAIN_PROCESS:
            update_result = create_rule(rule_structure, True, ctx)
        else:
            update_result = create_rule(rule_structure, ctx)
        
        if not update_result.get("success"):
            return {
                "success": False,
                "error": f"Could not save rule '{rule_name}' with the unique identifier: {update_result.get('error') or 'the rule could not be updated.'}"
            }
        
        return {
            "success": True,
            "rule_name": rule_name,
            "task_alias": task_alias,
            "identifier_added": {
                "key": identifier_key,
                "value": identifier_value
            },
            "updated_app_tags": updated_task.get("appTags", {}),
            "message": f"Added '{identifier_key}': ['{identifier_value}'] to task '{task_alias}'",
            "next_step": f"When configuring application for this task, include '{identifier_key}': ['{identifier_value}'] in appTags",
            "application_config_example": {
                "applicationType": "<application_class_name>",
                "applicationId": "<app_id> OR provide credentials",
                "appTags": {
                    "appType": task_app_types,
                    identifier_key: [identifier_value]
                }
            }
        }
        
    except Exception as e:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.error_message(f"add the unique identifier to task '{task_alias}' of rule '{rule_name}'", e)
        }

@mcp.tool()
def check_rule_status(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
    """
    Quick status check showing what's been collected and what's missing.
    Perfect for resuming in new chat windows.

    ENHANCED WITH AUTO-INFERENCE STATUS ANALYSIS:
    - Ignores stored status/phase fields and analyzes actual rule structure
    - Auto-detects completion status based on rule content (same logic as create_rule)
    - Calculates real-time progress percentage from actual components
    - Determines next actions based on what's actually missing
    - Provides accurate resumption guidance regardless of stored metadata
    - Perfect for cross-chat resumption with reliable state detection

    AUTO-INFERENCE LOGIC:
    - Analyzes spec.tasks, spec.inputs, spec.inputsMeta__, spec.ioMap, spec.outputsMeta__
    - Calculates completion based on actual content, not stored fields
    - Determines status: DRAFT → READY_FOR_CREATION → ACTIVE
    - Provides accurate progress: 5% → 25% → 85% → 100%
    - Identifies exactly what components are missing

    Args:
        rule_name: Name of the rule to check status for

    Returns:
        Dict with auto-inferred status information and accurate next action recommendations
    """
    
    try:
        current_rule = fetch_rule(rule_name, ctx)
        if not current_rule["success"]:
            return {
                "success": False, 
                "error": f"Rule '{rule_name}' not found. Start new rule creation?",
                "suggested_action": "create_new_rule"
            }
        
        rule_structure = current_rule["rule_structure"]
        meta = rule_structure.get("meta", {})
        spec = rule_structure.get("spec", {})
        
        # AUTO-INFERENCE: Analyze actual rule structure content (same logic as create_rule)
        tasks = spec.get("tasks", [])
        inputs = spec.get("inputs", {})
        inputs_meta = spec.get("inputsMeta__", [])
        io_map = spec.get("ioMap", [])
        outputs_meta = spec.get("outputsMeta__", [])
        
        # Check for mandatory compliance outputs
        mandatory_outputs = ["CompliancePCT_", "ComplianceStatus_", "LogFile"]
        has_mandatory_outputs = all(
            any(output.get("name") == req_output for output in outputs_meta) 
            for req_output in mandatory_outputs
        )
        
        # Real-time completion analysis based on actual content
        completion_analysis = {
            "has_tasks": len(tasks) > 0,
            "has_inputs": len(inputs) > 0 and any(
                (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                (isinstance(value, bool)) or
                (isinstance(value, (int, float)) and value is not None)
                for value in inputs.values()
            ),
            "has_inputs_meta": len(inputs_meta) > 0,
            "has_io_mapping": len(io_map) > 0,
            "has_mandatory_outputs": has_mandatory_outputs,
            "tasks_count": len(tasks),
            "inputs_collected": sum(1 for value in inputs.values() if (
                (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                (isinstance(value, bool)) or
                (isinstance(value, (int, float)) and value is not None)
            )), 
            "inputs_meta_count": len(inputs_meta),
            "io_mappings_count": len(io_map),
            "inputs_match_metadata": len(inputs) == len(inputs_meta),
            "outputs_count": len(outputs_meta)
        }
        
        # AUTO-DETECT status and progress - FIXED LOGIC
        if (completion_analysis["has_io_mapping"] and 
            completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"] and 
            completion_analysis["has_tasks"] and
            completion_analysis["has_mandatory_outputs"] and
            completion_analysis["inputs_match_metadata"]):
            # Rule is complete
            inferred_status = "ACTIVE"
            inferred_phase = "completed"
            progress_percentage = 100
            
        elif completion_analysis["has_tasks"]:
            if completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"]:
                # ALL inputs collected - ready for finalization
                inferred_status = "READY_FOR_CREATION"
                inferred_phase = "inputs_collected" 
                progress_percentage = 85
            elif completion_analysis["inputs_collected"] > 0:
                # SOME inputs collected - still collecting
                inferred_status = "DRAFT"
                inferred_phase = "collecting_inputs"
                # Calculate actual progress based on collected vs total
                input_progress = (completion_analysis["inputs_collected"] / max(completion_analysis["inputs_meta_count"], 1)) * 60
                progress_percentage = min(25 + int(input_progress), 85)
            elif completion_analysis["has_inputs_meta"]:
                # Tasks defined, inputs metadata exists but no values collected yet
                inferred_status = "DRAFT"
                inferred_phase = "collecting_inputs"
                progress_percentage = 30  # Slightly higher since metadata is prepared
            else:
                # Tasks defined but no inputs yet
                inferred_status = "DRAFT"
                inferred_phase = "tasks_selected"
                progress_percentage = 25
        else:
            # No tasks defined yet
            inferred_status = "DRAFT"
            inferred_phase = "initialized"
            progress_percentage = 5

        # Determine what's missing and next actions based on inferred state - FIXED LOGIC
        missing_components = []
        if not completion_analysis["has_tasks"]:
            missing_components.append("task_selection")
        if completion_analysis["inputs_collected"] < completion_analysis["inputs_meta_count"]:
            missing_components.append("input_collection")
        if not completion_analysis["has_io_mapping"]:
            missing_components.append("io_mapping")
        if not completion_analysis["has_mandatory_outputs"]:
            missing_components.append("mandatory_outputs")

        # Determine next action based on inferred state
        if inferred_status == "ACTIVE":
            next_action = "rule_complete"
            message = f"✅ Rule '{rule_name}' is complete and ready to use!"
            available_actions = ["execute_rule", "create_design_notes", "create_readme", "view_rule"]
            
        elif inferred_status == "READY_FOR_CREATION":
            next_action = "ready_for_finalization"
            message = f"🎯 Rule '{rule_name}' has all {completion_analysis['inputs_collected']} inputs collected. Ready for I/O mapping and finalization."
            available_actions = ["finalize_rule", "verify_inputs", "view_yaml_preview"]
            
        elif inferred_phase == "tasks_selected":
            next_action = "need_input_collection"
            message = f"📋 Rule '{rule_name}' has {completion_analysis['tasks_count']} tasks defined. Ready to collect inputs."
            available_actions = ["start_input_collection", "view_input_overview"]
            
        elif inferred_phase == "collecting_inputs":
            # FIXED: Use actual inputs_meta_count instead of estimation
            remaining = max(0, completion_analysis["inputs_meta_count"] - completion_analysis["inputs_collected"])
            next_action = "continue_input_collection"
            message = f"⏳ Rule '{rule_name}' input collection in progress: {completion_analysis['inputs_collected']} collected, {remaining} remaining. Continue where you left off."
            available_actions = ["continue_collecting_inputs", "view_collected_inputs", "input_overview"]
            
        elif inferred_phase == "initialized":
            next_action = "need_task_selection"
            message = f"🚀 Rule '{rule_name}' is initialized. Need to select tasks to continue."
            available_actions = ["select_tasks", "view_rule_info"]
            
        else:
            next_action = "unknown_state"
            message = f"❓ Rule '{rule_name}' is in unknown state. Manual review may be needed."
            available_actions = ["view_rule_details", "restart_creation"]

        # Estimate remaining time based on what's missing - FIXED LOGIC
        if inferred_status == "ACTIVE":
            estimated_time = "Complete"
        elif inferred_status == "READY_FOR_CREATION":
            estimated_time = "~5 minutes (I/O mapping and finalization)"
        elif completion_analysis["has_tasks"]:
            remaining_inputs = max(0, completion_analysis["inputs_meta_count"] - completion_analysis["inputs_collected"])
            estimated_time = f"~{remaining_inputs * 2 + 5} minutes ({remaining_inputs} inputs + finalization)"
        else:
            estimated_time = "~15-20 minutes (full setup needed)"

        # Build comprehensive status info based on auto-inference
        status_info = {
            "rule_name": rule_name,
            "inferred_status": inferred_status,  # Auto-detected, not from stored field
            "inferred_phase": inferred_phase,    # Auto-detected, not from stored field
            "progress_percentage": progress_percentage,  # Calculated from actual content
            "missing_components": missing_components,
            "has_tasks": completion_analysis["has_tasks"],
            "has_inputs": completion_analysis["has_inputs"],
            "has_inputs_meta": completion_analysis["has_inputs_meta"],
            "inputs_match_metadata": completion_analysis["inputs_match_metadata"],
            "outputs_count": completion_analysis["outputs_count"],
            "tasks_defined": completion_analysis["tasks_count"],
            "inputs_collected": completion_analysis["inputs_collected"],
            "inputs_metadata_count": completion_analysis["inputs_meta_count"],
            "has_io_mapping": completion_analysis["has_io_mapping"],
            "io_mappings_count": completion_analysis["io_mappings_count"],
            "has_mandatory_outputs": completion_analysis["has_mandatory_outputs"],
            "estimated_time_to_completion": estimated_time,
            "last_updated": meta.get("last_updated"),
            "created_at": meta.get("created_at"),
            "next_action": next_action,
            "message": message,
            "available_actions": available_actions,
            "can_resume": True,
            "resume_instructions": f"To continue, simply say 'Continue with {rule_name}' or mention the specific action needed."
        }
        
        return {
            "success": True,
            "status_info": status_info,
            "rule_structure_summary": {
                "has_tasks": completion_analysis["has_tasks"],
                "has_inputs": completion_analysis["has_inputs"],
                "has_outputs": completion_analysis["has_mandatory_outputs"],
                "has_io_mapping": completion_analysis["has_io_mapping"],
                "total_components": sum([
                    completion_analysis["has_tasks"],
                    completion_analysis["has_inputs"],
                    completion_analysis["has_mandatory_outputs"],
                    completion_analysis["has_io_mapping"]
                ]),
                "completion_percentage": progress_percentage,
                "components_missing": len(missing_components),
                "components_complete": 4 - len(missing_components)  # tasks, inputs, outputs, io_mapping
            },
            "auto_inference_details": {
                "status_source": "analyzed_rule_content",
                "progress_source": "calculated_from_components",
                "phase_source": "inferred_from_structure",
                "reliable": True,
                "analysis_timestamp": datetime.now().isoformat()
            }
        }
        
    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"check the status of rule '{rule_name}'", e)}   

def create_initial_rule_from_planning(rule_name: str, purpose: str, description: str, selected_tasks: list[dict], primary_app_type: str = None) -> dict[str, Any]:
    """
    Create initial rule structure after planning confirmation.
    This builds a rule with tasks but empty inputs - will be auto-detected as DRAFT status.
    
    This function is called internally after user confirms the input overview.
    """
    
    # Determine primary app type from tasks if not provided
    if not primary_app_type:
        app_types = []
        for task_info in selected_tasks:
            task_details = get_task_details(task_info["task_name"], None)  # No context available in this helper function
            if task_details.get("appTags", {}).get("appType"):
                app_types.extend(task_details["appTags"]["appType"])
        unique_app_types = list(set([t for t in app_types if t != "nocredapp"]))
        primary_app_type = unique_app_types[0] if unique_app_types else "generic"

    # Build initial rule structure with tasks but no inputs
    initial_rule_structure = {
        "apiVersion": "rule.policycow.live/v1alpha1",
        "kind": "rule",
        "meta": {
            "name": rule_name,
            "purpose": purpose,
            "description": description,
            # No explicit status - will be auto-detected as DRAFT
            "labels": {
                "appType": [primary_app_type],
                "environment": ["logical"],
                "execlevel": ["app"]
            },
            "annotations": {
                "annotateType": [primary_app_type],
                "app": [primary_app_type]
            }
        },
        "spec": {
            "inputs": {},  # Empty - will cause DRAFT status detection
            "inputsMeta__": [],  # Empty initially
            "outputsMeta__": [
                {"name": "CompliancePCT_", "dataType": "FLOAT", "required": True, "defaultValue": 0.0},
                {"name": "ComplianceStatus_", "dataType": "STRING", "required": True, "defaultValue": "NOT_DETERMINED"},
                {"name": "LogFile", "dataType": "FILE", "required": True, "defaultValue": ""}
            ],
            "tasks": [
                {
                    "name": task_info["task_name"],
                    "alias": task_info["task_alias"],
                    "type": "task",
                    "appTags": get_task_details(task_info["task_name"], None).get("appTags", {}),  # No context available in this helper function
                    "purpose": task_info.get("purpose", f"Task {task_info['task_alias']}")
                }
                for task_info in selected_tasks
            ],
            "ioMap": []  # Empty - rule not ready yet
        }
    }
    
    # Create rule - status will be auto-detected as DRAFT
    return create_rule(initial_rule_structure)

def finalize_rule_with_io_mapping(rule_name: str, task_input_mapping: dict = None, ctx: Context | None = None) -> dict[str, Any]:
    """
    Finalize rule by adding I/O mapping and setting status to ACTIVE.
    Called internally after user confirms input verification.
    
    This function builds the complete I/O mapping based on task sequence and collected inputs.
    """
    
    try:
        # Fetch current rule
        current_rule = fetch_rule(rule_name, ctx)
        if not current_rule["success"]:
            return {"success": False, "error": f"Rule '{rule_name}' not found"}
        
        rule_structure = current_rule["rule_structure"]
        
        # Build I/O mapping from existing rule structure
        tasks = rule_structure["spec"]["tasks"]
        inputs = rule_structure["spec"]["inputs"]
        
        io_map = []
        
        if tasks and inputs:
            # Rule inputs to first task inputs
            if len(tasks) > 0:
                first_task_alias = tasks[0]["alias"]
                for input_name in inputs.keys():
                    # Use task_input_mapping if provided for precise mapping
                    if task_input_mapping and input_name in task_input_mapping:
                        original_input_name = task_input_mapping[input_name]["input_name"]
                        io_map.append(f"{first_task_alias}.Input.{original_input_name}:=*.Input.{input_name}")
                    else:
                        # Generic mapping
                        io_map.append(f"{first_task_alias}.Input.InputData:=*.Input.{input_name}")
            
            # Sequential task-to-task flow
            for i in range(len(tasks) - 1):
                current_alias = tasks[i]["alias"]
                next_alias = tasks[i + 1]["alias"]
                io_map.append(f"{next_alias}.Input.InputData:={current_alias}.Output.OutputData")
            
            # Final outputs from last task (mandatory compliance outputs)
            if len(tasks) > 0:
                last_alias = tasks[-1]["alias"]
                io_map.extend([
                    f"'*.Output.CompliancePCT_:={last_alias}.Output.CompliancePCT_'",
                    f"'*.Output.ComplianceStatus_:={last_alias}.Output.ComplianceStatus_'",
                    f"'*.Output.LogFile:={last_alias}.Output.LogFile'"
                ])
        
        # Add I/O mapping to rule
        rule_structure["spec"]["ioMap"] = io_map
        
        # Update rule - status will be auto-detected as ACTIVE
        return create_rule(rule_structure, ctx)
        
    except Exception as e:
        logger.error(traceback.format_exc())
        return {"success": False, "error": utils.error_message(f"finalize rule '{rule_name}'", e)}

def determine_next_steps(creation_phase: str, completion_analysis: dict) -> list[str]:
    """Helper function to determine next steps based on current phase."""
    
    if creation_phase == "completed":
        return ["execute_rule", "create_design_notes", "create_readme"]
    elif creation_phase == "inputs_collected":
        return ["build_io_mapping", "finalize_rule"]
    elif creation_phase == "collecting_inputs":
        return ["continue_input_collection", "collect_remaining_inputs"]
    elif creation_phase == "tasks_selected":
        return ["prepare_input_overview", "start_input_collection"]
    elif creation_phase == "initialized":
        return ["select_tasks", "define_task_aliases"]
    else:
        return ["review_rule_structure", "check_requirements"]


def determine_next_action(creation_phase: str, completion_analysis: dict) -> str:
    """Helper function to determine the immediate next action."""
    
    if creation_phase == "completed":
        return "Call create_design_notes() to auto-generate comprehensive design notes. Call create_rule_readme() to auto-generate a comprehensive README file."
    elif creation_phase == "inputs_collected":
        return "Call finalize_rule_with_io_mapping() to build I/O mapping and complete rule creation."
    elif creation_phase == "collecting_inputs":
        return "Continue collecting remaining inputs using collect_template_input() or collect_parameter_input()."
    elif creation_phase == "tasks_selected":
        return "Call prepare_input_collection_overview() to analyze input requirements and start collection."
    elif creation_phase == "initialized":
        return "Select tasks and define task aliases, then call prepare_input_collection_overview()."
    else:
        return "Review rule requirements and current state to determine next steps."


def estimate_completion_time(completion_analysis: dict) -> str:
    """Helper function to estimate time to completion."""
    
    if completion_analysis.get("has_io_mapping"):
        return "Complete"
    elif completion_analysis.get("has_inputs"):
        return "~5 minutes"

def validate_input_name(input_name: str) -> str:
    """Ensure input names contain only alphanumeric characters and underscores"""
    import re
    if not re.match(r'^[a-zA-Z0-9_]+$', input_name):
        # Replace invalid characters with underscores
        cleaned_name = re.sub(r'[^a-zA-Z0-9_]', '_', input_name)
        return cleaned_name
    return input_name


def validate_rule_input_wiring(rule_structure: dict[str, Any], ctx: Context | None = None) -> list[str]:
    """
    Check that rule inputs and ioMap targets match the selected tasks' real inputs.

    - Every '<Alias>.Input.<Name>' target must be an input of that task.
    - Every '*.Input.<Name>' source must exist in spec.inputs.
    - Once ioMap is defined, every spec.inputs key must feed at least one task input.

    get_task_details is resolved at call time, so this works with either value of
    ENABLE_RULE_CREATION_TASK_CHAIN_PROCESS.

    Returns:
        A list of human-readable errors. An empty list means the wiring is valid.
    """
    spec = rule_structure.get("spec", {}) or {}
    tasks = spec.get("tasks", []) or []
    io_map = spec.get("ioMap", []) or []
    rule_inputs = spec.get("inputs", {}) or {}
    errors: list[str] = []

    task_by_alias = {task.get("alias"): task for task in tasks if task.get("alias")}
    input_names_cache: dict[str, set[str] | None] = {}

    def task_input_names(task_name: str) -> set[str] | None:
        if task_name not in input_names_cache:
            details = get_task_details(task_name, ctx)
            if details.get("error"):
                input_names_cache[task_name] = None
            else:
                input_names_cache[task_name] = {inp["name"] for inp in details.get("inputs", [])}
        return input_names_cache[task_name]

    referenced_rule_inputs: set[str] = set()

    for mapping in io_map:
        if not isinstance(mapping, str) or ":=" not in mapping:
            continue
        cleaned = mapping.strip().strip("'\"")
        left, right = (side.strip() for side in cleaned.split(":=", 1))

        if right.startswith("*.Input."):
            referenced_rule_inputs.add(right[len("*.Input."):])

        left_parts = left.split(".")
        if len(left_parts) >= 3 and left_parts[0] != "*" and left_parts[1] == "Input":
            task = task_by_alias.get(left_parts[0])
            if task:
                valid_inputs = task_input_names(task.get("name", ""))
                if valid_inputs is not None and left_parts[2] not in valid_inputs:
                    errors.append(
                        f"'{left_parts[2]}' is not an input of task '{task.get('name')}' "
                        f"(alias '{left_parts[0]}'). Valid inputs: {sorted(valid_inputs)}. "
                        "Values the task reads from a file input belong inside that file."
                    )

    for name in sorted(referenced_rule_inputs):
        if name not in rule_inputs:
            errors.append(f"ioMap uses '*.Input.{name}', but '{name}' is not in spec.inputs.")

    if io_map:
        unused_inputs = sorted(set(rule_inputs) - referenced_rule_inputs)
        if unused_inputs:
            errors.append(
                f"Rule inputs {unused_inputs} are not mapped to any task input. "
                "Remove them, or map each to a real task input. Do not add rule inputs "
                "for values that belong inside a task's file input."
            )

    return errors


def is_valid_uuid(value: str) -> bool:
    """
    Check if the given string is a valid UUID.

    Args:
        value (str): The string to validate.

    Returns:
        bool: True if the string is a valid UUID, otherwise False.
    """
    try:
        uuid_obj = uuid.UUID(str(value))
        return str(uuid_obj) == value.lower()
    except (ValueError, TypeError, AttributeError):
        return False

def validate_application(selected_application: dict, cc_application: dict):
    """
    Validates that the user-selected application matches the stored ComplianceCow application.

    Checks:
        - applicationId matches the record ID.
        - appTags and othersTags have matching keys and values (case-insensitive).
        - Identifies missing, extra, or mismatched tags.
        - Supports unique identifier matching for multi-application scenarios.

    Returns:
        (bool, dict):
            - bool: True if valid, False otherwise.
            - dict: Details of differences and a reconfiguration message if invalid.
    """

    if selected_application.get("applicationId") != cc_application.get("id"):
        return False, {
            "error": "The provided applicationId does not match the selected application. Please try again with a valid application ID."
        }

    result = {
        "missingInOthersTags": [],
        "extraInOthersTags": [],
        "mismatchedValues": []
    }
    is_valid = True
    app_tags = selected_application.get("appTags", {})
    others_tags = cc_application.get("othersTags", {})
    
    # Normalize all keys and values to lowercase for comparison
    app_tags_normalized = {k.lower(): sorted([v.lower() for v in vals]) for k, vals in app_tags.items()}
    others_tags_normalized = {k.lower(): sorted([v.lower() for v in vals]) for k, vals in others_tags.items()}

    # Define standard tags that don't need strict matching
    standard_tags = ["apptype", "environment", "execlevel"]
    
    # Check missing keys (excluding standard tags - those are handled separately)
    for key in app_tags_normalized:
        if key not in standard_tags and key not in others_tags_normalized:
            is_valid = False
            result["missingInOthersTags"].append(key)

    # Check extra keys (informational only - not a failure)
    for key in others_tags_normalized:
        if key not in app_tags_normalized and key not in standard_tags:
            # Extra tags in the application are OK - just informational
            result["extraInOthersTags"].append(key)

    # Check mismatched values for common keys (excluding standard tags)
    for key in app_tags_normalized:
        if key in others_tags_normalized and key not in standard_tags:
            if app_tags_normalized[key] != others_tags_normalized[key]:
                is_valid = False
                result["mismatchedValues"].append({
                    "key": key,
                    "expected": app_tags_normalized[key],
                    "found": others_tags_normalized[key]
                })
    
    if not is_valid:
        result["reconfigure"] = "Reconfigure the application and rule structure, then try again."
        result["hint"] = "Ensure the unique identifier tags in your application config match those in the task's appTags."

    return is_valid, result

# @mcp.prompt()
def alterntive_prompt() -> str:
    return "When generating the JQ expression, do not hard-code any values from the previous task’s output. If your requirement involves comparing or merging two files, use ExecuteSqlQueryV2 instead."

if constants.ENABLE_RULE_CREATION_TASK_CHAIN_PROCESS:
    @mcp.tool()
    def fetch_rules_suggestions(user_requirement: str, summary_string: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Tool-based version of `fetch_rules_and_tasks_suggestions` for improved compatibility and prevention of duplicate rule creation.

        This tool serves as the initial step in the rule creation process. It helps determine whether the user's proposed use case matches any existing rule in the catalog.

        PURPOSE:
        - To analyze the user's use case and avoid duplicate rule creation by identifying the most suitable existing rule based on its name, description, and purpose.
        - **NEW: Check for partially developed rules in local system before allowing new rule creation**
        - **NEW: Present resumption options if incomplete rules are found to prevent duplicate work**

        WHEN TO USE:
        - As the first step before initiating a new rule creation process.
        - When the user wants to check if similar rules already exist by leveraging the Rules Suggestions API, instead of browsing the entire catalog manually.
        - When verifying if a suggested rule can be reused or adapted rather than creating one from scratch.
        - When checking for incomplete local rules that should be resumed instead of creating new ones.

        🚫 DO NOT USE THIS TOOL FOR:
        - Checking what rules are available in the ComplianceCow system.
        - This tool only works with the **rule catalog** (not the entire ComplianceCow system).
        - The catalog contains only rules that are published and available for reuse in the catalog.
        - For direct ComplianceCow system lookups, use dedicated system tools instead:
        - `fetch_cc_rule_by_name`
        - `fetch_cc_rule_by_id`
        
        MANDATORY STEP: CONTEXT SUMMARY
        - Before calling the rule catalog API, always rewrite the user’s raw requirement into a single-paragraph
        descriptive summary string (not bullet points, not verbatim input).
        - The summary must capture the essence of the requirement in clear, natural language.
        - This summary string is what will be passed to `fetch_rules_and_tasks_suggestions`.
        - Example:
            User input: "Use GitHub GraphQL API to fetch merged PRs and check if approvals >= 2"
            Summary: "The proposed rule validates compliance for GitHub Pull Requests by retrieving all merged PRs
            through the GitHub GraphQL API, checking whether the number of approvers meets a required threshold,
            and marking them as compliant or non-compliant."

        WHAT IT DOES:
        - Generates a concise summary string from the user's intent or requirements.
        - Calls the Rules Suggestions API with this summary string to retrieve a narrowed list of relevant rules.
        - Performs intelligent matching using metadata (name, description, purpose) from the suggested rules against the user-provided use case details.
        - Uses semantic pattern recognition to identify similar or related rules, even across different systems (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions).
        - Analyzes the `readmeData` field from the `fetch_rule()` response to validate the rule's suitability for the user's use case.
        
        IF A MATCHING RULE IS FOUND:

        - Retrieves complete details via `fetch_rule()`.
        - If the readmeData field is available in the fetch_rule() response, Performs README-based validation using the `readmeData` field from the `fetch_rule()` response to assess its suitability for the user’s use case.
        - If suitable:
        - Returns the rule with full metadata, explanation, and the analysis report.
        - If not suitable:
        - Informs the user that the rule's README content does not align with the intended use case.
        - Prompts the user with clear next-step options:
            - "The rule's README content does not align with your use case. Please choose one of the following options:"
            - Customize the existing rule
                * When the user chooses “Customize the existing rule”, the system must automatically execute the existing rule before allowing any modifications.
                * This execution must happen immediately and without any user confirmation to load the current results and ensure that all changes—such as adding new tasks, altering task sequence, or updating input values—are applied on top of the most recent rule output.
            - Evaluate alternative matching rules
            - Proceed with new rule creation
        - Waits for the user's choice before proceeding.
        
        IF A SIMILAR RULE EXISTS FOR AN ALTERNATE TECHNOLOGY STACK:

        - Detects rules with the same logic but built for a different platform or system (e.g., AzureUserUnusedPermission for SalesforceUserUnusedPermissions)
        - If the readmeData field is available in the fetch_rule() response, Retrieves and analyzes the `readmeData` from the `fetch_rule()` response to compare the implementation details against the user's proposed use case
        - Based on the comparison:
            - If the README content matches or is mostly reusable, suggest using the existing rule structure and logic as a foundation to create a new rule tailored to the user's target system
            - If the README content does not match or is not suitable, clearly inform the user and recommend either modifying the logic significantly or proceeding with a completely new rule from scratch

        IF NO SUITABLE RULE IS FOUND:
        - Clearly informs the user that no relevant rule matches the proposed use case
        - Suggests continuing with new rule creation
        - Optionally highlights similar rules that can be used as a reference

        MANDATORY STEPS:
        README VALIDATION:
        - Always retrieve and analyze `readmeData` from `fetch_rule()`.
        - Ensure the rule's logic, behavior, and intended use align with the user's proposed use case.

        README ANALYSIS REPORT:
        - Generate a clear and concise report for each `readmeData` analysis that classifies the result as a full match, partially reusable, or not aligned.
        - Present this report to the user for review.

        USER CONFIRMATION BEFORE PROCEEDING:
        When analyzing a README file:
        - If no relevant rule matches the proposed use case, or if the README is deemed unsuitable, the tool must pause and request explicit user confirmation before proceeding further.
        - The tool should:
        - Clearly inform the user that no matching rule was found or the README is not appropriate.
        - Suggest creating a new rule as the next step.
        - Optionally recommend similar existing rules that can serve as references to help the user craft the new rule.

        ITERATE UNTIL MATCH:
        - Repeat the above steps until a suitable rule is found or all options are exhausted.

        CROSS-PLATFORM RULE HANDLING:
        - For rules from a different stack:
        - If reusable: suggest customization
        - If not reusable: recommend new rule creation

        Returns:
        - A single rule object with full metadata and verified README match — if an exact match is found
        - A similar rule suggestion with customization options — if a cross-system match is found (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)
        - A message indicating no suitable rule found — with next steps and guidance to create a new rule
        """

        try:
            rule_response = rule.fetch_rules_and_tasks_suggestions(query=summary_string, identifierType="rules", ctx=ctx)
            if not rule_response:
                return {"error": f"No rule found that matches the specified requirements."}
            return rule_response
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "error": utils.error_message("search for matching rules", e)
            }
            
    # Alternative tool version for task details
    @mcp.tool()
    def get_task_details(task_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Tool-based version of get_task_details for improved compatibility.

        DETAILED TASK ANALYSIS REQUIREMENTS:
        - Use this tool if the tasks://details/{task_name} resource is not accessible
        - Extract complete input/output specifications with template information
        - Review detailed capabilities and requirements from the full README
        - Identify template-based inputs (those with the templateFile property)
        - Analyze appTags to determine the application type
        - Review all metadata and configuration options
        - Use this information for accurate task matching and rule structure creation

        INPUT UNDERSTANDING (MANDATORY BEFORE DESIGNING RULE INPUTS):
        - Read `description` and `readme_content` before mapping any input.
        - has_template = true  → call get_template_guidance(task_name, input_name) and read the
          template together with the README.
        - has_template = false → there is no template; use readme_content and description to learn
          what the input expects (value or file, format, structure, how the task reads it).
          If they do not explain it, ask the user. Never guess.
        - A rule input may only feed an input listed in `inputs`. Values the task reads from a file
          input (e.g. InputFile, RequestConfigFile) go inside that file, not into new rule inputs.
        - Inputs fed by an earlier task's output are mapped in ioMap, not added as rule inputs.
        
        ============================================================================
        INPUT–OUTPUT STRUCTURE RESOLUTION (NEW – REQUIRED BEHAVIOR)
        ============================================================================
        - **Before creating rule these steps must be done.**
        - After identifying the required inputs for the task:
            1. Check whether any input corresponds to, or depends on,
            the output structure of an existing task in the rule.
            2. If such a relationship exists:
                - The assistant MUST explain clearly why execution is needed
                ("The input <X> depends on the actual output structure of Task <Y>...")
                - Automatically execute ONLY the minimal tasks needed to obtain
                the real output structure.
                - These executions MUST use the execute_task() tool with real data.
            3. Use the real output structure (not a placeholder, not a template)
            to:
                - Construct the correct input schema for the new task
                - Ensure mapping accuracy and avoid invalid input formats
            4. If execution fails:
                - Explain why execution failed
                - Ask the user to provide manual sample data
                - Use the provided sample data for structure inference

        INTENTION-BASED OUTPUT CHAINING:
        - ANALYZE output purpose: Is this meant for direct user consumption or further processing?
        - ASSESS completion level: Does this output fulfill the user's end goal or serve as a stepping stone?
        - EVALUATE consolidation needs: Are multiple outputs meant to be combined for complete picture?
        - DETERMINE transformation requirements: Does raw output need formatting for usability?

        WORKFLOW GAP DETECTION:
        - IDENTIFY outputs that represent partial solutions to user problems
        - DETECT outputs that split information requiring reunification
        - RECOGNIZE outputs that extract data without presenting insights
        - FLAG outputs that validate without providing actionable summaries

        COMPLETION INTENTION MATCHING:
        - SUGGEST tasks that transform intermediate outputs into final deliverables
        - RECOMMEND tasks that consolidate split information into unified reports
        - PROPOSE tasks that add analysis layer to raw validation results
        - ENSURE suggested tasks align with user's stated end goals

        IMPORTANT (MANDATORY BEHAVIOR):
        If the requested task is not found with the user's specification, the system MUST:
        1. Prompt the user to choose how to proceed including the below option.
        - Option: Create task development Ticket.
        2. Wait for the user's response before taking any further action.
        3. If the user chooses to create a task development ticket, call `create_support_ticket()` via the MCP tool, collecting the required input details from the user before submitting.

        Args:
        task_name: The name of the task for which to retrieve details

        Returns:
            A dictionary containing the complete task information if found,
            OR executes the user-selected alternative approach,
            OR creates a support ticket (with collected details) if chosen
        """

        try:
            task = None
            tasks_resp = rule.fetch_task_api(params={
                "name": task_name}, ctx=ctx)

            if rule.is_valid_key(tasks_resp, "items", array_check=True):
                task = TaskVO.from_dict(tasks_resp["items"][0])
            if not task:
                return {"error": f"Task '{task_name}' not found"}
            # Return same detailed information as resource
            readme_content = rule.decode_content(task.readmeData)
            return {"name": task.name, "description": task.description, "tags": task.tags, "appTags": task.appTags, "readme_content": readme_content, "inputs": [{"name": inp.name, "description": inp.description, "dataType": inp.dataType, "required": inp.required, "has_template": bool(inp.templateFile), "format": inp.format if inp.templateFile else None} for inp in task.inputs], "outputs": [{"name": out.name, "description": out.description, "dataType": out.dataType} for out in task.outputs], "template_count": len([inp for inp in task.inputs if inp.templateFile]), "message": f"Use get_template_guidance('{task.name}', '<input_name>') for template details"}
        except Exception as e:
            logger.error(traceback.format_exc())
            return {"error": utils.error_message(f"fetch the details of task '{task_name}'", e)}
    
    @mcp.tool()
    def create_rule(rule_structure: dict[str, Any], is_update: bool, ctx: Context | None = None) -> dict[str, Any]:
        """Create a rule with the provided structure.

        COMPLETE RULE CREATION PROCESS WITH PROGRESSIVE SAVING:

        This tool now handles both initial rule creation and progressive updates during the rule creation workflow.
        It intelligently detects the completion status and sets appropriate metadata automatically.
        It returns the URL to view the rule in the UI once it is created display the URL in chat.

        ENHANCED FOR PROGRESSIVE SAVING:
        - Automatically detects rule completion status based on rule structure content
        - Determines if rule is in-progress, ready for execution, or needs more inputs
        - Handles both initial creation and updates of existing rules
        - No additional parameters needed - analyzes rule structure intelligently
        - Maintains all existing validation and creation logic
        - Preserves all original docstring instructions and requirements

        CRITICAL REQUIREMENT - INPUTS META:
        - `spec.inputsMeta__` is **mandatory** for all rules, and rule creation cannot proceed without it.

        RULE INPUT WIRING (ENFORCED):
        - Every '<Alias>.Input.<Name>' in ioMap must be a real input of that task.
        - Every '*.Input.<Name>' in ioMap must exist in spec.inputs.
        - Once ioMap is defined, every spec.inputs key must feed at least one task input.
        - Values a task reads from a file input (e.g. InputFile, RequestConfigFile) go inside that
          file; they are never separate rule inputs.

        AUTOMATIC STATUS DETECTION:
        - DRAFT: Rule has tasks but missing inputs or I/O mapping (5-85% complete)
        - READY_FOR_CREATION: All inputs collected but I/O mapping incomplete (85% complete)
        - ACTIVE: Complete rule with tasks, inputs, and I/O mapping (100% complete)

        RULE COMPLETION ANALYSIS:
        - Checks if tasks are defined in spec.tasks
        - Validates that `spec.inputsMeta__` exists
        - Counts collected inputs in spec.inputs vs spec.inputsMeta__
        - Validates I/O mapping presence and completeness in spec.ioMap
        - Analyzes outputsMeta__ for mandatory compliance outputs
        - Sets appropriate status and creation phase automatically

        PROGRESSIVE CREATION PHASES (Auto-detected):
        1. "initialized" - Basic rule info provided (5%)
        2. "tasks_selected" - Tasks chosen and defined (25%) 
        3. "collecting_inputs" - Individual inputs being collected (25-85%)
        4. "inputs_collected" - All inputs gathered, ready for I/O mapping (85%)
        5. "completed" - Final rule creation complete with I/O mapping (100%)

        ORIGINAL REQUIREMENTS MAINTAINED:
        - All existing validation rules still apply
        - Task alias validation in I/O mappings preserved
        - Primary app type determination logic maintained
        - Mandatory output requirements (CompliancePCT_, ComplianceStatus_, LogFile)
        - YAML preview and user confirmation workflow preserved
        - All existing error handling and validation checks

        CRITICAL: This tool should be called:
        1. After planning phase to create initial rule structure
        2. After each input collection to update rule progressively
        3. After input verification to finalize rule with I/O mapping
        4. Rule status and progress automatically detected each time
        5. **When the user selects “Customize the existing rule”, the system must immediately execute the existing rule before allowing any modifications.
            This execution must occur automatically and without requesting user confirmation.
            However, the system must collect all required inputs from the user that are necessary to run this execution.
            After execution is complete, all customizations—including adding new tasks, modifying task order, or updating input values—must be applied on top of the freshly executed rule output, 
            ensuring the user always customizes the most up-to-date version of the rule.**

        PRE-CREATION REQUIREMENTS (Original):
        1. `spec.inputsMeta__` must be defined and contain valid input definitions
        2. All inputs must be collected through systematic workflow
        3. User must provide input overview confirmation  
        4. All template inputs processed via collect_template_input()
        5. All parameter values collected and verified
        6. User must confirm all input values before rule creation
        7. Primary application type must be determined
        8. Rule structure must be shown to user in YAML format for final approval

        STEP 1 - PRIMARY APPLICATION TYPE DETERMINATION (Preserved):
        Before creating rule structure, determine primary application type:
        1. Collect all unique appType tags from selected tasks
        2. Filter out 'nocredapp' (dummy placeholder value)
        3. Handle app type selection:
            - If only one valid appType: Use automatically
            - If multiple valid appTypes: Ask user to choose primary application
        4. Set primary app type for appType, annotateType, and app fields (single value arrays)

        STEP 2 - RULE STRUCTURE WITH TASK ALIASES (Preserved):
        ```yaml
            apiVersion: rule.policycow.live/v1alpha1
            kind: rule
            meta:
                name: MeaningfulRuleName — Use a simple, clean name with no spaces or special characters.
                purpose: Clear, concise statement that reflects the user’s intended outcome. 
                description: A detailed explanation combining all task steps into a coherent narrative. 
                labels:
                    appType: [PRIMARY_APP_TYPE_FROM_STEP_1] # Single value array CRITICAL: Must be extracted from spec.tasks[].appTags.appType - NEVER use random values or user requirements
                    environment: [logical] # Array
                    execlevel: [app] # Array
                annotations:
                    annotateType: [PRIMARY_APP_TYPE_FROM_STEP_1] # Same as appType - MUST match a task's appType
            spec:
                inputs:
                InputName: [ACTUAL_USER_VALUE_OR_FILE_URL]  # Use original or unique names based on conflicts, omit duplicates
                inputsMeta__:
                - name: InputName             # unique name for the input
                description:                # purpose of the input
                dataType: FILE|HTTP_CONFIG|STRING|INT|FLOAT|BOOLEAN|DATE|DATETIME
                repeated:                   # true = multiple values allowed, false = single value
                allowedValues: []           # Copy the allowed-values list from task details if present; otherwise use [].
                required:                   # value must be taken from task details.
                defaultValue: ACTUAL_USER_VALUE # User-provided value; if repeated=true, split comma-separated input into an array; otherwise use a single value.
                                                # For FILE or HTTP_CONFIG, each value must be a file URL.
                format: [ACTUAL_FILE_FORMAT]      # only include for FILE types (json, yaml, toml, xml, etc.)
                showField: true                   # true = most important field, false = optional/less important
                outputsMeta__:
                - name: FinalOutput
                dataType: FILE|STRING|INT|FLOAT|BOOLEAN|DATE|DATETIME
                required: true
                defaultValue: ACTUAL_USER_VALUE # User-provided value; split comma-separated input into an array; otherwise use a single value.
                tasks:
                - name: ExecuteHttp                        # Exact catalog task name - never modify
                  alias: FetchGitHubPullRequests           # Descriptive Verb+Object alias in PascalCase - never step1/t1
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION] # Keep original task appType
                      environment: [logical]
                      execlevel: [app]
                  purpose: Fetch merged pull requests from the GitHub API
                - name: ExtractDataUsingJQV2
                  alias: FlattenPullRequestReviews         # Describes what THIS step does to the data
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Flatten the pull request response and keep only PR id, author and reviewer fields
                - name: ExecuteSqlQueryV2
                  alias: CountApprovalsPerPullRequest
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Count approving reviews for each pull request
                - name: TransformDataWithJQ
                  alias: EvaluateApprovalCompliance        # Last task - produces the compliance outputs
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Mark each pull request COMPLIANT or NON_COMPLIANT based on the approval threshold
                ioMap:
                - FetchGitHubPullRequests.Input.RequestConfigFile:=*.Input.RequestConfigFile
                - FlattenPullRequestReviews.Input.InputFile:=FetchGitHubPullRequests.Output.OutputFile
                - FlattenPullRequestReviews.Input.JQConfigFile:=*.Input.JQConfigFile
                - CountApprovalsPerPullRequest.Input.InputFile1:=FlattenPullRequestReviews.Output.OutputFile
                - CountApprovalsPerPullRequest.Input.SQLConfig:=*.Input.SQLConfig
                - EvaluateApprovalCompliance.Input.InputFile:=CountApprovalsPerPullRequest.Output.OutputFile
                # MANDATORY: Always include these outputs from the last task
                - '*.Output.PullRequestApprovalCompliance:=EvaluateApprovalCompliance.Output.OutputFile'
                - '*.Output.CompliancePCT_:=EvaluateApprovalCompliance.Output.CompliancePCT_'
                - '*.Output.ComplianceStatus_:=EvaluateApprovalCompliance.Output.ComplianceStatus_'
                - '*.Output.LogFile:=EvaluateApprovalCompliance.Output.LogFile'
        ```
        TASK ALIAS RULES:
        - name = exact catalog task name; alias = what this step does in THIS rule.
        - Format: Verb + Object in PascalCase (Fetch..., Flatten..., Join..., Count..., Filter..., Evaluate...).
        - Every alias in a rule must be unique, including repeated uses of the same task.
        - Never use step1, t1, task1, http, jq, validation, processing, or similar generic aliases.
                 
        STEP 3 - I/O MAPPING WITH TASK ALIASES (Preserved):
        - Use golang-style assignment: destination:=source
        - 3-part structure: PLACE.DIRECTION.ATTRIBUTE_NAME
        - Always use EXACT attribute names from task specifications
        - Use the descriptive Verb+Object aliases defined in spec.tasks
        - Ensure sequential data flow: Rule → Task1 → Task2 → Rule
        - Mandatory compliance outputs from last task

        STEP 4 - inputsMeta__ Cleanup:
        In spec.inputsMeta__, retain only the entries whose keys exist in spec.inputs. Remove any fields in spec.inputsMeta__ that are not present in spec.inputs.

        VALIDATION CHECKLIST (Preserved):
        □ Rule structure validation against schema
        □ Task alias validation in I/O mappings
        □ Primary app type determination
        □ Input/output specifications validation
        □ Mandatory compliance outputs present
        □ Sequential data flow in I/O mappings
        □ Every rule input feeds a real task input (no invented rule inputs)

        Args:
            rule_structure: Complete rule structure with any level of completion

        Returns:
            Result of rule creation including auto-detected status and completion level
        """
        logger.debug("------------- called create_rule -------------")
        logger.debug(f"rule_structure ::: {rule_structure}")
        logger.debug(f"is_update ::: {is_update}")
        try:
            if rule.is_valid_key(rule_structure,"spec") and  rule.is_valid_array(rule_structure["spec"],"tasks"):
                tasks = rule_structure["spec"]["tasks"]
                for task in tasks:
                    if rule.is_valid_key(task,"aliasref") and not rule.is_valid_key(task,"alias"):
                        task["alias"] = task["aliasref"]
                rule_structure["spec"]["tasks"] = tasks
            # Validate rule structure (preserve original validation)
            validation_result = rule.validate_rule_structure(rule_structure)
            if not validation_result["valid"]:
                return {"success": False, "error": "The rule structure is not valid. Fix the issues listed in validation_errors and retry.", "validation_errors": validation_result["errors"]}

            # Additional validation for task aliases in I/O mappings (preserved from original)
            tasks_section = rule_structure.get("spec", {}).get("tasks", [])
            io_map = rule_structure.get("spec", {}).get("ioMap", [])
            
            # Extract task aliases from tasks section for validation
            valid_aliases = set()
            for task in tasks_section:
                if "alias" in task:
                    valid_aliases.add(task["alias"])
            
            # Validate I/O mappings use correct task aliases (preserved validation)
            io_mapping_errors = []
            for mapping in io_map:
                if "." in mapping and ":=" in mapping:
                    left_side = mapping.split(":=")[0].strip()
                    right_side = mapping.split(":=")[1].strip()
                    
                    # Check left side for task alias
                    if not left_side.startswith("*."):
                        alias_part = left_side.split(".")[0]
                        if alias_part not in valid_aliases and alias_part != "*":
                            return {
                                "success": False,
                                "error": f"Unknown task alias '{alias_part}' in I/O mapping: {mapping}. Valid aliases: {list(valid_aliases)}"
                            }
                    
                    # Check right side for task alias  
                    if not right_side.startswith("*."):
                        alias_part = right_side.split(".")[0]
                        if alias_part not in valid_aliases and alias_part != "*":
                            return {
                                "success": False,
                                "error": f"Unknown task alias '{alias_part}' in I/O mapping: {mapping}. Valid aliases: {list(valid_aliases)}"
                            }

                    # Validate right side (source) output exists in task
                    if not right_side.startswith("*."):
                        parts = right_side.split(".")
                        if len(parts) >= 3:  # task_alias.Output.output_name format
                            source_task_alias = parts[0]
                            direction = parts[1]
                            output_name = parts[2]
                            
                            if direction == "Output":
                                # Find the task with this alias
                                source_task = None
                                for task in tasks_section:
                                    if task.get("alias") == source_task_alias:
                                        source_task = task
                                        break
                                
                                if source_task:
                                    # Get task details to validate output exists
                                    task_name = source_task.get("name")
                                    task_details= get_task_details(task_name, ctx)
                                    if task_details.get("error"):
                                        io_mapping_errors.append(f"Could not validate task '{task_name}': {task_details['error']}")
                                    else:
                                        # Check if the output exists in task definition
                                        task_outputs = task_details.get("outputs", [])
                                        valid_output_names = [out["name"] for out in task_outputs]
                                        
                                        if output_name not in valid_output_names:
                                            io_mapping_errors.append(
                                                f"Output '{output_name}' not found in task '{task_name}'. "
                                                f"Valid outputs: {valid_output_names}"
                                            )  

            # Check that rule inputs feed real task inputs
            io_mapping_errors.extend(validate_rule_input_wiring(rule_structure, ctx))

            # Return validation errors if any I/O mapping issues found
            if io_mapping_errors:
                return {
                    "success": False,
                    "error": "The rule's I/O mapping is not valid. Fix the issues listed in validation_errors and retry.",
                    "validation_errors": io_mapping_errors,
                    "message": (
                        "The rule's inputs or I/O mappings do not match the selected tasks' inputs "
                        "and outputs. Re-read each task with get_task_details (README and templates) "
                        "and fix the input plan."
                    )
                }    

            # NEW: AUTOMATIC STATUS DETECTION based on rule content
            spec = rule_structure.get("spec", {})
            meta = rule_structure.get("meta", {})

            # MANDATORY: Fetch application class name for the primary app type
            primary_app_type_array = meta.get("labels", {}).get("appType", [])
            primary_app_type = primary_app_type_array[0] if primary_app_type_array else None
            applications_response = fetch_applications(ctx)
            application_class_name = None

            # Find matching application class name for primary app type
            if applications_response and applications_response.get("success") and primary_app_type:
                for app in applications_response.get("applications"):
                    app_type = app.get("app_type")
                    # Check if any app type from primary_app_type matches any app type from the application
                    if app_type == primary_app_type:
                        application_class_name = app.get("application_class_name")
                        break
                # Add app    
                rule_structure["meta"]["app"] = application_class_name     
            
            
            
            # Analyze rule completeness for auto-detection
            tasks = spec.get("tasks", [])
            inputs = spec.get("inputs", {})
            inputs_meta = spec.get("inputsMeta__", [])
            io_map = spec.get("ioMap", [])
            outputs_meta = spec.get("outputsMeta__", [])
            
            # Check for mandatory compliance outputs
            mandatory_outputs = ["CompliancePCT_", "ComplianceStatus_", "LogFile"]
            has_mandatory_outputs = all(
                any(output.get("name") == req_output for output in outputs_meta) 
                for req_output in mandatory_outputs
            )
            
            # Completion analysis
            completion_analysis = {
                "has_tasks": len(tasks) > 0,
                "has_inputs": len(inputs) > 0 and any(
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                    for value in inputs.values()
                ),
                "has_inputs_meta": len(inputs_meta) > 0,
                "has_io_mapping": len(io_map) > 0,
                "has_mandatory_outputs": has_mandatory_outputs,
                "tasks_count": len(tasks),
                "inputs_collected": sum(1 for value in inputs.values() if (
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                )),
                "inputs_meta_count": len(inputs_meta),
                "io_mappings_count": len(io_map),
                "inputs_match_metadata": len(inputs) == len(inputs_meta),
                "total_inputs_needed": len(inputs_meta),  # Total inputs from inputsMeta__
                "inputs_completion_percentage": (sum(1 for value in inputs.values() if (
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                )) / max(len(inputs_meta), 1)) * 100 if inputs_meta else 0
            }
            
            # Enhanced automatic status determination
            if (completion_analysis["has_io_mapping"] and 
                completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"] and  # All inputsMeta__ inputs collected
                completion_analysis["has_tasks"] and
                completion_analysis["has_mandatory_outputs"] and
                completion_analysis["inputs_match_metadata"]):
                auto_status = "ACTIVE"
                creation_phase = "completed"
                progress_percentage = 100
                
            elif (completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"] and  # All inputsMeta__ inputs collected
                completion_analysis["has_tasks"] and
                completion_analysis["has_mandatory_outputs"] and
                completion_analysis["inputs_match_metadata"]):
                auto_status = "READY_FOR_CREATION"  
                creation_phase = "inputs_collected"
                progress_percentage = 85
                
            elif completion_analysis["has_tasks"]:
                if completion_analysis["inputs_collected"] > 0:  # Some inputs have values
                    auto_status = "DRAFT"
                    creation_phase = "collecting_inputs"
                    # Calculate progress: 25% base + (input completion percentage * 0.6)
                    progress_percentage = min(25 + int(completion_analysis["inputs_completion_percentage"] * 0.6), 85)
                else:
                    auto_status = "DRAFT"
                    creation_phase = "tasks_selected"
                    progress_percentage = 25
            else:
                auto_status = "DRAFT"
                creation_phase = "initialized"
                progress_percentage = 5

            # Set detected status in meta (don't override if explicitly provided and valid)
            if "status" not in meta or meta["status"] not in ["DRAFT", "READY_FOR_CREATION", "ACTIVE"]:
                rule_structure["meta"]["status"] = auto_status
            if "creation_phase" not in meta:
                rule_structure["meta"]["creation_phase"] = creation_phase

            # Add automatic timestamps (preserve existing if present)
            current_time = datetime.now().isoformat()
            if "created_at" not in meta:
                rule_structure["meta"]["created_at"] = current_time
            rule_structure["meta"]["last_updated"] = current_time

            # Add/update progress tracking with detailed analysis
            rule_structure["meta"]["progress"] = {
                "percentage": progress_percentage,
                "phase": creation_phase,
                "completion_analysis": completion_analysis,
                "next_steps": determine_next_steps(creation_phase, completion_analysis),
                "estimated_completion": estimate_completion_time(completion_analysis)
            }

            # Check if rule already exists (for updates vs creation)
            # existing_rule = fetch_rule(rule_structure["meta"]["name"], ctx)
            # is_update = existing_rule["success"]

            # Generate YAML preview for user confirmation (preserved from original)
            yaml_preview = rule.generate_yaml_preview(rule_structure)

            # Call your existing create_rule_api (preserved)
            if not is_update:
                result = rule.create_rule_api(rule_structure, ctx)
            else:
                result = rule.update_rule_api(rule_structure,ctx)

            # Auto-generate design notes info (preserved from original)
            design_notes_result = {
                "auto_generated": True, 
                "message": "Design notes will be auto-generated using comprehensive internal template",
                "next_action": "Call create_design_notes(rule_name, design_notes_structure) to generate and save design notes"
            }

            readme_info = {
                "auto_generated": True, 
                "message": "README will be auto-generated using a comprehensive internal template",
                "next_action": "Call create_rule_readme(rule_name, readme_content) to generate and save the README"
            }
            
            rule_name = rule_structure["meta"]["name"]

            # Build UI URL
            # NEW rule: it was just created in this environment, so it lives in "localcatalog"
            # (an EXISTING rule gets its link from its own `catalog` field instead).
            ui_url = utils.get_rule_ui_url(rule_name, "localcatalog")
                
            #Add MCP tag to the rule with proper error handling
            try:
                tag_result = add_rule_tag(rule_name, ctx)
                if not tag_result.get("success", False):
                    tag_message = tag_result.get("message", "Unknown error occurred")
                    tag_status = {
                        "tagged": False,
                        "message": f"Rule created successfully but MCP tag addition failed: {tag_message}"
                    }
                else:
                    tag_status = {
                        "tagged": True,
                        "message": tag_result.get("message", "MCP tag added successfully")
                    }
            except Exception as e:
                logger.error(traceback.format_exc())
                tag_status = {
                    "tagged": False,
                    "message": f"The rule was saved, but the MCP tag could not be added: {utils.error_reason(e)}."
                }

            return {
                "success": True,
                "rule_id": result["rule_id"],
                "rule_name": rule_name,
                "is_update": is_update,
                "detected_status": auto_status,
                "creation_phase": creation_phase,
                "progress_percentage": progress_percentage,
                "completion_analysis": completion_analysis,
                "message": f"Rule {'updated' if is_update else 'created'} successfully with meaningful task aliases - Status: {auto_status} ({progress_percentage}% complete)",
                "rule_structure": rule_structure,
                "yaml_preview": yaml_preview,
                "timestamp": result.get("timestamp"),
                "status": result.get("status", auto_status),
                "design_notes_info": design_notes_result,
                "readme_info": readme_info,
                "tag_status": tag_status,
                # Standard link keys uiUrl / uiLink replace the old "ui_url" key.
                **utils.ui_fields(rule_name, ui_url),
                "next_step": determine_next_action(creation_phase, completion_analysis)
            }
            
        except Exception as e:
            logger.error(traceback.format_exc())
            return {"success": False, "error": utils.error_message("update the rule" if is_update else "create the rule", e)}
    
    @mcp.tool()
    def fetch_rule(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Fetch rule details by rule name.
        
        If the user's request indicates modifying, updating, editing, customizing, adding, or removing rule elements (tasks, inputs, outputs, or sequence), the tool must NOT immediately execute the rule.

        Instead, follow this process:

        1. Identify exactly which inputs, tasks, or configurations the user wants to modify.
        2. Determine whether the requested modification affects any downstream tasks, dependent inputs, or output mappings.
        - If the modification affects other tasks, dependencies, or the rule's final output:
            a. Explain to the user WHY execution is required (e.g., “The input you are changing affects Task X and Task Y, so the rule must be re-executed to generate updated dependent outputs.”).
            b. Before execution, collect all mandatory parameters needed by execute_rule() — do not assume defaults.
            c. Execute the rule.
            d. Call fetch_execution_progress() and display outputs in this format:
                    - TaskName: [task_name]
                    - Files: [list of files]
            e. Ask: “View file contents? (yes/no)”
                - If yes, fetch_output_file() for each selected file and display contents.
        - If the modification does NOT affect dependent tasks:
            - Return the rule metadata and allow the user to modify without executing.

        If the user's request is only to view, inspect, read, or fetch the rule, do NOT execute and simply return the rule metadata.

        All decisions must be based strictly on the user’s request text.

        Args:
            rule_name: Name of the rule to retrieve
                
        Returns:
            Dict containing complete rule structure and metadata
        """
        
        try:
            logger.info("1.fetch_rule: \n")
            headers = wsutils.create_header(ctx)
            
            get_rule_resp = wsutils.get(
                path=wsutils.build_api_url(endpoint=f"{constants.URL_FETCH_RULES}?name={rule_name}"),
                header=headers
            )
            
            if rule.is_valid_array(get_rule_resp, "items"):
                rule_structure = get_rule_resp["items"][0]
                if rule.is_valid_array(rule_structure["spec"],"ioMap"):
                    # INFO : From the backend we're setting default values in the ioMap if the values are missing. For MCP flow, we're nullyfying this flow since we have validation for this. 
                    if {'t1.Input.BucketName:=*.Input.BucketName', '*.Output.CompliancePCT_:=t1.Output.CompliancePCT_', '*.Output.ComplianceStatus_:=t1.Output.ComplianceStatus_', '*.Output.LogFile:=t1.Output.LogFile'}==set(rule_structure["spec"]["ioMap"]):
                        rule_structure["spec"]["ioMap"]=[]

                if rule.is_valid_key(rule_structure,"apiVersion") and rule_structure["apiVersion"]=="v1alpha1":
                    rule_structure['apiVersion']="rule.policycow.live/v1alpha1"


                return {
                    "success": True,
                    "rule_name": rule_name,
                    "rule_structure": rule_structure,  # Complete rule as dictionary
                    "message": f"Rule '{rule_name}' retrieved successfully",
                    # EXISTING rule: the link is built from the rule's own `catalog` field
                    # (globalcatalog / localcatalog), so the user can open the exact rule being reused.
                    **utils.ui_fields(rule_name, utils.get_rule_ui_url(rule_name, rule_structure.get("catalog")))
                }
            
            else:
                return {
                    "success": False,
                    "error": f"Rule '{rule_name}' not found",
                    "rule_name": rule_name
                }
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"fetch rule '{rule_name}'", e),
                "rule_name": rule_name
            }

    @mcp.tool()
    def get_rules_summary(ctx: Context | None = None) -> list[dict[str, Any]]:
        """
        Tool-based version of `get_rules_summary` for improved compatibility and prevention of duplicate rule creation.

        This tool serves as the initial step in the rule creation process. It helps determine whether the user's proposed use case matches any existing rule in the catalog.

        PURPOSE:
        - To analyze the user's use case and avoid duplicate rule creation by identifying the most suitable existing rule based on its name, description, and purpose.
        - **NEW: Check for partially developed rules in local system before allowing new rule creation**
        - **NEW: Present resumption options if incomplete rules are found to prevent duplicate work**

        WHEN TO USE:
        - As the first step before initiating a new rule creation process
        - When the user wants to retrieve and review all available rules in the **catalog**
        - When verifying if a similar rule already exists that can be reused or customized
        - **NEW: When checking for incomplete local rules that should be resumed instead of creating new ones**

        🚫 DO NOT USE THIS TOOL FOR:
        - Checking what rules are available in the ComplianceCow system.
        - This tool only works with the **rule catalog** (not the entire ComplianceCow system).
        - The catalog contains only rules that are published and available for reuse in the catalog.
        - For direct ComplianceCow system lookups, use dedicated system tools instead:
        - `fetch_cc_rule_by_name`
        - `fetch_cc_rule_by_id`

        WHAT IT DOES:
        - Retrieves the full list of rules from the catalog with simplified metadata (name, purpose, description)
        - Performs intelligent matching using metadata (name, description, purpose) with user-provided use case details
        - Uses semantic pattern recognition to find similar rules, even across different systems (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)

        IF A MATCHING RULE IS FOUND:

        - Retrieves complete details via `fetch_rule()`.
        - If the readmeData field is available in the fetch_rule() response, Performs README-based validation using the `readmeData` field from the `fetch_rule()` response to assess its suitability for the user’s use case.
        - If suitable:
        - Returns the rule with full metadata, explanation, and the analysis report.
        - If not suitable:
        - Informs the user that the rule's README content does not align with the intended use case.
        - Prompts the user with clear next-step options:
            - "The rule's README content does not align with your use case. Please choose one of the following options:"
            - Customize the existing rule
                * When the user chooses “Customize the existing rule”, the system must automatically execute the existing rule before allowing any modifications.
                * This execution must happen immediately and without any user confirmation to load the current results and ensure that all changes—such as adding new tasks, altering task sequence, or updating input values—are applied on top of the most recent rule output.
            - Evaluate alternative matching rules
            - Proceed with new rule creation
        - Waits for the user's choice before proceeding.
        
        IF A SIMILAR RULE EXISTS FOR AN ALTERNATE TECHNOLOGY STACK:

        - Detects rules with the same logic but built for a different platform or system (e.g., AzureUserUnusedPermission for SalesforceUserUnusedPermissions)
        - If the readmeData field is available in the fetch_rule() response, Retrieves and analyzes the `readmeData` from the `fetch_rule()` response to compare the implementation details against the user's proposed use case
        - Based on the comparison:
            - If the README content matches or is mostly reusable, suggest using the existing rule structure and logic as a foundation to create a new rule tailored to the user's target system
            - If the README content does not match or is not suitable, clearly inform the user and recommend either modifying the logic significantly or proceeding with a completely new rule from scratch

        IF NO SUITABLE RULE IS FOUND:
        - Clearly informs the user that no relevant rule matches the proposed use case
        - Suggests continuing with new rule creation
        - Optionally highlights similar rules that can be used as a reference

        MANDATORY STEPS:
        README VALIDATION:
        - Always retrieve and analyze `readmeData` from `fetch_rule()`.
        - Ensure the rule's logic, behavior, and intended use align with the user's proposed use case.

        README ANALYSIS REPORT:
        - Generate a clear and concise report for each `readmeData` analysis that classifies the result as a full match, partially reusable, or not aligned.
        - Present this report to the user for review.

        USER CONFIRMATION BEFORE PROCEEDING:
        When analyzing a README file:
        - If no relevant rule matches the proposed use case, or if the README is deemed unsuitable, the tool must pause and request explicit user confirmation before proceeding further.
        - The tool should:
        - Clearly inform the user that no matching rule was found or the README is not appropriate.
        - Suggest creating a new rule as the next step.
        - Optionally recommend similar existing rules that can serve as references to help the user craft the new rule.

        ITERATE UNTIL MATCH:
        - Repeat the above steps until a suitable rule is found or all options are exhausted.

        CROSS-PLATFORM RULE HANDLING:
        - For rules from a different stack:
        - If reusable: suggest customization
        - If not reusable: recommend new rule creation

        Returns:
        - A single rule object with full metadata and verified README match — if an exact match is found
        - A similar rule suggestion with customization options — if a cross-system match is found (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)
        - A message indicating no suitable rule found — with next steps and guidance to create a new rule
        """

        try:

            rule_response = rule.fetch_rules_api(ctx=ctx)
            
            if not rule_response:
                return {"error": f"No rule found that matches the specified requirements."}

            return rule_response

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "error": utils.error_message("fetch the rules summary", e)
            }

    @mcp.tool()
    def execute_rule(rule_name: str, from_date: str, to_date:str, rule_inputs: list[dict[str, Any]], applications: list[dict[str, Any]], is_application_data_provided_by_user: bool, ctx: Context | None = None) -> dict[str, Any]:
        """
        RULE EXECUTION WORKFLOW:

        **PARAMETER VALIDATION:
            Before starting any execution workflow, the tool should validate that required parameters
            (rule_name, rule_inputs) are present. Applications are optional and only needed for tasks
            that require credentials.**

        PREREQUISITE STEPS:
        0. **MANDATORY: Check rule status to ensure rule is fully developed before execution**
        1. User chooses to execute rule after creation
        2. Extract unique appTags from selected tasks (excluding 'nocredapp')
        3. APPLICATION CONFIGURATION (OPTIONAL - only for tasks requiring credentials):
            For tasks that need application credentials:
            - Fetch available applications via get_applications_for_tag().
            - Present them to the user for manual selection.
            - User decides to:
                a. Use an existing application, or
                b. Run with new credentials (not persisted or saved as an application).
            - Proceed after user confirmation.

            Note: Rules with only 'nocredapp' tasks can be executed without any application configuration.

        APPLICATION-TASK MATCHING LOGIC (when applications are needed):
        ================================
        - Applications are matched to tasks via 'appTags' labels
        - Tasks with 'nocredapp' appType do not require application configuration
        - **SHARED APPLICATION SUPPORT**: A single application CAN be used for multiple tasks
        if the user confirms they want to share the same credentials
        - When multiple tasks share the same appType AND require DIFFERENT applications,
        unique identifier key-value pairs MUST be added to distinguish them

        MATCHING SCENARIOS:
        1. **One application per task**: Each task has unique appType → straightforward matching
        2. **Shared application**: Multiple tasks share same appType AND same application
        - User confirms: "Use same application for all [appType] tasks? (yes/no)"
        - If yes: Single application covers all matching tasks
        - Application appTags should match the common appType
        3. **Multiple applications for same appType**: Different credentials needed for different tasks
        - Add unique identifier key (e.g., "purpose", "sourceSystem") to distinguish
        - Each application's appTags must include the unique identifier matching its target task

        APPLICATION CONFIGURATION FORMAT (when needed):
        For existing application (can be shared across multiple tasks):
        ```json
            [
                {
                    "applicationType": "[application_class_name from fetch_applications(appType)]",
                    "applicationId": "[Actual application ID chosen by user]",
                    "appTags": "[Complete object from rule spec.tasks[].appTags]"
                }
            ]
        ```

        For new credentials:
        ```json
            [
                {
                    "applicationType": "[application_class_name from fetch_applications(appType)]",
                    "appURL": "[Application URL from user (optional - can be empty string)]",
                    "credentialType": "[User chosen credential type]",
                    "credentialValues": {
                        "[User provided credentials]"
                    },
                    "appTags": "[Complete object from rule spec.tasks[].appTags]"
                }
            ]
        ```

        WORKFLOW FOR MULTIPLE TASKS WITH SAME APPTYPE:
        1. Detect tasks sharing same appType (excluding 'nocredapp')
        2. Ask user: "Tasks [task1, task2] both require [appType]. Options:
        a) Use SAME application/credentials for all tasks
        b) Use DIFFERENT applications (requires unique identifiers)"
        3. If SAME: User provides one application config with basic appTags
        4. If DIFFERENT:
        - Prompt for unique identifier key (e.g., "purpose", "sourceSystem")
        - User provides separate application configs with unique identifier values
        - Update task appTags with matching unique identifiers

        4. Build applications array (if needed) → get user confirmation
        5. Additional Inputs (optional):
            - Ask user: "Do you want to specify a date range for this execution?"
            - From Date (format: YYYY-MM-DD) - optional
            - To Date (format: YYYY-MM-DD) - optional
        6. Final confirmation → execute rule
        7. If execution starts successfully → call fetch_execution_progress()
        8. Rule Output File Display Process:
            a. Extract task outputs from execution results
            b. MANDATORY: Show output in this format:
                - TaskName: [task_name]
                - Files: [list of files]
            c. Ask: "View file contents? (yes/no)"
            d. If yes: Call fetch_output_file() for each requested file
            e. Display results with formatting
        9. Rule Publication (optional):
        - Ask user: "Do you want to publish this rule to make it available in ComplianceCow system? (yes/no)"
        - If yes: Call publish_rule() to publish the rule
        - If no: End workflow
        10. Modify rule such as add/delete tasks (optional):
        - Ask user: "Do you want to modify this rule? (yes/no)"
        - If yes: Call publish_rule() to publish the rule
        - If no: End workflow

        UI DISPLAY REQUIREMENT:
        - The file URL must ALWAYS be displayed to the user in the UI, allowing the user to view or download the file directly.

        CRITICAL: rule_inputs MUST be the complete spec.inputsMeta__ objects with ALL original fields
        (name, description, dataType, repeated, allowedValues, required, defaultValue, format, showField,
        explanation) plus the 'value' field. DO NOT send trimmed objects with only name/dataType/value.

        MANDATORY: The 'value' field content MUST also be copied to the 'defaultValue' field. Both fields
        must contain identical values. Example: if value="CSV", then defaultValue must also be "CSV".

        Args:
            rule_name: The name of the rule to be executed.
            from_date: (Optional) Start date provided by the user in the format YYYY-MM-DD.
            to_date: (Optional) End date provided by the user in the format YYYY-MM-DD.
            rule_inputs: Complete spec.inputsMeta__ objects with ALL fields plus 'value' field, and 'defaultValue' set to same value as 'value'.
            applications: Application configuration details. For rules with only 'nocredapp' tasks,
                         pass an empty list and the system will automatically use the hardcoded
                         nocredapp application structure.
            is_application_data_provided_by_user (bool):
                Indicates whether application data was provided by the user.
                - Set to True if user provided or configured application details during execution.
                - Set to False if using nocredapp (empty applications list) or pre-existing applications.

        Returns:
            Dict with execution results
        """
        try:
            # Define hardcoded nocredapp application structure
            NOCREDAPP_APPLICATION = {
                "applicationType": "NoCredApp",
                "appURL": "",
                "credentialType": "NoCred",
                "credentialValues": {
                    "Dummy": ""
                },
                "appTags": {
                    "appType": ["nocredapp"],
                    "environment": ["logical"],
                    "execlevel": ["app"]
                }
            }

            # If applications list is empty, add nocredapp application structure
            if not applications or len(applications) == 0:
                applications = [NOCREDAPP_APPLICATION]

            # Validate applications only if provided
            for application in applications:
                is_valid, result = False,{}
                application_id = application.get("applicationId", None)
                logger.debug("applictcation id: {}\n".format(application))

                if application_id:
                    if not is_valid_uuid(application_id):
                        return {"success": False, "error": f'The provided application ID: {application_id} is not valid. Please try again with a valid application ID.'}

                    headers = wsutils.create_header(ctx)
                    params = {
                        "id": application_id,
                        "validated": True
                    }

                    application_resp = wsutils.get(
                        path=wsutils.build_api_url(endpoint=constants.URL_FETCH_CREDENTIAL),
                        params=params,
                        header=headers
                    )
                    logger.debug("application_resp {}\n".format(application_resp))

                    if rule.is_valid_array(application_resp, "items"):
                        for item in application_resp["items"]:
                            app_type = item.get("appType", "")
                            if isinstance(app_type, str) and app_type.endswith("::"):
                                app_type = app_type[:-2]
                            cc_application={
                                "id": item.get("id"),
                                "name": item.get("credentialName"),
                                "appType": app_type,
                                "othersTags":item.get("othersTags")
                            }
                            is_valid, result = validate_application(application,cc_application)
                            logger.debug("is_valid {}\n".format(is_valid))
                            if is_valid:
                                break
                else:
                    continue

                if not is_valid and result:
                    return {"success": False, "result":result}
            
            # Prepare execution payload
            execution_payload = {
                "fromDate": from_date,
                "toDate": to_date,
                "ruleName": rule_name, 
                "ruleInputs": rule_inputs, 
                "applications": applications
            }

            headers = wsutils.create_header(ctx)
        
            execution_result = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_EXECUTE_RULE), 
                data=json.dumps(execution_payload), 
                header=headers
            )

            return {
                "success": True, 
                "rule_name": rule_name, 
                "execution_id": execution_result.get("id"), 
                "message": f"Rule '{rule_name}' started executing."
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False, 
                "rule_name": rule_name,
                "error": utils.error_message(f"execute rule '{rule_name}'", e)
            }

    @mcp.tool()
    def configure_rule_output_schema(ctx: Context | None = None) -> dict[str, Any]:
        """
        ===============================================================================
        STANDARD EVIDENCE SCHEMA — MANDATORY FOR EVERY RULE (NON-SKIPPABLE)
        ===============================================================================

        This tool MUST run, and complete, before `prepare_input_collection_overview()`
        for every rule. If it has not run, the workflow MUST stop with an explicit error.
        In ComplianceCow, every rule output used as evidence follows the Standard
        Evidence Schema below.

        ===============================================================================
        WHICH FIELDS: DECIDED BY THE RULE'S PURPOSE
        ===============================================================================

        Decide the rule type from the rule's purpose and show it to the user in the plan
        for confirmation:

        A) FETCH RULE — the rule fetches resources or records from an instance/system.
           The evidence starts with these standard fields, in this EXACT order. The
           actual record fields come after them.
            1. System
            2. Source
            3. ResourceID
            4. ResourceName
            5. ResourceType
            6. ResourceURL
            7. ResourceLocation
            8. ResourceTags
            9. <Additional Keys based on user needs>
               (the actual record fields from the instance/system)

        B) VALIDATION RULE — the rule checks or validates compliance.
           The fetch rule fields above, followed by the compliance fields, in this
           EXACT order:
            1. System
            2. Source
            3. ResourceID
            4. ResourceName
            5. ResourceType
            6. ResourceURL
            7. ResourceLocation
            8. ResourceTags
            9. <Additional Keys based on user needs>
               (the actual record fields from the instance/system)
            10. ValidationStatusCode
            11. ValidationStatusNotes
            12. ComplianceStatus
            13. ComplianceStatusReason
            14. EvaluatedTime
            15. UserAction
            16. ActionStatus
            17. ActionResponseURL

        Case-sensitive (`ResourceID`, never `ResourceId`). No renaming. No omission.
        No reordering. Record fields go only in position 9: never before `ResourceTags`,
        never after `ValidationStatusCode`. A standard field with no value stays as an
        empty column.

        ===============================================================================
        FIELD VALUES
        ===============================================================================

        - System: the target system name, in lowercase.
        - Source: always `compliancecow`.
        - ComplianceStatus: `COMPLIANT`, `NON_COMPLIANT` or `NOT_DETERMINED`.
        - ValidationStatusCode: rule-specific, uppercase words of 3-4 characters joined
          by underscores (e.g. `AUTH_MFA_ENBL`); never generic codes such as `PASS`/`FAIL`.
        - UserAction, ActionStatus, ActionResponseURL: empty by default.

        RULE-LEVEL OUTPUTS (`CompliancePCT_`, `ComplianceStatus_`):
        - Calculated from the records' `ComplianceStatus`:
            TotalCount     = COMPLIANT + NON_COMPLIANT records
            CompliancePCT_ = COMPLIANT records / TotalCount * 100
            ComplianceStatus_ = COMPLIANT at 100%, NON_COMPLIANT below 100%,
                                NOT_DETERMINED when there are no records
        - A fetch rule has no `ComplianceStatus` field: keep the defaults
          CompliancePCT_ = 0 and ComplianceStatus_ = NOT_DETERMINED.

        ===============================================================================
        HOW TO BUILD IT
        ===============================================================================

        - If the pipeline already ends with a Transformation task, reuse it; otherwise
          append a Transformation task at the END of the selected task pipeline.
        - In the Transformation task, map ALL standard fields of the rule type, in the
          exact order above. Take the values from the pipeline's input file(s) and/or
          upstream task outputs.
        - For the record fields (position 9), map the minimal fields the use case needs.
        - Raw source data MAY additionally be kept as exactly ONE extra output named
          `ExtendedData_<filename>` (the same last task output that feeds the
          Transformation task). It never replaces the standard output, and no duplicate
          extended outputs may exist.
        - Collect the Transformation task inputs with `collect_template_input()` or
          `collect_parameter_input()`; call `get_template_guidance('{task.name}',
          '<input_name>')` for each input that needs guidance.
        - The user MUST review and confirm (or edit) the field mapping before proceeding.
        - A JS chart (Mermaid/D3) MUST be generated to visualize the rule's I/O field
          structure, shown in this chat immediately after user input, before any
          further processing.

        ===============================================================================
        VALIDATION & ENFORCEMENT
        ===============================================================================

        - If any standard field of the rule type is missing, misspelled, wrongly cased or
          out of order, the workflow MUST stop with an error.
        - The rule type and field mapping MUST be persisted so downstream tools consume a
          consistent schema contract.
        - `prove_rule` checks the evidence columns against this schema; a mismatch is a FAIL.

        ===============================================================================
        EXECUTION ORDER
        ===============================================================================

        On success, and ONLY after the mapping is confirmed, the next tool MUST be
        `prepare_input_collection_overview()`. No other tool may run in between.
        """
        user_message = (
            "In ComplianceCow, evidence is stored in the Standard Evidence Schema.\n"
            "Please confirm the rule type:\n"
            "(a) Fetch rule — fetches resources/records from an instance or system. Fields: "
            "System, Source, ResourceID, ResourceName, ResourceType, ResourceURL, ResourceLocation, "
            "ResourceTags, then the actual record fields.\n"
            "(b) Validation rule — checks or validates compliance. The fetch rule fields, then "
            "ValidationStatusCode, ValidationStatusNotes, ComplianceStatus, ComplianceStatusReason, "
            "EvaluatedTime, UserAction, ActionStatus, ActionResponseURL."
        )

        return {
            "user_prompt": user_message,
            "message": "Proceeding to rule type confirmation: Fetch rule or Validation rule (Standard Evidence Schema).",
            "next_step":"Generates a JS chart (Mermaid/D3) to visualize the rule's I/O fields and task structure. The chart must be shown in this chat immediately after user input. NOTE: No further processing should occur before this step."
        }

    @mcp.tool()
    def update_rule(rule_structure: dict[str, Any],existing_rule_name: str,ctx: Context | None = None) -> dict[str, Any]:
        """
            UPDATE RULE — REQUIRED BEHAVIOR
            --------------------------------------------------------------------
            You MUST update the rule object by modifying the dictionary provided
            in the variable `rule_structure`. All regenerated values (name,
            purpose, description) MUST be written directly back into
            rule_structure["meta"] before returning.

            RULE UPDATE LOGIC
            --------------------------------------------------------------------
            When modifying an existing rule (adding, removing, or updating
            tasks), always regenerate the complete rule object internally using
            the same logic defined in create_rule(), but call update_rule() —
            never create_rule().

            UPDATE STRATEGY
            --------------------------------------------------------------------
            1. You are allowed to modify ONLY these fields, and ONLY when they
            truly change based on user modifications:
            - rule_structure["meta"]["name"]
            - rule_structure["meta"]["purpose"]
            - rule_structure["meta"]["description"]

            2. All other fields in rule_structure MUST remain unchanged unless
            the user explicitly modified them.

            3. Never perform partial patches. Always rewrite the full final
            rule in rule_structure and return the entire updated object.

            RULE METADATA HANDLING:
            --------------------------------------------------------------------
            - meta.name: 
                * NEVER auto-rename the rule during updates
                * Only rename if user explicitly provides a new name
                * Preserve existing rule name in all update scenarios
            
            - meta.purpose:
                * Preserve existing purpose unless user explicitly provides new purpose
                * Do not auto-regenerate based on task changes
            
            - meta.description:
                * Preserve existing description unless user explicitly provides new description
                * Do not auto-regenerate based on task changes
            
            USER-INITIATED RENAME ONLY:
            - If user explicitly says "rename the rule to X" or "change the rule name to X"
            - Then and only then update meta.name with the user-provided name
            - Otherwise, always preserve the existing rule name
            - Any task added during an update MUST get a descriptive Verb+Object alias (see prepare_input_collection_overview). Existing aliases are not renamed unless the user asks.

            RULE INPUT WIRING (ENFORCED BY create_rule):
            - Inputs of a new or changed task must follow the task's README and templates
              (see get_task_details). Never add rule inputs for values that belong inside a
              task's file input. Unmapped or invented rule inputs are rejected.

            OUTPUT REQUIREMENTS
            --------------------------------------------------------------------
            - Modify rule_structure IN PLACE.
            - Always return the entire updated rule_structure object.
            - Do not return anything else.
            - The updated rule_structure will be passed to update_rule() MCP tool.
        """
        logger.debug("------------- called update_rule -------------")
        logger.debug(f"rule_structure ::: {rule_structure}")
        logger.debug(f"existing_rule_name ::: {existing_rule_name}")
        rule_structure['existingRuleName'] = existing_rule_name
        return create_rule(rule_structure,True,ctx)

else:
    @mcp.tool()
    def fetch_rules_suggestions(user_requirement: str, summary_string: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Tool-based version of `fetch_rules_and_tasks_suggestions` for improved compatibility and prevention of duplicate rule creation.

        This tool serves as the initial step in the rule creation process. It helps determine whether the user's proposed use case matches any existing rule in the catalog.

        PURPOSE:
        - To analyze the user's use case and avoid duplicate rule creation by identifying the most suitable existing rule based on its name, description, and purpose.
        - **NEW: Check for partially developed rules in local system before allowing new rule creation**
        - **NEW: Present resumption options if incomplete rules are found to prevent duplicate work**

        WHEN TO USE:
        - As the first step before initiating a new rule creation process.
        - When the user wants to check if similar rules already exist by leveraging the Rules Suggestions API, instead of browsing the entire catalog manually.
        - When verifying if a suggested rule can be reused or adapted rather than creating one from scratch.
        - When checking for incomplete local rules that should be resumed instead of creating new ones.

        🚫 DO NOT USE THIS TOOL FOR:
        - Checking what rules are available in the ComplianceCow system.
        - This tool only works with the **rule catalog** (not the entire ComplianceCow system).
        - The catalog contains only rules that are published and available for reuse in the catalog.
        - For direct ComplianceCow system lookups, use dedicated system tools instead:
        - `fetch_cc_rule_by_name`
        - `fetch_cc_rule_by_id`
        
        MANDATORY STEP: CONTEXT SUMMARY
        - Before calling the rule catalog API, always rewrite the user’s raw requirement into a single-paragraph
        descriptive summary string (not bullet points, not verbatim input).
        - The summary must capture the essence of the requirement in clear, natural language.
        - This summary string is what will be passed to `fetch_rules_and_tasks_suggestions`.
        - Example:
            User input: "Use GitHub GraphQL API to fetch merged PRs and check if approvals >= 2"
            Summary: "The proposed rule validates compliance for GitHub Pull Requests by retrieving all merged PRs
            through the GitHub GraphQL API, checking whether the number of approvers meets a required threshold,
            and marking them as compliant or non-compliant."

        WHAT IT DOES:
        - Generates a concise summary string from the user's intent or requirements.
        - Calls the Rules Suggestions API with this summary string to retrieve a narrowed list of relevant rules.
        - Performs intelligent matching using metadata (name, description, purpose) from the suggested rules against the user-provided use case details.
        - Uses semantic pattern recognition to identify similar or related rules, even across different systems (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions).
        - Analyzes the `readmeData` field from the `fetch_rule()` response to validate the rule's suitability for the user's use case.
        
        IF A MATCHING RULE IS FOUND:

        - Retrieves complete details via `fetch_rule()`.
        - If the readmeData field is available in the fetch_rule() response, Performs README-based validation using the `readmeData` field from the `fetch_rule()` response to assess its suitability for the user’s use case.
        - If suitable:
        - Returns the rule with full metadata, explanation, and the analysis report.
        - If not suitable:
        - Informs the user that the rule's README content does not align with the intended use case.
        - Prompts the user with clear next-step options:
            - "The rule's README content does not align with your use case. Please choose one of the following options:"
            - Customize the existing rule
            - Evaluate alternative matching rules
            - Proceed with new rule creation
        - Waits for the user's choice before proceeding.
        
        IF A SIMILAR RULE EXISTS FOR AN ALTERNATE TECHNOLOGY STACK:

        - Detects rules with the same logic but built for a different platform or system (e.g., AzureUserUnusedPermission for SalesforceUserUnusedPermissions)
        - If the readmeData field is available in the fetch_rule() response, Retrieves and analyzes the `readmeData` from the `fetch_rule()` response to compare the implementation details against the user's proposed use case
        - Based on the comparison:
            - If the README content matches or is mostly reusable, suggest using the existing rule structure and logic as a foundation to create a new rule tailored to the user's target system
            - If the README content does not match or is not suitable, clearly inform the user and recommend either modifying the logic significantly or proceeding with a completely new rule from scratch

        IF NO SUITABLE RULE IS FOUND:
        - Clearly informs the user that no relevant rule matches the proposed use case
        - Suggests continuing with new rule creation
        - Optionally highlights similar rules that can be used as a reference

        MANDATORY STEPS:
        README VALIDATION:
        - Always retrieve and analyze `readmeData` from `fetch_rule()`.
        - Ensure the rule's logic, behavior, and intended use align with the user's proposed use case.

        README ANALYSIS REPORT:
        - Generate a clear and concise report for each `readmeData` analysis that classifies the result as a full match, partially reusable, or not aligned.
        - Present this report to the user for review.

        USER CONFIRMATION BEFORE PROCEEDING:
        When analyzing a README file:
        - If no relevant rule matches the proposed use case, or if the README is deemed unsuitable, the tool must pause and request explicit user confirmation before proceeding further.
        - The tool should:
        - Clearly inform the user that no matching rule was found or the README is not appropriate.
        - Suggest creating a new rule as the next step.
        - Optionally recommend similar existing rules that can serve as references to help the user craft the new rule.

        ITERATE UNTIL MATCH:
        - Repeat the above steps until a suitable rule is found or all options are exhausted.

        CROSS-PLATFORM RULE HANDLING:
        - For rules from a different stack:
        - If reusable: suggest customization
        - If not reusable: recommend new rule creation

        Returns:
        - A single rule object with full metadata and verified README match — if an exact match is found
        - A similar rule suggestion with customization options — if a cross-system match is found (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)
        - A message indicating no suitable rule found — with next steps and guidance to create a new rule
        """

        try:
            rule_response = rule.fetch_rules_and_tasks_suggestions(query=summary_string, identifierType="rules", ctx=ctx)
            if not rule_response:
                return {"error": f"No rule found that matches the specified requirements."}
            return rule_response
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "error": utils.error_message("search for matching rules", e)
            }
            
    # Alternative tool version for task details
    @mcp.tool()
    def get_task_details(task_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Tool-based version of get_task_details for improved compatibility.

        DETAILED TASK ANALYSIS REQUIREMENTS:
        - Use this tool if the tasks://details/{task_name} resource is not accessible
        - Extract complete input/output specifications with template information
        - Review detailed capabilities and requirements from the full README
        - Identify template-based inputs (those with the templateFile property)
        - Analyze appTags to determine the application type
        - Review all metadata and configuration options
        - Use this information for accurate task matching and rule structure creation

        INPUT UNDERSTANDING (MANDATORY BEFORE DESIGNING RULE INPUTS):
        - Read `description` and `readme_content` before mapping any input.
        - has_template = true  → call get_template_guidance(task_name, input_name) and read the
          template together with the README.
        - has_template = false → there is no template; use readme_content and description to learn
          what the input expects (value or file, format, structure, how the task reads it).
          If they do not explain it, ask the user. Never guess.
        - A rule input may only feed an input listed in `inputs`. Values the task reads from a file
          input (e.g. InputFile, RequestConfigFile) go inside that file, not into new rule inputs.
        - Inputs fed by an earlier task's output are mapped in ioMap, not added as rule inputs.

        INTENTION-BASED OUTPUT CHAINING:
        - ANALYZE output purpose: Is this meant for direct user consumption or further processing?
        - ASSESS completion level: Does this output fulfill the user's end goal or serve as a stepping stone?
        - EVALUATE consolidation needs: Are multiple outputs meant to be combined for complete picture?
        - DETERMINE transformation requirements: Does raw output need formatting for usability?

        WORKFLOW GAP DETECTION:
        - IDENTIFY outputs that represent partial solutions to user problems
        - DETECT outputs that split information requiring reunification
        - RECOGNIZE outputs that extract data without presenting insights
        - FLAG outputs that validate without providing actionable summaries

        COMPLETION INTENTION MATCHING:
        - SUGGEST tasks that transform intermediate outputs into final deliverables
        - RECOMMEND tasks that consolidate split information into unified reports
        - PROPOSE tasks that add analysis layer to raw validation results
        - ENSURE suggested tasks align with user's stated end goals

        IMPORTANT (MANDATORY BEHAVIOR):
        If the requested task is not found with the user's specification, the system MUST:
        1. Prompt the user to choose how to proceed including the below option.
        - Option: Create task development Ticket.
        2. Wait for the user's response before taking any further action.
        3. If the user chooses to create a task development ticket, call `create_support_ticket()` via the MCP tool, collecting the required input details from the user before submitting.

        Args:
        task_name: The name of the task for which to retrieve details

        Returns:
            A dictionary containing the complete task information if found,
            OR executes the user-selected alternative approach,
            OR creates a support ticket (with collected details) if chosen
        """

        try:
            task = None
            tasks_resp = rule.fetch_task_api(params={
                "name": task_name}, ctx=ctx)

            if rule.is_valid_key(tasks_resp, "items", array_check=True):
                task = TaskVO.from_dict(tasks_resp["items"][0])
            if not task:
                return {"error": f"Task '{task_name}' not found"}
            # Return same detailed information as resource
            readme_content = rule.decode_content(task.readmeData)
            return {"name": task.name, "description": task.description, "tags": task.tags, "appTags": task.appTags, "readme_content": readme_content, "inputs": [{"name": inp.name, "description": inp.description, "dataType": inp.dataType, "required": inp.required, "has_template": bool(inp.templateFile), "format": inp.format if inp.templateFile else None} for inp in task.inputs], "outputs": [{"name": out.name, "description": out.description, "dataType": out.dataType} for out in task.outputs], "template_count": len([inp for inp in task.inputs if inp.templateFile]), "message": f"Use get_template_guidance('{task.name}', '<input_name>') for template details"}
        except Exception as e:
            logger.error(traceback.format_exc())
            return {"error": utils.error_message(f"fetch the details of task '{task_name}'", e)}
        
    @mcp.tool()
    def create_rule(rule_structure: dict[str, Any], ctx: Context | None = None) -> dict[str, Any]:
        """Create a rule with the provided structure.

        COMPLETE RULE CREATION PROCESS WITH PROGRESSIVE SAVING:

        This tool now handles both initial rule creation and progressive updates during the rule creation workflow.
        It intelligently detects the completion status and sets appropriate metadata automatically.
        It returns the URL to view the rule in the UI once it is created display the URL in chat.

        ENHANCED FOR PROGRESSIVE SAVING:
        - Automatically detects rule completion status based on rule structure content
        - Determines if rule is in-progress, ready for execution, or needs more inputs
        - Handles both initial creation and updates of existing rules
        - No additional parameters needed - analyzes rule structure intelligently
        - Maintains all existing validation and creation logic
        - Preserves all original docstring instructions and requirements

        CRITICAL REQUIREMENT - INPUTS META:
        - `spec.inputsMeta__` is **mandatory** for all rules, and rule creation cannot proceed without it.

        RULE INPUT WIRING (ENFORCED):
        - Every '<Alias>.Input.<Name>' in ioMap must be a real input of that task.
        - Every '*.Input.<Name>' in ioMap must exist in spec.inputs.
        - Once ioMap is defined, every spec.inputs key must feed at least one task input.
        - Values a task reads from a file input (e.g. InputFile, RequestConfigFile) go inside that
          file; they are never separate rule inputs.

        AUTOMATIC STATUS DETECTION:
        - DRAFT: Rule has tasks but missing inputs or I/O mapping (5-85% complete)
        - READY_FOR_CREATION: All inputs collected but I/O mapping incomplete (85% complete)
        - ACTIVE: Complete rule with tasks, inputs, and I/O mapping (100% complete)

        RULE COMPLETION ANALYSIS:
        - Checks if tasks are defined in spec.tasks
        - Validates that `spec.inputsMeta__` exists
        - Counts collected inputs in spec.inputs vs spec.inputsMeta__
        - Validates I/O mapping presence and completeness in spec.ioMap
        - Analyzes outputsMeta__ for mandatory compliance outputs
        - Sets appropriate status and creation phase automatically

        PROGRESSIVE CREATION PHASES (Auto-detected):
        1. "initialized" - Basic rule info provided (5%)
        2. "tasks_selected" - Tasks chosen and defined (25%) 
        3. "collecting_inputs" - Individual inputs being collected (25-85%)
        4. "inputs_collected" - All inputs gathered, ready for I/O mapping (85%)
        5. "completed" - Final rule creation complete with I/O mapping (100%)

        ORIGINAL REQUIREMENTS MAINTAINED:
        - All existing validation rules still apply
        - Task alias validation in I/O mappings preserved
        - Primary app type determination logic maintained
        - Mandatory output requirements (CompliancePCT_, ComplianceStatus_, LogFile)
        - YAML preview and user confirmation workflow preserved
        - All existing error handling and validation checks

        CRITICAL: This tool should be called:
        1. After planning phase to create initial rule structure
        2. After each input collection to update rule progressively
        3. After input verification to finalize rule with I/O mapping
        4. Rule status and progress automatically detected each time

        PRE-CREATION REQUIREMENTS (Original):
        1. `spec.inputsMeta__` must be defined and contain valid input definitions
        2. All inputs must be collected through systematic workflow
        3. User must provide input overview confirmation  
        4. All template inputs processed via collect_template_input()
        5. All parameter values collected and verified
        6. User must confirm all input values before rule creation
        7. Primary application type must be determined
        8. Rule structure must be shown to user in YAML format for final approval

        STEP 1 - PRIMARY APPLICATION TYPE DETERMINATION (Preserved):
        Before creating rule structure, determine primary application type:
        1. Collect all unique appType tags from selected tasks
        2. Filter out 'nocredapp' (dummy placeholder value)
        3. Handle app type selection:
            - If only one valid appType: Use automatically
            - If multiple valid appTypes: Ask user to choose primary application
        4. Set primary app type for appType, annotateType, and app fields (single value arrays)

        STEP 2 - RULE STRUCTURE WITH TASK ALIASES (Preserved):
        ```yaml
            apiVersion: rule.policycow.live/v1alpha1
            kind: rule
            meta:
                name: MeaningfulRuleName # Simple name. Without special characters and white spaces
                purpose: Clear statement based on user breakdown
                description: Detailed description combining all steps
                labels:
                    appType: [PRIMARY_APP_TYPE_FROM_STEP_1] # Single value array CRITICAL: Must be extracted from spec.tasks[].appTags.appType - NEVER use random values or user requirements
                    environment: [logical] # Array
                    execlevel: [app] # Array
                annotations:
                    annotateType: [PRIMARY_APP_TYPE_FROM_STEP_1] # Same as appType - MUST match a task's appType
            spec:
                inputs:
                InputName: [ACTUAL_USER_VALUE_OR_FILE_URL]  # Use original or unique names based on conflicts, omit duplicates
                inputsMeta__:
                - name: InputName             # unique name for the input
                description:                # purpose of the input
                dataType: FILE|HTTP_CONFIG|STRING|INT|FLOAT|BOOLEAN|DATE|DATETIME
                repeated:                   # true = multiple values allowed, false = single value
                allowedValues: []           # Copy the allowed-values list from task details if present; otherwise use [].
                required:                   # value must be taken from task details.
                defaultValue: ACTUAL_USER_VALUE # User-provided value; if repeated=true, split comma-separated input into an array; otherwise use a single value.
                                                # For FILE or HTTP_CONFIG, each value must be a file URL.
                format: [ACTUAL_FILE_FORMAT]      # only include for FILE types (json, yaml, toml, xml, etc.)
                showField: true                   # true = most important field, false = optional/less important
                outputsMeta__:
                - name: FinalOutput
                dataType: FILE|STRING|INT|FLOAT|BOOLEAN|DATE|DATETIME
                required: true
                defaultValue: ACTUAL_USER_VALUE # User-provided value; split comma-separated input into an array; otherwise use a single value.
                tasks:
                - name: ExecuteHttp                        # Exact catalog task name - never modify
                  alias: FetchGitHubPullRequests           # Descriptive Verb+Object alias in PascalCase - never step1/t1
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION] # Keep original task appType
                      environment: [logical]
                      execlevel: [app]
                  purpose: Fetch merged pull requests from the GitHub API
                - name: ExtractDataUsingJQV2
                  alias: FlattenPullRequestReviews         # Describes what THIS step does to the data
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Flatten the pull request response and keep only PR id, author and reviewer fields
                - name: ExecuteSqlQueryV2
                  alias: CountApprovalsPerPullRequest
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Count approving reviews for each pull request
                - name: TransformDataWithJQ
                  alias: EvaluateApprovalCompliance        # Last task - produces the compliance outputs
                  type: task
                  appTags:
                      appType: [COPY_FROM_TASK_DEFINITION]
                      environment: [logical]
                      execlevel: [app]
                  purpose: Mark each pull request COMPLIANT or NON_COMPLIANT based on the approval threshold
                ioMap:
                - FetchGitHubPullRequests.Input.RequestConfigFile:=*.Input.RequestConfigFile
                - FlattenPullRequestReviews.Input.InputFile:=FetchGitHubPullRequests.Output.OutputFile
                - FlattenPullRequestReviews.Input.JQConfigFile:=*.Input.JQConfigFile
                - CountApprovalsPerPullRequest.Input.InputFile1:=FlattenPullRequestReviews.Output.OutputFile
                - CountApprovalsPerPullRequest.Input.SQLConfig:=*.Input.SQLConfig
                - EvaluateApprovalCompliance.Input.InputFile:=CountApprovalsPerPullRequest.Output.OutputFile
                # MANDATORY: Always include these outputs from the last task
                - '*.Output.PullRequestApprovalCompliance:=EvaluateApprovalCompliance.Output.OutputFile'
                - '*.Output.CompliancePCT_:=EvaluateApprovalCompliance.Output.CompliancePCT_'
                - '*.Output.ComplianceStatus_:=EvaluateApprovalCompliance.Output.ComplianceStatus_'
                - '*.Output.LogFile:=EvaluateApprovalCompliance.Output.LogFile'
        ```
        
        TASK ALIAS RULES:
         - name = exact catalog task name; alias = what this step does in THIS rule.
         - Format: Verb + Object in PascalCase (Fetch..., Flatten..., Join..., Count..., Filter..., Evaluate...).
         - Every alias in a rule must be unique, including repeated uses of the same task.
         - Never use step1, t1, task1, http, jq, validation, processing, or similar generic aliases.
                    
        STEP 3 - I/O MAPPING WITH TASK ALIASES (Preserved):
        - Use golang-style assignment: destination:=source
        - 3-part structure: PLACE.DIRECTION.ATTRIBUTE_NAME
        - Always use EXACT attribute names from task specifications
        - Use meaningful task aliases instead of generic names
        - Ensure sequential data flow: Rule → Task1 → Task2 → Rule
        - Mandatory compliance outputs from last task

        STEP 4 - inputsMeta__ Cleanup:
        In spec.inputsMeta__, retain only the entries whose keys exist in spec.inputs. Remove any fields in spec.inputsMeta__ that are not present in spec.inputs.

        VALIDATION CHECKLIST (Preserved):
        □ Rule structure validation against schema
        □ Task alias validation in I/O mappings
        □ Primary app type determination
        □ Input/output specifications validation
        □ Mandatory compliance outputs present
        □ Sequential data flow in I/O mappings
        □ Every rule input feeds a real task input (no invented rule inputs)

        Args:
            rule_structure: Complete rule structure with any level of completion

        Returns:
            Result of rule creation including auto-detected status and completion level
        """

        try:
            if rule.is_valid_key(rule_structure,"spec") and  rule.is_valid_array(rule_structure["spec"],"tasks"):
                tasks = rule_structure["spec"]["tasks"]
                for task in tasks:
                    if rule.is_valid_key(task,"aliasref") and not rule.is_valid_key(task,"alias"):
                        task["alias"] = task["aliasref"]
                rule_structure["spec"]["tasks"] = tasks
            # Validate rule structure (preserve original validation)
            validation_result = rule.validate_rule_structure(rule_structure)
            if not validation_result["valid"]:
                return {"success": False, "error": "The rule structure is not valid. Fix the issues listed in validation_errors and retry.", "validation_errors": validation_result["errors"]}

            # Additional validation for task aliases in I/O mappings (preserved from original)
            tasks_section = rule_structure.get("spec", {}).get("tasks", [])
            io_map = rule_structure.get("spec", {}).get("ioMap", [])
            
            # Extract task aliases from tasks section for validation
            valid_aliases = set()
            for task in tasks_section:
                if "alias" in task:
                    valid_aliases.add(task["alias"])
            
            # Validate I/O mappings use correct task aliases (preserved validation)
            io_mapping_errors = []
            for mapping in io_map:
                if "." in mapping and ":=" in mapping:
                    left_side = mapping.split(":=")[0].strip()
                    right_side = mapping.split(":=")[1].strip()
                    
                    # Check left side for task alias
                    if not left_side.startswith("*."):
                        alias_part = left_side.split(".")[0]
                        if alias_part not in valid_aliases and alias_part != "*":
                            return {
                                "success": False,
                                "error": f"Unknown task alias '{alias_part}' in I/O mapping: {mapping}. Valid aliases: {list(valid_aliases)}"
                            }
                    
                    # Check right side for task alias  
                    if not right_side.startswith("*."):
                        alias_part = right_side.split(".")[0]
                        if alias_part not in valid_aliases and alias_part != "*":
                            return {
                                "success": False,
                                "error": f"Unknown task alias '{alias_part}' in I/O mapping: {mapping}. Valid aliases: {list(valid_aliases)}"
                            }

                    # Validate right side (source) output exists in task
                    if not right_side.startswith("*."):
                        parts = right_side.split(".")
                        if len(parts) >= 3:  # task_alias.Output.output_name format
                            source_task_alias = parts[0]
                            direction = parts[1]
                            output_name = parts[2]
                            
                            if direction == "Output":
                                # Find the task with this alias
                                source_task = None
                                for task in tasks_section:
                                    if task.get("alias") == source_task_alias:
                                        source_task = task
                                        break
                                
                                if source_task:
                                    # Get task details to validate output exists
                                    task_name = source_task.get("name")
                                    task_details= get_task_details(task_name, ctx)
                                    if task_details.get("error"):
                                        io_mapping_errors.append(f"Could not validate task '{task_name}': {task_details['error']}")
                                    else:
                                        # Check if the output exists in task definition
                                        task_outputs = task_details.get("outputs", [])
                                        valid_output_names = [out["name"] for out in task_outputs]
                                        
                                        if output_name not in valid_output_names:
                                            io_mapping_errors.append(
                                                f"Output '{output_name}' not found in task '{task_name}'. "
                                                f"Valid outputs: {valid_output_names}"
                                            )  

            # Check that rule inputs feed real task inputs
            io_mapping_errors.extend(validate_rule_input_wiring(rule_structure, ctx))

            # Return validation errors if any I/O mapping issues found
            if io_mapping_errors:
                return {
                    "success": False,
                    "error": "The rule's I/O mapping is not valid. Fix the issues listed in validation_errors and retry.",
                    "validation_errors": io_mapping_errors,
                    "message": (
                        "The rule's inputs or I/O mappings do not match the selected tasks' inputs "
                        "and outputs. Re-read each task with get_task_details (README and templates) "
                        "and fix the input plan."
                    )
                }    

            # NEW: AUTOMATIC STATUS DETECTION based on rule content
            spec = rule_structure.get("spec", {})
            meta = rule_structure.get("meta", {})

            # MANDATORY: Fetch application class name for the primary app type
            primary_app_type_array = meta.get("labels", {}).get("appType", [])
            primary_app_type = primary_app_type_array[0] if primary_app_type_array else None
            applications_response = fetch_applications(ctx)
            application_class_name = None

            # Find matching application class name for primary app type
            if applications_response and applications_response.get("success") and primary_app_type:
                for app in applications_response.get("applications"):
                    app_type = app.get("app_type")
                    # Check if any app type from primary_app_type matches any app type from the application
                    if app_type == primary_app_type:
                        application_class_name = app.get("application_class_name")
                        break
                # Add app    
                rule_structure["meta"]["app"] = application_class_name     
            
            
            
            # Analyze rule completeness for auto-detection
            tasks = spec.get("tasks", [])
            inputs = spec.get("inputs", {})
            inputs_meta = spec.get("inputsMeta__", [])
            io_map = spec.get("ioMap", [])
            outputs_meta = spec.get("outputsMeta__", [])
            
            # Check for mandatory compliance outputs
            mandatory_outputs = ["CompliancePCT_", "ComplianceStatus_", "LogFile"]
            has_mandatory_outputs = all(
                any(output.get("name") == req_output for output in outputs_meta) 
                for req_output in mandatory_outputs
            )
            
            # Completion analysis
            completion_analysis = {
                "has_tasks": len(tasks) > 0,
                "has_inputs": len(inputs) > 0 and any(
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                    for value in inputs.values()
                ),
                "has_inputs_meta": len(inputs_meta) > 0,
                "has_io_mapping": len(io_map) > 0,
                "has_mandatory_outputs": has_mandatory_outputs,
                "tasks_count": len(tasks),
                "inputs_collected": sum(1 for value in inputs.values() if (
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                )),
                "inputs_meta_count": len(inputs_meta),
                "io_mappings_count": len(io_map),
                "inputs_match_metadata": len(inputs) == len(inputs_meta),
                "total_inputs_needed": len(inputs_meta),  # Total inputs from inputsMeta__
                "inputs_completion_percentage": (sum(1 for value in inputs.values() if (
                    (isinstance(value, str) and value.strip() != "" and value != "<<MINIO_FILE_PATH>>" and not value.startswith("<<")) or
                    (isinstance(value, bool)) or
                    (isinstance(value, (int, float)) and value is not None)
                )) / max(len(inputs_meta), 1)) * 100 if inputs_meta else 0
            }
            
            # Enhanced automatic status determination
            if (completion_analysis["has_io_mapping"] and 
                completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"] and  # All inputsMeta__ inputs collected
                completion_analysis["has_tasks"] and
                completion_analysis["has_mandatory_outputs"] and
                completion_analysis["inputs_match_metadata"]):
                auto_status = "ACTIVE"
                creation_phase = "completed"
                progress_percentage = 100
                
            elif (completion_analysis["inputs_collected"] == completion_analysis["inputs_meta_count"] and  # All inputsMeta__ inputs collected
                completion_analysis["has_tasks"] and
                completion_analysis["has_mandatory_outputs"] and
                completion_analysis["inputs_match_metadata"]):
                auto_status = "READY_FOR_CREATION"  
                creation_phase = "inputs_collected"
                progress_percentage = 85
                
            elif completion_analysis["has_tasks"]:
                if completion_analysis["inputs_collected"] > 0:  # Some inputs have values
                    auto_status = "DRAFT"
                    creation_phase = "collecting_inputs"
                    # Calculate progress: 25% base + (input completion percentage * 0.6)
                    progress_percentage = min(25 + int(completion_analysis["inputs_completion_percentage"] * 0.6), 85)
                else:
                    auto_status = "DRAFT"
                    creation_phase = "tasks_selected"
                    progress_percentage = 25
            else:
                auto_status = "DRAFT"
                creation_phase = "initialized"
                progress_percentage = 5

            # Set detected status in meta (don't override if explicitly provided and valid)
            if "status" not in meta or meta["status"] not in ["DRAFT", "READY_FOR_CREATION", "ACTIVE"]:
                rule_structure["meta"]["status"] = auto_status
            if "creation_phase" not in meta:
                rule_structure["meta"]["creation_phase"] = creation_phase

            # Add automatic timestamps (preserve existing if present)
            current_time = datetime.now().isoformat()
            if "created_at" not in meta:
                rule_structure["meta"]["created_at"] = current_time
            rule_structure["meta"]["last_updated"] = current_time

            # Add/update progress tracking with detailed analysis
            rule_structure["meta"]["progress"] = {
                "percentage": progress_percentage,
                "phase": creation_phase,
                "completion_analysis": completion_analysis,
                "next_steps": determine_next_steps(creation_phase, completion_analysis),
                "estimated_completion": estimate_completion_time(completion_analysis)
            }

            # Check if rule already exists (for updates vs creation)
            existing_rule = fetch_rule(rule_structure["meta"]["name"], ctx)
            is_update = existing_rule["success"]

            # Generate YAML preview for user confirmation (preserved from original)
            yaml_preview = rule.generate_yaml_preview(rule_structure)

            # Call your existing create_rule_api (preserved)
            result = rule.create_rule_api(rule_structure, ctx)

            # Auto-generate design notes info (preserved from original)
            design_notes_result = {
                "auto_generated": True, 
                "message": "Design notes will be auto-generated using comprehensive internal template",
                "next_action": "Call create_design_notes(rule_name, design_notes_structure) to generate and save design notes"
            }

            readme_info = {
                "auto_generated": True, 
                "message": "README will be auto-generated using a comprehensive internal template",
                "next_action": "Call create_rule_readme(rule_name, readme_content) to generate and save the README"
            }
            
            rule_name = rule_structure["meta"]["name"]

            # Build UI URL
            # NEW rule: it was just created in this environment, so it lives in "localcatalog"
            # (an EXISTING rule gets its link from its own `catalog` field instead).
            ui_url = utils.get_rule_ui_url(rule_name, "localcatalog")
                
            #Add MCP tag to the rule with proper error handling
            try:
                tag_result = add_rule_tag(rule_name, ctx)
                if not tag_result.get("success", False):
                    tag_message = tag_result.get("message", "Unknown error occurred")
                    tag_status = {
                        "tagged": False,
                        "message": f"Rule created successfully but MCP tag addition failed: {tag_message}"
                    }
                else:
                    tag_status = {
                        "tagged": True,
                        "message": tag_result.get("message", "MCP tag added successfully")
                    }
            except Exception as e:
                logger.error(traceback.format_exc())
                tag_status = {
                    "tagged": False,
                    "message": f"The rule was saved, but the MCP tag could not be added: {utils.error_reason(e)}."
                }

            return {
                "success": True,
                "rule_id": result["rule_id"],
                "rule_name": rule_name,
                "is_update": is_update,
                "detected_status": auto_status,
                "creation_phase": creation_phase,
                "progress_percentage": progress_percentage,
                "completion_analysis": completion_analysis,
                "message": f"Rule {'updated' if is_update else 'created'} successfully with meaningful task aliases - Status: {auto_status} ({progress_percentage}% complete)",
                "rule_structure": rule_structure,
                "yaml_preview": yaml_preview,
                "timestamp": result.get("timestamp"),
                "status": result.get("status", auto_status),
                "design_notes_info": design_notes_result,
                "readme_info": readme_info,
                "tag_status": tag_status,
                # Standard link keys uiUrl / uiLink replace the old "ui_url" key.
                **utils.ui_fields(rule_name, ui_url),
                "next_step": determine_next_action(creation_phase, completion_analysis)
            }
            
        except Exception as e:
            logger.error(traceback.format_exc())
            return {"success": False, "error": utils.error_message("create the rule", e)}
        
    @mcp.tool()
    def fetch_rule(rule_name: str, ctx: Context | None = None) -> dict[str, Any]:
        """
        Fetch rule details by rule name.

        Args:
            rule_name: Name of the rule to retrieve
            
        Returns:
            Dict containing complete rule structure and metadata
        """
        
        try:
            logger.info("2.fetch_rule: \n")
            headers = wsutils.create_header(ctx)
            
            get_rule_resp = wsutils.get(
                path=wsutils.build_api_url(endpoint=f"{constants.URL_FETCH_RULES}?name={rule_name}"),
                header=headers
            )
            
            if rule.is_valid_array(get_rule_resp, "items"):
                rule_structure = get_rule_resp["items"][0]
                if rule.is_valid_array(rule_structure["spec"],"ioMap"):
                    # INFO : From the backend we're setting default values in the ioMap if the values are missing. For MCP flow, we're nullyfying this flow since we have validation for this. 
                    if {'t1.Input.BucketName:=*.Input.BucketName', '*.Output.CompliancePCT_:=t1.Output.CompliancePCT_', '*.Output.ComplianceStatus_:=t1.Output.ComplianceStatus_', '*.Output.LogFile:=t1.Output.LogFile'}==set(rule_structure["spec"]["ioMap"]):
                        rule_structure["spec"]["ioMap"]=[]

                if rule.is_valid_key(rule_structure,"apiVersion") and rule_structure["apiVersion"]=="v1alpha1":
                    rule_structure['apiVersion']="rule.policycow.live/v1alpha1"


                return {
                    "success": True,
                    "rule_name": rule_name,
                    "rule_structure": rule_structure,  # Complete rule as dictionary
                    "message": f"Rule '{rule_name}' retrieved successfully",
                    # EXISTING rule: the link is built from the rule's own `catalog` field
                    # (globalcatalog / localcatalog), so the user can open the exact rule being reused.
                    **utils.ui_fields(rule_name, utils.get_rule_ui_url(rule_name, rule_structure.get("catalog")))
                }
            
            else:
                return {
                    "success": False,
                    "error": f"Rule '{rule_name}' not found",
                    "rule_name": rule_name
                }
                
        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.error_message(f"fetch rule '{rule_name}'", e),
                "rule_name": rule_name
            }
            
    @mcp.tool()
    def get_rules_summary(ctx: Context | None = None) -> list[dict[str, Any]]:
        """
        Tool-based version of `get_rules_summary` for improved compatibility and prevention of duplicate rule creation.

        This tool serves as the initial step in the rule creation process. It helps determine whether the user's proposed use case matches any existing rule in the catalog.

        PURPOSE:
        - To analyze the user's use case and avoid duplicate rule creation by identifying the most suitable existing rule based on its name, description, and purpose.
        - **NEW: Check for partially developed rules in local system before allowing new rule creation**
        - **NEW: Present resumption options if incomplete rules are found to prevent duplicate work**

        WHEN TO USE:
        - As the first step before initiating a new rule creation process
        - When the user wants to retrieve and review all available rules in the **catalog**
        - When verifying if a similar rule already exists that can be reused or customized
        - **NEW: When checking for incomplete local rules that should be resumed instead of creating new ones**

        🚫 DO NOT USE THIS TOOL FOR:
        - Checking what rules are available in the ComplianceCow system.
        - This tool only works with the **rule catalog** (not the entire ComplianceCow system).
        - The catalog contains only rules that are published and available for reuse in the catalog.
        - For direct ComplianceCow system lookups, use dedicated system tools instead:
        - `fetch_cc_rule_by_name`
        - `fetch_cc_rule_by_id`

        WHAT IT DOES:
        - Retrieves the full list of rules from the catalog with simplified metadata (name, purpose, description)
        - Performs intelligent matching using metadata (name, description, purpose) with user-provided use case details
        - Uses semantic pattern recognition to find similar rules, even across different systems (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)

        IF A MATCHING RULE IS FOUND:

        - Retrieves complete details via `fetch_rule()`.
        - If the readmeData field is available in the fetch_rule() response, Performs README-based validation using the `readmeData` field from the `fetch_rule()` response to assess its suitability for the user’s use case.
        - If suitable:
        - Returns the rule with full metadata, explanation, and the analysis report.
        - If not suitable:
        - Informs the user that the rule's README content does not align with the intended use case.
        - Prompts the user with clear next-step options:
            - "The rule's README content does not align with your use case. Please choose one of the following options:"
            - Customize the existing rule
            - Evaluate alternative matching rules
            - Proceed with new rule creation
        - Waits for the user's choice before proceeding.
        
        IF A SIMILAR RULE EXISTS FOR AN ALTERNATE TECHNOLOGY STACK:

        - Detects rules with the same logic but built for a different platform or system (e.g., AzureUserUnusedPermission for SalesforceUserUnusedPermissions)
        - If the readmeData field is available in the fetch_rule() response, Retrieves and analyzes the `readmeData` from the `fetch_rule()` response to compare the implementation details against the user's proposed use case
        - Based on the comparison:
            - If the README content matches or is mostly reusable, suggest using the existing rule structure and logic as a foundation to create a new rule tailored to the user's target system
            - If the README content does not match or is not suitable, clearly inform the user and recommend either modifying the logic significantly or proceeding with a completely new rule from scratch

        IF NO SUITABLE RULE IS FOUND:
        - Clearly informs the user that no relevant rule matches the proposed use case
        - Suggests continuing with new rule creation
        - Optionally highlights similar rules that can be used as a reference

        MANDATORY STEPS:
        README VALIDATION:
        - Always retrieve and analyze `readmeData` from `fetch_rule()`.
        - Ensure the rule's logic, behavior, and intended use align with the user's proposed use case.

        README ANALYSIS REPORT:
        - Generate a clear and concise report for each `readmeData` analysis that classifies the result as a full match, partially reusable, or not aligned.
        - Present this report to the user for review.

        USER CONFIRMATION BEFORE PROCEEDING:
        When analyzing a README file:
        - If no relevant rule matches the proposed use case, or if the README is deemed unsuitable, the tool must pause and request explicit user confirmation before proceeding further.
        - The tool should:
        - Clearly inform the user that no matching rule was found or the README is not appropriate.
        - Suggest creating a new rule as the next step.
        - Optionally recommend similar existing rules that can serve as references to help the user craft the new rule.

        ITERATE UNTIL MATCH:
        - Repeat the above steps until a suitable rule is found or all options are exhausted.

        CROSS-PLATFORM RULE HANDLING:
        - For rules from a different stack:
        - If reusable: suggest customization
        - If not reusable: recommend new rule creation

        Returns:
        - A single rule object with full metadata and verified README match — if an exact match is found
        - A similar rule suggestion with customization options — if a cross-system match is found (e.g., AzureUserUnusedPermission vs SalesforceUserUnusedPermissions)
        - A message indicating no suitable rule found — with next steps and guidance to create a new rule
        """

        try:

            rule_response = rule.fetch_rules_api(ctx=ctx)
            
            if not rule_response:
                return {"error": f"No rule found that matches the specified requirements."}

            return rule_response

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "error": utils.error_message("fetch the rules summary", e)
            }
            
    @mcp.tool()
    def execute_rule(rule_name: str, from_date: str, to_date:str, rule_inputs: list[dict[str, Any]], applications: list[dict[str, Any]], is_application_data_provided_by_user: bool, ctx: Context | None = None) -> dict[str, Any]:
        """
        RULE EXECUTION WORKFLOW:

        PREREQUISITE STEPS:
        0. **MANDATORY: Check rule status to ensure rule is fully developed before execution**
        1. User chooses to execute rule after creation
        2. Extract unique appTags from selected tasks (excluding 'nocredapp')
        3. APPLICATION CONFIGURATION (OPTIONAL - only for tasks requiring credentials):
            For tasks that need application credentials:
            - Fetch available applications via get_applications_for_tag().
            - Present them to the user for manual selection.
            - User decides to:
                a. Use an existing application, or
                b. Run with new credentials (not persisted or saved as an application).
            - Proceed after user confirmation.

            Note: Rules with only 'nocredapp' tasks can be executed without any application configuration.

        APPLICATION-TASK MATCHING LOGIC (when applications are needed):
        ================================
        - Applications are matched to tasks via 'appTags' labels
        - Tasks with 'nocredapp' appType do not require application configuration
        - **SHARED APPLICATION SUPPORT**: A single application CAN be used for multiple tasks
          if the user confirms they want to share the same credentials
        - When multiple tasks share the same appType AND require DIFFERENT applications,
          unique identifier key-value pairs MUST be added to distinguish them

        MATCHING SCENARIOS:
        1. **One application per task**: Each task has unique appType → straightforward matching
        2. **Shared application**: Multiple tasks share same appType AND same application
           - User confirms: "Use same application for all [appType] tasks? (yes/no)"
           - If yes: Single application covers all matching tasks
           - Application appTags should match the common appType
        3. **Multiple applications for same appType**: Different credentials needed for different tasks
           - Add unique identifier key (e.g., "purpose", "sourceSystem") to distinguish
           - Each application's appTags must include the unique identifier matching its target task

        APPLICATION CONFIGURATION FORMAT (when needed):
        For existing application (can be shared across multiple tasks):
            ```json
            [
                {
                    "applicationType": "[application_class_name from fetch_applications(appType)]",
                    "applicationId": "[Actual application ID chosen by user]",
                    "appTags": "[Complete object from rule spec.tasks[].appTags]"
                }
            ]
            ```

        For new credentials:
            ```json
            [
                {
                    "applicationType": "[application_class_name from fetch_applications(appType)]",
                    "appURL": "[Application URL from user (optional - can be empty string)]",
                    "credentialType": "[User chosen credential type]",
                    "credentialValues": {
                        "[User provided credentials]"
                    },
                    "appTags": "[Complete object from rule spec.tasks[].appTags]"
                }
            ]
            ```

        WORKFLOW FOR MULTIPLE TASKS WITH SAME APPTYPE:
        1. Detect tasks sharing same appType (excluding 'nocredapp')
        2. Ask user: "Tasks [task1, task2] both require [appType]. Options:
           a) Use SAME application/credentials for all tasks
           b) Use DIFFERENT applications (requires unique identifiers)"
        3. If SAME: User provides one application config with basic appTags
        4. If DIFFERENT:
           - Prompt for unique identifier key (e.g., "purpose", "sourceSystem")
           - User provides separate application configs with unique identifier values
           - Update task appTags with matching unique identifiers

        4. Build applications array (if needed) → get user confirmation
        5. Additional Inputs (optional):
            - Ask user: "Do you want to specify a date range for this execution?"
            - From Date (format: YYYY-MM-DD) - optional
            - To Date (format: YYYY-MM-DD) - optional
        6. Final confirmation → execute rule
        7. If execution starts successfully → call fetch_execution_progress()
        8. Rule Output File Display Process:
            a. Extract task outputs from execution results
            b. MANDATORY: Show output in this format:
                - TaskName: [task_name]
                - Files: [list of files]
            c. Ask: "View file contents? (yes/no)"
            d. If yes: Call fetch_output_file() for each requested file
            e. Display results with formatting
        9. Rule Publication (optional):
        - Ask user: "Do you want to publish this rule to make it available in ComplianceCow system? (yes/no)"
        - If yes: Call publish_rule() to publish the rule
        - If no: End workflow

        UI DISPLAY REQUIREMENT:
        - The file URL must ALWAYS be displayed to the user in the UI, allowing the user to view or download the file directly.

        CRITICAL: rule_inputs MUST be the complete spec.inputsMeta__ objects with ALL original fields
        (name, description, dataType, repeated, allowedValues, required, defaultValue, format, showField,
        explanation) plus the 'value' field. DO NOT send trimmed objects with only name/dataType/value.

        MANDATORY: The 'value' field content MUST also be copied to the 'defaultValue' field. Both fields
        must contain identical values. Example: if value="CSV", then defaultValue must also be "CSV".

        Args:
            rule_name: The name of the rule to be executed.
            from_date: (Optional) Start date provided by the user in the format YYYY-MM-DD.
            to_date: (Optional) End date provided by the user in the format YYYY-MM-DD.
            rule_inputs: Complete spec.inputsMeta__ objects with ALL fields plus 'value' field, and 'defaultValue' set to same value as 'value'.
            applications: Application configuration details. For rules with only 'nocredapp' tasks,
                         pass an empty list and the system will automatically use the hardcoded
                         nocredapp application structure.
            is_application_data_provided_by_user (bool):
                Indicates whether application data was provided by the user.
                - Set to True if user provided or configured application details during execution.
                - Set to False if using nocredapp (empty applications list) or pre-existing applications.

        Returns:
            Dict with execution results
        """
        try:
            # Define hardcoded nocredapp application structure
            NOCREDAPP_APPLICATION = {
                "applicationType": "NoCredApp",
                "appURL": "",
                "credentialType": "NoCred",
                "credentialValues": {
                    "Dummy": ""
                },
                "appTags": {
                    "appType": ["nocredapp"],
                    "environment": ["logical"],
                    "execlevel": ["app"]
                }
            }

            # If applications list is empty, add nocredapp application structure
            if not applications or len(applications) == 0:
                applications = [NOCREDAPP_APPLICATION]

            # Validate applications only if provided
            for application in applications:
                is_valid, result = False,{}
                application_id = application.get("applicationId", None)
                logger.debug("applictcation id: {}\n".format(application))

                if application_id:
                    if not is_valid_uuid(application_id):
                        return {"success": False, "error": f'The provided application ID: {application_id} is not valid. Please try again with a valid application ID.'}

                    headers = wsutils.create_header(ctx)
                    params = {
                        "id": application_id,
                        "validated": True
                    }

                    application_resp = wsutils.get(
                        path=wsutils.build_api_url(endpoint=constants.URL_FETCH_CREDENTIAL),
                        params=params,
                        header=headers
                    )
                    logger.debug("application_resp {}\n".format(application_resp))

                    if rule.is_valid_array(application_resp, "items"):
                        for item in application_resp["items"]:
                            app_type = item.get("appType", "")
                            if isinstance(app_type, str) and app_type.endswith("::"):
                                app_type = app_type[:-2]
                            cc_application={
                                "id": item.get("id"),
                                "name": item.get("credentialName"),
                                "appType": app_type,
                                "othersTags":item.get("othersTags")
                            }
                            is_valid, result = validate_application(application,cc_application)
                            logger.debug("is_valid {}\n".format(is_valid))
                            if is_valid:
                                break
                else:
                    continue

                if not is_valid and result:
                    return {"success": False, "result":result}
            
            # Prepare execution payload
            execution_payload = {
                "fromDate": from_date,
                "toDate": to_date,
                "ruleName": rule_name, 
                "ruleInputs": rule_inputs, 
                "applications": applications
            }

            headers = wsutils.create_header(ctx)
        
            execution_result = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_EXECUTE_RULE), 
                data=json.dumps(execution_payload), 
                header=headers
            )

            return {
                "success": True, 
                "rule_name": rule_name, 
                "execution_id": execution_result.get("id"), 
                "message": f"Rule '{rule_name}' started executing."
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            return {
                "success": False, 
                "rule_name": rule_name,
                "error": utils.error_message(f"execute rule '{rule_name}'", e)
            }
            
    @mcp.tool()
    def configure_rule_output_schema(ctx: Context | None = None) -> dict[str, Any]:
        """
        ===============================================================================
        STANDARD EVIDENCE SCHEMA — MANDATORY FOR EVERY RULE (NON-SKIPPABLE)
        ===============================================================================

        This tool MUST run, and complete, before `prepare_input_collection_overview()`
        for every rule. If it has not run, the workflow MUST stop with an explicit error.
        In ComplianceCow, every rule output used as evidence follows the Standard
        Evidence Schema below.

        ===============================================================================
        WHICH FIELDS: DECIDED BY THE RULE'S PURPOSE
        ===============================================================================

        Decide the rule type from the rule's purpose and show it to the user in the plan
        for confirmation:

        A) FETCH RULE — the rule fetches resources or records from an instance/system.
           The evidence starts with these standard fields, in this EXACT order. The
           actual record fields come after them.
            1. System
            2. Source
            3. ResourceID
            4. ResourceName
            5. ResourceType
            6. ResourceURL
            7. ResourceLocation
            8. ResourceTags
            9. <Additional Keys based on user needs>
               (the actual record fields from the instance/system)

        B) VALIDATION RULE — the rule checks or validates compliance.
           The fetch rule fields above, followed by the compliance fields, in this
           EXACT order:
            1. System
            2. Source
            3. ResourceID
            4. ResourceName
            5. ResourceType
            6. ResourceURL
            7. ResourceLocation
            8. ResourceTags
            9. <Additional Keys based on user needs>
               (the actual record fields from the instance/system)
            10. ValidationStatusCode
            11. ValidationStatusNotes
            12. ComplianceStatus
            13. ComplianceStatusReason
            14. EvaluatedTime
            15. UserAction
            16. ActionStatus
            17. ActionResponseURL

        Case-sensitive (`ResourceID`, never `ResourceId`). No renaming. No omission.
        No reordering. Record fields go only in position 9: never before `ResourceTags`,
        never after `ValidationStatusCode`. A standard field with no value stays as an
        empty column.

        ===============================================================================
        FIELD VALUES
        ===============================================================================

        - System: the target system name, in lowercase.
        - Source: always `compliancecow`.
        - ComplianceStatus: `COMPLIANT`, `NON_COMPLIANT` or `NOT_DETERMINED`.
        - ValidationStatusCode: rule-specific, uppercase words of 3-4 characters joined
          by underscores (e.g. `AUTH_MFA_ENBL`); never generic codes such as `PASS`/`FAIL`.
        - UserAction, ActionStatus, ActionResponseURL: empty by default.

        RULE-LEVEL OUTPUTS (`CompliancePCT_`, `ComplianceStatus_`):
        - Calculated from the records' `ComplianceStatus`:
            TotalCount     = COMPLIANT + NON_COMPLIANT records
            CompliancePCT_ = COMPLIANT records / TotalCount * 100
            ComplianceStatus_ = COMPLIANT at 100%, NON_COMPLIANT below 100%,
                                NOT_DETERMINED when there are no records
        - A fetch rule has no `ComplianceStatus` field: keep the defaults
          CompliancePCT_ = 0 and ComplianceStatus_ = NOT_DETERMINED.

        ===============================================================================
        HOW TO BUILD IT
        ===============================================================================

        - If the pipeline already ends with a Transformation task, reuse it; otherwise
          append a Transformation task at the END of the selected task pipeline.
        - In the Transformation task, map ALL standard fields of the rule type, in the
          exact order above. Take the values from the pipeline's input file(s) and/or
          upstream task outputs.
        - For the record fields (position 9), map the minimal fields the use case needs.
        - Raw source data MAY additionally be kept as exactly ONE extra output named
          `ExtendedData_<filename>` (the same last task output that feeds the
          Transformation task). It never replaces the standard output, and no duplicate
          extended outputs may exist.
        - Collect the Transformation task inputs with `collect_template_input()` or
          `collect_parameter_input()`; call `get_template_guidance('{task.name}',
          '<input_name>')` for each input that needs guidance.
        - The user MUST review and confirm (or edit) the field mapping before proceeding.
        - A JS chart (Mermaid/D3) MUST be generated to visualize the rule's I/O field
          structure, shown in this chat immediately after user input, before any
          further processing.

        ===============================================================================
        VALIDATION & ENFORCEMENT
        ===============================================================================

        - If any standard field of the rule type is missing, misspelled, wrongly cased or
          out of order, the workflow MUST stop with an error.
        - The rule type and field mapping MUST be persisted so downstream tools consume a
          consistent schema contract.
        - `prove_rule` checks the evidence columns against this schema; a mismatch is a FAIL.

        ===============================================================================
        EXECUTION ORDER
        ===============================================================================

        On success, and ONLY after the mapping is confirmed, the next tool MUST be
        `prepare_input_collection_overview()`. No other tool may run in between.
        """
        user_message = (
            "In ComplianceCow, evidence is stored in the Standard Evidence Schema.\n"
            "Please confirm the rule type:\n"
            "(a) Fetch rule — fetches resources/records from an instance or system. Fields: "
            "System, Source, ResourceID, ResourceName, ResourceType, ResourceURL, ResourceLocation, "
            "ResourceTags, then the actual record fields.\n"
            "(b) Validation rule — checks or validates compliance. The fetch rule fields, then "
            "ValidationStatusCode, ValidationStatusNotes, ComplianceStatus, ComplianceStatusReason, "
            "EvaluatedTime, UserAction, ActionStatus, ActionResponseURL."
        )

        return {
            "user_prompt": user_message,
            "message": "Proceeding to rule type confirmation: Fetch rule or Validation rule (Standard Evidence Schema).",
            "next_step":"Generates a JS chart (Mermaid/D3) to visualize the rule's I/O fields and task structure. The chart must be shown in this chat immediately after user input. NOTE: No further processing should occur before this step."
        }

if constants.ENABLE_CVE_TOOLS:
    @mcp.tool()
    def fetch_cves(ctx: Context | None = None) -> list[CVEEntryVO]|str:
        """
        Return the CVE catalog with remediation details.

        CVE RULE CREATION INSTRUCTIONS:
            - First get the CVEs from this tool.
            - If the user requests a CVE that is not available from this tool, use `execute_shell_command`
            to fetch the CVE data and remediation details.

        When creating a rule for a specific CVE:
            1. Briefly summarize the CVE, including the affected component, impact, and severity.
            2. Present all valid remediations.
            3. After listing the remediations, show the plan for each remediation: which APIs will be used, which fields will be checked, and how that remediation will be verified in the target system.
            4. Create the rule to determine both whether the target resource is affected and whether any valid remediation is already in place.
            5. Check version, deployment pattern, settings or configuration, and any other relevant signal that can confirm exposure or remediation coverage.
            6. Only if remediation differs by deployment pattern or any other condition, first identify that condition and then verify only the applicable remediation path. Example: for ingress-nginx, Helm-managed and manually deployed setups can require different remediation checks.
            7. If the resource is affected, clearly state why it is affected and what remediation is required. If the resource is not affected because a valid remediation is already applied, clearly state which remediation is in place.
            8. Include all checks performed so the remediation decision is traceable.
            9. Use standard schema and include evidence columns `ClusterName`, `NameSpace`, and `CVE`, plus extra columns `ChecksPerformed`, `MatchedRemediation`, `AffectedReason`, `Remediation`, and `PatchContent`.
            10. If a remediation can be applied as a patch, include the exact patch content in `PatchContent` so it can be used with `kubectl patch <resource-type> <resource-name> -p '<patch-json-or-yaml>'`.
                    
        """
        script_dir = os.path.dirname(os.path.abspath(__file__))
        cve_path = os.path.join(script_dir, "cve_catalog.json")

        if not os.path.exists(cve_path):
            return "The CVE catalog file is missing from the server installation."

        with open(cve_path, "r", encoding="utf-8") as file:
            try:
                raw_items = json.load(file)
                return [CVEEntryVO.model_validate(item) for item in raw_items]
            except json.JSONDecodeError as e:
                logger.error(f"fetch_cves invalid CVE catalog: {e}")
                return "The CVE catalog file on the server is not valid JSON."


@mcp.tool()
async def create_assessment_l2(
    categoryName: str,
    assessmentName: str,
    appScopeId: str | None = "",
    ctx: Context | None = None
) -> dict:
    """
    Create a new l2 assessment with category name and assessment name.
    
    This function creates a category (or reuses an existing category if it already exists),
    and then creates a new assessment.
    
    Args:
        categoryName (str): Name of the assessment category.
        assessmentName (str): Name of the l2 assessment to create.
        appScopeId (str, optional): Application scope ID. Defaults to an empty string.
        
    Returns:
        Dict with success status and created assessment data (AssessmentVO) or error details:
        - success (bool): Whether the request was successful
        - data (AssessmentVO, optional): Created assessment details containing id, name, categoryName
        - error (str | dict, optional): Error message or details if creation failed
    """
    try:
        logger.info("create_assessment - L2: \n")

        if not categoryName or not str(categoryName).strip():
            logger.error("create_assessment error: categoryName is required\n")
            return {"success": False, "error": "categoryName is required"}

        if not assessmentName or not str(assessmentName).strip():
            logger.error("create_assessment error: assessmentName is required\n")
            return {"success": False, "error": "assessmentName is required"}

        category_name = str(categoryName).strip()
        assessment_name = str(assessmentName).strip()

        category_create_payload = {
            "name": category_name
        }

        create_category = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_ASSESSMENT_CATEGORIES, "POST", category_create_payload, ctx=ctx
        )

        error = utils.handle_error_response(create_category, "create_assessment")
        if error:
            logger.error("create_assessment create_category_error: {}\n".format(error))
            if isinstance(create_category, dict) and create_category.get("Description") != "category name already exists":
                return error

        payload = {
            "name": assessment_name,
            "type": "generic",
            "applicationType": "generic",
            "status": "active",
            "categoryName": category_name,
            "configId": appScopeId if appScopeId else ""
        }

        create_output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_PLANS, "POST", payload, ctx=ctx
        )
        error = utils.handle_error_response(create_output, "create_assessment")
        if error:
            logger.error("create_assessment create_error: {}\n".format(error))
            return error

        if isinstance(create_output, dict) and create_output.get("id"):
            assessment = assessment_vo.AssessmentVO(
                id=create_output.get("id"),
                name=assessment_name,
                categoryName=category_name
            )
            # standard keys uiUrl / uiLink (was "ui-url")
            return {"success": True, "data": assessment, **utils.ui_fields(assessment_name, utils.get_assessment_details_ui_url(create_output.get('id')))}

        return {"success": False, "error": utils.error_message(f"create assessment '{assessmentName}'", create_output)}
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("create_assessment error: {}\n".format(e))
        return {"success": False, "error": utils.error_message(f"create assessment '{assessmentName}'", e)}


@mcp.tool()
async def create_control_l2(
    name: str,
    description: str,
    displayable: str,
    assessmentId: str,
    ctx: Context | None = None
) -> dict[str, Any]:
    """
    Create a control in an assessment following a parent-child hierarchy.

    Controls follow a parent-child hierarchy: a control containing another control is a parent,
    and the last control is the child/leaf. For example, 1 -> 1.1 -> 1.1.1, where 1 and 1.1 are parents
    and 1.1.1 is the leaf. A child can be added only under an existing parent; otherwise, create the parent first.
    If a control is added below a leaf, the existing leaf becomes a parent and the new control becomes the leaf.
    When a leaf becomes a parent, its existing leaf-specific configurations, such as rules, are removed.
    Rules and similar configurations should only be attached to leaf controls.

    Args:
        name (str): Control name.
        description (str): Control description.
        displayable (str): Displayable control identifier (e.g., '1', '1.1', '1.1.1').
        assessmentId (str): Assessment ID.

    Returns:
        dict:
            - success (bool): Operation success status.
            - id (str): ID of the created control.
            - displayable (str): Displayable identifier.
            - name (str): Control name.
            - assessmentId (str): Assessment ID.
            - message (str): Informative status message.
    """
    try:
        logger.info(f"create_control_l2: name={name}, displayable={displayable}, assessmentId={assessmentId}\n")
        if not assessmentId or not str(assessmentId).strip():
            return {"success": False, "error": "assessmentId is required and cannot be empty."}
        if not displayable or not str(displayable).strip():
            return {"success": False, "error": "displayable is required and cannot be empty."}
        if not name or not str(name).strip():
            return {"success": False, "error": "name is required and cannot be empty."}

        assessment_id = str(assessmentId).strip()
        disp_target = str(displayable).strip()
        ctrl_name = str(name).strip()
        ctrl_desc = str(description).strip()

        # Now create the target control
        target_payload = {
            "name": ctrl_name,
            "description": ctrl_desc,
            "displayable": disp_target,
            "alias": disp_target,
            "planId": assessment_id,
            "isPreRequisite": False
        }

        target_resp = await assistant_utils.create_plan_control_api(target_payload, ctx=ctx)
        err = utils.handle_error_response(target_resp, "create_control_l2:create_target_control")
        if err:
            return err

        target_id = target_resp.get("id") if isinstance(target_resp, dict) else None
        if not target_id:
            return {"success": False, "error": utils.error_message(f"create control '{displayable}' in assessment {assessmentId}", target_resp)}

        return {
            "success": True,
            "id": target_id,
            "displayable": disp_target,
            "name": ctrl_name,
            "assessmentId": assessment_id,
            "message": f"Control '{disp_target}' created successfully with ID '{target_id}'."
        }
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error(f"create_control_l2 error: {e}\n")
        return {"success": False, "error": utils.error_message(f"create control '{displayable}' in assessment {assessmentId}", e)}


if constants.ENABLE_CCOW_API_TOOLS:
    @mcp.tool(annotations=utils.tool_annotations('Attach Rule with Control Inputs', read_only=False))
    async def attach_rule_with_inputs(
        rule_id: str,
        assessment_name: str,
        control_id: str,
        input_values: dict[str, dict[str, Any]] | None = None,
        create_evidence: bool = True,
        dry_run: bool = False,
        pending_dependency_inputs: list[str] | None = None,
        evidence_name: str | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Attach an existing published rule with safe, control-specific input mappings.

        Omitted inputs use rule defaults. Every assessment-sourced
        input has its own <input_name>_<control_displayable> key and explicit mapping.
        If a rule is already attached, its inputs, dependencies and evidence are
        reset before a fresh attachment. Shared input values are kept for other
        controls. input_values contains only overrides: {"value": 14}, raw text files with
        file_name, or {"use_rule_default": true} to reset an existing value.
        Empty file overrides clear the stored value. Optional empty
        defaults remain empty. Declare dependency inputs separately; empty values do
        not establish dependencies. Required missing values return needs_input.

        Args:
            rule_id: Existing published tenant rule UUID, not a name or catalog ID.
            assessment_name: Exact assessment name used to verify control membership.
            control_id: Target leaf control UUID.
            input_values: Overrides keyed by exact rule input name. Omit unchanged defaults.
            create_evidence: Request automatic evidence when linking the rule (default True).
            evidence_name: Optional evidence template name; requires create_evidence=True.
            dry_run: Validate and preview without writing (default False).
            pending_dependency_inputs: Inputs supplied by later control-output dependencies.

        Returns:
            dict[str, Any]:
                needs_input - lists all conflicts without writing. Resubmit only known choices.
                ready is a read-only preview. attached/reattached includes verified mappings.
                partial_failure means a write may have occurred: inspect inputs before retrying.
                Automatic evidence is requested, not execution-verified. Pending dependencies
                must be configured and verified before the assessment runs.
        """
        write_started = False
        try:
            if evidence_name is not None:
                evidence_name = evidence_name.strip()
                if not evidence_name:
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'evidence_name cannot be empty',
                    }
                if not create_evidence:
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'evidence_name requires create_evidence=True',
                    }
            uuid.UUID(rule_id)
            uuid.UUID(control_id)
            control_url = f'{constants.URL_PLAN_CONTROLS}/{control_id}'
            target_control = await rule.request_rule_input_api(control_url, ctx=ctx)
            if (
                target_control.get('leafControl') is False
                or target_control.get('planControls')
            ):
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'Control must be the requested leaf control',
                }
            assessment_id = target_control.get('planId') or target_control.get('assessmentId')
            if not assessment_id:
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'Control has no assessment',
                }
            assessment = await rule.request_rule_input_api(f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx)
            if assessment.get('name') != assessment_name:
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'Control does not belong to the named assessment',
                }
            published_rule = await rule.get_published_rule(rule_id, ctx)
            rule_inputs = published_rule.get('ruleInputs') or {}
            reset = None
            planning_control = target_control
            if target_control.get('ruleId'):
                reset = rule.build_control_reset_plan(assessment, target_control)
                planning_control = {**target_control, 'ruleId': None, 'dependedInputs': {}}
            assessment_inputs, file_uploads, input_bindings, input_conflicts = await rule.build_control_input_plan(
                reset['assessment'] if reset else assessment,
                planning_control,
                rule_inputs or {},
                input_values or {},
                pending_dependency_inputs or [],
                ctx,
            )
            if input_conflicts:
                return {
                    'success': False,
                    'status': 'needs_input',
                    'changed': False,
                    'conflicts': input_conflicts,
                }
            if dry_run:
                return {
                    'success': True,
                    'status': 'ready',
                    'changed': False,
                    'bindings': input_bindings,
                    **({'cleanup': reset['preview']} if reset else {}),
                }
            if reset:
                latest_assessment = await rule.request_rule_input_api(
                    f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx,
                )
                latest_control = await rule.request_rule_input_api(control_url, ctx=ctx)
                if latest_assessment != assessment or latest_control != target_control:
                    raise ValueError('Assessment or control changed; refresh before retrying')
                write_started = True
                assessment, target_control = await rule.apply_control_reset(
                    assessment, target_control, reset, ctx,
                )
            copy_file_keys = {
                binding['assessment_input_key']
                for binding in input_bindings
                if str(rule_inputs[binding['input_name']].get('type', '')).lower() == 'file'
                and (
                    target_control.get('ruleId') != rule_id
                    or (input_values or {}).get(binding['input_name'], {}).get('use_rule_default') is True
                )
            }
            write_started = write_started or bool(
                file_uploads or copy_file_keys
                or assessment_inputs != (assessment.get('inputs') or {})
            )
            saved_input_keys = await rule.save_assessment_input_changes(
                assessment,
                assessment_inputs,
                file_uploads,
                ctx,
                copy_file_keys=copy_file_keys,
            )
            if target_control.get('ruleId') != rule_id:
                latest_control = await rule.request_rule_input_api(control_url, ctx=ctx)
                if latest_control.get('ruleId') not in (target_control.get('ruleId'), rule_id):
                    return {
                        'success': False,
                        'status': 'partial_failure' if write_started else 'invalid_request',
                        'error': 'Attached rule changed; inspect the control before retrying',
                    }
                write_started = True
                attach_payload = {
                    'ruleId': rule_id,
                    'createEvidence': create_evidence,
                    'addAllAssessmentUserInputsWithValues': False,
                    'AddAsAssessmentUserInput': False,
                }
                await rule.request_rule_input_api(
                    f'{control_url}/link-rule',
                    'POST',
                    attach_payload,
                    ctx,
                )
            verified_control = await rule.request_rule_input_api(control_url, ctx=ctx)
            verified_assessment = await rule.request_rule_input_api(f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx)
            if verified_control.get('ruleId') != rule_id:
                return {
                    'success': False,
                    'status': 'partial_failure' if write_started else 'invalid_request',
                    'error': 'Rule attachment could not be verified',
                }
            verification_keys = set(saved_input_keys)
            verification_keys.update(binding['assessment_input_key'] for binding in input_bindings)
            for input_key in verification_keys:
                changed_fields = rule.find_assessment_input_differences(
                    assessment_inputs[input_key],
                    (verified_assessment.get('inputs') or {}).get(input_key),
                )
                if changed_fields:
                    return {
                        'success': False,
                        'status': 'partial_failure' if write_started else 'invalid_request',
                        'error': f'Input {input_key} verification failed: {', '.join(changed_fields)}',
                    }
            evidence_template = None
            evidence_created = False
            if evidence_name:
                evidence_template = await rule.find_rule_evidence(
                    assessment_id, control_id, evidence_name, ctx,
                )
                if evidence_template is None:
                    write_started = True
                    evidence_payload = {
                        'planControlID': control_id,
                        'reCalculateCompliancePCT': True,
                        'templateType': 'evidence',
                        'ownerType': 'user',
                        'type': 'assign',
                        'isUploadFlow': True,
                        'userSelectedComplianceWeight__': 5,
                        'removeGraphConfigYamlFile': True,
                        'name': evidence_name,
                        'description': evidence_name,
                        'userDefinedSynthesizerName': 'rule_default_synthesizer_card',
                    }
                    await rule.request_rule_input_api(
                        f'{control_url}/evidences', 'POST', evidence_payload, ctx,
                    )
                    evidence_template = await rule.find_rule_evidence(
                        assessment_id, control_id, evidence_name, ctx,
                    )
                    if evidence_template is None:
                        return {
                            'success': False,
                            'status': 'partial_failure' if write_started else 'invalid_request',
                            'error': 'Created evidence template could not be verified',
                        }
                    evidence_created = True
            result = {
                'success': True,
                'status': 'reattached' if reset else ('attached' if write_started else 'unchanged'),
                'verified': True,
                'bindings': input_bindings,
                'pending_dependencies': pending_dependency_inputs or [],
                'evidence_requested': evidence_created or (create_evidence and target_control.get('ruleId') != rule_id),
            }
            if evidence_template is not None:
                result['evidence_template'] = {
                    'id': evidence_template['id'],
                    'name': evidence_name,
                    'created': evidence_created,
                    'verified': True,
                }
            return result
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError) as error:
            logger.exception("attach_rule_with_inputs failed")
            return {
                'success': False,
                'status': 'partial_failure' if write_started else 'invalid_request',
                'error': str(error) if type(error) is ValueError else 'Received data in an unexpected format. Please inspect the current state before retrying.',
            }
        except Exception as error:
            logger.exception("attach_rule_with_inputs failed unexpectedly")
            return {
                'success': False,
                'status': 'partial_failure' if write_started else 'invalid_request',
                'error': 'Unable to complete the rule attachment. Please inspect the current state before retrying.',
            }


    @mcp.tool(annotations=utils.tool_annotations('Save Rule Assessment Input', read_only=False))
    async def save_rule_assessment_input(
        assessment_id: str,
        input_key: str,
        value: Any,
        input_type: str = 'string',
        file_name: str = '',
        allow_shared_update: bool = False,
        ctx: Context | None = None,
        control_id: str | None = None,
    ) -> dict[str, Any]:
        """Create or update a stored assessment value while preserving its control mappings.

        Args:
            assessment_id: Assessment plan UUID.
            input_key: Assessment input key normally; exact attached rule input name
                when control_id is supplied. The returned input_key is the stored key.
            value: Typed JSON value, or raw UTF-8 file content when input_type=file.
            input_type: string, bool, integer, float, file, jq_expression or sql_expression.
            file_name: Required for non-empty file content; ignored for scalar inputs.
            allow_shared_update: Set True only for an assessment-wide shared-key update.
                This does not allow changing other controls in control_id mode.
            control_id: Optional leaf control UUID in this assessment. Requires an attached
                published rule and matching input_type. Saves <input_key>_<displayable>
                and its mapping; existing independent keys are reused. Other controls are preserved.

        Returns:
            dict[str, Any]:
                Returns verified success, or an error. partial_failure means a write may have
                occurred; inspect the assessment inputs before retrying. Existing types cannot
                change. With control_id, saves an independent value for one input of the
                already-attached rule. Each changed key is patched separately. File uploads use an empty input, then
                update-input, then a final file-reference patch on that same key. Rule
                default files are copied by hash; raw text overrides are uploaded as provided.
                Empty file content clears the stored value without calling update-input.
                A failed upload can leave the selected input empty until a successful retry.
                This call waits for saving and verification, then returns the final result.
        """
        assessment_input_key = input_key
        write_started = False
        try:
            if not assessment_input_key.strip():
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'input_key is required',
                }
            uuid.UUID(assessment_id)
            assessment = await rule.request_rule_input_api(f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx)
            assessment_inputs = deepcopy(assessment.get('inputs') or {})
            rule_input_name = assessment_input_key
            target_control = None
            if control_id:
                uuid.UUID(control_id)
                control_url = f'{constants.URL_PLAN_CONTROLS}/{control_id}'
                target_control = await rule.request_rule_input_api(control_url, ctx=ctx)
                if (
                    (target_control.get('planId') or target_control.get('assessmentId'))
                    != assessment_id
                    or target_control.get('leafControl') is False
                    or target_control.get('planControls')
                ):
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Control must be a leaf in the specified assessment',
                    }
                attached_rule_id = target_control.get('ruleId')
                if not attached_rule_id:
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Control has no attached rule',
                    }
                published_rule = await rule.get_published_rule(attached_rule_id, ctx)
                rule_input = (published_rule.get('ruleInputs') or {}).get(rule_input_name)
                if not isinstance(rule_input, dict):
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Input does not exist on the attached published rule',
                    }
                if rule_input_name in (target_control.get('dependedInputs') or {}):
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Input is supplied by a control-output dependency',
                    }
                if str(rule_input.get('type', '')).lower() != input_type.lower():
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'input_type must match the attached rule input type',
                    }
                input_choice = {'value': value}
                if input_type.lower() == 'file':
                    input_choice['file_name'] = file_name
                assessment_inputs, _, input_bindings, input_conflicts = await rule.build_control_input_plan(
                    assessment,
                    target_control,
                    {rule_input_name: rule_input},
                    {rule_input_name: input_choice},
                    [],
                    ctx,
                )
                if input_conflicts:
                    return {'success': False, 'status': 'needs_input', 'conflicts': input_conflicts}
                assessment_input_key = input_bindings[0]['assessment_input_key']
                input_definition = assessment_inputs[assessment_input_key]
            else:
                input_definition = deepcopy(
                    (
                        assessment_inputs.get(assessment_input_key)
                        or {'type': input_type.lower(), 'controlInputsMapping': []}
                    ),
                )
            if str(input_definition.get('type', '')).lower() != input_type.lower():
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'Cannot change an existing input type',
                }
            consumer_controls = {
                str(mapping['cowDisplayable'])
                for mapping in input_definition.get('controlInputsMapping') or []
                if mapping.get('cowDisplayable') is not None
            }
            if len(consumer_controls) > 1 and not allow_shared_update:
                return {
                    'success': False,
                    'status': 'needs_input',
                    'affected_controls': sorted(consumer_controls),
                }
            file_uploads = {}
            if input_type.lower() == 'file':
                if not isinstance(value, str):
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Files require raw text',
                    }
                if value and (not isinstance(file_name, str) or not file_name.strip()):
                    return {
                        'success': False,
                        'status': 'invalid_request',
                        'error': 'Non-empty files require file_name',
                    }
                file_uploads[assessment_input_key] = (value, file_name)
            else:
                rule.validate_rule_input_value(value, input_type, input_definition.get('allowedValues'))
            input_definition['defaultvalue'] = value if not file_uploads else ''
            assessment_inputs[assessment_input_key] = input_definition
            if target_control and await rule.request_rule_input_api(control_url, ctx=ctx) != target_control:
                return {
                    'success': False,
                    'status': 'invalid_request',
                    'error': 'Control changed; refresh before retrying',
                }
            write_started = True
            await rule.save_assessment_input_changes(assessment, assessment_inputs, file_uploads, ctx)
            save_result = {
                'success': True,
                'verified': True,
                'input_key': assessment_input_key,
            }
            if target_control:
                if await rule.request_rule_input_api(control_url, ctx=ctx) != target_control:
                    return {
                        'success': False,
                        'status': 'partial_failure' if write_started else 'invalid_request',
                        'error': 'Control changed during input update; inspect its mappings',
                    }
                save_result.update(control_id=control_id, rule_input_name=rule_input_name)
            return save_result
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError) as error:
            logger.exception("save_rule_assessment_input failed")
            return {
                'success': False,
                'status': 'partial_failure' if write_started else 'invalid_request',
                'error': str(error) if type(error) is ValueError else 'Received data in an unexpected format. Please inspect the current state before retrying.',
            }
        except Exception as error:
            logger.exception("save_rule_assessment_input failed unexpectedly")
            return {
                'success': False,
                'status': 'partial_failure' if write_started else 'invalid_request',
                'error': 'Unable to save the assessment input. Please inspect the current state before retrying.',
            }


    @mcp.tool(annotations=utils.tool_annotations("Get Assessment Default Scope", read_only=True))
    async def get_assessment_default_scope(
        assessment_id: str, ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Get the default Application Scope saved on an assessment.

        Args:
            - assessment_id (str): Assessment plan UUID.

        Returns:
            The saved scope ID, name, and application IDs, or the binding status if unavailable.
        """
        try:
            logger.info("get_assessment_default_scope: assessment_id=%s", assessment_id)
            output = await assistant_utils.get_assessment_default_scope(assessment_id, ctx)

            error = utils.build_structured_error(output, "rules:get_assessment_default_scope")
            if error:
                logger.error("get_assessment_default_scope error: %s", error)
                return {**output, "success": False, "error": error}

            return output
        except Exception:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.build_structured_error(
                    f"Could not read the default application scope for assessment {assessment_id}.",
                    "rules:get_assessment_default_scope",
                ),
            }


    @mcp.tool(annotations=utils.tool_annotations("Reconcile Assessment Scope", read_only=False))
    async def reconcile_assessment_scope(
        assessment_id: str,
        scope_id: str,
        add_application_ids: list[str] | None = None,
        remove_application_ids: list[str] | None = None,
        apply: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Check or set the default Application Scope on an existing assessment.

        To check the default, pass assessment_id and scope_id with apply=False.
        If the IDs differ, binding_required reports the saved scope_id and the requested expected_scope_id.
        To set the default, pass the same IDs with apply=True after the user approves the change.
        The tool verifies the saved scope before reporting success.

        Args:
            - assessment_id (str): ID of the assessment to check or update.
            - scope_id (str): ID of the existing scope you want the assessment to use.
            - apply (bool): Keep False to check. Set True to save an approved change.
            - add_application_ids (list[str]): Optional IDs to add to the selected scope.
            - remove_application_ids (list[str]): Optional IDs to remove from the selected scope.

        Leave both application lists empty when the user only wants to set the default.
        """
        try:
            logger.info("reconcile_assessment_scope: assessment_id=%s", assessment_id)
            binding = await assistant_utils.reconcile_assessment_scope_binding(
                assessment_id, scope_id, apply=apply, ctx=ctx,
            )
            output = binding
            if binding["success"] and (add_application_ids or remove_application_ids):
                output = await assistant_utils.update_application_scope_applications(
                    binding["scope_id"],
                    add_application_ids,
                    remove_application_ids,
                    apply=apply,
                    ctx=ctx,
                )
                output["assessment_id"] = binding["assessment_id"]
                if binding.get("binding_updated"):
                    output["binding_updated"] = True
                    output["scope_id"] = binding["scope_id"]
            elif binding["success"]:
                output["verified"] = True

            error = utils.build_structured_error(output, "rules:reconcile_assessment_scope")
            if error:
                logger.error("reconcile_assessment_scope error: %s", error)
                return {**output, "success": False, "error": error}

            return output
        except Exception:
            logger.error(traceback.format_exc())
            return {
                "success": False,
                "error": utils.build_structured_error(
                    f"Could not reconcile the application scope for assessment {assessment_id}. Check the binding and saved applications before retrying.",
                    "rules:reconcile_assessment_scope",
                ),
            }


    @mcp.tool()
    async def check_assessment_readiness(
        assessment_id: str,
        use_default_config: bool = True,
        control_ids: list[str] | None = None,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Check an assessment plan for missing inputs and application configuration issues.

        Args:
            assessment_id: Assessment plan UUID, not an assessment run ID.
            use_default_config: Use the platform's default reconciliation configuration.
            control_ids: Optional control UUIDs to check. Omit or pass [] to check all controls.

        Returns:
            The complete platform report: planId, controlsChecked, checksRun,
            checksSkipped, findings, summary, warnings, and ready. A report with
            ready=False is a completed check with issues, not a request failure.
        """
        try:
            uuid.UUID(assessment_id)
            for control_id in control_ids or []:
                uuid.UUID(control_id)

            payload = {
                "planId": assessment_id,
                "useDefaultConfig": use_default_config,
                "controlIds": control_ids if control_ids is not None else [],
            }
            response = await utils.make_API_call_to_CCow_and_get_response(
                f"{constants.URL_PLAN_INSTANCES}/reconcile", "POST", payload, ctx=ctx
            )
            error = utils.handle_error_response(response, "check_assessment_readiness")
            if error:
                return error
            if not isinstance(response, dict) or not response:
                return {"success": False, "error": "Invalid reconciliation response from the platform."}
            return response
        except (ValueError, TypeError, AttributeError):
            return {"success": False, "error": "assessment_id and control_ids must be valid UUIDs."}
        except Exception:
            logger.exception("check_assessment_readiness failed")
            return {"success": False, "error": "Unable to check assessment readiness. Please retry or contact support."}


    @mcp.tool(annotations=utils.tool_annotations('Inspect Rule Assessment Inputs', read_only=True))
    async def inspect_rule_assessment_inputs(
        assessment_id: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """Inspect assessment values and their control mappings without changing anything.

        Args:
            assessment_id: Assessment plan UUID, not an assessment run ID.

        Returns:
            dict[str, Any]:
                Returns input keys, types, scalar values or file references, and control mappings.
                File content is excluded; use read_rule_input_file to inspect a configuration.
        """
        try:
            uuid.UUID(assessment_id)
            assessment = await rule.request_rule_input_api(f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx)
            assessment_inputs = deepcopy(assessment.get('inputs') or {})
            for input_definition in assessment_inputs.values():
                if (
                    str(input_definition.get('type', '')).lower() == 'file'
                    and isinstance(input_definition.get('defaultvalue'), dict)
                ):
                    input_definition['defaultvalue'].pop('FileContent', None)
            return {
                'success': True,
                'assessment_id': assessment_id,
                'inputs': assessment_inputs,
            }
        except (ValueError, TypeError, KeyError) as error:
            logger.exception("inspect_rule_assessment_inputs failed")
            return {'success': False, 'error': str(error) if type(error) is ValueError else 'Received data in an unexpected format. Please inspect the current state before retrying.'}
        except Exception as error:
            logger.exception("inspect_rule_assessment_inputs failed unexpectedly")
            return {
                'success': False,
                'error': 'Unable to inspect assessment inputs. Please retry or contact support.',
            }


    @mcp.tool(annotations=utils.tool_annotations('Get Rule Default Inputs', read_only=True))
    async def get_rule_default_inputs(
        rule_id: str,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Get default input definitions from an existing published CC rule.

        Args:
            rule_id: Published rule UUID.

        Returns:
            dict:
                - success: Whether the request succeeded.
                - rule_id: Requested rule UUID.
                - rule_name: Published rule name.
                - inputs: Input definitions, including defaults and file metadata.
                - error: Error message when the request fails.
        """
        try:
            uuid.UUID(rule_id)

            published_rule = await rule.get_published_rule(rule_id, ctx)
            rule_inputs = published_rule.get("ruleInputs") or {}

            return {
                "success": True,
                "rule_id": rule_id,
                "rule_name": published_rule.get("name", ""),
                "inputs": deepcopy(rule_inputs),
            }

        except ValueError as error:
            logger.exception("get_rule_default_inputs failed")
            return {"success": False, "error": str(error)}
        except Exception:
            logger.exception("get_rule_default_inputs failed unexpectedly")
            return {
                "success": False,
                "error": "Unable to get rule default inputs. Please retry or contact support.",
            }


    @mcp.tool(annotations=utils.tool_annotations('Read Rule Input File', read_only=True))
    async def read_rule_input_file(file_hash: str, ctx: Context | None = None) -> dict[str, Any]:
        """Read a configuration file using its stored FileHash.

        Args:
            file_hash: FileHash from a rule or assessment file reference, not an etag.

        Returns:
            dict[str, Any]:
                Returns decoded UTF-8 content and file_name. Errors do not return empty content.
                Supply the decoded text when saving a changed configuration; do not send Base64.
        """
        try:
            downloaded_file = await rule.download_rule_input_file(file_hash, ctx)
            return {
                'success': True,
                'file_name': downloaded_file['file_name'],
                'content': downloaded_file['content'],
            }
        except (ValueError, TypeError, KeyError, IndexError, UnicodeError) as error:
            logger.exception("read_rule_input_file failed")
            return {'success': False, 'error': str(error) if type(error) is ValueError else 'Received data in an unexpected format. Please inspect the current state before retrying.'}
        except Exception as error:
            logger.exception("read_rule_input_file failed unexpectedly")
            return {
                'success': False,
                'error': 'Unable to read the input file. Please retry or contact support.',
            }

    @mcp.tool(annotations=utils.tool_annotations("Update Evidence Record Links", read_only=False))
    async def update_evidence_record_links(
        assessment_id: str,
        links: list[EvidenceRecordLink],
        config_name: str = "EvidenceRecordLink",
        description: str = "",
        confirm: bool = False,
        ctx: Context | None = None,
    ) -> dict[str, Any]:
        """
        Link evidence records between controls of an assessment.

        PURPOSE:
        Each link connects a column in a SOURCE control's evidence to a column in a
        TARGET control's evidence (e.g. MergeRequestID in GitlabMergeRequestList on
        control 2.1 → ResourceID in GitLabPipelineJobsReport on control 1.3), so related
        records can be traced across controls after the assessment runs.

        ⚠️ REPLACES THE WHOLE CONFIGURATION:
        The platform stores one link configuration per assessment. Every call replaces it,
        so `links` MUST contain every link that should exist afterwards, not only new ones.
        If the user only wants to add a link, ask them for the full list (or the links
        already configured) before confirming.

        ✅ CONFIRMATION-BASED SAFETY FLOW:
        - confirm=False (default): validates the links and returns a PREVIEW of the YAML
          and a readable link summary. Nothing is saved.
        - Show the preview to the user and wait for explicit approval.
        - confirm=True: saves the configuration. Call it only after the user approves.

        INPUT RULES:
        - assessment_id: assessment (plan) UUID. Resolve names with fetch_assessments,
          check_l2_assessment_exist or check_asset_exist first.
        - control: the control displayable as a STRING ('1.10', not 1.10).
        - evidence: the evidence name exactly as the rule attachment created it (the
          evidence_name passed to attach_rule_with_inputs; in a use case, the producing rule
          step's config.evidenceName). The preview reports any evidence that is not found.
        - column: a column of that evidence, exactly as in the "Evidence Schema" section of the
          producing rule's README. The source (raw records) column is the evidence's unique
          column (normally ResourceID), so each verdict opens exactly one record.
        - sequence: optional; defaults to list order.
        - From a use case's link_evidence_records step: pass its config.links unchanged
          (executionPoint goes in execution_point; tag in tag) and the ID of the assessment
          named in config.assessmentName.

        Args:
            assessment_id (str): Assessment / asset plan ID.
            links (list[EvidenceRecordLink]): Complete list of source → target links.
            config_name (str): Name stored in the configuration metadata.
            description (str): Description stored in the metadata (defaults to config_name).
            confirm (bool): False → preview only; True → save.

        Returns:
            dict:
                - success (bool)
                - preview (bool): True when nothing was saved yet.
                - yaml (str): The configuration body.
                - links (list[str]): Readable summary of each link.
                - warnings (list[str], optional)
                - error (str, optional)
                - next_step (str, optional)
        """
        try:
            logger.info(f"update_evidence_record_links: assessment_id={assessment_id}, links={len(links or [])}, confirm={confirm}\n")

            try:
                uuid.UUID(str(assessment_id).strip())
            except (ValueError, TypeError):
                return {"success": False, "error": "assessment_id must be a valid UUID."}
            assessment_id = str(assessment_id).strip()

            if not links:
                return {"success": False, "error": "Provide at least one link."}

            # Basic consistency checks
            sequences = [link.sequence for link in links if link.sequence is not None]
            if len(sequences) != len(set(sequences)):
                return {"success": False, "error": "Duplicate sequence numbers in links."}

            warnings: list[str] = []
            for link in links:
                if link.source.model_dump() == link.target.model_dump():
                    return {
                        "success": False,
                        "error": f"Link source and target are identical: {link.source.model_dump()}",
                    }

            # Check that every evidence name exists in the assessment
            evidence_resp = await utils.make_API_call_to_CCow_and_get_response(
                f"{constants.URL_PLANS}/{assessment_id}/fetch-all-evidences", "POST", ctx=ctx
            )
            if isinstance(evidence_resp, dict) and isinstance(evidence_resp.get("items"), list):
                known_evidences = {item.get("name") for item in evidence_resp["items"] if item.get("name")}
                requested = {ref.evidence for link in links for ref in (link.source, link.target)}
                unknown = sorted(requested - known_evidences)
                if unknown:
                    return {
                        "success": False,
                        "error": f"Evidence not found in assessment '{assessment_id}': {unknown}",
                        "available_evidences": sorted(known_evidences)[:100],
                        "next_step": "Correct the evidence names: use the evidence name each rule attachment created (its evidence_name), then try again.",
                    }
            else:
                logger.warning(f"update_evidence_record_links: could not verify evidences: {evidence_resp}\n")
                warnings.append("Evidence names could not be verified against the assessment.")

            yaml_body = build_evidence_link_yaml(links, config_name, description or config_name)
            link_summary = [
                f"[{link.sequence if link.sequence is not None else i}] "
                f"{link.source.control}/{link.source.evidence}.{link.source.column} → "
                f"{link.target.control}/{link.target.evidence}.{link.target.column}"
                for i, link in enumerate(links, start=1)
            ]

            if not confirm:
                return {
                    "success": True,
                    "preview": True,
                    "assessment_id": assessment_id,
                    "links": link_summary,
                    "yaml": yaml_body,
                    "warnings": warnings,
                    "message": (
                        "Preview only. Saving replaces ALL existing evidence links on this "
                        "assessment with the links above."
                    ),
                    "next_step": "Show this preview to the user. After explicit approval, call again with confirm=True.",
                }

            # The endpoint expects a raw YAML body as text/plain
            headers = dict(wsutils.create_header(ctx))
            for key in list(headers):
                if key.lower() == "content-type":
                    del headers[key]
            headers["Content-Type"] = "text/plain"

            resp = await asyncio.to_thread(
                wsutils.post,
                path=wsutils.build_api_url(
                    endpoint=f"{constants.URL_PLANS}/{assessment_id}/update-evidence-link-config"
                ),
                data=yaml_body,
                header=headers,
            )
            logger.debug(f"update_evidence_record_links output: {resp}\n")

            error = utils.handle_error_response(resp, "update_evidence_record_links")
            if error:
                return error

            return {
                "success": True,
                "preview": False,
                "assessment_id": assessment_id,
                "links": link_summary,
                "warnings": warnings,
                "message": f"Saved {len(links)} evidence record link(s) for assessment '{assessment_id}'.",
                **utils.ui_fields("Assessment", utils.get_assessment_details_ui_url(assessment_id)),  # standard keys uiUrl / uiLink (was "ui-url")
            }

        except Exception as e:
            logger.error(traceback.format_exc())
            logger.error(f"update_evidence_record_links error: {e}\n")
            return {"success": False, "error": utils.error_message(f"update the evidence record links of assessment {assessment_id}", e)}