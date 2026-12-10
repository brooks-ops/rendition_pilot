# LCAD — Refresh Active P Accounts

Screen after rollout: **Admin → Refresh Active P Accounts — LCAD**.

This is a separate read-only reference dataset intended for future duplicate checks. This phase does not add duplicate checking, print rules, CRS account writes, queue updates or matching integration. The existing **BPP Intelligence → CAD data and match coverage → Import account export** still imports matching data; it is not this refresh.

## Operation

1. Export all active 2027 P accounts across **every SIC** from CRS. Put the data on the first worksheet of an `.xlsx` or `.xls` file (32 MB upload limit, 150,000 nonblank rows maximum). Required distinct headers: PropertyID, AdHocTaxYear, QuickRefID, PropertyStatusCode, PropertyAddress, DBA, SitusAddress, PartyName, PrimaryOwner. Additional columns are ignored. Account number comes from QuickRefID; PropertyID is retained separately.
2. Sign in as an LCAD district admin, open Admin, select the file and **Preview active P accounts**. No active list changes at this step.
3. Check tax year, server import timestamp, unique P accounts, source rows, repeated P numbers, missing names and missing situs. Inspect the sample and expandable issue lists. Each repeated P number retains every row's nine source fields; different owners, DBAs and addresses are never collapsed into one value.
4. Compare with the previous reference import count (not the old matching importer). First use has no previous reference baseline. A lower count is not automatically rejected: legitimate counts can fall. Counts cannot prove all SICs were exported. Confirm the complete-export checkbox, then **Activate reference list**.
5. The current list shows import and activation times, counts, and paginated read-only source rows. **Reload current list** confirms the result after an interrupted request. Retrying the same successful activation is idempotent.

Only `A` and `ACTIVE` status codes are accepted, case-insensitively. Unknown codes, inactive records, non-P account numbers, missing PropertyIDs, mixed years, missing headers, empty or unreadable files stop the import. Missing DBA/owner or situs is reported, not invented or rejected. Name completeness is measured per unique account across DBA, PartyName and PrimaryOwner; situs completeness uses SitusAddress only, never PropertyAddress as an implicit substitute. The export has no SIC column, so scope requires admin confirmation. Real CRS status codes and the office's full export still need verification against an actual supplied workbook.

## Storage and security

Reuses `app/comptroller/property_import.py:file_to_csv` and its Excel reader, existing admin session checks, BPP access checks for reads, the PostgREST transport and frontend upload/session components. Does not reuse the existing batch-upsert matching operation because it cannot provide an atomic reference-list replacement.

- `active_p_reference_batches`: filename, source SHA-256, uploader, server import date, activation actor/date, summary, previous batch baseline and staging status.
- `active_p_reference_accounts`: one batch/account key with all source rows retained as JSON. Old batches remain available to backend operators for audit; there is no browser editing or deletion endpoint.
- `active_p_reference_current`: district-scoped active version pointer.
- `activate_active_p_reference`: backend-only transaction with district advisory lock, completed staging/count checks and previous-version check. Concurrent admins must re-preview if another version has activated. Any SQL failure rolls back the pointer and both batch statuses together.
- All three tables have RLS enabled. Anon/authenticated have no direct table or RPC privileges. Only backend service role has required privileges. Every API resolves district from the validated session; upload/apply require exact `admin` role and the configured LCAD UUID. Read requires LCAD BPP authorization. Neither a caller-supplied district nor user-editable metadata grants access. Another district cannot select or activate an LCAD preview by guessing its ID.

Staging failures can leave inactive STAGING batches/chunks for diagnostics. They cannot become current. No cleanup job or unattended processing is added. Application retry after a transport timeout must reload status because the server might already have committed. No browser-held file needs to be uploaded again for activation: the server uses the persisted validated preview.

## Rollout (not performed)

1. Review/apply `supabase/migrations/20261210165657_lcad_active_p_reference.sql` in the target environment before releasing the app. Uses existing `districts`, `anon`, `authenticated`, and `service_role`; no new environment variables. LCAD UUID follows the existing production district identity.
2. Deploy backend and frontend together only when authorized. No existing matching import or queue backfill is needed or wanted. The reference starts empty; upload the complete export to establish the first baseline.
3. Verify with an actual LCAD admin and regular authorized LCAD user, and a second district. Confirm the office's status code, counts and name fields against the actual workbook. No production data, migration or deployment was performed during implementation.

## Local verification

`python3 -m pytest -q tests/test_active_p_reference.py tests/test_property_import.py tests/test_cad_review.py`

`node --test tests/frontend/*.test.cjs`

The new HTTP tests generate actual XLSX input and check preview/apply/read, retained duplicate values, bad scope and corrupt input, failed staging preservation, regular-user read-only access and rejection of every endpoint for a different district before storage access.

`ACTIVE_P_TEST_DATABASE=rp_active_p_reference_test_20261210 python3 -m pytest -q tests/test_active_p_reference_sql.py`

SQL tests require an explicitly named **local disposable** DB on `/tmp`, existing local Supabase roles, a minimal `districts(id uuid primary key)` table with the LCAD UUID, and this migration. They verify actual service-role activation, incomplete batches, idempotency, concurrent stale previews, rollback on injected final pointer-write failure, cross-district RPC rejection, RLS and direct-role privilege restrictions. They do not use a hosted project.

Final local run: **1,026 Python tests passed, 1 existing skip; 43 frontend tests passed**. This includes 4 real PostgreSQL transaction/security tests. Inline frontend JavaScript syntax and `git diff --check` passed. No actual office export was provided for this request, so real-export reconciliation and hosted smoke testing remain rollout checks.

## Shared 1111 reference

The **BPP Intelligence → LCAD Residential 1111 cards** workflow reads the current batch from this same reference list. Admin refreshes automatically become the source for subsequent duplicate checks; there is no second upload or account-data copy. The former `lcad_1111_p_account_reference` table remains untouched for historical compatibility and is no longer read or written by the workflow. Its old preview/apply endpoints return 410 directing users to the shared Admin screen.

`active_p_reference.for_1111` pins the active version and reads all account pages, reconciling unique and source-row counts. It combines DBA/PartyName values and SitusAddress/PropertyAddress observations across every original row, without treating the CRS PrimaryOwner yes/no flag as an identity. Dates are labeled **Imported**; an export as-of date is not fabricated. Incomplete downloads fail closed. Check/print recheck the active batch ID; a refresh invalidates prior checked batches. The server reruns duplicate checking before generating any Word cards, and the UI still requires a sample before batch download.

Regression coverage includes the shared store, multi-page reconciliation, partial-read failure, repeated names/addresses, district isolation, retired upload endpoints, changed references/workbooks, print exclusions, sample gating and user-session changes. No schema migration or backfill is required for this connection.
