# Restricted Agent access

Status: implemented and validated locally on dev2. Production is unchanged; a separate staging site remains required before release.

## Invite and access

Use **Settings > User Management > Invite User**, enter the email and choose **Agent** under **Invite As**. Manager and Sales User retain their existing behavior. Agent invitations create restricted Website Users and direct them to `/crm`, using the original CRM interface. Existing accounts are rejected rather than silently converted to agents. No separate agent workspace is required; old `/crm-agent` bookmarks redirect to `/crm`.

Agents use Leads, Contacts, Tasks, My Day and My Calendar. They can create leads and contacts, update permitted fields, add follow-up tasks and book personal appointments, including meetings before a lead exists. Their account menu offers Light, Dark, System and logout.

## Access policy

- Leads are scoped to stored `owner`, not mutable sales owner, assignment or sharing. Converted leads are read-only.
- Contacts are visible if created by the agent or explicitly linked to a lead they own. Shared contacts are read-only; unrelated links and internal fields are omitted.
- Tasks must be created by the agent and reference a lead they own. Appointments are personal private Events, unlinked or linked to an owned lead.
- Agents cannot access ERPNext, Desk, deals, organizations, administration, exports, bulk imports, private files, other users' records or unrestricted APIs.

The server applies default-deny request restrictions even when extra staff roles are accidentally added (the literal Administrator account is exempt). Frontend navigation is not the security boundary. Native CRM API requests use a restricted compatibility layer with explicit field projections, scoped queries/counts and validated writes. Staff calls retain their original handlers, including earlier installed-app overrides. If another app replaces the restricted handler, agent requests fail closed.

Agent list customization, custom form scripts, attachments, email activity, sharing and realtime subscriptions are unavailable. Agent activity contains scoped creation, tasks and appointments; it does not expose internal staff history. Guarded operations do not grant broad DocType permissions.

## Administration and existing accounts

**Settings > User Management > Agents** remains an administrator lifecycle console, with **Invite an Agent** linking to the normal invitation screen. It is not a separate interface for agents.

Administrators can suspend/reactivate access and view immutable access history. Suspension revokes sessions, API/OAuth credentials and pending setup links while preserving records and ownership. Reactivation requires a compatible restricted account; revoked credentials stay invalid. Setup email actions require confirmation, working outgoing mail and an unmuted site. Audit history covers these console actions, not arbitrary database or third-party changes.

Run `bench --site <site> migrate` and rebuild frontend assets on deployment. Migration adds the **CRM Agent** role (forcing its desk access off) and moves existing **Commission Agent** and CRM-owned **Agent** memberships to it, updating their landing route without changing record ownership. **Commission Agent** remains recognized by the request guard for compatibility. Plain **Agent** is no longer treated as a CRM agent because other apps such as Helpdesk define it; only its holders that have a CRM Agent Access Log entry, or are Website Users with no other role, are migrated. Review other roles before repurposing an account. Do not delete audit records or automatically reactivate suspended accounts during rollback.

## Local validation

Role rename (2026-10-25): On erp.norwawater.com, accepting an Agent invitation as a guest returned 403 "Site defaults added incompatible roles" with no Error Log entry. The site's existing **Agent** role is likely shared with another app and has desk access, which makes Frappe save the invitee as a System User and fails the agent profile check. CRM now uses its own **CRM Agent** role. Pending invitations are moved to it during migration. Nine request-guard/migration unit tests pass; hosted verification is pending deployment.

Invitation diagnostics (2026-10-23): If acceptance fails after reaching the CRM handler, an entry titled **CRM invitation failure <reference>** is queued in Error Log and also written to `crm.invitation.log`. It identifies account acceptance, password-link creation or existing-account login, with exception type and stack locations only. It deliberately omits exception text, request metadata, keys, passwords and account details. Deferred Error Log insertion can take time; the site log is the fallback. Errors in a proxy or an earlier authentication hook cannot be captured by this handler. This is diagnostic instrumentation, not a confirmed fix for the remaining hosted-site 403. Ten isolated tests pass; full Frappe/browser verification remains blocked by the local Docker/WSL failure.

Invitation fix (2026-10-22): An existing Agent browser session was blocked from opening the invitation acceptance API. The guard now allows that exact API, the `/update-password` page, and Frappe's password-strength/update APIs. Invitation keys and Frappe's password validation remain required by their handlers; ERPNext/Desk, private files and unrelated APIs remain blocked. Seven isolated request-guard tests pass via `python -m unittest discover -s crm/tests -p '*guard_unit.py' -v`. End-to-end invitation/password verification for this fix remains pending because the local Docker WSL engine cannot start. This patch must be deployed to the affected site before it changes the user's invitation flow.

Local site: http://localhost:18000/crm. Synthetic agent: `dev2.agent.a@example.invalid`, password `Local-Dev2-Only-2026`. These fixtures belong only on the isolated, mail-muted `crm.localhost` site and must never be deployed.

After deploying the updated app into the local bench:

```powershell
docker exec -w /workspace/frappe-bench crm-dev2-backend-1 bench --site crm.localhost run-tests --module crm.tests.test_agent_ui
docker exec -w /workspace/frappe-bench crm-dev2-backend-1 bench --site crm.localhost run-tests --module crm.tests.test_agent_admin
docker exec -w /workspace/frappe-bench crm-dev2-backend-1 bench --site crm.localhost run-tests --module crm.tests.test_productivity
node docker/local/agent-native-browser.cjs
```

The native UI suite covers role invitations, legacy-role migration, scoped native APIs, forged writes, extra roles, suspended access, staff delegation and handler replacement. Browser validation covers desktop/mobile lead and contact creation, follow-up tasks, personal calendar/My Day, API isolation, legacy redirects and administrator invitation controls. Older standalone-agent browser scripts describe the retired interface and are superseded by `agent-native-browser.cjs`.

The original CRM Invitation suite cannot initialize because the local ERPNext fixture lacks the Payment Gateway DocType; focused invitation regressions run in `test_agent_ui`. No real invitation email has been sent. Separate Cloud staging, installed-app access auditing, actual email delivery, backup/restore and production patch matching remain release gates. See [roadmap](dev2-roadmap.md) and [local setup](../docker/local/README.md).
