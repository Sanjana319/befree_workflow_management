// Copyright (c) 2026, Befree  and contributors
// For license information, please see license.txt

// Picking a member fills in their Department, Division and Branch from the Employee
// record. Done here, not with fetch_from, so they can still be changed or cleared: a
// blank value means the member covers all of them, and fetch_from would refill it on save.
const MEMBER_FIELDS = { member_department: "department", member_division: "custom_division", member_branch: "branch" };

frappe.ui.form.on("Workflow Team Member", {
	employee(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.employee) {
			frappe.model.set_value(cdt, cdn, { member_department: "", member_division: "", member_branch: "" });
			return;
		}
		frappe.db.get_value("Employee", row.employee, Object.values(MEMBER_FIELDS)).then(({ message }) => {
			const values = {};
			for (const [field, source] of Object.entries(MEMBER_FIELDS)) values[field] = (message && message[source]) || "";
			frappe.model.set_value(cdt, cdn, values);
		});
	},
});

// Department: adds that department's active employees (and its sub-departments') as members.
// The button brings in new joiners later; existing members are never removed.
const TEAM_METHOD = "befree_workflow_management.befree_workflow_management.doctype.workflow_team.workflow_team.";

// Department: adds that department's active employees (and its sub-departments') as members.
// Changing it asks first, then swaps the previous department's members for the new one's.
// The button brings in new joiners later.
frappe.ui.form.on("Workflow Team", {
	refresh(frm) {
		frm._team_department = frm.doc.department || "";
		if (frm.doc.department) {
			frm.add_custom_button(__("Add Department Employees"), () => add_department_employees(frm));
		}
	},
	department(frm) {
		const previous = frm._team_department || "";
		const current = frm.doc.department || "";
		if (frm._reverting || previous === current) return;

		if (!previous) {
			frm._team_department = current;
			if (current) add_department_employees(frm).then(() => frm.refresh());
			return;
		}

		frappe.xcall(TEAM_METHOD + "get_department_tree", { department: previous }).then((tree) => {
			const old_rows = (frm.doc.members || []).filter((r) => tree.includes(r.member_department));
			const esc = frappe.utils.escape_html;
			const message = current
				? __("Change the department from <b>{0}</b> to <b>{1}</b>?", [esc(previous), esc(current)]) +
				  "<br><br>" +
				  __("The {0} member(s) from {1} will be removed and the active employees of {2} added. Members from other departments stay.", [old_rows.length, esc(previous), esc(current)])
				: __("Remove the department <b>{0}</b>?", [esc(previous)]) +
				  "<br><br>" +
				  __("Its {0} member(s) will be removed from the team. Members from other departments stay.", [old_rows.length]);

			frappe.confirm(
				message,
				() => {
					frm.doc.members = (frm.doc.members || []).filter((r) => !tree.includes(r.member_department));
					frm.doc.members.forEach((r, i) => (r.idx = i + 1));
					frm._team_department = current;
					frm.refresh_field("members");
					frm.dirty();
					(current ? add_department_employees(frm) : Promise.resolve()).then(() => frm.refresh());
				},
				() => {
					// Keep the previous department
					frm._reverting = true;
					frm.set_value("department", previous).then(() => (frm._reverting = false));
				}
			);
		});
	},
});

function add_department_employees(frm) {
	return frappe
		.call({
			method: TEAM_METHOD + "get_department_employees",
			args: { department: frm.doc.department },
		})
		.then(({ message }) => {
			const listed = new Set((frm.doc.members || []).map((r) => r.employee));
			let added = 0;
			(message || []).forEach((emp) => {
				if (listed.has(emp.name)) return;
				const row = frm.add_child("members");
				row.employee = emp.name;
				row.employee_name = emp.employee_name;
				for (const [field, source] of Object.entries(MEMBER_FIELDS)) row[field] = emp[source] || "";
				listed.add(emp.name);
				added++;
			});
			frm.refresh_field("members");
			if (added) frm.dirty();
			frappe.show_alert({
				message: added
					? __("{0} employee(s) of {1} added. Save to keep them.", [added, frm.doc.department])
					: __("All active employees of {0} are already members.", [frm.doc.department]),
				indicator: added ? "green" : "blue",
			});
		});
}
