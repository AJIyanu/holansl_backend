# Profile and account pages

Status: PROFILE AND NOTIFICATIONS COMPLETE; OTHER PAGES PLANNED
Owner: HolanSL dashboard account experience  
Scope: authenticated staff self-service pages reached from the dashboard avatar menu

This document is the working roadmap for the profile, account settings, preferences,
notifications and help/support pages. A page is not complete until its backend
contract, frontend behaviour, tests and local development log entry are verified.

## Page roadmap

| Page | Route | Status | Primary contract |
| --- | --- | --- | --- |
| My profile | `/dashboard/account/profile` | COMPLETE | `/account/me/`, self-service profile update and profile-picture routes |
| Account settings | `/dashboard/account/settings` | PLANNED | authentication sessions and password-reset flow |
| Preferences | `/dashboard/preferences` | COMPLETE | notification preferences |
| Notifications | `/dashboard/notifications` | COMPLETE | notification inbox |
| Help and support | `/dashboard/help` | PLANNED | static help content and support contact |

## Profile page agreement

The profile page displays all information returned by `/account/me/`, grouped into
personal, employment and access information. Edit mode enables only approved
self-service fields. All other fields remain visible and disabled.

### Editable personal fields

- First name
- Last name
- Middle name
- Phone number
- Address
- Sex
- Date of birth
- Nationality

### Administrator-managed fields

- Username
- Work email
- Employee ID
- Job title
- Employment type
- Start date and end date
- Department
- Reporting manager
- Roles and permissions
- Active/staff status

Locked controls must expose a focusable tooltip/hover explanation:
“This information is managed by your administrator.” The backend enforces the same
field allowlist; disabled controls are not a security boundary.

## Profile-picture agreement

Users may upload, replace and remove their own profile picture. Accepted inputs are
common image formats, including JPEG, PNG and WebP. Non-image files are rejected.

The frontend provides a preview and a 1:1 crop/zoom interaction. The backend
verifies the file content, applies the crop, removes unnecessary metadata,
converts the final asset to WebP and stores it in a separate private
`SUPABASE_PROFILE_PICTURE_BUCKET`, never the CRM document bucket. Picture metadata
belongs to `User`, so users without a StaffProfile can upload an avatar. The
protected picture is used by the profile page, dashboard avatar and avatar menu.

The profile-picture API must enforce ownership, size/dimension limits, private
storage access, safe replacement/deletion and audit events without logging file
contents or storage credentials. Store one readable, fixed `avatar.webp` object
under the normalized username path and expose it only through the authenticated
self-profile route; never accept a user ID or storage path from the client.

## Delivery checklist

### Profile backend

- [x] Add the self-service profile update contract.
- [x] Add profile-picture metadata/storage fields and migration.
- [x] Add authenticated upload, protected retrieval and delete operations.
- [x] Validate ownership, image content, size, dimensions and WebP conversion.
- [x] Add tests for permitted fields, locked fields, upload, replacement, deletion,
  unauthorized access and provider failure.
- [x] Update account API documentation.

### Profile frontend

- [x] Build the read-only profile page and grouped information sections.
- [x] Build edit mode with disabled administrator-managed fields.
- [x] Add accessible locked-field tooltips.
- [x] Add picture preview, 1:1 crop, zoom, upload, replace and remove flows.
- [x] Use the uploaded picture in the avatar menu and profile page.
- [x] Verify loading, validation, error, empty and responsive states.

### Later pages

- [ ] Account settings.
- [x] Preferences: authenticated notification delivery channels, quiet hours and saved overrides.
- [x] Notifications: authenticated inbox with search, filters, detail view and state actions.
- [ ] Help and support.

## Status update rule

Change a page from PLANNED to IN PROGRESS when implementation begins. Change it to
COMPLETE only after the relevant source documentation, tests, formatting/type checks,
frontend verification and `DEVELOPMENT_LOG.local.md` entry are complete. Record
limitations and follow-up decisions beside the affected checklist.
