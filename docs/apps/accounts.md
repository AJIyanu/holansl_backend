# Accounts application

Status: implemented in source. Last reviewed: 2026-09-04.

## Purpose and implementation

Owns UUID users, staff profiles, departments, reporting hierarchy and department
leadership, roles (Django Groups), permissions, password reset and security audit
records. Models include User, StaffProfile, Department, DepartmentLeadership,
AuditLog and PasswordResetCode. A Role is a Group proxy, not an independent
business-role table.

Sources: [models](../../accounts/models.py), [views](../../accounts/views.py),
[serializers](../../accounts/serializers.py), [permissions](../../accounts/permissions.py),
[utilities](../../accounts/utils.py), [audit services](../../accounts/audit_services.py).

## Operations commands

`disable_staff_email_mfa --confirm` disables only email MFA for every staff
account. Staff with TOTP enabled or an active passkey retain that method. Staff
without either additional method receive the existing 48-hour MFA grace period.
Use `--dry-run` to inspect the counts without writing settings; the duration can
be changed with `--duration-hours`. The command does not revoke existing sessions
or alter TOTP secrets or passkey credentials.

## Registered endpoints

Verified from Django's URL resolver and allowed HTTP methods on 2026-09-03.
Paths are relative to the backend origin; `{id}` is a resource identifier.
HEAD/OPTIONS and router discovery/format-suffix variants are omitted.
Permission classes below include action-decorator overrides; object checks,
serializer validation and service rules can impose additional restrictions.

| Methods | Path | Handler / operation | Permission classes |
| --- | --- | --- | --- |
| GET, POST | `/account/users/` | `UserViewSet`: list, create | IsAdminUser, StrictDjangoModelPermissions |
| GET, PUT, PATCH, DELETE | `/account/users/{id}/` | `UserViewSet`: retrieve, update, partial_update, destroy | IsAdminUser, StrictDjangoModelPermissions |
| GET, POST | `/account/profiles/` | `StaffProfileViewSet`: list, create | IsAdminUser, StrictDjangoModelPermissions |
| GET, PUT, PATCH, DELETE | `/account/profiles/{id}/` | `StaffProfileViewSet`: retrieve, update, partial_update, destroy | IsAdminUser, StrictDjangoModelPermissions |
| GET, POST | `/account/departments/` | `DepartmentViewSet`: list, create | IsAdminUser, StrictDjangoModelPermissions |
| GET, PUT, PATCH, DELETE | `/account/departments/{id}/` | `DepartmentViewSet`: retrieve, update, partial_update, destroy | IsAdminUser, StrictDjangoModelPermissions |
| GET, POST | `/account/department-leadership/` | `DepartmentLeadershipViewSet`: list, create | IsAuthenticated, CanManageDepartmentLeadership |
| GET, PUT, PATCH, DELETE | `/account/department-leadership/{id}/` | `DepartmentLeadershipViewSet`: retrieve, update, partial_update, destroy | IsAuthenticated, CanManageDepartmentLeadership |
| GET, POST | `/account/roles/` | `RoleViewSet`: list, create | IsAdminUser, StrictDjangoModelPermissions |
| GET, PUT, PATCH, DELETE | `/account/roles/{id}/` | `RoleViewSet`: retrieve, update, partial_update, destroy | IsAdminUser, StrictDjangoModelPermissions |
| GET | `/account/permissions/` | `PermissionViewSet`: list | IsAdminUser, StrictDjangoModelPermissions |
| GET | `/account/permissions/{id}/` | `PermissionViewSet`: retrieve | IsAdminUser, StrictDjangoModelPermissions |
| GET | `/account/audit-logs/` | `AuditLogViewSet`: list | IsAuthenticated, CanViewAuditLogs |
| GET | `/account/audit-logs/ai-insight/` | `AuditLogViewSet`: ai_insight | IsAuthenticated, IsSecurityExecutive |
| GET | `/account/audit-logs/summary/` | `AuditLogViewSet`: summary | IsAuthenticated, IsSecurityExecutive |
| GET | `/account/audit-logs/{id}/` | `AuditLogViewSet`: retrieve | IsAuthenticated, CanViewAuditLogs |
| GET | `/account/login-activity/` | `LoginActivityViewSet`: list | IsAuthenticated, CanViewAuditLogs |
| GET | `/account/login-activity/ai-insight/` | `LoginActivityViewSet`: ai_insight | IsAuthenticated, IsSecurityExecutive |
| GET | `/account/login-activity/summary/` | `LoginActivityViewSet`: summary | IsAuthenticated, IsSecurityExecutive |
| GET | `/account/login-activity/{id}/` | `LoginActivityViewSet`: retrieve | IsAuthenticated, CanViewAuditLogs |
| GET | `/account/me/` | `CurrentUserView`: get | IsAuthenticated |
| PATCH | `/account/me/profile/` | `SelfProfileUpdateView`: update approved personal fields | IsAuthenticated; current user only |
| GET, POST, DELETE | `/account/me/profile-picture/` | `SelfProfilePictureView`: retrieve, replace or remove the current user's picture | IsAuthenticated; current user only |
| GET | `/account/dashboard-overview/` | Permission-shaped dashboard cards and Procurement analytics | IsAuthenticated; each section has its own domain permission/scope |
| POST | `/account/logout/` | `LogoutView`: revoke access and refresh JWTs | AllowAny; signed matching token pair required |
| POST | `/account/password-reset/verify/` | `PasswordResetVerifyView`: post | AllowAny |
| POST | `/account/password-reset/confirm/` | `PasswordResetConfirmView`: post | AllowAny |
| GET | `/account/health/` | `health_check`: get | AllowAny |
| POST | `/account/password-reset/request/` | `ForgotPasswordView`: post | AllowAny |
| POST | `/token/` | `HolanTokenObtainPairView`: post | Email/password stage; creates an email MFA challenge |
| POST | `/account/mfa/verify/` | `EmailMFAVerifyView`: post | Verify email or authenticator-app code and issue session-bound tokens |
| POST | `/account/mfa/resend/` | `EmailMFAResendView`: post | Replace a challenge code subject to cooldown and resend limits |
| POST | `/account/mfa/select/` | `SelectMFAMethodView`: post | Select email, authenticator app or passkey for an active login challenge |
| GET, PATCH | `/account/mfa/settings/` | `MFASettingsView`: get or update | Read or update the current user's MFA methods |
| POST | `/account/mfa/totp/setup/` | `TOTPSetupView`: post | Begin authenticator-app setup for the current user |
| POST | `/account/mfa/totp/setup/verify/` | `TOTPSetupVerifyView`: post | Confirm an authenticator code and enable TOTP |
| POST | `/account/mfa/passkey/register/options/` | `PasskeyRegistrationOptionsView`: post | Create browser passkey registration options |
| POST | `/account/mfa/passkey/register/verify/` | `PasskeyRegistrationVerifyView`: post | Verify and save a browser passkey |
| POST | `/account/mfa/passkey/login/verify/` | `PasskeyLoginVerifyView`: post | Verify a passkey during login |
| GET, DELETE | `/account/mfa/passkeys/` and `/account/mfa/passkeys/{id}/` | `PasskeyCredentialViewSet` | List or revoke only the current user's passkeys |
| GET, DELETE | `/account/sessions/{id}/` | `AuthenticationSessionViewSet` | List or revoke the user's own managed sessions |
| POST | `/account/sessions/revoke-others/` | `AuthenticationSessionViewSet` | Revoke all of the user's sessions except the current session |
| POST | `/token/refresh/` | `SessionTokenRefreshView`: post | Refresh only an active managed session |

## Contracts and authorization

- Token obtain accepts email/password only. Authentication is limited to active
  `@holansl.com` accounts, plus the exact `aderemijoseph@live.com` address only
  when that account is a superuser. A valid password returns a five-minute MFA
  challenge, never tokens, unless the user has a valid remembered-browser record
  or is within the explicit 48-hour all-MFA-disabled grace period. The six-digit code is hashed, single-use and limited
  to five attempts; resend has a 30-second cooldown and three-replacement limit.
  Successful verification creates a 24-hour managed session and issues a 15-minute
  access token plus 24-hour refresh token carrying that session ID.
- With exactly `APP_ENV=development`, successful password authentication issues
  the managed access/refresh token pair without creating or emailing an MFA
  challenge. This local-only path retains email eligibility, brute-force limits,
  default-password blocking, session expiry and revocation. Production continues
  to require email OTP and signed client context; `APP_ENV=test` does not activate
  the development bypass.
- Five failed passwords in 15 minutes block the account key for 15 minutes; 20
  failures from one IP block that IP key for one hour. Responses remain neutral.
  Refresh and authenticated requests reject revoked or expired managed sessions.
- Production client IP, country, region, city, coordinates and browser information
  are accepted only inside a 90-second HMAC-signed context generated by Next.js.
  Managed sessions retain approximate location and a normalized device hash. A
  material device change or impossible travel revokes the session and requires a
  fresh password/email-OTP login. Session responses expose approximate location,
  activity and risk status to the owning user, never the signing envelope or key.
  Normal requests do not lock or rewrite the session row. Activity/location is
  conditionally persisted at most once every ten minutes, while risk revocation is
  an atomic active-to-revoked transition that ordinary updates cannot reverse.
  Development sessions skip device and impossible-travel evaluation so unsigned
  localhost requests cannot revoke themselves; their expiry and manual/logout
  revocation checks remain enforced.
- Login OTP email uses the sensitive immediate email-only service only when email
  MFA is enabled and selected. Security-critical password reset and recovery
  messages continue to bypass notification preferences. Codes are not
  persisted in notification/outbox records, audit metadata, API responses or URLs.
- WebAuthn uses `WEBAUTHN_ORIGIN` and `WEBAUTHN_RP_ID`. Local development should
  use `http://localhost:3000` and `localhost`; production should use the exact
  HTTPS frontend origin and its registrable host, for example
  `https://admin.holansl.com` and `admin.holansl.com`. These values must be
  configured independently in Render and local `.env` files; the API domain is
  not the WebAuthn relying-party origin.
- Authenticator-app enrollment returns an authenticated QR-code data URI and an
  `otpauth://` fallback. TOTP uses a 20-byte base32 secret, SHA-1 HMAC, six-digit
  codes and 30-second time steps. Verification accepts the current step plus one
  adjacent step on either side to tolerate small device/server clock drift; the
  server host and user device should still use reliable network time.
- Logout accepts {"access":"TOKEN","refresh":"TOKEN"}. Both JWTs must be
  signed, unexpired, have their expected token types and belong to the same user.
  A successful request blacklists both JWT IDs, immediately rejects the access
  token on authenticated APIs, prevents refresh, and records a LOGOUT audit event.
  Invalid or mismatched pairs return 400 and record a token-free failed event.
- must_change_password blocks token login and triggers reset email flow; it is not
  the restricted authenticated change-password session described in old planning.
- Reset request accepts {"email":"staff@example.invalid"} with neutral eligibility
  wording. Verify accepts {"code":"RESET_CODE"}. Confirm accepts code, password and
  password_confirm. Expired/used/invalid codes and mismatched/weak passwords fail
  validation. See PasswordReset*Serializer for exact response/validation details.
- GET /account/me/ returns CurrentUserSerializer identity, profile, roles and
  formatted permissions. UserSummarySerializer and StaffProfileReadSerializer
  define list/detail contracts; UserWriteSerializer and StaffProfileWriteSerializer
  define writes. Do not reuse read-only response fields as write payloads.
- PATCH /account/me/profile/ accepts only first_name, last_name, middle_name,
  phone_number, address, sex, date_of_birth and nationality. It never changes
  username, email, employment, department, reporting manager, roles, permissions
  or account status. Changes are scoped to the authenticated user and audited.
- Profile pictures accept JPEG, PNG or WebP uploads up to 5 MB. The submitted
  image must be valid and square; the server normalizes it to 512x512 WebP,
  stores it in the separate `SUPABASE_PROFILE_PICTURE_BUCKET` private Supabase
  bucket and exposes it only through the authenticated profile-picture endpoint.
  Objects use one normalized username-based `avatar.webp` path per user and are
  replaced with an upsert rather than accumulating multiple current avatars.
  Non-image files are rejected. Profile pictures belong to `User`, so accounts
  without a StaffProfile, including superusers, can use avatars.
- GET /account/dashboard-overview/?range=week|month|quarter|year consolidates the
  Overview into one authenticated request. `cards.notifications` is always scoped
  to the current recipient. `cards.tasks` is included only for a currently active
  staff profile and counts that user's non-archived active assignments.
  `cards.approvals` requires `procurement.approve_invoicerequest`, and `analytics`
  requires `procurement.view_itemtracker`. Unauthorized keys are omitted; an
  included zero means the user is authorized but currently has no matching rows.
- User/profile/department APIs require staff status and strict model permissions,
  including view permissions for reads. User/profile PUT and PATCH enforce the
  same rules; account status also requires change_user, role assignment change_role
  and possession of assigned permissions. Superuser accounts remain protected.
  Permanent user/profile deletion remains superuser-only.
- Department leadership uses CanManageDepartmentLeadership; hierarchy validation
  lives in models/serializers. Role/permission routes require staff status and
  strict model permissions (accounts.*_role and auth.view_permission respectively).
- Audit/login lists, summary and AI actions require accounts.view_auditlog, with
  a superuser bypass. IsSecurityExecutive is retained as a compatibility class
  name, but no longer checks role names.
- CEO/CTO receive new permissions through creation/migration hooks; explicit
  initial provisioning and operational limits are documented in
  [executive rollout](../operations/EXECUTIVE_PERMISSIONS.md).

## Filtering and examples

User filters include email, names, staff/active state and groups; profiles include
department, reporting manager, job title and user state. Audit and login filtering
differ; check each view's filterset_fields/search_fields/ordering_fields.
Summary/AI supports range=month|quarter|year and caches aggregate work by range.

```http
GET /account/login-activity/?user={id}&page=1&page_size=10&ordering=-created_at
GET /account/audit-logs/summary/?range=month
```

Summary/AI invalid ranges return 400; unavailable AI may return 503, provider
failure 502. Other common failures follow [shared conventions](API_CONVENTIONS.md).

## Integrations and known differences

Password reset and default-password login call notifications.services.send_sensitive_email
from accounts/utils.py; notifications owns Resend transport. Email sender/API
configuration, NOTIFICATION_EMAIL_ENABLED and FRONTEND_URL are required.
The service sends immediately and returns only safe acceptance metadata; reset
links never enter dashboard/WhatsApp, the outbox, audit metadata or API responses.
On failure, existing account handling invalidates the new reset record and returns
the existing error response. No background retry occurs; the user can request a
fresh link. Existing eligibility-neutral responses and routes are unchanged.
Security AI/configured cache require
their provider/cache settings; implementation is not proof of live availability.

There are no registered /account/change-password/ or dedicated user
activate/deactivate action routes. Next.js clears its HTTP-only cookies immediately
and schedules `/account/logout/` as post-response work.
Do not copy hypothetical role/department fields from the old handover.

The SimpleJWT blacklist application must be migrated during deployment so its
OutstandingToken and BlacklistedToken tables exist. No accounts migration is
introduced; the tables come from the installed SimpleJWT package migrations.

## Verification

`create_default_account_data` seeds departments by unique code, preserving existing
names, descriptions, IDs and relationships when a department was renamed. If the
code is absent, an existing default name is reused with its current code. A new
department is created only when neither code nor name exists. If code and name
match separate records, both records are preserved without merging. Existing
CEO/CTO permission removals remain preserved. Regression coverage lives in
`accounts/test_default_account_data.py` and `accounts/test_executive_permissions.py`.

Use isolated local test settings and run manage.py test accounts --keepdb.
Review accounts/tests.py and accounts/test_hierarchy.py; cover permissions,
hierarchy cycles, reset expiry/reuse, neutral reset responses and audit events.
No email or AI requests were sent as part of this documentation review.

## System Health

`GET /account/system-health/` returns the latest PostgreSQL snapshot, daily
storage history and collection status. It is private and requires an active
staff CEO or CTO with `accounts.view_system_health`, or the configured bootstrap
superuser. The `can_view_system_health` field returned by `GET /account/me/`
uses the same rule. See the [System Health runbook](../operations/SYSTEM_HEALTH.md)
for configuration and the staging verification steps.
