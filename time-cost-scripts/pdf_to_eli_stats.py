"""
pdf_to_eli_stats.py

Console statistics for the pdf-to-eli task operation.
Covers Bamberg and Flemish cities only.

The unit of analysis is the individual PDF:
  - Count    = total number of input PDFs (sum of expression counts across tasks)
  - Duration = per-PDF processing time (task duration divided by its PDF count)
  - Chars    = mean characters per PDF

Usage:
    python pdf_to_eli_stats.py \
        [--endpoint http://localhost:8890/sparql] \
        [--input-price 1.5] [--output-price 7.5]
"""

import argparse
import os
import sys

import pandas as pd

from pipeline_viz import (
    BATCH_SIZE,
    SPARQL_PREFIXES,
    _classify_city,
    _values_clause,
    fetch_governing_unit_names,
    fetch_tasks,
    merge_and_compute,
    sparql_query,
)

# eli: is not in pipeline_viz.SPARQL_PREFIXES, so we add it here.
_ELI_PREFIX = "PREFIX eli: <http://data.europa.eu/eli/ontology#>"

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

TASK_OPERATION = "http://lblod.data.gift/id/jobs/concept/TaskOperation/pdf-to-eli"

SYSTEM_PROMPT_CHARS  = 6_000
USER_PROMPT_CHARS    = 4_500
CHARS_PER_TOKEN      = 4
INPUT_PRICE_DEFAULT  = 1.5   # $ per 1M tokens
OUTPUT_PRICE_DEFAULT = 7.5   # $ per 1M tokens

CITIES = ["Bamberg", "Flemish cities"]


# ---------------------------------------------------------------------------
# SPARQL data fetching
# ---------------------------------------------------------------------------

def _reconstructed_pdf_length(contents: list[str]) -> int:
    """
    Given the expression contents produced from a single PDF, reconstruct
    the character count of the original extracted text.

    split_decisions builds each expression as:
        expression_i = intro_text + segment_i

    where intro_text is prepended to every expression.  The common prefix of
    all expression strings is therefore exactly intro_text.  Inverting:

        original_length = Σ len(expression_i) - (N - 1) × len(intro_text)

    For N = 1 this reduces to len(expression_0), which is trivially correct.
    """
    if len(contents) == 1:
        return len(contents[0])
    intro_len = len(os.path.commonprefix(contents))
    return sum(len(c) for c in contents) - (len(contents) - 1) * intro_len


def fetch_pdf_char_counts(endpoint: str, task_uris: list[str]) -> pd.DataFrame:
    """
    For each task URI, reconstruct the character count of each original input
    PDF by grouping output expressions by their ELI manifestation and applying
    the common-prefix reconstruction formula.

    Each manifestation corresponds to exactly one input PDF.  All expressions
    derived from the same PDF share an identical intro_text prefix (the preamble
    before the first segmented decision), so the original PDF length can be
    recovered without re-downloading the file or calling Tika.

    Returns DataFrame with columns:
        task_uri   – the task URI
        char_count – total reconstructed character count across all PDFs in the task
        expr_count – number of distinct manifestations (= number of input PDFs)

    Tasks with no output expressions are absent from the result.
    Queries are batched in groups of BATCH_SIZE.
    """
    all_rows: list[dict] = []

    for i in range(0, len(task_uris), BATCH_SIZE):
        batch = task_uris[i : i + BATCH_SIZE]
        values = _values_clause(batch)
        query = f"""
{SPARQL_PREFIXES}
{_ELI_PREFIX}

SELECT DISTINCT ?task ?manifestation ?content
WHERE {{
  VALUES ?task {{ {values} }}
  GRAPH ?g {{
    ?task task:resultsContainer ?container .
    ?container task:hasResource ?expression .
  }}
  GRAPH ?g2 {{
    ?expression eli:is_embodied_by ?manifestation ;
                epvoc:expressionContent ?content .
  }}
}}
"""
        bindings = sparql_query(endpoint, query)
        all_rows.extend(bindings)

    if not all_rows:
        return pd.DataFrame(columns=["task_uri", "char_count", "expr_count"])

    df = pd.DataFrame(all_rows).rename(columns={"task": "task_uri"})

    rows: list[dict] = []
    for task_uri, task_group in df.groupby("task_uri"):
        char_count = 0
        pdf_count  = 0
        for _, manif_group in task_group.groupby("manifestation"):
            char_count += _reconstructed_pdf_length(manif_group["content"].tolist())
            pdf_count  += 1
        rows.append({"task_uri": task_uri, "char_count": char_count, "expr_count": pdf_count})

    return pd.DataFrame(rows, columns=["task_uri", "char_count", "expr_count"])


# ---------------------------------------------------------------------------
# Core stats helper
# ---------------------------------------------------------------------------

def _pdf_stats(subset: pd.DataFrame) -> dict:
    """Compute per-PDF statistics for a city-group subset."""
    n_pdfs     = int(subset["expr_count"].sum())
    mean_chars = float(subset["char_count"].sum() / n_pdfs) if n_pdfs else 0.0
    mean_dur   = float(subset["duration_seconds"].sum() / n_pdfs) if n_pdfs else 0.0

    return {
        "n_pdfs":     n_pdfs,
        "mean_chars": mean_chars,
        "mean_dur":   mean_dur,
    }


# ---------------------------------------------------------------------------
# Print helpers
# ---------------------------------------------------------------------------

def print_summary(df: pd.DataFrame) -> None:
    """Print per-city summary statistics to stdout."""
    CW = [22, 8, 16, 10]
    header = (
        f"{'City':<{CW[0]}} {'PDFs':>{CW[1]}} {'Mean chars/PDF':>{CW[2]}}"
        f" {'Mean (s)':>{CW[3]}}"
    )
    sep = "-" * len(header)

    print("\n=== Summary statistics ===\n")
    print(header)
    print(sep)

    for city in CITIES:
        subset = df[df["city_type"] == city]
        if subset.empty:
            print(
                f"{'  ' + city:<{CW[0]}} {'0':>{CW[1]}} {'—':>{CW[2]}}"
                f" {'—':>{CW[3]}}"
            )
            continue
        s = _pdf_stats(subset)
        print(
            f"{'  ' + city:<{CW[0]}} {s['n_pdfs']:>{CW[1]},}"
            f" {s['mean_chars']:>{CW[2]},.0f}"
            f" {s['mean_dur']:>{CW[3]}.1f}"
        )


def print_cost(df: pd.DataFrame, input_price: float, output_price: float) -> None:
    """Print per-city cost estimate to stdout."""
    CW = [22, 8, 16, 13, 13, 13]
    header = (
        f"{'City':<{CW[0]}} {'PDFs':>{CW[1]}} {'Mean chars/PDF':>{CW[2]}}"
        f" {'Input cost':>{CW[3]}} {'Output cost':>{CW[4]}} {'Total cost':>{CW[5]}}"
    )
    sep = "-" * len(header)

    print("\n=== Cost estimate ===\n")
    print("Assumptions:")
    print(f"  - System prompt:  {SYSTEM_PROMPT_CHARS:,} characters")
    print(f"  - User prompt:    {USER_PROMPT_CHARS:,} characters")
    print(f"  - 1 token per {CHARS_PER_TOKEN} characters")
    print( "  - Output text ≈ input text (LLM only adds a few segmentation markers)")
    print(f"\n  Input price:  ${input_price} / 1M tokens")
    print(f"  Output price: ${output_price} / 1M tokens\n")
    print(header)
    print(sep)

    total_in = total_out = 0.0
    total_pdfs = 0

    for city in CITIES:
        subset = df[df["city_type"] == city]
        if subset.empty:
            print(
                f"{'  ' + city:<{CW[0]}} {'0':>{CW[1]}} {'—':>{CW[2]}}"
                f" {'—':>{CW[3]}} {'—':>{CW[4]}} {'—':>{CW[5]}}"
            )
            continue
        n_pdfs     = int(subset["expr_count"].sum())
        mean_chars = float(subset["char_count"].sum() / n_pdfs) if n_pdfs else 0.0
        ic = ((SYSTEM_PROMPT_CHARS + USER_PROMPT_CHARS + mean_chars) / CHARS_PER_TOKEN) * (input_price  / 1_000_000) * n_pdfs
        oc = (mean_chars / CHARS_PER_TOKEN) * (output_price / 1_000_000) * n_pdfs
        total_in   += ic
        total_out  += oc
        total_pdfs += n_pdfs
        print(
            f"{'  ' + city:<{CW[0]}} {n_pdfs:>{CW[1]},}"
            f" {mean_chars:>{CW[2]},.0f}"
            f" ${ic:>{CW[3]-1}.2f}"
            f" ${oc:>{CW[4]-1}.2f}"
            f" ${ic + oc:>{CW[5]-1}.2f}"
        )

    print(sep)
    total = total_in + total_out
    print(
        f"{'  Total':<{CW[0]}} {total_pdfs:>{CW[1]},}"
        f" {'—':>{CW[2]}}"
        f" ${total_in:>{CW[3]-1}.2f}"
        f" ${total_out:>{CW[4]-1}.2f}"
        f" ${total:>{CW[5]-1}.2f}"
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(args=None):
    parser = argparse.ArgumentParser(
        description=(
            "Console statistics for the pdf-to-eli task operation "
            "(Bamberg and Flemish cities)."
        )
    )
    parser.add_argument(
        "--endpoint",
        default="http://localhost:8890/sparql",
        metavar="URL",
        help="SPARQL endpoint URL (default: http://localhost:8890/sparql)",
    )
    parser.add_argument(
        "--input-price",
        type=float,
        default=INPUT_PRICE_DEFAULT,
        metavar="PRICE",
        help=f"Input token price in $ per 1M tokens (default: {INPUT_PRICE_DEFAULT})",
    )
    parser.add_argument(
        "--output-price",
        type=float,
        default=OUTPUT_PRICE_DEFAULT,
        metavar="PRICE",
        help=f"Output token price in $ per 1M tokens (default: {OUTPUT_PRICE_DEFAULT})",
    )
    parsed = parser.parse_args(args)

    print(f"Querying tasks for operation: {TASK_OPERATION}")
    tasks_df = fetch_tasks(parsed.endpoint, TASK_OPERATION)

    print("Reconstructing PDF character counts from output expressions...")
    lengths_df = fetch_pdf_char_counts(parsed.endpoint, tasks_df["task_uri"].tolist())

    print("Fetching governing unit names...")
    units_df = fetch_governing_unit_names(
        parsed.endpoint, tasks_df["job_uri"].unique().tolist()
    )

    print("Merging and computing durations...")
    df = merge_and_compute(tasks_df, lengths_df, units_df)

    if df.empty:
        print("ERROR: No valid data points remain after filtering.", file=sys.stderr)
        sys.exit(1)

    df["city_type"] = df["governing_unit"].apply(_classify_city)

    if df[df["city_type"].isin(CITIES)].empty:
        print("WARNING: No Bamberg or Flemish city tasks found.", file=sys.stderr)
        sys.exit(0)

    print_summary(df)
    print_cost(df, parsed.input_price, parsed.output_price)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
