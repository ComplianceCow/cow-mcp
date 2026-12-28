import asyncio
import inspect
import re
import unittest
from pathlib import Path
from unittest import mock

import constants.error_constants as error_constants
from mcptypes.error_type import ErrorResponseVO, ErrorVO
from tools.assessments.config import config
from tools.assessments.run import run as assessment_run
from tools.assessmentv2 import assessmentv2
from tools.assets import assets
from tools.assistant import assistant, assistant_v2
from tools.audit import audit
from tools.dashboard import dashboard
from tools.forms import forms
from tools.graphdbv1 import graphdb
from tools.metrics import metrics
from tools.playbook import playbook, rules_index
from tools.report import report
from tools.workflow import workflow
from utils import rule, utils, wsutils

TOOLS_DIR = Path(__file__).resolve().parent.parent / "tools"
TIMEOUT = "Facing error : Request timed out."
SECRET = "secret-internal-detail"
API_HELPERS = ("make_API_call_to_CCow_and_get_response", "make_API_call_to_CCow", "make_API_call_to_CCow_v2",
               "make_GET_API_call_to_CCow", "make_GET_API_call_to_CCow_With_Payload")

# One or more tools from every module, called with arguments that get past their input checks to the first API call.
TOOL_CALLS = [
    (workflow.list_workflow_event_categories, {}),
    (workflow.list_workflows, {}),
    (workflow.get_workflow_by_name, {"name": "W"}),
    (workflow.modify_workflow, {"workflow_yaml": "a: 1", "workflow_id": "w1"}),
    (workflow.trigger_workflow, {"workflowConfigId": "w1", "event": "Start", "confirm": True}),
    (forms.list_form_categories, {}),
    (forms.list_forms_assigned_to_me, {}),
    (metrics.list_assets, {}),
    (metrics.create_metrics_note, {"metricsId": "m1", "assessmentMetricsId": "a1", "notes": "n", "topic": "t", "confirm": True}),
    (assistant.create_control_config_note, {"controlConfigId": "c1", "assessmentId": "a1", "notes": "n", "topic": "t", "confirm": True}),
    (assistant.list_assessments, {}),
    (assistant_v2.assit_create_control_config_note, {"controlConfigId": "c1", "assessmentId": "a1", "notes": "n", "topic": "t", "confirm": True}),
    (assistant_v2.assit_list_assessments, {}),
    (audit.audit_list_all_assessment_categories, {}),
    (audit.audit_create_control_config_note, {"controlConfigId": "c1", "assessmentId": "a1", "notes": "n", "topic": "t", "confirm": True}),
    (assets.list_all_assets, {}),
    (assets.fetch_assets_summary, {"id": "a1"}),
    (dashboard.get_dashboard_review_periods, {}),
    (report.fetch_custom_report_categories, {}),
    (assessment_run.fetch_recent_assessment_runs, {"id": "a1"}),
    (config.list_all_assessment_categories, {}),
    (assessmentv2.get_default_ccf_assessment, {}),
    (graphdb.execute_cypher_query, {"query": "MATCH (n) RETURN n"}),
    (playbook.playbook_bulk_create_usecase_sessions, {"usecases": []}),
]


RAW_RESPONSE_TOOLS = ("modify_workflow", "create_metrics_note", "create_control_config_note", "assit_create_control_config_note",
                      "audit_create_control_config_note")


class FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self.body = body
        self.content = b"{}" if body is not None else b""
        self.text = "" if body is None else str(body)

    def json(self):
        if self.body is None:
            raise ValueError("no body")
        return self.body


def call(tool, kwargs):
    result = tool(**kwargs)
    return asyncio.run(result) if inspect.isawaitable(result) else result


def patched_api(**behaviour):
    """Patch every ComplianceCow API helper (async and sync) with the same behaviour: return_value=... or side_effect=..."""
    async_mock = mock.AsyncMock(**behaviour)
    sync_mock = mock.Mock(**behaviour)
    patches = [mock.patch.object(utils, name, async_mock) for name in API_HELPERS]
    patches += [mock.patch.object(wsutils, name, sync_mock) for name in ("get", "post", "put", "patch", "delete")]
    return patches


def run_with(patches, tool, kwargs):
    for p in patches:
        p.start()
    try:
        return str(call(tool, kwargs))
    finally:
        for p in reversed(patches):
            p.stop()


class SharedErrorHelpers(unittest.TestCase):
    def test_handle_error_response_gives_a_readable_sentence(self):
        cases = [
            (None, "ComplianceCow returned an empty response."),
            (TIMEOUT, "The request to ComplianceCow timed out. Retry after some time."),
            (error_constants.ERROR_BAD_GATEWAY, "ComplianceCow is temporarily unavailable. Retry after some time."),
            ({"error": "Unexpected response status: 404", "statusCode": 404}, "The requested resource was not found."),
            ({"Message": "UNAUTHORIZED", "Description": "Please check the Authorization header."}, "Please check the Authorization header."),
            ({"success": False, "error": {"Message": "INVALID", "Description": "name is too long"}}, "Name is too long."),
        ]
        for resp, message in cases:
            with self.subTest(resp=resp):
                self.assertEqual(utils.handle_error_response(resp, "t"), {"success": False, "error": message})

    def test_handle_error_response_lets_a_good_response_through(self):
        self.assertIsNone(utils.handle_error_response({"items": []}, "t"))

    def test_build_structured_error_keeps_the_platform_message_and_makes_the_rest_readable(self):
        structured = utils.build_structured_error({"Message": "UNAUTHORIZED", "Description": "Please check the Authorization header."}, "t")
        self.assertEqual(structured, ErrorResponseVO(Message="UNAUTHORIZED", Description="Please check the Authorization header."))
        self.assertEqual(utils.build_structured_error(TIMEOUT, "t"), ErrorVO(error="The request to ComplianceCow timed out. Retry after some time."))
        self.assertIsNone(utils.build_structured_error({"items": []}, "t"))


class ToolErrors(unittest.TestCase):
    def check(self, text, expected):
        self.assertNotIn("Facing", text)
        self.assertNotIn(SECRET, text)
        self.assertNotIn("Traceback", text)
        self.assertIn(expected.lower(), text.lower())

    def test_a_timeout_is_reported_readably_by_every_tool(self):
        for tool, kwargs in TOOL_CALLS:
            with self.subTest(tool=f"{tool.__module__}.{tool.__name__}"):
                self.check(run_with(patched_api(return_value=TIMEOUT), tool, kwargs), "timed out")

    def test_a_server_error_is_reported_readably_by_every_tool(self):
        failure = {"error": "Unexpected response status: 403", "statusCode": 403}
        for tool, kwargs in TOOL_CALLS:
            if tool.__name__ in RAW_RESPONSE_TOOLS:
                failure_for_tool = FakeResponse(403)
            else:
                failure_for_tool = failure
            with self.subTest(tool=f"{tool.__module__}.{tool.__name__}"):
                self.check(run_with(patched_api(return_value=failure_for_tool), tool, kwargs), "access was denied")

    def test_an_unexpected_exception_never_leaks_its_details(self):
        for tool, kwargs in TOOL_CALLS:
            with self.subTest(tool=f"{tool.__module__}.{tool.__name__}"):
                text = run_with(patched_api(side_effect=RuntimeError(SECRET)), tool, kwargs)
                self.check(text, "Could not")


class RawResponseCalls(unittest.TestCase):
    """Tools that ask for the raw HTTP response get a string back on a timeout or bad gateway, and must not crash reading .status_code."""

    def raw_tools(self):
        found = [(tool, kwargs) for tool, kwargs in TOOL_CALLS if tool.__name__ in RAW_RESPONSE_TOOLS]
        self.assertEqual(len(found), len(RAW_RESPONSE_TOOLS))
        return found

    def test_a_bad_gateway_is_reported_instead_of_crashing(self):
        for tool, kwargs in self.raw_tools():
            with self.subTest(tool=tool.__name__):
                text = run_with(patched_api(return_value=error_constants.ERROR_BAD_GATEWAY), tool, kwargs)
                self.assertIn("temporarily unavailable", text)
                self.assertNotIn("unexpected error", text)

    def test_a_rejected_request_shows_the_platform_reason(self):
        rejected = FakeResponse(400, {"Message": "INVALID_INPUT", "Description": "topic is too long"})
        for tool, kwargs in self.raw_tools():
            with self.subTest(tool=tool.__name__):
                self.assertIn("topic is too long", run_with(patched_api(return_value=rejected), tool, kwargs))


class WorkflowTrigger(unittest.TestCase):
    def test_a_workflow_without_a_binding_says_so(self):
        text = run_with(patched_api(return_value={"items": []}), workflow.trigger_workflow, {"workflowConfigId": "w1", "event": "Start", "confirm": True})
        self.assertEqual(text, "Could not trigger workflow w1: it has no binding. Check that the workflow is deployed.")


class RulesIndex(unittest.TestCase):
    def test_a_catalog_failure_is_readable(self):
        with mock.patch.object(rule, "fetch_rules_api", side_effect=RuntimeError(SECRET)):
            got = rules_index.list_rules_compact()
        self.assertEqual(got, {"error": "Could not read the rule catalog: an unexpected error occurred. Retry, and if it keeps failing check the server logs."})


class NoImproperMessagesInTheSource(unittest.TestCase):
    """Guards against the old patterns coming back."""

    def sources(self):
        return [p for p in TOOLS_DIR.rglob("*.py") if "__pycache__" not in p.parts]

    def test_no_tool_returns_the_generic_internal_error(self):
        offenders = [str(p.relative_to(TOOLS_DIR)) for p in self.sources() if "Facing internal error" in p.read_text()]
        self.assertEqual(offenders, [])

    def test_no_tool_puts_raw_exception_text_in_an_error(self):
        pattern = re.compile(r"""(["']error["']\s*:\s*|error=)(f["'][^"']*\{(?:str\()?e\)?\}|str\(e\))""")
        offenders = [f"{p.relative_to(TOOLS_DIR)}:{n}" for p in self.sources()
                     for n, line in enumerate(p.read_text().splitlines(), 1) if pattern.search(line)]
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
