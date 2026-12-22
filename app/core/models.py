"""Metadata: what is stored, and where each piece lives."""

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, MetaData, String, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id() -> str:
    return uuid4().hex


class Base(DeclarativeBase):
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(column_0_label)s",
            "uq": "uq_%(table_name)s_%(column_0_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class Account(Base):
    __tablename__ = "accounts"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320))
    token_path: Mapped[str | None] = mapped_column(String(1024))
    healthy: Mapped[bool] = mapped_column(default=True)
    last_checked: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    quota_limit: Mapped[int] = mapped_column(BigInteger, default=0)
    quota_used: Mapped[int] = mapped_column(BigInteger, default=0)


# Marks the segment that holds a file's thumbnail instead of file data.
THUMBNAIL_INDEX = -1


class File(Base):
    __tablename__ = "files"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(1024), index=True)
    size: Mapped[int] = mapped_column(BigInteger)
    mime_type: Mapped[str] = mapped_column(String(255))
    sha256: Mapped[str] = mapped_column(String(64))
    encrypted: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    placement_strategy: Mapped[str] = mapped_column(String(20))
    # Copies the user wants. May exceed the copies that exist until repair runs.
    replication_factor: Mapped[int]

    segments: Mapped[list["Segment"]] = relationship(
        primaryjoin="and_(File.id == Segment.file_id, Segment.index >= 0)",
        order_by="Segment.index",
        cascade="all, delete-orphan",
        lazy="selectin",
    )
    thumbnail: Mapped["Thumbnail | None"] = relationship(
        cascade="all, delete-orphan", lazy="selectin"
    )

    @property
    def all_segments(self) -> list["Segment"]:
        return [*self.segments, *([self.thumbnail.segment] if self.thumbnail else [])]

    @property
    def copies(self) -> int:
        return min(len(segment.locations) for segment in self.segments)


class Segment(Base):
    __tablename__ = "segments"
    __table_args__ = (UniqueConstraint("file_id", "index"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    file_id: Mapped[str] = mapped_column(ForeignKey("files.id", ondelete="CASCADE"))
    index: Mapped[int]
    byte_offset: Mapped[int] = mapped_column(BigInteger)
    size: Mapped[int] = mapped_column(BigInteger)
    # Hash of the bytes as stored, so copies can be checked without the encryption key.
    sha256: Mapped[str] = mapped_column(String(64))

    locations: Mapped[list["SegmentLocation"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin"
    )


class SegmentLocation(Base):
    __tablename__ = "segment_locations"

    # The composite key guarantees that replicas are in different accounts.
    segment_id: Mapped[str] = mapped_column(
        ForeignKey("segments.id", ondelete="CASCADE"), primary_key=True
    )
    account_name: Mapped[str] = mapped_column(ForeignKey("accounts.name"), primary_key=True)
    drive_file_id: Mapped[str] = mapped_column(String(255))


class Thumbnail(Base):
    __tablename__ = "thumbnails"

    file_id: Mapped[str] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    segment_id: Mapped[str] = mapped_column(ForeignKey("segments.id", ondelete="CASCADE"))
    width: Mapped[int]
    height: Mapped[int]

    segment: Mapped[Segment] = relationship(
        cascade="all, delete-orphan", single_parent=True, lazy="selectin"
    )
