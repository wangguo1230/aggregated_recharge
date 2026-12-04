"""接码卡密映射、监听轮次与去重观测模型。"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, Index, Integer, String, Text, Uuid, func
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


class SmsReceiveRoundModel(Base):
    """一次监听的服务端事实；不依赖卡密外键，重发、删除后仍保留累计记录。"""

    __tablename__ = "sms_receive_rounds"
    __table_args__ = (
        CheckConstraint("source IN ('listen', 'legacy')", name="ck_sms_round_source"),
        CheckConstraint("outcome IN ('pending', 'code', 'sms', 'timeout', 'error', 'cancelled')", name="ck_sms_round_outcome"),
        CheckConstraint("poll_count >= 0 AND error_count >= 0 AND error_count <= poll_count", name="ck_sms_round_counts"),
        Index("ix_sms_round_phone_created", "phone", "created_at"),
        Index("ix_sms_round_created", "created_at"),
        Index("ix_sms_round_pending_expiry", "outcome", "expires_at"),
    )

    id: Mapped[UUID] = mapped_column(Uuid, primary_key=True)
    mapping_id: Mapped[int] = mapped_column(Integer)
    phone: Mapped[str] = mapped_column(String(40))
    external_code_hash: Mapped[str] = mapped_column(String(64))
    source: Mapped[str] = mapped_column(String(8), default="listen")
    outcome: Mapped[str] = mapped_column(String(12), default="pending")
    poll_count: Mapped[int] = mapped_column(Integer, default=0)
    error_count: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str] = mapped_column(String(64), default="")
    # pending 时标记收到过新普通短信，结束后用于同轮次结果重放。
    result_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_poll_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SmsReceiptModel(Base):
    """按号码与正文 HMAC 去重的观测，仅保存指纹，不存正文、验证码或供应商 URL。"""

    __tablename__ = "sms_receipts"
    __table_args__ = (
        CheckConstraint("kind IN ('code', 'sms')", name="ck_sms_receipt_kind"),
        Index("ix_sms_receipt_created", "created_at"),
    )

    phone: Mapped[str] = mapped_column(String(40), primary_key=True)
    content_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(4))
    first_round_id: Mapped[UUID] = mapped_column(Uuid)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
