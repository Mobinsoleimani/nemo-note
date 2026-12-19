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
    notebooklm_mode: str


class NlmStatusResponse(BaseModel):
    cli_found: bool
    authenticated: bool
    mode: str
    detail: str = ""


# -------------------------------------------------------------------- jobs ---
class JobNlm(BaseModel):
    state: str
    message: str = ""
    notebook_id: Optional[str] = None
    source_id: Optional[str] = None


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
    nlm: JobNlm = JobNlm(state="pending")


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


class NotesResponse(BaseModel):
    ok: bool
    message: str
    note: str = ""


# ---------------------------------------------------- NotebookLM management ---
class LoginRequest(BaseModel):
    """Optional Gmail address. Validated for format only — never stored or sent."""

    email: str = ""


class NotebookCreateRequest(BaseModel):
    title: str


class UseNotebookRequest(BaseModel):
    notebook_id: str


class NlmSettingsRequest(BaseModel):
    mode: Optional[str] = None          # "auto" | "source" | "off"
    notebook_id: Optional[str] = None   # "" clears the selection