import frappe


def execute():
    """Give existing request steps a step number: each step was one approver, so step_no = idx."""
    steps = frappe.get_all(
        "Workflow Request Step",
        filters={"step_no": ["in", [0, None]]},
        fields=["name", "idx"],
    )
    for step in steps:
        frappe.db.set_value("Workflow Request Step", step.name, "step_no", step.idx, update_modified=False)
