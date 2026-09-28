# Templates

| Path | What |
|---|---|
| `builtin/<key>.json` | Built-in template definitions (Appendix B). `docextract migrate` upserts them as published versions; a changed file becomes a new version, a removed file is archived. `invoice` is the platform default template (D-026). |
| `template.schema.json` | JSON Schema of the definition format, generated from `docextract.templates.definition` (`make openapi` regenerates it; a test fails on drift). Point your editor at it when writing a template. |
| `rule_tests.json` | Shared rules-engine test vectors: every rule type (pass / fail / tolerance / skipped), format checks and `missing_required`. Run by `backend/tests/test_rules.py` and the eval harness. |

Limits: at most 80 fields, nesting depth 3, 100 enum values, 300-character descriptions, 2,000-character
instructions. The compiler turns a definition into the provider-neutral *portable schema*: every field is
nullable, and `required` is enforced by validation (`missing_required`), never by forcing the model to
invent a value.

Community templates are welcome via PR: add `builtin/<key>.json`, make sure `make test` passes, and describe
the document type in the PR.
