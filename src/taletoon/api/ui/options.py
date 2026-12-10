from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from taletoon.api.ui.formatters import platform_label
from taletoon.db.models import BenchmarkGroup, ContentItem, Creator


@dataclass(frozen=True)
class AccountOption:
    platform: str
    platform_label: str
    creator_id: str
    value: str
    display_name: str
    handle: str | None
    profile_url: str | None
    label: str
    secondary_label: str
    content_count: int
    last_collected_at: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BenchmarkGroupOption:
    id: int
    value: int
    group_id: str
    name: str
    vertical: str | None
    platform: str | None
    platform_label: str
    creator_count: int
    label: str
    secondary_label: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _display_name(row: Creator) -> str:
    return row.nickname or row.creator_id or "未命名账号"


def build_account_option(
    row: Creator,
    *,
    content_count: int = 0,
    last_collected_at: datetime | str | None = None,
) -> AccountOption:
    display_name = _display_name(row)
    platform = platform_label(row.platform)
    last_seen = last_collected_at.isoformat() if isinstance(last_collected_at, datetime) else last_collected_at
    secondary_parts = [platform]
    if row.creator_id and row.creator_id != display_name:
        secondary_parts.append(f"账号标识 {row.creator_id}")
    secondary_parts.append(f"{content_count} 条内容")
    if last_seen:
        secondary_parts.append(f"最近采集 {last_seen[:10]}")
    return AccountOption(
        platform=row.platform,
        platform_label=platform,
        creator_id=row.creator_id,
        value=row.creator_id,
        display_name=display_name,
        handle=row.creator_id,
        profile_url=row.profile_url,
        label=f"{display_name} · {platform}",
        secondary_label=" · ".join(secondary_parts),
        content_count=content_count,
        last_collected_at=last_seen,
    )


def list_account_options(
    session: Session,
    *,
    platform: str | None = None,
    q: str | None = None,
    limit: int = 50,
) -> list[AccountOption]:
    counts = (
        session.query(
            ContentItem.platform.label("platform"),
            ContentItem.creator_id.label("creator_id"),
            func.count(ContentItem.id).label("content_count"),
        )
        .group_by(ContentItem.platform, ContentItem.creator_id)
        .subquery()
    )
    query = session.query(Creator, func.coalesce(counts.c.content_count, 0)).outerjoin(
        counts, (Creator.platform == counts.c.platform) & (Creator.creator_id == counts.c.creator_id)
    )
    if platform:
        query = query.filter(Creator.platform == platform)
    if q:
        like = f"%{q}%"
        query = query.filter(
            or_(Creator.nickname.like(like), Creator.creator_id.like(like), Creator.profile_url.like(like))
        )
    rows = query.order_by(func.coalesce(counts.c.content_count, 0).desc(), Creator.id.desc()).limit(limit).all()
    return [build_account_option(creator, content_count=int(content_count or 0)) for creator, content_count in rows]


def build_benchmark_group_option(row: BenchmarkGroup) -> BenchmarkGroupOption:
    name = row.group_name or f"对标分组 {row.id}"
    platform = platform_label(row.platform) if row.platform else "多平台"
    creator_count = len(row.creator_ids or [])
    secondary = f"{row.vertical or '未设置垂类'} · {platform} · {creator_count} 个账号"
    return BenchmarkGroupOption(
        id=row.id,
        value=row.id,
        group_id=row.group_id,
        name=name,
        vertical=row.vertical,
        platform=row.platform,
        platform_label=platform,
        creator_count=creator_count,
        label=name,
        secondary_label=secondary,
    )


def list_benchmark_group_options(
    session: Session,
    *,
    q: str | None = None,
    platform: str | None = None,
    vertical: str | None = None,
    limit: int = 50,
) -> list[BenchmarkGroupOption]:
    query = session.query(BenchmarkGroup)
    if platform:
        query = query.filter(BenchmarkGroup.platform == platform)
    if vertical:
        query = query.filter(BenchmarkGroup.vertical == vertical)
    if q:
        like = f"%{q}%"
        query = query.filter(or_(BenchmarkGroup.group_name.like(like), BenchmarkGroup.vertical.like(like)))
    return [build_benchmark_group_option(row) for row in query.order_by(BenchmarkGroup.id.desc()).limit(limit).all()]
