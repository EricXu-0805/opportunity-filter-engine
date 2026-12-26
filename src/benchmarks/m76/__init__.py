"""M76 — Matching Quality Evaluation Benchmark (offline tooling).

This package is evaluation tooling only. The API never imports it, and it never
changes what the matcher computes: the one mechanism that touches matcher
modules (``clock.frozen_evaluation_date``) is a reversible, scoped patch that
the benchmark CLI enters explicitly.

Design record: docs/m76/EVALUATION_PROTOCOL.md, decisions in docs/m76/PROJECT_LOG.md.
"""

PROTOCOL_VERSION = "v3-working"
RUBRIC_VERSION = "3.0-draft"
SCHEMA_VERSION = "m76-annotation-v0.1"
