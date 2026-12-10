# HolanSL project and backend instructions

This is the primary instruction file for both HolanSL admin repositories.
Keep exactly one repository-root AGENTS.md in each repository; supporting Markdown
documents are standards/specifications, not additional agent entry points.

## Required reading

- Read [development rules](docs/DEVELOPMENT.md), [architecture](docs/ARCHITECTURE.md),
  [security](docs/SECURITY.md) and [logging rules](docs/DEVELOPMENT_LOGGING.md).
- For an app change, read its [application/API documentation](docs/apps/README.md).
- For procurement or ledger planning, read the relevant [design specification](docs/design/README.md).
- For frontend work, read [frontend AGENTS.md](../holansladmininterface/AGENTS.md)
  and the frontend standards it links. The frontend points back here for shared
  rules; after reading both entry points once, follow topic links, not a read loop.
- [TODO actions](docs/TODO.md) records deferred work. A TODO is not permission to implement it.

## Shared working rules

- Keep full item references (`invoice-reference.serial-number`) in app/code and
  immutable snapshots for precise internal referencing. Client-facing invoice
  previews, PDFs and email attachments show only item S/N (1, 2, 3, …), alongside
  the description. Keep the invoice number in the document metadata; never print
  the full per-item reference on a client document.

- Present a plan and wait for explicit user approval before editing files.
  Once approved, write files directly; no manual-copy code or Bash scaffolding is
  required. Stage-by-stage pauses are not mandatory within the approved scope.
- Implement backend before dependent frontend work.
- Internal frontend navigation must use Next.js `Link`, not raw anchors or
  `window.location`. Action controls must use the shared shadcn `Button`, not raw
  button elements. Button-styled internal navigation must use `Button asChild`
  with `Link`. Retain semantic anchors for external URLs, downloads, `mailto:`
  and `tel:` links.
- Buttons that start asynchronous work must immediately show a loading state and
  remain disabled until completion to prevent repeated submissions. Purely local
  controls such as carousel navigation, tabs and quantity increments are exempt.
- Every new frontend page route must include a colocated `loading.tsx` skeleton.
  Protected or remotely loaded media must show a skeleton until it loads or fails.
- Inspect both repositories as needed, but modify only the repository authorized
  for the task unless the user explicitly permits changes to both.
- Preserve unrelated changes. Ask about material conflicts; do not turn an old
  example, assumption or document into a new business rule.
- Use client, not customer. A request means products a client wants HolanSL to
  supply. This is a Nigerian procurement company's staff-only dashboard, not the
  UK public marine website.
- Accounts, Party-based CRM, tasks and notifications are built. Preserve their
  actual routes/contracts. Procurement is built. Ledger was reset on 2026-11-03; the first rebuild feature is a basic NGN cash book.
  Extend it one explicitly agreed feature at a time. Consult app docs for status.
- New features, feature changes and corrections must be recorded in the affected
  repository's Git-ignored DEVELOPMENT_LOG.local.md with timestamp, functions,
  reason when known and verification. Do not reset or commit local history.

- Use human-readable names for folder, file, route, breadcrumb and page naming.
  Prefer a display name or a stable unique property, optionally combined with a
  meaningful sub-level; do not use UUIDs as names. If an existing API contract
  requires an opaque UUID identifier, keep it only as the data value needed by
  that contract, explain why it is unavoidable, and request approval before
  introducing any new UUID-based naming convention.

## Backend-specific rules

- Follow Django/DRF, custom UUID users, service-layer and transaction conventions.
  Use settings.AUTH_USER_MODEL/get_user_model(), not the default Django User.
- Enforce permissions and object/queryset scope in Django. Preserve formatted
  frontend permissions through accounts.serializers.format_permission.
- Reuse accounts, CRM master data and notifications; avoid duplicate business
  records and circular model dependencies. Keep CRM nested-create versus
  dedicated-related-update contracts.
- Treat databases as production. Generate and inspect required migrations, but
  request approval before running them against application databases.
- Use Ruff. Write and run tests for backend behaviour changes using isolated local
  test settings; never fall back to online DATABASE_URL.
- Declare added Python dependencies in requirements.txt and report what/why.
- Keep app/API documentation current and report validation honestly.
- Password-reset delivery uses notifications' sensitive email-only service;
  never route reset links through persisted notifications or other channels.
- Supabase is the default for new documents; use recorded providers for existing
  documents and never silently fall back to Drive. Preserve private-bucket checks.
- CEO/CTO use assigned permissions, not role-name authorization. Grant newly
  created permissions additively; never restore revoked grants during seeding or
  routine synchronization. Existing-role baseline provisioning is an explicit
  operator action; see docs/operations/EXECUTIVE_PERMISSIONS.md and docs/TODO.md.
