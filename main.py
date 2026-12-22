import os
import signal
import sys
import traceback

# from mcp.server.auth.settings import AuthSettings

from constants.constants import host
from mcpconfig.config import mcp
from tools.general import command, general
from utils.auth import CCowOAuthProvider
from utils.debug import logger
from utils.utils import get_bool_env

mcp_tools_to_be_included = os.getenv("MCP_TOOLS_TO_BE_INCLUDED", "rules,insights,workflow").lower().strip()
use_neo4j_graph_data = get_bool_env("USE_NEO4J_GRAPH_DATA", True)

MCP_TOOLS = [t.strip() for t in mcp_tools_to_be_included.split(",") if t.strip()]

if "insights" in MCP_TOOLS:
    if use_neo4j_graph_data:
        from prompts.insights import insights
        from tools.graphdbv1 import graphdb
    else:
        from prompts.insights import insights
        from resources.graphdb import graphdb
        from tools.assessments.config import config
        from tools.assessments.run import run
        from tools.assets import assets
        from tools.dashboard import dashboard
        from tools.graphdb import graphdb
        from tools.help import help

if "rules" in MCP_TOOLS:
    from prompts.rule import rule

if "action" in MCP_TOOLS:
    from prompts.rule import action_rule
    from tools.rules import action_rules

if "rules" in MCP_TOOLS or "action" in MCP_TOOLS:
    from tools.rules import rules

if "workflow" in MCP_TOOLS:
    from prompts.workflow import workflow
    from tools.workflow import workflow

if "assistant" in MCP_TOOLS:
    from tools.assistant import assistant
    from prompts.assistant import assistant

if "assistantv2" in MCP_TOOLS:
    from tools.assistant import assistant_v2

if "metric" in MCP_TOOLS:
    from tools.metrics import metrics

if "forms" in MCP_TOOLS:
    from prompts.forms import forms
    from tools.forms import forms
    
if "policy" in MCP_TOOLS:
    from prompts.assessments import assessment_creation
    from tools.assessmentv2 import assessmentv2

if "audit" in MCP_TOOLS:
    from tools.audit import audit
    from prompts.audit import audit

if "reports" in MCP_TOOLS:
    from tools.report import report
    from prompts.report import report

if "applications" in MCP_TOOLS:
    from tools.applications import applications
    
if "playbook" in MCP_TOOLS:
    from tools.playbook import usecasematcher
    from prompts.playbook import use_case_matcher_prompt
    from tools.playbook import usecase_check
    from tools.playbook import preflight
    from tools.playbook import rules_index
    from tools.playbook import verify_run
    from tools.playbook import design_resolve
    from tools.playbook import compliance_logic
    from tools.playbook import evidence_columns
    from tools.playbook import request_user_input
    from tools.playbook import prove_rule
    if os.environ.get("PLAYBOOK_BULK_USECASES_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
        from tools.playbook import playbook
    if os.environ.get("PLAYBOOK_PUSH_ENABLED", "").strip().lower() in {"1", "true", "yes", "on"}:
        from tools.playbook import usecase_tools
    
def signal_handler(sig, frame):
    print("Shutting down...")
    sys.exit(0)


signal.signal(signal.SIGINT, signal_handler)



if __name__ == "__main__":
    port = os.environ.get('CCOW_MCP_SERVER_PORT', "")
    portInInt = 0

    try:
        portInInt = int(port)
        print(f"Starting the server with streamable on port {portInInt}")
    except ValueError:
        print("Starting the server with stdio.")
        # print(f"Environment variable 'CCOW_MCP_SERVER_PORT' is not a valid integer: {port}")

    # Initialize and run the server

    if portInInt < 1:
        try:
            mcp.run(transport='stdio')
        except KeyboardInterrupt:
            logger.error(traceback.format_exc())
            print("\nExiting due to Ctrl+C")
            exit(0)
    else:
        # mcp.settings.auth = AuthSettings(issuer_url=host)
        # mcp._auth_server_provider = CCowOAuthProvider()
        mcp.run(transport='streamable-http',port=portInInt,host='0.0.0.0')
