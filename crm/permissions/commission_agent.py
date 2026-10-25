"""Restricted HTTP surface for external agents; staff permissions are unchanged."""

import frappe
from frappe import _

ROLE = "CRM Agent"
LEGACY_ROLE = "Commission Agent"
# Earlier releases used "Agent", which other apps (e.g. Helpdesk) also define, often
# with desk access. Holding it no longer makes a user a CRM agent.
SHARED_ROLE = "Agent"
METHODS = frozenset(
	{
		"crm.api.agent.list_leads",
		"crm.api.agent.my_day",
		"crm.api.agent.complete_daily_task",
		"crm.api.agent.list_appointments",
		"crm.api.agent.save_appointment",
		"crm.api.agent.convert_appointment_to_lead",
		"crm.api.agent.get_lead",
		"crm.api.agent.save_lead",
		"crm.api.agent.list_contacts",
		"crm.api.agent.save_contact",
		"crm.api.agent.add_follow_up",
		"crm.api.agent.complete_follow_up",
		"login",
		"logout",
		"frappe.auth.get_logged_user",
		# Public onboarding endpoints retain their own invitation-key/password checks.
		# A browser may already carry an Agent session when an invite is opened.
		"crm.api.accept_invitation",
		"frappe.core.doctype.user.user.update_password",
		"frappe.core.doctype.user.user.test_password_strength",
	}
)


def is_agent(user=None):
	user = user or frappe.session.user
	return user not in ("Guest", "Administrator") and bool(
		{ROLE, LEGACY_ROLE}.intersection(frappe.get_roles(user))
	)


def require_agent():
	if not is_agent() or not frappe.db.get_value("User", frappe.session.user, "enabled"):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return frappe.session.user


def restrict_request():
	# auth_hooks runs after both API-key/OAuth and cookie authentication.
	if not is_agent():
		return
	if not frappe.db.get_value("User", frappe.session.user, "enabled"):
		frappe.throw(_("This agent account is suspended."), frappe.AuthenticationError)
	request = frappe.local.request
	from crm.api.agent_ui import CONTRACTS, override_name

	allowed = (
		METHODS
		| CONTRACTS
		| {
			"crm.api.appointments.list_appointments",
			"crm.api.appointments.save_appointment",
			"crm.api.appointments.convert_to_lead",
			"crm.api.productivity.my_day",
			"crm.api.productivity.complete_task",
		}
	)
	cmd = frappe.form_dict.get("cmd")
	path = request.path.rstrip("/") or "/"
	method = cmd or (path.removeprefix("/api/method/") if path.startswith("/api/method/") else None)
	if method in CONTRACTS and frappe.override_whitelisted_method(
		method
	) != "crm.api.agent_ui." + override_name(method):
		# Another installed app must not silently replace the restricted contract.
		frappe.throw(_("Agent access requires the restricted CRM handler."), frappe.PermissionError)
	if cmd and path.startswith("/api/method/") and path.removeprefix("/api/method/") != cmd:
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	if cmd:
		if cmd in allowed:
			return
	elif path.startswith("/api/method/"):
		if path.removeprefix("/api/method/") in allowed:
			return
	elif (path == "/crm" or path.startswith("/crm/")) and request.method in ("GET", "HEAD"):
		return
	elif path in ("/crm-agent", "/login", "/update-password") and request.method in ("GET", "HEAD"):
		# Website controllers handle redirects; raising Redirect from auth_hooks
		# bypasses Frappe's website redirect handling and produces an error page.
		return
	frappe.throw(_("This account can only access its own CRM records."), frappe.PermissionError)


def install_role():
	if frappe.db.exists("Role", ROLE):
		# This app owns the role. Desk access would make Frappe turn agents into System Users.
		frappe.db.set_value("Role", ROLE, "desk_access", 0)
	else:
		frappe.get_doc({"doctype": "Role", "role_name": ROLE, "desk_access": 0}).insert(
			ignore_permissions=True
		)

	frappe.db.set_value("CRM Invitation", {"role": SHARED_ROLE}, "role", ROLE, update_modified=False)

	# Add the new role before removing the old ones; preserve users and ownership.
	for name in frappe.get_all(
		"Has Role",
		filters={"parenttype": "User", "role": ["in", [LEGACY_ROLE, SHARED_ROLE]]},
		pluck="parent",
		distinct=True,
	):
		user = frappe.get_doc("User", name)
		if not is_crm_agent_holding_shared_role(user):
			continue
		user.append_roles(ROLE)
		user.redirect_url = "/crm"
		user.set("roles", [row for row in user.roles if row.role not in (LEGACY_ROLE, SHARED_ROLE)])
		user.save(ignore_permissions=True)
		frappe.clear_cache(user=name)


def is_crm_agent_holding_shared_role(user):
	"""Whether a holder of a pre-rename role is a CRM agent rather than, say, a Helpdesk agent."""
	roles = {row.role for row in user.roles}
	if LEGACY_ROLE in roles:
		return True
	# Every account created through CRM agent provisioning or invitation was logged.
	if frappe.db.exists("CRM Agent Access Log", {"agent": user.name}):
		return True
	return user.user_type == "Website User" and roles <= {SHARED_ROLE, "All", "Guest"}
