
# CCDI CPI ETL

Prefect-based ETL pipeline for the Cancer Participant Index (CPI). It reads participant mapping data from MySQL, builds a relationship graph, writes results back to the database, and updates statistics.

## How it works

1. Reads participant mappings from the `cpi.mapping` table
2. Builds an undirected graph with NetworkX and computes all-pairs shortest paths
3. Writes the linked sets as JSON and uploads to S3
4. Updates `cpi.participant.alternative_participants` in bulk
5. Records a new version and updates `cpi.domain_counts`, `cpi.statistic`, and `cpi.study_overlap` in one transaction
6. Sends start/completion notifications via SNS

## Prerequisites

- Python 3.9+
- [Prefect](https://docs.prefect.io) 3.2.14+
- AWS credentials with access to Secrets Manager, S3, and SNS
- A running Prefect work pool named `ccdi-cpi-2gb-prefect-3.2.14-python3.9`

## Setup

```bash
pip install -r requirements.txt
```

## Deploy

```bash
prefect deploy --all
```

## Run

```bash
prefect deployment run cpi-etl-pipeline/cpi-etl-on-demand
```

## Key files

| File | Purpose |
|---|---|
| `main_prefect.py` | Prefect flow and tasks — sole entry point |
| `prefect.yaml` | Deployment configuration |
| `requirements.txt` | Python dependencies |
| `study_overlap.py` | Streaming, disk-backed overlap deduplication and versioned persistence |

## Study overlap: manual database setup

Apply the following before deploying the updated loader. The loader does not
create/alter tables or grant permissions. Inspect the existing definitions first:

```sql
SHOW CREATE TABLE cpi.domain_counts;
SHOW CREATE TABLE cpi.version;
```

The example below assumes `domain_counts` uses InnoDB, utf8mb4, and
utf8mb4_general_ci, and its `version_id` and `version.version_id` are signed INT.
Replace these attributes with the actual engine, charset, collation, and matching
integer type (including UNSIGNED if present). The statistics tables must use a
transactional engine for atomic publication.

```sql
CREATE TABLE cpi.study_overlap (
    version_id INT NOT NULL,
    studies VARCHAR(512) NOT NULL,
    domain_count INT NOT NULL,
    participant_count INT NOT NULL,
    PRIMARY KEY (version_id, studies),
    KEY idx_version_sort (version_id, domain_count, participant_count),
    CONSTRAINT fk_study_overlap_version FOREIGN KEY (version_id)
        REFERENCES cpi.version (version_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
```

Check the conservative maximum combination width below. If it exceeds 512,
increase `studies` before loading (subject to MySQL's primary-key byte limit).
This upper bound includes all public domains, even if they never occur together:

```sql
SELECT COALESCE(SUM(CHAR_LENGTH(domain_name)), 0)
       + GREATEST(COUNT(*) - 1, 0) AS max_studies_characters
FROM cpi.domain WHERE is_private = 0;
```

Verify the API Lambda's actual MySQL account, including its host component.
Replace `API_USER` / `API_HOST` below; these are placeholders, not known accounts.
A schema-wide `SELECT ON cpi.*` already covers the new table. If the account only
has table-level grants, explicitly grant the new table and verify again:

```sql
SHOW GRANTS FOR 'API_USER'@'API_HOST';
GRANT SELECT ON cpi.study_overlap TO 'API_USER'@'API_HOST';
SHOW GRANTS FOR 'API_USER'@'API_HOST';
```

The ETL account needs SELECT on participant/domain/study_overlap and
DELETE/INSERT on study_overlap, in addition to its existing statistics permissions.
Recheck API grants in each environment after data promotion; database dumps do
not copy account grants.

### Computation and validation

Run the normal ETL after source participants and `domain.is_private` flags have
been loaded. The statistics step runs after relationships are updated. It streams
participants with a server-side cursor and keeps exact full-ID group keys in a
temporary SQLite database, removed on completion/failure. Provide writable
temporary disk space proportional to the unique linked groups. Only combination
counts remain in memory.

Each distinct full linked group contributes once to its exact combination of
public domains, including non-study domains. Private domains are excluded from
the combination, not from the deduplication key. Combinations with fewer than
two public domains are omitted. Replacement deletes only the supplied version's
rows and inserts the new counts inside the statistics transaction. A failure
rolls back the version, domain counts, statistics, and overlap changes together.
No rows are inserted when no overlaps exist.

Validation checks the persisted combinations for sorted, unique, comma-joined,
nonblank public names and matching domain counts >= 2. It also checks aggregate
totals against the computed values and logs the row count and total participants.
An undersized column or invalid stored combination fails the load.

After a dev load, compare this query with the old API's results on the same data:

```sql
SELECT studies, participant_count
FROM cpi.study_overlap
WHERE version_id = (SELECT MAX(version_id) FROM cpi.version)
ORDER BY domain_count DESC, participant_count DESC;
```

The API Lambda must be deployed separately to read this table for the requested
version rather than scanning participants. After that deployment, verify HTTP
200 and a response time well below one second:

```bash
curl --fail --silent --show-error --output /dev/null \
  --write-out 'HTTP %{http_code}; total %{time_total}s\n' \
  https://participantindex-dev.ccdi.cancer.gov/v1/statistic/study-overlap
```

Run the focused unit tests without database or AWS access:

```bash
python -m unittest discover -s tests -v
```

