# Rendition workflow audit — December 2, 2026

## Verified

- Live `/health` reports healthy API, Tesseract 5.5.0 and English installed. Unauthenticated Run Review returns 401.
- Read-only district membership and workspace-policy checks: district BPP is enabled; five active accounts have BPP access, one active account has Commercial access without BPP. Individual permissions were not changed.
- Synthetic whole-route tests run actual extraction, locking and PDF stamping under admin, BPP-only member and dual-workspace member contexts. Both positive inventory values and explicit $0 reach the downloaded PDF, named after the confirmed account. Persistence calls are captured locally rather than writing production taxpayer records.
- OCR tests exercise image-only PDFs with installed Tesseract; blank/address-only documents remain distinct from explicit zero. Calculator tests include schedules A–E, depreciation, allocation and Freeport.
- Session tests cover expired-token renewal, cross-tab coordination, account changes and rejected workspace access. Parallel uploads with the same filename get independent temporary paths and clean them up.

## Fixes

1. Selecting another PDF now clears prior analysis, calculators, account notes and locked values. Late file reads and analysis/lock/download responses cannot attach to another document or signed-in identity.
2. Editing final value, account, source, decision, notes or initials invalidates the lock. Export checks the full lock snapshot, including calculator sections. Duplicate lock/download clicks do not submit twice.
3. Optional PDF preview starts after analysis, so one appraiser no longer consumes both available document-job slots at once. The existing two-job server limit and free instance remain unchanged.
4. The final-record recommendation helper preserves explicit zero instead of falling through to another value.
5. Invalid base64, non-PDF uploads, unreadable/encrypted documents and more than 40 pages receive actionable errors. Browser upload size matches the existing base64 request bound. Final locked values must be finite and non-negative.
6. Locking reuses the middleware-authenticated district and actor, including header-only authentication, instead of verifying credentials repeatedly or trusting client display metadata. District-record persistence failures display a warning while PDF download remains available.
7. Download wording accurately distinguishes temporary browser-memory cleanup from the existing durable district review record.

## Evidence and limits

168 Python tests and 47 frontend tests passed; inline JavaScript syntax and diff checks passed. This verifies representative generated forms, role-based integration and known OCR regressions. It does not certify every appraiser's real browser/session or every scanned/handwritten rendition. No real appraiser passwords were used and no production rendition records were created during the audit. OCR remains subject to source legibility; the appraiser confirms the final account/value before locking. Heavy-job capacity remains two at a time on the existing free hosting plan.
