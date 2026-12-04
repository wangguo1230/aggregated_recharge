"""接码客户与管理接口的请求体。"""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class MappingStatusRequest(BaseModel):
    status: str = Field(..., pattern="^(active|disabled)$")


class BatchMappingRequest(BaseModel):
    # 批量操作：启用/停用/删除一组接码卡密映射。
    ids: list[int] = Field(..., max_length=1000)
    action: str = Field(..., pattern="^(enable|disable|delete)$")


class LookupMappingsRequest(BaseModel):
    # 批量兑换码，反查其对应的接码原始卡密。
    external_codes: list[str] = Field(..., alias="externalCodes", max_length=500)

    model_config = {"populate_by_name": True}


class SmsVerifyRequest(BaseModel):
    # 接码兑换码（外部码），校验后返回手机号。
    card_code: str = Field(..., alias="cardCode", min_length=1, max_length=64)

    model_config = {"populate_by_name": True}


class SmsFetchRequest(BaseModel):
    # 接码兑换码（外部码），后端解析真实卡取查询 URL 拉取短信。
    card_code: str = Field(..., alias="cardCode", min_length=1, max_length=64)
    round_id: UUID | None = Field(None, alias="roundId")

    model_config = {"populate_by_name": True}


class SmsFinishRoundRequest(BaseModel):
    card_code: str = Field(..., alias="cardCode", min_length=1, max_length=64)
    round_id: UUID = Field(..., alias="roundId")
    reason: Literal["cancelled", "timeout"] = "cancelled"

    model_config = {"populate_by_name": True}


class SmsImportMappingsRequest(BaseModel):
    # 真实接码卡密列表，每条形如 手机号----查询URL；系统为每条生成兑换码。
    real_cards: list[str] = Field(..., alias="realCards", max_length=500)
    note: str = Field("", max_length=255)

    model_config = {"populate_by_name": True}
