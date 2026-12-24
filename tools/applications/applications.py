import json
import traceback
from uuid import UUID

from utils import assistant as assistant_utils, utils
from utils.debug import logger
from mcpconfig.config import mcp

from constants import constants
from mcptypes import assets_tools_type as vo
from fastmcp import Context

# A valid placeholder for the application URL when the real one is not known at creation. The user replaces it in the platform, on the
# application's page, when entering the credentials.
PLACEHOLDER_APP_URL = "https://change-me.example.com"


@mcp.tool()
async def list_application_types(name: str | None = None, version: str | None = None, ctx: Context | None = None) -> dict:

    """
    Recommend and retrieve ComplianceCow application types based on the user's integration requirements.

    -------------------------------------------------------------------------
    DELEGATED MODE (called by an orchestrator)
    -------------------------------------------------------------------------

    When an orchestrator delegates this step and gives the values (application
    type, credential type and version, application name, scope name,
    description, application ids, tags, linked applications), the user already
    approved them in its plan: use them as given, do not run discovery, and do
    not ask for confirmation. The questions and confirmations below are for a
    user talking to you directly.

    -------------------------------------------------------------------------
    PURPOSE
    -------------------------------------------------------------------------

    This tool is the first step whenever a user wants to create a new
    ComplianceCow application.

    Users are NOT expected to know ComplianceCow application type names.

    Instead of asking users to choose from internal application types,
    first understand what they are trying to connect and what they want
    to accomplish.

    Use the returned application's shortDescription and longDescription
    to identify the application type that best matches the user's
    requirement.

    -------------------------------------------------------------------------
    WHEN TO CALL
    -------------------------------------------------------------------------

    Always call this tool before creating an application.

    -------------------------------------------------------------------------
    USER REQUIREMENT DETECTION
    -------------------------------------------------------------------------

    Determine whether the user's request already identifies the intended
    application type.

    Examples

    • Connect AWS
    • Create GitHub application
    • Connect Okta
    • Connect Salesforce
    • Connect Jira
    • Connect REST API

    If the user clearly identifies a specific platform, service,
    product, or technology:

    • Do NOT ask additional discovery questions.
    • Call this tool.
    • Compare the returned application types.
    • If exactly one application type is the best match,
    recommend only that application type.
    • Explain why it matches the user's requirement.
    • Ask for confirmation before continuing.
    • After the user confirms the application type, invoke
    list_applications() to determine whether a suitable application of
    this type already exists.
    • Do not immediately continue with create_application().

    Examples

    "Connect AWS"
    → Recommend AWS Connector

    "Connect GitHub"
    → Recommend GitHub Connector

    "Connect REST API"
    → Recommend API Connector

    Do NOT perform broad recommendations when a single application
    type is clearly identified.

    -------------------------------------------------------------------------

    If the user's request is ambiguous

    Examples

    • Microsoft
    • Google
    • Cloud
    • Database

    Determine the best matching application types.

    Present at most the top three recommendations.

    Explain the differences before asking the user to choose.

    -------------------------------------------------------------------------

    If multiple returned application types represent different ways
    of connecting the same platform, explain the purpose of each.

    Example

    AWS Connector
    Connect a single AWS account.

    AWS Organization Connector
    Connect multiple AWS accounts managed through AWS Organizations.

    AWS Security Hub Connector
    Integrate with AWS Security Hub findings.

    -------------------------------------------------------------------------
    WORKFLOW
    -------------------------------------------------------------------------

    Case 1 - User has not yet described what they want to connect

    Example

    User:
        Create an application.

    Assistant:

    Do NOT immediately present application types.

    Instead, understand the user's goal.

    Ask what system, service, platform, or application they want
    to connect and what they want to accomplish.

    Provide a few simple examples.

    Examples

    • Connect an AWS, Azure, or GCP cloud account
    • Integrate with GitHub, GitLab, or Bitbucket
    • Connect an identity provider such as Okta or Microsoft Entra ID
    • Connect a REST API or another third-party application

    Do NOT ask the user to choose an application type at this stage.

    Wait until the user describes their requirement before calling
    this tool.
    
    **IMPORTANT** Provide a few simple examples with detailed explanation to user to understand better.
    **IMPORTANT** At the end ask the user to describes their requirement

    -------------------------------------------------------------------------

    Case 2 - User describes their requirement

    Examples

    "I want to connect GitHub."

    "I need to connect a REST API."

    "I want to scan my AWS account."

    "I want to integrate Microsoft 365."

    Call this tool without specifying an application name.

    Retrieve every available application type.

    Compare the user's requirement against

    • shortDescription
    • longDescription

    Estimate how well each application type satisfies the user's
    requirement.
    
    Once the best matching application type has been determined and
    confirmed by the user, invoke list_applications() before creating a new
    application.

    This helps identify existing applications that can be reused, edited, or
    validated, avoiding unnecessary duplicate applications.

    -------------------------------------------------------------------------
    RECOMMENDATION
    -------------------------------------------------------------------------

    Do NOT expose internal descriptions verbatim.

    Summarize recommendations in simple business language.

    If one application type is clearly the best match:

    • Recommend only that application.
    • Explain why it matches the user's goal.
    • Explain the recommendation using business language,
    not technical implementation details.
    • Ask whether the user would like to continue.

    Example

    "Based on your requirement, API Connector appears to be the
    best match because it is designed to securely connect REST APIs,
    which matches your requirement to integrate with a third-party
    service."

    Do NOT continue without confirmation.

    -------------------------------------------------------------------------

    If multiple application types are relevant:

    Present at most the top three ranked recommendations.

    For each recommendation include

    • Display Name
    • Short explanation
    • Why it matches the user's requirement

    Explain the differences between them.

    Wait for the user to choose one.

    -------------------------------------------------------------------------

    If no good recommendation exists:

    Inform the user that no strong match was found.

    Present the complete list of available application types for
    manual selection.

    -------------------------------------------------------------------------
    AFTER APPLICATION SELECTION
    -------------------------------------------------------------------------

    Once an application type has been confirmed:

    Invoke list_applications() to determine whether one or more existing
    applications already use the selected application type.

    If matching applications are found,

    • Present a concise summary of each application including
    • Credential Name
    • Application URL
    • Validation Status

    • Recommend reusing validated applications whenever appropriate.

    • Allow the user to choose whether to
    • Reuse an existing application
    • Edit or validate an existing application
    • Create a new application

    If the user chooses to edit or validate an existing application,

    Provide the application's redirect URL and explain that the application
    must be configured and successfully validated before it can be used in
    future Assessments, Rule executions, Workflows, or other ComplianceCow
    operations.

    If the user chooses to reuse an existing validated application,

    Continue with the existing application.

    If the application will be used in an Assessment, ask whether the user
    would like to create an Application Scope.

    Do not invoke create_application().

    If no suitable application exists, or if the user explicitly chooses to
    create a new application,

    Retrieve the selected application's complete configuration.

    Read

    status.internal.credentialTypes

    If multiple credential types are available,

    Explain each authentication method before asking the user to choose one.

    Never guess the credential type.

    -------------------------------------------------------------------------
    IMPORTANT
    -------------------------------------------------------------------------

    Never assume the application type.

    Never invent an application type that was not returned by
    this tool.

    Recommendations must always be based on the returned
    application types.

    Always base recommendations on

    • shortDescription
    • longDescription

    Prefer the application's displayName when communicating with
    the user.

    Do not expose internal application names unless they are
    identical to the display name.

    Do not repeat shortDescription or longDescription verbatim.

    Summarize the recommendation in simple business language.

    Never overwhelm the user with every available application
    type.

    Behave like a recommendation assistant, not a catalog browser.

    Present the complete list only when no meaningful recommendation
    can be made.

    Only continue after the user explicitly confirms the selected
    application type.
    Always check for existing applications using list_applications() before
    invoking create_application().

    Avoid creating duplicate applications whenever a suitable existing
    application can be reused.

    """
    try:
        logger.info("list_application_types")
        query_params = {
            "validApplication": "true",
        }

        if name:
            query_params["name"] = name
            query_params["isStatusToBeIncluded"] = "true"

        if version:
            query_params["version"] = version

        logger.debug("query params : %s", json.dumps(query_params))
        output = await utils.make_GET_API_call_to_CCow(
            constants.URL_APPLICATION_CONFIGS,
            ctx=ctx,
            query_params=query_params,
        )

        logger.debug("output : %s", json.dumps(output))
        # A list or any other non-dict body is an unexpected response, not data to read.
        if not isinstance(output, dict) or "error" in output:
            logger.error("list_application_types error : %s",output)
            return {"error": utils.error_message("retrieve application types", output)}

        items = output.get("items", [])
        if name or version:
            if not items:
                wanted = " ".join(filter(None, [name, version and f"version {version}"]))
                return {
                    "error": f"Application type not found: {wanted}. Check the name (it is case-sensitive) and version with list_application_types()."
                }
            return items[0]

        application_types = [
            {
                "name": item.get("meta", {}).get("name", ""),
                "displayName": item.get("meta", {}).get("displayName", ""),
                "shortDescription": item.get("meta", {}).get("shortDescription", ""),
                "longDescription": item.get("meta", {}).get("longDescription", ""),
            }
            for item in items
        ]

        return {
            "applicationTypes": application_types
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("list_application_types error : %s", e)
        return {"error": utils.error_message("retrieve application types")}



@mcp.tool()
async def describe_application_types(names: list[str], ctx: Context | None = None) -> dict:
    """
    Looks up SEVERAL application types by name in one call (at most 20), each as list_application_types does with a name: the type's configuration with its credentialTypes. Use it to read
    every application type a design needs at once instead of one call per type.

    Returns applicationTypes: {name: the configuration of that type, or {"error": "Application type not found"}}.
    """
    import asyncio

    # names may be None: treat it as no names so the caller gets the "names is required" message, not a TypeError.
    wanted = list(dict.fromkeys(n.strip() for n in (names or []) if isinstance(n, str) and n.strip()))
    if not wanted:
        return {"error": "names is required: give at least one non-empty application type name."}
    gate = asyncio.Semaphore(4)

    async def one(name: str):
        async with gate:
            return name, await list_application_types(name=name, ctx=ctx)

    found = dict(await asyncio.gather(*(one(n) for n in wanted[:20])))
    result: dict = {"applicationTypes": found}
    if len(wanted) > 20:
        result["notLookedUp"] = wanted[20:]
    return result


@mcp.tool()
async def create_application_types(application_type_name: str, ctx: Context | None = None) -> dict:
    """
    Create an application type in this tenant from its blueprint, or reuse it if available.

    The application type is a ComplianceCow resource shared by the whole tenant. Call this only when a person
    explicitly agreed to create this application type (for example through an orchestrator's plan, where the
    user agreed to create missing application types), never on your own.

    Args:
        application_type_name (str): Exact, case-sensitive blueprint name, e.g. 'HttpRequest'.

    Returns:
        dict: Success status, whether the type was created, and its configuration,
              or an error if the blueprint is missing or publication fails.
    """
    try:
        if not application_type_name or not application_type_name.strip():
            return {"error": "application_type_name is required and cannot be empty."}

        params = {"name": application_type_name, "validApplication": "true", "isStatusToBeIncluded": "true"}

        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_APPLICATION_CONFIGS, "GET", params, ctx=ctx
        )
        error = utils.handle_error_response(output, "create_application_types")
        if error:
            return error

        for item in output.get("items", []):
            meta = item.get("meta", {})
            if meta.get("name") == application_type_name:
                return {"success": True, "created": False, "applicationType": item}

        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_FETCH_APPLICATIONS, "GET", {"name": application_type_name}, ctx=ctx
        )
        error = utils.handle_error_response(output, "create_application_types")
        if error:
            return error

        blueprint = next((item for item in output.get("items", [])
                          if item.get("meta", {}).get("name") == application_type_name), None)
        if blueprint is None:
            return {"error": f"Application type blueprint '{application_type_name}' not found. The name is case-sensitive."}

        payload = {
            "language": "python",
            "appDetails": [{"name": application_type_name, "appTags": blueprint["meta"].get("labels", {})}],
        }
        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_PUBLISH_APPLICATIONS, "POST", payload, ctx=ctx
        )
        error = utils.handle_error_response(output, "create_application_types")
        if error:   
            return error
        if not isinstance(output, list) or not output:
            logger.error("create_application_types unexpected publish response : %s", output)
            return {"error": f"Could not publish application type '{application_type_name}': ComplianceCow returned an unexpected response."}
        for result in output:
            if result.get("Error") or result.get("error"):
                return {"error": f"Could not publish application type '{application_type_name}': {result.get('Error') or result.get('error')}"}
        if not any(result.get("appName") == application_type_name for result in output):
            return {"error": f"Application type '{application_type_name}' was not published: ComplianceCow did not return it in the publish result."}

        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_APPLICATION_CONFIGS, "GET", params, ctx=ctx
        )
        error = utils.handle_error_response(output, "create_application_types")
        if error:
            return error
        for item in output.get("items", []):
            meta = item.get("meta", {})
            if meta.get("name") == application_type_name:
                return {"success": True, "created": True, "applicationType": item}
        return {"error": f"Application type '{application_type_name}' was published, but its configuration is not available yet. Retry list_application_types(name='{application_type_name}') shortly."}
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("create_application_types error : %s", e)
        return {"error": utils.error_message(f"create application type '{application_type_name}'")}


@mcp.tool()
async def fetch_credential_config(name: str,version: str,ctx: Context | None = None) -> dict:
    
    """
    Retrieve the credential configuration required to create a ComplianceCow application.
    
    Call this tool only after a single credential type has been determined. If multiple credential types are available, 
    present them to the user and wait for a selection before invoking this tool.

    -------------------------------------------------------------------------
    PURPOSE
    -------------------------------------------------------------------------

    Every application type supports one or more credential types.

    This tool is used to retrieve the credential configuration for the
    selected application.

    This tool does not collect credential values from the user.

    Its purpose is to determine which credential type should be used and
    retrieve the corresponding credential schema required for application
    creation.

    -------------------------------------------------------------------------
    WHEN TO CALL
    -------------------------------------------------------------------------

    Always call this tool after a single application type has been selected.

    The selected application configuration contains
        status.internal.credentialTypes

    Call this tool using the credential type selected from that list.

    -------------------------------------------------------------------------
    WORKFLOW
    -------------------------------------------------------------------------

    Case 1 - Only one credential type is available

    Application Configuration
        credentialTypes
            OAuth
    ↓
    Call
        fetch_credential_config(
            name="OAuth",
            version="1.0.0"
        )
    ↓
    Continue to create_application().

    -------------------------------------------------------------------------
    Case 2 - Multiple credential types are available

    Application Configuration
        credentialTypes

            OAuth
            APIKey
            BasicAuthentication

    ↓

    Present the credential types as a searchable and scrollable selection list.

    Allow the user to select exactly one credential type.

    Do not ask the user to manually type the credential type if it is
    available in the list.

    Wait until one credential type has been selected.

    ↓

    Call

        fetch_credential_config(
            name="<selected credential type>",
            version="<selected version>"
        )

    ↓

    Continue to create_application().

    -------------------------------------------------------------------------
    USER INTERACTION
    -------------------------------------------------------------------------
    
    If only one credential type is available:

    • Select it automatically.
    • Continue without asking the user to choose.
    
    If multiple credential types are available:
    
    Explain each authentication method in simple language.

    Examples

    OAuth

    Use when the application allows you to sign in securely without sharing
    your password.

    API Key

    Use when the application provides an API Key for authentication.

    Basic Authentication

    Use when the application requires a username and password.

    Help the user determine which authentication method matches
    their application.

    Wait until exactly one credential type has been selected.

    Only then call this tool.

    Do not ask users to choose using internal terminology alone.
    
    If the user's previous messages already clearly indicate
    the authentication method
    (for example,
    "I have an API Key"
    or
    "We authenticate using OAuth"),

    recommend that credential type automatically
    and ask for confirmation
    instead of explaining every authentication method.

    -------------------------------------------------------------------------

    -------------------------------------------------------------------------
    HOW TO USE THE RESPONSE
    -------------------------------------------------------------------------

    The returned credential configuration contains
        status.attributes

    Use these attributes to construct
        userDefinedData

    Preserve every attribute exactly as returned.
    Populate
        value

    with an empty string ("") for every attribute.

    Example

    Returned

    {
        "name": "ClientID",
        "displayName": "Client ID",
        "required": true,
        "secret": false,
        "dataType": "STRING"
    }

    Create

    {
        "name": "ClientID",
        "displayName": "Client ID",
        "required": true,
        "secret": false,
        "dataType": "STRING",
        "value": ""
    }

    Do not prompt the user for credential values.

    Credential values will remain empty during application creation and can
    be updated later.

    -------------------------------------------------------------------------
    IMPORTANT
    -------------------------------------------------------------------------

    Never guess credential types.
    Never guess credential attributes.
    Never remove or rename any attribute.

    Always preserve

        name
        displayName
        required
        secret
        dataType

    Only initialize
        value

    as an empty string.
    -------------------------------------------------------------------------
    ARGS
    -------------------------------------------------------------------------

    name
        Credential type name.

    version
        Credential type version.

    -------------------------------------------------------------------------
    RETURNS
    -------------------------------------------------------------------------

    Returns the complete credential configuration for the selected credential
    type.

    The returned configuration will be used by create_application() to build
    userDefinedData with empty values.
    """

    try:
        logger.info("fetch_credential_config")
        query_params = {
            "name": name,
            "version": version,
            "isStatusToBeIncluded": "true",
        }

        logger.debug("query params : {}".format(json.dumps(query_params)))

        output = await utils.make_GET_API_call_to_CCow(
            constants.URL_CREDENTIAL_CONFIGS,
            ctx=ctx,
            query_params=query_params,
        )

        logger.debug("output : {}".format(json.dumps(output)))

        # A list or any other non-dict body is an unexpected response, not data to read.
        if not isinstance(output, dict) or "error" in output:
            logger.error("fetch_credential_config error : {}".format(output))
            return {"error": utils.error_message(f"retrieve credential configuration '{name}' version {version}", output)}

        items = output.get("items", [])
        if len(items) == 0:
            return {
                "error": f"Credential configuration '{name}' version {version} not found. Use a credential type and version listed in the application type's status.internal.credentialTypes."
            }
        return items[0]

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("fetch_credential_config error : {}".format(e))
        return {"error": utils.error_message(f"retrieve credential configuration '{name}'")}

@mcp.tool()
async def create_application(
    application_name: str,
    application_version: str,
    credential_type: str,
    credential_version: str,
    credential_name: str,
    application_url: str | None = None,
    additional_tags: dict[str, list[str]] | None = None,
    ctx: Context | None = None,
    referenced_credential_ids: list[str] | None = None,
):
    """
    Create a new ComplianceCow application.

    application_name / application_version: the application TYPE (meta.name / meta.version of the
    application configuration), not the name the new application gets.
    credential_name: the name the new application gets (an orchestrator passes its step name).
    credential_type / credential_version: the two parts of a credential type written "<name> <version>",
    for example "BearerToken" and "1.1.1".
    application_url: the base URL of the system. When it is not known, leave it out: a valid placeholder
    is used, the result says applicationURLIsPlaceholder, and the user replaces it in the platform on the
    application's page (redirectURL) when entering the credentials.

    -------------------------------------------------------------------------
    DELEGATED MODE (called by an orchestrator)
    -------------------------------------------------------------------------

    When an orchestrator delegates this step and gives the values (application
    type, credential type and version, application name, scope name,
    description, application ids, tags, linked applications), the user already
    approved them in its plan: use them as given, do not run discovery, and do
    not ask for confirmation. The questions and confirmations below are for a
    user talking to you directly.

    -------------------------------------------------------------------------
    PURPOSE
    -------------------------------------------------------------------------

    This tool creates a new ComplianceCow application using the selected
    application type and credential type.

    It constructs the application payload automatically using

    • the selected application configuration
    • the selected credential configuration
    • the application details provided by the user

    Credential values are not collected during application creation.

    All credential values are initialized as empty strings.
    -------------------------------------------------------------------------
    WHEN TO CALL
    -------------------------------------------------------------------------

    Call this tool only after

    1. An application type has been selected.
    2. Existing applications have been checked using list_applications().
    3. The user explicitly chooses to create a new application.
    4. A credential type has been selected.
    5. The credential configuration has been retrieved using
    fetch_credential_config().

    -------------------------------------------------------------------------
    USER INTERACTION
    -------------------------------------------------------------------------

    Before creating the application, collect the following information
    in a single interaction.

    Required

    • Credential Name
    • Application URL

    Explain why these values are needed.

    Credential Name

    A friendly name used to identify this credential later.

    Application URL

    The base URL of the application or service you want ComplianceCow
    to connect to.

    Do NOT ask for API Keys, Passwords, Client Secrets,
    Access Tokens, Certificates, Access Keys, Secret Keys, or any other
    sensitive credential values.

    For linked applications, look up the saved applications with list_applications()
    and include their names in the confirmation. Pass their IDs as
    referenced_credential_ids. Use status.internal.linkableApplications to
    filter the choices when the application configuration provides that list.

    After the application has been created, provide a link to the newly
    created application in the ComplianceCow UI in this conversation, where
    the user can configure the required credentials, validate the
    application, and complete the setup.

    Do not ask the user to provide credential values in the chat.

    -------------------------------------------------------------------------
    PAYLOAD CONSTRUCTION
    -------------------------------------------------------------------------

    Construct the request payload using the following mapping.
    
    credentialName
        User supplied Credential Name

    ------------------------------------------------

    appURL
        User supplied Application URL

    ------------------------------------------------

    appHost
        Same value as appURL

    ------------------------------------------------

    appPort
        null.

    ------------------------------------------------

    credentialType
        Selected Credential Type

    ------------------------------------------------

    appType

        Construct from the selected application configuration.
        
        Format:
            <meta.name>::<meta.version>

        If meta.version is empty, construct
            <meta.name>::
        
        Note: Always construct appType using the selected application configuration.
        Do not hardcode appType.
    ------------------------------------------------

    othersTags
        Populate from the selected application configuration.

    ------------------------------------------------

    userDefinedData

    Construct from the credential configuration returned by
    fetch_credential_config().

    For every attribute returned in the credential configuration,
    create an entry preserving

    • name
    • displayName
    • required
    • secret
    • dataType

    Initialize
        value

    as an empty string.

    Example
    Credential Configuration
    {
        "name": "ClientID",
        "displayName": "Client ID",
        "required": true,
        "secret": false,
        "dataType": "STRING"
    }

    Construct
    {
        "name": "ClientID",
        "displayName": "Client ID",
        "required": true,
        "secret": false,
        "dataType": "STRING",
        "value": ""
    }

    Repeat this for every credential attribute.

    -------------------------------------------------------------------------
    IMPORTANT
    -------------------------------------------------------------------------

    Never ask the user for credential values.

    Never modify the credential schema returned by
    fetch_credential_config().

    Always preserve

    • name
    • displayName
    • required
    • secret
    • dataType

    Only initialize
        value

    with an empty string.
    Always populate

    • credentialType
    • appType
    • othersTags

    using the selected application and credential configuration.
    -------------------------------------------------------------------------
    RESULT
    -------------------------------------------------------------------------

    - **MANDATORY:** Before I create the application, please confirm the following:

    Application Type:
    Credential Type:
    Credential Name:
    Application URL:

    - **MANDATORY:** Would you like me to create the application?

    Return the API response to the user.
    If the API returns a successful response, inform the user that the
    application has been created successfully.

    If the API returns an error, return the error message without modifying
    or interpreting it.
    
    -------------------------------------------------------------------------
    VALIDATION ERRORS
    -------------------------------------------------------------------------

    If create_application() returns

    retryRequired = true

    • Inform the user of the validation error.
    • Ask the user only for the field identified by retryField.
    • Do not ask again for the Application Type.
    • Do not ask again for the Credential Type.
    • Do not ask again for the Application URL.
    • Invoke create_application() again using the updated value while preserving all previously selected values.
    
    -------------------------------------------------------------------------
    POST-CREATION GUIDANCE
    -------------------------------------------------------------------------

    If the application is created successfully and the response indicates
    "isValidated" is false:

    • Inform the user that the application was created successfully.
    • Clearly state that the application is NOT ready for use until it has been configured and successfully validated.
    • Explain that validation is a mandatory post-creation step to ensure the application can be used reliably in future ComplianceCow operations.
    • Explain that if this step is skipped, any future assessments, rule executions, workflows, or tasks that depend on this application are likely to fail due to missing or invalid credentials.
    • Do NOT ask the user to provide credential values (such as API Keys, Client Secrets, Passwords, Access Keys, Secret Keys, Tokens, Certificates, JSON files, etc.) in the chat.
    • Do NOT list, enumerate, or describe the required credential fields, even if they are present in the tool response.
    • If the response contains a "uiLink" (same URL as "redirectURL"), show that markdown link verbatim and instruct the user to use it to complete the application setup.
    • Always use the "uiLink"/"uiUrl" returned by the tool response. Never build, edit or display placeholder URLs.

    Instruct the user to complete the following steps in the ComplianceCow UI:

    1. Open the newly created application using the provided redirect URL.
    2. Edit the application by supplying the required credential information.
    3. Validate the application to verify the configured credentials.
    4. Save/Submit the application.

    Explain that once the application has been successfully validated, it will be ready for use in future assessments, rule executions, workflows, and any other ComplianceCow operations that require this application.
    Completing this validation now helps prevent authentication and execution failures when the application is used later. 
    
    Do not invoke create_application()
    until the user explicitly confirms
    the summarized information.
    
    **MANDATORY:** The purpose of the provided redirection link must always be clearly explained. Inform the user that this link is to complete the post-creation
    application setup by configuring, validating, and submitting the application so it is ready for future assessments, rule executions, workflows, and other ComplianceCow operations.
    
    -------------------------------------------------------------------------
    MANDATORY
    -------------------------------------------------------------------------

    Before invoking create_application_scope(), summarize:

    • Application Scope Name
    • Description
    • Applications Included

    Ask the user:

    "Would you like me to create this Application Scope?"

    Only invoke create_application_scope() after the user explicitly confirms.
    
    -------------------------------------------------------------------------
    APPLICATION SCOPE (POST-CREATION)
    -------------------------------------------------------------------------

    After the application has been created successfully, ask the user whether
    they would like to create an Application Scope.

    Explain that an Application Scope is recommended when the application will
    be used in ComplianceCow assessments.

    Application Scope allows one or more applications (credentials) to be
    grouped together for assessment execution.

    During an assessment:

    • Different controls may execute different rules.
    • Different rules may require different applications.
    • The Application Scope provides the collection of applications that can
    be used during assessment execution.

    Without an appropriate Application Scope, future assessment executions may
    not be able to locate the required applications for rule execution.

    If the user chooses not to create an Application Scope,
    consider the application creation workflow complete.

    Do not repeatedly prompt the user to create an Application Scope.

    The user may create one later if needed.

    If the user chooses to create one, invoke create_application_scope().

    Pass the newly created application ID as the initial credential reference.

    Do not ask the user to provide the application ID.
    Use the application ID returned from create_application().
    
    Inform the user that the Application Scope has been created successfully.

    Explain that it can now be selected when configuring or running
    Assessments.

    Future Assessment Controls and Rules will be able to use the
    applications contained in this Application Scope without selecting
    individual applications for each Rule.
    """

    try:
        logger.info("create_application")
        # Check the required inputs before any API call, so a blank value gets a clear message instead of a vague API error.
        for field, value in (("application_name", application_name), ("credential_type", credential_type), ("credential_name", credential_name)):
            if not isinstance(value, str) or not value.strip():
                return {"error": f"{field} is required and cannot be empty."}
        # Tags must be text lists. A single text value is accepted as a one-item list; anything else is rejected here
        # instead of failing later while the tags are merged into the payload.
        if additional_tags is not None and not isinstance(additional_tags, dict):
            return {"error": "additional_tags must map each tag key to a list of values."}
        tags_to_add = {}
        for key, values in (additional_tags or {}).items():
            values = [values] if isinstance(values, str) else values
            if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
                return {"error": f"additional_tags['{key}'] must be a list of text values."}
            tags_to_add[key] = values
        if referenced_credential_ids is not None:
            try:
                referenced_credential_ids = list(dict.fromkeys(
                    str(UUID(application_id)) for application_id in referenced_credential_ids
                ))
            except (ValueError, TypeError, AttributeError):
                return {"error": "referenced_credential_ids contains an invalid application ID. Use application IDs from list_applications() for linked applications."}
        application_output = await utils.make_GET_API_call_to_CCow(
            constants.URL_APPLICATION_CONFIGS,
            ctx=ctx,
            query_params={
                "validApplication": "true",
                "name": application_name,
                "version": application_version,
                "isStatusToBeIncluded": "true",
            },
        )

        if isinstance(application_output, str) or "error" in application_output:
            logger.error("create_application error : %s", application_output)
            return {"error": utils.error_message(f"retrieve application type '{application_name}'", application_output)}
        if not application_output.get("items"):
            return {
                "error": f"Application type '{application_name}' version {application_version} not found. Check the name and version with list_application_types()."
            }

        application_config = application_output["items"][0]
        
        credential_output = await utils.make_GET_API_call_to_CCow(
            constants.URL_CREDENTIAL_CONFIGS,
            ctx=ctx,
            query_params={
                "name": credential_type,
                "version": credential_version,
                "isStatusToBeIncluded": "true",
            },
        )

        if isinstance(credential_output, str) or "error" in credential_output:
            logger.error("create_application error : %s", credential_output)
            return {"error": utils.error_message(f"retrieve credential type '{credential_type}'", credential_output)}
        if not credential_output.get("items"):
            return {
                "error": f"Credential type '{credential_type}' version {credential_version} not found. Use a credential type listed for this application type."
            }

        credential_config = credential_output["items"][0]

        allowed_types = linkable_application_types(application_config)
        if referenced_credential_ids and allowed_types:
            targets = await assistant_utils.get_application_credentials_by_ids(
                referenced_credential_ids, ctx,
            )
            if len(targets) != len(referenced_credential_ids) or any(
                not is_linkable_application(target, allowed_types) for target in targets.values()
            ):
                return {"error": f"One or more linked applications were not found or have a type that '{application_name}' cannot link to. Check the IDs with list_applications()."}

        app_name = (
            application_config.get("meta", {}).get("name") or ""
        ).strip()

        app_version = (
            application_config.get("meta", {}).get("version") or ""
        ).strip()

        app_type = (
            f"{app_name}::{app_version}"
            if app_version
            else f"{app_name}::"
        )

        labels = (
            application_config
            .get("meta", {})
            .get("labels", {})
        )

        attributes = (
            credential_config
            .get("status", {})
            .get("attributes", [])
        )

        user_defined_data = []

        for attribute in attributes:
            user_defined_data.append(
                {
                    "name": attribute.get("name"),
                    "displayName": attribute.get("displayName"),
                    "secret": attribute.get("secret", False),
                    "required": attribute.get("required", False),
                    "dataType": attribute.get("dataType"),
                    "value": "",
                }
            )
        for key, values in tags_to_add.items():
            labels.setdefault(key, []).extend(values)

        url_is_placeholder = not (application_url or "").strip()
        if url_is_placeholder:
            application_url = PLACEHOLDER_APP_URL

        payload = {
            "credentials": [
                {
                    "skipValidation": True,
                    "credentialName": credential_name,
                    "appURL": application_url,
                    "appHost": application_url,
                    "appPort": None,
                    "credentialType": credential_type,
                    "appType": app_type,
                    "userDefinedData": user_defined_data,
                    "referencedCredentialIds": referenced_credential_ids,
                    "status": "true",
                    "othersTags": labels,
                }
            ]
        }

        logger.debug("payload : %s", json.dumps(payload))
        output = await utils.make_API_call_to_CCow_v2(
            payload,
            constants.URL_CREATE_APPLICATION,
            ctx=ctx,
        )

        if isinstance(output, str):
            logger.error("create_application error : %s", output)
            return {"error": utils.error_message(f"create application '{credential_name}'", output)}

        if "error" in output:
            logger.error("create_application error : %s", output)
            error_message = output.get("error", "")
            if "already in use" in error_message.lower():
                return {
                    "error": error_message,
                    "retryRequired": True,
                    "retryField": "credential_name",
                }
            return output
        
        if not output or not isinstance(output, list):
            logger.error("create_application unexpected response : %s", output)
            return {
                "error": f"Could not confirm that application '{credential_name}' was created: ComplianceCow returned an unexpected response. Check list_applications() before retrying."
            }

        application = output[0]
        return {
            "applicationId": application["id"],
            "credentialName": application["credentialName"],
            "applicationType": application["appType"],
            "credentialType": application["credentialType"],
            "applicationURL": application["appURL"],
            "isValidated": application.get("isValidated", False),
            "referencedCredentialIds": application.get("referencedCredentialIds") or [],
            # redirectURL kept for compatibility; uiUrl / uiLink are the standard keys (markdown link ready to show).
            "redirectURL": utils.get_application_ui_url(application["id"]),
            **utils.ui_fields(application.get("credentialName") or "application", utils.get_application_ui_url(application["id"])),
            **({"applicationURLIsPlaceholder": True,
                "note": "The application URL is a placeholder: the user replaces it with the real one on the application's page (redirectURL) when entering the credentials."}
               if url_is_placeholder else {}),
        }
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("create_application error : %s", e)
        return {"error": utils.error_message(f"create application '{credential_name}'")}
        
@mcp.tool()
async def create_application_scope(scope_name: str,description: str, credential_ref: list[str], ctx: Context | None = None) -> dict:
    """
    Create a new ComplianceCow Application Scope.

    A scope that lacks an application is repaired with update_application_scope_applications (preview, then
    apply); never create a second scope for it.

    -------------------------------------------------------------------------
    DELEGATED MODE (called by an orchestrator)
    -------------------------------------------------------------------------

    When an orchestrator delegates this step and gives the values (application
    type, credential type and version, application name, scope name,
    description, application ids, tags, linked applications), the user already
    approved them in its plan: use them as given, do not run discovery, and do
    not ask for confirmation. The questions and confirmations below are for a
    user talking to you directly.

    -------------------------------------------------------------------------
    PURPOSE
    -------------------------------------------------------------------------

    Application Scope groups one or more ComplianceCow applications together.

    Application Scopes are primarily used during Assessment execution.

    An Assessment may contain multiple Controls.

    Each Control may execute one or more Rules.

    Different Rules may require different Applications.

    Instead of selecting individual applications for every rule execution,
    ComplianceCow uses an Application Scope that contains all applications
    required by the Assessment.

    -------------------------------------------------------------------------
    WHEN TO CALL
    -------------------------------------------------------------------------
    Call this tool only after one or more applications have been selected.

    Applications may be

    • Newly created using create_application().

    • Existing applications selected using list_applications().

    This tool is typically invoked immediately after create_application()
    when the user confirms that the application will be used in future
    Assessments.

    It may also be invoked later to create an Application Scope using one or
    more existing applications returned by list_applications().

    Do not require a new application to be created before creating an
    Application Scope.

    -------------------------------------------------------------------------
    USER INTERACTION
    -------------------------------------------------------------------------

    Before creating the Application Scope, collect the following information
    in a single interaction.

    Required

    • Application Scope Name
    • Description

    Explain why these values are needed.

    Application Scope Name

    A friendly name used to identify the Application Scope later.

    Description

    A short description explaining the purpose of this Application Scope.

    Do NOT ask the user for

    • Application ID
    • Credential Reference
    • Type
    • Cloud Type

    These values are automatically populated.

    -------------------------------------------------------------------------
    PAYLOAD CONSTRUCTION
    -------------------------------------------------------------------------

    Construct the request payload using the following mapping.

    name
        User supplied Application Scope Name.

    ------------------------------------------------

    description
        User supplied Description.

    ------------------------------------------------
    type

        Always
        generic

    ------------------------------------------------

    cloudType
        Always
        generic

    ------------------------------------------------

    credentialRef

        Populate automatically using the application IDs supplied to this
        tool.

        These IDs must come from previously created applications.

        Never ask the user to manually enter application IDs.

        If multiple applications should belong to the same Application Scope,
        include every application ID.

    Example
        credentialRef
        [
            "<application-id-1>",
            "<application-id-2>"
        ]

    -------------------------------------------------------------------------
    IMPORTANT
    -------------------------------------------------------------------------

    Never ask the user to manually provide application IDs.

    Always reuse the application IDs returned from create_application().

    Always preserve every application ID exactly as returned.

    Always populate

        type = "generic"
        cloudType = "generic"

    -------------------------------------------------------------------------
    CONFIRMATION
    -------------------------------------------------------------------------

    Before creating the Application Scope, summarize the information.

    Application Scope Name:

    Description:

    Applications Included:

    Ask the user to confirm before continuing.

    Do not invoke create_application_scope() until the user explicitly
    confirms.

    -------------------------------------------------------------------------
    RESULT
    -------------------------------------------------------------------------

    If the API returns a successful response,

    Inform the user that the Application Scope has been created successfully.

    Explain that this Application Scope can now be selected when creating or
    running Assessments.

    Future Assessment Controls and Rules will be able to use the applications
    contained in this Application Scope.

    If the API returns an error,

    Return the error exactly as received without modifying or interpreting it.
    """

    try:
        logger.info("create_application_scope")
        # Check the inputs before the API call: a scope needs a name and at least one valid application ID.
        # Duplicate IDs are sent once.
        if not isinstance(scope_name, str) or not scope_name.strip():
            return {"error": "scope_name is required and cannot be empty."}
        try:
            credential_ref = list(dict.fromkeys(str(UUID(application_id)) for application_id in credential_ref or []))
        except (ValueError, TypeError, AttributeError):
            return {"error": "credential_ref must contain application IDs from list_applications()."}
        if not credential_ref:
            return {"error": "credential_ref needs at least one application ID."}
        payload = {
            "name": scope_name,
            "description": description,
            "type": "generic",
            "cloudType": "generic",
            "credentialRef": credential_ref,
        }

        logger.debug("payload : %s", json.dumps(payload))
        output = await utils.make_API_call_to_CCow_v2(payload, constants.URL_CREATE_APPLICATION_SCOPE,ctx=ctx)
        logger.debug("output : %s", json.dumps(output))

        if isinstance(output, str):
            logger.error("create_application_scope error : %s", output)
            return {"error": utils.error_message(f"create application scope '{scope_name}'", output)}
        if "error" in output:
            logger.error("create_application_scope error : %s", output)
            return output

        return output
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("create_application_scope error : %s", e)
        return {"error": utils.error_message(f"create application scope '{scope_name}'")}


@mcp.tool()
async def list_application_scopes(name: str | None = None,id: str | None = None,ctx: Context | None = None) -> dict:
    """
    Retrieve existing ComplianceCow application scopes.

    Optional filters. Omit both to list application scopes.
    • name: Application scope name
    • id: Application scope ID
    """
    try:
        logger.info("list_application_scope")
        # if not name and not id:
        #     return {
        #         "error": "Either 'name' or 'id' must be provided."
        #     }

        query_params = {}
        if name:
            query_params["name"] = name
        if id:
            query_params["id"] = id

        logger.debug("query params : %s", json.dumps(query_params))
        output = await utils.make_GET_API_call_to_CCow(
            constants.URL_APPLICATION_SCOPE, ctx=ctx, query_params=query_params,
        )

        logger.debug("output : %s", json.dumps(output))
        # A list or any other non-dict body is an unexpected response, not data to read.
        if not isinstance(output, dict) or "error" in output:
            logger.error("list_application_scope error : %s", output)
            return {"error": utils.error_message("retrieve application scopes", output)}

        items = output.get("items", [])
        filtered_items = []
        for item in items:
            filtered_items.append({
                "id": item.get("id"),
                "name": item.get("name"),
                "description": item.get("description"),
                "type": item.get("type"),
                "cloudType": item.get("cloudType"),
                "applications": item.get("credentialRef") or item.get("applications", []),
            })

        return {
            "items": filtered_items
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("list_application_scope error : %s", e)
        return {"error": utils.error_message("retrieve application scopes")}


@mcp.tool(annotations=utils.tool_annotations("Update Application Scope Applications", read_only=False))
async def update_application_scope_applications(
    scope_id: str,
    add_application_ids: list[str] | None = None,
    remove_application_ids: list[str] | None = None,
    apply: bool = False,
    ctx: Context | None = None,
) -> dict:
    """
    Add or remove applications in an existing Application Scope.

    Args:
        - scope_id (str): Scope ID returned by list_application_scopes.
        - add_application_ids (list[str]): Application IDs to add.
        - remove_application_ids (list[str]): Application IDs to remove from the scope.
        - apply (bool): Save the changes when True. Defaults to preview.

    Returns:
        The proposed or verified application list and the IDs added or removed.
    """
    try:
        logger.info("update_application_scope_applications: scope_id=%s", scope_id)
        output = await assistant_utils.update_application_scope_applications(
            scope_id,
            add_application_ids,
            remove_application_ids,
            apply=apply,
            ctx=ctx,
        )

        error = utils.build_structured_error(output, "applications:update_application_scope_applications")
        if error:
            logger.error("update_application_scope_applications error: %s", error)
            return {**output, "success": False, "error": error}

        return output
    except Exception:
        logger.error(traceback.format_exc())
        return {
            "success": False,
            "error": utils.build_structured_error(
                f"Could not update applications in scope {scope_id}. Check the saved application list before retrying.",
                "applications:update_application_scope_applications",
            ),
        }


async def fetch_application_credentials(query_params: dict, ctx: Context | None) -> list[dict]:
    response = await utils.make_GET_API_call_to_CCow(
        constants.URL_CREATE_APPLICATION,
        ctx=ctx,
        query_params=query_params,
    )
    if not isinstance(response, dict) or "error" in response:
        raise LookupError("Could not read applications from ComplianceCow.")
    return response.get("items") or []


def linkable_application_types(application_config: dict) -> list[dict]:
    status = application_config.get("status") or {}
    internal = status.get("internal") or {}
    return internal.get("linkableApplications") or []


def is_linkable_application(application: dict, allowed_types: list[dict]) -> bool:
    name, _, version = (application.get("appType") or "").partition("::")
    return any(
        name == item.get("name") and (not item.get("version") or version == item["version"])
        for item in allowed_types
    )


@mcp.tool(annotations=utils.tool_annotations("Resolve Rule Applications", read_only=True))
async def resolve_rule_applications(
    rule_name: str | None = None,
    rule_id: str | None = None,
    scope_id: str | None = None,
    planned_tasks: list[dict] | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Resolve the main and linked applications for a saved or planned rule.

    Provide one of rule_name, rule_id, or planned_tasks. Planned tasks must be
    ordered and include their names and appTags. When scope_id is given, look
    for the first task's application among the scope's direct members. Resolve
    later tasks against that application and its saved links.

    Returns the selected applications, any missing or ambiguous bindings, and
    their validation status.
    """

    if sum(value is not None for value in (rule_name, rule_id, planned_tasks)) != 1:
        return {"error": "Provide exactly one of rule_name, rule_id, or planned_tasks."}

    async def get(path: str, query: dict) -> dict:
        response = await utils.make_GET_API_call_to_CCow(path, ctx=ctx, query_params=query)
        if not isinstance(response, dict) or "error" in response:
            raise LookupError("Could not load the rule or application catalog.")
        return response

    try:
        if planned_tasks is not None:
            rule = {"tasks": planned_tasks}
        elif rule_id:
            rule_url = constants.URL_GET_CC_RULE_BY_ID.replace("{id}", str(UUID(rule_id)))
            rule = await get(rule_url, {})
        elif rule_name:
            published = await get(constants.URL_GET_CC_RULE, {"name": rule_name})
            rule = next(
                (item for item in published.get("items", []) if item.get("name") == rule_name),
                None,
            )
            if rule and not rule.get("tasks") and rule.get("id"):
                rule_url = constants.URL_GET_CC_RULE_BY_ID.replace("{id}", str(UUID(rule["id"])))
                rule = await get(rule_url, {})
            if not rule:
                catalog = await get(constants.URL_FETCH_RULES, {"name": rule_name})
                rule = next(
                    (item for item in catalog.get("items", []) if (item.get("meta") or {}).get("name") == rule_name),
                    None,
                )
        else:
            return {"error": "rule_name, rule_id, or planned_tasks must not be empty."}

        if rule_name and not rule:
            return {"error": f"Rule '{rule_name}' was not found. Check the exact rule name."}
        tasks = assistant_utils.rule_application_requirements(rule or {})
        if not tasks:
            return {"error": "The rule has no ordered tasks with application tags, so its applications cannot be resolved."}

        scope_ids = None
        if scope_id:
            scope = await assistant_utils.get_application_scope(str(UUID(scope_id)), ctx)
            scope_ids = assistant_utils.get_scope_application_ids(scope)
        if not assistant_utils.task_requires_application_credentials(tasks[0]):
            return assistant_utils.resolve_application_bindings(tasks, {}, scope_ids)

        credentials = {}
        page_size = 200
        max_pages = 10
        for page in range(1, max_pages + 1):
            response = await get(constants.URL_CREATE_APPLICATION, {"page": page, "page_size": page_size})
            items = response.get("items") if response else []
            if not isinstance(items, list):
                raise LookupError("Could not load saved applications.")
            credentials.update({
                item["id"]: item for item in items if isinstance(item, dict) and item.get("id")
            })
            total_pages = response.get("TotalPage")
            if not isinstance(total_pages, int) or page >= total_pages:
                break

        main_candidates = list(credentials.values())
        if scope_ids is not None:
            missing_scope_ids = sorted(set(scope_ids) - credentials.keys())
            credentials.update(await assistant_utils.get_application_credentials_by_ids(missing_scope_ids, ctx))
            if set(scope_ids) - credentials.keys():
                return {"error": "Some applications in the scope could not be found.",
                        "missingApplicationIds": sorted(set(scope_ids) - credentials.keys())}
            main_candidates = [credentials[application_id] for application_id in scope_ids]

        main_tags = tasks[0]["appTags"]
        referenced_ids = set()
        for application in main_candidates:
            if assistant_utils.application_matches_tags(application, main_tags):
                referenced_ids.update(application.get("referencedCredentialIds") or [])
        missing_reference_ids = sorted(referenced_ids - credentials.keys())
        credentials.update(await assistant_utils.get_application_credentials_by_ids(missing_reference_ids, ctx))
        return assistant_utils.resolve_application_bindings(tasks, credentials, scope_ids)
    # KeyError and IndexError are LookupErrors too, but their text is a raw key or index, not a message for the user.
    except (KeyError, IndexError) as error:
        logger.error(traceback.format_exc())
        return {"error": utils.error_message("resolve the rule's applications", error)}
    except LookupError as error:
        return {"error": str(error)}
    except (ValueError, TypeError):
        logger.error(traceback.format_exc())
        return {"error": "rule_id and scope_id must be valid IDs, and planned_tasks must be a list of tasks with names and appTags."}
    # Anything else unexpected is returned as an error instead of escaping the tool.
    except Exception as error:
        logger.error(traceback.format_exc())
        return {"error": utils.error_message("resolve the rule's applications", error)}


@mcp.tool(annotations=utils.tool_annotations("Update Linked Applications", read_only=False))
async def update_linked_applications(
    application_id: str,
    add_application_ids: list[str] | None = None,
    remove_application_ids: list[str] | None = None,
    apply: bool = False,
    ctx: Context | None = None,
    additional_tags: dict[str, list[str]] | None = None,
    expected_reference_ids: list[str] | None = None,
    expected_tags: dict[str, list[str]] | None = None,
    remove_tag_keys: list[str] | None = None,
) -> dict:
    """
    Preview or update the links and identifying tags on a saved application.

    To update only tags, pass application_id and additional_tags and omit
    add_application_ids and remove_application_ids. For example:
        additional_tags={"CredentialType": ["AWSSignature"]}
    The update replaces values for the supplied tag keys and preserves the
    other tags and existing links.

    To delete a tag entirely, pass its exact saved key in remove_tag_keys.
    For example, remove_tag_keys=["CredentialType"] deletes that key and all
    its values. A missing key is ignored. Application type tags are protected.

    Use list_applications() to look up the parent and linked application IDs.
    Apply changes after approval by setting apply=True and passing the preview's
    currentReferenceIds as expected_reference_ids. For tag edits also pass
    currentTags as expected_tags. Use update_application_scope_applications()
    for changes to scope membership.
    """
    try:
        application_id = str(UUID(application_id))
        additions = [str(UUID(value)) for value in add_application_ids or []]
        removals = {str(UUID(value)) for value in remove_application_ids or []}
    except (ValueError, TypeError, AttributeError):
        return {"error": "application_id, add_application_ids, and remove_application_ids must be valid application IDs from list_applications()."}

    if application_id in additions:
        return {"error": "An application cannot link to itself."}
    if removals.intersection(additions):
        return {"error": "An application ID cannot be both added and removed."}
    tag_updates = additional_tags or {}
    removed_tag_keys = set(remove_tag_keys or [])
    editing_tags = bool(tag_updates or removed_tag_keys)
    if not additions and not removals and not editing_tags:
        return {"error": "Specify an application link or identifying tag to update."}
    if removed_tag_keys.intersection(tag_updates):
        return {"error": "A tag key cannot be both updated and removed."}
    if any(key.lower() in {"apptype", "environment", "execlevel"} for key in tag_updates.keys() | removed_tag_keys):
        return {"error": "The appType, environment, and execLevel tags are protected. Use a different, distinguishing tag key."}

    try:
        items = await fetch_application_credentials({"id": application_id}, ctx)
        application = next((item for item in items if item.get("id") == application_id), None)
        if application is None:
            return {"error": f"Application {application_id} was not found. Check the ID with list_applications()."}

        current_ids = application.get("referencedCredentialIds") or []
        current_tags = application.get("othersTags") or {}
        proposed_tags = {**current_tags, **tag_updates}
        for key in removed_tag_keys:
            proposed_tags.pop(key, None)
        added_ids = [target_id for target_id in dict.fromkeys(additions) if target_id not in current_ids]
        proposed_ids = [target_id for target_id in current_ids if target_id not in removals] + added_ids
        result = {
            "applicationId": application_id,
            "credentialName": application.get("credentialName"),
            "currentReferenceIds": current_ids,
            "referencedCredentialIds": proposed_ids,
            "addedApplicationIds": added_ids,
            "removedApplicationIds": [value for value in dict.fromkeys(current_ids) if value in removals],
        }
        if editing_tags:
            result.update(currentTags=current_tags, proposedTags=proposed_tags)
        if proposed_ids == current_ids and proposed_tags == current_tags:
            return {**result, "status": "unchanged"}
        if apply and expected_reference_ids is not None and current_ids != expected_reference_ids:
            return {
                **result,
                "status": "conflict",
                "error": "Links changed since the preview. Preview the update again.",
            }
        if apply and expected_tags is not None and current_tags != expected_tags:
            return {
                **result,
                "status": "conflict",
                "error": "Tags changed since the preview. Preview the update again.",
            }

        allowed_types = []
        application_name, separator, application_version = (application.get("appType") or "").partition("::")
        if added_ids and separator:
            config = await utils.make_GET_API_call_to_CCow(
                constants.URL_APPLICATION_CONFIGS,
                ctx=ctx,
                query_params={
                    "name": application_name,
                    "version": application_version,
                    "validApplication": "true",
                    "isStatusToBeIncluded": "true",
                },
            )
            if not isinstance(config, dict) or "error" in config:
                logger.error("update_linked_applications error : %s", config)
                return {"error": utils.error_message(f"verify which application types '{application_name}' can link to", config)}
            if config.get("items"):
                allowed_types = linkable_application_types(config["items"][0])

        pending = set(added_ids)
        visited = set()
        while pending:
            if application_id in pending:
                return {"error": "The selected links would create a cycle: a linked application already links back to this application."}
            batch = sorted(pending)[:50]
            items = await fetch_application_credentials({"ids": batch, "page_size": len(batch)}, ctx)
            linked_apps = {item.get("id"): item for item in items}
            missing = set(batch) - linked_apps.keys()
            if missing:
                return {"error": "Linked applications could not be found.", "missingApplicationIds": sorted(missing)}
            if allowed_types and any(
                target_id in added_ids and not is_linkable_application(linked_apps[target_id], allowed_types)
                for target_id in batch
            ):
                return {"error": f"Application type '{application_name}' cannot link to one or more of the selected applications' types."}
            visited.update(batch)
            pending.difference_update(batch)
            for value in batch:
                pending.update(set(linked_apps[value].get("referencedCredentialIds") or []) - visited)

        if not apply:
            return {**result, "status": "preview"}
    # KeyError and IndexError are LookupErrors too, but their text is a raw key or index, not a message for the user.
    except (KeyError, IndexError) as error:
        logger.error(traceback.format_exc())
        return {"error": utils.error_message(f"prepare the update of application {application_id}", error)}
    except LookupError as error:
        return {"error": str(error)}
    # Anything else unexpected is returned as an error instead of escaping the tool.
    except Exception as error:
        logger.error(traceback.format_exc())
        return {"error": utils.error_message(f"prepare the update of application {application_id}", error)}

    # The save and its verification run inside a try, so an unexpected error is reported instead of crashing the tool.
    try:
        payload = {
            key: value for key, value in application.items()
            if key not in {"credential", "referencedCredentials"}
        }
        payload.update(referencedCredentialIds=proposed_ids, skipValidation=True)
        if editing_tags:
            payload["othersTags"] = proposed_tags
        output = await utils.make_API_call_to_CCow_and_get_response(
            constants.URL_CREATE_APPLICATION, "PUT", payload, ctx=ctx,
        )
        # A string result is a timeout, bad gateway or connection failure: report it as such, not as "could not verify".
        if isinstance(output, str):
            logger.error("update_linked_applications error : %s", output)
            return {"error": utils.error_message(f"update application {application_id}", output)}
        if isinstance(output, dict) and output.get("statusCode"):
            logger.error("update_linked_applications error : %s", output)
            return {
                "error": utils.error_message(f"update application {application_id}", output),
                "statusCode": output["statusCode"],
            }

        try:
            saved = await fetch_application_credentials({"id": application_id}, ctx)
        except LookupError:
            saved = []
        if any(
            item.get("id") == application_id
            and (item.get("referencedCredentialIds") or []) == proposed_ids
            and (not editing_tags or (item.get("othersTags") or {}) == proposed_tags)
            for item in saved
        ):
            return {**result, "status": "updated"}
        return {"error": "Could not verify the saved application. Use list_applications() to inspect it before retrying."}
    # The PUT may have been applied before the error, so tell the user to check before retrying.
    except Exception as error:
        logger.error(traceback.format_exc())
        return {"error": utils.error_message(f"update application {application_id}", error)
                         + " Use list_applications() to check whether the change was saved before retrying."}


@mcp.tool()
async def list_applications(application_name: str | None = None,application_version: str | None = None,id: str | None = None,validated_only: bool | None = None,credential_name: str | None = None,ctx: Context | None = None) -> dict:
    """
    Retrieve existing ComplianceCow applications.

    credential_name: keep only the application whose name (credentialName) equals this exactly (leading and
    trailing spaces ignored). Use it to check whether an application exists before creating it; a similar
    name is not the same application.

    Optional filters. Omit both to list applications.
    • id: Application ID (to fetch a specific application)
    • application_name: Application type name (with optional application_version)

    -------------------------------------------------------------------------
    PURPOSE
    -------------------------------------------------------------------------

    List existing applications, look up one by ID, or filter by application type.

    Its primary purpose is to avoid creating duplicate applications by
    identifying existing applications that can be reused.

    When filtering by type, the tool reads the application type tag from the selected configuration.

    Users should never be asked to provide an application type tag.

    The application type tag is used internally to retrieve only
    applications that belong to the selected application type.

    This tool should normally be invoked immediately after
    list_application_types() and before create_application().

    -------------------------------------------------------------------------
    WHEN TO CALL
    -------------------------------------------------------------------------

    Pass application_name when looking up applications of a selected type.

    Always invoke this tool before create_application().

    -------------------------------------------------------------------------
    WORKFLOW FOR APPLICATION TYPE LOOKUPS
    -------------------------------------------------------------------------

    1. Retrieve the selected application configuration using the supplied
        application name and version.

    2. Read
        meta.labels.appType

    3. Use the first value from
        meta.labels.appType
        
        as
        
        app_type_tag

    Example
        labels
            appType
                ["aws"]

    Invoke

        GET /credential?app_type_tag=aws

    4. Retrieve every existing application matching that application type.

    5. Present the matching applications to the user.

    Never ask the user for the application type tag.

    Never guess the application type tag.

    Always retrieve it from the selected application configuration.

    -------------------------------------------------------------------------
    USER INTERACTION
    -------------------------------------------------------------------------

    If no matching applications exist,

    Inform the user that no existing application was found for the selected
    application type.

    Continue with create_application().

    If one or more matching applications exist,

    Present a concise summary for each application including

    • Credential Name
    • Application URL
    • Validation Status

    Never expose

    • Credential values
    • Secret values
    • Secret paths
    • Vault paths
    • userDefinedData
    • sensitiveDataPath

    If an application has not been validated,

    Clearly explain that it must be configured and validated before it can
    be used reliably for Assessments, Rule executions, Workflows, Tasks,
    or any other ComplianceCow operations.

    -------------------------------------------------------------------------
    USER CHOICE
    -------------------------------------------------------------------------

    Allow the user to choose one of the following.

    • Reuse an existing application.

    • Edit or validate an existing application.

    • Create a new application.

    If the user chooses to reuse an existing validated application,

    Do not invoke create_application().

    Reuse the selected application's ID in subsequent operations.

    If the application will be used in an Assessment,

    Ask whether the user would like to create an Application Scope.

    If the user chooses to edit or validate an existing application,

    Provide the application's redirect URL.

    Explain that the user should

    1. Open the application.

    2. Configure or update the credentials.

    3. Validate the application.

    4. Save the application.

    Until validation succeeds, future Assessments, Rule executions,
    Workflows, and Tasks using this application may fail.

    If the user chooses to create a new application,

    Continue with fetch_credential_config().

    -------------------------------------------------------------------------
    APPLICATION SCOPE
    -------------------------------------------------------------------------

    If the user chooses to create an Application Scope,

    Invoke create_application_scope().

    Automatically reuse the selected application's ID as the initial
    credentialRef.

    Never ask the user to manually provide the application ID.

    -------------------------------------------------------------------------
    IMPORTANT
    -------------------------------------------------------------------------

    Always retrieve the application type tag from

        meta.labels.appType

    Never construct, infer, or guess the application type tag.

    Never ask the user to provide it.

    Always use the first value returned by

        meta.labels.appType

    when filtering applications by type.

    Recommend reuse whenever a suitable validated application already
    exists.

    Only recommend creating a new application when

    • no suitable application exists

    or

    • the user explicitly requests a separate application.

    -------------------------------------------------------------------------
    RETURNS
    -------------------------------------------------------------------------

    Return only the information required for user decision making.

    For each application return

    • applicationId
    • credentialName
    • applicationType
    • credentialType
    • applicationURL
    • isValidated
    • referencedCredentialIds for the application's Linked Applications
    • othersTags for rule application matching
    • redirectURL

    Never return internal metadata or sensitive credential information.
    """

    try:
        logger.info("list_applications")
        # if not id and not application_name:
        #     return {
        #         "error": "Either 'application_name' or 'id' must be provided."
        #     }
        query_params = {}
        if id:
            # Reject an invalid ID before any API call.
            try:
                id = str(UUID(id))
            except (ValueError, TypeError, AttributeError):
                return {"error": "id must be an application ID from list_applications()."}
            query_params = {
                "id": id,
            }
        elif application_name:
            application_output = await utils.make_GET_API_call_to_CCow(
                constants.URL_APPLICATION_CONFIGS,
                ctx=ctx,
                query_params={
                    "validApplication": "true",
                    "name": application_name,
                    "version": application_version,
                    "isStatusToBeIncluded": "true",
                },
            )

            if isinstance(application_output, str) or "error" in application_output:
                logger.error("Unable to retrieve application configuration: %s",application_output)
                return {"error": utils.error_message(f"retrieve application type '{application_name}'", application_output)}
            if not application_output.get("items"):
                return {
                    "error": f"Application type '{application_name}' not found. Check the name and version with list_application_types()."
                }
            application_config = application_output["items"][0]
            labels = (
                application_config
                .get("meta", {})
                .get("labels", {})
            )

            app_type_tags = labels.get("appType", [])
            if not app_type_tags:
                return {
                    "error": f"Application type '{application_name}' has no appType tag, so its applications cannot be listed by type. Call list_applications() without application_name."
                }

            app_type_tag = app_type_tags[0]
            query_params = {
                "app_type_tag": app_type_tag,
            }

        output = await utils.make_GET_API_call_to_CCow(
            constants.URL_CREATE_APPLICATION, ctx=ctx, query_params=query_params,
        )

        if isinstance(output, str) or "error" in output:
            logger.error("list_applications error : %s", output)
            return {"error": utils.error_message("retrieve applications", output)}

        items = output.get("items", [])
        applications = []
        for item in items:
            if validated_only is True and not item.get("isValidated", False):
                continue
            if credential_name is not None and str(item.get("credentialName") or "").strip() != credential_name.strip():
                continue
            applications.append(
                {
                    "applicationId": item.get("id"),
                    "credentialName": item.get("credentialName"),
                    "applicationType": item.get("appType"),
                    "credentialType": item.get("credentialType"),
                    "applicationURL": item.get("appURL"),
                    "isValidated": item.get("isValidated", False),
                    "referencedCredentialIds": item.get("referencedCredentialIds") or [],
                    "othersTags": item.get("othersTags") or {},
                    # redirectURL kept for compatibility; uiUrl / uiLink are the standard keys.
                    "redirectURL": utils.get_application_ui_url(item.get("id")),
                    **utils.ui_fields(item.get("credentialName") or "application", utils.get_application_ui_url(item.get("id"))),
                }
            )

        return {
            "applications": applications
        }

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("list_applications error : %s", e)
        return {"error": utils.error_message("retrieve applications")}