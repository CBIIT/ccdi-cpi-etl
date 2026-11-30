import json
import sqlite3
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Iterable, Optional

from pymysql.cursors import SSCursor


def count_study_overlaps(
    participants: Iterable[tuple[Optional[str], Optional[str]]],
    public_domains: set[str],
) -> Counter[tuple[str, ...]]:
    counts: Counter[tuple[str, ...]] = Counter()
    # Keep exact group keys on disk, not a second in-memory participant graph.
    with tempfile.TemporaryDirectory(prefix="cpi-study-overlap-") as directory:
        with closing(sqlite3.connect(str(Path(directory) / "groups.sqlite"))) as groups:
            groups.execute("PRAGMA cache_size = -2048")
            groups.execute("CREATE TABLE seen (group_key TEXT PRIMARY KEY) WITHOUT ROWID")
            for participant_id, alternatives in participants:
                all_ids = {
                    value.strip()
                    for value in (participant_id or "", *(alternatives or "").split(","))
                    if value.strip()
                }
                domains = frozenset(
                    participant.split("::")[1].strip()
                    for participant in all_ids
                    if "::" in participant
                    and participant.split("::")[1].strip() in public_domains
                )
                if len(domains) < 2:
                    continue
                group_key = json.dumps(sorted(all_ids), separators=(",", ":"))
                inserted = groups.execute(
                    "INSERT OR IGNORE INTO seen (group_key) VALUES (?)", (group_key,)
                )
                if inserted.rowcount:
                    counts[tuple(sorted(domains))] += 1
    return counts


def refresh_study_overlap(connection, version_id: int, logger) -> None:
    """Replace one version's overlaps inside the caller's statistics transaction."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT domain_name FROM cpi.domain WHERE is_private = 0")
        public_domains = {row[0] for row in cursor.fetchall()}

    with connection.cursor(SSCursor) as participants:
        participants.execute("SELECT id, alternative_participants FROM cpi.participant")
        counts = count_study_overlaps(participants, public_domains)

    with connection.cursor() as cursor:
        cursor.execute("DELETE FROM cpi.study_overlap WHERE version_id = %s", (version_id,))
        rows = [
            (version_id, ",".join(domains), len(domains), count)
            for domains, count in counts.items()
        ]
        if rows:
            cursor.executemany(
                "INSERT INTO cpi.study_overlap "
                "(version_id, studies, domain_count, participant_count) "
                "VALUES (%s, %s, %s, %s)",
                rows,
            )
        cursor.execute(
            "SELECT COUNT(*), COALESCE(SUM(participant_count), 0) "
            "FROM cpi.study_overlap WHERE version_id = %s",
            (version_id,),
        )
        row_count, total_participants = cursor.fetchone()
        if row_count != len(counts) or total_participants != sum(counts.values()):
            raise ValueError("Stored study overlap totals do not match computed totals.")

    with connection.cursor(SSCursor) as cursor:
        cursor.execute(
            "SELECT studies, domain_count, participant_count "
            "FROM cpi.study_overlap WHERE version_id = %s",
            (version_id,),
        )
        for studies, domain_count, participant_count in cursor:
            domains = studies.split(",")
            if (
                domain_count < 2
                or domain_count != len(domains)
                or domains != sorted(set(domains))
                or any(not domain or domain != domain.strip() for domain in domains)
                or not set(domains).issubset(public_domains)
                or counts.get(tuple(domains)) != participant_count
            ):
                raise ValueError(f"Invalid study overlap combination: {studies!r}")

    logger.info(
        "Study overlap version %s: %s combinations, %s participants.",
        version_id, row_count, total_participants,
    )
