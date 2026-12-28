import unittest
from unittest import mock

from utils import rule, utils


class UiLinks(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.object(utils, "host", "https://tenant.example.com/api")
        patch.start()
        self.addCleanup(patch.stop)

    def test_base_host_drops_the_api_suffix_only(self):
        # the old host.rstrip("/api") also ate the letters a, p, i of a host such as "https://acme.pipeline.api"
        with mock.patch.object(utils, "host", "https://api.pipeai.com/api"):
            self.assertEqual(utils.get_ui_base_host(), "https://api.pipeai.com")

    def test_no_host_gives_no_link_instead_of_a_relative_path(self):
        with mock.patch.object(utils, "host", ""):
            self.assertEqual(utils.get_ui_url("ui/x"), "")
            self.assertEqual(utils.ui_fields("X", utils.get_ui_url("ui/x")), {"uiUrl": "", "uiLink": ""})

    def test_markdown_link_escapes_brackets_in_the_label(self):
        self.assertEqual(utils.markdown_link("A [b]", "http://u"), "[A \\[b\\]](http://u)")

    def test_existing_rule_link_follows_its_catalog_field(self):
        self.assertIn("catalog=globalcatalog", utils.get_rule_ui_url("R", "globalcatalog"))
        self.assertIn("catalog=localcatalog", utils.get_rule_ui_url("R", "localcatalog"))

    def test_a_new_or_unknown_catalog_is_local_and_the_name_is_encoded(self):
        url = utils.get_rule_ui_url("My Rule&x")
        self.assertIn("name=My%20Rule%26x", url)
        self.assertIn("catalog=localcatalog", url)

    def test_fetched_rule_dict_gets_the_standard_keys(self):
        got = rule.with_rule_ui_link({"name": "R", "catalog": "globalcatalog"})
        self.assertEqual(set(got) & {"uiUrl", "uiLink"}, {"uiUrl", "uiLink"})
        self.assertIn("catalog=globalcatalog", got["uiUrl"])

    def test_an_error_response_is_left_alone(self):
        self.assertEqual(rule.with_rule_ui_link({"error": "x"}), {"error": "x"})


if __name__ == "__main__":
    unittest.main()
