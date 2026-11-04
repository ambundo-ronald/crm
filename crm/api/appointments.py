"""Personal appointments for CRM staff and external agents.

Meetings can precede a lead. Conversion links the original Event and is serialized
on that Event so retries cannot create a second lead.
"""

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

from crm.api import check_app_permission
from crm.api.agent import APPOINTMENT_FIELDS, appointment_time, deny, own_lead, payload, project, record_name
from crm.permissions.commission_agent import is_agent


EVERYONE = "*"
REMARKS_FIELD = "crm_completion_remarks"


def allow_past_appointments():
	return bool(frappe.db.get_single_value("FCRM Settings", "allow_past_appointments"))


def calendar_owners(user):
	"""Users whose calendars `user` may view; EVERYONE when unrestricted."""
	if is_agent():
		return [user]
	from crm.permissions.org_hierarchy import calendar_owners as team

	return team(user)


def resolve_owners(user, owner):
	"""Map the requested calendar (empty: own, EVERYONE: whole team, or one user) to owners."""
	allowed = calendar_owners(user)
	if not owner:
		return [user]
	if owner == EVERYONE:
		return allowed
	owner = record_name(owner)
	if allowed != EVERYONE and owner not in allowed:
		deny()
	return [owner]


def team_event(row):
	"""Read-only access to a teammate's CRM appointment; personal desk events stay private."""
	if row.event_category != "Meeting" or row.sync_with_google_calendar or row.pulled_from_google_calendar:
		deny()
	if row.reference_docname:
		permitted_lead(row.reference_docname)


def require_user():
	if is_agent():
		from crm.permissions.commission_agent import require_agent

		return require_agent()
	if frappe.session.user == "Guest" or not check_app_permission():
		deny()
	return frappe.session.user


def permitted_lead(name):
	name = record_name(name)
	if is_agent():
		return own_lead(name, frappe.session.user)
	doc = frappe.get_doc("CRM Lead", name)
	doc.check_permission("read")
	return doc


def own_event(name, write=False, for_update=False):
	name = record_name(name)
	from crm.migration.appointments import linked_event

	if write and linked_event(name):
		deny()
	if not frappe.db.exists("Event", {"name": name, "owner": frappe.session.user, "event_type": "Private"}):
		deny()
	doc = frappe.get_doc("Event", name, for_update=for_update)
	if doc.owner != frappe.session.user or doc.event_type != "Private":
		deny()
	if doc.reference_doctype:
		if doc.reference_doctype != "CRM Lead" or not doc.reference_docname:
			deny()
		permitted_lead(doc.reference_docname)
	elif doc.reference_docname:
		deny()
	if not is_agent():
		doc.check_permission("write" if write else "read")
	if write and (
		doc.event_participants
		or doc.links
		or doc.repeat_this_event
		or doc.sync_with_google_calendar
		or doc.pulled_from_google_calendar
	):
		deny()
	return doc


def rows(user, start, end, lead=None, owners=None):
	"""Calendar rows for `owners` (default: only `user`; EVERYONE: all users).

	Rows owned by someone else are read-only and carry their `owner`.
	"""
	owners = [user] if owners is None else owners
	candidates = frappe.db.sql(
		f"""select e.name, e.subject, e.starts_on, e.ends_on, e.location, e.status, e.reference_docname,
          e.{REMARKS_FIELD} as remarks, e.owner, e.event_category,
          e.sync_with_google_calendar, e.pulled_from_google_calendar
        from tabEvent e
        where (%(everyone)s or e.owner in %(owners)s) and e.event_type = 'Private'
          and (e.reference_doctype = 'CRM Lead' or
               (coalesce(e.reference_doctype, '') = '' and coalesce(e.reference_docname, '') = ''))
          and e.starts_on < %(end)s and e.ends_on > %(start)s
          and (%(lead)s is null or e.reference_docname = %(lead)s)
        order by e.starts_on, e.name limit 501""",
		{
			"everyone": owners == EVERYONE,
			"owners": tuple(owners) if owners != EVERYONE else ("",),
			"start": start,
			"end": end,
			"lead": lead,
		},
		as_dict=True,
	)
	from crm.migration.appointments import calendar_rows

	imported, limited, imported_events = calendar_rows(user, start, end, lead, owners)
	visible = []
	for row in candidates:
		if row.name in imported_events:
			continue
		try:
			if row.owner == user:
				own_event(row.name)
			else:
				team_event(row)
		except (frappe.PermissionError, frappe.DoesNotExistError):
			continue
		for field in ("event_category", "sync_with_google_calendar", "pulled_from_google_calendar"):
			row.pop(field)
		if row.owner == user:
			row.pop("owner")
		else:
			row.read_only = True
		visible.append(row)
	visible.extend(frappe._dict(row) for row in imported)
	visible.sort(key=lambda row: (str(row.starts_on), row.name))
	return visible[:500], limited or len(candidates) > 500 or len(visible) > 500


@frappe.whitelist(methods=["GET", "POST"])
def list_appointments(start, end, lead=None, owner=None):
	user = require_user()
	start, end = appointment_time(start), appointment_time(end)
	if end <= start or (end - start).total_seconds() > 32 * 86400:
		frappe.throw(_("Choose a calendar range of up to 32 days"), frappe.ValidationError)
	if lead:
		lead = permitted_lead(lead).name
	owners = resolve_owners(user, owner)
	appointments, truncated = rows(user, start, end, lead, owners)
	team = calendar_owners(user)
	return {
		"appointments": appointments[:500],
		"truncated": truncated,
		"time_zone": frappe.utils.get_system_timezone(),
		"team_view": team != [user],
		# None: any user may be chosen; otherwise the teammates within the sales hierarchy.
		"team_members": None if team == EVERYONE else [member for member in team if member != user],
		"allow_past_appointments": allow_past_appointments(),
	}


@frappe.whitelist(methods=["POST"])
def save_appointment(data, lead=None, name=None):
	user = require_user()
	lead = permitted_lead(lead).name if lead else None
	values = payload(data, ("subject", "starts_on", "ends_on", "location", "status", "remarks"))
	remarks = (values.pop("remarks", None) or "").strip()
	previous_start = previous_status = None
	if name:
		doc = own_event(name, write=True)
		if (doc.reference_docname or None) != lead:
			deny()  # Re-linking is reserved for the conversion operation.
		previous_start, previous_status = get_datetime(doc.starts_on), doc.status
	else:
		doc = frappe.get_doc(
			{
				"doctype": "Event",
				"owner": user,
				"event_type": "Private",
				"event_category": "Meeting",
				"reference_doctype": "CRM Lead" if lead else None,
				"reference_docname": lead,
				"status": "Open",
				"send_reminder": 0,
				"sync_with_google_calendar": 0,
			}
		)
		if not is_agent():
			doc.check_permission("create")
	doc.update(values)
	if not isinstance(doc.subject, str) or not doc.subject.strip() or len(doc.subject) > 140:
		frappe.throw(_("Enter an appointment title of up to 140 characters"), frappe.ValidationError)
	if doc.status not in ("Open", "Completed", "Cancelled"):
		frappe.throw(_("Choose an available appointment status"), frappe.ValidationError)
	start = appointment_time(str(doc.starts_on or ""))
	end = appointment_time(str(doc.ends_on or ""))
	if end <= start or (end - start).total_seconds() > 7 * 86400:
		frappe.throw(_("End must follow start, within seven days"), frappe.ValidationError)
	now = now_datetime()
	if start != previous_start and start < now and not allow_past_appointments():
		frappe.throw(_("Choose a future appointment time"), frappe.ValidationError)
	if doc.status == "Completed" and start > now:
		# A meeting cannot be recorded as attended before it takes place.
		frappe.throw(_("You can complete an appointment only after it has started"), frappe.ValidationError)
	if doc.status == "Completed" and previous_status != "Completed":
		if not remarks:
			frappe.throw(_("Enter remarks to complete the appointment"), frappe.ValidationError)
		doc.set(REMARKS_FIELD, remarks)
	elif remarks:
		frappe.throw(_("Remarks are recorded when completing an appointment"), frappe.ValidationError)
	doc.starts_on, doc.ends_on = start, end
	candidates, _truncated = rows(user, start, end)
	conflict = any(row.name != name and row.status == "Open" for row in candidates)
	doc.save(ignore_permissions=is_agent())
	return {
		"appointment": project(doc, APPOINTMENT_FIELDS) | {"remarks": doc.get(REMARKS_FIELD)},
		"conflict": conflict and doc.status == "Open",
	}


@frappe.whitelist(methods=["POST"])
def convert_to_lead(name, data):
	require_user()
	doc = own_event(name, write=True)
	# Lock only after access verification. Re-read after waiting for a concurrent conversion.
	doc = own_event(name, write=True, for_update=True)
	if doc.reference_docname:
		return {"lead": doc.reference_docname, "created": False}
	if doc.status != "Completed":
		frappe.throw(_("Mark the meeting completed before creating a lead"), frappe.ValidationError)
	values = payload(data, ("first_name", "last_name", "email", "mobile_no", "organization"))
	if not (values.get("first_name") or "").strip():
		frappe.throw(_("Enter the person's name to create a lead"), frappe.ValidationError)
	lead = frappe.get_doc({"doctype": "CRM Lead", **values, "owner": frappe.session.user, "status": "New"})
	if not is_agent():
		lead.lead_owner = frappe.session.user
	lead.insert(ignore_permissions=is_agent())
	if not is_agent():
		lead.check_permission("read")
	doc.reference_doctype = "CRM Lead"
	doc.reference_docname = lead.name
	doc.save(ignore_permissions=is_agent())
	return {"lead": lead.name, "created": True}
