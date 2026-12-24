from mcptypes.exception import CCowExceptionVO
import base64
import csv
import json
import math
import uuid
from copy import deepcopy
import re
from datetime import datetime
from io import BytesIO, StringIO
from typing import Any, Dict, List, Union, Optional

import os

import pandas as pd
import toml
from ruamel.yaml import YAML

import mcptypes.rule_type as vo
from constants import constants
from utils import rule, utils, wsutils
from utils.debug import logger
from fastmcp import Context

yaml = YAML()
yaml.indent(mapping=2, sequence=4, offset=2)
yaml.preserve_quotes = True


VALID_INPUT_DATA_TYPES = {
    "FILE", "HTTP_CONFIG", "STRING", "INT", "FLOAT", "BOOLEAN", "DATE", "DATETIME"
}

def is_valid_key(element, key, array_check: bool = False):
    if not element or not key or key not in element:
        return False
    value = element[key]
    if ((isinstance(value, int) and value >= 0) or value):
        if array_check:
            if (isinstance(value, list) or isinstance(value, set) or isinstance(value, tuple) and len(value) > 0):
                return True
            else:
                return False
        return True

    return False

def is_valid_array(ele, key):
    return is_valid_key(ele, key, array_check=True)


def decode_content(content: str) -> str:
    """Decode base64 content"""
    try:
        if content:
            return base64.b64decode(content).decode("utf-8")
        return ""
    except Exception:
        return ""


def extract_capabilities_from_readme(readme_content: str) -> list[str]:
    """Extract capabilities from README content"""
    if not readme_content:
        return []

    capabilities = []
    readme_lower = readme_content.lower()

    # Look for action words and capabilities
    capability_indicators = ["validate", "transform", "check", "process", "generate", "filter", "convert", "analyze", "compare", "merge", "split", "join",
                             "aggregate", "calculate", "format", "parse", "extract", "match", "classify", "sort", "group", "report", "summarize", "notify", "send", "receive"]

    for indicator in capability_indicators:
        if indicator in readme_lower:
            capabilities.append(indicator)

    return list(set(capabilities))


def extract_purpose_from_description(description: str) -> str:
    """Extract purpose from task description"""
    sentences = description.split(".")
    if sentences:
        first_sentence = sentences[0].strip()
        action_words = ["validates", "transforms", "generates",
                        "processes", "checks", "converts", "analyzes"]
        for word in action_words:
            if word.lower() in first_sentence.lower():
                return first_sentence
        return first_sentence
    return description[:100] + "..." if len(description) > 100 else description


def categorize_tasks_by_tags(tasks_info: list[dict[str, Any]]) -> dict[str, list[str]]:
    """Categorize tasks by their tags"""
    categories = {}
    for task in tasks_info:
        for tag in task.get("tags", []):
            if tag not in categories:
                categories[tag] = []
            categories[tag].append(task["name"])
    return categories


def extract_use_cases_from_readme(readme_content: str) -> list[str]:
    """Extract use cases from README content"""
    if not readme_content:
        return []

    use_cases = []
    lines = readme_content.split("\n")

    for line in lines:
        line_lower = line.lower().strip()
        if any(indicator in line_lower for indicator in ["use case", "example", "scenario", "when to use"]):
            use_cases.append(line.strip())

    return use_cases[:3]


def generate_detailed_template_guidance(template_content: str, task_input: vo.TaskInputVO) -> dict[str, Any]:
    """Generate detailed guidance for filling out a template"""
    guidance = {"overview": f"This template is for {task_input.description}", "format": f"Please provide content in {task_input.format.upper()} format", "structure_explanation": explain_template_structure(
        template_content, task_input.format), "required_fields": extract_required_fields(template_content, task_input.format), "field_descriptions": generate_field_descriptions(template_content, task_input.format), "tips": generate_format_tips(task_input.format)}
    return guidance


def explain_template_structure(template_content: str, format_type: str) -> str:
    """Explain the structure of the template"""
    if not template_content:
        return "Template structure not available"

    if format_type.lower() == "toml":
        return "This TOML file contains sections [section_name] with key-value pairs. Follow the exact section names and provide your values."
    elif format_type.lower() == "json":
        return "This JSON file contains nested objects and arrays. Maintain the structure and replace values with your data."
    elif format_type.lower() == "yaml":
        return "This YAML file uses indentation to show structure. Maintain the indentation and replace values."
    else:
        return f"This {format_type} file contains configuration data. Follow the template structure."


def extract_required_fields(template_content: str, format_type: str) -> list[str]:
    """Extract required fields from template content"""
    required_fields = []

    if not template_content:
        return required_fields

    try:
        if format_type.lower() == "json":
            keys = re.findall(r'"([^"]+)":', template_content)
            required_fields = list(set(keys))

        elif format_type.lower() == "toml":
            lines = template_content.split("\n")
            for line in lines:
                if "=" in line and not line.strip().startswith("#"):
                    key = line.split("=")[0].strip()
                    if key:
                        required_fields.append(key)

        elif format_type.lower() == "yaml":
            lines = template_content.split("\n")
            for line in lines:
                if ":" in line and not line.strip().startswith("#"):
                    key = line.split(":")[0].strip()
                    if key and not key.startswith("-"):
                        required_fields.append(key)

    except Exception:
        pass

    return list(set(required_fields))


def generate_field_descriptions(template_content: str, format_type: str) -> dict[str, str]:
    """Generate descriptions for template fields"""
    descriptions = {}
    required_fields = extract_required_fields(
        template_content, format_type)

    for field in required_fields:
        descriptions[field] = f"Configuration value for {field}"

    return descriptions


def generate_format_tips(format_type: str) -> list[str]:
    """Generate format-specific tips"""
    tips = {"json": ["Use double quotes for strings", "Don't forget commas between items", "Use proper brackets: {} for objects, [] for arrays"], "toml": ["Use [section] headers for grouping",
                                                                                                                                                           "Strings can use single or double quotes", "Use # for comments"], "yaml": ["Indentation is important - use spaces, not tabs", "Use # for comments", "Strings usually don't need quotes unless they contain special characters"]}
    return tips.get(format_type.lower(), ["Follow the template structure exactly"])


def generate_example_content(template_content: str, format_type: str) -> str:
    """Generate example content based on template"""
    if not template_content:
        return f"Example {format_type} content"

    if format_type.lower() == "toml":
        return '# Example TOML configuration\n[section]\nkey = "value"'
    elif format_type.lower() == "json":
        return '{\n  "key": "value",\n  "number": 123\n}'
    elif format_type.lower() == "yaml":
        return "key: value\nnumber: 123"
    else:
        return f"Example {format_type} content based on template structure"


def get_template_validation_rules(format_type: str) -> dict[str, Any]:
    """Get validation rules for the format type"""
    rules = {"json": {"syntax": "Must be valid JSON with proper brackets and quotes", "required": "All template fields should be present"}, "toml": {"syntax": "Must follow TOML syntax with proper sections",
                                                                                                                                                     "required": "All template keys should have values"}, "yaml": {"syntax": "Must have correct YAML indentation and structure", "required": "All template fields should be provided"}}
    return rules.get(format_type.lower(), {"syntax": "Follow template format"})


def check_missing_fields(user_content: str, required_fields: list[str]) -> list[str]:
    """Check which required fields are missing from user content"""
    if not required_fields:
        return []

    missing_fields = []

    try:
        for field in required_fields:
            if field not in user_content:
                missing_fields.append(field)
    except Exception:
        pass

    return missing_fields


def generate_content_preview(content: str, format_type: str) -> str:
    """Generate a preview of content for user confirmation"""
    max_preview_length = 200

    if len(content) <= max_preview_length:
        return content

    # For longer content, show beginning and end
    preview = content[: max_preview_length // 2] + \
        "\n...\n" + content[-max_preview_length // 2:]

    # For JSON, try to format nicely
    if format_type.lower() == "json":
        try:
            parsed = json.loads(content)
            if isinstance(parsed, list):
                item_count = len(parsed)
                preview = f"JSON Array with {item_count} items:\n{json.dumps(parsed[:2], indent=2)}"
                if item_count > 2:
                    preview += f"\n... and {item_count - 2} more items"
            elif isinstance(parsed, dict):
                key_count = len(parsed.keys())
                preview_obj = dict(list(parsed.items())[:3])
                preview = f"JSON Object with {key_count} keys:\n{json.dumps(preview_obj, indent=2)}"
                if key_count > 3:
                    preview += f"\n... and {key_count - 3} more keys"
        except:
            # Fallback to truncated content
            pass

    return preview


def validate_template_content_enhanced(task_input: vo.TaskInputVO, user_content: str) -> dict[str, Any]:
    """Enhanced validation for template content including JSON arrays"""
    errors = []
    suggestions = []

    if not user_content.strip():
        errors.append("Content cannot be empty")
        return {"valid": False, "errors": errors, "suggestions": suggestions}

    # Format-specific validation with enhanced JSON handling
    if task_input.format.lower() == "json":
        try:
            parsed_json = json.loads(user_content)

            # Handle JSON arrays specifically
            if isinstance(parsed_json, list):
                # Validate each item in the array
                for i, item in enumerate(parsed_json):
                    if not isinstance(item, (dict, list, str, int, float, bool, type(None))):
                        errors.append(
                            f"Invalid JSON array element at index {i}")
                suggestions.append("JSON array validated successfully")
            elif isinstance(parsed_json, dict):
                # Validate JSON object
                suggestions.append("JSON object validated successfully")
            else:
                # Simple JSON value (string, number, boolean, null)
                suggestions.append("JSON value validated successfully")

        except json.JSONDecodeError as e:
            errors.append(f"Invalid JSON format: {str(e)}")
            suggestions.append(
                "Please ensure your JSON is properly formatted with correct brackets and quotes")
            suggestions.append(
                'For arrays: [{"key": "value"}, {"key": "value"}]')
            suggestions.append(
                'For objects: {"key": "value", "nested": {"key": "value"}}')

    elif task_input.format.lower() == "toml":
        try:
            toml.loads(user_content)
        except Exception as e:
            errors.append(f"Invalid TOML format: {str(e)}")
            suggestions.append(
                "Please ensure your TOML follows the correct syntax with proper [section] headers")

    elif task_input.format.lower() == "yaml":
        try:
            yaml.load(user_content)
        except Exception as e:
            errors.append(f"Invalid YAML format: {str(e)}")
            suggestions.append(
                "Please ensure your YAML has correct indentation and syntax")

    # Check required fields based on template if available
    if task_input.templateFile:
        template_content = decode_content(task_input.templateFile)
        required_fields = extract_required_fields(
            template_content, task_input.format)
        missing_fields = check_missing_fields(
            user_content, required_fields)

        if missing_fields:
            errors.extend(
                [f"Missing required field: {field}" for field in missing_fields])
            suggestions.append(
                f"Please include the following required fields: {', '.join(missing_fields)}")

    return {"valid": len(errors) == 0, "errors": errors, "suggestions": suggestions}


def get_file_extension(format_type: str) -> str:
    """Get appropriate file extension for format type"""
    format_extensions = {"json": ".json", "toml": ".toml",
                         "yaml": ".yaml", "yml": ".yml", "xml": ".xml", "txt": ".txt"}
    return format_extensions.get(format_type.lower(), ".txt")


def validate_parameter_value(value: str, data_type: str) -> dict[str, Any]:
    """Validate parameter value against expected data type"""
    errors = []
    converted_value = value

    try:
        if data_type.upper() == "INT":
            converted_value = int(value)
        elif data_type.upper() == "FLOAT":
            converted_value = float(value)
        elif data_type.upper() == "BOOLEAN":
            if value.lower() in ["true", "yes", "1", "on"]:
                converted_value = True
            elif value.lower() in ["false", "no", "0", "off"]:
                converted_value = False
            else:
                errors.append(
                    "Invalid boolean value. Use: true/false, yes/no, 1/0")
        elif data_type.upper() == "DATE":
            from datetime import datetime

            try:
                datetime.strptime(value, "%Y-%m-%d")
                converted_value = value
            except ValueError:
                errors.append("Invalid date format. Use: YYYY-MM-DD")
        elif data_type.upper() == "DATETIME":
            from datetime import datetime

            try:
                datetime.fromisoformat(value.replace("Z", "+00:00"))
                converted_value = value
            except ValueError:
                errors.append(
                    "Invalid datetime format. Use ISO 8601 format")
        elif data_type.upper() == "STRING":
            converted_value = str(value)
        else:
            # Unknown type, keep as string
            converted_value = str(value)

    except ValueError as e:
        errors.append(f"Cannot convert '{value}' to {data_type}: {str(e)}")

    return {"valid": len(errors) == 0, "errors": errors, "converted_value": converted_value}


def generate_parameter_presentation(task_input: vo.TaskInputVO, task_name: str) -> str:
    """Generate parameter collection presentation"""
    required_text = "Yes" if task_input.required else "No"
    default_text = task_input.defaultValue if task_input.defaultValue else "None"

    presentation = f"Task: {task_name}\n"
    presentation += f"Input: {task_input.name} ({task_input.dataType})\n"
    presentation += f"Description: {task_input.description}\n"
    presentation += f"Required: {required_text}\n"
    presentation += f"Default: {default_text}\n\n"

    if task_input.required:
        presentation += "This input is required. Please provide a value"
        if task_input.defaultValue:
            presentation += ", type 'default' to use default value"
    else:
        presentation += "This input is optional. Please provide a value"
        if task_input.defaultValue:
            presentation += ", type 'default' to use default value"
        presentation += ", or type 'skip' to skip"

    presentation += ":"

    return presentation


def generate_input_overview_presentation_with_unique_ids(input_analysis: dict[str, Any]) -> str:
    """Generate user-friendly input overview presentation with unique IDs"""

    overview = "INPUT COLLECTION OVERVIEW:\n\n"
    overview += "I've analyzed your selected tasks. Here's what we need to configure:\n\n"

    # Template inputs section
    if input_analysis["template_inputs"]:
        overview += "TEMPLATE INPUTS (Files):\n"
        for inp in input_analysis["template_inputs"]:
            required_text = "Required" if inp["required"] else "Optional"
            format_text = f"({inp['format']} file)" if inp["format"] else "(FILE)"
            overview += f"• Task: {inp['task_name']} → Input: {inp['input_name']} {format_text}\n"
            overview += f"  Unique ID: {inp['unique_input_id']}\n"
            overview += f"  Description: {inp['description']}\n"
            overview += f"  Status: {required_text}\n"
        overview += "\n"

    # Parameter inputs section
    if input_analysis["parameter_inputs"]:
        overview += "PARAMETER INPUTS (Values):\n"
        for inp in input_analysis["parameter_inputs"]:
            required_text = "Required" if inp["required"] else "Optional"
            default_info = f" (Default: {inp['default_value']})" if inp["has_default"] else ""
            overview += f"• Task: {inp['task_name']} → Input: {inp['input_name']} ({inp['data_type']}){default_info}\n"
            overview += f"  Unique ID: {inp['unique_input_id']}\n"
            overview += f"  Description: {inp['description']}\n"
            overview += f"  Status: {required_text}\n"
        overview += "\n"

    # Summary section
    overview += "SUMMARY:\n"
    overview += f"- Total inputs needed: {input_analysis['total_count']}\n"

    if input_analysis["template_count"] > 0:
        formats = list(set(
            [inp["format"] for inp in input_analysis["template_inputs"] if inp["format"]]))
        overview += f"- Template files: {input_analysis['template_count']} ({', '.join(formats)})\n"

    if input_analysis["parameter_count"] > 0:
        overview += f"- Parameter values: {input_analysis['parameter_count']}\n"

    overview += f"- Estimated time: ~{int(input_analysis['estimated_minutes'])} minutes\n\n"

    # Show unique ID explanation
    overview += "NOTE: Each input has a unique ID (TaskName.InputName) to handle cases where multiple tasks have the same input names.\n\n"
    overview += "This will be collected step-by-step with progress indicators.\n"
    overview += "Ready to start systematic input collection?"

    return overview


def generate_verification_presentation_with_unique_ids(verification_summary: dict[str, Any]) -> str:
    """Generate user-friendly verification presentation with unique IDs"""

    verification = "INPUT VERIFICATION SUMMARY:\n\n"
    verification += "Please review all collected inputs before rule creation:\n\n"

    # Template files section
    if verification_summary["template_files"]:
        verification += "TEMPLATE INPUTS (Uploaded Files):\n"
        for file_info in verification_summary["template_files"]:
            verification += f"✓ Task Input: {file_info['unique_input_id']}\n"
            verification += f"  Task: {file_info['task_name']} → Input: {file_info['input_name']}\n"
            verification += f"  Format: {file_info['format']}\n"
            verification += f"  File: {file_info['filename']}\n"
            # FIXED: Show file URL in verification
            verification += f"  URL: {file_info['file_url']}\n"
            verification += f"  Size: {file_info['file_size']} bytes\n"
            verification += f"  Status: {file_info['status']}\n\n"

    # Parameter values section
    if verification_summary["parameter_values"]:
        verification += "PARAMETER INPUTS (Values):\n"
        for param_info in verification_summary["parameter_values"]:
            required_text = "Yes" if param_info["required"] else "No"
            verification += f"✓ Task Input: {param_info['unique_input_id']}\n"
            verification += f"  Task: {param_info['task_name']} → Input: {param_info['input_name']}\n"
            verification += f"  Type: {param_info['data_type']}\n"
            verification += f"  Value: {param_info['value']}\n"
            verification += f"  Required: {required_text}\n"
            verification += f"  Status: {param_info['status']}\n\n"

    # Verification checklist
    verification += "VERIFICATION CHECKLIST:\n"
    verification += f"□ All required inputs collected ({verification_summary['total_collected']} total)\n"
    verification += "□ Template files uploaded and validated\n"
    verification += "□ Parameter values set and confirmed\n"
    verification += "□ No missing or invalid inputs\n"
    verification += "□ Ready for rule creation\n\n"

    if verification_summary["missing_inputs"]:
        verification += f"⚠ WARNING: {len(verification_summary['missing_inputs'])} inputs need attention:\n"
        for missing in verification_summary["missing_inputs"]:
            verification += f"  - {missing}\n"
        verification += "\n"

    verification += "Are all these inputs correct?\n"
    verification += "- Type 'yes' to proceed with rule creation\n"
    verification += "- Type 'modify [TaskName.InputName]' to change a specific input\n"
    verification += "- Type 'cancel' to abort rule creation"

    return verification


def validate_rule_structure(rule_data: dict[str, Any]) -> dict[str, Any]:
    """Validate a rule structure and return actionable, self-correcting errors.

    The goal of this validator is to give the calling model precise feedback so
    it can fix the `rule_structure` it submitted without needing to know the full
    schema up front. Every error string states WHAT is wrong, WHERE, and HOW to
    fix it (expected shape / allowed values).

    This runs on every progressive save, so it validates only structural
    correctness that must hold at ANY completion stage (DRAFT → ACTIVE). It does
    NOT enforce completion-only requirements (all inputs collected, mandatory
    compliance outputs, non-empty ioMap) — those are handled by status
    detection. Empty `spec.inputs` and an empty `spec.ioMap` list are valid for
    an in-progress rule; a MISSING key or a malformed entry is not.
    """
    errors = []

    if not isinstance(rule_data, dict):
        return {"valid": False, "errors": [
            "Rule structure must be a JSON object (dict) with top-level keys "
            "'apiVersion', 'kind', 'meta', and 'spec'."
        ]}

    # ---- Top-level ------------------------------------------------------
    if rule_data.get("kind") != "rule":
        errors.append(
            f"Invalid 'kind' (got {rule_data.get('kind')!r}). Set kind: \"rule\"."
        )

    if not rule_data.get("apiVersion"):
        errors.append(
            "Missing 'apiVersion'. Set apiVersion: \"rule.policycow.live/v1alpha1\"."
        )

    # ---- meta -----------------------------------------------------------
    meta = rule_data.get("meta")
    if not isinstance(meta, dict):
        errors.append(
            "Missing or invalid 'meta' section. Expected an object with 'name', "
            "'purpose', 'description', 'labels' (appType/environment/execlevel), "
            "and 'annotations.annotateType'."
        )
    else:
        for field in ("name", "purpose", "description"):
            if not meta.get(field):
                hint = (" 'name' must be a simple identifier — letters, digits, "
                        "underscores; no spaces or special characters."
                        if field == "name" else "")
                errors.append(f"meta.{field} is required and must be non-empty.{hint}")
        # Enforce clean names only for NEW rules — never block updates of
        # already-created rules whose stored name may contain other characters.
        is_update = bool(rule_data.get("existingRuleName"))
        name = meta.get("name")
        if (not is_update and isinstance(name, str) and name
                and not re.match(r"^[A-Za-z0-9_]+$", name)):
            errors.append(
                f"meta.name {name!r} contains spaces or special characters. "
                f"Use only letters, digits, and underscores (e.g. 'GithubPRApprovalCheck')."
            )
        labels = meta.get("labels")
        if not isinstance(labels, dict):
            errors.append(
                "meta.labels is required. Expected: {appType: [<primaryAppType>], "
                "environment: [logical], execlevel: [app]} (each value is an array)."
            )
        else:
            for lbl in ("appType", "environment", "execlevel"):
                val = labels.get(lbl)
                if not (isinstance(val, list) and len(val) > 0):
                    errors.append(
                        f"meta.labels.{lbl} must be a non-empty array. "
                        f"appType must be the primary app type copied from a task's "
                        f"appTags.appType (never invented)."
                    )

    # ---- spec -----------------------------------------------------------
    spec = rule_data.get("spec")
    if not isinstance(spec, dict):
        errors.append(
            "Missing or invalid 'spec' section. Expected an object with 'tasks', "
            "'inputs', 'inputsMeta__', 'outputsMeta__', and 'ioMap'."
        )
        return {"valid": len(errors) == 0, "errors": errors}

    # tasks
    tasks = spec.get("tasks")
    valid_aliases = set()
    if not isinstance(tasks, list) or len(tasks) == 0:
        errors.append(
            "spec.tasks is required and must be a non-empty array. Each task needs "
            "'name' (exact task name), 'alias' (unique short id), 'type': \"task\", "
            "and 'appTags' with a non-empty 'appType' array."
        )
    else:
        for i, task in enumerate(tasks):
            if not isinstance(task, dict):
                errors.append(f"spec.tasks[{i}] must be an object.")
                continue
            for field in ("name", "alias", "type", "appTags"):
                if field not in task or task.get(field) in (None, "", []):
                    errors.append(
                        f"spec.tasks[{i}] is missing '{field}'. Required task fields: "
                        f"name, alias, type, appTags."
                    )
            if task.get("type") not in (None, "task"):
                errors.append(
                    f"spec.tasks[{i}].type must be \"task\" (got {task.get('type')!r})."
                )
            alias = task.get("alias")
            if alias:
                if alias in valid_aliases:
                    errors.append(
                        f"spec.tasks[{i}].alias {alias!r} is duplicated. Each task "
                        f"alias must be unique — ioMap references tasks by alias."
                    )
                valid_aliases.add(alias)
            app_tags = task.get("appTags")
            if isinstance(app_tags, dict):
                if not (isinstance(app_tags.get("appType"), list) and app_tags["appType"]):
                    errors.append(
                        f"spec.tasks[{i}].appTags.appType must be a non-empty array "
                        f"(copied from the task definition via get_task_details())."
                    )

    # inputsMeta__ (mandatory for all rules, even DRAFT)
    inputs_meta = spec.get("inputsMeta__")
    meta_names = set()
    if not isinstance(inputs_meta, list):
        errors.append(
            "spec.inputsMeta__ is mandatory and must be an array (may be empty only "
            "if the rule genuinely has no inputs). Each entry needs at least 'name' "
            "and 'dataType'. Allowed dataType: " + ", ".join(sorted(VALID_INPUT_DATA_TYPES)) + "."
        )
    else:
        for i, m in enumerate(inputs_meta):
            if not isinstance(m, dict):
                errors.append(f"spec.inputsMeta__[{i}] must be an object.")
                continue
            mname = m.get("name")
            if not mname:
                errors.append(f"spec.inputsMeta__[{i}] is missing 'name'.")
            else:
                meta_names.add(mname)
            dtype = m.get("dataType")
            if not dtype:
                errors.append(
                    f"spec.inputsMeta__[{i}] ('{mname}') is missing 'dataType'. "
                    f"Allowed: {', '.join(sorted(VALID_INPUT_DATA_TYPES))}."
                )
            elif str(dtype).upper() not in VALID_INPUT_DATA_TYPES:
                errors.append(
                    f"spec.inputsMeta__[{i}] ('{mname}') has invalid dataType {dtype!r}. "
                    f"Allowed: {', '.join(sorted(VALID_INPUT_DATA_TYPES))}."
                )

            if "allowedValues" in m and not isinstance(m["allowedValues"], list):
                errors.append(
                    f"spec.inputsMeta__[{i}] ('{mname}').allowedValues must be an array. "
                    "Use [] when there are no allowed-value restrictions."
                )

    # inputs (values may be empty during progressive save, but keys must map to meta)
    inputs = spec.get("inputs", {})
    if inputs is None:
        inputs = {}
    if not isinstance(inputs, dict):
        errors.append(
            "spec.inputs must be an object mapping input names to values "
            "(e.g. {\"BucketName\": \"my-bucket\"})."
        )
    elif meta_names:
        for key in inputs:
            if key not in meta_names:
                errors.append(
                    f"spec.inputs['{key}'] has no matching spec.inputsMeta__ entry. "
                    f"Every input key must have a corresponding inputsMeta__ definition "
                    f"(and vice versa). Known inputsMeta__ names: {sorted(meta_names)}."
                )

    # outputsMeta__ (mandatory for all rules, even DRAFT; the draft template always carries it).
    # Structural check only, same as inputsMeta__: the mandatory compliance outputs
    # (CompliancePCT_, ComplianceStatus_, LogFile) are a completion-only requirement handled by
    # status detection, so an in-progress rule is not rejected for lacking them. Previously this
    # section was never validated, so a missing/malformed outputsMeta__ passed through unnoticed.
    outputs_meta = spec.get("outputsMeta__")
    if not isinstance(outputs_meta, list):
        errors.append(
            "spec.outputsMeta__ is mandatory and must be an array. Each entry needs "
            "'name' and 'dataType' (allowed: " + ", ".join(sorted(VALID_INPUT_DATA_TYPES)) + "), "
            "e.g. {name: \"LogFile\", dataType: \"FILE\", required: true}."
        )
    else:
        seen_outputs = set()
        for i, o in enumerate(outputs_meta):
            if not isinstance(o, dict):
                errors.append(f"spec.outputsMeta__[{i}] must be an object.")
                continue
            oname = o.get("name")
            if not oname:
                errors.append(f"spec.outputsMeta__[{i}] is missing 'name'.")
            elif oname in seen_outputs:
                # Duplicate/shadowed outputs are what the recipes' output-cleanliness review
                # asks to avoid, so reject them here as well.
                errors.append(
                    f"spec.outputsMeta__[{i}].name {oname!r} is duplicated. Each output "
                    f"must be defined once."
                )
            else:
                seen_outputs.add(oname)
            odtype = o.get("dataType")
            if not odtype:
                errors.append(
                    f"spec.outputsMeta__[{i}] ('{oname}') is missing 'dataType'. "
                    f"Allowed: {', '.join(sorted(VALID_INPUT_DATA_TYPES))}."
                )
            elif str(odtype).upper() not in VALID_INPUT_DATA_TYPES:
                errors.append(
                    f"spec.outputsMeta__[{i}] ('{oname}') has invalid dataType {odtype!r}. "
                    f"Allowed: {', '.join(sorted(VALID_INPUT_DATA_TYPES))}."
                )

    # ioMap (key must be present; empty list allowed for in-progress rules)
    io_map = spec.get("ioMap")
    if io_map is None:
        errors.append(
            "spec.ioMap key is missing. Provide an array (use [] if mapping is not "
            "defined yet). Each entry is 'destination:=source' using task aliases, "
            "e.g. 'step1.Input.BucketName:=*.Input.BucketName'."
        )
    elif not isinstance(io_map, list):
        errors.append("spec.ioMap must be an array of 'destination:=source' strings.")
    else:
        for mapping in io_map:
            if not isinstance(mapping, str) or ":=" not in mapping:
                errors.append(
                    f"Invalid ioMap entry {mapping!r}. Expected 'destination:=source' "
                    f"where each side is PLACE.DIRECTION.ATTRIBUTE "
                    f"(PLACE is a task alias or '*', DIRECTION is Input/Output)."
                )
                continue
            for side in mapping.split(":=", 1):
                side = side.strip()
                place = side.split(".")[0]
                if place != "*" and valid_aliases and place not in valid_aliases:
                    errors.append(
                        f"ioMap entry {mapping!r} references unknown task alias "
                        f"'{place}'. Valid aliases: {sorted(valid_aliases)} (or '*' for "
                        f"the rule itself)."
                    )

    return {"valid": len(errors) == 0, "errors": errors}


def generate_yaml_preview(rule_structure: dict[str, Any]) -> str:
    """Generate YAML preview of rule structure for user confirmation"""
    try:
        # Create a clean copy without internal flags
        clean_structure = {
            k: v for k, v in rule_structure.items() if not k.startswith("_")}

        # Use ruamel.yaml to generate properly formatted YAML
        stream = StringIO()
        yaml.dump(clean_structure, stream)
        yaml_content = stream.getvalue()

        return yaml_content
    except Exception:
        # Fallback to basic YAML-like formatting
        return basic_yaml_format(rule_structure)


def basic_yaml_format(data: dict[str, Any], indent: int = 0) -> str:
    """Basic YAML formatting as fallback"""
    result = ""
    for key, value in data.items():
        if key.startswith("_"):  # Skip internal flags
            continue

        spaces = "  " * indent
        if isinstance(value, dict):
            result += f"{spaces}{key}:\n"
            result += basic_yaml_format(value, indent + 1)
        elif isinstance(value, list):
            result += f"{spaces}{key}:\n"
            for item in value:
                if isinstance(item, dict):
                    result += f"{spaces}- \n"
                    result += basic_yaml_format(item, indent + 1)
                else:
                    result += f"{spaces}- {item}\n"
        else:
            result += f"{spaces}{key}: {value}\n"
    return result


def fetch_task_api(params: dict[str, Any] = {}, ctx: Optional[Context] = None) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    tasks = wsutils.get(path=wsutils.build_api_url(
        endpoint=constants.URL_FETCH_TASKS), params=params, header=headers)
    return tasks


def create_rule_api(rule_structure: dict[str, Any], ctx: Optional[Context] = None) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    rule_id = f"rule_{abs(hash(str(rule_structure))) % 10000}"
    wsutils.post(path=wsutils.build_api_url(
        endpoint=constants.URL_CREATE_RULE), data=json.dumps(rule_structure), header=headers)
    return {"rule_id": rule_id, "status": "created", "message": "Rule created successfully", "timestamp": datetime.now().isoformat()}

def fetch_rule(rule_name: str, include_read_me: bool = False, ctx: Optional[Context] = None) -> dict[str, Any]:
    params = {
        "name":rule_name
    }
    if include_read_me:
        params={**params,"include_read_me" : "true"}

    headers = wsutils.create_header(ctx)
    try:
        rules_items = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES),
            params=params,
            header=headers
        )
        if is_valid_array(rules_items,"items"):
            return rules_items[0]
        else:
            return {"error": f"unable to find the rule named: {rule_name}"}
    except Exception as e:
        return {"error": f"Failed to fetch the rule by name '{rule_name}': {str(e)}"}


def encode_content(data: Union[dict[str, Any], str]) -> str:
    """Base64 encode a dictionary or string"""
    try:
        if isinstance(data, dict):
            json_str = json.dumps(data)
            return base64.b64encode(json_str.encode("utf-8")).decode("utf-8")
        elif isinstance(data, str):
            return base64.b64encode(data.encode("utf-8")).decode("utf-8")
        return ""
    except Exception:
        return ""

def fetch_rules_api(params: dict[str, Any] = None, ctx: Optional[Context] = None ) -> list[vo.SimplifiedRuleVO]:
    if params is None:
        params = {}

    if not is_valid_key(params,"page_size"):
        params["page_size"] = 50

    headers = wsutils.create_header(ctx)
    cur_page = 1
    has_next = True
    combined_rules = []

    while has_next:
        paginated_params = { **params, "page": cur_page, "tags":constants.MCP_GET_RULES_TAG }

        response = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES),
            params=paginated_params,
            header=headers,
        )

        if rule.is_valid_key(response, "items", array_check=True):
            rules = response["items"]

            for data in rules:
                if data.get("readmeData"):
                    try:
                        data["readmeData"] = base64.b64decode(data["readmeData"])
                    except Exception as e:
                        return f"Failed to decode base64 content: {e}"
                
                meta =data.get('meta',None)
                if meta:
                    combined_rules.append(vo.SimplifiedRuleVO.model_validate({
                        **meta,
                        "catalog": data.get("catalog"),
                        # Existing rule -> hyperlink chosen by the rule's own `catalog` field (global / local).
                        **utils.ui_fields(meta.get("name"), utils.get_rule_ui_url(meta.get("name"), data.get("catalog"))),
                    }))
                
            total_pages = int(response.get("totalPage", 0))
            cur_page += 1
            has_next = cur_page <= total_pages
        else:
            has_next = False

    return combined_rules

def fetch_rules_and_tasks_suggestions(query: str = None, identifierType: str = None, ctx: Optional[Context] = None) -> list[vo.SimplifiedRuleVO]:
    req_data = {
        "query": query,
        "identifierType": identifierType
    }
    headers = wsutils.create_header(ctx)
    suggestions = []
    try:
        rules_items = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES_AND_TASKS_SUGGESTIONS),
            data=json.dumps(req_data),
            header=headers
        )
        if is_valid_array(rules_items,"items"):
            for data in rules_items["items"]:
                suggestions.append(vo.SimplifiedRulesAndTasksSuggestionVO.model_validate(data))
            return suggestions
        else:
            return {"error": f"unable to find the  {identifierType} suggestions for the query: {query}"}
    except Exception as e:
        return {"error": f"Failed to fetch {identifierType} suggestions : {str(e)}"}

def create_support_ticket_api(body: dict[str, Any] = None, ctx: Optional[Context] = None ) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    try:
        ticket_details = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_CREATE_TICKET),
            data=json.dumps(body),
            header=headers
        )
        return {**ticket_details, "status": "created", "message": "Ticket created successfully", "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": f"Failed to create support ticket: {e}"}


def get_file_preview_limit() -> float:
    limit_kb = float(os.getenv("COW_FILE_PREVIEW_LIMIT_KB", "10"))
    return limit_kb
   
def get_json_preview(content: str, file_size_kb: float) -> tuple[str, str]:
    """Extract preview of JSON content. Shows all if < 1KB or only 1 record, first 3 if >= 1KB with multiple records."""
    
    size_limit_kb = get_file_preview_limit()
    try:
        data = json.loads(content)
        
        if isinstance(data, list):
            total = len(data)
            # Show all if file < 1KB OR only 1 record
            if file_size_kb < size_limit_kb or total <= 1:
                preview_json = json.dumps(data, indent=2)
                return preview_json, f"All {total} records shown"
            else:
                # Show first 3 records for large files with multiple records
                preview = data[:3]
                preview_json = json.dumps(preview, indent=2)
                if total > 3:
                    preview_json += "\n... (truncated)"
                return preview_json, f"Showing first 3 of {total} records"
                
        elif isinstance(data, dict):
            # Single object - always show complete for < 1KB, check arrays for >= 1KB
            if file_size_kb < size_limit_kb:
                preview_json = json.dumps(data, indent=2)
                return preview_json, "Complete object shown"
            else:
                # For large files, truncate arrays to 3 items
                preview_data = {}
                for key, value in data.items():
                    if isinstance(value, list) and len(value) > 3:
                        preview_data[key] = value[:3]
                    else:
                        preview_data[key] = value
                
                preview_json = json.dumps(preview_data, indent=2)
                return preview_json, "Object shown (arrays truncated to 3 items)"
        else:
            # Single value - always show complete
            return json.dumps(data, indent=2), "Single value"
            
    except:
        lines = content.split('\n')
        if file_size_kb < size_limit_kb:
            return content, f"All {len(lines)} lines"
        else:
            preview = '\n'.join(lines[:3])
            return preview, f"First 3 of {len(lines)} lines"

def get_csv_preview(content: str, file_size_kb: float) -> tuple[str, str]:
    """Extract preview of CSV content. Shows all if < 1KB or only 1 record, header + first 3 if >= 1KB with multiple records."""
    lines = [line for line in content.split('\n') if line.strip()]
    
    size_limit_kb = get_file_preview_limit()
    
    if not lines:
        return content, "Empty file"
    
    total_data_rows = len(lines) - 1  # Exclude header
    
    # Show all if file < 1KB OR only 1 data record
    if file_size_kb < size_limit_kb or total_data_rows <= 1:
        preview_content = '\n'.join(lines)
        return preview_content, f"Header + all {total_data_rows} records shown"
    else:
        # Show header + first 3 data rows for large files with multiple records
        if total_data_rows > 3:
            # More than 3 data rows - show header + first 3 data rows
            preview_lines = lines[:4]  # Header + 3 data rows
            preview_content = '\n'.join(preview_lines)
            preview_content += "\n... (truncated)"
            return preview_content, f"Header + first 3 of {total_data_rows} records"
        else:
            # 2 or 3 data rows - show all
            preview_content = '\n'.join(lines)
            return preview_content, f"Header + all {total_data_rows} records shown"

def get_parquet_preview(content: str, file_size_kb: float) -> tuple[str, str]:
    """Decode base64 Parquet content. Shows all if < 1KB or only 1 record, first 3 if >= 1KB with multiple records."""
    try:
        decoded_bytes = base64.b64decode(content)
        df = pd.read_parquet(BytesIO(decoded_bytes))
        
        total = len(df)
        size_limit_kb = get_file_preview_limit()
        
        # Show all if file < 1KB OR only 1 record
        if file_size_kb < size_limit_kb or total <= 1:
            preview_json = df.to_json(orient="records", indent=2)
            return preview_json, f"All {total} records shown"
        else:
            # Show first 3 records for large files with multiple records
            if total > 3:
                preview_df = df.head(3)
                preview_json = preview_df.to_json(orient="records", indent=2)
                preview_json += "\n... (truncated)"
                return preview_json, f"First 3 of {total} records shown"
            else:
                preview_json = df.to_json(orient="records", indent=2)
                return preview_json, f"All {total} records shown"
        
    except Exception as e:
        return f"Error processing Parquet: {e}", "Processing failed"
    
def get_assessment_controls(params: dict[str, Any] = None, ctx: Optional[Context] = None ) -> list[vo.AssessmentControlVO]:
    if params is None:
        params = {}

    if not is_valid_key(params,"page_size"):
        params["page_size"] = 100

    headers = wsutils.create_header(ctx)
    cur_page = 1
    has_next = True
    combined_leaf_controls = []


    while has_next:
        paginated_params = { **params, "page": cur_page}

        response = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_PLAN_CONTROLS),
            params=paginated_params,
            header=headers,
        )

        if rule.is_valid_key(response, "items", array_check=True):
            leaf_controls = response["items"]
            if not leaf_controls:
                return combined_leaf_controls 

            for control in leaf_controls:
                combined_leaf_controls.append(vo.AssessmentControlVO.model_validate(control))

            total_pages = int(response.get("TotalPage", 0)) or 1
            cur_page += 1
            has_next = cur_page <= total_pages
        else:
            has_next = False

    return combined_leaf_controls

def get_assessments(params: dict[str, Any] = None, ctx: Optional[Context] = None ) -> list[vo.AssessmentVO]:
    headers = wsutils.create_header(ctx)
    assessment_response = wsutils.get(
        path=wsutils.build_api_url(endpoint=constants.URL_PLANS),
        params=params,
        header=headers,
    )

    if isinstance(assessment_response, str) or (isinstance(assessment_response, dict) and "error" in assessment_response):
        return vo.AssessmentListVO(error="Unable to retrieve assessment details. Please try again later.")                
    assessments = []
    for item in assessment_response.get("items", []):
        if "name" in item and "categoryName" in item:
            assessments.append(vo.AssessmentVO.model_validate(item))
    
    return assessments


def fetch_cc_rule_by_id(rule_id: str, ctx: Optional[Context] = None) -> dict[str, Any]:

    headers = wsutils.create_header(ctx)
    try:
        rule_response = wsutils.get(
            path=wsutils.build_api_url(endpoint=f"{constants.URL_GET_CC_RULE_BY_ID.replace('{id}',rule_id)}"),
            header=headers
        )
        return rule_response or {}
    except Exception as e:
        logger.error(f"fetch_cc_rule_by_id error: {e}")
        return {"error": utils.error_message(f"fetch rule '{rule_id}'", e)}
    
def fetch_cc_rule_by_name(rule_name: str, ctx: Optional[Context] = None) -> dict[str, Any]:
    params={
        "name":rule_name,
        "page_size":10,
        "page":1
    }

    headers = wsutils.create_header(ctx)
    try:
        rule_response = wsutils.get(
            path=wsutils.build_api_url(endpoint=f"{constants.URL_GET_CC_RULE}"),
            params=params,
            header=headers
        )
        if rule.is_valid_key(rule_response, "items", array_check=True):
            leaf_controls = rule_response["items"]
            return leaf_controls
        else:
            return []
    except Exception as e:
        logger.error(f"fetch_cc_rule_by_name error: {e}")
        return {"error": utils.error_message(f"fetch rule '{rule_name}'", e)}
    
def attach_rule_to_control_api(control_id: str, body:dict, ctx: Optional[Context] = None) -> dict[str, Any]:

    headers = wsutils.create_header(ctx)
    try:
        wsutils.post(
            path=wsutils.build_api_url(endpoint=f"{constants.URL_LINK_CC_RULE_TO_CONTROL.replace('{control_id}',control_id)}"),
            data=json.dumps(body),
            header=headers
        )

        logger.debug(f"debug : attached the rule to the control: {control_id}\n")

        return {"success":True ,"status": "attached", "message": "Rule attached to control successfully", "timestamp": datetime.now().isoformat()}
    
    except Exception as e:
        logger.error(f"attach_rule_to_control_api error: {e}")
        return {"error": utils.error_message(f"attach the rule to control {control_id}", e)}

def validate_and_format_content(content: str, file_format: str) -> tuple[str, bool, str]:
    """Validate and format content based on file type. Returns (formatted_content, is_valid, message)."""

    if file_format == 'json':
        try:
            # Fix common JSON issues first
            fixed_content = fix_json_string(content)
            parsed = json.loads(fixed_content)
            # Re-serialize with proper formatting
            formatted_content = json.dumps(
                parsed, indent=2, ensure_ascii=False)
            return formatted_content, True, "JSON validated and formatted"
        except json.JSONDecodeError as e:
            return content, False, f"Invalid JSON: {str(e)}"

    elif file_format in ['yaml', 'yml']:
        if yaml is None:
            return content, True, "YAML validation skipped (PyYAML not available)"
        try:
            parsed = yaml.load(content)
            formatted_content = yaml.dump(
                parsed, default_flow_style=False, allow_unicode=True, indent=2)
            return formatted_content, True, "YAML validated and formatted"
        except Exception as e:
            return content, False, f"Invalid YAML: {str(e)}"

    elif file_format == 'toml':
        if toml is None:
            return content, True, "TOML validation skipped (toml not available)"
        try:
            parsed = toml.loads(content)
            formatted_content = toml.dumps(parsed)
            return formatted_content, True, "TOML validated and formatted"
        except toml.TomlDecodeError as e:
            return content, False, f"Invalid TOML: {str(e)}"

    elif file_format in ['csv', 'tsv']:
        try:
            # Detect delimiter
            sniffer = csv.Sniffer()
            try:
                delimiter = sniffer.sniff(content[:1024]).delimiter
            except:
                delimiter = ',' if file_format == 'csv' else '\t'

            # Parse and reformat
            csv_input = StringIO(content)
            reader = csv.reader(csv_input, delimiter=delimiter)

            csv_output = StringIO()
            writer = csv.writer(csv_output, quoting=csv.QUOTE_MINIMAL)

            row_count = 0
            for row in reader:
                cleaned_row = [cell.strip() if isinstance(
                    cell, str) else cell for cell in row]
                writer.writerow(cleaned_row)
                row_count += 1

            formatted_content = csv_output.getvalue()
            return formatted_content, True, f"CSV validated with {row_count} rows"
        except Exception as e:
            return content, False, f"Invalid CSV: {str(e)}"

    elif file_format == 'xml':
        try:
            import xml.etree.ElementTree as ET
            ET.fromstring(content)
            return content, True, "XML validated"
        except ET.ParseError as e:
            return content, False, f"Invalid XML: {str(e)}"

    else:
        # For other formats, no validation needed
        return content, True, f"Content accepted as {file_format} format"
    

def detect_file_format(file_name: str, content: str) -> str:
    """Detect file format from filename and content."""
    # First try from filename extension
    if '.' in file_name:
        extension = file_name.split('.')[-1].lower()
        if extension in ['json', 'yaml', 'yml', 'toml', 'csv', 'tsv', 'txt', 'xml']:
            return extension

    # Try to detect from content
    content_stripped = content.strip()

    if content_stripped.startswith('{') and content_stripped.endswith('}'):
        return 'json'
    elif content_stripped.startswith('[') and content_stripped.endswith(']'):
        return 'json'
    elif any(line.strip().startswith('[') and line.strip().endswith(']') for line in content_stripped.split('\n')[:5]):
        return 'toml'
    elif ',' in content_stripped and '\n' in content_stripped:
        return 'csv'

    return 'txt'  # Default fallback

def fix_json_string(content: str) -> str:
    """Fix common JSON string issues."""
    
    # Remove literal \n characters (not actual newlines)
    content = content.replace('\\n', '')

    # Remove potential BOM
    if content.startswith('\ufeff'):
        content = content[1:]

    # Fix escaped quotes within string values
    content = re.sub(r'\\\"', '"', content)

    # Fix single quotes to double quotes (only for keys and string values)
    content = re.sub(r"'([^']*)':", r'"\1":', content)  # Fix keys
    content = re.sub(r":\s*'([^']*)'", r': "\1"', content)  # Fix string values

    return content.strip()    

def execute_task_api(body: dict[str, Any] = None, ctx: Optional[Context] = None ) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    try:
        execute_response = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_EXECUTE_TASK),
            data=json.dumps(body),
            header=headers
        )

        task_outputs = execute_response.get("taskOutputs")
        log_file = execute_response.get("LogFile")
        outputs = log_file.get("Outputs") if isinstance(log_file, dict) else None
        log_file_url = outputs.get("LogFile") if isinstance(outputs, dict) else None

        if task_outputs and log_file and outputs and log_file_url:
            payload = {"fileURL": log_file_url}
            log_response = wsutils.post(
                path=wsutils.build_api_url(endpoint=constants.URL_FETCH_FILE),
                data=json.dumps(payload),
                header=headers
            )
            file_content = log_response.get("fileContent", "")
            actual_content = base64.b64decode(file_content).decode('utf-8')
            # Update execute_response to include Errors in the correct nested structure
            execute_response["taskOutputs"] = {"Outputs": {"Errors": json.loads(actual_content)}}

        return {**execute_response, "timestamp": datetime.now().isoformat()}
    except Exception as e:
        return {"error": f"Failed to execute task: {e}"}


def execute_task(body: dict[str, Any] = None, ctx: Optional[Context] = None ) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    try:
        execute_response = wsutils.post(
            path=wsutils.build_api_url(endpoint=constants.URL_EXECUTE_TASK),
            data=json.dumps(body),
            header=headers
        )
        return execute_response
    except CCowExceptionVO as e:
        return {"error": f"Failed to execute task: {e.to_json_response()}"}
    except Exception as e:
        return {"error": f"Failed to execute task: {e}"}

  
def generate_input_overview_presentation_with_validation_checkpoints(input_analysis: Dict) -> str:
    """
    Generate input overview presentation with explicit validation checkpoints for each task.
    
    Args:
        input_analysis: Dictionary containing input analysis data with task groupings
    
    Returns:
        Formatted string presentation with validation checkpoint indicators
    """
    
    presentation = []
    presentation.append("═" * 70)
    presentation.append("INPUT COLLECTION OVERVIEW WITH EXECUTION CHECKPOINTS")
    presentation.append("═" * 70)
    presentation.append("")
    
    presentation.append("🚨 CRITICAL: READ THIS BEFORE PROCEEDING 🚨")
    presentation.append("─" * 70)
    presentation.append("")
    presentation.append("This rule requires EXECUTION CHECKPOINTS between tasks.")
    presentation.append("You MUST execute each task before collecting inputs for the next one.")
    presentation.append("")
    presentation.append("WORKFLOW FOR EACH TASK:")
    presentation.append("  1. Collect ALL inputs for the task")
    presentation.append("  2. ⚠️  EXECUTE the task immediately (MANDATORY)")
    presentation.append("  3. Show execution results to user")
    presentation.append("  4. Only then proceed to next task")
    presentation.append("")
    presentation.append("DO NOT skip step 2. DO NOT collect inputs for multiple tasks")
    presentation.append("without executing them. This will cause rule creation to fail.")
    presentation.append("")
    presentation.append("═" * 70)
    presentation.append("")
    
    # Group inputs by task
    task_groups = input_analysis.get("task_input_groups", {})
    template_inputs = input_analysis.get("template_inputs", [])
    parameter_inputs = input_analysis.get("parameter_inputs", [])
    
    # Organize inputs by task
    task_number = 1
    for task_alias, task_info in task_groups.items():
        task_name = task_info["task_name"]
        task_inputs_list = task_info["inputs"]
        
        presentation.append(f"TASK {task_number}: {task_alias} ({task_name})")
        presentation.append("─" * 80)
        
        # Filter template inputs for this task
        task_template_inputs = [inp for inp in template_inputs if inp["task_alias"] == task_alias]
        if task_template_inputs:
            presentation.append("📁 Template/File Inputs:")
            for inp in task_template_inputs:
                presentation.append(f"   • {inp['input_name']} ({inp['format']} file)")
                presentation.append(f"     ID: {inp['unique_input_id']}")
                presentation.append(f"     Description: {inp['description']}")
                presentation.append(f"     Required: {'Yes' if inp['required'] else 'No'}")
                presentation.append("")
        
        # Filter parameter inputs for this task
        task_parameter_inputs = [inp for inp in parameter_inputs if inp["task_alias"] == task_alias]
        if task_parameter_inputs:
            presentation.append("⚙️  Parameter Inputs:")
            for inp in task_parameter_inputs:
                presentation.append(f"   • {inp['input_name']} ({inp['data_type']})")
                presentation.append(f"     ID: {inp['unique_input_id']}")
                presentation.append(f"     Description: {inp['description']}")
                presentation.append(f"     Required: {'Yes' if inp['required'] else 'No'}")
                if inp.get('has_default'):
                    presentation.append(f"     Default: {inp['default_value']}")
                presentation.append("")
        
        presentation.append("")
        presentation.append(f"⚠️  EXECUTION CHECKPOINT AFTER THIS TASK:")
        presentation.append(f"    After collecting ALL inputs for '{task_alias}':")
        presentation.append(f"    → MUST call execute_task('{task_alias}', inputs, app)")
        presentation.append(f"    → MUST display results to user")
        presentation.append(f"    → Only then proceed to next task")
        presentation.append("")
        
        task_number += 1
    
    # Add summary
    presentation.append("=" * 80)
    presentation.append("SUMMARY")
    presentation.append("=" * 80)
    presentation.append(f"Total inputs needed: {input_analysis['total_count']}")
    presentation.append(f"Template/File inputs: {input_analysis['template_count']}")
    presentation.append(f"Parameter inputs: {input_analysis['parameter_count']}")
    presentation.append(f"Validation checkpoints: {len(task_groups)}")
    presentation.append(f"Estimated time: ~{int(input_analysis['estimated_minutes'])} minutes")
    presentation.append("")
    
    # Add workflow explanation
    presentation.append("WORKFLOW:")
    presentation.append("─" * 80)
    for i, (task_alias, task_info) in enumerate(task_groups.items(), 1):
        presentation.append(f"{i}. Collect all inputs for {task_alias} → Validate → ✓ Pass → Continue")
    presentation.append(f"{len(task_groups) + 1}. Final rule completion and finalization")
    presentation.append("")
    
    presentation.append("⚠️  CRITICAL: Task Execution is MANDATORY after each task's input collection.")
    presentation.append("   No task can proceed without executing.")
    presentation.append("")
    presentation.append("Ready to start task-by-task input collection with task execution?")
    presentation.append("=" * 80)
    
    return "\n".join(presentation)
 
def update_rule_api(rule_structure: dict[str, Any], ctx: Optional[Context] = None) -> dict[str, Any]:
    headers = wsutils.create_header(ctx)
    rule_id = f"rule_{abs(hash(str(rule_structure))) % 10000}"
    wsutils.post(path=wsutils.build_api_url(
        endpoint=constants.URL_UPDATE_RULE), data=json.dumps(rule_structure), header=headers)
    return {"rule_id": rule_id, "status": "udpated", "message": "Rule updated successfully", "timestamp": datetime.now().isoformat()}

def fetch_action_rules_api(params: dict[str, Any] = None, include_read_me: bool = True, ctx: Optional[Context] = None) -> list[vo.SimplifiedRuleVO]:
    if params is None:
        params = {}

    if not is_valid_key(params, "page_size"):
        params["page_size"] = 50

    request_params = {**params, "tags": "action"}
    if include_read_me:
        request_params["include_read_me"] = "true"

    headers = wsutils.create_header(ctx)
    cur_page = 1
    has_next = True
    combined_rules = []

    while has_next:
        paginated_params = {**request_params, "page": cur_page}

        response = wsutils.get(
            path=wsutils.build_api_url(endpoint=constants.URL_FETCH_RULES),
            params=paginated_params,
            header=headers,
        )

        if is_valid_key(response, "items", array_check=True):
            rules = response["items"]

            for data in rules:
                if data.get("readmeData"):
                    try:
                        readme = data["readmeData"]
                        if isinstance(readme, bytes):
                            readme = readme.decode("utf-8")
                        elif isinstance(readme, str):
                            try:
                                readme = base64.b64decode(readme).decode("utf-8")
                            except Exception:
                                pass
                        data["readmeData"] = readme
                    except Exception as e:
                        logger.warning(f"Failed to decode base64 content: {e}")

                meta = data.get('meta', None)
                if not meta:
                    meta = {
                        "name": data.get("name", ""),
                        "purpose": data.get("purpose", ""),
                        "description": data.get("description", "")
                    }
                if data.get("readmeData") and isinstance(meta, dict):
                    meta["readmeData"] = data["readmeData"]
                if meta:
                    combined_rules.append(vo.SimplifiedRuleVO.model_validate({
                        **meta,
                        "catalog": data.get("catalog"),
                        # Existing rule -> hyperlink chosen by the rule's own `catalog` field (global / local).
                        **utils.ui_fields(meta.get("name"), utils.get_rule_ui_url(meta.get("name"), data.get("catalog"))),
                    }))

            total_pages = int(response.get("totalPage", 0))
            cur_page += 1
            has_next = cur_page <= total_pages
        else:
            has_next = False

    return combined_rules


# Input planning, per-key persistence and read-back verification.

def build_control_reset_plan(
    assessment: dict[str, Any],
    control: dict[str, Any],
) -> dict[str, Any]:
    """Plan removal of this control's inputs without changing shared consumers."""
    clean_assessment = deepcopy(assessment)
    displayable = str(control.get('displayable') or control.get('alias') or '')
    if not displayable:
        raise ValueError('Control displayable is missing')
    evidences = control.get('evidences')
    if evidences is None:
        evidences = []
    if not isinstance(evidences, list):
        raise ValueError('Invalid control evidence listing')

    operations = []
    deleted_keys = []
    detached_keys = []
    ambiguous_keys = []
    for key, definition in (assessment.get('inputs') or {}).items():
        mappings = definition.get('controlInputsMapping') or []
        remaining = [
            mapping for mapping in mappings
            if str(mapping.get('cowDisplayable', '')) != displayable
        ]
        if len(remaining) == len(mappings):
            if not mappings and key.endswith(f'_{displayable}'):
                ambiguous_keys.append(key)
            continue
        path = '/inputs/' + key.replace('~', '~0').replace('/', '~1')
        if remaining:
            updated = deepcopy(definition)
            updated['controlInputsMapping'] = remaining
            clean_assessment['inputs'][key] = updated
            operations.append({'op': 'replace', 'path': path, 'value': updated})
            detached_keys.append(key)
        else:
            del clean_assessment['inputs'][key]
            operations.append({'op': 'remove', 'path': path})
            deleted_keys.append(key)

    evidence_ids = []
    for evidence in evidences:
        evidence_id = evidence.get('id')
        if not evidence_id:
            raise ValueError('Cannot reset evidence without an ID')
        uuid.UUID(evidence_id)
        if evidence_id not in evidence_ids:
            evidence_ids.append(evidence_id)
    return {
        'assessment': clean_assessment,
        'input_operations': operations,
        'preview': {
            'delete_input_keys': deleted_keys,
            'detach_shared_input_keys': detached_keys,
            'ambiguous_input_keys': ambiguous_keys,
            'delete_evidence_ids': evidence_ids,
            'clear_dependency_inputs': list(control.get('dependedInputs') or {}),
        },
    }


async def apply_control_reset(
    assessment: dict[str, Any],
    control: dict[str, Any],
    reset: dict[str, Any],
    ctx: Context | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Remove inputs and evidence, then unlink the old rule."""
    assessment_url = f"{constants.URL_PLANS}/{assessment['id']}"
    control_url = f"{constants.URL_PLAN_CONTROLS}/{control['id']}"
    if reset['input_operations']:
        await request_rule_input_api(assessment_url, 'PATCH', reset['input_operations'], ctx)
    saved_assessment = await request_rule_input_api(assessment_url, ctx=ctx)
    if (saved_assessment.get('inputs') or {}) != (reset['assessment'].get('inputs') or {}):
        raise ValueError('Assessment input cleanup could not be verified')

    for evidence_id in reset['preview']['delete_evidence_ids']:
        await request_rule_input_api(f'{control_url}/evidences/{evidence_id}', 'DELETE', ctx=ctx)

    current_control = await request_rule_input_api(control_url, ctx=ctx)
    if current_control.get('evidences'):
        raise ValueError('Control evidence cleanup could not be verified')

    operations = [{'op': 'remove', 'path': '/ruleId'}]
    if control.get('dependedInputs'):
        operations.append({'op': 'replace', 'path': '/dependedInputs', 'value': {}})
    await request_rule_input_api(control_url, 'PATCH', operations, ctx)
    saved_control = await request_rule_input_api(control_url, ctx=ctx)
    if saved_control.get('ruleId') or saved_control.get('dependedInputs') or saved_control.get('evidences'):
        raise ValueError('Control reset could not be verified')
    return saved_assessment, saved_control


async def get_published_rule(rule_id: str, ctx: Context | None) -> dict[str, Any]:
    """Read one published rule and validate its input definitions once."""
    rule_url = constants.URL_GET_CC_RULE_BY_ID.replace('{id}', rule_id)
    published_rule = await request_rule_input_api(rule_url, ctx=ctx)
    if 'items' in published_rule:
        rule_items = published_rule['items']
        if not isinstance(rule_items, list):
            raise ValueError('Published rule items must be a list')
        if not rule_items:
            raise ValueError('Published rule was not found')
        published_rule = rule_items[0]
    if not isinstance(published_rule, dict) or 'ruleInputs' not in published_rule:
        raise ValueError('Published rule input definitions are missing')
    rule_inputs = published_rule['ruleInputs']
    if rule_inputs is not None and not isinstance(rule_inputs, dict):
        raise ValueError('Published rule input definitions must be an object')
    return published_rule


async def build_control_input_plan(
    assessment: dict[str, Any],
    target_control: dict[str, Any],
    rule_inputs: dict[str, Any],
    input_choices: dict[str, dict[str, Any]],
    pending_dependency_inputs: list[str],
    ctx: Context | None,
) -> tuple[dict[str, Any], dict[str, tuple[str, str]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Use defaults for new control inputs and preserve existing values on retries."""
    if set(input_choices) - rule_inputs.keys() or set(pending_dependency_inputs) - rule_inputs.keys():
        raise ValueError('Unknown rule input name')
    assessment_inputs = deepcopy(assessment.get('inputs') or {})
    input_bindings = []
    input_conflicts = []
    file_uploads = {}
    control_displayable = str(target_control.get('displayable') or target_control.get('alias') or '')
    if not control_displayable:
        raise ValueError('Control displayable is missing')

    for rule_input_name, rule_input in rule_inputs.items():
        if not isinstance(rule_input, dict):
            raise ValueError(f'{rule_input_name}: invalid rule input definition')

        def matches_target_input(mapping):
            return (
                str(mapping.get('cowDisplayable', '')) == control_displayable
                and mapping.get('cowControlInputName') == rule_input_name
            )

        mapped_input_keys = [
            key for key, definition in assessment_inputs.items()
            if any(matches_target_input(mapping) for mapping in definition.get('controlInputsMapping') or [])
        ]
        input_choice = input_choices.get(rule_input_name)
        if (
            rule_input_name in (target_control.get('dependedInputs') or {})
            or rule_input_name in pending_dependency_inputs
        ):
            if mapped_input_keys or input_choice is not None:
                input_conflicts.append({
                    'input_name': rule_input_name,
                    'reason': 'competing_control_dependency',
                })
            continue
        if len(mapped_input_keys) > 1:
            input_conflicts.append({
                'input_name': rule_input_name,
                'reason': 'multiple_bindings',
                'keys': mapped_input_keys,
            })
            continue

        assessment_input_key = f'{rule_input_name}_{control_displayable}'
        previous_input = assessment_inputs.get(mapped_input_keys[0]) if mapped_input_keys else None
        if previous_input and mapped_input_keys[0] != rule_input_name:
            mappings = previous_input.get('controlInputsMapping') or []
            if all(matches_target_input(mapping) for mapping in mappings):
                assessment_input_key = mapped_input_keys[0]  # Keep existing independent keys, including __ keys.
        existing_input = assessment_inputs.get(assessment_input_key)
        if existing_input is not None:
            mappings = existing_input.get('controlInputsMapping') or []
            if not mappings or any(not matches_target_input(mapping) for mapping in mappings):
                raise ValueError(f'{rule_input_name}: assessment input key belongs to another binding')

        input_type = str(rule_input.get('type', '')).lower()
        if existing_input and str(existing_input.get('type', '')).lower() != input_type:
            raise ValueError(f'{rule_input_name}: cannot change an existing input type')
        input_value = rule_input.get('defaultvalue')
        if input_type == 'file':
            if not isinstance(input_value, dict) or not input_value.get('FileHash'):
                input_value = rule_input.get('fileMeta')
            if isinstance(input_value, dict) and input_value.get('FileHash'):
                input_value = {
                    'FileHash': input_value['FileHash'],
                    'FileName': input_value.get('FileName'),
                    'FileContent': None,
                }
            else:
                input_value = ''
        default_value = deepcopy(input_value)
        if target_control.get('ruleId') and previous_input is not None:
            input_value = previous_input.get('defaultvalue')

        file_upload = None
        if input_choice is not None:
            if not isinstance(input_choice, dict):
                raise ValueError(f'{rule_input_name}: input override must be an object')
            choice_fields = set(input_choice) & {'value', 'use_rule_default'}
            if len(choice_fields) != 1 or set(input_choice) - {'value', 'use_rule_default', 'file_name'}:
                raise ValueError(f'{rule_input_name}: choose value or use_rule_default')
            if 'use_rule_default' in input_choice:
                if input_choice['use_rule_default'] is not True:
                    raise ValueError(f'{rule_input_name}: use_rule_default must be true')
                input_value = deepcopy(default_value)
            else:
                input_value = input_choice['value']
                if input_type == 'file':
                    file_name = input_choice.get('file_name', '')
                    if not isinstance(input_value, str):
                        raise ValueError(f'{rule_input_name}: file overrides require raw text')
                    if input_value and (not isinstance(file_name, str) or not file_name.strip()):
                        raise ValueError(f'{rule_input_name}: non-empty files require file_name')
                    file_upload = (input_value, file_name)

        empty_value = input_value is None or input_value == ''
        explicit_empty_file = file_upload is not None and input_value == ''
        preserved_empty_file = previous_input is not None and input_choice is None and input_type == 'file'
        if empty_value:
            if rule_input.get('isrequired') and not explicit_empty_file and not preserved_empty_file:
                input_conflicts.append({'input_name': rule_input_name, 'reason': 'value_required_or_invalid', 'type': input_type})
                continue
            if input_type == 'file':
                input_value = ''
        elif file_upload is None:
            try:
                validate_rule_input_value(input_value, input_type, rule_input.get('allowedValues'))
            except ValueError:
                input_conflicts.append({'input_name': rule_input_name, 'reason': 'value_required_or_invalid', 'type': input_type})
                continue

        target_mapping = {
            'cowDisplayable': control_displayable,
            'cowControlInputName': rule_input_name,
        }
        if existing_input:
            target_mapping = deepcopy(existing_input['controlInputsMapping'][0])
        for source_input in assessment_inputs.values():
            if source_input.get('controlInputsMapping'):
                source_input['controlInputsMapping'] = [
                    mapping for mapping in source_input['controlInputsMapping']
                    if not matches_target_input(mapping)
                ]
        input_definition = deepcopy(existing_input if existing_input is not None else rule_input)
        input_definition.pop('name', None)
        input_definition.pop('fileMeta', None)
        input_definition['type'] = input_type
        input_definition['defaultvalue'] = '' if file_upload is not None else input_value
        input_definition['controlInputsMapping'] = [target_mapping]
        assessment_inputs[assessment_input_key] = input_definition
        if file_upload is not None:
            file_uploads[assessment_input_key] = file_upload
        input_bindings.append({
            'input_name': rule_input_name,
            'assessment_input_key': assessment_input_key,
            'control': control_displayable,
        })
    return assessment_inputs, file_uploads, input_bindings, input_conflicts


async def save_assessment_input_changes(
    assessment: dict[str, Any],
    assessment_inputs: dict[str, Any],
    file_uploads: dict[str, tuple[str, str]],
    ctx: Context | None,
    copy_file_keys: set[str] | None = None,
) -> list[str]:
    """Save changed keys individually; initialize file values with an empty input first."""
    assessment_url = f"{constants.URL_PLANS}/{assessment['id']}"
    original_inputs = deepcopy(assessment.get('inputs') or {})
    saved_input_keys = []
    copy_file_keys = copy_file_keys or set()

    for input_key, planned_input in assessment_inputs.items():
        if (
            input_key not in file_uploads
            and input_key not in copy_file_keys
            and planned_input == original_inputs.get(input_key)
        ):
            continue
        current_assessment = await request_rule_input_api(assessment_url, ctx=ctx)
        current_inputs = current_assessment.get('inputs') or {}
        current_input = current_inputs.get(input_key)
        if (
            (input_key in current_inputs) != (input_key in original_inputs)
            or find_assessment_input_differences(original_inputs.get(input_key), current_input)
        ):
            raise ValueError(f'Input {input_key} changed; refresh before retrying')

        input_definition = deepcopy(planned_input)
        if input_key not in original_inputs:
            input_definition = {
                'template': None,
                'isrequired': True,
                'showfieldinui': True,
                'format': '',
                'description': '',
                'allowedValues': None,
                'controlInputsMapping': [],
                **input_definition,
            }
        requested_file = input_definition.get('defaultvalue')
        copy_default_file = (
            str(input_definition.get('type', '')).lower() == 'file'
            and isinstance(requested_file, dict)
            and bool(requested_file.get('FileHash'))
            and input_key not in file_uploads
            and (
                input_key in copy_file_keys
                or requested_file != (current_input or {}).get('defaultvalue')
            )
        )
        if input_key in file_uploads or copy_default_file:
            empty_input = {**input_definition, 'defaultvalue': ''}
            await patch_assessment_input(assessment_url, input_key, empty_input, ctx)
            if copy_default_file:
                file_reference = await copy_rule_input_file(
                    assessment['id'], input_key, requested_file['FileHash'], ctx,
                )
            else:
                file_content, file_name = file_uploads[input_key]
                file_reference = await upload_rule_input_file(
                    assessment['id'], input_key, file_content.encode('utf-8'), file_name, ctx,
                )
            current_assessment = await request_rule_input_api(assessment_url, ctx=ctx)
            current_input = (current_assessment.get('inputs') or {}).get(input_key)
            if (
                find_assessment_input_differences(empty_input, current_input)
                and find_assessment_input_differences(
                    {**empty_input, 'defaultvalue': file_reference}, current_input,
                )
            ):
                raise ValueError(f'Input {input_key} changed during upload; inspect it before retrying')
            if file_reference:
                validate_rule_input_value(file_reference, 'file', input_definition.get('allowedValues'))
            input_definition['defaultvalue'] = file_reference

        await patch_assessment_input(assessment_url, input_key, input_definition, ctx)
        assessment_inputs[input_key] = input_definition
        original_inputs[input_key] = input_definition
        saved_input_keys.append(input_key)

    stored_inputs = (await request_rule_input_api(assessment_url, ctx=ctx)).get('inputs') or {}
    for input_key in saved_input_keys:
        changed_fields = find_assessment_input_differences(original_inputs[input_key], stored_inputs.get(input_key))
        if changed_fields:
            raise ValueError(f'Input {input_key} verification failed: {', '.join(changed_fields)}')
        assessment_inputs[input_key] = deepcopy(stored_inputs[input_key])
    return saved_input_keys


async def patch_assessment_input(
    assessment_url: str,
    input_key: str,
    input_definition: dict[str, Any],
    ctx: Context | None,
) -> None:
    input_path = '/inputs/' + input_key.replace('~', '~0').replace('/', '~1')
    patch_operations = [{'op': 'add', 'path': input_path, 'value': input_definition}]
    await request_rule_input_api(assessment_url, 'PATCH', patch_operations, ctx)


def find_assessment_input_differences(
    expected_input: dict[str, Any] | None,
    stored_input: dict[str, Any] | None,
) -> list[str]:
    """Compare stored input meaning, allowing the backend's empty/default metadata."""
    if expected_input is None and stored_input is None:
        return []
    if not isinstance(stored_input, dict):
        return ['missing_input']
    if not isinstance(expected_input, dict):
        return ['unexpected_input']
    changed_fields = []
    metadata_defaults = {
        'template': None,
        'isrequired': False,
        'showfieldinui': False,
        'format': '',
        'description': '',
        'allowedValues': [],
    }
    for field, default_value in metadata_defaults.items():
        expected_value = expected_input.get(field, default_value)
        stored_value = stored_input.get(field, default_value)
        if field == 'allowedValues':
            expected_value = expected_value or []
            stored_value = stored_value or []
        if expected_value != stored_value:
            changed_fields.append(field)
    input_type = str(expected_input.get('type', '')).lower()
    if input_type != str(stored_input.get('type', '')).lower():
        changed_fields.append('type')

    expected_value = expected_input.get('defaultvalue')
    stored_value = stored_input.get('defaultvalue')
    if input_type == 'file':
        for field in ('FileHash', 'FileName'):
            expected_field_value = expected_value or None
            stored_field_value = stored_value or None
            if isinstance(expected_value, dict):
                expected_field_value = expected_value.get(field)
            if isinstance(stored_value, dict):
                stored_field_value = stored_value.get(field)
            if expected_field_value != stored_field_value:
                changed_fields.append('defaultvalue.' + field)
    elif (
        expected_value != stored_value
        or (input_type not in ('float', 'number') and type(expected_value) is not type(stored_value))
    ):
        changed_fields.append('defaultvalue')

    def input_mapping_routes(input_definition):
        mapping_routes = []
        for mapping in input_definition.get('controlInputsMapping') or []:
            if mapping.get('cowDisplayable'):
                mapping_fields = ('cowDisplayable', 'cowControlInputName')
            else:
                mapping_fields = ('cnControlID', 'cnControlInputName')
            route = tuple(str(mapping.get(field) or '') for field in mapping_fields)
            mapping_routes.append(route)
        return sorted(mapping_routes)
    if input_mapping_routes(expected_input) != input_mapping_routes(stored_input):
        changed_fields.append('controlInputsMapping')
    return changed_fields


def validate_rule_input_value(
    value: Any,
    input_type: str,
    allowed_values: list[Any] | None = None,
) -> None:
    input_type = input_type.lower()
    if input_type in ('string', 'text', 'jq_expression', 'sql_expression'):
        valid_value = isinstance(value, str)
    elif input_type in ('bool', 'boolean'):
        valid_value = type(value) is bool
    elif input_type in ('integer', 'int'):
        valid_value = type(value) is int
    elif input_type in ('float', 'number'):
        valid_value = type(value) is int or (type(value) is float and math.isfinite(value))
    else:
        valid_value = (
            input_type == 'file'
            and isinstance(value, dict)
            and value.get('FileHash')
            and value.get('FileName')
        )
    if not valid_value or (allowed_values and value not in allowed_values):
        raise ValueError(f'Invalid value for input type {input_type}')


async def download_rule_input_bytes(
    file_hash: str,
    ctx: Context | None,
) -> tuple[bytes, str]:
    """Read stored bytes without decoding binary files as text."""
    if not re.fullmatch('[A-Za-z0-9_-]{1,256}', file_hash):
        raise ValueError('Invalid file hash')
    response = await request_rule_input_api(
        f'{constants.URL_FETCH_FILE_BY_HASH}/{file_hash}', ctx=ctx,
    )
    encoded_content = response.get('FileContent')
    if not isinstance(encoded_content, str):
        raise ValueError('Downloaded file content is missing or is not Base64 text')
    file_name = response.get('FileName')
    if not isinstance(file_name, str) or not file_name.strip():
        raise ValueError('Downloaded file name is missing')
    return base64.b64decode(encoded_content, validate=True), file_name


async def copy_rule_input_file(
    assessment_id: str,
    input_key: str,
    file_hash: str,
    ctx: Context | None = None,
) -> dict[str, Any] | str:
    """Copy a stored file into an initialized assessment input and return its reference."""
    file_content, file_name = await download_rule_input_bytes(file_hash, ctx)
    return await upload_rule_input_file(
        assessment_id, input_key, file_content, file_name, ctx,
    )


async def upload_rule_input_file(
    assessment_id: str,
    input_key: str,
    file_content: bytes,
    file_name: str,
    ctx: Context | None,
) -> dict[str, Any] | str:
    """Upload bytes and verify the returned reference. Empty content stays empty."""
    if not file_content:
        return ''
    upload_payload = {
        'planId': assessment_id,
        'inputs': {
            input_key: {
                'value': base64.b64encode(file_content).decode('ascii'),
                'fileName': file_name,
            },
        },
    }
    response = await request_rule_input_api(
        f'{constants.URL_PLANS}/update-input', 'POST', upload_payload, ctx,
    )
    file_reference = ((response.get('inputs') or {}).get(input_key) or {}).get('value')
    if not isinstance(file_reference, dict):
        assessment = await request_rule_input_api(
            f'{constants.URL_PLANS}/{assessment_id}', ctx=ctx,
        )
        file_reference = ((assessment.get('inputs') or {}).get(input_key) or {}).get('defaultvalue')
    validate_rule_input_value(file_reference, 'file')
    uploaded_content, uploaded_name = await download_rule_input_bytes(file_reference['FileHash'], ctx)
    if uploaded_content != file_content or uploaded_name != file_name or file_reference['FileName'] != file_name:
        raise ValueError('Uploaded file failed content verification')
    return file_reference


async def download_rule_input_file(
    file_hash: str,
    ctx: Context | None,
) -> dict[str, str]:
    file_content, file_name = await download_rule_input_bytes(file_hash, ctx)
    return {'file_name': file_name, 'content': file_content.decode('utf-8')}


async def find_rule_evidence(
    assessment_id: str,
    control_id: str,
    evidence_name: str,
    ctx: Context | None,
) -> dict[str, Any] | None:
    """Find the named template on this control using the existing evidence-list API."""
    response = await request_rule_input_api(
        f'{constants.URL_PLANS}/{assessment_id}/fetch-all-evidences', 'POST', ctx=ctx,
    )
    evidence_items = response.get('items')
    if not isinstance(evidence_items, list):
        raise ValueError('Evidence list could not be read')
    matching_evidence = [
        evidence for evidence in evidence_items
        if evidence.get('planControlId') == control_id and evidence.get('name') == evidence_name
    ]
    if len(matching_evidence) > 1:
        raise ValueError('Multiple evidence templates match this control and name')
    if matching_evidence:
        if not matching_evidence[0].get('id'):
            raise ValueError('Evidence template ID is missing')
        return matching_evidence[0]
    return None


async def request_rule_input_api(
    endpoint: str,
    method: str = 'GET',
    payload: Any = None,
    ctx: Context | None = None,
) -> dict[str, Any]:
    request_id = uuid.uuid4().hex[:12]
    method = method.upper()
    request_details = {
        'method': method,
        'url': constants.host + endpoint,
        'params': payload if method in ('GET', 'DELETE') else None,
        'body': payload if method not in ('GET', 'DELETE') else None,
    }
    logger.debug(
        '[rule-input-api:%s] REQUEST %s',
        request_id,
        json.dumps(request_details, ensure_ascii=False, default=str),
    )
    try:
        response = await utils.make_API_call_to_CCow_and_get_response(endpoint, method, payload, ctx=ctx)
        logger.debug(
            '[rule-input-api:%s] RESPONSE %s',
            request_id,
            json.dumps(response, ensure_ascii=False, default=str),
        )
        invalid_response = not isinstance(response, dict) or response.get('success') is False
        if invalid_response or utils.handle_error_response(response, 'rule_inputs'):
            raise ValueError('The platform request failed. Please retry or contact support.')
        return response
    except Exception:
        logger.exception(
            '[rule-input-api:%s] FAILED %s %s',
            request_id,
            method,
            constants.host + endpoint,
        )
        raise ValueError('The platform request failed. Please retry or contact support.') from None


def with_rule_ui_link(rule_response: Any, fallback_name: str = "") -> Any:
    """Adds the standard `uiUrl` / `uiLink` fields to a fetched EXISTING rule (a dict, or a list of dicts).

    The link comes from the rule's own `catalog` field ("globalcatalog" / "localcatalog"); a rule that has no
    catalog field is treated as local. Anything that is not a rule dict is returned unchanged."""
    if isinstance(rule_response, list):
        return [with_rule_ui_link(item, fallback_name) for item in rule_response]
    if not isinstance(rule_response, dict) or rule_response.get("error"):
        return rule_response
    name = rule_response.get("name") or (rule_response.get("meta") or {}).get("name") or fallback_name
    if not name:
        return rule_response
    return {**rule_response, **utils.ui_fields(name, utils.get_rule_ui_url(name, rule_response.get("catalog")))}
