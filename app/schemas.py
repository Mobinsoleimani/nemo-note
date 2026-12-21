from typing import Dict, List, Optional

from pydantic import BaseModel


# ------------------------------------------------------------- legacy API ---
class TokenConfidence(BaseModel):
    token: str
    confidence: float = 0.0
    timestamp: float = 0.0


class SrResponse(BaseModel):
    """Response of the legacy synchronous POST /recognize endpoint."""

    text: str
    confidence: float = 0.0
    latency_ms: float
    duration_sec: float
    rtf: float
    tokens: List[TokenConfidence] = []


# ------------------------------------------------------------------ common ---
class HealthResponse(BaseModel):
    status: str
    model_loaded: bool


class AppConfigResponse(BaseModel):
    max_upload_mb: int
    supported_extensions: List[str]
    window_seconds: float
    threads: int


# -------------------------------------------------------------------- jobs ---
class JobResponse(BaseModel):
    id: str
    filename: str
    size_bytes: int
    status: str
    stage: str
    stage_label: str = ""
    progress: float
    error: Optional[str] = None
    created_at: float
    finished_at: Optional[float] = None
    duration_sec: Optional[float] = None
    process_sec: Optional[float] = None
    rtf: Optional[float] = None
    window_count: Optional[int] = None
    files: Dict[str, str] = {}
    preview: str = ""


class JobSummary(BaseModel):
    id: str
    filename: str
    size_bytes: int
    status: str
    stage: str
    stage_label: str = ""
    progress: float
    error: Optional[str] = None
    created_at: float
    finished_at: Optional[float] = None
    duration_sec: Optional[float] = None


class JobListResponse(BaseModel):
    jobs: List[JobSummary]


class NotesRequest(BaseModel):
    """Study-notes generation: basic=true skips the optional LLM layer."""

    basic: bool = False


class NotesEditedRequest(BaseModel):
    """User-edited structured notes (validated server-side)."""

    notes: dict