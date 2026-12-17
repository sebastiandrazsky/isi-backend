"""ISI global data ingestion pipeline.

Data layers:
    RAW       /data/raw/{source}/{country}/{year}.{ext}  (immutable)
    STAGING   /data/staging/{axis}/{country}.csv         (parsed)
    VALIDATED /data/validated/{axis}/{country}.csv       (clean)
    METADATA  /data/meta/{axis}/{country}.json           (audit)

Statuses:
    PASS                       data complete and validated
    WARNING                    data usable with minor issues
    STRUCTURAL_LIMITATION      the source does not cover this reporter
    IMPLEMENTATION_LIMITATION  data exists but the pipeline does not ingest it yet
    FAILED                     attempted and invalid

Full partner distributions are kept, with no top-N truncation. EU-27 is a
subset of the global run, not a separate flow.
"""

__version__ = "1.1.1"
