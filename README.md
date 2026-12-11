# AI Reports Inventory

This repository contains notebooks for VMM data preparation and quality checks, codelist classification, entity linking, and rewrite-service evaluation, and scripts that measure the processing time and estimate the AI cost of pipeline tasks. The inventory below lists the available notebooks and runnable scripts.

## Notebooks

### VMM application

- [app-vmm/vmm-content-check.ipynb](app-vmm/vmm-content-check.ipynb) — Queries the triplestore for VMM classifications by codelist class and plots their distribution.
- [app-vmm/vmm-quality-check.ipynb](app-vmm/vmm-quality-check.ipynb) — Reviews human approval/rejection votes, analyzes misclassifications, and drafts revised class definitions.
- [app-vmm/vmm-rerun.ipynb](app-vmm/vmm-rerun.ipynb) — Reclassifies reviewed examples to assess prediction stability and produces per-class reports.
- [app-vmm/insert-data/format_vmm.ipynb](app-vmm/insert-data/format_vmm.ipynb) — Converts MJP CSV exports into a hierarchical JSONL format for VMM data.
- [app-vmm/insert-data/insert_vmm.ipynb](app-vmm/insert-data/insert_vmm.ipynb) — Validates the JSONL data, creates VMM/ELI RDF, and inserts it into a triplestore.

### Codelist labeling service

- [codelist-labeling-service/cls_classifier_training.ipynb](codelist-labeling-service/cls_classifier_training.ipynb) — Prepares reviewed labels and trains/evaluates a multi-label Transformer classifier for municipal decisions.
- [codelist-labeling-service/cls_RMZ_evaluation.ipynb](codelist-labeling-service/cls_RMZ_evaluation.ipynb) — Evaluates the restricted-mobility-zone classifier on existing decision texts and exports sampled examples.
- [codelist-labeling-service/cls_test_task_flow_shape_targets.ipynb](codelist-labeling-service/cls_test_task_flow_shape_targets.ipynb) — Tests single-task text-property selection and fallback behavior for codelist labeling.

### Entity linking backend

- [entity-linking-backend/nel_location_organization_linking_test.ipynb](entity-linking-backend/nel_location_organization_linking_test.ipynb) — Tests location and organization entity linking, URI enrichment, and cleanup queries.

### Rewrite service

- [hh-rewrite-service/hh_rewrite_evaluation.ipynb](hh-rewrite-service/hh_rewrite_evaluation.ipynb) — Benchmarks rewrite-service model and prompt combinations, comparing rewrite quality and latency.

## Scripts

### Time and cost statistics

See [time-cost-scripts/README.md](time-cost-scripts/README.md) for setup and usage.

- [time-cost-scripts/pipeline_viz.py](time-cost-scripts/pipeline_viz.py): Builds an HTML report for one task type (translation, segmentation, entity extraction, codelist labeling or impact assessment) with processing time against input size, summary statistics per city, and a cost calculator.
- [time-cost-scripts/pdf_to_eli_stats.py](time-cost-scripts/pdf_to_eli_stats.py): Reports processing time and estimated cost per PDF for PDF content extraction of Bamberg and the Flemish cities.
- [time-cost-scripts/codelist_eval_stats.py](time-cost-scripts/codelist_eval_stats.py): Lists the codelist evaluation jobs with their runtime and the annotate and assess impact tasks per status.
- [time-cost-scripts/vmm_cost_estimate.py](time-cost-scripts/vmm_cost_estimate.py): Estimates the cost of labeling VMM action plans with the climate adaptation code list by rebuilding the prompt of every call.