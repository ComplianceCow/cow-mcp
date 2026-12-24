import asyncio
import unittest
from unittest import mock

import constants.error_constants as error_constants
from mcptypes import exception
from mcptypes.error_type import ErrorVO
from mcptypes.rule_type import AssessmentListVO
from tools.rules import action_rules, rules
from utils import rule, utils

CONNECTION_ERROR = exception.CCowExceptionVO(
    status_code=500,
    error_vo=exception.ErrorVO(
        message="CONNECTION_ERROR",
        description="Failed to connect to the 'cowapiservice'. Please check your network connection.",
    ),
)


def run(coro):
    return asyncio.run(coro)


def async_returning(value):
    async def call(*args, **kwargs):
        return value
    return call


class FakeResponse:
    def __init__(self, status_code, body=None):
        self.status_code = status_code
        self.body = body
        self.content = b"{}" if body is not None else b""

    def json(self):
        return self.body


class ErrorMessage(unittest.TestCase):
    def test_names_the_action_and_a_plain_reason(self):
        cases = [
            ("Facing error : Request timed out.", "the request to ComplianceCow timed out"),
            ("Facing error  :  [Errno 61] Connection refused", "ComplianceCow could not be reached"),
            (error_constants.ERROR_BAD_GATEWAY, "temporarily unavailable"),
            ({"error": "Unexpected response status: 404", "statusCode": 404}, "the requested resource was not found"),
            ({"error": "HTTP 403", "statusCode": 403}, "access was denied"),
            ({"Message": "INVALID_INPUT", "Description": "name must be alphanumeric"}, "name must be alphanumeric"),
            (ErrorVO(error="Unexpected response status: 500"), "ComplianceCow returned status 500"),
            (CONNECTION_ERROR, "Failed to connect to the 'cowapiservice'"),
            (KeyError("id"), "an unexpected error occurred"),
            ([1, 2], "ComplianceCow returned an unexpected response"),
        ]
        for cause, reason in cases:
            with self.subTest(cause=cause):
                message = utils.error_message("list assets", cause)
                self.assertTrue(message.startswith("Could not list assets: "), message)
                self.assertIn(reason, message)

    def test_never_shows_python_internals(self):
        message = utils.error_message("fetch rule 'R'", KeyError("'NoneType' object is not subscriptable"))
        self.assertNotIn("NoneType", message)
        self.assertNotIn("Status code", utils.error_message("fetch rule 'R'", CONNECTION_ERROR))


class AttachRuleToControl(unittest.TestCase):
    attached = {"success": True, "status": "attached"}

    def attach(self, template_response):
        with mock.patch.object(rules.rule, "attach_rule_to_control_api", return_value=self.attached), \
                mock.patch.object(rules.assistant_utils, "create_evidence_template_api", async_returning(template_response)):
            return run(rules.attach_rule_to_control("r1", "A", "c1", True, "Evidence", ctx=None))

    def test_a_failed_evidence_template_stops_with_an_error_that_keeps_the_attachment(self):
        got = self.attach({"error": "Template name already exists", "statusCode": 409})
        self.assertFalse(got["success"])
        self.assertEqual(got["attachment_status"], "attached")
        self.assertFalse(got["evidence_template_created"])
        self.assertIn("was attached to control 'c1'", got["error"])
        self.assertIn("Template name already exists", got["error"])

    def test_a_created_evidence_template_is_reported(self):
        got = self.attach({"id": "t1"})
        self.assertTrue(got["success"])
        self.assertTrue(got["evidence_template_created"])

    def test_a_failed_attachment_returns_the_readable_reason(self):
        failed = {"error": utils.error_message("attach the rule to control c1", CONNECTION_ERROR)}
        with mock.patch.object(rules.rule, "attach_rule_to_control_api", return_value=failed):
            got = run(rules.attach_rule_to_control("r1", "A", "c1", False, ctx=None))
        self.assertFalse(got["success"])
        self.assertEqual(got["error"], failed["error"])


class FetchPublishedRule(unittest.TestCase):
    def test_the_helper_turns_a_connection_failure_into_a_readable_error(self):
        with mock.patch.object(rule.wsutils, "create_header", return_value={}), \
                mock.patch.object(rule.wsutils, "get", side_effect=CONNECTION_ERROR):
            got = rule.fetch_cc_rule_by_id("r1")
        self.assertEqual(got["error"], "Could not fetch rule 'r1': Failed to connect to the 'cowapiservice'. Please check your network connection.")

    def test_a_lookup_error_is_returned_as_an_error_not_as_the_rule(self):
        failed = {"error": "Could not fetch rule 'r1': access was denied."}
        with mock.patch.object(rules.rule, "fetch_cc_rule_by_id", return_value=failed):
            got = rules.fetch_cc_rule_by_id("r1")
        self.assertEqual(got, {"success": False, "rule_id": "r1", "error": failed["error"]})
        with mock.patch.object(rules.rule, "fetch_cc_rule_by_name", return_value=failed):
            got = rules.fetch_cc_rule_by_name("R")
        self.assertEqual(got, {"success": False, "rule_name": "R", "error": failed["error"]})

    def test_an_empty_response_is_not_found(self):
        for empty in ({}, None):
            with mock.patch.object(rules.rule, "fetch_cc_rule_by_id", return_value=empty):
                got = rules.fetch_cc_rule_by_id("r1")
            self.assertFalse(got["success"])
            self.assertIn("was not found", got["error"])

    def test_a_found_rule_is_returned(self):
        found = {"id": "r1", "name": "R"}
        with mock.patch.object(rules.rule, "fetch_cc_rule_by_id", return_value=found):
            got = rules.fetch_cc_rule_by_id("r1")
        # An existing rule is returned unchanged plus the standard uiUrl / uiLink (catalog-based rule link).
        self.assertEqual({k: v for k, v in got.items() if k not in ("uiUrl", "uiLink")}, found)
        self.assertIn("/ui/create-pc-rule?name=R&catalog=", got["uiUrl"])
        self.assertEqual(got["uiLink"], f'[R]({got["uiUrl"]})')


class VerifyControlInAssessment(unittest.TestCase):
    def test_the_lookup_uses_the_request_context_and_reports_a_failure(self):
        seen = {}

        def get_assessments(params, ctx=None):
            seen["ctx"] = ctx
            return AssessmentListVO(error="Unable to retrieve assessment details. Please try again later.")

        ctx = object()
        with mock.patch.object(rules.rule, "get_assessments", get_assessments):
            got = rules.verify_control_in_assessment("A", "1.1", ctx=ctx)
        self.assertIs(seen["ctx"], ctx)
        self.assertFalse(got["success"])
        self.assertEqual(got["error"], "Could not fetch assessment 'A': Unable to retrieve assessment details. Please try again later.")


class ControlNotes(unittest.TestCase):
    def call(self, tool, response):
        with mock.patch.object(utils, "make_API_call_to_CCow_and_get_response", async_returning(response)):
            if tool == "create":
                return run(rules.create_control_note("c1", "a1", "note", "topic", confirm=True))
            return run(rules.update_control_note("c1", "n1", "a1", "note", "topic", confirm=True))

    def test_a_timeout_or_bad_gateway_is_reported_instead_of_crashing(self):
        for tool in ("create", "update"):
            with self.subTest(tool=tool):
                got = self.call(tool, "Facing error : Request timed out.")
                self.assertFalse(got["success"])
                self.assertEqual(got["error"], f"Could not {tool} the note on control c1: the request to ComplianceCow timed out. Retry after some time.")
                got = self.call(tool, error_constants.ERROR_BAD_GATEWAY)
                self.assertIn("temporarily unavailable", got["error"])

    def test_a_rejected_request_returns_the_server_reason(self):
        got = self.call("create", FakeResponse(400, {"Message": "BAD_REQUEST", "Description": "topic is too long"}))
        self.assertEqual(got["error"], "Could not create the note on control c1: topic is too long.")
        got = self.call("update", FakeResponse(403))
        self.assertIn("access was denied", got["error"])


class CreateAssetAndCheck(unittest.TestCase):
    def create(self, *responses):
        pending = list(responses)

        async def api(*args, **kwargs):
            return pending.pop(0)

        with mock.patch.object(utils, "make_API_call_to_CCow_and_get_response", api):
            return run(rules.create_asset_and_check("Asset", "Control", "Check1", "A check"))

    def test_a_failed_read_back_reports_the_created_asset_instead_of_empty_ids(self):
        got = self.create({"id": "asset-1"}, "Facing error : Request timed out.")
        self.assertFalse(got["success"])
        self.assertEqual(got["assetId"], "asset-1")
        self.assertIn("was created with ID 'asset-1'", got["error"])
        self.assertIn("do not create the asset again", got["error"])

    def test_a_missing_asset_id_is_an_error(self):
        got = self.create({})
        self.assertFalse(got["success"])
        self.assertIn("returned no asset ID", got["error"])

    def test_the_created_ids_are_returned(self):
        details = {"planControls": [{"id": "p1", "planControls": [{"id": "c1", "evidences": [{"id": "e1"}]}]}]}
        got = self.create({"id": "asset-1"}, details)
        self.assertTrue(got["success"])
        self.assertEqual((got["response"]["assetId"], got["response"]["controlId"], got["response"]["checkId"]), ("asset-1", "c1", "e1"))


class AssessmentRunDetails(unittest.TestCase):
    def test_a_failed_run_lookup_is_an_error(self):
        with mock.patch.object(utils, "make_GET_API_call_to_CCow", async_returning({"error": "Unexpected response status: 404", "statusCode": 404})):
            got = run(action_rules.get_assessment_run_details("run-1", "a1"))
        self.assertEqual(got, {"success": False, "error": "Could not fetch assessment run run-1: the requested resource was not found."})


class ActionTools(unittest.TestCase):
    def test_invalid_yaml_content_is_an_error(self):
        content = {"FileContent": "OiBbdW5jbG9zZWQ="}  # ": [unclosed"
        with mock.patch.object(utils, "make_API_call_to_CCow_and_get_response", async_returning(content)):
            got = run(action_rules.fetch_action_content_by_hash("hash-1"))
        self.assertFalse(got.success)
        self.assertEqual(got.error, "Could not read the action content for file hash hash-1: the file is not valid YAML.")

    def test_a_failed_listing_has_a_readable_error(self):
        with mock.patch.object(utils, "make_API_call_to_CCow_and_get_response", async_returning({"error": "Unexpected response status: 500", "statusCode": 500})):
            got = run(action_rules.list_action_specs())
        self.assertEqual(got.error, "Could not list action specs: ComplianceCow returned status 500.")


if __name__ == "__main__":
    unittest.main()
