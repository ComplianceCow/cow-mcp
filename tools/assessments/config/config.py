import traceback
from typing import List
from typing import Tuple

from utils import utils
from utils.debug import logger
from mcpconfig.config import mcp
from constants import constants
from mcptypes import assessment_config_tool_types as vo
from fastmcp import Context

@mcp.tool()
async def list_all_assessment_categories(ctx: Context | None = None) -> vo.CategoryListVO:
    """
        Get all assessment categories
        
        Returns:
            - categories (list[Category]): A list of category objects, where each category includes:
                - id (str): Unique identifier of the assessment category.
                - name (str): Name of the category.
            - error (Optional[str]): An error message if any issues occurred during retrieval.

    """
    try:
        logger.info("get_all_assessment_categories: \n")

        output=await utils.make_GET_API_call_to_CCow(constants.URL_ASSESSMENT_CATEGORIES, ctx)
        
        if isinstance(output, str) or  "error" in output:
            logger.error("list_all_assessment_categories error: {}\n".format(output))
            return vo.CategoryListVO(error=utils.error_message("list the assessment categories", output))
        
        # if isinstance(output, str):
        #     return output

        category_list: list[vo.CategoryVO] = []
        for item in output:
            if "name" in item:
                category_list.append(vo.CategoryVO(id=item["id"],name=item["name"]))
        
        logger.debug("categories: {}\n".format(category_list))
        return vo.CategoryListVO(categories=category_list)
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("list_all_assessment_categories error: {}\n".format(e))
        return vo.CategoryListVO(error=utils.error_message("list the assessment categories", e))

@mcp.tool()
async def list_all_assessments(categoryId: str = "", categoryName: str = "", assessmentName: str = "", ctx: Context | None = None) -> vo.AssessmentListVO:
    """
        Get all assessments
        Args:
        categoryId: assessment category id (Optional)
        categoryName: assessment category name (Optional)
        assessmentName: assessment name (Optional)
        Returns:
            - assessments (list[Assessments]): A list of assessments objects, where each assessment includes:
                - id (str): Unique identifier of the assessment.
                - name (str): Name of the assessment.
                - categoryName (str): Name of the category.
            - error (Optional[str]): An error message if any issues occurred during retrieval.
    """
    try:
        logger.info("get_all_assessments: \n")

        logger.debug("payload: {} {}\n".format(categoryId, categoryName))

        output=await utils.make_GET_API_call_to_CCow(constants.URL_PLANS+"?fields=basic&category_id="+categoryId+"&category_name_contains="+categoryName+"&name_contains="+assessmentName, ctx)
        if isinstance(output, str) or  "error" in output:
            logger.error("list_assessments error: {}\n".format(output))
            return vo.AssessmentListVO(error=utils.error_message("list the assessments", output))
                    
        assessments: list[vo.AssessmentVO]=[]
        for item in output["items"]:
            if "name" in item and "categoryName" in item:
                assessments.append(vo.AssessmentVO(id=item["id"],name=item["name"],categoryName=item["categoryName"]))
        
        logger.debug("assessments: {}\n".format(assessments))

        return vo.AssessmentListVO(assessments=assessments)
    except Exception as e:
        logger.error(traceback.format_exc())
        logger.error("list_assessments error: {}\n".format(e))
        return vo.AssessmentListVO(error=utils.error_message("list the assessments", e))