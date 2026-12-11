# AI Reports Inventory

This repository contains notebooks for VMM data preparation and quality checks, codelist classification, entity linking, and rewrite-service evaluation. The inventory below lists the available notebooks and runnable scripts.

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

No standalone runnable scripts were found in the repository at the time of this inventory.