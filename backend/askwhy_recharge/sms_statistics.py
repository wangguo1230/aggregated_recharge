"""接码轮次记录与号码统计：网络调用之外的短事务，不保存短信正文。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
from uuid import UUID, uuid4

from sqlalchemy import Float, and_, case, cast, func, or_, select, union, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .codes import normalize_external_code
from .crypto import hmac_sha256
from .models import SmsCardMappingModel, SmsReceiptModel, SmsReceiveRoundModel
from .sms_metrics import ERROR_CATEGORIES, EVALUATED_OUTCOMES, ROUND_SECONDS, observation_outcome, success_rate


class SmsRoundError(ValueError):
    pass


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _insert_ignore(session: Session, model, values: dict, keys: list[str]):
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    return session.execute(insert(model).values(**values).on_conflict_do_nothing(index_elements=keys).returning(*[getattr(model, key) for key in keys])).first()


def code_hash(code: str, secret: str) -> str:
    return hmac_sha256(normalize_external_code(code), secret)


def begin_round(
    session: Session, *, mapping_id: int, phone: str, external_code_hash: str,
    round_id: UUID | None, now: datetime | None = None,
) -> UUID:
    now = _utc(now or datetime.now(timezone.utc))
    selected_id = round_id or uuid4()
    _insert_ignore(session, SmsReceiveRoundModel, {
        "id": selected_id, "mapping_id": mapping_id, "phone": phone,
        "external_code_hash": external_code_hash, "source": "listen" if round_id else "legacy",
        "outcome": "pending", "poll_count": 0, "error_count": 0, "error_code": "", "result_hash": "",
        "created_at": now, "expires_at": now + timedelta(seconds=ROUND_SECONDS),
    }, ["id"])
    row = session.query(SmsReceiveRoundModel).filter_by(id=selected_id).populate_existing().with_for_update().one_or_none()
    if row is None or row.mapping_id != mapping_id or not hmac.compare_digest(row.external_code_hash, external_code_hash):
        session.rollback()
        raise SmsRoundError("监听轮次与当前兑换码不匹配，请重新开始")
    if row.outcome in ("cancelled", "error", "timeout") or _utc(row.expires_at) <= now:
        session.rollback()
        raise SmsRoundError("本轮监听已结束，请重新开始")
    # 允许同轮次成功结果重试，统计层会幂等重放，不重复计数。
    session.commit()
    return selected_id


def record_poll(
    session: Session, round_id: UUID, *, parsed: dict | None = None, secret: str,
    error_code: str = "", revoked: bool = False, now: datetime | None = None,
    retryable_error: bool = False,
) -> dict:
    now = _utc(now or datetime.now(timezone.utc))
    row = session.query(SmsReceiveRoundModel).filter_by(id=round_id).populate_existing().with_for_update().one()
    row.poll_count += 1
    row.last_poll_at = now
    if error_code:
        row.error_count += 1
        row.error_code = error_code[:64]
    receipt_hash = ""
    is_new = False
    if parsed and parsed.get("hasSms") and str(parsed.get("content") or "").strip() and not revoked:
        receipt_hash = hmac_sha256(str(parsed["content"]).strip(), secret)
        is_new = bool(_insert_ignore(session, SmsReceiptModel, {
            "phone": row.phone, "content_hash": receipt_hash,
            "kind": "code" if parsed.get("code") else "sms", "first_round_id": row.id, "created_at": now,
        }, ["phone", "content_hash"]))
    replay = bool(receipt_hash and row.result_hash == receipt_hash and row.outcome in ("code", "sms"))
    if row.outcome == "pending":
        if is_new and parsed and not parsed.get("code") and _utc(row.expires_at) > now:
            # pending 期间保留普通短信标记，继续等验证码；到期才结算为仅短信。
            row.result_hash = receipt_hash
        if revoked:
            outcome = "cancelled"
        elif row.source == "listen" and _utc(row.expires_at) <= now:
            outcome = ("sms" if row.result_hash else "timeout") if not error_code else "error"
        elif retryable_error and error_code == "SUPPLIER_BAD_RESPONSE" and row.source == "listen" and row.error_count < 3:
            # 允许同一轮内最多两次恢复机会；错误仍累计，不能延长截止时间或产生成功样本。
            outcome = "pending"
        else:
            outcome = observation_outcome(
                has_sms=bool(parsed and parsed.get("hasSms")),
                has_code=bool(parsed and parsed.get("code")), is_new=is_new, error_code=error_code,
            )
            if row.source == "legacy" and outcome == "pending":
                outcome = "sms" if is_new and parsed and parsed.get("hasSms") else "timeout"
        if outcome != "pending":
            row.outcome = outcome
            row.completed_at = now
            if outcome in ("code", "sms") and receipt_hash:
                row.result_hash = receipt_hash
    result = {"isNew": is_new or replay, "roundOutcome": row.outcome}
    session.commit()
    return result


def finish_round(
    session: Session, round_id: UUID, *, external_code_hash: str, reason: str,
    now: datetime | None = None, mapping_id: int | None = None, phone: str | None = None,
) -> str:
    now = _utc(now or datetime.now(timezone.utc))
    if mapping_id is not None and phone:
        # 取消可能先于第一条 fetch 抵达，留下已鉴权的取消事实，避免迟到请求新建有效轮次。
        _insert_ignore(session, SmsReceiveRoundModel, {
            "id": round_id, "mapping_id": mapping_id, "phone": phone,
            "external_code_hash": external_code_hash, "source": "listen", "outcome": "cancelled",
            "poll_count": 0, "error_count": 0, "error_code": "", "result_hash": "",
            "created_at": now, "expires_at": now, "completed_at": now,
        }, ["id"])
    row = session.query(SmsReceiveRoundModel).filter_by(id=round_id).populate_existing().with_for_update().one_or_none()
    if row is None or not hmac.compare_digest(row.external_code_hash, external_code_hash):
        session.rollback()
        raise SmsRoundError("监听轮次不存在或与兑换码不匹配")
    if row.outcome == "pending":
        if _utc(row.expires_at) <= now:
            row.outcome = ("sms" if row.result_hash else "timeout") if row.poll_count > row.error_count else ("error" if row.error_count else "cancelled")
        elif reason == "cancelled":
            row.outcome = "cancelled"
        # 客户端提前上报 timeout 不作为失败证据；到期后读取统计时再按服务端时钟结算。
        if row.outcome != "pending":
            row.completed_at = now
    outcome = row.outcome
    session.commit()
    return outcome


def _count(condition):
    return func.sum(case((condition, 1), else_=0))


def cancel_active_rounds(session: Session, mapping_ids: list[int], *, now: datetime | None = None) -> None:
    """和卡密撤销同一事务提交；不让停用后的等待被统计为号码失败。"""
    if not mapping_ids:
        return
    now = _utc(now or datetime.now(timezone.utc))
    session.execute(update(SmsReceiveRoundModel).where(
        SmsReceiveRoundModel.mapping_id.in_(mapping_ids),
        SmsReceiveRoundModel.outcome == "pending", SmsReceiveRoundModel.expires_at > now,
    ).values(outcome="cancelled", completed_at=now).execution_options(synchronize_session=False))


def _number_rows(now: datetime, since: datetime | None = None):
    rounds = SmsReceiveRoundModel
    effective = case(
        (and_(rounds.outcome == "pending", rounds.expires_at <= now, rounds.poll_count > rounds.error_count), case((rounds.result_hash != "", "sms"), else_="timeout")),
        (and_(rounds.outcome == "pending", rounds.expires_at <= now, rounds.error_count > 0), "error"),
        (and_(rounds.outcome == "pending", rounds.expires_at <= now), "cancelled"),
        else_=rounds.outcome,
    )
    tracked = rounds.source == "listen"
    error_category = case(*[(rounds.error_code.in_(codes), category) for category, codes in ERROR_CATEGORIES.items() if codes], else_="other")
    round_stats = select(
        rounds.phone,
        func.count().label("round_records"),
        _count(tracked).label("started_rounds"),
        _count(and_(tracked, effective.in_(EVALUATED_OUTCOMES))).label("evaluated_rounds"),
        *[_count(and_(tracked, effective == outcome)).label(f"{outcome}_rounds") for outcome in ("code", "sms", "timeout", "error", "cancelled", "pending")],
        func.sum(rounds.poll_count).label("query_count"),
        func.sum(rounds.error_count).label("query_errors"),
        _count(rounds.error_count > 0).label("error_records"),
        *[_count(and_(rounds.error_count > 0, error_category == category)).label(f"error_{category}") for category in ERROR_CATEGORIES],
        func.sum(case((rounds.source == "legacy", rounds.poll_count), else_=0)).label("legacy_queries"),
        func.max(rounds.last_poll_at).label("last_query_at"),
        func.min(rounds.created_at).label("tracking_since"),
    ).where(rounds.created_at >= since if since else True).group_by(rounds.phone).subquery()
    receipts = SmsReceiptModel
    receipt_stats = select(
        receipts.phone, func.count().label("sms_count"),
        _count(receipts.kind == "code").label("code_count"),
        func.max(case((receipts.kind == "code", receipts.created_at), else_=None)).label("last_code_at"),
    ).where(receipts.created_at >= since if since else True).group_by(receipts.phone).subquery()
    mappings = SmsCardMappingModel
    stock = select(
        mappings.phone, func.count().label("mapping_count"),
        _count(mappings.status == "active").label("active_mappings"),
    ).group_by(mappings.phone).subquery()
    phones = union(select(mappings.phone), select(rounds.phone), select(receipts.phone)).subquery()
    counts = (
        (round_stats, ("round_records", "started_rounds", "evaluated_rounds", "code_rounds", "sms_rounds", "timeout_rounds", "error_rounds", "cancelled_rounds", "pending_rounds", "query_count", "query_errors", "legacy_queries", "error_records", *[f"error_{category}" for category in ERROR_CATEGORIES])),
        (receipt_stats, ("sms_count", "code_count")),
        (stock, ("mapping_count", "active_mappings")),
    )
    return select(
        phones.c.phone,
        *[func.coalesce(getattr(table.c, name), 0).label(name) for table, names in counts for name in names],
        round_stats.c.last_query_at, round_stats.c.tracking_since, receipt_stats.c.last_code_at,
    ).select_from(phones).outerjoin(round_stats, phones.c.phone == round_stats.c.phone).outerjoin(
        receipt_stats, phones.c.phone == receipt_stats.c.phone,
    ).outerjoin(stock, phones.c.phone == stock.c.phone).where(phones.c.phone != "").subquery()


def _serialize_number(row: dict, minimum: int) -> dict:
    row = {key: value if key in ("phone", "last_query_at", "last_code_at", "tracking_since") else int(value or 0) for key, value in row.items()}
    eligible = row["evaluated_rounds"] >= minimum
    rate = success_rate(row["code_rounds"], row["evaluated_rounds"])
    if not row["query_count"] and not row["round_records"] and not row["sms_count"]:
        status = "untested"
    elif not row["query_count"] and not row["pending_rounds"] and not row["sms_count"]:
        status = "no_result"
    elif eligible and rate is not None and rate < 30:
        status = "low"
    elif row["code_count"]:
        status = "received"
    elif row["pending_rounds"]:
        status = "listening"
    elif row["query_errors"] and not row["evaluated_rounds"]:
        status = "errors"
    else:
        status = "no_code"
    result = {
        "phone": row["phone"], "status": status, "successRate": rate, "rankEligible": eligible,
        "startedRounds": row["started_rounds"], "evaluatedRounds": row["evaluated_rounds"],
        "codeRounds": row["code_rounds"], "smsOnlyRounds": row["sms_rounds"], "timeoutRounds": row["timeout_rounds"],
        "errorRounds": row["error_rounds"], "cancelledRounds": row["cancelled_rounds"], "pendingRounds": row["pending_rounds"],
        "queryCount": row["query_count"], "queryErrors": row["query_errors"], "legacyQueries": row["legacy_queries"],
        "uniqueSmsCount": row["sms_count"], "uniqueCodeCount": row["code_count"], "activeMappings": row["active_mappings"],
        "errorRecords": row["error_records"],
        "errorBreakdown": {category: row[f"error_{category}"] for category in ERROR_CATEGORIES},
    }
    for source, target in (("last_query_at", "lastQueryAt"), ("last_code_at", "lastCodeAt")):
        result[target] = _utc(row[source]).isoformat() if row[source] else None
    return result


def number_statistics(
    session: Session, *, q: str = "", bucket: str = "all", sort: str = "rate",
    minimum: int = 3, offset: int = 0, limit: int = 50, now: datetime | None = None, period: str = "all",
) -> dict:
    # 总览、排行和分页共用一个快照，避免刷新期间新回包造成各区块数字互相矛盾。
    if session.get_bind().dialect.name == "postgresql" and not session.in_transaction():
        session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    now = _utc(now or datetime.now(timezone.utc))
    if period not in ("all", "7d", "30d"):
        raise ValueError("无效统计周期")
    since = now - timedelta(days=int(period[:-1])) if period != "all" else None
    rows = _number_rows(now, since)
    c = rows.c
    rate = cast(c.code_rounds, Float) / func.nullif(c.evaluated_rounds, 0)
    eligible = c.evaluated_rounds >= minimum
    no_code = and_(or_(c.query_count > 0, c.sms_count > 0), c.code_count == 0)
    untested = and_(c.query_count == 0, c.round_records == 0, c.sms_count == 0)
    low = and_(eligible, rate < 0.3)
    summary_row = session.execute(select(
        func.count().label("total"),
        _count(c.active_mappings > 0).label("active"),
        _count(c.code_count > 0).label("received"), _count(no_code).label("no_code"),
        _count(untested).label("untested"), _count(low).label("low"),
        _count(and_(c.query_count == 0, c.round_records > 0, c.sms_count == 0)).label("unobserved"),
        *[func.coalesce(func.sum(getattr(c, name)), 0).label(name) for name in (
            "started_rounds", "evaluated_rounds", "code_rounds", "error_rounds", "cancelled_rounds", "pending_rounds",
            "query_count", "query_errors", "legacy_queries", "sms_count", "code_count",
            "error_records", *[f"error_{category}" for category in ERROR_CATEGORIES],
        )],
        func.min(c.tracking_since).label("since"),
    )).mappings().one()
    # PostgreSQL SUM(bigint) 返回 Decimal；JSON API 的次数和比率必须保持数值类型。
    summary_row = {key: value if key == "since" else int(value or 0) for key, value in summary_row.items()}
    summary = {
        "totalNumbers": summary_row["total"], "activeNumbers": summary_row["active"] or 0,
        "receivedNumbers": summary_row["received"] or 0, "noCodeNumbers": summary_row["no_code"] or 0,
        "untestedNumbers": summary_row["untested"] or 0, "lowRateNumbers": summary_row["low"] or 0,
        "unobservedNumbers": summary_row["unobserved"] or 0,
        "startedRounds": summary_row["started_rounds"], "evaluatedRounds": summary_row["evaluated_rounds"],
        "codeRounds": summary_row["code_rounds"], "errorRounds": summary_row["error_rounds"],
        "cancelledRounds": summary_row["cancelled_rounds"], "pendingRounds": summary_row["pending_rounds"],
        "queryCount": summary_row["query_count"], "queryErrors": summary_row["query_errors"],
        "legacyQueries": summary_row["legacy_queries"], "uniqueSmsCount": summary_row["sms_count"],
        "uniqueCodeCount": summary_row["code_count"],
        "errorRecords": summary_row["error_records"],
        "errorBreakdown": {category: summary_row[f"error_{category}"] for category in ERROR_CATEGORIES},
        "successRate": success_rate(summary_row["code_rounds"], summary_row["evaluated_rounds"]),
        "trackingSince": _utc(summary_row["since"]).isoformat() if summary_row["since"] else None,
    }
    if since:
        first_record = session.scalar(select(func.min(SmsReceiveRoundModel.created_at)))
        summary["trackingSince"] = _utc(first_record).isoformat() if first_record else None
    ranking_order = (rate.desc().nulls_last(), c.code_rounds.desc(), c.phone.asc())
    leaders = session.execute(select(rows).where(eligible, c.code_rounds > 0).order_by(*ranking_order).limit(5)).mappings().all()
    attention = session.execute(select(rows).where(or_(no_code, low)).order_by(
        case((no_code, 0), else_=1), c.evaluated_rounds.desc(), c.query_count.desc(), c.phone.asc(),
    ).limit(5)).mappings().all()
    filters = {
        "received": c.code_count > 0, "no_code": no_code, "low": low,
        "untested": untested, "errors": c.query_errors > 0,
    }
    query = select(rows)
    if q.strip():
        query = query.where(c.phone.contains(q.strip(), autoescape=True))
    if bucket in filters:
        query = query.where(filters[bucket])
    total = session.scalar(select(func.count()).select_from(query.subquery())) or 0
    order = {
        "rate": (case((eligible, 0), else_=1), *ranking_order),
        "codes": (c.code_count.desc(), c.code_rounds.desc(), c.phone.asc()),
        "misses": (c.timeout_rounds.desc(), c.query_count.desc(), c.phone.asc()),
        "recent": (c.last_query_at.desc().nulls_last(), c.phone.asc()),
    }
    items = session.execute(query.order_by(*order.get(sort, order["rate"])).offset(offset).limit(limit)).mappings().all()
    return {
        "ok": True, "summary": summary, "minimumSamples": minimum, "lowRateThreshold": 30,
        "leaders": [_serialize_number(row, minimum) for row in leaders],
        "attention": [_serialize_number(row, minimum) for row in attention],
        "items": [_serialize_number(row, minimum) for row in items], "total": total, "offset": offset, "limit": limit,
        "generatedAt": now.isoformat(),
        "period": period, "windowStart": since.isoformat() if since else None, "windowEnd": now.isoformat(),
    }
