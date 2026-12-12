# Copyright (c) 2026, Befree  and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

# Roles the engine resolves from the hierarchy; a team cannot take them over.
# HRBP is allowed: its team holds the Location HRBPs (rule step HRBP Scope = Location).
BUILT_IN_ROLES = ("Reporting Manager", "BU Head", "Division Head")


class WorkflowTeam(Document):
	def validate(self):
		if self.workflow_role in BUILT_IN_ROLES:
			frappe.throw(
				f"'{self.workflow_role}' is resolved from the employee hierarchy and cannot be a team role."
			)

		other = frappe.db.get_value(
			"Workflow Team", {"workflow_role": self.workflow_role, "name": ["!=", self.name]}
		)
		if other:
			frappe.throw(f"Role '{self.workflow_role}' is already used by team '{other}'.")

		# Picking (or changing) the Department brings in its active employees
		if self.department and (self.is_new() or self.has_value_changed("department")):
			# Changing the Department swaps the old department's members for the new one's
			previous = None if self.is_new() else (self.get_doc_before_save() or frappe._dict()).get("department")
			if previous:
				self.remove_department_members(previous)
			self.add_department_employees()

		if not self.members:
			frappe.throw("Add at least one member.")

		seen = {}
		for row in self.members:
			key = (row.employee, row.member_department or "", row.member_division or "", row.member_branch or "")
			if key in seen:
				where = " / ".join(x for x in (row.member_department, row.member_division, row.member_branch) if x) or "everyone"
				frappe.throw(
					f"Row {row.idx}: {row.employee} is already listed for {where} in row {seen[key]}."
				)
			seen[key] = row.idx

	def remove_department_members(self, department):
		"""Drop the members whose Department is this department or one of its sub-departments."""
		tree = set(department_tree(department))
		self.members = [row for row in self.members if row.member_department not in tree]
		for idx, row in enumerate(self.members, 1):
			row.idx = idx

	def add_department_employees(self):
		"""Add the department's active employees who are not members yet. Returns how many were added."""
		listed = {row.employee for row in self.members}
		added = 0
		for emp in department_employees(self.department):
			if emp.name in listed:
				continue
			self.append("members", member_row(emp))
			listed.add(emp.name)
			added += 1
		return added


def member_row(emp):
	"""A member row with the employee's own Department, Division and Branch."""
	return {
		"employee": emp.name,
		"employee_name": emp.employee_name,
		"member_department": emp.department,
		"member_division": emp.custom_division,
		"member_branch": emp.branch,
	}


def department_tree(department):
	return [department] + (frappe.db.get_descendants("Department", department) or [])


def department_employees(department):
	"""Active employees of the department and its sub-departments."""
	departments = department_tree(department)
	return frappe.get_all(
		"Employee",
		filters={"status": "Active", "department": ["in", departments]},
		fields=["name", "employee_name", "department", "custom_division", "branch"],
		order_by="employee_name asc",
	)


@frappe.whitelist()
def get_department_employees(department):
	frappe.has_permission("Workflow Team", "write", throw=True)
	return department_employees(department)


@frappe.whitelist()
def get_department_tree(department):
	frappe.has_permission("Workflow Team", "read", throw=True)
	return department_tree(department)
