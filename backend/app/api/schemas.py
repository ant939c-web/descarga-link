from __future__ import annotations

from pydantic import BaseModel, Field


class AnalyzeIn(BaseModel):
    url: str = Field(min_length=4, max_length=4096)


class BatchAnalyzeIn(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=10)


class DownloadIn(BaseModel):
    token: str = Field(min_length=8, max_length=64, pattern=r"^[a-f0-9]+$")
    option_id: str = Field(min_length=1, max_length=16, pattern=r"^[a-z0-9]+$")
    gate_id: str | None = Field(default=None, max_length=32, pattern=r"^[a-f0-9]+$")


class GateIn(BaseModel):
    token: str = Field(min_length=8, max_length=64, pattern=r"^[a-f0-9]+$")
    option_id: str = Field(min_length=1, max_length=16, pattern=r"^[a-z0-9]+$")


class RestoreIn(BaseModel):
    code: str = Field(min_length=12, max_length=32)


class AdminLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class UserPatch(BaseModel):
    plan: str | None = Field(default=None, pattern=r"^(free|premium)$")
    blocked: bool | None = None
    note: str | None = Field(default=None, max_length=255)


class AdapterPatch(BaseModel):
    enabled: bool | None = None


class VerifyIn(BaseModel):
    url: str = Field(min_length=4, max_length=4096)


class BlockIn(BaseModel):
    ip: str = Field(min_length=3, max_length=64)
    reason: str | None = Field(default=None, max_length=255)
    minutes: int | None = Field(default=None, ge=1, le=525600)


class CheckoutIn(BaseModel):
    provider: str | None = Field(default=None, pattern=r"^(paypal|paddle|stripe)$")


class LicenseIn(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_-]{32,64}$")
    code: str | None = Field(default=None, max_length=40)
    device_name: str | None = Field(default=None, max_length=40)
