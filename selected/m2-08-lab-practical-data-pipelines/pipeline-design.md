# Data Pipeline Architecture Design: Online Retailer

## Task 1: Pipeline Architecture Diagram

### 1.1 — End-to-End Architecture Diagram

```mermaid
graph TD
    subgraph "Data Sources"
        DS1[Historical: Online Retail.xlsx]
        DS2[Live: Kafka Transaction Stream]
    end

    subgraph "Compute Layer (Processing Logic)"
        C_ING[Ingestion Engine: Python/Pandas]
        C_VAL[Validation Engine: Python Logic]
        C_TRN[Transformation Engine: Apache Spark]
    end

    subgraph "Storage Layer (Persistence)"
        S_RAW[(Raw Storage: Parquet/CSV)]
        S_CLN[(Clean Storage: Parquet)]
        S_FEA[(Feature Storage: DuckDB)]
        S_QUAR[(Quarantine: Error CSVs)]
    end

    subgraph "Consumers & Monitoring"
        BI[BI Dashboard]
        ML[ML Model]
        MON[Monitoring: Python Alerts]
    end

    %% Ingestion Flow
    DS1 --> C_ING
    DS2 --> C_ING
    C_ING --> S_RAW

    %% Validation Flow
    S_RAW --> C_VAL
    C_VAL -- "Valid" --> S_CLN
    C_VAL -- "Invalid" --> S_QUAR

    %% Transformation Flow
    S_CLN --> C_TRN
    C_TRN --> S_FEA

    %% Consumer Flow
    S_FEA --> BI
    S_FEA --> ML
    
    %% Monitoring hooks
    C_VAL -.-> MON
    C_TRN -.-> MON
```

### 1.2 — Component Descriptions

#### Ingestion & Compute Layer
The **Compute Layer** handles all logic and data movement. The **Ingestion Engine** uses **Python and Pandas** to read the historical Excel files and consume the **Kafka** live stream. It standardizes the incoming data into a consistent structure before writing it to storage. The **Validation Engine** runs custom Python scripts to enforce data contracts, while the **Transformation Engine** uses **Apache Spark** to handle large-scale data cleaning and complex aggregations.

#### Storage Layer (Raw & Clean)
The **Storage Layer** is physically separated from the compute to allow for independent scaling. **Raw Storage** holds the initial ingestion results in **Parquet** format (for efficiency) or **CSV** (for human readability), partitioned by date. Once the Python Validation Engine clears a record, it is moved to **Clean Storage** in Parquet format, ensuring a high-performance, schema-consistent dataset for all downstream analytical work.

#### Quarantine & Error Handling
Records that fail the **Compute Layer's** validation checks are diverted to the **Quarantine Storage**. These are stored as **Error CSVs** alongside a metadata file explaining the failure (e.g., "UnitPrice < 0"). This separation ensures that the production Clean Layer remains pure, while allowing data engineers to manually inspect and fix issues in the quarantine area.

#### Feature Storage (DuckDB) & Consumers
The **Feature Storage** layer is powered by **DuckDB**, which provides an extremely fast, in-process analytical database for querying our final features. It contains pre-calculated metrics (e.g., "Total Customer Spend"). This layer serves the **BI Dashboard** for daily reporting and the **ML Model** for customer value prediction. The **Monitoring** component (Python-based) watches the storage layers for freshness and volume, sending alerts if the data becomes stale.

## Task 2: Validation and Error Handling Design

### 2.1 — Validation Rules

The following validation rules are applied to all incoming data (historical batch and live stream) to ensure the integrity of the **Clean Storage** layer.

**Schema Validations (Structural Correctness):**
- **Null Checks**: `StockCode`, `CustomerID`, `Quantity`, `UnitPrice`, `InvoiceDate`, `Country`, and `Description` must not be null. For `Description`, a multi-step "fill-then-verify" strategy is used (see Business Rules). Any record failing the final null check after all processing is rejected.
- **Date Format**: `InvoiceDate` must strictly follow the format `YYYY-MM-DD HH:MM:SS`. Records with invalid date formats are rejected.
- **Data Presence**: `StockCode` must be present. If it is missing, the record is immediately quarantined as unrecoverable.

**Value Range Validations (Sensible Values):**
- **Quantity**: Must be strictly greater than zero (`Quantity > 0`). Records where `Quantity <= 0` or is null are invalid.
- **UnitPrice**: Must be greater than or equal to zero (`UnitPrice >= 0`). Records where `UnitPrice < 0` or is null are invalid.

**Business Rule Validations (Domain Logic):**
- **Cancellation Removal**: `InvoiceNo` must not start with 'C'. All cancellation records are removed from the clean data stream to maintain a "sales-only" clean layer.
- **Description Filling Strategy**: 
  - Before rejecting records with missing `Description` values, the pipeline attempts to recover them.
  - The strategy involves looking up the `StockCode` of the record with the missing description.
  - The system scans the entire dataset to find all other occurrences of that specific `StockCode`.
  - It then identifies the most frequent description (the statistical mode) associated with that `StockCode`.
  - If a mode is found, the missing `Description` is filled with this value.
  - If no other records exist for that `StockCode` or no description can be determined, the record fails the final null check and is removed.
- **Outlier Detection (Suspicious Action)**: 
  - If `UnitPrice` or `Quantity` exceeds the 99th percentile of the historical dataset distribution, the record is flagged as a **"Suspicious action"**.
  - These records are not automatically rejected but are marked with a `is_suspicious` boolean flag to alert downstream analysts and prevent skewing ML model training.

### 2.2 — Error Handling Flow

When a record fails validation, it follows a structured error-handling process:

1.  **Quarantine Redirection**: Failed records are written to the **Quarantine Storage (S_QUAR)**. Each entry includes the original raw record and a metadata field specifying the failure reason (e.g., "Missing CustomerID", "Invalid Quantity <= 0", "Unresolvable Description").
2.  **Alerting & Monitoring**:
    - **Threshold Alerts**: If the rejection rate exceeds 5% of a batch or 10% of streaming records over a defined window, an alert is sent to the Data Engineering team via the Monitoring component.
    - **Freshness Alerts**: If high failure rates cause ingestion delays, alerts are triggered for BI dashboard freshness.
3.  **Recovery Strategy**:
    - **Automatic Re-processing**: For records failing due to unresolvable descriptions, they can be re-run periodically as the master reference table grows with more clean data.
    - **Idempotent Retries**: Once logic or source data is corrected, the landing zone data is re-processed to ensure it clears all validation gates.

## Task 3: Transformation and Storage Design

### 3.1 — Transformation List

Validated data in **Clean Storage** undergoes several transformations before reaching the **Feature Storage** layer.

| Transformation | Input | Output | Idempotency |
|---|---|---|---|
| **Revenue Calculation** | `Quantity`, `UnitPrice` | `LineTotal` | **Overwrite Partitions**: The job overwrites the target date partition on every run. |
| **Cancellation Flagging**| `InvoiceNo` | `is_cancellation` | **Overwrite Partitions**: Based on 'C' prefix logic. |
| **Hot Days Flagging** | `InvoiceDate` | `is_hot_day` | **Metadata Lookup**: Flags days matching a predefined retail calendar (e.g., Black Friday) + Statistical "High Volume" flag. |
| **Customer Profiling** | Transaction records | 3 ML Features | **Stateful Update**: Recalculates the specific customer's profile row and overwrites the existing entry. |

**Selected Customer Features for Churn Prediction:**
1. **Recency**: Days since the customer's last purchase. This is the primary indicator of immediate churn risk.
2. **Purchase Interval Stability (Volatility)**: The standard deviation of days between a customer's orders. Increasing volatility (erratic shopping patterns) often precedes a complete stop in purchasing.
3. **Hot Day Dependency**: The percentage of a customer's total spend that occurs on `is_hot_day = True`. High dependency identifies "mercenary" shoppers who lack brand loyalty and churn when promotions end.

**Hot Days Strategy**:
We use a hybrid approach to flag `is_hot_day`:
- **Calendar Logic**: Any date matching fixed retail holidays (Black Friday, Cyber Monday, Dec 23-24) is flagged via a static lookup table.
- **Statistical Logic**: A day is flagged dynamically if its transaction volume is `> (Mean + 2 * StdDev)` of the previous 30 days, capturing unexpected viral sales events.

### 3.2 — Storage Layers

The pipeline uses a layered architecture to ensure data can be re-processed from any stage.

| Layer | Contents | Format | Partitioning | Retention |
|---|---|---|---|---|
| **Raw** | Unprocessed Excel/Kafka records | Parquet | `ingestion_date=YYYY-MM-DD` | 2 Years |
| **Clean** | Validated, schema-consistent records | Parquet | `invoice_date=YYYY-MM-DD` | 1 Year |
| **Feature** | Aggregated metrics and ML features | DuckDB | `CustomerID` (Index) | 6 Months |

**Justification for Choices**:
- **Raw Partitioning**: Industry standard `ingestion_date` ensures we can always find data based on when it hit our system, regardless of the transaction date.
- **Feature Layer (DuckDB)**: 6 months of retention is maintained to support ML model training lookback windows and longitudinal BI reporting, while keeping query latency extremely low.

### 3.3 — Incremental Update Strategy

To handle high-volume data efficiently, the pipeline employs a strict incremental approach:

1.  **HWM Tracking**: The pipeline stores a **High-Water Mark (HWM)** representing the maximum `InvoiceDate` successfully committed to the **Clean Storage**.
2.  **Buffered Watermark Rule**: To handle late-arriving records (e.g., Kafka stream lag), the pipeline implements a **10-minute watermark latency**. Instead of strictly dropping everything below the HWM, any record with an `InvoiceDate` within 10 minutes of the current HWM is allowed through to a **Deduplication Engine** (checking `InvoiceNo` + `StockCode`). Only records older than `HWM - 10 minutes` are automatically removed. This ensures 100% data completeness even with minor ingestion delays.
3.  **Customer Feature Refreshes**: Features (e.g., Recency) are updated daily at 2 AM. Because we use the HWM rule, we only process strictly new transactions to update existing customer profiles in the DuckDB feature layer.

## Task 4: Monitoring and Data Quality

### 4.1 — Quality Metrics

The following metrics are monitored at each stage of the pipeline to ensure reliability and trust in the final output.

| Stage | Metric | Alert Condition | Action |
|---|---|---|---|
| **Ingestion** | Record Volume | Volume < 50% or > 200% of 7-day rolling average | **Slack Alert** to DEs |
| **Validation** | Rejection Rate | Rejection Rate > 5% | **Slack Alert** to DEs |
| **Validation** | Failure Threshold | Rejection Rate > 10% | **STOP Pipeline** + Email to Lead |
| **Clean** | Null Percentage | > 2% increase in optional nulls (e.g., CustomerID) | **Slack Alert** to DEs |
| **Clean** | HWM Integrity | Current max date <= HWM | **Critical Failure** (Stop Logic) |
| **Feature** | Recency Staleness | `max(Recency) > 2 days` | **Slack Alert** to DEs |
| **Monitoring** | Job Duration | Duration > 1.5x of historical mean | **Warning** (Slack Only) |
| **Monitoring** | Job Failure | Duration > 3.0x or Timeout reached | **Failure** (Stop & Notify) |

### 4.2 — Freshness Monitoring

To meet the BI deadline of **7 AM daily** and the ML refresh requirement, the following monitoring plan is in place:

- **SLAs**: A "Heartbeat" check runs every morning at 6:30 AM. If the `Clean Storage` HWM is not from the current day, an automated escalation is triggered.
- **Escalation Path**:
    - **Step 1 (Warning)**: Slack alert to the Data Engineering group.
    - **Step 2 (Critical)**: If the job is still failing or running at 7:00 AM, an automated email is sent to the Team Lead and the BI Manager.
- **Categorization**: 
    - **Slow**: If a job exceeds its 1.5x mean duration but eventually completes, it's flagged as "Delayed."
    - **Broken**: If a job fails twice consecutively or times out, it's flagged as "Stalled," requiring manual intervention.

### 4.3 — Schema Drift Strategy

Source systems are unpredictable. The pipeline handles changes as follows:

- **Breaking Changes (Renames/Deletes)**: If a required column like `UnitPrice` is missing or renamed, the pipeline uses a **Fail-Safe** strategy. It stops immediately and alerts the team via Slack to prevent corrupted or partial data from entering the clean layer.
- **New Columns (Additions)**: Following industry standards for **Schema Evolution**, new columns are automatically allowed into the `Raw` layer (Parquet supports this natively). However, they are ignored by the `Validation` and `Clean` layers until a Data Engineer explicitly adds them to the processing logic, ensuring downstream consumers aren't affected by unexpected data.
- **Monitoring Tools**: The pipeline uses **Slack** as the primary real-time communication channel for all operational alerts, with Email reserved for high-level SLA breaches. (Note: **DE** = Data Engineer).

## Task 5: Failure Modes and Lineage

### 5.1 — Failure Mode Analysis

The pipeline is designed to be resilient by identifying and planning for these five realistic failure scenarios:

| Failure Scenario | Detection | Impact | Recovery Strategy |
|---|---|---|---|
| **Source File Corrupted** | Checksum mismatch or read error | Batch ingestion fails | Notify source team, request re-upload, retry job. |
| **Kafka Stream Lag** | Ingestion timestamp vs. Current time > 1 hour | Near real-time data is delayed | Scale ingestion workers, investigate network bottlenecks. |
| **Schema Breaking Change**| Validation fail-safe triggered | Pipeline stops; no data in Clean layer | Update code to handle new schema, re-process from Raw. |
| **Rejection Spike (>10%)** | Monitoring threshold alert | Pipeline stops to prevent data loss | Inspect Quarantine CSVs, fix logic/data, re-run landing data. |
| **Storage Full (DuckDB)** | OS/Database "Disk Full" error | Feature engineering & BI update fail | Expand storage or archive old data (Retention policy check). |

### 5.2 — Data Lineage Design

To ensure full observability, every record is traced using a **Metadata-First** approach:

- **Forward Tracing**: Each raw record is assigned a `trace_id` (UUID). As it moves through Clean and Feature layers, this ID is preserved, allowing us to see exactly how a single transaction contributed to a customer's `Monetary Value` feature.
- **Backward Tracing**: Every row in the Feature layer contains a `source_reference` (e.g., `OnlineRetails.xlsx` or `Kafka_Partition_Offset`) and a `pipeline_version_id`. If a bug is found in a transformation, we can identify all affected records by version ID.
- **Metadata Stored**: 
    - `ingestion_timestamp`: When it entered the system.
    - `validation_status`: Valid/Flagged/Quarantined.
    - `transformation_logic_version`: The specific code version used.

### 5.3 — Operational Health Checklist

Before signing off on a daily run, the operator must verify:

1.  [ ] **HWM Audit**: Is the High-Water Mark strictly equal to today's date?
2.  [ ] **Completion Status**: Have all Ingestion, Validation, and Transformation jobs finished with `Success` status?
3.  [ ] **Rejection Rate**: Is the total record rejection rate below the 5% warning threshold?
4.  [ ] **Unique Constraint Validation**: Are there zero duplicate `InvoiceNo` + `StockCode` combinations in the Clean layer?
5.  [ ] **BI Freshness**: Does the BI Dashboard display data updated as of 7 AM today?
6.  [ ] **Slack Silence**: Are there no unresolved critical alerts in the #de-alerts channel?
7.  [ ] **Data Reconciliation (Conservation of Data)**: Does `Raw_Record_Count == (Clean_Record_Count + Quarantined_Record_Count)`?
8.  [ ] **Schema Evolution Review**: Were any new columns detected in the Raw layer today that are not yet in our documentation?