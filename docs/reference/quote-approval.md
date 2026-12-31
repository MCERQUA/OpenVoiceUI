# One-use approval links

The business owner (signed in) or its own agent manages links. The customer needs only the private URL. Possession of the link plus a typed name records a response. It does not independently verify a person's identity. The application sends no messages.

## Issue a link

1. Use an estimate created by the frozen quote importer. It must still be issued, unchanged and linked to an active job in this business. A draft, a sent quote, a manually created estimate or an older revision is ineligible.
2. Keep the tenant-marked engine file at `business/jobs.json` in the business quoting workspace. The service cross-checks its issued text, hash, lines, adders and totals using the existing importer. Missing or inconsistent sources block approval. Configure `company.name` and optionally `estimate_header.logo` in `quoting/company.json`. Currency comes from the quote or the workspace rate card.
3. POST an empty JSON object to `/api/biz/v1/quoting/estimates/<estimate_id>/approval-links`. Optionally set `expires_in` to 1–2592000 seconds. The default is seven days. The link also expires at the end of the quote's validity date in UTC when present.
4. The 201 response includes `link_id`, `url`, `content_hash` and `expires_at` (Unix seconds). Resolve the root-relative URL against the business's trusted HTTPS origin. This is the only time the token is returned. Keep the link private. Save the link ID for revocation and receipts.

## What the customer sees

The page at `/quote-approval` removes the token from the fragment immediately. The token travels only as the `X-Quote-Token` header on same-origin requests. No sign-in, tracking script or external logo request is required.

- GET `/api/quote-approval/v1/quote` returns the frozen display fields and engine hash. The response has no internal pricing inputs, customer IDs or source file.
- POST `/api/quote-approval/v1/decision` takes only `decision` (approve or decline), `signature` (typed name up to 120 characters) and the displayed `content_hash`. The server rechecks the current estimate, line records and engine version. Both actions are final. A failed network response may follow a successful commit. Check the receipt before issuing another link.

## Receipt and revocation

- GET `/api/biz/v1/quoting/approval-links/<link_id>` for the estimate ID, expiry, revocation, decision, name, UTC timestamp, original engine content hash and SHA-256 of the displayed snapshot.
- POST an empty object to `/api/biz/v1/quoting/approval-links/<link_id>/revoke` to invalidate an unanswered link. A replacement link does not revoke a prior one by itself. The first signed decision closes the estimate for all links.
- A private table in the business database holds the snapshot, token digest and receipt. A single write transaction records the decision and updates the estimate to `accepted` or `declined`. Job scheduling, pricing, invoicing, customer outreach and the engine source files remain unchanged. File publishers operate outside the database lock. Native issuance should eventually share the same transaction boundary.
