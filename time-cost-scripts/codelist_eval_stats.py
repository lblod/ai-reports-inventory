"""
codelist_eval_stats.py

Console statistics for codelist-matching/evaluation jobs.

Prints:
  1. Jobs: total count and total runtime
  2. Annotate tasks by status (count)
  3. Assess-impact tasks by status (count)

Usage:
    python codelist_eval_stats.py [--endpoint http://localhost:8890/sparql]
"""

import argparse
import sys

import pandas as pd

from pipeline_viz import SPARQL_PREFIXES, sparql_query

JOB_OPERATION = (
    "http://lblod.data.gift/id/jobs/concept/JobOperation/codelist-matching/evaluation"
)
TASK_OP_ANNOTATE = (
    "http://lblod.data.gift/id/jobs/concept/TaskOperation/codelist-matching/annotate"
)
TASK_OP_ASSESS = (
    "http://lblod.data.gift/id/jobs/concept/TaskOperation/codelist-matching/assess-impact"
)

STATUS_LABELS = {
    "http://redpencil.data.gift/id/concept/JobStatus/success": "success",
    "http://redpencil.data.gift/id/concept/JobStatus/failed": "failed",
    "http://redpencil.data.gift/id/concept/JobStatus/busy": "busy",
    "http://redpencil.data.gift/id/concept/JobStatus/scheduled": "scheduled",
    "http://redpencil.data.gift/id/concept/JobStatus/canceled": "canceled",
}


def _status_label(uri: str) -> str:
    return STATUS_LABELS.get(uri, uri.rstrip("/").split("/")[-1])


def fetch_jobs(endpoint: str) -> pd.DataFrame:
    """
    Return all jobs with JOB_OPERATION.
    Columns: job_uri, status, status_label, created, modified, duration_seconds
    """
    query = f"""
{SPARQL_PREFIXES}
PREFIX adms: <http://www.w3.org/ns/adms#>
PREFIX dct:  <http://purl.org/dc/terms/>

SELECT DISTINCT ?job ?status ?created ?modified
WHERE {{
  GRAPH ?g {{
    ?job task:operation <{JOB_OPERATION}> ;
         adms:status   ?status ;
         dct:created   ?created ;
         dct:modified  ?modified .
  }}
}}
"""
    bindings = sparql_query(endpoint, query)
    if not bindings:
        print(
            f"ERROR: No jobs found for operation <{JOB_OPERATION}>.\n"
            "Check that the SSH tunnel is running and the URI is correct.",
            file=sys.stderr,
        )
        sys.exit(1)

    df = pd.DataFrame(bindings).rename(columns={"job": "job_uri"})
    df["created"]  = pd.to_datetime(df["created"],  utc=True, errors="coerce")
    df["modified"] = pd.to_datetime(df["modified"], utc=True, errors="coerce")
    # Keep only the latest modified per job to handle duplicate triples
    df = df.sort_values("modified").drop_duplicates(subset="job_uri", keep="last")
    df["duration_seconds"] = (df["modified"] - df["created"]).dt.total_seconds()
    df["status_label"] = df["status"].apply(_status_label)
    print(f"  Found {len(df)} jobs.")
    return df


def fetch_tasks(endpoint: str, job_uris: list[str]) -> pd.DataFrame:
    """
    Return all tasks belonging to the given jobs whose operation is
    TASK_OP_ANNOTATE or TASK_OP_ASSESS.
    Columns: task_uri, job_uri, task_operation, status, status_label
    """
    if not job_uris:
        return pd.DataFrame(columns=["task_uri", "job_uri", "task_operation", "status", "status_label"])

    values = " ".join(f"<{u}>" for u in job_uris)
    query = f"""
{SPARQL_PREFIXES}
PREFIX adms: <http://www.w3.org/ns/adms#>
PREFIX dct:  <http://purl.org/dc/terms/>

SELECT DISTINCT ?task ?job ?op ?status
WHERE {{
  VALUES ?job {{ {values} }}
  VALUES ?op  {{ <{TASK_OP_ANNOTATE}> <{TASK_OP_ASSESS}> }}
  GRAPH ?g {{
    ?task task:operation ?op ;
          adms:status    ?status ;
          dct:isPartOf   ?job .
  }}
}}
"""
    bindings = sparql_query(endpoint, query)
    if not bindings:
        print("  WARNING: No annotate/assess-impact tasks found for these jobs.", file=sys.stderr)
        return pd.DataFrame(columns=["task_uri", "job_uri", "task_operation", "status", "status_label"])

    df = pd.DataFrame(bindings).rename(
        columns={"task": "task_uri", "job": "job_uri", "op": "task_operation"}
    )
    df["status_label"] = df["status"].apply(_status_label)
    print(f"  Found {len(df)} tasks (annotate + assess-impact).")
    return df


def _fmt_duration(seconds: float) -> str:
    """Format seconds as 'Xh Ym Zs', omitting hours if zero."""
    total = int(abs(seconds))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s"


def print_jobs_table(jobs_df: pd.DataFrame, tasks_df: pd.DataFrame) -> None:
    """Print total job count, total runtime, and per-job listing ordered by created desc."""
    total_dur = jobs_df["duration_seconds"].dropna().sum()
    print(f"\n=== Jobs: codelist-matching/evaluation ===\n")
    print(f"  Count:      {len(jobs_df)}")
    print(f"  Total time: {_fmt_duration(total_dur)}")

    annotate_counts = tasks_df[tasks_df["task_operation"] == TASK_OP_ANNOTATE].groupby("job_uri").size().to_dict()
    assess_counts   = tasks_df[tasks_df["task_operation"] == TASK_OP_ASSESS].groupby("job_uri").size().to_dict()

    sorted_df = jobs_df.sort_values("created", ascending=False)
    CW = [36, 26, 26, 10, 9, 9]
    header = (
        f"\n  {'Job URI':<{CW[0]}} {'Created':<{CW[1]}} {'Modified':<{CW[2]}} {'Duration':>{CW[3]}} {'Annotate':>{CW[4]}} {'Assess':>{CW[5]}}"
    )
    sep = "  " + "-" * (sum(CW) + 5)
    print(header)
    print(sep)
    for _, row in sorted_df.iterrows():
        created   = (row["created"]  + pd.Timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S") if pd.notna(row["created"])  else "—"
        modified  = (row["modified"] + pd.Timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S") if pd.notna(row["modified"]) else "—"
        duration  = _fmt_duration(row["duration_seconds"]) if pd.notna(row["duration_seconds"]) else "—"
        job_short = row["job_uri"].rstrip("/").split("/")[-1]
        n_annotate = annotate_counts.get(row["job_uri"], 0)
        n_assess   = assess_counts.get(row["job_uri"], 0)
        print(f"  {job_short:<{CW[0]}} {created:<{CW[1]}} {modified:<{CW[2]}} {duration:>{CW[3]}} {n_annotate:>{CW[4]}} {n_assess:>{CW[5]}}")


def print_tasks_table(tasks_df: pd.DataFrame, operation_uri: str, label: str) -> None:
    """Print tasks of a single operation type grouped by status."""
    subset = tasks_df[tasks_df["task_operation"] == operation_uri]
    total = len(subset)

    CW = [12, 7]
    header = f"{'Status':<{CW[0]}} {'Count':>{CW[1]}}"
    sep = "-" * len(header)

    print(f"\n=== Tasks: {label} ({total} total) ===\n")
    print(header)
    print(sep)

    if subset.empty:
        print("  (none)")
        return

    statuses = subset["status_label"].unique().tolist()
    statuses = sorted(statuses, key=lambda s: (s != "success", s))

    for status in statuses:
        count = int((subset["status_label"] == status).sum())
        print(f"  {status:<{CW[0]-2}} {count:>{CW[1]}}")


def main(args=None):
    parser = argparse.ArgumentParser(
        description="Console statistics for codelist-matching/evaluation jobs."
    )
    parser.add_argument(
        "--endpoint",
        default="http://localhost:8890/sparql",
        metavar="URL",
        help="SPARQL endpoint URL (default: http://localhost:8890/sparql)",
    )
    parsed = parser.parse_args(args)

    print(f"Querying jobs for operation: {JOB_OPERATION}")
    jobs_df = fetch_jobs(parsed.endpoint)

    job_uris = jobs_df["job_uri"].tolist()

    print("Querying tasks...")
    tasks_df = fetch_tasks(parsed.endpoint, job_uris)

    print_jobs_table(jobs_df, tasks_df)
    print_tasks_table(tasks_df, TASK_OP_ANNOTATE, "codelist-matching/annotate")
    print_tasks_table(tasks_df, TASK_OP_ASSESS,   "codelist-matching/assess-impact")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
