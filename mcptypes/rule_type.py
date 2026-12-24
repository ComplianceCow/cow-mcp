import dataclasses
from dataclasses import MISSING, asdict, dataclass, fields, is_dataclass
from datetime import datetime
from typing import Any, Dict, List, get_type_hints,Optional
from pydantic import BaseModel


def _to_dict(obj: Any) -> Any:
    """Recursively turn dataclasses/lists/primitives into plain dicts/lists."""
    if is_dataclass(obj):
        return {k: _to_dict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, list):
        return [_to_dict(item) for item in obj]
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    if isinstance(obj, datetime):
        return obj.isoformat()
    return obj


def _from_dict(cls: type, data: Any) -> Any:
    """Recursively reconstruct dataclasses from plain dicts/lists."""
    if data is None:
        return data
    if cls == datetime:
        return datetime.fromisoformat(data)
    if getattr(cls, "__origin__", None) == list:
        element_type = cls.__args__[0]
        return [_from_dict(element_type, item) for item in data]
    if getattr(cls, "__origin__", None) == dict:
        return data  # dict[str, Any] -> already plain dict
    if is_dataclass(cls):
        kwargs = {}
        type_hints = get_type_hints(cls)
        for f in fields(cls):
            # Handle missing fields properly
            if f.name in data:
                value = data[f.name]
            elif f.default is not MISSING:
                # Use the default value if field is missing
                value = f.default
            elif f.default_factory is not MISSING:
                # Use the default factory if available
                value = f.default_factory()
            else:
                # Set sensible defaults for required fields that are missing
                field_type = type_hints.get(f.name, str)
                if field_type == bool:
                    value = False
                elif field_type == int:
                    value = 0
                elif field_type == str:
                    value = ""
                elif field_type == list or getattr(field_type, "__origin__", None) == list:
                    value = []
                elif field_type == dict or getattr(field_type, "__origin__", None) == dict:
                    value = {}
                else:
                    value = None

            kwargs[f.name] = _from_dict(type_hints.get(f.name, type(value)), value)
        return cls(**kwargs)
    # primitive type
    return data


@dataclass
class TaskInputVO:
    name: str
    description: str
    dataType: str
    defaultValue: str
    showField: bool
    required: bool
    allowUserValues: bool = True
    allowedValues: list[Any] = None
    templateFile: str = ""
    format: str = ""

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskInputVO":
        return _from_dict(cls, data)


@dataclass
class TaskOutputVO:
    name: str
    description: str
    dataType: str

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskOutputVO":
        return _from_dict(cls, data)


@dataclass
class TaskVO:
    name: str
    displayName: str
    version: str
    description: str
    type: str
    tags: list[str]
    applicationType: str
    inputs: list[TaskInputVO]
    outputs: list[TaskOutputVO]
    appTags: dict[str, list[str]]
    readmeData: str

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "TaskVO":
        return _from_dict(cls, data)

        
class SimplifiedRuleVO(BaseModel):
    
    name: Optional[str] = ""
    purpose: Optional[str] = ""
    description: Optional[str] = ""
    readmeData: Optional[str] = ""
    catalog: Optional[str] = ""
    # Standard link keys (same names in every tool): filled from `catalog` by utils.rule so a rule that
    # is reused can always be shown to the user as a hyperlink.
    uiUrl: Optional[str] = ""
    uiLink: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }

class SimplifiedRulesAndTasksSuggestionVO(BaseModel):
    name: Optional[str] = ""
    purpose: Optional[str] = ""
    description: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }

class SimplifiedRuleListVO(BaseModel):
    rules: Optional[list[SimplifiedRuleVO]] = None

class AssessmentVO(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    categoryName: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }

class AssessmentListVO(BaseModel):
    assessments: Optional[list[AssessmentVO]] = None
    error: Optional[str] = ""

class AssessmentControlVO(BaseModel):
    id: Optional[str] = ""
    name: Optional[str] = ""
    alias: Optional[str] = ""
    ruleId: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }

class CVERemediationVO(BaseModel):
    type: str
    action: str

class CVEEntryVO(BaseModel):
    id: str
    alias: str
    component: str
    severity: str
    cvss_score: float
    description: str
    impact: list[str]
    affected_versions: list[str]
    remediation: list[CVERemediationVO]

