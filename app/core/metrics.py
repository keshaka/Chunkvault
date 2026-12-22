"""Prometheus metrics."""

from collections.abc import Iterator

from prometheus_client import Counter, Histogram
from prometheus_client.core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.models import Account, File, Segment, SegmentLocation

TRANSFER_BUCKETS = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300, 900, 3600)

UPLOAD_SECONDS = Histogram(
    "chunkvault_upload_seconds", "Time to store a file in Drive.", buckets=TRANSFER_BUCKETS
)
DOWNLOAD_SECONDS = Histogram(
    "chunkvault_download_seconds",
    "Time to read a file or a range of it, including the client's speed.",
    buckets=TRANSFER_BUCKETS,
)
DRIVE_ERRORS = Counter(
    "chunkvault_drive_errors",
    "Failed Drive API calls, including retried ones.",
    ["account", "type"],
)
DRIVE_RETRIES = Counter("chunkvault_drive_retries", "Repeated Drive API calls.", ["account"])
CACHE_REQUESTS = Counter("chunkvault_cache_requests", "Cache lookups.", ["result"])
HTTP_SECONDS = Histogram(
    "chunkvault_http_request_seconds",
    "Time to answer HTTP requests.",
    ["method", "route", "status"],
)


class VaultCollector(Collector):
    """Computes gauges from the metadata whenever Prometheus asks.

    Account figures date from the last refresh, so scraping never calls Google.
    """

    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    def describe(self) -> list[Metric]:
        return []  # avoids a database query during registration

    def collect(self) -> Iterator[Metric]:
        with self._sessions() as session:
            yield from self._accounts(session)
            yield from self._files(session)

    def _accounts(self, session: Session) -> Iterator[Metric]:
        healthy = _gauge("account_healthy", "1 if the account can be used.", "account")
        used = _gauge("account_used_bytes", "Space used, including Gmail and Photos.", "account")
        free = _gauge("account_free_bytes", "Space left.", "account")
        stored = _gauge("account_stored_bytes", "File data stored by chunkvault.", "account")
        totals = session.execute(
            select(SegmentLocation.account_name, func.sum(Segment.size))
            .join(Segment, Segment.id == SegmentLocation.segment_id)
            .group_by(SegmentLocation.account_name)
        )
        sizes = {name: size for name, size in totals}
        for account in session.scalars(select(Account)):
            labels = [account.name]
            healthy.add_metric(labels, account.healthy)
            used.add_metric(labels, account.quota_used)
            free.add_metric(labels, max(0, account.quota_limit - account.quota_used))
            stored.add_metric(labels, float(sizes.get(account.name, 0)))
        yield from (healthy, used, free, stored)

    def _files(self, session: Session) -> Iterator[Metric]:
        parts = (
            select(func.count(Segment.id).label("n"))
            .where(Segment.index >= 0)
            .group_by(Segment.file_id)
            .subquery()
        )
        total = session.scalar(select(func.count()).select_from(parts)) or 0
        split = session.scalar(select(func.count()).select_from(parts).where(parts.c.n > 1)) or 0
        files = _gauge("files", "Stored files.", "layout")
        files.add_metric(["whole"], total - split)
        files.add_metric(["split"], split)
        yield files

        short = (
            select(Segment.id)
            .join(File, File.id == Segment.file_id)
            .outerjoin(SegmentLocation, SegmentLocation.segment_id == Segment.id)
            .outerjoin(
                Account, (Account.name == SegmentLocation.account_name) & Account.healthy.is_(True)
            )
            .where(Segment.index >= 0)
            .group_by(Segment.id, File.replication_factor)
            .having(func.count(Account.name) < File.replication_factor)
            .subquery()
        )
        missing = _gauge("under_replicated_segments", "Segments with too few reachable copies.")
        missing.add_metric([], session.scalar(select(func.count()).select_from(short)) or 0)
        yield missing


def _gauge(name: str, help_text: str, *labels: str) -> GaugeMetricFamily:
    return GaugeMetricFamily(f"chunkvault_{name}", help_text, labels=labels)
