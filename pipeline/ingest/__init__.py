"""Source-specific ingestion modules.

Each module reads one raw source, applies source-specific normalization and
returns BilateralDataset objects in the canonical schema with provenance
metadata.

Modules:
    - bis_lbs:   BIS Locational Banking Statistics (CSV, SDMX format)
    - imf_cpis:  IMF CPIS portfolio investment (CSV, wide format)
    - comtrade:  UN Comtrade bilateral trade (CSV, bulk download)
    - sipri:     SIPRI arms transfers (CSV, Trade Register)
    - logistics: Eurostat/OECD logistics (CSV, Eurostat SDMX format)
"""
