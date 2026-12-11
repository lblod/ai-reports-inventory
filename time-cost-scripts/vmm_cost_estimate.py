"""
vmm_cost_estimate.py

Cost estimate for the VMM codelist annotation (VAP klimaatadaptatie).

How the estimate works (one LLM call per actieplan):
    input chars  = system prompt + user prompt, where the user prompt is the
                   configured template filled with the real code list, the
                   real action codes and the real decision text
    output chars = the action codes returned, plus the matched codes
    tokens       = chars / 4
    cost         = tokens x price per 1M tokens, summed over all actieplannen

The prompt template is read from the service config, and the code list, action
codes and decision text are rebuilt the way the labeling service builds them
(src/task/codelist.py and src/task/annotate.py on the vmm branch).

Usage:
    python vmm_cost_estimate.py [--endpoint http://localhost:8890/sparql]
                                [--limit 200]
"""

import argparse
import json
import statistics
import sys
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VAP_CODELIST_URI = "http://lblod.data.gift/id/conceptscheme/vap-klimaatadaptatie"
TEXT_PROPERTY = "https://data.europarl.europa.eu/def/epvoc#expressionContent"
# The VMM data stores schema:code under http://schema.org/ (migration 20260929161842
# rewrote https to http), while the labeling service prefix is https://schema.org/.
SCHEMA_NS = "http://schema.org/"
DEFAULT_CONFIG = (
    Path(__file__).parent / "app-vmm" / "config" / "codelist" / "config-openai.json"
)

CHARS_PER_TOKEN = 4
BATCH_SIZE = 50

# USD per 1M tokens: (input, output)
PRICES = {"gpt-5.6-luna": (0.2, 1.2)}

PREFIXES = """
PREFIX task:   <http://redpencil.data.gift/vocabularies/tasks/>
PREFIX dct:    <http://purl.org/dc/terms/>
PREFIX ext:    <http://mu.semte.ch/vocabularies/ext/>
PREFIX skos:   <http://www.w3.org/2004/02/skos/core#>
PREFIX rdf:    <http://www.w3.org/1999/02/22-rdf-syntax-ns#>
PREFIX oa:     <http://www.w3.org/ns/oa#>
PREFIX eli:    <http://data.europa.eu/eli/ontology#>
PREFIX eli-dl: <http://data.europa.eu/eli/eli-draft-legislation-ontology#>
PREFIX schema: <__SCHEMA_NS__>
PREFIX epvoc:  <https://data.europarl.europa.eu/def/epvoc#>
PREFIX vmm:    <http://lblod.data.gift/vocabularies/vmm/>
"""


# ---------------------------------------------------------------------------
# SPARQL helper
# ---------------------------------------------------------------------------

def sparql_query(endpoint: str, query: str) -> list[dict]:
    """POST a SELECT query, return rows as {variable: string value}."""
    try:
        response = requests.post(
            endpoint,
            data={"query": query, "format": "application/sparql-results+json"},
            headers={"Accept": "application/sparql-results+json"},
            timeout=300,
        )
    except requests.exceptions.ConnectionError as exc:
        print(f"ERROR: Cannot reach SPARQL endpoint at {endpoint}: {exc}", file=sys.stderr)
        sys.exit(1)
    response.raise_for_status()
    bindings = response.json().get("results", {}).get("bindings", [])
    return [{k: v["value"] for k, v in row.items()} for row in bindings]


def _values(uris: list[str]) -> str:
    return " ".join(f"<{u}>" for u in uris)


def _batches(items: list, size: int):
    for i in range(0, len(items), size):
        yield items[i:i + size]


# ---------------------------------------------------------------------------
# Prompt template (from the service config)
# ---------------------------------------------------------------------------

def load_prompt(config_path: Path, codelist_uri: str) -> tuple[str, str]:
    """Return (system_message, user_template) for the codelist, else the default."""
    prompts = json.loads(config_path.read_text(encoding="utf-8"))["codelist_prompts"]
    entry = prompts.get(codelist_uri) or prompts["default"]
    return entry["system_message"], entry["user_message"]


# ---------------------------------------------------------------------------
# Code list (same query and string as Codelist.from_uri / get_labels_with_definitions)
# ---------------------------------------------------------------------------

CODELIST_QUERY = """
SELECT DISTINCT ?concept ?code ?definition
WHERE {
    ?concept skos:inScheme <__URI__> ;
             skos:prefLabel ?prefLabel .
    FILTER(LANG(?prefLabel) = "en" || LANG(?prefLabel) = "")
    OPTIONAL { ?concept skos:notation ?notation . }
    BIND(COALESCE(STR(?notation), STR(?prefLabel)) AS ?code)
    OPTIONAL {
        ?concept skos:definition ?rawDefinition .
        FILTER(LANG(?rawDefinition) = "en" || LANG(?rawDefinition) = "")
    }
    BIND(STR(?rawDefinition) AS ?definition)
}
"""


def build_code_list(rows: list[dict]) -> tuple[str, list[str]]:
    """Return (code_list_string_sent_to_the_llm, list_of_codes)."""
    entries = [(r["code"], r.get("definition")) for r in rows if "concept" in r and "code" in r]
    labels = [code for code, _ in entries]
    definitions = {code: d for code, d in entries if d}
    if definitions:
        text = f"{labels}\n\nLabel descriptions:\n{definitions}"
    else:
        text = str(labels)
    return text, labels


def fetch_code_list(endpoint: str, codelist_uri: str) -> tuple[str, list[str]]:
    query = PREFIXES + CODELIST_QUERY.replace("__URI__", codelist_uri)
    rows = sparql_query(endpoint, query)
    if not rows:
        print(f"ERROR: No concepts found for <{codelist_uri}>.", file=sys.stderr)
        sys.exit(1)
    return build_code_list(rows)


# ---------------------------------------------------------------------------
# Decisions = actieplan expressions
# ---------------------------------------------------------------------------

def fetch_decisions(endpoint: str) -> list[str]:
    query = PREFIXES + """
SELECT DISTINCT ?expr
WHERE {
  GRAPH ?g {
    ?work eli:work_type vmm:Actieplan ;
          eli:is_realized_by ?expr .
    ?expr a eli:Expression .
  }
}
ORDER BY ?expr
"""
    return [r["expr"] for r in sparql_query(endpoint, query)]


# ---------------------------------------------------------------------------
# Decision text (same query and assembly as fetch_text_with_property_path)
# ---------------------------------------------------------------------------

TEXT_QUERY = """
SELECT ?s ?title ?description ?decision_basis ?content ?title_code ?work_type
       (GROUP_CONCAT(DISTINCT ?_member_text; separator="\\n\\n") AS ?member_content)
WHERE {
    GRAPH ?graph {
        VALUES ?s { __VALUES__ }
        ?s rdf:type eli:Expression .
        OPTIONAL { ?s eli:title ?title }
        OPTIONAL { ?s eli:description ?description }
        OPTIONAL { ?s eli-dl:decision_basis ?decision_basis }
        OPTIONAL { ?s <__PROP__> ?content }
        OPTIONAL {
            ?_work eli:is_realized_by ?s ;
                   eli:work_type ?work_type .
        }
        OPTIONAL { ?s schema:code ?title_code }
        OPTIONAL {
            ?_work eli:is_realized_by ?s ;
                   eli:has_member ?_member_work .
            ?_member_work eli:is_realized_by ?_member_expr .
            ?_member_expr a eli:Expression .
            OPTIONAL { ?_member_expr eli:title ?_m_title }
            OPTIONAL { ?_member_expr schema:code ?_m_code }
            OPTIONAL { ?_member_expr eli:description ?_m_description }
            OPTIONAL { ?_member_expr <__PROP__> ?_m_content }

            BIND(CONCAT(
                COALESCE(STR(?_m_code), ""), "\\n",
                COALESCE(STR(?_m_title), ""), "\\n",
                COALESCE(STR(?_m_description), ""), "\\n",
                COALESCE(STR(?_m_content), "")
            ) AS ?_member_text)
        }
    }
}
GROUP BY ?s ?title ?description ?decision_basis ?content ?title_code ?work_type
"""


def assemble_expression_text(binding: dict) -> str:
    """Copy of CodeListTask.assemble_expression_text on the vmm branch."""
    parts: list[str] = []

    code = binding.get("title_code", "")
    work_type_raw = binding.get("work_type", "")
    work_type = work_type_raw.rsplit("/", 1)[-1] if work_type_raw else ""

    if work_type or code:
        parts.append(f"{work_type} [{code}]" if code else work_type)

    for field in ("title", "description", "decision_basis", "content"):
        val = binding.get(field, "")
        if val:
            parts.append(val)

    member_content = binding.get("member_content", "")
    if member_content:
        parts.append(member_content)

    lines: list[str] = []
    seen_lines: set[str] = set()
    for part in parts:
        for raw_line in part.splitlines():
            line = raw_line.strip()
            if not line:
                if lines and lines[-1]:
                    lines.append("")
                continue
            normalized = " ".join(line.split()).casefold()
            if normalized in seen_lines:
                continue
            seen_lines.add(normalized)
            lines.append(line)

    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def fetch_texts(endpoint: str, exprs: list[str], prop_uri: str) -> dict[str, str]:
    """Decision text per expression, as sent to the LLM."""
    rows_by_expr: dict[str, list[dict]] = {}
    query = PREFIXES + TEXT_QUERY.replace("__PROP__", prop_uri)
    for batch in _batches(exprs, BATCH_SIZE):
        for row in sparql_query(endpoint, query.replace("__VALUES__", _values(batch))):
            rows_by_expr.setdefault(row["s"], []).append(row)
    return {
        e: "\n\n".join(t for t in (assemble_expression_text(b) for b in rows_by_expr.get(e, [])) if t)
        for e in exprs
    }


# ---------------------------------------------------------------------------
# Action codes (same as fetch_member_expression_mapping)
# ---------------------------------------------------------------------------

def fetch_action_codes(endpoint: str, exprs: list[str]) -> dict[str, list[str]]:
    codes: dict[str, list[str]] = {e: [] for e in exprs}
    for batch in _batches(exprs, BATCH_SIZE):
        query = PREFIXES + f"""
SELECT ?source ?code
WHERE {{
  VALUES ?source {{ {_values(batch)} }}
  GRAPH ?graph {{
    ?work eli:is_realized_by ?source ;
          eli:has_member ?memberWork .
    ?memberWork eli:is_realized_by ?memberExpr .
    ?memberExpr a eli:Expression ;
                schema:code ?code .
  }}
}}
"""
        for row in sparql_query(endpoint, query):
            if row["code"] not in codes[row["source"]]:
                codes[row["source"]].append(row["code"])

    # The service falls back to the decision's own code, then the URI fragment.
    missing = [e for e, c in codes.items() if not c]
    for batch in _batches(missing, BATCH_SIZE):
        query = PREFIXES + f"""
SELECT ?source ?code
WHERE {{
  VALUES ?source {{ {_values(batch)} }}
  GRAPH ?graph {{ ?source schema:code ?code . }}
}}
"""
        for row in sparql_query(endpoint, query):
            if not codes[row["source"]]:
                codes[row["source"]].append(row["code"])
    for e in missing:
        if not codes[e]:
            codes[e].append(e.rsplit("/", 1)[-1])
    return codes


# ---------------------------------------------------------------------------
# Matches per decision (existing annotations on the member actions)
# ---------------------------------------------------------------------------

def fetch_match_counts(endpoint: str, exprs: list[str], codelist_uri: str) -> dict[str, int]:
    counts = {e: 0 for e in exprs}
    for batch in _batches(exprs, BATCH_SIZE):
        query = PREFIXES + f"""
SELECT ?source (COUNT(DISTINCT ?ann) AS ?n)
WHERE {{
  VALUES ?source {{ {_values(batch)} }}
  GRAPH ?g {{
    ?work eli:is_realized_by ?source ;
          eli:has_member ?memberWork .
    ?memberWork eli:is_realized_by ?memberExpr .
  }}
  GRAPH ?g2 {{
    ?ann a oa:Annotation ;
         oa:hasTarget ?memberExpr ;
         oa:motivatedBy oa:classifying ;
         oa:hasBody ?concept .
  }}
  GRAPH ?g3 {{ ?concept skos:inScheme <{codelist_uri}> . }}
}}
GROUP BY ?source
"""
        for row in sparql_query(endpoint, query):
            counts[row["source"]] = int(row["n"])
    return counts


# ---------------------------------------------------------------------------
# Estimate
# ---------------------------------------------------------------------------

def estimate_call(fixed_chars: int, code_list_chars: int, avg_code_chars: float,
                  text: str, actions: list[str], n_matches: int) -> tuple[int, int]:
    """Return (input_chars, output_chars) for one decision.

    fixed_chars = system prompt + fixed user prompt. List punctuation and JSON
    wrapper characters are left out as small next to the code list.
    """
    action_chars = sum(len(a) for a in actions)
    input_chars = fixed_chars + code_list_chars + action_chars + len(text)
    output_chars = action_chars + round(n_matches * avg_code_chars)
    return input_chars, output_chars


def cost_usd(tokens_in: float, tokens_out: float, price_in: float, price_out: float) -> float:
    return tokens_in / 1e6 * price_in + tokens_out / 1e6 * price_out


# ---------------------------------------------------------------------------
# HTML report
# ---------------------------------------------------------------------------

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <title>VMM codelist labeling: cost estimate</title>
  <style>
    body { font-family: sans-serif; margin: 32px; }
    h2 { margin-top: 32px; }
    .stats-table, .cost-table { border-collapse: collapse; font-size: 13px; margin-top: 8px; }
    .stats-table th, .stats-table td, .cost-table th, .cost-table td { padding: 6px 12px; border: 1px solid #ccc; }
    .stats-table th, .cost-table th { background: #f0f0f0; text-align: center; }
    .cost-input { width: 80px; font-size: 13px; padding: 4px 6px; border: 1px solid #ccc; border-radius: 3px; }
  </style>
</head>
<body>
  <h1 style="font-size:22px">VMM codelist labeling: cost estimate</h1>
  <p style="font-size:13px;max-width:820px">An AI model reads each VMM actieplan (action plan) and assigns labels from the
     climate adaptation code list (<code>__CODELIST__</code>). This page estimates what that costs.
     Each actieplan is sent to the model in one request (a "call").</p>

  <h2>Summary statistics</h2>
  <table class="stats-table">
    <tr><th>Actieplannen measured</th><th>Mean actions per actieplan</th><th>Mean decision text (chars)</th><th>Mean labels assigned per actieplan</th></tr>
    <tr><td>__N_MEASURED__</td><td>__MEAN_ACTIONS__</td><td>__MEAN_TEXT__</td><td>__MEAN_MATCHES__</td></tr>
  </table>

  <h2>Cost calculator</h2>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">What is sent to the AI per call (input):</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>Instructions: system prompt (__SYSTEM__ chars) and fixed user prompt (__USER_FIXED__ chars), the same text in every call</li>
    <li>Code list: the __N_CODES__ labels the AI can choose from (such as A1.1), each with a description, __CODE_LIST__ chars.
        It is repeated in every call and is __CODE_SHARE__% of the input, so it drives the cost</li>
    <li>Action codes: the IDs of the actions inside the actieplan (such as 1.1_1.1.5), needed because the AI answers per action.
        __MEAN_ACTIONS__ actions &times; __ACTION_LEN__ chars = __ACTION_CHARS__ chars</li>
    <li>Decision text: the text of the actieplan, __MEAN_TEXT__ chars on average</li>
  </ul>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">What comes back from the AI per call (output):</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>For each action code, the labels that apply. Size = action codes (__ACTION_CHARS__ chars) + labels assigned &times; __AVG_CODE__ chars per label (the label itself, such as A1.1, without its description)</li>
  </ul>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">Assumptions:</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>4 characters = 1 token</li>
    <li>Prices are those of gpt-5.6-luna and can be changed below</li>
  </ul>
  <p style="font-size:13px;font-weight:bold;margin:8px 0 4px">Formula:</p>
  <ul style="font-size:13px;margin:0 0 12px;padding-left:20px">
    <li>Cost = (input chars / 4 &times; input price + output chars / 4 &times; output price) / 1,000,000 &times; calls</li>
    <li>Prices are in dollars per 1 million tokens</li>
  </ul>
  <table class="cost-table">
    <tr><td>Input price ($ / 1M tokens)</td>
        <td><input class="cost-input" type="number" id="cost-input-price" value="__PRICE_IN__" step="0.1" min="0"></td></tr>
    <tr><td>Output price ($ / 1M tokens)</td>
        <td><input class="cost-input" type="number" id="cost-output-price" value="__PRICE_OUT__" step="0.1" min="0"></td></tr>
    <tr><td>Labels assigned per actieplan</td>
        <td><input class="cost-input" type="number" id="cost-avg-matches" value="__MEAN_MATCHES__" step="0.01" min="0"></td></tr>
  </table>
  <table class="cost-table" style="margin-top:12px">
    <tr><th>Calls</th><th>Input chars per call</th><th>Output chars per call</th><th>Input cost (all calls)</th><th>Output cost (all calls)</th><th>Total cost</th></tr>
    <tr><td><strong>__N_CALLS__</strong></td><td>__MEAN_IN__</td><td id="r-out-chars"></td>
        <td id="r-input-total"></td><td id="r-output-total"></td><td id="r-total-total"></td></tr>
  </table>
  <script>
    (function() {
      var N = __N_CALLS_RAW__;
      var IN_CHARS = __MEAN_IN_RAW__;
      var ACTION_CHARS = __ACTION_CHARS_RAW__;
      var AVG_CODE = __AVG_CODE_RAW__;
      function fmt(v) { return '$' + v.toFixed(2); }
      function $(id) { return document.getElementById(id); }
      function calc() {
        var ip = parseFloat($('cost-input-price').value) || 0;
        var op = parseFloat($('cost-output-price').value) || 0;
        var m = parseFloat($('cost-avg-matches').value) || 0;
        var outChars = ACTION_CHARS + m * AVG_CODE;
        var ic = IN_CHARS / 4 * (ip / 1e6) * N;
        var oc = outChars / 4 * (op / 1e6) * N;
        $('r-out-chars').textContent = Math.round(outChars).toLocaleString('en-US');
        $('r-input-total').textContent = fmt(ic);
        $('r-output-total').textContent = fmt(oc);
        $('r-total-total').innerHTML = '<strong>' + fmt(ic + oc) + '</strong>';
      }
      ['cost-input-price', 'cost-output-price', 'cost-avg-matches'].forEach(function(id) {
        $(id).addEventListener('input', calc);
      });
      calc();
    })();
  </script>
</body>
</html>
"""


def build_html(s: dict) -> str:
    price_in, price_out = PRICES["gpt-5.6-luna"]
    values = {
        "__N_MEASURED__": f"{s['n_measured']:,}",
        "__N_CALLS__": f"{s['n_calls']:,}",
        "__N_CALLS_RAW__": str(s["n_calls"]),
        "__SYSTEM__": f"{s['system']:,}",
        "__USER_FIXED__": f"{s['user_fixed']:,}",
        "__N_CODES__": str(s["n_codes"]),
        "__CODE_LIST__": f"{s['code_list']:,}",
        "__AVG_CODE_RAW__": repr(s["avg_code_chars"]),
        "__AVG_CODE__": f"{s['avg_code_chars']:.1f}",
        "__ACTION_LEN__": f"{s['action_len']:.1f}",
        "__ACTION_CHARS_RAW__": repr(s["action_chars"]),
        "__ACTION_CHARS__": f"{s['action_chars']:,.0f}",
        "__MEAN_IN_RAW__": repr(s["mean_in"]),
        "__MEAN_IN__": f"{s['mean_in']:,.0f}",
        "__MEAN_TEXT__": f"{s['mean_text']:,.0f}",
        "__MEAN_ACTIONS__": f"{s['mean_actions']:.2f}",
        "__MEAN_MATCHES__": f"{s['mean_matches']:.2f}",
        "__CODELIST__": s["codelist_uri"],
        "__CODE_SHARE__": f"{s['code_list'] / s['mean_in'] * 100:.0f}",
        "__PRICE_IN__": f"{price_in:g}",
        "__PRICE_OUT__": f"{price_out:g}",
    }
    out = HTML_TEMPLATE
    # Longest keys first so __MEAN_IN_RAW__ is replaced before __MEAN_IN__.
    for key in sorted(values, key=len, reverse=True):
        out = out.replace(key, values[key])
    return out


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def main(args=None):
    parser = argparse.ArgumentParser(description="Cost estimate for VMM codelist annotation.")
    parser.add_argument("--endpoint", default="http://localhost:8890/sparql", metavar="URL")
    parser.add_argument("--codelist-uri", default=VAP_CODELIST_URI, metavar="URI")
    parser.add_argument("--config", default=str(DEFAULT_CONFIG), metavar="FILE",
                        help="Service config.json with the codelist prompts")
    parser.add_argument("--text-property", default=TEXT_PROPERTY, metavar="URI",
                        help="Property holding the decision text (job ext:propertyPathForText)")
    parser.add_argument("--limit", type=int, default=0, metavar="N",
                        help="Only measure the first N actieplannen and extrapolate (default: all)")
    parser.add_argument("--output", default="vmm_cost_estimate.html", metavar="FILE",
                        help="HTML report with a cost calculator (default: vmm_cost_estimate.html)")
    parser.add_argument("--schema-namespace", default=SCHEMA_NS, metavar="URI",
                        help=f"Namespace of schema:code in the data (default: {SCHEMA_NS})")
    parsed = parser.parse_args(args)

    global PREFIXES
    PREFIXES = PREFIXES.replace("__SCHEMA_NS__", parsed.schema_namespace)

    print("Reading prompt template...")
    system, user_template = load_prompt(Path(parsed.config), parsed.codelist_uri)
    print(f"  system prompt: {len(system):,} chars")

    print("Fetching code list...")
    code_list, codes = fetch_code_list(parsed.endpoint, parsed.codelist_uri)
    avg_code_chars = sum(map(len, codes)) / len(codes)
    print(f"  {len(codes)} codes, code list sent per call: {len(code_list):,} chars")

    print("Fetching actieplannen...")
    decisions = fetch_decisions(parsed.endpoint)
    if not decisions:
        print("ERROR: No actieplan expressions found.", file=sys.stderr)
        sys.exit(1)
    total = len(decisions)
    sample = decisions[:parsed.limit] if parsed.limit else decisions
    print(f"  {total} actieplannen, measuring {len(sample)}")

    print("Fetching decision texts...")
    texts = fetch_texts(parsed.endpoint, sample, parsed.text_property)
    print("Fetching action codes...")
    actions = fetch_action_codes(parsed.endpoint, sample)
    print("Fetching existing matches...")
    matches = fetch_match_counts(parsed.endpoint, sample, parsed.codelist_uri)

    empty = [e for e in sample if not texts[e].strip()]
    if empty:
        print(f"  WARNING: {len(empty)} actieplan(s) have no text; the service would skip them.",
              file=sys.stderr)
    measured = [e for e in sample if texts[e].strip()]
    if not measured:
        print("ERROR: No actieplan has any text. Check --text-property.", file=sys.stderr)
        sys.exit(1)

    user_fixed = len(user_template.format(code_list="", decision_text="", action_codes=""))
    in_chars, out_chars = [], []
    for e in measured:
        i, o = estimate_call(len(system) + user_fixed, len(code_list), avg_code_chars,
                             texts[e], actions[e], matches[e])
        in_chars.append(i)
        out_chars.append(o)

    # Share of actieplannen with text in the sample, applied to the full population.
    n_calls = round(total * len(measured) / len(sample))
    mean_in, mean_out = statistics.mean(in_chars), statistics.mean(out_chars)
    tok_in, tok_out = mean_in / CHARS_PER_TOKEN, mean_out / CHARS_PER_TOKEN
    mean_actions = statistics.mean(len(actions[e]) for e in measured)
    all_codes = [a for e in measured for a in actions[e]]
    action_len = statistics.mean(len(a) for a in all_codes)
    action_chars = mean_actions * action_len
    mean_matches = statistics.mean(matches[e] for e in measured)

    print("\n=== Estimate: VMM annotate (one call per actieplan) ===\n")
    print(f"  Actieplannen (calls):          {n_calls:,}")
    print(f"  Mean actions per actieplan:    {statistics.mean(len(actions[e]) for e in measured):.2f}")
    print(f"  Mean decision text:            {statistics.mean(len(texts[e]) for e in measured):,.0f} chars")
    print(f"  Mean matches per actieplan:    {statistics.mean(matches[e] for e in measured):.2f}"
          "  (from existing annotations)")
    print()
    print("  Input per call (chars):")
    print(f"    system prompt                {len(system):>10,}")
    print(f"    fixed user prompt            {user_fixed:>10,}")
    print(f"    code list                    {len(code_list):>10,}")
    print(f"    action codes                 {action_chars:>10,.0f}  (mean: {mean_actions:.2f} actions x {action_len:.1f} chars)")
    print(f"    decision text                {statistics.mean(len(texts[e]) for e in measured):>10,.0f}  (mean)")
    print(f"    total                        {mean_in:>10,.0f}  = {tok_in:,.0f} tokens")
    print(f"  Output per call:               {mean_out:>10,.0f}  = {tok_out:,.0f} tokens")
    print("    = action codes + matches per actieplan x taxonomy code length")
    print(f"    = {action_chars:,.0f} + {mean_matches:.2f} x {avg_code_chars:.1f}")
    print(f"\n  Tokens at {CHARS_PER_TOKEN} chars per token.")

    print(f"\n  {'Model':<22} {'Input $/1M':>10} {'Output $/1M':>12} {'Input cost':>12} {'Output cost':>12} {'Total':>10}")
    for model, (p_in, p_out) in PRICES.items():
        c_in = n_calls * tok_in / 1e6 * p_in
        c_out = n_calls * tok_out / 1e6 * p_out
        print(f"  {model:<22} {p_in:>10.2f} {p_out:>12.2f} ${c_in:>11,.2f} ${c_out:>11,.2f} ${c_in + c_out:>9,.2f}")

    html = build_html({
        "codelist_uri": parsed.codelist_uri,
        "n_measured": len(measured),
        "n_calls": n_calls,
        "action_chars": action_chars,
        "action_len": action_len,
        "avg_code_chars": avg_code_chars,
        "system": len(system),
        "user_fixed": user_fixed,
        "n_codes": len(codes),
        "code_list": len(code_list),
        "mean_in": mean_in,
        "mean_out": mean_out,
        "mean_text": statistics.mean(len(texts[e]) for e in measured),
        "mean_actions": statistics.mean(len(actions[e]) for e in measured),
        "mean_matches": statistics.mean(matches[e] for e in measured),
    })
    Path(parsed.output).write_text(html, encoding="utf-8")
    print(f"\nDone! Report saved to: {parsed.output}")


if __name__ == "__main__":
    main()
