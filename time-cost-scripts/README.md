# Time and cost statistics scripts

> [!WARNING]
> These scripts are obsolete now that the AI call logging and the AI gateway are in place. They measure task duration and estimate token use and cost, while the AI call logging and the AI gateway now provide the actual numbers. This page documents them for completeness, in case anything similar ever has to be done again. Furthermore, the cost estimates were based on the versions of the tasks at that time. If the prompts have changed since, the estimates have to be revised first.

## What they do

The DECIDe pipelines process decisions in tasks: scraping a PDF, extracting its content (the `pdf-to-eli` step), translating, segmenting,
extracting entities, linking them, and labeling with a code list. Scraping and entity linking do not use AI, so the
scripts do not cover them. Every task stores when it started and ended in the triplestore. Four
Python scripts read that data and answer two questions:

- **How long does a task take?** Per decision, per city and in relation to the length of the text.
- **What would the language model (LLM) cost?** An estimate based on the length of the texts and of the prompts.

The scripts only read data. They change nothing in the triplestore.

| Script | Covers | Output |
|---|---|---|
| `pipeline_viz.py` | One task type per run: `translating`, `segmenting`, `entity-extracting`, `codelist-matching/annotate` or `codelist-matching/assess-impact` | HTML report with a chart, summary statistics and (for some task types) a cost calculator |
| `pdf_to_eli_stats.py` | PDF content extraction (`pdf-to-eli`) for Bamberg and the Flemish cities | Statistics and cost estimate in the console |
| `codelist_eval_stats.py` | Codelist evaluation jobs (annotate and assess impact) | Number of jobs, their runtime and the tasks per status, in the console |
| `vmm_cost_estimate.py` | Labeling VMM action plans (actieplannen) with the climate adaptation code list | Cost estimate in the console and an HTML report with a cost calculator |

## Before you start

1. Install Python 3.10 or later and the packages in `requirements-viz.txt` (requests, pandas, plotly). Keep the four
   scripts in one folder: `pdf_to_eli_stats.py` and `codelist_eval_stats.py` reuse code from `pipeline_viz.py`.
   `vmm_cost_estimate.py` also needs the prompt configuration from the app-vmm repository. It looks for it at
   `app-vmm/config/codelist/config-openai.json`, relative to the scripts folder. If the file is somewhere else, pass
   its path with `--config`.
2. Look up the IP address of the triplestore (Virtuoso) container on the server. It changes from time to time, so
   look it up each time.

   | Server | Container |
   |---|---|
   | decide-test | `app-decide-test-virtuoso-1` |
   | VMM | `app-vmm-virtuoso-1` |

   Run this on the server itself (here for decide-test; use the VMM container name on VMM):

   ```bash
   docker inspect app-decide-test-virtuoso-1 | grep IPAddress
   ```

3. Open a tunnel to it and keep that terminal open while the scripts run:

   ```bash
   ssh -L 8890:<IP address>:8890 root@decide-test -N
   ```

The scripts use `http://localhost:8890/sparql` by default. If the tunnel uses another local port, pass it with
`--endpoint`, for example `--endpoint http://localhost:8891/sparql`.

> [!WARNING]
> Make sure no local triplestore uses the same port as the tunnel. The local app-decide and app-vmm stacks publish their Virtuoso on port 8890 as well. If one of them is running, the scripts may query that local triplestore instead of the server, and report that no tasks were found. Stop the local stack first, or open the tunnel on another port (for example `-L 8891:<IP address>:8890`) and pass that port with `--endpoint`.

## How time is measured

The same rules apply to `pipeline_viz.py` and `pdf_to_eli_stats.py`:

- Only successful tasks count.
- The processing time of a task is its end time minus its start time (`ext:endedAt` minus `ext:startedAt`).
- The input size is the number of characters of the text the task worked on: the `epvoc:expressionContent` of the
  expressions in its input (an expression is the text of one decision in the triplestore). For `pdf-to-eli`, the input is a PDF, so its size is rebuilt from the output (see
  `pdf_to_eli_stats.py`).
- A task without input text (for `pdf-to-eli`: without output) is left out. The script prints how many.
- The city of a task is the governing unit of its job. Names containing "Gent", "Freiburg" or "Bamberg" form their
  own group; every other governing unit, and a job without a governing unit name, falls under "Flemish cities".

In `pipeline_viz.py`, for Gent and Freiburg, a task (almost always) holds one decision, so their statistics are per task. For Bamberg and
the Flemish cities, a task can hold several decisions (in these cases, we start from a PDF file). Their time is therefore given per decision: the total
processing time divided by the number of decisions. `pdf_to_eli_stats.py` gives its time per PDF instead.

## pipeline_viz.py

Makes an HTML report for one task type.

```bash
python pipeline_viz.py --task-operation <task operation URI> [--codelist-uri <URI>] [--output pipeline_viz.html]
```

| Task | Task operation URI | `--codelist-uri` |
|---|---|---|
| Translation | `http://lblod.data.gift/id/jobs/concept/TaskOperation/translating` | not used |
| Segmentation | `http://lblod.data.gift/id/jobs/concept/TaskOperation/segmenting` | not used |
| Named entity extraction | `http://lblod.data.gift/id/jobs/concept/TaskOperation/entity-extracting` | not used |
| Codelist labeling | `http://lblod.data.gift/id/jobs/concept/TaskOperation/codelist-matching/annotate` | required for RMZ and target groups, SDG URI filled in by default |
| Impact assessment | `http://lblod.data.gift/id/jobs/concept/TaskOperation/codelist-matching/assess-impact` | required for RMZ and target groups, SDG URI filled in by default |

The code lists on decide-test:

| Code list | URI |
|---|---|
| SDG | `http://lblod.data.gift/id/conceptscheme/sdg-simple` |
| RMZ (restricted mobility zones) | `http://lblod.data.gift/id/conceptscheme/restricted-mobility-zone-simple` |
| Target groups | `http://lblod.data.gift/id/conceptscheme/0f9c9346-bd6d-4677-9ffa-5b5089b60934` |

Remarks:
 - For the codelist tasks, the script keeps only the tasks of jobs for the given code list.
 - `pdf-to-eli` does not work with this script: its input is a PDF, not text. Use `pdf_to_eli_stats.py` for it.

The report has three parts:
 - Chart
 - Summary statistics
 - Cost calculator

**Chart.** Every dot is a task: its input size in characters (horizontal) against its processing time in seconds
(vertical). For translation, segmentation and entity extraction, the chart shows Gent and Freiburg only. For the
codelist tasks, it shows all tasks, without a split per city. Clicking a dot shows the URIs of its task and job.

**Summary statistics.**

| Column | Meaning |
|---|---|
| Count | Gent and Freiburg: number of tasks. Bamberg and Flemish cities: number of decisions |
| Mean (s) | Average processing time in seconds |
| Median (s) | Middle value of the processing time: half of the tasks are faster, half of the tasks are slower |
| p95 (s) | 95% of the tasks finish within this time |
| Mean chars | Average input size in characters |

For Bamberg and the Flemish cities only the count, the mean time and the mean size are given, since the time per
decision is an average over a whole task (one task processes all decisions in a PDF). For the codelist tasks there is one row for all tasks together, with the
number of decisions under "Expressions". Its time and size columns are per task.

**Cost calculator.** Only for segmentation, codelist labeling and impact assessment. The prices are filled in but can
be changed in the report, and the totals update at once. Every estimate counts 4 characters as 1 token, and uses
these assumptions (sizes in characters):

| Task | Input per call | Output per call | Calls | Default prices ($ per 1M tokens, input / output) |
|---|---|---|---|---|
| Segmentation | 6,000 (system prompt) + 4,500 (user prompt) + the decision | The decision (assumed: the model returns the text with segment markers) | One per decision | 1.5 / 7.5 (Mistral Medium 3.5) |
| Codelist labeling | 150 (system prompt) + 450 (user prompt) + all labels of the code list, in every language + the decision | The labels found: average number of labels per decision × average label length | One per decision | 0.1 / 0.3 (Mistral Small 4) |
| Impact assessment | 1,000 (system prompt) + 100 (user prompt) + one label + the decision | 1,500 characters (can be changed in the report) | One per label assigned to a decision | 0.1 / 0.3 (Mistral Small 4) |

The prompt sizes are fixed assumptions in the script. The average number of labels per decision comes from the
labels already assigned in the triplestore, and can be changed in the report as well.

## pdf_to_eli_stats.py

Statistics for PDF content extraction (`pdf-to-eli`) of Bamberg and the Flemish cities (not Gent). Only those two use PDFs.

```bash
python pdf_to_eli_stats.py [--input-price 1.5] [--output-price 7.5]
```

The unit is one PDF. The PDF itself is not in the triplestore, so its length is rebuilt from what the task produced:
every PDF becomes one or more decisions (expressions), and each of them starts with the same introduction text. The
length of the PDF is the length of all its decisions together, minus the extra copies of that introduction, so it is counted once.

It prints per group (Bamberg, Flemish cities):

- **PDFs**: number of PDFs processed
- **Mean chars/PDF**: average length of a PDF in characters
- **Mean (s)**: average processing time per PDF (total task time divided by the number of PDFs)
- **Cost estimate**: per PDF one LLM call with 6,000 (system prompt) + 4,500 (user prompt) + the PDF text as input.
  The output is assumed to be the same PDF text. Prices are passed with `--input-price` and `--output-price`, in dollars per 1M tokens
  (default 1.5 and 7.5).

## codelist_eval_stats.py

Overview of the codelist evaluation jobs (job operation
`http://lblod.data.gift/id/jobs/concept/JobOperation/codelist-matching/evaluation`).

```bash
python codelist_eval_stats.py
```

It prints:

1. The number of jobs and their total runtime: the sum of the runtimes of all jobs, not the elapsed time. The runtime of a job is its last change minus its creation
   (`dct:modified` minus `dct:created`).
2. Per job: when it was created and last changed, its runtime, and how many annotate and assess impact tasks it holds.
3. The annotate tasks per status (success, failed, canceled, ...).
4. The assess impact tasks per status.

It covers jobs of every code list and every status, and has no cost estimate (use the script `pipeline_viz.py` for that).

## vmm_cost_estimate.py

Cost estimate for labeling the VMM action plans (actieplannen) with the climate adaptation code list
(`http://lblod.data.gift/id/conceptscheme/vap-klimaatadaptatie`). Run it against the VMM server, not decide-test.

```bash
python vmm_cost_estimate.py [--limit 200] [--config <path to config-openai.json>] [--output vmm_cost_estimate.html]
```

Unlike the other scripts, it rebuilds the real prompt of every call instead of assuming prompt sizes:

- The prompt template is read from the service configuration in the app-vmm repository. The script looks for it at
  `app-vmm/config/codelist/config-openai.json`, relative to the scripts folder. This is the configuration VMM itself
  runs with. If the file is somewhere else, pass its path with `--config`.
- The code list is sent in every call, with each label's description. It is built the same way as the labeling
  service builds it.
- Per action plan, the script adds the decision text and the codes of its actions, again the way the service builds
  them. The decision text is read from `epvoc:expressionContent`; another property can be passed with
  `--text-property`.
- The output is the action codes plus the labels assigned to them. The number of labels comes from the labels already
  assigned in the triplestore.

Every action plan is one call. Action plans without text are skipped, as the service would skip them. With
`--limit N` only the first N action plans (in URI order) are measured, and the result is scaled up to all of them,
which is faster. The estimate uses the prices of gpt-5.6-luna ($0.2 input and $1.2 output per 1M tokens). The prices
and the number of labels per action plan can be changed in the HTML report.