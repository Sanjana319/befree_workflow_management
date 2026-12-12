import frappe


def execute():
    """The Workflow Role "Department Head" is now "BU Head" (the Department field holding
    these people is labelled BU Heads). Renaming updates every rule step that uses it."""
    if not frappe.db.exists("Workflow Role", "Department Head"):
        return
    if frappe.db.exists("Workflow Role", "BU Head"):
        # Both exist: move the steps over, then drop the old role
        for name in frappe.get_all("Workflow Approval Step", filters={"approver_role": "Department Head"}, pluck="name"):
            frappe.db.set_value("Workflow Approval Step", name, "approver_role", "BU Head", update_modified=False)
        frappe.delete_doc("Workflow Role", "Department Head", ignore_permissions=True, force=True)
        return
    frappe.rename_doc("Workflow Role", "Department Head", "BU Head", force=True)
