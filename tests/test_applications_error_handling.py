import asyncio
import unittest
from unittest import mock

from tools.applications import applications
from utils import utils

TIMEOUT = "Facing error : Request timed out."
APP_ID = "11111111-1111-1111-1111-111111111111"
OTHER_ID = "22222222-2222-2222-2222-222222222222"


def run(coro):
    return asyncio.run(coro)


def async_returning(value):
    async def call(*args, **kwargs):
        return value
    return call


class UpdateLinkedApplications(unittest.TestCase):
    application = {"id": APP_ID, "credentialName": "Okta", "appType": "OktaConnector::1.0", "referencedCredentialIds": [], "othersTags": {}}

    def save(self, put):
        with mock.patch.object(applications, "fetch_application_credentials", async_returning([self.application])), \
                mock.patch.object(utils, "make_API_call_to_CCow_and_get_response", put):
            return run(applications.update_linked_applications(APP_ID, apply=True, additional_tags={"Team": ["a"]}))

    def test_a_timeout_while_saving_says_it_timed_out(self):
        got = self.save(async_returning(TIMEOUT))
        self.assertEqual(got, {"error": f"Could not update application {APP_ID}: the request to ComplianceCow timed out. Retry after some time."})

    def test_a_rejected_save_returns_the_platform_reason(self):
        got = self.save(async_returning({"error": "Tag key is reserved", "statusCode": 400}))
        self.assertEqual(got, {"error": f"Could not update application {APP_ID}: Tag key is reserved.", "statusCode": 400})

    def test_an_unexpected_exception_while_saving_does_not_crash(self):
        got = self.save(mock.AsyncMock(side_effect=RuntimeError("secret detail")))
        self.assertIn(f"Could not update application {APP_ID}: an unexpected error occurred", got["error"])
        self.assertIn("Use list_applications() to check whether the change was saved", got["error"])
        self.assertNotIn("secret detail", got["error"])

    def test_an_unexpected_exception_while_preparing_does_not_crash(self):
        with mock.patch.object(applications, "fetch_application_credentials", async_returning([{"id": APP_ID, "othersTags": "not a dict"}])):
            got = run(applications.update_linked_applications(APP_ID, additional_tags={"Team": ["a"]}))
        self.assertIn(f"Could not prepare the update of application {APP_ID}", got["error"])


class ResolveRuleApplications(unittest.TestCase):
    def test_an_unexpected_error_is_returned_not_raised(self):
        with mock.patch.object(applications.assistant_utils, "rule_application_requirements", side_effect=KeyError("appTags")):
            got = run(applications.resolve_rule_applications(planned_tasks=[{"name": "t1"}]))
        self.assertEqual(got, {"error": "Could not resolve the rule's applications: an unexpected error occurred. Retry, and if it keeps failing check the server logs."})


class DescribeApplicationTypes(unittest.TestCase):
    def test_no_names_is_a_readable_error(self):
        self.assertEqual(run(applications.describe_application_types(None)),
                         {"error": "names is required: give at least one non-empty application type name."})


class CreateApplication(unittest.TestCase):
    base = {"application_name": "OktaConnector", "application_version": "1.0", "credential_type": "OAuth",
            "credential_version": "1.0", "credential_name": "Okta prod"}

    def create(self, **changes):
        configs = {"items": [{"meta": {"name": "OktaConnector", "version": "1.0", "labels": {"appType": ["okta"]}}, "status": {"attributes": []}}]}
        sent = []

        async def post(payload, uri, ctx=None):
            sent.append(payload)
            return [{"id": APP_ID, "credentialName": "Okta prod", "appType": "OktaConnector::1.0", "credentialType": "OAuth", "appURL": "https://x"}]

        with mock.patch.object(utils, "make_GET_API_call_to_CCow", async_returning(configs)), \
                mock.patch.object(utils, "make_API_call_to_CCow_v2", post):
            return run(applications.create_application(**{**self.base, **changes})), sent

    def test_a_blank_required_input_is_rejected_before_any_call(self):
        # application_version and credential_version are optional (not validated), so only the truly required inputs are checked.
        for field in ("application_name", "credential_type", "credential_name"):
            with self.subTest(field=field):
                got, sent = self.create(**{field: "  "})
                self.assertEqual((got, sent), ({"error": f"{field} is required and cannot be empty."}, []))

    def test_additional_tags_must_be_text_lists(self):
        got, sent = self.create(additional_tags={"Team": 5})
        self.assertEqual((got, sent), ({"error": "additional_tags['Team'] must be a list of text values."}, []))
        got, sent = self.create(additional_tags=["Team"])
        self.assertEqual((got, sent), ({"error": "additional_tags must map each tag key to a list of values."}, []))

    def test_a_single_text_tag_value_is_accepted_as_a_list(self):
        got, sent = self.create(additional_tags={"Team": "platform"})
        self.assertEqual(got["applicationId"], APP_ID)
        self.assertEqual(sent[0]["credentials"][0]["othersTags"]["Team"], ["platform"])


class CreateApplicationScope(unittest.TestCase):
    def create(self, scope_name, credential_ref):
        post = mock.AsyncMock(return_value={"id": "scope-1"})
        with mock.patch.object(utils, "make_API_call_to_CCow_v2", post):
            return run(applications.create_application_scope(scope_name, "desc", credential_ref)), post

    def test_invalid_inputs_are_rejected_before_any_call(self):
        cases = [
            ("", [APP_ID], "scope_name is required and cannot be empty."),
            ("Scope", ["not-an-id"], "credential_ref must contain application IDs from list_applications()."),
            ("Scope", [], "credential_ref needs at least one application ID."),
            ("Scope", None, "credential_ref needs at least one application ID."),
        ]
        for scope_name, credential_ref, message in cases:
            with self.subTest(scope_name=scope_name, credential_ref=credential_ref):
                got, post = self.create(scope_name, credential_ref)
                self.assertEqual(got, {"error": message})
                post.assert_not_called()

    def test_valid_ids_are_sent_once_each(self):
        got, post = self.create("Scope", [APP_ID, APP_ID.upper(), OTHER_ID])
        self.assertEqual(got, {"id": "scope-1"})
        self.assertEqual(post.call_args.args[0]["credentialRef"], [APP_ID, OTHER_ID])


class NonDictResponses(unittest.TestCase):
    def test_a_list_response_is_an_unexpected_response_not_a_crash(self):
        calls = [
            (applications.list_application_types, {}, "Could not retrieve application types: ComplianceCow returned an unexpected response."),
            (applications.fetch_credential_config, {"name": "OAuth", "version": "1.0"},
             "Could not retrieve credential configuration 'OAuth' version 1.0: ComplianceCow returned an unexpected response."),
            (applications.list_application_scopes, {}, "Could not retrieve application scopes: ComplianceCow returned an unexpected response."),
        ]
        for tool, kwargs, message in calls:
            with self.subTest(tool=tool.__name__), mock.patch.object(utils, "make_GET_API_call_to_CCow", async_returning([1, 2])):
                self.assertEqual(run(tool(**kwargs)), {"error": message})


class ListApplications(unittest.TestCase):
    def test_an_invalid_id_is_rejected_before_any_call(self):
        get = mock.AsyncMock()
        with mock.patch.object(utils, "make_GET_API_call_to_CCow", get):
            got = run(applications.list_applications(id="abc"))
        self.assertEqual(got, {"error": "id must be an application ID from list_applications()."})
        get.assert_not_called()

    def test_a_valid_id_is_looked_up(self):
        get = mock.AsyncMock(return_value={"items": [{"id": APP_ID, "credentialName": "Okta"}]})
        with mock.patch.object(utils, "make_GET_API_call_to_CCow", get):
            got = run(applications.list_applications(id=APP_ID.upper()))
        self.assertEqual(get.call_args.kwargs["query_params"], {"id": APP_ID})
        self.assertEqual(got["applications"][0]["applicationId"], APP_ID)


class FakeResponse:
    def __init__(self, status_code, body=None, text=None):
        self.status_code = status_code
        self.body = body
        self.text = text if text is not None else ""

    def json(self):
        if self.body is None:
            raise ValueError("not JSON")
        return self.body


class FakeClient:
    response = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def get(self, *args, **kwargs):
        return self.response

    async def post(self, *args, **kwargs):
        return self.response


class ApiErrorBodies(unittest.TestCase):
    def call(self, helper, response):
        FakeClient.response = response
        with mock.patch.object(utils.httpx, "AsyncClient", FakeClient), mock.patch.object(utils, "get_cc_headers", return_value={}):
            if helper is utils.make_GET_API_call_to_CCow:
                return run(helper("/x"))
            return run(helper({}, "/x"))

    def test_a_non_json_error_body_reports_the_status_not_an_unreachable_server(self):
        for helper in (utils.make_API_call_to_CCow_v2, utils.make_API_call_to_CCow, utils.make_GET_API_call_to_CCow):
            with self.subTest(helper=helper.__name__):
                output = self.call(helper, FakeResponse(503, text="<html>Service Unavailable</html>"))
                self.assertIsInstance(output, dict)
                self.assertEqual(output["statusCode"], 503)
                self.assertEqual(utils.error_message("list assets", output), "Could not list assets: ComplianceCow returned status 503.")

    def test_a_list_error_body_does_not_crash(self):
        output = self.call(utils.make_API_call_to_CCow_v2, FakeResponse(400, body=["bad"]))
        self.assertEqual(output, {"statusCode": 400, "error": "Unexpected response status: 400"})

    def test_the_server_description_reaches_the_message(self):
        body = {"Message": "INVALID_INPUT", "Description": "name must be alphanumeric"}
        for helper in (utils.make_API_call_to_CCow_v2, utils.make_API_call_to_CCow, utils.make_GET_API_call_to_CCow):
            with self.subTest(helper=helper.__name__):
                output = self.call(helper, FakeResponse(400, body=body))
                self.assertEqual(utils.error_message("create asset 'A'", output), "Could not create asset 'A': name must be alphanumeric.")

    def test_no_recent_ccf_run_is_still_reported_as_no_data(self):
        output = self.call(utils.make_API_call_to_CCow, FakeResponse(404, body={"Description": "No recent run for ccf plans found"}))
        self.assertEqual(output, {"error": "NO_DATA_FOUND"})


if __name__ == "__main__":
    unittest.main()
