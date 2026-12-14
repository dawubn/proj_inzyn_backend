# Admin panel API

Endpoints the admin panel uses, grouped by its screens. Every endpoint below needs the
`admin` role (403 otherwise). Errors carry `detail` and, where the frontend should react to
them, a stable `code` plus extra fields.

## Sidebar (every screen)

| Method | Path | Returns |
|---|---|---|
| GET | `/api/v1/admin/status` | `pipeline_status` (`operational` / `degraded`) and `notices`: `type_detection_off`, `ai_analysis_off`, `strict_rules_off`, `anonymization_enforced`, `no_ai_models`, `models_blocked`, `profiles_blocked`, `rules_blocked` |

`degraded` means that at least half of the analyses of the last 24 hours failed (with at
least 4 analyses), or that the AI analysis is on but no model is available.

## Overview (a1)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/admin/overview` | `counts` (analyses and failures in 24 h, users, models enabled / configured, global profiles enabled / total), `stages`, `log_lines_today`, `last_change` |
| GET | `/api/v1/admin/analyses?since_hours=24&page_size=50` | table of recent analyses (refresh every 30 s) |
| GET | `/api/v1/admin/logs?limit=10` | log tail |

`GET /admin/analyses` filters: `q` (file name, analysis id prefix or e-mail), `owner_id`,
`document_id`, `status` (repeatable, e.g. `status=failed&status=ocr_failed`), `model`
(`none` = analyses without the AI analysis), `since_hours`, `page`, `page_size` (max 100).
Each item: document name, `owner` (id, email, name, surname), `status`, `ai_model`,
`ai_analysis_skipped`, `irregularities_count` (`critical` / `high` / `medium` from the AI),
`formal_error_count` / `formal_warning_count`, `stages`, times and `duration_seconds`.

Status groups of the mockup: *Completed* = `completed`; *During analysis* = `in_progress`,
`ocr_in_progress`, `ocr_completed`, `classifying`, `validating`, `cancelling`;
*Waiting* = `queued`, `pending`; *Problem* = `failed`, `ocr_failed`; `cancelled`.

## Global settings (a2)

| Method | Path | Body | Notes |
|---|---|---|---|
| GET | `/api/v1/admin/settings` | | models, `default_model`, stages, global profiles, `effective_pipeline`, `last_change` |
| PATCH | `/api/v1/admin/ai-models/{name}` | `{"enabled": bool}` | 409 `default_model` for the default one |
| PUT | `/api/v1/admin/ai-models/default` | `{"name": str}` | only an enabled, configured model |
| POST | `/api/v1/admin/ai-models/sync` | | adds models from `AZURE_OPENAI_MODELS` (also done at start-up) |
| PATCH | `/api/v1/admin/stages/{stage}` | `{"enabled"?: bool, "user_can_skip"?: bool}` | stages: `anonymization`, `ai_analysis`, `strict_rules`, `type_detection` |
| GET | `/api/v1/validation-profiles` | | global profiles with rules, `rule_count`, `active_rule_count`, `critical_rule_count`, `usage_count`, `last_changed_at` |
| GET | `/api/v1/validation-profiles/{id}` | | preview of one global profile (read-only) |
| PATCH | `/api/v1/validation-profiles/{id}/status` | `{"is_active": bool, "replace"?: bool}` | 409 `active_profile_exists` + `conflicting_profile` |
| PATCH | `/api/v1/validation-profiles/{id}/rules/{rule_id}/status` | `{"is_active": bool, "force"?: bool}` | 409 `rule_has_dependents` + `dependents`, or `rule_has_disabled_dependencies` + `dependencies` |
| GET | `/api/v1/admin/audit` | | change history; filters `entity_type`, `entity_id`, `user_id` |

Model fields: `enabled`, `is_default`, `configured` (listed in `.env`), `available`
(enabled and configured), `usage_count`, and the cost / speed / quality labels.

Stage fields: `enabled`, `user_can_skip`, `can_disable` (false for anonymization) and
`user_skippable` (whether `user_can_skip` applies: anonymization and AI analysis).

Anonymization cannot be turned off for everyone (409 `stage_required`); the administrator
decides only whether users may skip it. To allow turning it off globally, remove it from
`GLOBALLY_REQUIRED_STAGES` in `app/enums/admin.py`.

`effective_pipeline` steps: `ocr` (`always_on`), then each stage with `on`,
`user_choice` (on, users may skip it) or `skipped` (off for everyone).

Rule warnings: turning off a rule other rules depend on answers 409 with the list of
dependent rules; repeating the call with `force: true` turns them off together. Turning on
a rule whose prerequisites are off works the same way.

## Users (a3)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/admin/users` | `q`, `role`, `status` (`verified` / `unverified` / `inactive`), `sort` (`last_active` / `created` / `email` / `analyses`), `page`, `page_size` |

Each row: name, e-mail, role, `status`, `documents_count`, `analyses_count`,
`profiles_count`, `last_login_at`, `last_active_at` (latest of sign-in, upload, analysis).

## User (a4)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/admin/users/{id}` | counters, `failed_analyses_count`, `formal_issues_count`, `ai_issues_count`, `irregularities_count` |
| PATCH | `/api/v1/admin/users/{id}` | `{"is_active"?: bool, "role"?: "admin" \| "user"}`; 409 `own_account` for your own account |
| GET | `/api/v1/admin/analyses?owner_id={id}` | analysis history |
| GET | `/api/v1/documents?owner_id={id}` | documents |
| GET | `/api/v1/validation-profiles/custom?owner_id={id}` | profiles with `rule_count`, `critical_rule_count`, `usage_count`, `updated_at`, `blocked_by_admin` |
| GET / PUT / DELETE | `/api/v1/validation-profiles/custom/{profile_id}` | preview, edit, delete (logged in the change history) |
| PATCH | `/api/v1/validation-profiles/custom/{profile_id}/block` | `{"blocked": bool}` |
| GET | `/api/v1/admin/audit?user_id={id}` | changes made to the user's data |

A blocked profile stays visible to its owner, but starting an analysis with it answers
409 `profile_blocked`. Saving the profile by its owner keeps the block.

## Logs (a5)

| Method | Path | Notes |
|---|---|---|
| GET | `/api/v1/admin/logs` | `level`, `source` (prefix, repeatable), `service` (`api` / `worker` / `beat`), `q`, `since_minutes`, `before` (cursor), `limit` (max 1000) |
| GET | `/api/v1/admin/logs/sources` | values for the source filter |
| GET | `/api/v1/admin/logs/download` | same filters, plain-text `.log` |

Lines come newest first; `next_before` is the cursor for "Load older". E-mail addresses
and document names are partially masked. Files are kept for `LOG_RETENTION_DAYS` (7).

## Data of every user in the usual endpoints

Without parameters the endpoints return the caller's own data. Administrators add
`?scope=all` or `?owner_id=<uuid>`; other users get 403 for these parameters.

| Endpoint | Admin access |
|---|---|
| `GET /documents` | scope; items carry `owner` |
| `GET, PATCH, DELETE /documents/{id}` | any document |
| `GET /redactions` | scope; items carry `owner` and `document_filename`; optional `limit` / `offset`, total in `X-Total-Count` |
| `GET, DELETE /redactions/{id}`, `POST /redactions/{id}/cancel` | any analysis |
| `POST /redactions/legal-analysis?document_id=` | any document; the analysis runs in the owner's queue, `requested_by_id` is the admin |
| `GET /reports/{analysis_id}` and `/pdf` | any analysis |
| `GET /validation-profiles/custom` | scope |
| `GET /users/{id}` | any account |

## What users see

`GET /redactions/options` lists only enabled models and adds `anonymization_enabled`,
`anonymization_can_be_disabled`, `ai_analysis_can_be_disabled`, `type_detection_enabled`,
`strict_rules_enabled` and `notices`: `models_blocked` (a configured model is disabled),
`profiles_blocked` (a document type has no enabled global profile) and `rules_blocked` (a rule
of an enabled global profile is off). The frontend shows them behind the "!" in the header.

`GET /redactions` (the user's analyses) gives every item `formal_error_count` and
`formal_warning_count` from its formal validation report (null while there is no report). Starting an analysis answers 422 with `code`
`anonymization_required`, `ai_analysis_required` or `document_type_required` (type
detection is off and the document has no type), and 422 for a disabled model.

Every analysis has `stages`, e.g.
`{"type_detection": {"status": "skipped", "reason": "disabled_by_admin"}}`. Reasons:
`disabled_by_admin`, `disabled_by_user`, `model_disabled`, `not_configured`. The worker
checks the flags again right before each stage, so changes also apply to queued analyses.
A report of an analysis without strict rules has `summary.validation_status = "skipped"`.
