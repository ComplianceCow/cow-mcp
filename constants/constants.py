import base64
import os

from cachetools import TTLCache

headers = {"X-CALLER": "mcp_server-user_intent"}
cid = os.environ.get("CCOW_CLIENT_ID", "")
cs = os.environ.get("CCOW_CLIENT_SECRET", "")
t = os.environ.get("CCOW_TOKEN", "")
basic_auth_flow = False
if cid == "" or cs == "":
    headers["Authorization"] = t
else:
    basic_auth_flow = True
    headers["Authorization"]= "Basic " + base64.b64encode((cid + ":" + cs).encode("ascii")).decode("ascii")

host = os.environ.get("CCOW_HOST", "http://cowapiservice:80")
COW_BASE_URL = os.environ.get("COW_BASE_URL", "https://dev.compliancecow.live")
try:
    CCOW_API_TIMEOUT = float(os.getenv("CCOW_API_TIMEOUT", "120"))
except (ValueError, TypeError):
    CCOW_API_TIMEOUT = 120.0

CCOW_ASSISTANT_VALIDATE_SQL_QUERY_RECORDS_LIMIT = int(os.getenv("CCOW_ASSISTANT_VALIDATE_SQL_QUERY_RECORDS_LIMIT", "3"))

ENABLE_CONTEXTUAL_VECTOR_SEARCH = os.environ.get("ENABLE_CONTEXTUAL_VECTOR_SEARCH", "false").lower() == "true"
ENABLE_CCOW_API_TOOLS = os.environ.get("ENABLE_CCOW_API_TOOLS", "true").lower() == "true"
ENABLE_RULE_CREATION_TASK_CHAIN_PROCESS = os.environ.get("ENABLE_RULE_CREATION_TASK_CHAIN_PROCESS", "false").lower() == "true"

ENABLE_CVE_TOOLS = os.environ.get("ENABLE_CVE_TOOLS", "false").lower() == "true"
ENABLE_SHELL_EXECUTION= os.environ.get("ENABLE_SHELL_EXECUTION", "false").lower() == "true"

ENABLE_DOWNLOADABLE_FILE = os.getenv("ENABLE_DOWNLOADABLE_FILE", "false").lower() == "true"

# DASHBOARD
URL_CCF_DASHBOARD_CONTROL_DETAILS = "/v2/aggregator/ccf-dashboard-control-details"
URL_CCF_DASHBOARD_FRAMEWORK_SUMMARY = "/v2/aggregator/ccf-dashboard-framework-summary"
URL_CCF_DASHBOARD_REVIEW_PERIODS = "/v2/aggregator/fetch-ccf-dashboard-review-periods"


# ASSESSMENTS
URL_ASSESSMENT_CATEGORIES = "/v1/assessment-categories"
URL_PLANS = "/v1/plans"
URL_ASSESSMENTS = "/v1/assessments"
URL_GET_ENTITY_HIERARCHY = "/v1/servicenow/entities"
URL_ASSESSMENT_SCHEDULE = "/v1/assessment-schedule"
URL_CONFIGURATION = "/v2/configuration"

# ASSESSMENT CONTROLS
URL_PLAN_CONTROLS = "/v1/plan-controls"
URL_PLAN_CONTROLS_FETCH_SOURCE_SUMMARY = "/v1/plan-controls/fetch-source-summary"
URL_PLAN_CONTROLS_FETCH_SAMPLE_EVIDENCE_DATA = "/v1/plan-controls/fetch-sample-evidence-data"
URL_PLAN_CONTROLS_VALIDATE_SQL_QUERY = "/v1/plan-controls/validate-sql-query"
URL_GET_SIMILAR_CONTROLS = "/v1/llm/get-similar-controls"
URL_PLAN_CONTROL_CITATIONS_BATCH = "/v1/plan-controls/assessment-control-citations/batch"
URL_PLANS_SYNC_CCFID = "/v1/plans/sync-ccfid"
URL_PLAN_CONTROL_NOTES = "/v1/plan-controls/{controlConfigId}/notes"
URL_VALIDATE_AUTOMATE_CONTROL = "/v1/llm/automated-control-validation"
URL_MARK_CONTROL_READY = "/v1/plans/mark-control-ready"
URL_ADD_CONTROL_OBJECTIVE = "/v5/partner/servicenow/configure-assessment"

URL_LINK_PLAN_CONTROLS = "/v1/link-plan-controls"
URL_LINK_CONTROL = "/v1/link-plan-controls/bulk-upsert"
URL_FETCH_MATCHING_ASSET_CONTROLS = "/v2/aggregator/fetch-matching-asset-controls"

# ASSESSMENT RUNS
URL_PLAN_INSTANCES = "/v1/plan-instances"
URL_PLAN_INSTANCE_CONTROLS = "/v1/plan-instance-controls"
URL_PLAN_INSTANCE_EVIDENCES = "/v1/plan-instance-evidences"
URL_FILTER_EVIDENCE_DATA = "/v1/plan-instance-evidences/filter-evidence-data"
URL_PLAN_INSTANCE_NOTES = "/v1/notes"


URL_DATAHANDLER_FETCH_DATA = "/v1/datahandler/fetch-data"

# ACTIONS
URL_FETCH_AVAILABLE_ACTIONS = "/v1/actions/fetch-available-actions"
URL_ACTIONS_EXECUTIONS = "/v1/actions/executions"
URL_ACTION_SPECS = "/v1/actions/specs"
URL_ACTION_DEPLOYMENTS = "/v1/actions/deployments"
URL_ACTION_BINDINGS = "/v1/actions/bindings"
URL_ACTION_LOOPBACKS = "/v1/actions/loopbacks"



# GRAPHDB
URL_RETRIEVE_UNIQUE_NODE_DATA_AND_SCHEMA = "/v1/llm/retrieve_unique_node_data_and_schema"
URL_EXECUTE_CYPHER_QUERY = "/v1/llm/execute_cypher_query"
URL_RETRIEVE_GRAPH_SCHEMA_RELATIONSHIP = "/v1/llm/retrieve_schema_and_relationship"


# ASSETS
URL_ASSETS = URL_PLANS + "?fields=basic&type=integration"
URL_FETCH_RESOURCES = "/v1/plan-instances/fetch-resources"
URL_FETCH_RESOURCE_TYPES = "/v1/plan-instances/fetch-resource-types"
URL_FETCH_ASSETS_DETAIL_SUMMARY = "/v1/plan-instances/fetch-integration-detail-summary"
URL_FETCH_ASSETS_SUMMARY = "/v1/plan-instances/integration-summary"
URL_FETCH_CHECKS = "/v1/plan-instances/fetch-checks"


# WORKFLOW

URL_WORKFLOW_EVENT_CATEGORIES = "/v1/workflow-catalog/event-categories"
URL_WORKFLOW_EVENTS = "/v1/workflow-catalog/events"
URL_WORKFLOW_ACTIVITY_CATEGORIES = "/v1/workflow-catalog/activity-categories"
URL_WORKFLOW_ACTIVITIES = "/v1/workflow-catalog/activities"
URL_WORKFLOW_CONDITION_CATEGORIES = "/v1/workflow-catalog/condition-categories"
URL_WORKFLOW_CONDITIONS = "/v1/workflow-catalog/conditions"
URL_WORKFLOW_PREBUILD_TASKS = "/v1/workflow-catalog/tasks"
URL_WORKFLOW_PREBUILD_RULES = "/v1/rules"
URL_WORKFLOW_PREDEFINED_VARIABLES = "/v1/workflow-catalog/predefined-variables"

URL_WORKFLOW_CREATE = "/v3/workflow-configs"
URL_WORKFLOW_V1 = "/v1/workflow-configs"
URL_WORKFLOW_INSTANCE = "/v1/workflow-instances"

URL_WORKFLOW_RESOURCE_DATA = "/v2/aggregator/fetch-resource-data"

# WORKFLOW SPECS & BINDINGS
URL_WORKFLOW_SPECS = "/v2/workflow-specs"
URL_WORKFLOW_BINDINGS = "/v2/workflow-bindings"
URL_WORKFLOW_BINDINGS_EXECUTE = "/v2/workflow-bindings/execute"

URL_FETCH_TASK_README = "/pc-api/v1/tasks"
URL_FETCH_RULE_README = "/v1/rules"
URL_FETCH_FILE_BY_HASH = "/url-hash/download"


# RULES
MCP_GET_RULES_TAG = "MCP"
URL_FETCH_RULES = "/pc-api/v1/rules"
URL_FETCH_TASKS = "/pc-api/v1/tasks"
URL_CREATE_RULE = "/pc-api/v2/rules"
URL_UPDATE_RULE = "/pc-api/v2/rules/update"
URL_EXECUTE_RULE = "/pc-api/v2/rules/execute-rule"
URL_FETCH_EXECUTION_PROGRESS = "/pc-api/v2/rules/fetch-execution-progress"
URL_FETCH_FILE = "/pc-api/v1/storage/fetch-file"
URL_PUBLISH_RULE = "/pc-api/v1/rules/publish-rule"
URL_FETCH_CC_RULES = "/pc-api/v1/rules/fetch-cc-rules"
URL_UPDATE_RULE_TAGS = "/pc-api/v2/rules/update-tags"
URL_FETCH_RULES_AND_TASKS_SUGGESTIONS = "/v1/llm/rule-and-task/suggestions/fetch"

# TASK
URL_EXECUTE_TASK = "/pc-api/v1/tasks/execute-task"

# CC RULES
URL_GET_CC_RULE = "/v1/rules"
URL_GET_CC_RULE_BY_ID = "/v1/rules/{id}"
URL_LINK_CC_RULE_TO_CONTROL = "/v1/plan-controls/{control_id}/link-rule"

# STORAGE
URL_UPLOAD_FILE = "/pc-api/v1/storage/upload-file"

# DESIGN NOTES
URL_SAVE_DESIGN_NOTES = "/pc-api/v1/design-notes/save-file"
URL_FETCH_DESIGN_NOTES = "/pc-api/v1/design-notes/fetch-file"

# README
URL_SAVE_RULE_README = "/pc-api/v2/rules/upsert-readme"

# CREDENTIAL
URL_FETCH_CREDENTIAL = "/v1/credential"
URL_FETCH_APPLICATION_CREDENTIALS = "/pc-api/v1/application-credentials"
URL_FETCH_APPLICATIONS = "/pc-api/v1/applications"
URL_PUBLISH_APPLICATIONS = "/pc-api/v1/applications/publish-application"
URL_FETCH_CC_APPLICATIONS = "/pc-api/v1/applications/fetch-cc-applications"

# SUPPORT TICKET
URL_CREATE_TICKET = "/v5/partner/support/ticket"

# AUTH-TOKEN GENERATION
URL_AUTH_TOKEN_GENERATION = "/v1/oauth2/token"

# cache support added
mcp_cache_ttl_in_seconds = int(os.getenv("MCP_CACHE_TTL_IN_SECONDS", "82800"))
cow_cache = TTLCache(maxsize=300, ttl=mcp_cache_ttl_in_seconds)

# MCP Upload
URL_STORAGE_UPLOAD = "/v1/mcp-upload"

AUTH_HEADER_KEY = 'Authorization'

X_COW_SECURITY_CONTEXT = 'X-Cow-Security-Context'


#forms
URL_FORMS = "/v1/forms"
URL_FORMS_CONFIGURATIONS = "/v1/forms/configurations"
URL_FORMS_DYNAMIC_OPTIONS = "/v1/forms/dynamic-options"
URL_MY_FORMS = "/v2/aggregator/my-forms"
URL_FORMS_FETCH = "/v1/forms/fetch"
URL_USERS_ME = "/v1/users/me"
URL_USER_BLOCKS = "/v1/actions/userblocks"
URL_USERS = "/v1/users"
URL_USER_FORMS_SUBMIT = "/v1/user-forms/submit-user-response"

URL_USERS_CREATE_IDENTIFIERS = "/v1/users/create-user-identifiers"
URL_USER_FORMS_ASSIGN = "/v1/user-forms"
URL_CHECK_FORM_ASSIGNED = "/v1/user-forms/check-form-assigned"
URL_FORMS_ELEMENTS_FILE_UPLOAD = "/v1/forms/elements-file-upload"

SANDBOX_EXECUTE_URL = "/v1/sandbox/execute-shell-cmd"

#audit
AUDIT_HISTORY = "/v1/audits/history"

# custom report
URL_INSIGHTS_CATEGORY = "/v1/get-insightscategory"
URL_INSIGHTS_DASHBOARD = "/v1/get-insightsdashboards"
REPORT_WORKFLOW_APPROVAL_URL = "/ui/custom-reports-workflow"

#application
URL_APPLICATION_CONFIGS = "/v1/app-configs"
URL_CREDENTIAL_CONFIGS = "/v1/cred-configs"
URL_CREATE_APPLICATION = "/v1/credential"
URL_CREATE_APPLICATION_SCOPE = "/v1/configuration"
URL_APPLICATION_SCOPE = "/v1/configuration"

URL_PLAYBOOK_FETCH_DATA = "/v1/graphloader/playbook/fetch-data"
URL_PLAYBOOK_LOAD = "/v1/graphloader/playbook/load"
URL_PLAYBOOK_VALIDATE = "/v1/graphloader/playbook/validate"

URL_ORCHESTRATOR_BULK_USECASES = "/v1/orchestrator-gen-ai/sessions/bulk-usecases"
