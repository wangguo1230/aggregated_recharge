"""手机接码 API：客户短信查询与管理员卡密管理。"""

from __future__ import annotations

import csv
import hmac
import io
import logging
import re
from typing import Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .codes import generate_external_code, normalize_external_code
from .crypto import AskWhyCryptoError, FernetSecretCipher, fingerprint
from .db import get_db_session, init_askwhy_db
from .models import SmsCardMappingModel
from .schemas import (
    BatchMappingRequest,
    LookupMappingsRequest,
    MappingStatusRequest,
    SmsFetchRequest,
    SmsFinishRoundRequest,
    SmsImportMappingsRequest,
    SmsVerifyRequest,
)
from .settings import load_askwhy_settings
from .sms_import import parse_import_cards
from .sms_client import SmsApiError, fetch_sms_text, parse_sms, split_card, validate_query_url
from .sms_statistics import SmsRoundError, begin_round, cancel_active_rounds, code_hash, finish_round, number_statistics, record_poll

logger = logging.getLogger(__name__)


def _fail(message: str) -> dict:
    return {"ok": False, "message": message}


def create_app() -> FastAPI:
    settings = load_askwhy_settings()
    init_askwhy_db()

    app = FastAPI(title="10666 手机接码", version="1.0.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_allow_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    cipher = FernetSecretCipher(settings.secret_key)

    def require_admin(authorization: str = Header("")) -> None:
        if not settings.admin_token:
            raise HTTPException(status_code=503, detail="未配置 ASKWHY_ADMIN_TOKEN，管理接口不可用")
        provided = authorization[7:].strip() if authorization.lower().startswith("bearer ") else authorization.strip()
        if not provided or not hmac.compare_digest(provided, settings.admin_token):
            raise HTTPException(status_code=401, detail="管理员口令无效")

    @app.get("/api/sms/health")
    def health() -> dict:
        return {"ok": True, "service": "sms"}

    @app.post("/api/sms/admin/session", dependencies=[Depends(require_admin)])
    def admin_session() -> dict:
        return {"ok": True}

    # ==================== 接码（短信）====================
    def resolve_sms_mapping(session: Session, external_input: str) -> SmsCardMappingModel | None:
        norm = normalize_external_code(external_input)
        if not norm:
            return None
        return (
            session.query(SmsCardMappingModel)
            .filter(
                SmsCardMappingModel.external_code_norm == norm,
                SmsCardMappingModel.status == "active",
            )
            .first()
        )

    @app.post("/api/sms/card/verify")
    def sms_verify(payload: SmsVerifyRequest, session: Session = Depends(get_db_session)) -> dict:
        mapping = resolve_sms_mapping(session, payload.card_code)
        if mapping is None:
            return _fail("兑换码不存在或不可用")
        # 只回兑换码与手机号，绝不暴露查询 URL。
        return {
            "ok": True,
            "card": {"code": mapping.external_code, "phone": mapping.phone},
        }

    @app.post("/api/sms/fetch")
    def sms_fetch(payload: SmsFetchRequest, session: Session = Depends(get_db_session)) -> dict:
        mapping = resolve_sms_mapping(session, payload.card_code)
        if mapping is None:
            if payload.round_id:
                try:
                    finish_round(session, payload.round_id, external_code_hash=code_hash(payload.card_code, settings.secret_key), reason="cancelled")
                except SmsRoundError:
                    pass
            return _fail("兑换码不存在或不可用")
        try:
            real_card = cipher.decrypt(mapping.real_card_encrypted)
        except AskWhyCryptoError as exc:
            return _fail(str(exc))
        _, url = split_card(real_card)
        if not url:
            return _fail("接码卡密格式异常（缺少查询地址）")
        mapping_id, phone = mapping.id, mapping.phone
        try:
            selected_round = begin_round(
                session, mapping_id=mapping_id, phone=phone,
                external_code_hash=code_hash(payload.card_code, settings.secret_key), round_id=payload.round_id,
            )
        except SmsRoundError as exc:
            return _fail(str(exc))
        # begin_round 已提交短事务；出站请求期间不占用数据库连接。
        try:
            text = fetch_sms_text(
                url,
                proxy=settings.request_proxy,
                timeout=settings.request_timeout_seconds,
                retry_attempts=settings.request_retry_attempts,
            )
            parsed = parse_sms(text, supplier_url=url)
        except SmsApiError as exc:
            observation = record_poll(
                session, selected_round, secret=settings.secret_key, error_code=exc.code,
                retryable_error=exc.code == "SUPPLIER_BAD_RESPONSE",
            )
            return {
                **_fail(str(exc)), "errorCode": exc.code,
                "retryable": exc.code == "SUPPLIER_BAD_RESPONSE" and observation["roundOutcome"] == "pending",
            }
        # 停用、重发或删除发生在出站请求期间时，旧码不再返回短信。
        available = session.query(SmsCardMappingModel.id).filter(
            SmsCardMappingModel.id == mapping_id,
            SmsCardMappingModel.status == "active",
        ).first() is not None
        session.rollback()
        if not available:
            record_poll(session, selected_round, secret=settings.secret_key, revoked=True)
            return _fail("兑换码不存在或不可用")
        observation = record_poll(session, selected_round, parsed=parsed, secret=settings.secret_key)
        if observation["roundOutcome"] in ("cancelled", "timeout") and payload.round_id:
            return _fail("本轮监听已结束，请重新开始")
        return {
            "ok": True,
            "phone": phone,
            "hasSms": parsed["hasSms"],
            "code": parsed["code"],
            "content": parsed["content"],
            **observation,
        }

    @app.post("/api/sms/round/finish")
    def sms_finish_round(payload: SmsFinishRoundRequest, session: Session = Depends(get_db_session)) -> dict:
        mapping = session.query(SmsCardMappingModel).filter(
            SmsCardMappingModel.external_code_norm == normalize_external_code(payload.card_code),
        ).first()
        try:
            outcome = finish_round(
                session, payload.round_id, external_code_hash=code_hash(payload.card_code, settings.secret_key), reason=payload.reason,
                mapping_id=mapping.id if mapping else None, phone=mapping.phone if mapping else None,
            )
        except SmsRoundError as exc:
            return _fail(str(exc))
        return {"ok": True, "outcome": outcome}

    @app.get("/api/sms/admin/statistics", dependencies=[Depends(require_admin)])
    def sms_number_statistics(
        q: str = Query("", max_length=40),
        bucket: Literal["all", "received", "no_code", "low", "untested", "errors"] = "all",
        sort: Literal["rate", "codes", "misses", "recent"] = "rate",
        period: Literal["all", "7d", "30d"] = "all",
        minimum_samples: int = Query(3, alias="minimumSamples", ge=1, le=100),
        offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=200),
        session: Session = Depends(get_db_session),
    ) -> dict:
        return number_statistics(session, q=q, bucket=bucket, sort=sort, period=period, minimum=minimum_samples, offset=offset, limit=limit)

    # ---- 接码卡密管理（复用同一管理口令）----
    @app.post("/api/sms/admin/mappings/import", dependencies=[Depends(require_admin)])
    def sms_import_mappings(
        payload: SmsImportMappingsRequest, session: Session = Depends(get_db_session)
    ) -> dict:
        note = payload.note.strip()[:255]
        try:
            batch = parse_import_cards(payload.real_cards)
        except SmsApiError as exc:
            return _fail(str(exc))
        if not batch.cards:
            return _fail("没有可导入的号码，请检查文件内容")
        seen_in_batch: set[str] = set()
        prepared: list[tuple[str, str, str, str]] = []
        for phone, url in batch.cards:
            try:
                if not re.fullmatch(r"\+?[0-9]{5,20}", phone):
                    raise SmsApiError("手机号应为 5～20 位数字，可带 + 前缀")
                url = validate_query_url(url)
            except SmsApiError as exc:
                prepared.append((phone, "", "", str(exc)))
                continue
            canonical = f"{phone}----{url}"
            fp = fingerprint(canonical, settings.secret_key)
            prepared.append((phone, canonical, fp, ""))

        results: list[dict] = []
        try:
            # 同一资源的并发导入使用事务锁；固定顺序避免批次互相死锁。
            if session.get_bind().dialect.name == "postgresql":
                for fp in sorted({item[2] for item in prepared if item[2]}):
                    key = int(fp, 16)
                    if key >= 2**63:
                        key -= 2**64
                    session.execute(select(func.pg_advisory_xact_lock(key)))
            for phone, real, fp, error in prepared:
                if error:
                    results.append({"phone": phone, "status": "invalid", "message": error})
                    continue
                if fp in seen_in_batch:
                    results.append({"phone": phone, "status": "duplicate", "message": "本次提交内重复"})
                    continue
                seen_in_batch.add(fp)
                existing = None
                candidates = (
                    session.query(SmsCardMappingModel)
                    .filter(
                        SmsCardMappingModel.phone == phone,
                        SmsCardMappingModel.status != "reissued",
                    )
                    .order_by(SmsCardMappingModel.id.desc())
                    .all()
                )
                for candidate in candidates:
                    if candidate.real_card_fingerprint == fp:
                        existing = candidate
                        break
                    # 兼容旧记录分隔符两侧空格及 URL 主机大小写等差异。
                    try:
                        old_phone, old_url = split_card(cipher.decrypt(candidate.real_card_encrypted))
                        if old_phone == phone and f"{phone}----{validate_query_url(old_url)}" == real:
                            existing = candidate
                            break
                    except (AskWhyCryptoError, SmsApiError):
                        continue
                if existing is not None:
                    results.append({
                        "phone": phone, "externalCode": existing.external_code,
                        "status": "exists", "message": "该接码卡密已存在映射",
                    })
                    continue
                display, norm = _unique_external_code(session, SmsCardMappingModel, "SM")
                session.add(SmsCardMappingModel(
                    external_code=display, external_code_norm=norm,
                    real_card_encrypted=cipher.encrypt(real), real_card_fingerprint=fp,
                    phone=phone, status="active", note=note,
                ))
                session.flush()
                results.append({"phone": phone, "externalCode": display, "status": "created", "message": "已生成"})
            session.commit()
        except SQLAlchemyError as exc:
            session.rollback()
            logger.warning("接码导入已回滚 type=%s", type(exc).__name__)
            return _fail("导入未保存，所有新卡密均已回滚，请稍后重试")
        created = sum(1 for result in results if result["status"] == "created")
        logger.info("接码管理 action=import created=%s total=%s", created, len(results))
        return {"ok": True, "created": created, "total": len(results), "ignoredLines": batch.ignored_lines, "results": results}

    @app.get("/api/sms/admin/mappings", dependencies=[Depends(require_admin)])
    def sms_list_mappings(
        q: str = Query("", max_length=64),
        limit: int = Query(500, ge=1, le=2000),
        offset: int = Query(0, ge=0),
        session: Session = Depends(get_db_session),
    ) -> dict:
        query = _sms_mapping_query(session, q)
        total = query.count()
        rows = query.order_by(SmsCardMappingModel.id.desc()).offset(offset).limit(limit).all()
        items = []
        for row in rows:
            try:
                real_card = cipher.decrypt(row.real_card_encrypted)
            except AskWhyCryptoError:
                real_card = ""
            items.append(
                {
                    "id": row.id,
                    "externalCode": row.external_code,
                    "phone": row.phone,
                    "realCard": real_card,
                    "status": row.status,
                    "note": row.note,
                    "createdAt": row.created_at.isoformat() if row.created_at else "",
                }
            )
        return {"ok": True, "count": len(items), "total": total, "offset": offset, "items": items}

    @app.get("/api/sms/admin/mappings/export", dependencies=[Depends(require_admin)])
    def sms_export_mappings(
        q: str = Query("", max_length=64), session: Session = Depends(get_db_session),
    ) -> StreamingResponse:
        bind = session.get_bind()

        def generate_csv():
            buffer = io.StringIO()
            writer = csv.writer(buffer)
            yield "\ufeff原码,映射后码\r\n"
            count = 0
            # 在生成器内独立管理事务，兼容响应发送阶段才开始迭代的情况。
            with Session(bind=bind) as export_session:
                rows = _sms_mapping_query(export_session, q).order_by(SmsCardMappingModel.id.desc()).yield_per(500)
                for row in rows:
                    try:
                        real = cipher.decrypt(row.real_card_encrypted)
                    except AskWhyCryptoError:
                        real = ""
                    buffer.seek(0)
                    buffer.truncate(0)
                    writer.writerow([real, row.external_code])
                    yield buffer.getvalue()
                    count += 1
            logger.info("接码管理 action=export count=%s", count)

        return StreamingResponse(
            generate_csv(), media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="sms-dual.csv"', "Cache-Control": "no-store"},
        )

    @app.post("/api/sms/admin/mappings/lookup", dependencies=[Depends(require_admin)])
    def sms_lookup_mappings(payload: LookupMappingsRequest, session: Session = Depends(get_db_session)) -> dict:
        """批量兑换码反查接码原始卡密（手机号----URL）：保留输入顺序，精确匹配，去重。"""

        results: list[dict] = []
        seen: set[str] = set()
        for raw in payload.external_codes:
            code = str(raw or "").strip()
            if not code:
                continue
            norm = normalize_external_code(code)
            if norm in seen:
                continue
            seen.add(norm)
            row = (
                session.query(SmsCardMappingModel)
                .filter(SmsCardMappingModel.external_code_norm == norm)
                .first()
            )
            if row is None:
                results.append({"input": code, "found": False, "externalCode": "", "realCard": "", "phone": ""})
                continue
            try:
                real_card = cipher.decrypt(row.real_card_encrypted)
            except AskWhyCryptoError:
                real_card = ""
            results.append(
                {
                    "input": code,
                    "found": True,
                    "externalCode": row.external_code,
                    "realCard": real_card,
                    "phone": row.phone,
                    "status": row.status,
                }
            )
        found = sum(1 for r in results if r["found"])
        return {"ok": True, "found": found, "total": len(results), "results": results}

    @app.patch("/api/sms/admin/mappings/{mapping_id}", dependencies=[Depends(require_admin)])
    def sms_update_mapping(
        payload: MappingStatusRequest,
        mapping_id: int = Path(..., ge=1),
        session: Session = Depends(get_db_session),
    ) -> dict:
        row = _lock_sms_mapping(session, mapping_id)
        if row is None:
            return _fail("映射不存在")
        # 已重发的旧兑换码为失效终态，不允许再改状态（防止被复活）。
        if row.status == "reissued":
            return _fail("该兑换码已重发并失效，不可再变更状态")
        row.status = payload.status
        if payload.status == "disabled":
            cancel_active_rounds(session, [mapping_id])
        session.commit()
        logger.info("接码管理 action=status mapping_id=%s status=%s", mapping_id, payload.status)
        return {"ok": True}

    @app.post("/api/sms/admin/mappings/{mapping_id}/reissue", dependencies=[Depends(require_admin)])
    def sms_reissue_mapping(
        mapping_id: int = Path(..., ge=1),
        session: Session = Depends(get_db_session),
    ) -> dict:
        """重新生成兑换码：旧码置为 reissued 失效，新建一条指向同一接码卡密的 active 记录。"""
        old = _lock_sms_mapping(session, mapping_id)
        if old is None:
            return _fail("映射不存在")
        if old.status == "reissued":
            return _fail("该兑换码已重发，请对最新的兑换码操作")
        display, norm = _unique_external_code(session, SmsCardMappingModel, "SM")
        fresh = SmsCardMappingModel(
            external_code=display,
            external_code_norm=norm,
            real_card_encrypted=old.real_card_encrypted,
            real_card_fingerprint=old.real_card_fingerprint,
            phone=old.phone,
            status="active",
            note=old.note,
        )
        old.status = "reissued"
        cancel_active_rounds(session, [mapping_id])
        session.add(fresh)
        session.commit()
        logger.info("接码管理 action=reissue old_id=%s new_id=%s", mapping_id, fresh.id)
        return {"ok": True, "externalCode": display}

    @app.delete("/api/sms/admin/mappings/{mapping_id}", dependencies=[Depends(require_admin)])
    def sms_delete_mapping(
        mapping_id: int = Path(..., ge=1),
        session: Session = Depends(get_db_session),
    ) -> dict:
        row = _lock_sms_mapping(session, mapping_id)
        if row is None:
            return _fail("映射不存在")
        session.delete(row)
        cancel_active_rounds(session, [mapping_id])
        session.commit()
        logger.info("接码管理 action=delete mapping_id=%s", mapping_id)
        return {"ok": True}

    @app.post("/api/sms/admin/mappings/batch", dependencies=[Depends(require_admin)])
    def sms_batch_mappings(
        payload: BatchMappingRequest,
        session: Session = Depends(get_db_session),
    ) -> dict:
        """批量启用/停用/删除接码卡密映射。"""
        affected = _batch_mapping_op(session, SmsCardMappingModel, payload.ids, payload.action)
        logger.info("接码管理 action=batch_%s ids=%s affected=%s", payload.action, payload.ids, affected)
        return {"ok": True, "affected": affected}

    return app


def _sms_mapping_query(session: Session, keyword: str):
    query = session.query(SmsCardMappingModel)
    keyword = keyword.strip()
    if keyword:
        conditions = [SmsCardMappingModel.phone.contains(keyword, autoescape=True)]
        norm = normalize_external_code(keyword)
        if norm:
            conditions.append(SmsCardMappingModel.external_code_norm.contains(norm, autoescape=True))
        query = query.filter(or_(*conditions))
    return query


def _lock_sms_mapping(session: Session, mapping_id: int) -> SmsCardMappingModel | None:
    """状态判断与修改共用数据库行锁；等待后重新加载最新状态。"""

    return (
        session.query(SmsCardMappingModel)
        .filter(SmsCardMappingModel.id == mapping_id)
        .populate_existing()
        .with_for_update()
        .one_or_none()
    )


def _unique_external_code(session: Session, model, prefix: str = "SM") -> tuple[str, str]:
    """生成不与该映射表冲突的外部码（极小概率碰撞，重试若干次）。

    model 为接码映射表 ORM 类，prefix 默认为 SM。
    """

    for _ in range(10):
        display, norm = generate_external_code(prefix)
        exists = (
            session.query(model.id)
            .filter(model.external_code_norm == norm)
            .first()
        )
        if exists is None:
            return display, norm
    raise HTTPException(status_code=500, detail="外部码生成冲突，请重试")


def _batch_mapping_op(session: Session, model, ids: list[int], action: str) -> int:
    """批量启用/停用/删除映射，返回实际影响的条数（接码卡密用）。

    已重发失效（reissued）的记录不允许再启用/停用，直接跳过；删除不受此限制。
    """

    if not ids:
        return 0
    # 和单条启停、重发、删除共用行锁；固定顺序防止重叠批次互相死锁。
    rows = (
        session.query(model)
        .filter(model.id.in_(ids))
        .order_by(model.id)
        .populate_existing()
        .with_for_update()
        .all()
    )
    affected = 0
    for row in rows:
        if action == "delete":
            session.delete(row)
            affected += 1
        elif row.status != "reissued":
            row.status = "active" if action == "enable" else "disabled"
            affected += 1
    if action in ("delete", "disable"):
        cancel_active_rounds(session, [row.id for row in rows])
    session.commit()
    return affected
