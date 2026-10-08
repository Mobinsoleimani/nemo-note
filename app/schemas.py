from typing import List
from pydantic import BaseModel


class TokenConfidence(BaseModel):
    token: str
    confidence: float


class SrResponse(BaseModel):
    text: str
    confidence: float
    latency_ms: float
    duration_sec: float
    rtf: float
    tokens: List[TokenConfidence] = []


class HealthResponse(BaseModel):
    status: str
    model_loaded: bool