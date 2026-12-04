"""接码兑换码与加密号码资源的映射模型。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class SmsCardMappingModel(Base):
    __tablename__ = "sms_card_mappings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)

    # 对客户暴露的兑换码：display 带分隔符（前缀 SM），norm 为归一化唯一键。
    external_code: Mapped[str] = mapped_column(String(64), default="")
    external_code_norm: Mapped[str] = mapped_column(String(64), unique=True, index=True)

    # 真实接码卡密（手机号----查询URL）：整串加密，fingerprint 用于去重。
    real_card_encrypted: Mapped[str] = mapped_column(Text, default="")
    real_card_fingerprint: Mapped[str] = mapped_column(String(80), default="", index=True)

    # 手机号明文存储：需展示给客户并支持管理端检索；查询 URL 仅在加密串中、不单独落明文。
    phone: Mapped[str] = mapped_column(String(40), default="", index=True)

    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    note: Mapped[str] = mapped_column(String(255), default="")

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, server_default=func.now(), onupdate=func.now()
    )
