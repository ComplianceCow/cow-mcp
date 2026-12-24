import traceback

from constants import constants
from fastmcp import Context
from mcptypes import playbook_tool_types as playbook_vo
from mcpconfig.config import mcp
from utils import utils
from utils.debug import logger


@mcp.tool()
async def playbook_bulk_create_usecase_sessions(
    usecases: list[dict],
    ctx: Context | None = None
) -> playbook_vo.BulkUseCaseSessionsResponseVO | dict:
    """
    Start the implementation of many compliance use cases at once from a CSV, creating one orchestrator chat session per row.

    Use this when the user gives a CSV (or table) of use cases to implement in bulk. Each row becomes one use case with its own chat session,
    where it is matched, designed and implemented. This call only creates the sessions and returns their chat links. The rows are sent to the
    API exactly as given: the tool does not map, rename or validate columns.

    Args:
        usecases (list[dict]): One object per CSV row, in order, passed through unchanged. The API reads these keys from each row:
            - description (str): What to check or achieve. Required by the API for every row.
            - datasource (str, optional): The system(s) the check reads.
            - remediation (str, optional): What to do when the check fails.
          The CSV may use any column names; if they differ, rename them to these keys before calling and put any other useful column into
          description. At most 100 rows per call (the API rejects more): split a longer file into batches.

    Returns:
        BulkUseCaseSessionsResponseVO containing:
            - total (int): Number of use cases sent.
            - created (list): One entry per session started, with index (the row's position, from 0), session_id, session_type and chatUrl.
              Show the user each uiLink (a ready-made markdown link, copy it verbatim) next to its use case.
            - failed (list): Rows whose session could not be started (index, error). The others are still created; report both and offer to
              retry only the failed rows.
        On a rejected request (for example a row without a description) the API's error is returned instead.
    """
    try:
        logger.info("playbook_bulk_create_usecase_sessions: \n")

        output = await utils.make_API_call_to_CCow_and_get_response(constants.URL_ORCHESTRATOR_BULK_USECASES, "POST", usecases, ctx=ctx)
        err = utils.handle_error_response(output, "playbook_bulk_create_usecase_sessions")
        if err:
            return err

        result = playbook_vo.BulkUseCaseSessionsResponseVO(**output)
        for session in result.created:
            # chatUrl is kept for compatibility; uiUrl / uiLink are the standard keys every tool uses.
            session.chatUrl = utils.get_chat_ui_url(session.session_id, session.session_type)
            session.uiUrl = session.chatUrl
            session.uiLink = utils.markdown_link(f"Use case {session.index + 1}", session.chatUrl)
        return result

    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("playbook_bulk_create_usecase_sessions error: {}\n".format(e))
        return playbook_vo.BulkUseCaseSessionsResponseVO(error=utils.error_message("create the use case sessions", e))
