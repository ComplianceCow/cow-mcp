from pydantic import BaseModel
from typing import List, Optional


class BulkUseCaseSessionVO(BaseModel):
    index: int = 0
    session_id: Optional[str] = ""
    session_type: Optional[str] = ""
    chatUrl: Optional[str] = ""
    # Standard link keys shared by all tools: raw URL + ready-made markdown link.
    uiUrl: Optional[str] = ""
    uiLink: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }


class BulkUseCaseFailureVO(BaseModel):
    index: int = 0
    error: Optional[str] = ""

    model_config = {
        "extra": "ignore"
    }


class BulkUseCaseSessionsResponseVO(BaseModel):
    total: int = 0
    created: List[BulkUseCaseSessionVO] = []
    failed: List[BulkUseCaseFailureVO] = []
    error: Optional[str] = None

    model_config = {
        "extra": "ignore"
    }
