from pydantic import BaseModel, Field
from mcptypes.error_type import StructuredError
from typing import List, Optional
from enum import Enum
    

class WorkflowEventCategoryItemVO(BaseModel):
    type: Optional[str] = ""
    displayable: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowEventCategoryListVO(BaseModel):
    eventCategories: Optional[list[WorkflowEventCategoryItemVO]] = None
    error: Optional[str] = ""


class WorkflowActivityCategoryItemVO(BaseModel):
    displayable: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowActivityCategoryListVO(BaseModel):
    activityCategories: Optional[list[WorkflowActivityCategoryItemVO]] = None
    error: Optional[str] = ""

    
class WorkflowConditionCategoryItemVO(BaseModel):
    displayable: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowConditionCategoryListVO(BaseModel):
    conditionCategories: Optional[list[WorkflowConditionCategoryItemVO]] = None
    error: Optional[str] = ""

class WorkflowInputsVO(BaseModel):
    name: Optional[str] = ""
    desc: Optional[str] = ""
    type: Optional[str] = ""
    options: Optional[str] = ""
    optional: Optional[bool] = False
    resource: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowOutputsVO(BaseModel):
    name: Optional[str] = ""
    desc: Optional[str] = ""
    type: Optional[str] = ""
    possible_values: Optional[list[str]] = None
    isPrimaryOutcome: Optional[bool] = False
    model_config = {
        "extra": "ignore"
    }

class WorkflowPayloadVO(BaseModel):
    name: Optional[str] = ""
    desc: Optional[str] = ""
    type: Optional[str] = ""
    possible_values: Optional[list[str]] = None
    model_config = {
        "extra": "ignore"
    }

class WorkflowEventVO(BaseModel):
    id: Optional[str] = ""
    categoryId: Optional[str] = ""
    desc: Optional[str] = ""
    displayable: Optional[str] = ""
    payload: Optional[list[WorkflowPayloadVO]] = None
    status: Optional[str] = ""
    type: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowEventListVO(BaseModel):
    systemEvents: Optional[list[WorkflowEventVO]] = None
    customEvents: Optional[list[WorkflowEventVO]] = None
    error: Optional[str] = ""


class WorkflowActivityVO(BaseModel):
    id: Optional[str] = ""
    categoryId: Optional[str] = ""
    desc: Optional[str] = ""
    displayable: Optional[str] = ""
    name: Optional[str] = ""
    inputs: Optional[list[WorkflowInputsVO]] = None
    outputs: Optional[list[WorkflowOutputsVO]] = None
    status: Optional[str] = ""
    tags: Optional[dict[str, list[str]]] = None
    model_config = {
        "extra": "ignore"
    }

class WorkflowActivityListVO(BaseModel):
    activities: Optional[list[WorkflowActivityVO]] = None
    error: Optional[str] = ""

class WorkflowConditionVO(BaseModel):
    id: Optional[str] = ""
    categoryId: Optional[str] = ""
    desc: Optional[str] = ""
    name: Optional[str] = ""
    displayable: Optional[str] = ""
    inputs: Optional[list[WorkflowInputsVO]] = None
    outputs: Optional[list[WorkflowOutputsVO]] = None
    status: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowConditionListVO(BaseModel):
    conditions: Optional[list[WorkflowConditionVO]] = None
    error: Optional[str] = ""

class WorkflowTaskInputsVO(BaseModel):
    name: Optional[str] = ""
    description: Optional[str] = ""
    dataType: Optional[str] = ""
    required: Optional[bool] = False
    model_config = {
        "extra": "ignore"
    }

class WorkflowTaskOutputsVO(BaseModel):
    name: Optional[str] = ""
    description: Optional[str] = ""
    dataType: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowTaskVO(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    displayable: Optional[str] = ""
    description: Optional[str] = ""
    inputs: Optional[list[WorkflowTaskInputsVO]] = None
    outputs: Optional[list[WorkflowTaskOutputsVO]] = None
    model_config = {
        "extra": "ignore"
    }

class WorkflowTaskListVO(BaseModel):
    tasks: Optional[list[WorkflowTaskVO]] = None
    error: Optional[str] = ""

class WorkflowRuleInputsVO(BaseModel):
    name: Optional[str] = ""
    description: Optional[str] = ""
    type: Optional[str] = ""
    isrequired: Optional[bool] = False
    format: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowRuleOutputsVO(BaseModel):
    name: Optional[str] = ""
    description: Optional[str] = ""
    type: Optional[str] = ""
    format: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowRuleVO(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    description: Optional[str] = ""
    ruleInputs: Optional[list[WorkflowRuleInputsVO]] = None
    ruleOutputs: Optional[list[WorkflowRuleOutputsVO]] = None
    appScopeName: Optional[str] = ""
    model_config = {
        "extra": "ignore"
    }

class WorkflowRuleListVO(BaseModel):
    rules: Optional[list[WorkflowRuleVO]] = None
    error: Optional[StructuredError | str] = ""

class WorkflowPredefinedVariableVO(BaseModel):
    id: Optional[str] = ""
    type: Optional[str] = ""
    name: Optional[str] = ""
    desc: Optional[str] = ""

class WorkflowPredefinedVariableListVO(BaseModel):
    items: Optional[list[WorkflowPredefinedVariableVO]] = None
    error: Optional[str] = ""

class EventPayloadTypeEnum(str, Enum):
    Text = "Text"
    MultilineText = "MultilineText"
    TextArray = "TextArray"
    DynamicTextArray = "DynamicTextArray"
    Number = "Number"
    File = "File"
    Boolean = "Boolean"
    Json = "Json"

class WorkflowCustomEventPayloadVO(BaseModel):
    name: str
    desc: str
    type: EventPayloadTypeEnum
    model_config = {
        "extra": "ignore"
    }

class WorkflowCustomEventCreateVO(BaseModel):
    displayable: str
    desc: str
    categoryId: str
    payload: list[WorkflowCustomEventPayloadVO]
    type: str = "CUSTOM_EVENT"
    model_config = {
        "extra": "ignore"
    }

class TaskReadmeResponseVO(BaseModel):
    readmeText: Optional[str] = ""
    taskName: Optional[str] = ""
    error: Optional[str] = ""

class RuleReadmeResponseVO(BaseModel):
    readmeText: Optional[str] = ""
    ruleName: Optional[str] = ""
    error: Optional[str] = ""
    
class WorkflowConfigVO(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    error: Optional[str] = ""
    
class WorkflowInanceVO(BaseModel):
    id: Optional[str] = ""
    error: Optional[str] = ""