import frappe
from frappe.model.document import Document

MAX_REPORTING_LEVELS = 3

# Roles resolved from the employee hierarchy; they take no Assign To
HIERARCHY_ROLES = ("Reporting Manager", "BU Head", "Division Head")


TABLE_FIELDTYPES = ("Table", "Table MultiSelect")
STANDARD_FIELDS = ("name", "owner", "creation", "modified", "docstatus")
ALLOWED_OPERATORS = (
    "=", "!=", ">", "<", ">=", "<=", "like", "not like", "in", "not in",
    "is", "between", "timespan", "Between", "Timespan",
)


class WorkflowRule(Document):
    def on_update(self):
        # Every form with a rule gets the Approval Status field, so its list shows the status
        from befree_workflow_management.py.workflow_request_action import clear_rule_forms_cache, ensure_status_field

        ensure_status_field(self.form)
        clear_rule_forms_cache()

    def on_trash(self):
        from befree_workflow_management.py.workflow_request_action import clear_rule_forms_cache

        clear_rule_forms_cache()

    def validate(self):
        self.validate_conditions()
        self.validate_approval_steps()
        self.warn_missing_approvers()

    def warn_missing_approvers(self):
        """Alert (without blocking the save) when a step has nobody set for some of the
        employees the rule covers, e.g. no HRBP for a department. Requests from those
        employees can't be sent until it is set up."""
        if not self.enabled:
            return
        from befree_workflow_management.py import workflow_request_action as engine

        # The active employees this rule covers, by its Applies To filters
        filters = {"status": "Active"}
        for table, child_field, employee_field in engine.RULE_FILTERS:
            values = [r.get(child_field) for r in self.get(table) if r.get(child_field)]
            if values:
                filters[employee_field] = ["in", values]

        def covered_values(employee_field):
            return sorted(v for v in set(frappe.get_all("Employee", filters=filters, pluck=employee_field)) if v)

        def has_heads(doctype, name, parentfield):
            return bool(engine.get_employee_table(doctype, name, parentfield))

        lines = []
        for row in self.workflow_approval_step:
            if row.access != "Approve" or row.approver_type != "Role" or not row.approver_role:
                continue
            role = row.approver_role
            if row.get("email_team"):
                team = engine.get_team_for_role(role)
                if not (team and frappe.db.get_value("Workflow Team", team, "team_email")):
                    lines.append(
                        f"<li>Step {row.idx}, <b>{frappe.utils.escape_html(role)}</b>: 'Also email the team mailbox' is ticked, "
                        f"but the team has no Team Email. Add it on Workflow Team {frappe.utils.escape_html(team or role)}.</li>"
                    )
            if row.assign_to == engine.WHOLE_TEAM:
                team = engine.get_team_for_role(role)
                if not team or not engine.resolve_team(None, role, engine.WHOLE_TEAM):
                    lines.append(
                        f"<li>Step {row.idx}, <b>{frappe.utils.escape_html(role)}</b>: the team has no members, "
                        "so requests can't be sent. Add members on the Workflow Team.</li>"
                    )
                continue
            if role == "BU Head":
                missing = [d for d in covered_values("department") if not has_heads("Department", d, "custom_department_head")]
                fix = "add them under BU Heads on each Department"
                what = "department"
            elif role == "Division Head":
                missing = [d for d in covered_values("custom_division") if not has_heads("Division", d, "division_heads")]
                fix = "add them under Division Heads on each Division"
                what = "division"
            elif role != "Reporting Manager" and (row.assign_to or "Location") in engine.TEAM_MATCH_FIELDS:
                team = engine.get_team_for_role(role)
                assign_to = row.assign_to or "Location"
                member_field, employee_field = engine.TEAM_MATCH_FIELDS[assign_to]
                set_for = set(
                    frappe.get_all(
                        "Workflow Team Member",
                        filters={"parenttype": "Workflow Team", "parent": team, "parentfield": "members"},
                        pluck=member_field,
                    )
                ) if team else set()
                dept_field = engine.DEPARTMENT_ROLE_FIELDS.get(role) if assign_to == "Department" else None
                missing = [
                    v for v in covered_values(employee_field)
                    if v not in set_for and not (dept_field and has_heads("Department", v, dept_field))
                ]
                fix = f"add them in Workflow Team {team}" if team else f"set up a Workflow Team for {role}"
                if dept_field:
                    fix = f"add them under {frappe.get_meta('Department').get_label(dept_field)} on each Department, or in Workflow Team {team}"
                what = engine.ASSIGN_TO_WORDS[assign_to]
            else:
                continue
            if missing:
                shown = ", ".join(frappe.bold(v) for v in missing[:10])
                more = f" and {len(missing) - 10} more" if len(missing) > 10 else ""
                lines.append(
                    f"<li>Step {row.idx}, <b>{frappe.utils.escape_html(role)}</b>: nobody is set for {shown}{more}. "
                    f"Requests from employees of that {what} can't be sent until you {fix}.</li>"
                )
        if lines:
            frappe.msgprint(
                "<ul style='padding-left:18px;margin:0'>" + "".join(lines) + "</ul>",
                title="Approvers not set",
                indicator="orange",
            )

    def validate_conditions(self):
        """Conditions are Frappe filters: [doctype, field, operator, value] on the Form's
        own fields, or [doctype, field, operator, value, source] on a linked record,
        where source is a Link field of the Form (doctype = what it links to) or
        "__requester" (the Employee who raised the request).
        """
        if not self.conditions:
            self.conditions = None
            self.condition_logic = None
            return
        try:
            conditions = frappe.parse_json(self.conditions)
        except Exception:
            frappe.throw("Conditions are not valid. Clear them and set them again.")
        if not isinstance(conditions, list):
            frappe.throw("Conditions are not valid. Clear them and set them again.")

        conditions = [c for c in conditions if c]
        if not conditions:
            self.conditions = None
            self.condition_logic = None
            return
        if not self.form:
            frappe.throw("Select the Form before adding Conditions.")

        from befree_workflow_management.py.workflow_request_action import (
            REQUESTER_DOCTYPE,
            REQUESTER_SOURCE,
            condition_source,
        )

        form_meta = frappe.get_meta(self.form)
        cleaned = []
        for i, c in enumerate(conditions, start=1):
            if not isinstance(c, list) or len(c) < 4:
                frappe.throw(f"Condition {i} is not valid. Clear it and set it again.")
            doctype, fieldname, operator = c[0], c[1], c[2]
            source = condition_source(c, self.form)

            if source is None:
                if doctype != self.form:
                    frappe.throw(
                        f"Condition {i} uses a field of {doctype}. Pick its Source again: "
                        f"{self.form} itself or one of its Link fields."
                    )
            elif source == REQUESTER_SOURCE:
                if doctype != REQUESTER_DOCTYPE:
                    frappe.throw(f"Condition {i}: the employee who raised it is an Employee, not a {doctype}.")
            else:
                link = form_meta.get_field(source)
                # For now only two sources: the form itself and its Employee
                if doctype != REQUESTER_DOCTYPE or source != "employee":
                    frappe.throw(f"Condition {i}: only fields of the form or of its Employee can be used.")
                if not link or link.fieldtype != "Link":
                    frappe.throw(f"Condition {i}: {self.form} has no Link field '{source}'. Did the Form change?")
                if link.options != doctype:
                    frappe.throw(
                        f"Condition {i}: '{link.label}' links to {link.options}, not {doctype}. Pick the field again."
                    )

            from befree_workflow_management.py.workflow_request_action import STATUS_FIELDS

            if source is None and fieldname in STATUS_FIELDS:
                frappe.throw(
                    f"Condition {i}: Approval Status can't be a condition. The form is still Draft when it is "
                    "sent, so the rule would never match. Remove this condition."
                )
            df = frappe.get_meta(doctype).get_field(fieldname)
            if not df and fieldname not in STANDARD_FIELDS:
                frappe.throw(f"Condition {i}: {doctype} has no field '{fieldname}'. Did the Form change?")
            if df and df.fieldtype in TABLE_FIELDTYPES:
                frappe.throw(f"Condition {i}: '{df.label}' is a table, which can't be used as a condition.")
            if operator not in ALLOWED_OPERATORS:
                frappe.throw(f"Condition {i}: the condition '{operator}' is not supported.")
            # Old-style requester conditions keep their short form
            cleaned.append(list(c[:4]) + ([source] if len(c) > 4 and c[4] else []))
        self.conditions = frappe.as_json(cleaned, indent=None)

        # Optional pattern such as "1 AND (2 OR 3)"; empty means all must match
        logic = " ".join((self.condition_logic or "").upper().split())
        if logic:
            from befree_workflow_management.py.workflow_request_action import parse_condition_logic

            try:
                parse_condition_logic(logic, len(conditions))
            except ValueError as e:
                frappe.throw(str(e), title="Condition Logic")
        self.condition_logic = logic or None

    def validate_edit_setting(self, row):
        """Only approvers can edit; Editable fields must be fields of the Form (blank = all)."""
        if row.access == "View only" or not row.can_edit:
            row.can_edit = 0
            row.editable_fields = None
            return
        from befree_workflow_management.py.workflow_request_action import parse_field_list

        fields = list(dict.fromkeys(parse_field_list(row.editable_fields)))
        if fields and self.form:
            meta = frappe.get_meta(self.form)
            unknown = [f for f in fields if not meta.get_field(f)]
            if unknown:
                frappe.throw(
                    f"Approval step {row.idx}: {self.form} has no field {', '.join(unknown)}. "
                    "Use Pick Fields to choose the editable fields again."
                )
        row.editable_fields = ", ".join(fields) or None

    def validate_approval_steps(self):
        seen_roles = {}
        seen_employees = {}

        for row in self.workflow_approval_step:
            row.access = row.access or "Approve"
            self.validate_edit_setting(row)
            # When a View only person gets access; only View only rows use it
            row.visible_from = (row.visible_from or "When sent") if row.access == "View only" else None

            if row.approver_type == "Role":
                if not row.approver_role:
                    frappe.throw(f"Row {row.idx}: Approver Role is required.")

                # Assign To: team roles (HRBP, IT, Finance, ...) default to Location;
                # hierarchy roles have none
                if row.approver_role in HIERARCHY_ROLES:
                    row.assign_to = None
                else:
                    if not frappe.db.exists("Workflow Team", {"workflow_role": row.approver_role}):
                        frappe.throw(
                            f"Row {row.idx}: Role '{row.approver_role}' has no Workflow Team. "
                            "Create a Workflow Team for it first."
                        )
                    row.assign_to = row.assign_to or "Location"

                # A role may appear once per Assign To (e.g. HRBP by Department and HRBP by Location)
                key = (row.approver_role, row.assign_to)
                label = row.approver_role + (f" ({row.assign_to})" if row.assign_to else "")

                if key in seen_roles:
                    frappe.throw(
                        f"Row {row.idx}: Role '{label}' is already used in row "
                        f"{seen_roles[key]}. Each role can appear only once in a rule."
                    )
                seen_roles[key] = row.idx

                # Levels apply only to Reporting Manager: 1 = manager, up to 3 levels up the chain
                if row.approver_role == "Reporting Manager":
                    row.levels = row.levels or 1
                    if not 1 <= row.levels <= MAX_REPORTING_LEVELS:
                        frappe.throw(
                            f"Row {row.idx}: Levels must be between 1 and {MAX_REPORTING_LEVELS}."
                        )
                else:
                    row.levels = 1

                # Clear fields that do not apply to this type
                row.approver_employee = None

            elif row.approver_type == "User":
                if not row.approver_employee:
                    frappe.throw(f"Row {row.idx}: Approver Employee is required.")

                if row.approver_employee in seen_employees:
                    frappe.throw(
                        f"Row {row.idx}: Employee '{row.approver_employee}' is already used in row "
                        f"{seen_employees[row.approver_employee]}. Each employee can appear only once in a rule."
                    )
                seen_employees[row.approver_employee] = row.idx

                # Clear fields that do not apply to this type
                row.approver_role = None
                row.levels = 1
                row.assign_to = None

        if self.workflow_approval_step and not any(
            row.access == "Approve" for row in self.workflow_approval_step
        ):
            frappe.throw("At least one step must have Access = Approve.")


def _photo(employee_row):
    """The person's photo: Employee image, else their User image."""
    if employee_row.get("image"):
        return employee_row.image
    if employee_row.get("user_id"):
        return frappe.db.get_value("User", employee_row.user_id, "user_image")
    return None


def _person(employee):
    row = frappe.db.get_value(
        "Employee", employee, ["name", "employee_name", "user_id", "status", "designation", "image"], as_dict=True
    )
    if not row:
        return {"id": employee, "name": employee, "user": None, "status": "Missing", "designation": None, "image": None}
    return {
        "id": row.name,
        "name": row.employee_name,
        "user": row.user_id,
        "status": row.status,
        "designation": row.designation,
        "image": _photo(row),
    }


def _step_label(row):
    if row.approver_type == "User":
        return "Fixed approver"
    label = row.approver_role or "Role"
    if row.assign_to:
        label += f" · {row.assign_to}"
    return label


def _plain_context(emp):
    """Names used in the plain-language preview: first name, department, division, branch."""
    dept = emp.department and (frappe.db.get_value("Department", emp.department, "department_name") or emp.department)
    return frappe._dict(
        first=(emp.employee_name or emp.name).split()[0],
        dept=dept,
        division=emp.custom_division,
        branch=emp.branch,
    )


def _plain_reason(row, level, ctx, employee=None):
    """Why this person approves, in plain words about this employee, e.g. "Kirti's manager"."""
    from befree_workflow_management.py import workflow_request_action as engine

    if row.approver_type == "User":
        return "Named in this rule" if row.access == "View only" else "Named approver"
    role = row.approver_role
    if role == "Reporting Manager":
        return {1: f"{ctx.first}'s manager", 2: f"{ctx.first}'s manager's manager"}.get(
            level, f"{ctx.first}'s manager, {level} levels up"
        )
    if role == "BU Head":
        return f"BU Head of {ctx.dept}" if ctx.dept else "BU Head"
    if role == "Division Head":
        return f"Head of the {ctx.division} division" if ctx.division else "Division head"
    if row.assign_to == "Team Manager":
        return f"Manager of the {role}; can pass it to someone in the team"
    if row.assign_to == engine.WHOLE_TEAM:
        return f"Any member of the {role}"
    where = {"Department": ctx.dept, "Division": ctx.division, "Location": ctx.branch}.get(row.assign_to or "Location")
    return f"{role} for {where}" if where else role


@frappe.whitelist()
def preview_chain(rule, employee):
    """Show the approval chain a rule would build for one employee, without saving anything.

    `rule` is the rule as it is on screen (it may be unsaved).
    """
    frappe.has_permission("Workflow Rule", "read", throw=True)

    from befree_workflow_management.py import workflow_request_action as engine

    doc = frappe.get_doc(frappe.parse_json(rule))
    emp = frappe.db.get_value(
        "Employee",
        employee,
        ["name", "employee_name", "department", "custom_division", "branch", "designation", "reports_to", "image", "user_id"],
        as_dict=True,
    )
    if not emp:
        frappe.throw(f"Employee {employee} not found.")
    emp["photo"] = _photo(emp)

    ctx = _plain_context(emp)
    out = {"employee": emp, "first_name": ctx.first, "steps": [], "viewers": [], "notes": [],
           "allow_forwarding": bool(doc.get("allow_forwarding"))}

    # Does this rule cover the employee, and is it the rule that would be used?
    covered = engine.rule_match_score(doc, engine.get_employee_filter_values(employee)) is not None
    if not covered:
        out["notes"].append(f"This rule is not used for {ctx.first}: they don't match its Departments / Divisions / Branches / Employees.")
    elif not doc.enabled:
        out["notes"].append("This rule is switched off. This is what would happen once it is switched on.")
    elif doc.form and not doc.is_new():
        winner = engine.find_matching_rule(doc.form, employee)
        if winner and winner != doc.name:
            title = frappe.db.get_value("Workflow Rule", winner, "rule_name") or winner
            out["notes"].append(f"{ctx.first} actually gets the rule '{title}', because it fits them more closely.")

    step_no = 0
    surely_approved = {}  # person -> step they approve alone (so they will have approved)
    maybe_approved = {}  # person -> step where they are one of several approvers
    for row in doc.workflow_approval_step:
        # Rows still being filled in are left out of the preview
        incomplete = (row.approver_type == "Role" and not row.approver_role) or (
            row.approver_type == "User" and not row.approver_employee
        ) or not row.approver_type
        if incomplete:
            what = "an Employee" if row.approver_type == "User" else "a Role"
            out["notes"].append(f"Approval step {row.idx} is not filled in yet (pick {what}), so it is left out.")
            continue

        label = _step_label(row)
        try:
            groups = engine.resolve_rule_row(row, employee)
        except Exception as e:
            frappe.clear_last_message()
            out["steps"].append(
                {"step_no": None, "label": label, "reason": _plain_reason(row, 1, ctx), "approvers": [], "problem": str(e)}
            )
            continue

        if row.access == "View only":
            people = []
            for group in groups:
                for e in group:
                    if e and e != employee and e not in [p["id"] for p in people]:
                        people.append(_person(e))
            timing = row.visible_from or "When sent"
            out["viewers"].append(
                {
                    "label": label,
                    "reason": _plain_reason(row, 1, ctx, employee),
                    "people": people,
                    "visible_from": timing,
                    # how many approval steps come before this row
                    "after_step": step_no if timing == "At this point" else 0,
                    "notify": row.notify or "System + Email",
                }
            )
            continue

        is_rm = row.approver_type == "Role" and row.approver_role == "Reporting Manager"
        for level, group in enumerate(groups, start=1):
            step_no += 1
            cleaned = list(dict.fromkeys(e for e in group if e))
            others = [e for e in cleaned if e != employee]
            step = {
                "step_no": step_no,
                "label": f"{label} · Level {level}" if is_rm and (row.levels or 1) > 1 else label,
                "reason": _plain_reason(row, level, ctx, employee),
                "approvers": [_person(e) for e in others],
                "notes": [],
                "problem": None,
                "skipped": None,
                "notify": row.notify or "System + Email",
            }
            repeat = next((e for e in others if e in surely_approved), None)
            if not cleaned:
                step["problem"] = engine.missing_approver_message(row, employee) + " Until then this employee can't send the request."
            elif not others:
                step["approvers"] = [_person(employee)]
                step["skipped"] = "Resolves only to the employee themself, and nobody approves their own request."
            elif repeat:
                step["skipped"] = (
                    f"{_person(repeat)['name']} already approved at step {surely_approved[repeat]}."
                )
            else:
                maybe = [e for e in others if e in maybe_approved]
                if maybe:
                    step["notes"].append(
                        "Skipped if "
                        + " or ".join(f"{_person(e)['name']} approves step {maybe_approved[e]}" for e in maybe)
                        + "."
                    )
                if len(others) == 1:
                    surely_approved.setdefault(others[0], step_no)
                else:
                    for e in others:
                        maybe_approved.setdefault(e, step_no)
                if len(others) > 1:
                    step["notes"].append("Any one of them can approve.")
                if len(others) < len(cleaned):
                    step["notes"].append("The employee is left out of their own step.")
                if row.approver_type == "Role" and row.get("email_team"):
                    team = engine.get_team_for_role(row.approver_role)
                    mailbox = team and frappe.db.get_value("Workflow Team", team, "team_email")
                    step["notes"].append(
                        f"The team mailbox {mailbox} is emailed too." if mailbox
                        else f"'Also email the team mailbox' is ticked, but team {team or row.approver_role} has no Team Email."
                    )
                if row.approver_type == "Role" and row.assign_to == "Team Manager":
                    step["notes"].append("Can approve, or assign it to a member of the team.")
                elif row.approver_type == "Role" and row.assign_to in engine.TEAM_MATCH_FIELDS:
                    value, not_in_team = engine.team_match_info(employee, row.approver_role, row.assign_to)
                    what = engine.ASSIGN_TO_WORDS[row.assign_to]
                    if not_in_team and row.assign_to == "Department" and row.approver_role in engine.DEPARTMENT_ROLE_FIELDS:
                        label = frappe.get_meta("Department").get_label(engine.DEPARTMENT_ROLE_FIELDS[row.approver_role])
                        step["notes"].append(f"Taken from {label} on the {value} department.")
                    else:
                        step["notes"].append(f"Matched on the employee's {what}: {value}.")
                missing = [p["name"] for p in step["approvers"] if not p["user"]]
                if missing:
                    step["notes"].append("No login: " + ", ".join(missing) + ".")
            out["steps"].append(step)

        if is_rm and len(groups) < (row.levels or 1):
            n = len(groups)
            out["notes"].append(
                f"{ctx.first} has only {n} manager{'s' if n != 1 else ''} above them, so only {n} "
                f"manager level{'s' if n != 1 else ''} approve{'s' if n == 1 else ''} (the rule asks for {row.levels})."
                if n
                else f"{ctx.first} has no manager set, so the manager step is skipped."
            )

    # Notifications, with the people named where they are known up front
    def who(row):
        if row.send_to == "Current approvers":
            return "whoever's turn it is"
        if row.send_to == "Approvers so far":
            return "everyone who has approved"
        if row.send_to == "Viewers":
            return "the view-only people"
        try:
            people = engine.notification_recipients(row, employee)
        except Exception:
            frappe.clear_last_message()
            people = []
        names = [_person(e)["name"] for e in people if e]
        if row.send_to == "Requester":
            return names[0] if names else ctx.first
        if not names:
            return {"Requester's manager": f"{ctx.first}'s manager (none set)",
                    "BU Head": "the BU Head (none set)"}.get(row.send_to, row.send_to)
        return engine._join_names(names, "and")

    out["notifications"] = [
        {
            "event": n.event,
            "send_to": n.send_to,
            "channel": n.channel,
            "who": who(n),
            "custom": False,
            "template": doc.get(engine.TEMPLATE_FIELD[n.event]) if n.event in engine.TEMPLATE_FIELD and n.channel not in ("System", "Bell") else None,
        }
        for n in engine.notification_rows(doc)
        if n.channel != engine.PER_STEP
    ]

    approve_steps = [st for st in out["steps"] if st.get("step_no")]
    if approve_steps and all(st.get("skipped") for st in approve_steps):
        out["notes"].append(f"Every step would be skipped for {ctx.first}, so they couldn't send this request.")
        out["all_skipped"] = True

    return out
