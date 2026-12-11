"""
pipeline_viz.py

Scatter plot of task processing time vs. input character count,
coloured by local government. Queries Virtuoso via SSH-tunnelled
SPARQL endpoint (http://localhost:8890/sparql by default).

Usage:
    python pipeline_viz.py \
        --task-operation <URI> \
        [--endpoint http://localhost:8890/sparql] \
        [--output pipeline_viz.html]
"""

import argparse
import sys

import pandas as pd
import requests
import plotly.express as px


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

STATUS_SUCCESS = "http://redpencil.data.gift/id/concept/JobStatus/success"
BATCH_SIZE = 100

CITY_COLORS = {"Gent": "#2196F3", "Freiburg": "#FF5722"}

SDG_CODELIST_URI = "http://lblod.data.gift/id/conceptscheme/sdg-simple"
SDG_ANNOTATION_GRAPH = "http://mu.semte.ch/graphs/public/pdf"

SPARQL_PREFIXES = """
PREFIX task:  <http://redpencil.data.gift/vocabularies/tasks/>
PREFIX adms:  <http://www.w3.org/ns/adms#>
PREFIX dct:   <http://purl.org/dc/terms/>
PREFIX ext:   <http://mu.semte.ch/vocabularies/ext/>
PREFIX nfo:   <http://www.semanticdesktop.org/ontologies/2007/03/22/nfo#>
PREFIX epvoc: <https://data.europarl.europa.eu/def/epvoc#>
PREFIX skos:  <http://www.w3.org/2004/02/skos/core#>
"""


def sparql_query(endpoint: str, query: str) -> list[dict]:
    """
    POST a SPARQL SELECT query and return bindings as a list of dicts
    mapping variable names to their string values.

    Raises:
        SystemExit: if the endpoint is unreachable.
        requests.exceptions.HTTPError: on non-2xx responses.
    """
    try:
        response = requests.post(
            endpoint,
            data={"query": query, "format": "application/sparql-results+json"},
            headers={"Accept": "application/sparql-results+json"},
            timeout=120,
        )
    except requests.exceptions.ConnectionError as exc:
        print(f"ERROR: Cannot reach SPARQL endpoint at {endpoint}: {exc}", file=sys.stderr)
        sys.exit(1)
    response.raise_for_status()  # Raises HTTPError on 4xx/5xx; propagates to caller

    bindings = response.json().get("results", {}).get("bindings", [])
    return [
        {key: val["value"] for key, val in row.items()}
        for row in bindings
    ]


def fetch_tasks(endpoint: str, operation_uri: str, codelist_uri: str | None = None) -> pd.DataFrame:
    """
    Return all SUCCESS-status tasks with the given task:operation.

    If codelist_uri is provided, only tasks whose job has ext:codelist matching
    that URI are returned.

    Returns DataFrame with columns: task_uri, job_uri, created, modified.
    Exits with a message if no tasks are found.
    """
    if ">" in operation_uri:
        print(f"ERROR: Invalid task operation URI (contains '>'): {operation_uri}", file=sys.stderr)
        sys.exit(1)
    codelist_filter = f"?job ext:codelist <{codelist_uri}> ." if codelist_uri else ""
    query = f"""
{SPARQL_PREFIXES}
SELECT DISTINCT ?task ?job ?startedAt ?endedAt
WHERE {{
  GRAPH ?g {{
    ?task a task:Task ;
          task:operation <{operation_uri}> ;
          adms:status <{STATUS_SUCCESS}> ;
          dct:isPartOf ?job ;
          ext:startedAt ?startedAt ;
          ext:endedAt ?endedAt .
    {codelist_filter}
  }}
}}
"""
    bindings = sparql_query(endpoint, query)

    if not bindings:
        print(
            f"ERROR: No successful tasks found for operation <{operation_uri}>.\n"
            "Check that the SSH tunnel is running and the URI is correct.",
            file=sys.stderr,
        )
        sys.exit(1)

    df = pd.DataFrame(bindings).rename(
        columns={"task": "task_uri", "job": "job_uri",
                 "startedAt": "started_at", "endedAt": "ended_at"}
    )
    df["started_at"] = pd.to_datetime(df["started_at"], utc=True)
    df["ended_at"] = pd.to_datetime(df["ended_at"], utc=True)
    print(f"  Found {len(df)} successful tasks.")
    return df


def _values_clause(uris: list[str]) -> str:
    """Build a SPARQL VALUES clause body: <uri1> <uri2> ..."""
    return " ".join(f"<{uri}>" for uri in uris)


def fetch_expression_lengths(endpoint: str, task_uris: list[str]) -> pd.DataFrame:
    """
    For each task URI, follow inputContainer → hasResource → epvoc:expressionContent
    and return a DataFrame with columns: task_uri, char_count.

    Tasks with no expression content are absent from the result.
    Queries are batched in groups of BATCH_SIZE to avoid URI list limits.
    """
    all_rows = []

    for i in range(0, len(task_uris), BATCH_SIZE):
        batch = task_uris[i : i + BATCH_SIZE]
        values = _values_clause(batch)
        query = f"""
{SPARQL_PREFIXES}
SELECT ?task ?expression (SUM(STRLEN(?content)) AS ?chars)
WHERE {{
  VALUES ?task {{ {values} }}
  GRAPH ?g {{
    ?task task:inputContainer ?container .
    ?container task:hasResource ?expression .
  }}
  GRAPH ?g2 {{
    ?expression epvoc:expressionContent ?content .
  }}
}}
GROUP BY ?task ?expression
"""
        bindings = sparql_query(endpoint, query)
        all_rows.extend(bindings)

    if not all_rows:
        return pd.DataFrame(columns=["task_uri", "char_count", "expr_count"])

    df = pd.DataFrame(all_rows).rename(columns={"task": "task_uri"})
    df["chars"] = pd.to_numeric(df["chars"])
    # One row per (task, expression); aggregate to one row per task.
    df = df.groupby("task_uri", as_index=False).agg(
        char_count=("chars", "sum"),
        expr_count=("chars", "count"),
    )
    return df[["task_uri", "char_count", "expr_count"]]


def fetch_governing_unit_names(endpoint: str, job_uris: list[str]) -> pd.DataFrame:
    """
    For each job URI, find the task with index "0", follow its inputContainer
    → hasResource, and look up skos:prefLabel.

    Returns DataFrame with columns: job_uri, governing_unit.
    Jobs with no governing unit are absent (filled with "Unknown" in merge step).
    Queries are batched in groups of BATCH_SIZE.
    """
    all_rows = []

    for i in range(0, len(job_uris), BATCH_SIZE):
        batch = job_uris[i : i + BATCH_SIZE]
        values = _values_clause(batch)
        query = f"""
{SPARQL_PREFIXES}
SELECT DISTINCT ?job ?name
WHERE {{
  VALUES ?job {{ {values} }}
  GRAPH ?g {{
    ?firstTask dct:isPartOf ?job ;
               task:index "0" ;
               task:inputContainer ?container .
    ?container task:hasResource ?unit .
  }}
  GRAPH ?g2 {{
    ?unit skos:prefLabel ?name .
  }}
}}
"""
        bindings = sparql_query(endpoint, query)
        all_rows.extend(bindings)

    if not all_rows:
        return pd.DataFrame(columns=["job_uri", "governing_unit"])

    df = pd.DataFrame(all_rows).rename(
        columns={"job": "job_uri", "name": "governing_unit"}
    )
    return df.drop_duplicates(subset="job_uri")[["job_uri", "governing_unit"]]


def fetch_sdg_codelist_stats(endpoint: str, codelist_uri: str = SDG_CODELIST_URI) -> dict:
    """
    Query a concept scheme and return character statistics across all labels.

    Returns a dict with keys: sdg_count, total_chars, avg_chars.
    """
    query = f"""
{SPARQL_PREFIXES}
SELECT ?label
WHERE {{
  GRAPH ?g {{
    ?concept skos:inScheme <{codelist_uri}> ;
             skos:prefLabel ?label .
  }}
}}
"""
    bindings = sparql_query(endpoint, query)
    if not bindings:
        return {"sdg_count": 0, "total_chars": 0, "avg_chars": 0.0}

    labels = [row["label"] for row in bindings]
    total_chars = sum(len(lbl) for lbl in labels)
    return {
        "sdg_count": len(labels),
        "total_chars": total_chars,
        "avg_chars": total_chars / len(labels),
    }


def fetch_avg_sdgs_per_expression(
    endpoint: str, task_uris: list[str], codelist_uri: str = SDG_CODELIST_URI
) -> float:
    """
    For each task, follow inputContainer → expression and count how many
    annotations (oa:Annotation in the AI graph) exist for that expression
    for the given concept scheme.
    Returns the mean count across all expressions (0 for unannotated ones).

    Queries are batched in groups of BATCH_SIZE.
    """
    all_rows = []
    for i in range(0, len(task_uris), BATCH_SIZE):
        batch = task_uris[i : i + BATCH_SIZE]
        values = _values_clause(batch)
        query = f"""
{SPARQL_PREFIXES}
PREFIX oa: <http://www.w3.org/ns/oa#>

SELECT ?expression (COUNT(DISTINCT ?annotation) AS ?sdg_count)
WHERE {{
  VALUES ?task {{ {values} }}
  GRAPH ?g {{
    ?task task:inputContainer ?container .
    ?container task:hasResource ?expression .
  }}
  OPTIONAL {{
    GRAPH <{SDG_ANNOTATION_GRAPH}> {{
      ?annotation a oa:Annotation ;
                  oa:hasTarget ?expression ;
                  oa:hasBody ?concept ;
                  oa:motivatedBy oa:classifying .
    }}
    GRAPH ?g2 {{
      ?concept skos:inScheme <{codelist_uri}> .
    }}
  }}
}}
GROUP BY ?expression
"""
        bindings = sparql_query(endpoint, query)
        all_rows.extend(bindings)

    if not all_rows:
        return 0.0

    counts = [int(row["sdg_count"]) for row in all_rows]
    return sum(counts) / len(counts)


def merge_and_compute(
    tasks_df: pd.DataFrame,
    lengths_df: pd.DataFrame,
    units_df: pd.DataFrame,
) -> pd.DataFrame:
    """
    Merge the three DataFrames, compute duration_seconds, and filter out
    rows with missing character counts or non-positive durations.

    Returns DataFrame with columns:
        task_uri, job_uri, created, duration_seconds, char_count, governing_unit
    """
    df = tasks_df.merge(lengths_df, on="task_uri", how="left")
    df = df.merge(units_df, on="job_uri", how="left")
    df["governing_unit"] = df["governing_unit"].fillna("Unknown")

    df["duration_seconds"] = (
        df["ended_at"] - df["started_at"]
    ).dt.total_seconds()

    before = len(df)

    no_content = df["char_count"].isna()
    zero_duration = df["duration_seconds"] <= 0

    if no_content.sum() > 0:
        print(
            f"  WARNING: Dropped {no_content.sum()} task(s) with no expression content.",
            file=sys.stderr,
        )
    if zero_duration.sum() > 0:
        print(
            f"  WARNING: Dropped {zero_duration.sum()} task(s) with zero or negative duration.",
            file=sys.stderr,
        )

    df = df[~no_content & ~zero_duration].copy()
    df = df[["task_uri", "job_uri", "started_at", "duration_seconds", "char_count", "expr_count", "governing_unit"]]
    df["char_count"] = df["char_count"].astype(int)
    df["expr_count"] = df["expr_count"].astype(int)
    print(f"  {len(df)} tasks remain after filtering (dropped {before - len(df)}).")
    return df


def _format_duration(seconds: float) -> str:
    """Format a duration in seconds as 'Xm Ys'."""
    m = int(seconds) // 60
    s = int(seconds) % 60
    return f"{m}m {s}s"


def _classify_city(governing_unit: str) -> str:
    """Map a governing unit label to one of the four chart categories.

    Returns one of: "Gent", "Freiburg", "Bamberg", "Flemish cities".
    Matching is case-insensitive substring search.
    """
    lower = governing_unit.lower()
    if "gent" in lower:
        return "Gent"
    if "freiburg" in lower:
        return "Freiburg"
    if "bamberg" in lower:
        return "Bamberg"
    return "Flemish cities"


def build_chart(
    df: pd.DataFrame,
    operation_uri: str,
    sdg_stats: dict | None = None,
    avg_sdgs_per_expr: float = 0.0,
) -> str:
    """
    Build an interactive Plotly scatter chart and return a full HTML string.

    The HTML includes:
    - A scatter plot of Gent and Freiburg tasks only
      (X = char_count, Y = duration_seconds, colour = city type with fixed colours)
    - A stats summary table with fixed rows for Gent, Freiburg, Bamberg, Flemish cities
    """
    operation_name = operation_uri.rstrip("/").split("/")[-1]
    use_city_split = operation_name not in ("annotate", "assess-impact")

    df = df.copy()
    df["duration_fmt"] = df["duration_seconds"].apply(_format_duration)
    df["start_time"] = df["started_at"].dt.strftime("%Y-%m-%d %H:%M:%S UTC")

    if use_city_split:
        df["city_type"] = df["governing_unit"].apply(_classify_city)
        scatter_df = df[df["city_type"].isin(["Gent", "Freiburg"])].copy()
        fig = px.scatter(
            scatter_df,
            x="char_count",
            y="duration_seconds",
            color="city_type",
            color_discrete_map=CITY_COLORS,
            labels={
                "char_count": "Input size (characters)",
                "duration_seconds": "Processing time (s)",
                "city_type": "City",
            },
            title=f"Task analysis: {operation_name}",
        )
        fig.update_layout(legend_title_text="City")
        for trace in fig.data:
            mask = scatter_df["city_type"] == trace.name
            sub = scatter_df[mask]
            trace.customdata = sub[["task_uri", "job_uri", "start_time", "duration_fmt"]].values
            trace.hovertemplate = (
                "<b>%{fullData.name}</b><br>"
                "Input size: %{x:,} chars<br>"
                "Processing time: %{y:.1f} s<br>"
                "Duration: %{customdata[3]}<br>"
                "Start: %{customdata[2]}<br>"
                "<extra></extra>"
            )
    else:
        scatter_df = df.copy()
        fig = px.scatter(
            scatter_df,
            x="char_count",
            y="duration_seconds",
            labels={
                "char_count": "Input size (characters)",
                "duration_seconds": "Processing time (s)",
            },
            title=f"Task analysis: {operation_name}",
        )
        for trace in fig.data:
            trace.customdata = scatter_df[["task_uri", "job_uri", "start_time", "duration_fmt"]].values
            trace.hovertemplate = (
                "Input size: %{x:,} chars<br>"
                "Processing time: %{y:.1f} s<br>"
                "Duration: %{customdata[3]}<br>"
                "Start: %{customdata[2]}<br>"
                "<extra></extra>"
            )

    chart_html = fig.to_html(include_plotlyjs="inline", full_html=False, div_id="plotly-chart")

    # --- Stats table ---
    if use_city_split:
        def stats_full(subset: pd.DataFrame, label: str) -> dict:
            if subset.empty:
                return {
                    "City": label, "Count": 0,
                    "Mean (s)": "-", "Median (s)": "-", "p95 (s)": "-", "Mean chars": "-",
                }
            return {
                "City": label,
                "Count": len(subset),
                "Mean (s)": f"{subset['duration_seconds'].mean():.1f}",
                "Median (s)": f"{subset['duration_seconds'].median():.1f}",
                "p95 (s)": f"{subset['duration_seconds'].quantile(0.95):.1f}",
                "Mean chars": f"{subset['char_count'].mean():.0f}",
            }

        def stats_expr(subset: pd.DataFrame, label: str) -> dict:
            if subset.empty:
                return {
                    "City": label, "Count": 0,
                    "Mean (s)": "-", "Median (s)": "-", "p95 (s)": "-", "Mean chars": "-",
                }
            total_exprs = int(subset["expr_count"].sum())
            total_dur = subset["duration_seconds"].sum()
            total_chars = subset["char_count"].sum()
            return {
                "City": label,
                "Count": total_exprs,
                "Mean (s)": f"{total_dur / total_exprs:.1f}",
                "Median (s)": "-",
                "p95 (s)": "-",
                "Mean chars": f"{total_chars / total_exprs:.0f}",
            }

        rows = [
            stats_full(df[df["city_type"] == "Gent"], "Gent"),
            stats_full(df[df["city_type"] == "Freiburg"], "Freiburg"),
            stats_expr(df[df["city_type"] == "Bamberg"], "Bamberg"),
            stats_expr(df[df["city_type"] == "Flemish cities"], "Flemish cities"),
        ]
        stats_df = pd.DataFrame(rows)
    else:
        total_exprs_stats = int(df["expr_count"].sum()) if not df.empty else 0
        if df.empty:
            row = {"Expressions": 0, "Mean (s)": "-", "Median (s)": "-", "p95 (s)": "-", "Mean chars": "-"}
        else:
            row = {
                "Expressions": total_exprs_stats,
                "Mean (s)": f"{df['duration_seconds'].mean():.1f}",
                "Median (s)": f"{df['duration_seconds'].median():.1f}",
                "p95 (s)": f"{df['duration_seconds'].quantile(0.95):.1f}",
                "Mean chars": f"{df['char_count'].mean():.0f}",
            }
        stats_df = pd.DataFrame([row])

    table_html = stats_df.to_html(index=False, border=1, classes="stats-table")

    # Shared data for all cost calculators
    total_expressions = int(df["expr_count"].sum()) if not df.empty else 0
    mean_chars_per_expr = (
        df["char_count"].sum() / df["expr_count"].sum() if total_expressions > 0 else 0.0
    )

    # Cost calculator — built as a separate string so its resolved JS braces
    # are safe inside the outer full_html f-string.
    cost_section_html = ""

    if operation_name == "segmenting":
        city_rows = []
        for city in ["Gent", "Freiburg", "Bamberg", "Flemish cities"]:
            subset = df[df["city_type"] == city]
            n  = int(subset["expr_count"].sum()) if not subset.empty else 0
            mc = float(subset["char_count"].sum() / subset["expr_count"].sum()) if n > 0 else 0.0
            city_rows.append((city, n, mc))

        city_table_rows_html = ""
        for i, (city, n, mc) in enumerate(city_rows):
            n_disp  = f"{n:,}"     if n > 0 else "0"
            mc_disp = f"{mc:,.0f}" if n > 0 else "—"
            city_table_rows_html += (
                f"  <tr><td>{city}</td><td>{n_disp}</td><td>{mc_disp}</td>"
                f'<td id="r-input-{i}"></td><td id="r-output-{i}"></td>'
                f'<td id="r-total-{i}"></td></tr>\n'
            )

        city_n_js  = "[" + ", ".join(str(n)      for _, n, _  in city_rows) + "]"
        city_mc_js = "[" + ", ".join(f"{mc:.1f}" for _, _, mc in city_rows) + "]"
        n_cities   = len(city_rows)
        cost_section_html = f"""  <h2>Cost calculator</h2>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">Assumptions:</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>System prompt: 6,000 characters</li>
    <li>User prompt: 4,500 characters</li>
    <li>1 token per 4 characters</li>
    <li>Output text &asymp; input text (the LLM only adds a few segmentation markers, so the extra tokens are neglected)</li>
  </ul>
  <table class="cost-table">
    <tr>
      <td>Input price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-input-price" value="1.5" step="0.1" min="0"></td>
    </tr>
    <tr>
      <td>Output price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-output-price" value="7.5" step="0.1" min="0"></td>
    </tr>
  </table>
  <table class="cost-table" style="margin-top:12px">
    <tr>
      <th>City</th><th>Expressions</th><th>Mean chars</th>
      <th>Input cost</th><th>Output cost</th><th>Total cost</th>
    </tr>
{city_table_rows_html}  <tr>
      <td><strong>Total</strong></td>
      <td><strong>{total_expressions:,}</strong></td>
      <td>—</td>
      <td id="r-input-total"></td>
      <td id="r-output-total"></td>
      <td id="r-total-total"></td>
    </tr>
  </table>
  <script>
    (function() {{
      var N_CITIES = {n_cities};
      var CITY_N  = {city_n_js};
      var CITY_MC = {city_mc_js};
      function fmt(v) {{ return '$' + v.toFixed(2); }}
      function calc() {{
        var ip = parseFloat(document.getElementById('cost-input-price').value)  || 0;
        var op = parseFloat(document.getElementById('cost-output-price').value) || 0;
        var totalIn = 0, totalOut = 0;
        for (var i = 0; i < N_CITIES; i++) {{
          var n  = CITY_N[i];
          var mc = CITY_MC[i];
          if (n > 0) {{
            var ic = ((6000 + 4500 + mc) / 4) * (ip / 1e6) * n;
            var oc = (mc / 4) * (op / 1e6) * n;
            document.getElementById('r-input-'  + i).textContent = fmt(ic);
            document.getElementById('r-output-' + i).textContent = fmt(oc);
            document.getElementById('r-total-'  + i).innerHTML   = '<strong>' + fmt(ic + oc) + '</strong>';
            totalIn  += ic;
            totalOut += oc;
          }} else {{
            document.getElementById('r-input-'  + i).textContent = '—';
            document.getElementById('r-output-' + i).textContent = '—';
            document.getElementById('r-total-'  + i).textContent = '—';
          }}
        }}
        document.getElementById('r-input-total').textContent  = fmt(totalIn);
        document.getElementById('r-output-total').textContent = fmt(totalOut);
        document.getElementById('r-total-total').innerHTML    = '<strong>' + fmt(totalIn + totalOut) + '</strong>';
      }}
      document.getElementById('cost-input-price').addEventListener('input', calc);
      document.getElementById('cost-output-price').addEventListener('input', calc);
      calc();
    }})();
  </script>
"""

    elif operation_name == "annotate" and sdg_stats:
        sdg_count   = sdg_stats["sdg_count"]
        total_sdg_c = sdg_stats["total_chars"]
        avg_sdg_c   = sdg_stats["avg_chars"]
        cost_section_html = f"""  <h2>Cost calculator</h2>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">Assumptions:</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>System prompt: 150 characters</li>
    <li>Fixed user prompt: 450 characters</li>
    <li>Full codelist sent per call: {sdg_count} labels &mdash; {total_sdg_c:,} total characters, avg {avg_sdg_c:.0f} chars/label</li>
    <li>1 token per 4 characters</li>
  </ul>
  <table class="cost-table">
    <tr>
      <td>Input price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-input-price" value="0.1" step="0.1" min="0"></td>
    </tr>
    <tr>
      <td>Output price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-output-price" value="0.3" step="0.1" min="0"></td>
    </tr>
    <tr>
      <td>Avg labels matched per expression</td>
      <td><input class="cost-input" type="number" id="cost-avg-sdgs" value="{avg_sdgs_per_expr:.2f}" step="0.01" min="0"></td>
    </tr>
  </table>
  <table class="cost-table" style="margin-top:12px">
    <tr>
      <th>Expressions</th><th>Mean chars</th>
      <th>Input cost</th><th>Output cost</th><th>Total cost</th>
    </tr>
    <tr>
      <td><strong>{total_expressions:,}</strong></td>
      <td>{mean_chars_per_expr:.0f}</td>
      <td id="r-input-total"></td>
      <td id="r-output-total"></td>
      <td id="r-total-total"></td>
    </tr>
  </table>
  <script>
    (function() {{
      var N         = {total_expressions};
      var MC        = {mean_chars_per_expr:.1f};
      var TOTAL_SDG = {total_sdg_c};
      var AVG_SDG   = {avg_sdg_c:.1f};
      function fmt(v) {{ return '$' + v.toFixed(2); }}
      function calc() {{
        var ip       = parseFloat(document.getElementById('cost-input-price').value) || 0;
        var op       = parseFloat(document.getElementById('cost-output-price').value) || 0;
        var avg_sdgs = parseFloat(document.getElementById('cost-avg-sdgs').value)    || 0;
        var ic = (150 + 450 + TOTAL_SDG + MC) / 4 * (ip / 1e6) * N;
        var oc = (avg_sdgs * AVG_SDG) / 4 * (op / 1e6) * N;
        document.getElementById('r-input-total').textContent  = fmt(ic);
        document.getElementById('r-output-total').textContent = fmt(oc);
        document.getElementById('r-total-total').innerHTML    = '<strong>' + fmt(ic + oc) + '</strong>';
      }}
      document.getElementById('cost-input-price').addEventListener('input', calc);
      document.getElementById('cost-output-price').addEventListener('input', calc);
      document.getElementById('cost-avg-sdgs').addEventListener('input', calc);
      calc();
    }})();
  </script>
"""

    elif operation_name == "assess-impact" and sdg_stats:
        avg_sdg_c = sdg_stats["avg_chars"]
        cost_section_html = f"""  <h2>Cost calculator</h2>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">Assumptions:</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>System prompt: 1,000 characters</li>
    <li>Fixed user prompt: 100 characters</li>
    <li>One label per call (avg {avg_sdg_c:.0f} characters)</li>
    <li>Called once per (expression &times; label) pair</li>
    <li>ImpactAssessment output size: configurable below</li>
    <li>1 token per 4 characters</li>
  </ul>
  <table class="cost-table">
    <tr>
      <td>Input price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-input-price" value="0.1" step="0.1" min="0"></td>
    </tr>
    <tr>
      <td>Output price ($ / 1M tokens)</td>
      <td><input class="cost-input" type="number" id="cost-output-price" value="0.3" step="0.1" min="0"></td>
    </tr>
    <tr>
      <td>Avg labels per expression</td>
      <td><input class="cost-input" type="number" id="cost-avg-sdgs" value="{avg_sdgs_per_expr:.2f}" step="0.01" min="0"></td>
    </tr>
    <tr>
      <td>ImpactAssessment output size (chars)</td>
      <td><input class="cost-input" type="number" id="cost-impact-chars" value="1500" step="100" min="0"></td>
    </tr>
  </table>
  <table class="cost-table" style="margin-top:12px">
    <tr>
      <th>Expressions</th><th>Mean chars</th>
      <th>Input cost</th><th>Output cost</th><th>Total cost</th>
    </tr>
    <tr>
      <td><strong>{total_expressions:,}</strong></td>
      <td>{mean_chars_per_expr:.0f}</td>
      <td id="r-input-total"></td>
      <td id="r-output-total"></td>
      <td id="r-total-total"></td>
    </tr>
  </table>
  <script>
    (function() {{
      var N        = {total_expressions};
      var MC       = {mean_chars_per_expr:.1f};
      var AVG_SDG  = {avg_sdg_c:.1f};
      function fmt(v) {{ return '$' + v.toFixed(2); }}
      function calc() {{
        var ip       = parseFloat(document.getElementById('cost-input-price').value)  || 0;
        var op       = parseFloat(document.getElementById('cost-output-price').value) || 0;
        var avg_sdgs = parseFloat(document.getElementById('cost-avg-sdgs').value)     || 0;
        var impact_c = parseFloat(document.getElementById('cost-impact-chars').value) || 0;
        var ic = (1000 + 100 + AVG_SDG + MC) / 4 * avg_sdgs * (ip / 1e6) * N;
        var oc = (impact_c / 4) * avg_sdgs * (op / 1e6) * N;
        document.getElementById('r-input-total').textContent  = fmt(ic);
        document.getElementById('r-output-total').textContent = fmt(oc);
        document.getElementById('r-total-total').innerHTML    = '<strong>' + fmt(ic + oc) + '</strong>';
      }}
      document.getElementById('cost-input-price').addEventListener('input', calc);
      document.getElementById('cost-output-price').addEventListener('input', calc);
      document.getElementById('cost-avg-sdgs').addEventListener('input', calc);
      document.getElementById('cost-impact-chars').addEventListener('input', calc);
      calc();
    }})();
  </script>
"""

    full_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>Task analysis: {operation_name}</title>
  <style>
    body {{ font-family: sans-serif; margin: 32px; }}
    h2 {{ margin-top: 32px; }}
    .stats-table {{ border-collapse: collapse; font-size: 13px; }}
    .stats-table th, .stats-table td {{ padding: 6px 12px; border: 1px solid #ccc; }}
    .stats-table th {{ background: #f0f0f0; text-align: center; }}
    .cost-table {{ border-collapse: collapse; font-size: 13px; margin-top: 8px; }}
    .cost-table th, .cost-table td {{ padding: 6px 12px; border: 1px solid #ccc; }}
    .cost-table th {{ background: #f0f0f0; text-align: center; }}
    .cost-input {{ width: 80px; font-size: 13px; padding: 4px 6px; border: 1px solid #ccc; border-radius: 3px; }}
    #click-info {{ margin-top: 8px; padding: 12px 16px; background: #f0f4ff; border: 1px solid #c0c8e8; border-radius: 6px; display: none; }}
    #click-info label {{ display: block; font-size: 12px; color: #555; margin-bottom: 4px; }}
    #click-info input {{ width: 100%; font-family: monospace; font-size: 12px; padding: 4px 6px; border: 1px solid #ccc; border-radius: 3px; background: white; }}
  </style>
</head>
<body>
  {chart_html}
  <div id="click-info">
    <strong>Clicked point</strong>
    <label style="margin-top:8px">Task URI</label>
    <input type="text" id="task-uri" readonly>
    <label style="margin-top:6px">Job URI</label>
    <input type="text" id="job-uri" readonly>
  </div>
  <script>
    document.getElementById('plotly-chart').on('plotly_click', function(data) {{
      var pt = data.points[0];
      if (pt.customdata) {{
        document.getElementById('task-uri').value = pt.customdata[0];
        document.getElementById('job-uri').value = pt.customdata[1];
        document.getElementById('click-info').style.display = 'block';
      }}
    }});
  </script>
  <h2>Summary statistics</h2>
  {table_html}
{cost_section_html}</body>
</html>
"""
    return full_html


def main(args=None):
    parser = argparse.ArgumentParser(
        description="Scatter plot of task processing time vs. input size."
    )
    parser.add_argument(
        "--task-operation",
        required=True,
        metavar="URI",
        help="Task operation URI, e.g. http://lblod.data.gift/id/jobs/concept/TaskOperation/translating",
    )
    parser.add_argument(
        "--endpoint",
        default="http://localhost:8890/sparql",
        metavar="URL",
        help="SPARQL endpoint URL (default: http://localhost:8890/sparql)",
    )
    parser.add_argument(
        "--output",
        default="pipeline_viz.html",
        metavar="FILE",
        help="Output HTML file (default: pipeline_viz.html)",
    )
    parser.add_argument(
        "--codelist-uri",
        default=SDG_CODELIST_URI,
        metavar="URI",
        help=f"Concept scheme URI for annotate/assess-impact cost stats (default: {SDG_CODELIST_URI})",
    )
    parsed = parser.parse_args(args)

    operation_name = parsed.task_operation.rstrip("/").split("/")[-1]
    uses_codelist = operation_name in ("annotate", "assess-impact")

    print(f"Querying tasks for operation: {parsed.task_operation}")
    tasks_df = fetch_tasks(
        parsed.endpoint,
        parsed.task_operation,
        codelist_uri=parsed.codelist_uri if uses_codelist else None,
    )

    print("Fetching expression lengths...")
    lengths_df = fetch_expression_lengths(parsed.endpoint, tasks_df["task_uri"].tolist())

    print("Fetching governing unit names...")
    units_df = fetch_governing_unit_names(parsed.endpoint, tasks_df["job_uri"].unique().tolist())

    print("Merging and computing durations...")
    df = merge_and_compute(tasks_df, lengths_df, units_df)

    if df.empty:
        print("ERROR: No valid data points remain after filtering. Nothing to plot.", file=sys.stderr)
        sys.exit(1)

    sdg_stats: dict | None = None
    avg_sdgs_per_expr: float = 0.0
    if uses_codelist:
        print(f"Fetching codelist stats for: {parsed.codelist_uri}")
        sdg_stats = fetch_sdg_codelist_stats(parsed.endpoint, parsed.codelist_uri)
        print(
            f"  {sdg_stats['sdg_count']} concepts — "
            f"total {sdg_stats['total_chars']:,} chars, "
            f"avg {sdg_stats['avg_chars']:.0f} chars/concept"
        )
        print("Fetching avg concepts per expression...")
        avg_sdgs_per_expr = fetch_avg_sdgs_per_expression(
            parsed.endpoint, tasks_df["task_uri"].tolist(), parsed.codelist_uri
        )
        print(f"  Avg {avg_sdgs_per_expr:.2f} concepts per expression")

    print("Building chart...")
    html = build_chart(df, parsed.task_operation, sdg_stats=sdg_stats, avg_sdgs_per_expr=avg_sdgs_per_expr)

    with open(parsed.output, "w", encoding="utf-8") as f:
        f.write(html)

    print(f"Done! Chart saved to: {parsed.output}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
