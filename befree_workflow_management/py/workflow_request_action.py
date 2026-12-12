import frappe
from frappe import _
import frappe.share
from frappe.utils import escape_html, now_datetime

# Doctypes that must never trigger workflow logic
SKIP_DOCTYPES = (
    "Workflow Request",
    "Workflow Request Step",
    "Workflow Rule",
    "Workflow Approval Step",
    "Workflow Rule Role",
    "Workflow Department",
    "Workflow Division",
    "DocType",
    "DocField",
    "Custom Field",
    "Property Setter",
    "Module Def",
    "Comment",
    "Error Log",
    "Activity Log",
    "Version",
    "API Request Log",
    "Scheduled Job Log",
)

# Once sent, a document stays locked in every state: a rejected document is not
# edited and re-sent; the employee raises a new request instead
ACTIVE_STATUSES = ("Pending", "Approved", "Rejected")

LOCK_MESSAGES = {
    "Pending": "This document is locked because it is in approval.",
    "Approved": "This document is locked because it has been approved.",
    "Rejected": "This document is locked because its request was rejected. Raise a new request instead.",
}


def supports_approval(doctype):
    """Only ordinary record doctypes can go through approval.

    Single doctypes (tool pages such as Payment Reconciliation), child tables,
    virtual doctypes and this app's own doctypes are never approval targets.
    """
    if not doctype or doctype in SKIP_DOCTYPES:
        return False
    meta = frappe.get_meta(doctype)
    if meta.issingle or meta.istable or meta.get("is_virtual"):
        return False
    return meta.module != "Befree Workflow Management"


# Optional status field on source forms. Added by the user through Edit DocType
# (wf_approval_status) or Customize Form (custom_wf_approval_status); the engine
# fills it when present so lists can show and filter on the approval status.
STATUS_FIELDS = ("wf_approval_status", "custom_wf_approval_status")
STATUS_FIELD_OPTIONS = "Draft\nPending\nApproved\nRejected"


def get_status_field(doctype):
    """Return the approval status fieldname on a doctype, or None if it has none."""
    meta = frappe.get_meta(doctype)
    return next((f for f in STATUS_FIELDS if meta.has_field(f)), None)


def set_document_status(doctype, name, status):
    """Write the approval status onto the source document without touching its other fields."""
    if not (doctype and name and status) or not supports_approval(doctype):
        return
    field = get_status_field(doctype)
    if field and frappe.db.exists(doctype, name):
        frappe.db.set_value(doctype, name, field, status, update_modified=False)


STATUS_FIELD_PLACES = ("status", "employee_name", "employee")


def ensure_status_field(doctype):
    """Add the Approval Status custom field to a form that has none, then fill it
    in for documents that were already sent for approval. Returns the fieldname."""
    if not doctype or not supports_approval(doctype):
        return None
    field = get_status_field(doctype)
    if field:
        return field

    from frappe.custom.doctype.custom_field.custom_field import create_custom_field

    meta = frappe.get_meta(doctype)
    field = "custom_wf_approval_status"
    create_custom_field(
        doctype,
        {
            "fieldname": field,
            "label": "Approval Status",
            "fieldtype": "Select",
            "options": STATUS_FIELD_OPTIONS,
            "default": "Draft",
            "insert_after": next((f for f in STATUS_FIELD_PLACES if meta.has_field(f)), None),
            "read_only": 1,
            "in_list_view": 1,
            "in_standard_filter": 1,
            "no_copy": 1,
            "allow_on_submit": 1,
            "print_hide": 1,
        },
        is_system_generated=False,
    )
    frappe.clear_cache(doctype=doctype)

    # Documents sent before the field existed: copy their latest request status
    latest = {}
    for r in frappe.get_all(
        "Workflow Request",
        filters={"reference_doctype": doctype},
        fields=["reference_name", "status"],
        order_by="creation asc",
    ):
        latest[r.reference_name] = r.status
    for name, status in latest.items():
        set_document_status(doctype, name, status)

    frappe.msgprint(
        f"Added the <b>Approval Status</b> field to {doctype}. Its list now shows Draft / Pending / Approved / Rejected.",
        alert=True,
        indicator="green",
    )
    return field


@frappe.whitelist()
def status_field_info(doctype):
    """For the Workflow Rule form: does the target doctype have the status field?"""
    if not doctype or not supports_approval(doctype):
        return None
    return {"field": get_status_field(doctype), "expected": STATUS_FIELDS[0], "options": STATUS_FIELD_OPTIONS}


def get_current_employee():
    """Return the active Employee linked to the logged-in user, or None."""
    return frappe.db.get_value(
        "Employee",
        {"user_id": frappe.session.user, "status": "Active"},
        "name",
    )


def get_requester_employee(doc):
    """Return the Employee who RAISED the document, never the approver."""
    if doc.get("employee"):
        return doc.get("employee")
    if not doc.get("owner"):
        return None
    return frappe.db.get_value(
        "Employee",
        {"user_id": doc.get("owner"), "status": "Active"},
        "name",
    )


# Rule filters: (rule child table, child field, Employee field). A blank filter means "any".
# Divisions are not matched yet.
RULE_FILTERS = (
    ("departments", "department", "department"),
    ("divisions", "division", "custom_division"),
    ("branches", "branch", "branch"),
    ("employees", "employee", "name"),
)

# A matching Employees filter outranks any number of other filters
FILTER_WEIGHT = {"employees": 100}


def get_employee_filter_values(employee):
    """The Employee values the rule filters are compared against."""
    if not employee:
        return {}
    return frappe.db.get_value(
        "Employee", employee, [f[2] for f in RULE_FILTERS], as_dict=True
    ) or {}


# Each field condition on a rule makes it more specific than a department, division
# or branch filter, but a rule that names the employee still wins
CONDITION_WEIGHT = 10


def get_rule_conditions(rule):
    """Return a rule's field conditions as Frappe filters: [[doctype, field, operator, value], ...]."""
    raw = rule.get("conditions")
    if not raw:
        return []
    conditions = frappe.parse_json(raw) if isinstance(raw, str) else raw
    return [c for c in (conditions or []) if c and len(c) >= 4]


def parse_condition_logic(logic, count):
    """Check a pattern such as "1 AND (2 OR 3)" and return a function
    that evaluates it for a list of condition results. Raises ValueError with a
    readable message when the pattern is not valid.

    Only condition numbers, AND, OR and brackets are allowed (no eval).
    """
    import re

    text = (logic or "").upper()
    if re.sub(r"\s+|\d+|AND|OR|\(|\)", "", text):
        raise ValueError("Use only condition numbers, AND, OR and brackets, e.g. 1 AND (2 OR 3).")
    tokens = re.findall(r"\d+|AND|OR|\(|\)", text)
    if not tokens:
        raise ValueError("The Condition Logic is empty.")

    pos = 0
    used = set()

    def peek():
        return tokens[pos] if pos < len(tokens) else None

    def take():
        nonlocal pos
        pos += 1
        return tokens[pos - 1]

    # Builds a tree: ("num", n) / ("and"|"or", left, right)
    def expr():
        node = term()
        while peek() == "OR":
            take()
            node = ("or", node, term())
        return node

    def term():
        node = factor()
        while peek() == "AND":
            take()
            node = ("and", node, factor())
        return node

    def factor():
        tok = peek()
        if tok is None:
            raise ValueError("The Condition Logic ends too early.")
        if tok == "(":
            take()
            node = expr()
            if peek() != ")":
                raise ValueError("A bracket in the Condition Logic is not closed.")
            take()
            return node
        if tok.isdigit():
            take()
            n = int(tok)
            if n < 1 or n > count:
                raise ValueError(f"Condition {n} does not exist (there are {count}).")
            used.add(n)
            return ("num", n)
        raise ValueError(f"'{tok}' is in the wrong place in the Condition Logic.")

    tree = expr()
    if peek() is not None:
        raise ValueError(f"'{peek()}' is in the wrong place in the Condition Logic.")
    unused = sorted(set(range(1, count + 1)) - used)
    if unused:
        raise ValueError(
            "Condition " + ", ".join(map(str, unused)) + " is not used in the Condition Logic. Use it or remove it."
        )

    def evaluate(results, node=tree):
        if node[0] == "num":
            return bool(results[node[1] - 1])
        left, right = evaluate(results, node[1]), evaluate(results, node[2])
        return (left and right) if node[0] == "and" else (left or right)

    return evaluate


@frappe.whitelist()
def check_condition_logic(logic, count):
    """For the Conditions dialog: return an error message for a pattern, or None if it is valid."""
    try:
        parse_condition_logic(logic, int(count))
    except ValueError as e:
        return str(e)
    return None


# A condition is [doctype, field, operator, value] on the form's own fields, or
# [doctype, field, operator, value, source] on a record linked to the form:
#   source = a Link field of the form  -> the record that field points to
#   source = REQUESTER_SOURCE          -> the Employee who raised the request
# Conditions saved before sources existed, ["Employee", ...] on another form,
# mean the employee who raised the request.
REQUESTER_DOCTYPE = "Employee"
REQUESTER_SOURCE = "__requester"


def condition_source(condition, doc_doctype):
    """Where a condition reads its value: None (the form itself), REQUESTER_SOURCE,
    or the name of a Link field of the form."""
    if len(condition) > 4 and condition[4]:
        return condition[4]
    if condition[0] == REQUESTER_DOCTYPE and doc_doctype != REQUESTER_DOCTYPE:
        return REQUESTER_SOURCE
    return None


def get_source_records(conditions, doc, employee=None):
    """Read, once per linked record, the fields the conditions need.
    Returns {source: frappe._dict of values (empty when the link is blank)}."""
    needed = {}
    for c in conditions:
        source = condition_source(c, doc.doctype)
        if source:
            needed.setdefault(source, (c[0], []))[1].append(c[1])

    records = {}
    for source, (doctype, fields) in needed.items():
        if source == REQUESTER_SOURCE:
            name = employee or get_requester_employee(doc)
        else:
            name = doc.get(source)
        values = {}
        if name:
            values = frappe.db.get_value(doctype, name, list(dict.fromkeys(fields)), as_dict=True) or {}
        records[source] = frappe._dict(values, doctype=doctype)
    return records


def condition_results(rule, doc, employee=None):
    """Evaluate each condition of the rule on its own: [True, False, ...].

    Form conditions are checked on the document; linked conditions on the record
    the Link field points to, or on the employee who raised the request. A blank
    link gives blank values, so only "is not set" style conditions match it."""
    from frappe.utils.data import evaluate_filters

    conditions = get_rule_conditions(rule)
    records = get_source_records(conditions, doc, employee)
    results = []
    for c in conditions:
        source = condition_source(c, doc.doctype)
        target = records[source] if source else doc
        results.append(evaluate_filters(target, [[target.doctype, c[1], c[2], c[3]]]))
    return results


def conditions_match(rule, doc, employee=None, results=None):
    """True if the document satisfies the rule's conditions: all of them, or the
    rule's Condition Logic (e.g. "1 AND (2 OR 3)") when one is set."""
    conditions = get_rule_conditions(rule)
    if not conditions:
        return True
    if results is None:
        results = condition_results(rule, doc, employee)
    logic = (rule.get("condition_logic") or "").strip()
    if not logic:
        return all(results)
    return parse_condition_logic(logic, len(conditions))(results)


def rule_match_score(rule, employee_values, doc=None):
    """Return how specifically a rule matches an employee, or None if it does not apply.

    Every filled-in filter (Departments, Divisions, Branches, Employees) must
    contain the employee's value; blank filters match everyone. When a document
    is given, the rule's field conditions must match it too. Without a document
    (the rule preview) conditions are not checked but still count for the score.
    """
    score = 0
    for table, child_field, employee_field in RULE_FILTERS:
        allowed = [row.get(child_field) for row in rule.get(table) if row.get(child_field)]
        if not allowed:
            continue
        if employee_values.get(employee_field) not in allowed:
            return None
        score += FILTER_WEIGHT.get(table, 1)

    conditions = get_rule_conditions(rule)
    if conditions:
        if doc is None:
            score += CONDITION_WEIGHT * len(conditions)
        else:
            results = condition_results(rule, doc, employee_values.get("name"))
            if not conditions_match(rule, doc, results=results):
                return None
            # With OR logic not every condition has to hold: count the ones that do
            score += CONDITION_WEIGHT * sum(results)
    return score


def find_matching_rule(doctype, requester, doc=None):
    """Return the enabled Workflow Rule that applies to this requester (and document), or None.

    When several rules apply, the most specific wins: naming the employee counts
    most, then each field condition, then each Department / Division / Branch
    filter. Ties go to the most recently modified rule. Without a document, rules
    with field conditions are left out, since they can't be checked.
    """
    rule_names = frappe.get_all(
        "Workflow Rule",
        filters={"form": doctype, "enabled": 1},
        pluck="name",
        order_by="modified desc",
    )
    if not rule_names:
        return None

    employee_values = get_employee_filter_values(requester)
    best_rule, best_score = None, -1

    for name in rule_names:
        rule = frappe.get_doc("Workflow Rule", name)
        if doc is None and get_rule_conditions(rule):
            continue
        score = rule_match_score(rule, employee_values, doc)
        # Strictly greater keeps the most recently modified rule on a tie
        if score is not None and score > best_score:
            best_rule, best_score = name, score

    return best_rule


def get_active_request(reference_doctype, reference_name):
    """Return the Workflow Request that locks a document (Pending, Approved or Rejected), or None."""
    return frappe.db.get_value(
        "Workflow Request",
        {
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
            "status": ["in", ACTIVE_STATUSES],
        },
        "name",
    )


def get_employee_table(parenttype, parent, parentfield):
    """Return the Employees in a 'Workflow Employee' multi-select field, in row order."""
    return frappe.get_all(
        "Workflow Employee",
        filters={"parenttype": parenttype, "parent": parent, "parentfield": parentfield},
        pluck="employee",
        order_by="idx asc",
    )


# Employee field the Reporting Manager chain follows. reports_to for now; custom_first_rm is the alternative.
REPORTING_MANAGER_FIELD = "reports_to"


def resolve_reporting_manager(requester_employee):
    """Return [the requester's reporting manager], or []."""
    if not requester_employee:
        return []
    manager = frappe.db.get_value("Employee", requester_employee, REPORTING_MANAGER_FIELD)
    return [manager] if manager else []


def resolve_reporting_chain(requester_employee, levels):
    """Return one approver group per level up the reporting chain: [[manager], [manager's manager], ...].

    Level 1 is always returned (empty if there is no manager, so the send is stopped).
    Higher levels are dropped when the chain ends, loops, or comes back to the requester.
    """
    groups = [resolve_reporting_manager(requester_employee)]
    seen = {requester_employee, *groups[0]}

    current = groups[0][0] if groups[0] else None
    for _level in range(2, (levels or 1) + 1):
        if not current:
            break
        manager = frappe.db.get_value("Employee", current, REPORTING_MANAGER_FIELD)
        if not manager or manager in seen:
            break
        groups.append([manager])
        seen.add(manager)
        current = manager

    return groups


def resolve_department_head(requester_employee):
    """Return the BU Heads of the REQUESTER's department. The approver's department is never used."""
    if not requester_employee:
        frappe.throw("Workflow: cannot resolve BU Head without a requester.")

    department = frappe.db.get_value("Employee", requester_employee, "department")
    if not department:
        return []

    return get_employee_table("Department", department, "custom_department_head")


def resolve_division_head(requester_employee):
    """Return the heads of the REQUESTER's division."""
    if not requester_employee:
        frappe.throw("Workflow: cannot resolve Division Head without a requester.")

    division = frappe.db.get_value("Employee", requester_employee, "custom_division")
    if not division:
        return []

    return get_employee_table("Division", division, "division_heads")


def get_team_for_role(workflow_role):
    return frappe.db.get_value("Workflow Team", {"workflow_role": workflow_role})


# Assign To option -> (team member field, Employee field)
TEAM_MATCH_FIELDS = {
    "Department": ("member_department", "department"),
    "Division": ("member_division", "custom_division"),
    "Location": ("member_branch", "branch"),
}


# Assign To value: any member of the team can approve
WHOLE_TEAM = "Whole Team"


# A team role can also be set on the Department itself (Assign To = Department):
# role -> Department field. Used when the team has nobody set for that department.
DEPARTMENT_ROLE_FIELDS = {"HRBP": "custom_hrbp"}


def department_role_people(requester_employee, workflow_role):
    """The people set for this role on the requester's Department (e.g. BU HRBPs)."""
    field = DEPARTMENT_ROLE_FIELDS.get(workflow_role)
    dept = field and requester_employee and frappe.db.get_value("Employee", requester_employee, "department")
    return get_employee_table("Department", dept, field) if dept else []


def resolve_team(requester_employee, workflow_role, assign_to="Location"):
    """Return the approvers from the Workflow Team that owns this role.

    Team Manager: the team's manager.
    Department / Division / Location: members set for the requester's
        department, division or branch. Any other of these a member has set
        must also match the requester.
    Department: when the team has nobody for the requester's department, the
    people set for the role on the Department itself (e.g. its BU HRBPs).
    If nobody is set anywhere, nobody is returned: the step then has no approver
    and sending is blocked with a message saying who to add.
    """
    team = get_team_for_role(workflow_role)
    if not team:
        return department_role_people(requester_employee, workflow_role) if assign_to == "Department" else []

    if assign_to == "Team Manager":
        manager = frappe.db.get_value("Workflow Team", team, "team_manager")
        return [manager] if manager else []

    if assign_to == WHOLE_TEAM:
        # Any member can approve
        return list(dict.fromkeys(frappe.get_all(
            "Workflow Team Member",
            filters={"parenttype": "Workflow Team", "parent": team, "parentfield": "members"},
            pluck="employee",
            order_by="idx asc",
        )))

    members = frappe.get_all(
        "Workflow Team Member",
        filters={"parenttype": "Workflow Team", "parent": team, "parentfield": "members"},
        fields=["employee"] + [f for f, _ in TEAM_MATCH_FIELDS.values()],
        order_by="idx asc",
    )

    emp = frappe._dict()
    if requester_employee:
        emp = frappe.db.get_value(
            "Employee", requester_employee, [e for _, e in TEAM_MATCH_FIELDS.values()], as_dict=True
        ) or frappe._dict()

    def fits(member):
        # every field the member has set must match the requester
        return all(
            not member.get(m_field) or member.get(m_field) == emp.get(e_field)
            for m_field, e_field in TEAM_MATCH_FIELDS.values()
        )

    key_field = TEAM_MATCH_FIELDS.get(assign_to, TEAM_MATCH_FIELDS["Location"])[0]
    matched = [m.employee for m in members if m.get(key_field) and fits(m)]
    if not matched and assign_to == "Department":
        return department_role_people(requester_employee, workflow_role)
    return matched


ASSIGN_TO_WORDS = {"Department": "department", "Division": "division", "Location": "branch"}


def missing_approver_message(row, requester):
    """Say, in plain words, why a rule step found nobody and what to set up."""
    who = _employee_name(requester) or "The employee"
    if row.approver_type == "User":
        return f"Approval step {row.idx} of the rule names no employee. Ask HR to fix the Workflow Rule."
    role = row.approver_role
    if role == "Reporting Manager":
        return f"{who} has no reporting manager on their Employee record. Ask HR to set it."
    if role == "BU Head":
        dept = requester and frappe.db.get_value("Employee", requester, "department")
        if not dept:
            return f"{who} has no department on their Employee record, so there is no BU Head. Ask HR to set it."
        return f"No BU Head is set for {dept}. Ask HR to add one under BU Heads on the Department."
    if role == "Division Head":
        division = requester and frappe.db.get_value("Employee", requester, "custom_division")
        if not division:
            return f"{who} has no division on their Employee record, so there is no Division Head. Ask HR to set it."
        return f"No Division Head is set for {division}. Ask HR to add one under Division Heads on the Division."
    team = get_team_for_role(role)
    if not team and not (row.assign_to == "Department" and role in DEPARTMENT_ROLE_FIELDS):
        return f"No Workflow Team uses the role {role}. Ask HR to set one up."
    if row.assign_to == "Team Manager":
        return f"Workflow Team {team} has no Team Manager. Ask HR to set one."
    if row.assign_to == WHOLE_TEAM:
        return f"Workflow Team {team} has no members. Ask HR to add them."
    assign_to = row.assign_to or "Location"
    what = ASSIGN_TO_WORDS.get(assign_to, "branch")
    value = requester and frappe.db.get_value("Employee", requester, TEAM_MATCH_FIELDS[assign_to][1])
    if not value:
        return f"{who} has no {what} on their Employee record, so no {role} can be picked. Ask HR to set it."
    if assign_to == "Department" and role in DEPARTMENT_ROLE_FIELDS:
        label = frappe.get_meta("Department").get_label(DEPARTMENT_ROLE_FIELDS[role])
        return (f"No {role} is set for {value}. Ask HR to add one under {label} on the Department, "
                f"or in Workflow Team {team} with Department = {value}.")
    return f"No {role} is set for {value}. Ask HR to add one in Workflow Team {team} with {assign_to} = {value}."


def team_match_info(requester_employee, workflow_role, assign_to):
    """Explain how a team step was resolved: (matched_value, used_fallback).

    matched_value is the requester's department / division / branch the step
    looked for; used_fallback is True when no member was set for it.
    """
    if assign_to not in TEAM_MATCH_FIELDS:
        return None, False
    team = get_team_for_role(workflow_role)
    m_field, e_field = TEAM_MATCH_FIELDS[assign_to]
    value = frappe.db.get_value("Employee", requester_employee, e_field) if requester_employee else None
    has_local = bool(value) and bool(team) and frappe.db.exists(
        "Workflow Team Member",
        {"parenttype": "Workflow Team", "parent": team, "parentfield": "members", m_field: value},
    )
    return value, not has_local


# Maps a Workflow Role name to the function that returns its Employees for a requester
ROLE_RESOLVERS = {
    "Reporting Manager": resolve_reporting_manager,
    "BU Head": resolve_department_head,
    "Division Head": resolve_division_head,
}


def get_my_pending_step(request_name, employee):
    """Return the Pending step row of a Workflow Request assigned to this employee, or None."""
    if not employee:
        return None
    return frappe.db.get_value(
        "Workflow Request Step",
        {
            "parent": request_name,
            "parenttype": "Workflow Request",
            "parentfield": "steps",
            "status": "Pending",
            "approver": employee,
        },
        ["name", "approver", "step_no", "assignable_team"],
        as_dict=True,
    )


def validate_approvers(approvers, requester, step_no):
    """Clean a step's approvers and stop the send if nobody is found.

    Removes blanks, duplicates and the requester. If the requester is one of
    several heads, the others can still approve. Returns [] when the step
    resolves only to the requester (that step is then skipped).
    """
    cleaned = []
    for approver in approvers:
        if approver and approver not in cleaned:
            cleaned.append(approver)

    if not cleaned:
        frappe.throw(
            f"Workflow: no approver found for step {step_no} of requester {requester}."
        )

    for approver in cleaned:
        if not frappe.db.exists("Employee", approver):
            frappe.throw(
                f"Workflow: step {step_no} approver '{approver}' is not a valid Employee. Fix the rule."
            )

    # A step that resolves only to the requester is skipped by the caller: [] means "self only"
    return [a for a in cleaned if a != requester]


SELF_SKIP_REMARK = "Skipped: the requester cannot approve their own request."


def activate_next_step(req):
    """Make the next waiting step Pending and return its step number (None if none is left).

    A step is skipped when one of its approvers has already approved an earlier
    step: any one approver is enough for a step, and that person has approved.
    Skipped steps are returned as messages for the timeline.
    """
    messages = []
    while True:
        waiting = sorted({s.step_no for s in req.steps if s.status == "Waiting"})
        if not waiting:
            return None, messages
        step_no = waiting[0]
        rows = [s for s in req.steps if s.step_no == step_no and s.status == "Waiting"]

        approved_at = {}
        for s in req.steps:
            if s.status == "Approved" and s.approver not in approved_at:
                approved_at[s.approver] = s.step_no
        repeat = next((r for r in rows if r.approver in approved_at), None)
        if not repeat:
            for r in rows:
                r.status = "Pending"
            return step_no, messages

        name = frappe.db.get_value("Employee", repeat.approver, "employee_name") or repeat.approver
        remark = f"Skipped: {name} already approved at step {approved_at[repeat.approver]}."
        for r in rows:
            r.status = "Skipped"
            r.remarks = remark
        messages.append(f"Step {step_no} skipped: {escape_html(name)} already approved at step {approved_at[repeat.approver]}.")


def build_workflow_request(doc, rule_name, requester):
    """Build the approval chain from the given rule and create the Workflow Request.

    Each approver gets their own row. Rows with the same step_no form one step:
    any one of them can act for the whole step.
    """
    rule = frappe.get_doc("Workflow Rule", rule_name)

    steps = []
    step_no = 0
    view_rows = []
    for row in rule.workflow_approval_step:
        groups = resolve_rule_row(row, requester)

        if row.access == "View only":
            # step_no = how many approval steps come before this row
            view_rows.append((row, groups, step_no))
            continue

        # The team's shared mailbox, when the step asks for it
        team_email = None
        if row.approver_type == "Role" and row.get("email_team"):
            team = get_team_for_role(row.approver_role)
            team_email = team and frappe.db.get_value("Workflow Team", team, "team_email")

        # A Team Manager step can be assigned on to a member of that team
        assignable_team = None
        if row.approver_type == "Role" and row.assign_to == "Team Manager":
            assignable_team = get_team_for_role(row.approver_role)

        for approvers in groups:
            step_no += 1
            if not any(approvers):
                frappe.throw(missing_approver_message(row, requester), title="Approver Not Set")
            others = validate_approvers(approvers, requester, step_no)
            if not others:
                # Nobody approves their own request: the step is recorded as skipped
                steps.append(
                    {
                        "step_no": step_no,
                        "approver": requester,
                        "status": "Skipped",
                        "remarks": SELF_SKIP_REMARK,
                    }
                )
                continue
            for approver in others:
                steps.append(
                    {
                        "step_no": step_no,
                        "approver": approver,
                        "status": "Waiting",
                        "assignable_team": assignable_team,
                        "notify": row.get("notify") or DEFAULT_NOTIFY,
                        "can_edit": row.get("can_edit") or 0,
                        "editable_fields": (row.get("editable_fields") or None) if row.get("can_edit") else None,
                        "team_email": team_email,
                    }
                )

    if not steps:
        frappe.throw("The Workflow Rule has no approval steps.")
    if not any(s["status"] == "Waiting" for s in steps):
        frappe.throw(
            "Every approval step of this rule resolves to you, and nobody can approve their own request. "
            "Ask HR to set up a rule with another approver."
        )

    approvers = {s["approver"] for s in steps if s["status"] == "Waiting"}
    viewers = build_viewers(view_rows, requester, approvers)

    req = frappe.get_doc(
        {
            "doctype": "Workflow Request",
            "reference_doctype": doc.doctype,
            "reference_name": doc.name,
            "workflow_rule": rule_name,
            "status": "Pending",
            "steps": steps,
            "viewers": viewers,
        }
    )
    activate_next_step(req)
    req.insert(ignore_permissions=True)

    share_with_viewers(req)
    share_with_pending_approvers(req)
    sync_edit_access(req)

    return req.name


def resolve_rule_row(row, requester):
    """Return the employee groups for one rule row; each group is one step."""
    if row.approver_type == "User":
        groups = [[row.approver_employee]]

    elif row.approver_type == "Role" and row.approver_role == "Reporting Manager":
        # One step per level: manager, then manager's manager, ...
        groups = resolve_reporting_chain(requester, row.levels)

    elif row.approver_type == "Role" and row.approver_role in ROLE_RESOLVERS:
        groups = [ROLE_RESOLVERS[row.approver_role](requester)]

    elif row.approver_type == "Role" and frappe.db.exists(
        "Workflow Team", {"workflow_role": row.approver_role}
    ):
        groups = [resolve_team(requester, row.approver_role, row.assign_to or "Location")]

    else:
        frappe.throw(
            f"Workflow: role '{row.approver_role}' has no resolver (rule row {row.idx})."
        )

    return groups


def rule_row_label(row):
    if row.approver_type == "User":
        return "User"
    return row.approver_role + (f" ({row.assign_to})" if row.assign_to else "")


VIEW_TIMINGS = ("When created", "When sent", "At this point", "When approved")


def build_viewers(view_rows, requester, approvers):
    """Flatten View only rows into viewer rows, each with when they get access.

    Skips the requester, anyone already approving and people listed twice.
    Finding nobody never blocks the send.
    """
    viewers = []
    seen = set()
    for row, groups, after_step in view_rows:
        visible_from = row.get("visible_from") or "When sent"
        for group in groups:
            for employee in group:
                if not employee or employee == requester or employee in approvers or employee in seen:
                    continue
                seen.add(employee)
                viewers.append(
                    {
                        "employee": employee,
                        "user": frappe.db.get_value("Employee", employee, "user_id"),
                        "source": rule_row_label(row),
                        "visible_from": visible_from,
                        "after_step": after_step if visible_from == "At this point" else 0,
                        "notify": row.get("notify") or DEFAULT_NOTIFY,
                    }
                )
    return viewers


def viewer_is_due(req, viewer):
    """Has the moment come for this viewer to see the document?"""
    if req.status == "Rejected":
        return False
    timing = viewer.visible_from or "When sent"
    if timing in ("When created", "When sent"):
        return True
    if req.status == "Approved":
        return True
    if timing == "At this point":
        pending = [s.step_no for s in req.steps if s.status == "Pending"]
        return bool(pending) and (viewer.after_step or 0) < min(pending)
    return False


def share_due_viewers(req):
    """Give read access to every viewer whose moment has come, and note it on the timeline."""
    newly = []
    due = []
    for viewer in req.viewers:
        if viewer.shared or not viewer_is_due(req, viewer):
            continue
        due.append((viewer.employee, viewer.get("notify") or DEFAULT_NOTIFY))
        added = share_read_only(req.reference_doctype, req.reference_name, viewer.user)
        # Marked even if they could already read it (e.g. shared when the document was created);
        # the timeline only names people who just got access
        viewer.db_set("shared", 1, update_modified=False)
        if added:
            newly.append(escape_html(viewer.employee_name or viewer.employee))
    if newly:
        add_timeline_comment(
            req.reference_doctype,
            req.reference_name,
            "<b>Can now see this request</b> (view only): " + ", ".join(newly),
        )
    if due:
        notify_request("Viewer got access", req, employees=dict(reversed(due)))


def share_read_only(reference_doctype, reference_name, user):
    """Share a document read-only with a user. Return True if a share was added.

    An existing share is left untouched (it may already allow more), and a user
    who can already read the document gets no share.
    """
    if not user:
        return False
    if frappe.db.exists(
        "DocShare",
        {"share_doctype": reference_doctype, "share_name": reference_name, "user": user},
    ):
        return False
    if frappe.has_permission(reference_doctype, "read", reference_name, user=user):
        return False

    frappe.share.add_docshare(
        reference_doctype,
        reference_name,
        user,
        read=1,
        write=0,
        share=0,
        flags={"ignore_share_permission": True},
        notify=0,
    )
    return True


def share_with_viewers(req):
    """Shares with the viewers whose moment has come (at Send: When created / When sent / step-based)."""
    share_due_viewers(req)


def share_with_pending_approvers(req):
    """Share the reference document read-only with the approvers of the Pending step.

    Called when a step becomes Pending, so approvers who cannot normally open the
    document (e.g. User Permissions limit them to their own records) can review it.
    """
    names = []
    for step in req.steps:
        if step.status != "Pending":
            continue
        user = frappe.db.get_value("Employee", step.approver, "user_id")
        if share_read_only(req.reference_doctype, req.reference_name, user):
            names.append(escape_html(step.approver_name or step.approver))

    if names:
        add_timeline_comment(
            req.reference_doctype,
            req.reference_name,
            "<b>Shared for approval</b> with " + ", ".join(names),
        )


def add_timeline_comment(reference_doctype, reference_name, content):
    """Post a timeline comment on the source document, attributed to the acting user."""
    frappe.get_doc(
        {
            "doctype": "Comment",
            "comment_type": "Comment",
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
            "comment_email": frappe.session.user,
            "content": content,
        }
    ).insert(ignore_permissions=True)


# ---------------------------------------------------------------------------
# Approver edits: a step with "Can edit before approving" lets its approver change
# the form while it is their turn. They get write access for that turn only, can
# change only the step's Editable fields (blank = any field), and every change is
# put on the form's timeline and told to the employee.
# ---------------------------------------------------------------------------


def parse_field_list(value):
    """Editable fields are stored as "field_a, field_b"."""
    return [f.strip() for f in (value or "").replace("\n", ",").split(",") if f.strip()]


def grant_edit(reference_doctype, reference_name, user):
    """Give a user write access to a document. Return True only if this app gave it,
    so it can be taken back later; access the user already had is left alone."""
    if not user:
        return False
    share = frappe.db.get_value(
        "DocShare",
        {"share_doctype": reference_doctype, "share_name": reference_name, "user": user},
        ["name", "write"],
        as_dict=True,
    )
    if share and share.write:
        return False
    if not share and frappe.has_permission(reference_doctype, "write", reference_name, user=user):
        return False
    if share:
        frappe.share.set_docshare_permission(
            reference_doctype, reference_name, user, "write", 1, flags={"ignore_share_permission": True}
        )
    else:
        frappe.share.add_docshare(
            reference_doctype, reference_name, user, read=1, write=1, share=0,
            flags={"ignore_share_permission": True}, notify=0,
        )
    return True


def revoke_edit(reference_doctype, reference_name, user):
    """Take back write access this app gave; read access stays."""
    if user and frappe.db.exists(
        "DocShare", {"share_doctype": reference_doctype, "share_name": reference_name, "user": user}
    ):
        frappe.share.set_docshare_permission(
            reference_doctype, reference_name, user, "write", 0, flags={"ignore_share_permission": True}
        )


def sync_edit_access(req):
    """Edit access follows the turn: approvers of the Pending step whose rule step
    allows editing get it, everyone else who got it from this app loses it."""
    def user_of(step):
        return step.approver and frappe.db.get_value("Employee", step.approver, "user_id")

    def wants(step):
        return req.status == "Pending" and step.status == "Pending" and step.get("can_edit")

    # Take access back first, so a person who moves on to a later editable step keeps it
    for step in req.steps:
        if step.get("edit_shared") and not wants(step):
            revoke_edit(req.reference_doctype, req.reference_name, user_of(step))
            step.db_set("edit_shared", 0, update_modified=False)
    for step in req.steps:
        if wants(step) and not step.get("edit_shared"):
            if grant_edit(req.reference_doctype, req.reference_name, user_of(step)):
                step.db_set("edit_shared", 1, update_modified=False)


def get_my_edit_step(request_name, employee):
    """The current user's Pending step on a request, if it allows editing."""
    if not employee:
        return None
    return frappe.db.get_value(
        "Workflow Request Step",
        {
            "parent": request_name,
            "parenttype": "Workflow Request",
            "parentfield": "steps",
            "status": "Pending",
            "approver": employee,
            "can_edit": 1,
        },
        ["name", "editable_fields"],
        as_dict=True,
    )


def _row_values(row):
    """A child row's own values, cast to their field types, for comparing."""
    out = {}
    for df in row.meta.fields:
        if df.fieldtype in frappe.model.no_value_fields:
            continue
        value = row.cast(row.get(df.fieldname), df)
        out[df.fieldname] = None if value in ("", None) else value
    return out


def changed_fields(doc):
    """The fields of doc changed by this save: [(docfield, old, new), ...]."""
    before = doc.get_doc_before_save()
    if not before:
        return []
    out = []
    for df in doc.meta.fields:
        if df.fieldtype in frappe.model.no_value_fields:
            continue
        if df.fieldtype in frappe.model.table_fields:
            old_rows = [_row_values(r) for r in before.get(df.fieldname) or []]
            new_rows = [_row_values(r) for r in doc.get(df.fieldname) or []]
            if old_rows != new_rows:
                out.append((df, f"{len(old_rows)} rows", f"{len(new_rows)} rows"))
        elif doc.has_value_changed(df.fieldname):
            out.append((df, before.get(df.fieldname), doc.get(df.fieldname)))
    return out


def _show_value(value, df, doc):
    if value in (None, ""):
        return "(empty)"
    try:
        from frappe.utils.formatters import format_value

        text = format_value(value, df, doc)
    except Exception:
        text = value
    return frappe.utils.strip_html(str(text))[:140]


def is_auto_filled(doc, df):
    """True if the form filled this field in by itself: a read-only field, or a
    "fetch from" field that now holds exactly what its linked record gives."""
    if df.read_only:
        return True
    if not df.fetch_from or "." not in df.fetch_from:
        return False
    link_field, source_field = df.fetch_from.split(".", 1)
    link_df = doc.meta.get_field(link_field)
    link_value = doc.get(link_field)
    if not link_df or not link_value or link_df.fieldtype != "Link":
        return False
    try:
        fetched = frappe.db.get_value(link_df.options, link_value, source_field)
    except Exception:
        return False
    return (fetched or None) == (doc.get(df.fieldname) or None)


def allow_approver_edit(doc, request):
    """True if the current user is the Pending approver of a step that allows editing,
    and this save changes only what that step allows. Logs the changes."""
    me = get_current_employee()
    step = get_my_edit_step(request, me)
    if not step:
        return False

    before = doc.get_doc_before_save()
    if before and before.docstatus != doc.docstatus:
        frappe.throw("You can edit this form while approving it, but not submit or cancel it.")

    # Only what the approver changed counts; fields the form fills in by itself don't
    changes = [c for c in changed_fields(doc) if not is_auto_filled(doc, c[0])]
    allowed = parse_field_list(step.editable_fields)
    if allowed:
        blocked = [df for df, _old, _new in changes if df.fieldname not in allowed]
        if blocked:
            meta = doc.meta
            frappe.throw(
                "Before approving you can change only: "
                + ", ".join(_(meta.get_label(f)) for f in allowed)
                + ". Undo your change to: "
                + ", ".join(_(df.label or df.fieldname) for df in blocked)
                + ".",
                title="Not Editable",
            )

    if changes:
        log_approver_edit(doc, request, me, changes)
    return True


def log_approver_edit(doc, request, employee, changes):
    """Tell the employee about an approver's changes. Frappe's own change log shows them
    on the timeline when the form tracks changes; otherwise a comment lists them."""
    name = _employee_name(employee)
    if doc.meta.track_changes:
        lines = None
    else:
        lines = [
            f"<li>{escape_html(_(df.label or df.fieldname))}: {escape_html(_show_value(old, df, doc))} "
            f"&rarr; {escape_html(_show_value(new, df, doc))}</li>"
            for df, old, new in changes
        ]
    if lines:
        add_timeline_comment(
            doc.doctype, doc.name, f"<b>Edited by {escape_html(name)}</b> before approving:<ul>{''.join(lines)}</ul>"
        )
    req = frappe.get_doc("Workflow Request", request)
    notify_request(
        "Edited by approver",
        req,
        approver=name,
        remarks=", ".join(_(df.label or df.fieldname) for df, _o, _n in changes),
    )


RULE_FORMS_CACHE_KEY = "befree_workflow_rule_forms"


def get_rule_forms():
    """Doctypes that have at least one enabled Workflow Rule (cached; cleared when a rule changes)."""
    return frappe.cache.get_value(
        RULE_FORMS_CACHE_KEY,
        lambda: sorted(set(frappe.get_all("Workflow Rule", filters={"enabled": 1}, pluck="form"))),
    )


def clear_rule_forms_cache():
    frappe.cache.delete_value(RULE_FORMS_CACHE_KEY)


def share_on_create(doc, method=None):
    """after_insert hook for every doctype: View only rows set to 'When created'
    get read access as soon as the document is first saved, before it is sent.
    Never blocks saving: any problem is only logged."""
    if (
        frappe.flags.in_install
        or frappe.flags.in_migrate
        or frappe.flags.in_patch
        or frappe.flags.in_import
        or doc.doctype not in get_rule_forms()
        or not supports_approval(doc.doctype)
    ):
        return
    try:
        requester = get_requester_employee(doc)
        rule_name = requester and find_matching_rule(doc.doctype, requester, doc)
        if not rule_name:
            return
        rule = frappe.get_doc("Workflow Rule", rule_name)
        shared = []
        given = []
        for row in rule.workflow_approval_step:
            if row.access != "View only" or row.visible_from != "When created":
                continue
            for group in resolve_rule_row(row, requester):
                for employee in group:
                    if not employee or employee == requester:
                        continue
                    given.append((employee, row.get("notify") or DEFAULT_NOTIFY))
                    user = frappe.db.get_value("Employee", employee, "user_id")
                    if share_read_only(doc.doctype, doc.name, user):
                        shared.append(escape_html(frappe.db.get_value("Employee", employee, "employee_name") or employee))
        if shared:
            add_timeline_comment(
                doc.doctype, doc.name, "<b>Can see this document</b> (view only, from creation): " + ", ".join(shared)
            )
        if given:
            notify(
                "Viewer got access",
                rule_name=rule_name,
                reference_doctype=doc.doctype,
                reference_name=doc.name,
                requester=requester,
                employees=dict(reversed(given)),
            )
    except Exception:
        frappe.clear_last_message()
        frappe.log_error(title=f"Workflow: sharing {doc.doctype} {doc.name} on creation failed")


# ---------------------------------------------------------------------------
# Notifications: each step's Notify column says how its approvers / viewers are told;
# the rule's tick box says whether the employee hears the result
# (bell = Frappe Notification Log of type "Alert", which never emails by itself;
# email = Frappe's email queue). A failed notification never blocks the action.
# ---------------------------------------------------------------------------


# Which Email Template field of the rule is used for an event (others use the automatic email)
TEMPLATE_FIELD = {
    "Approver's turn": "notify_template_turn",
    "Assigned to team member": "notify_template_turn",
    "Forwarded": "notify_template_turn",
    "Fully approved": "notify_template_approved",
    "Rejected": "notify_template_rejected",
}


DEFAULT_NOTIFY = "System + Email"
# Older values ("Bell ...") are still understood
SYSTEM_CHANNELS = ("System + Email", "System", "Bell + Email", "Bell")
EMAIL_CHANNELS = ("System + Email", "Email", "Bell + Email")
PER_STEP = "per step"


def notification_rows(rule):
    """What a rule sends. Approvers and viewers follow each step's Notify column;
    the employee is told about the result when the rule's tick box is on."""
    row = lambda event, send_to, channel=PER_STEP: frappe._dict(
        event=event, send_to=send_to, employee=None, team_role=None, channel=channel, message=None
    )
    rows = [
        row("Approver's turn", "Current approvers"),
        row("Assigned to team member", "Current approvers"),
        row("Forwarded", "Current approvers"),
        row("Viewer got access", "Viewers"),
    ]
    # The employee always hears when an approver changes their form (in the system only, since it can happen on every save)
    rows.append(row("Edited by approver", "Requester", "System"))
    if rule.get("notify_enabled"):
        rows += [row("Fully approved", "Requester", DEFAULT_NOTIFY), row("Rejected", "Requester", DEFAULT_NOTIFY)]
    return rows


def step_channel(row, employee, req=None, employees=None):
    """How one person is told: their step's Notify setting, or the row's own channel."""
    if row.channel != PER_STEP:
        return row.channel
    if isinstance(employees, dict) and employee in employees:
        return employees[employee] or DEFAULT_NOTIFY
    if req and row.send_to == "Current approvers":
        for s in req.steps:
            if s.status == "Pending" and s.approver == employee:
                return s.get("notify") or DEFAULT_NOTIFY
    if req and row.send_to == "Viewers":
        for v in req.viewers:
            if v.employee == employee:
                return v.get("notify") or DEFAULT_NOTIFY
    return DEFAULT_NOTIFY


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _employee_name(employee):
    return (employee and frappe.db.get_value("Employee", employee, "employee_name")) or employee or ""


def _join_names(names, word="or"):
    names = [n for n in names if n]
    return f"{', '.join(names[:-1])} {word} {names[-1]}" if len(names) > 1 else (names[0] if names else "")


def request_requester(req):
    """The employee who raised the request's document."""
    if not getattr(req, "_requester", None):
        req._requester = get_requester_employee(frappe.get_doc(req.reference_doctype, req.reference_name))
    return req._requester


def pending_approvers(req):
    return list(dict.fromkeys(s.approver for s in req.steps if s.status == "Pending")) if req else []


def notification_recipients(row, requester, req=None, employees=None):
    """The employees a Notifications row points to."""
    send_to = row.send_to
    if send_to == "Requester":
        return [requester]
    if send_to == "Current approvers":
        return pending_approvers(req)
    if send_to == "Approvers so far":
        return list(dict.fromkeys(s.approver for s in req.steps if s.status == "Approved")) if req else []
    if send_to == "Viewers":
        if employees is not None:
            return list(employees)
        return [v.employee for v in req.viewers if v.shared] if req else []
    if send_to == "Requester's manager":
        return resolve_reporting_manager(requester)
    if send_to == "BU Head":
        return resolve_department_head(requester)
    if send_to == "Workflow Team" and row.team_role:
        if row.team_role in ROLE_RESOLVERS:
            return ROLE_RESOLVERS[row.team_role](requester)
        return resolve_team(requester, row.team_role, "Location")
    if send_to == "Specific employee" and row.employee:
        return [row.employee]
    return []


def default_notification_message(event, ctx, to_requester, to_approver):
    """The automatic message, in plain words, for one recipient."""
    whose = "your" if to_requester else "{requester}'s"
    Whose = "Your" if to_requester else "{requester}'s"
    if event == "Sent for approval":
        text = "Your {form} {document} was sent for approval." if to_requester else "{requester} sent {form} {document} for approval."
    elif event == "Approver's turn":
        if to_approver:
            text = "{requester}'s {form} {document} is waiting for your approval."
        else:
            text = Whose + " {form} {document} is now waiting for {next}."
    elif event == "Step approved":
        text = "{approver} approved " + whose + " {form} {document}." + (" Next: {next}." if ctx.get("next") else "")
    elif event == "Fully approved":
        text = Whose + " {form} {document} is fully approved."
    elif event == "Rejected":
        text = Whose + " {form} {document} was rejected by {approver}" + (": {remarks}" if ctx.get("remarks") else ".")
    elif event == "Edited by approver":
        text = "{approver} changed " + whose + " {form} {document} before approving: {remarks}."
    elif event == "Viewer got access":
        text = "You can now see {requester}'s {form} {document} (view only)."
    elif event == "Assigned to team member":
        text = (
            "{approver} assigned {requester}'s {form} {document} to you for approval."
            if to_approver
            else "{approver} assigned " + whose + " {form} {document} to {next}."
        )
    elif event == "Forwarded":
        text = (
            "{approver} forwarded {requester}'s {form} {document} to you for approval."
            if to_approver
            else "{approver} forwarded " + whose + " {form} {document} to {next}."
        )
    else:
        text = "{requester}'s {form} {document} was updated."
    return text.format_map(_SafeDict(ctx))


def notify(event, *, rule_name, reference_doctype, reference_name, requester, req=None,
           approver=None, remarks=None, employees=None):
    """Send the notifications a rule has for one event."""
    try:
        if not rule_name:
            return
        rule = frappe.get_doc("Workflow Rule", rule_name)
        rows = [r for r in notification_rows(rule) if r.event == event]
        # Team mailboxes are emailed on the approver's turn even with no notification row for it
        mailboxes = [] if event != "Approver's turn" or not req else list(dict.fromkeys(
            s.get("team_email") for s in req.steps if s.status == "Pending" and s.get("team_email")
        ))
        if not rows and not mailboxes:
            return
        template = rule.get(TEMPLATE_FIELD.get(event, "")) if TEMPLATE_FIELD.get(event) else None

        current = pending_approvers(req)
        ctx = {
            "requester": _employee_name(requester),
            "form": _(reference_doctype),
            "document": reference_name,
            "approver": approver or "",
            "next": _join_names([_employee_name(e) for e in current]),
            "remarks": remarks or "",
        }
        actor = frappe.session.user

        # One message per person and channel, even if several rows point to them
        outbox = {}
        for row in rows:
            for employee in notification_recipients(row, requester, req, employees):
                user = employee and frappe.db.get_value("Employee", employee, "user_id")
                if not user or user == actor:
                    continue
                if row.message:
                    text = row.message.format_map(_SafeDict(ctx))
                else:
                    text = default_notification_message(event, ctx, employee == requester, employee in current)
                channel = step_channel(row, employee, req, employees)
                if channel not in SYSTEM_CHANNELS + EMAIL_CHANNELS:
                    continue
                entry = outbox.setdefault(user, {"text": text, "bell": False, "email": False, "employee": employee})
                entry["bell"] |= channel in SYSTEM_CHANNELS
                entry["email"] |= channel in EMAIL_CHANNELS

        # System notifications show as coming from the person who raised the request;
        # the requester's own bells (approved / rejected) come from the approver who acted
        sender = (requester and frappe.db.get_value("Employee", requester, "user_id")) or actor
        sent_to = set()
        for user, entry in outbox.items():
            if entry["bell"]:
                send_bell(user, entry["text"], reference_doctype, reference_name, actor if user == sender else sender)
            if entry["email"]:
                send_email(user, entry["text"], reference_doctype, reference_name,
                           template=template, ctx=dict(ctx, recipient=_employee_name(entry["employee"])))
                sent_to.add((frappe.db.get_value("User", user, "email") or "").lower())

        # Team mailboxes of the steps whose turn it is (rule step "Also email the team mailbox")
        if mailboxes:
            text = default_notification_message(event, ctx, False, True)
            for mailbox in mailboxes:
                if mailbox.lower() in sent_to:
                    continue
                send_email(None, text, reference_doctype, reference_name, template=template,
                           ctx=dict(ctx, recipient=mailbox), email=mailbox)
                sent_to.add(mailbox.lower())
    except Exception:
        frappe.clear_last_message()
        frappe.log_error(title=f"Workflow: '{event}' notification for {reference_doctype} {reference_name} failed")


def send_bell(user, text, reference_doctype, reference_name, from_user=None):
    frappe.get_doc(
        {
            "doctype": "Notification Log",
            "for_user": user,
            "from_user": from_user if from_user and frappe.db.exists("User", from_user) else None,
            "type": "Alert",
            "document_type": reference_doctype,
            "document_name": reference_name,
            # apostrophes are safe in text; escaping them shows "&apos;" in the title
            "subject": escape_html(text).replace("&apos;", "'").replace("&#39;", "'"),
        }
    ).insert(ignore_permissions=True)


def send_email(user, text, reference_doctype, reference_name, template=None, ctx=None, email=None):
    """Email one person (or a given address such as a team mailbox): from the rule's
    Email Template when one is set, else the automatic email."""
    from frappe.utils import get_url_to_form

    email = email or frappe.db.get_value("User", user, "email")
    if not email:
        return
    link = get_url_to_form(reference_doctype, reference_name)
    subject = text if len(text) <= 140 else text[:137] + "..."
    message = f"""<p>{escape_html(text)}</p>
        <p><a href="{link}" style="display:inline-block;padding:8px 16px;background:#1e1060;color:#fff;
        border-radius:6px;text-decoration:none">Open {escape_html(_(reference_doctype))} {escape_html(reference_name)}</a></p>"""

    if template:
        try:
            tpl = frappe.get_doc("Email Template", template)
            jctx = dict(ctx or {}, link=link, doc=frappe.get_doc(reference_doctype, reference_name).as_dict())
            subject = tpl.get_formatted_subject(jctx) or subject
            message = tpl.get_formatted_response(jctx) or message
        except Exception:
            # A broken template falls back to the automatic email
            frappe.clear_last_message()
            frappe.log_error(title=f"Workflow: Email Template '{template}' could not be used")

    frappe.sendmail(
        recipients=[email],
        subject=subject,
        message=message,
        reference_doctype=reference_doctype,
        reference_name=reference_name,
        now=False,
    )


def notify_request(event, req, **kwargs):
    notify(
        event,
        rule_name=req.workflow_rule,
        reference_doctype=req.reference_doctype,
        reference_name=req.reference_name,
        requester=request_requester(req),
        req=req,
        **kwargs,
    )


def lock_while_in_workflow(doc, method=None):
    """Validate hook for every doctype: block saves while the document is in approval."""
    if doc.is_new():
        return

    if not supports_approval(doc.doctype):
        return

    if (
        frappe.flags.in_install
        or frappe.flags.in_migrate
        or frappe.flags.in_patch
        or frappe.flags.in_import
    ):
        return

    request = get_active_request(doc.doctype, doc.name)
    if request:
        status = frappe.db.get_value("Workflow Request", request, "status")
        # The approver whose turn it is may edit, if their rule step allows it
        if status == "Pending" and allow_approver_edit(doc, request):
            return
        frappe.throw(LOCK_MESSAGES.get(status, LOCK_MESSAGES["Pending"]))


@frappe.whitelist()
def send_for_approval(reference_doctype, reference_name):
    """Start the approval chain. Only the requester can send, and only when nothing is in approval."""
    if not supports_approval(reference_doctype):
        frappe.throw("This document type does not support approval.")

    if not frappe.has_permission(reference_doctype, "write", reference_name):
        frappe.throw("You do not have permission to send this for approval.")

    if get_active_request(reference_doctype, reference_name):
        frappe.throw("This document has already been sent for approval. Raise a new request instead.")

    doc = frappe.get_doc(reference_doctype, reference_name)

    me = get_current_employee()
    requester = get_requester_employee(doc)
    if not me or me != requester:
        frappe.throw(
            "Only the person who raised this document can send it for approval."
        )

    rule_name = find_matching_rule(reference_doctype, requester, doc)
    if not rule_name:
        frappe.throw(
            f"No enabled Workflow Rule applies to this request for {reference_doctype}. "
            "Check the rule's Departments and Conditions."
        )

    req_name = build_workflow_request(doc, rule_name, requester)

    sender_name = frappe.db.get_value("Employee", me, "employee_name") or me
    add_timeline_comment(
        reference_doctype,
        reference_name,
        f"<b>Sent for approval</b> by {escape_html(sender_name)}",
    )

    req = frappe.get_doc("Workflow Request", req_name)
    notify_request("Sent for approval", req)
    notify_request("Approver's turn", req)

    return req_name


@frappe.whitelist()
def get_pending_action(reference_doctype, reference_name):
    """What the current user can do on the form: approve / reject / assign / forward.

    Approvers act on their own pending step. HR (FORWARD_ADMIN_ROLES) can forward
    any pending step even when they are not an approver."""
    if not supports_approval(reference_doctype):
        return None

    if not frappe.has_permission(reference_doctype, "read", reference_name):
        return None

    req = frappe.db.get_value(
        "Workflow Request",
        {
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
            "status": "Pending",
        },
        "name",
    )
    if not req:
        return None

    me = get_current_employee()
    step = get_my_pending_step(req, me)
    is_admin = is_forward_admin()
    if not step and not is_admin:
        return None

    out = {"request": req, "step": step.name if step else None, "can_assign": False, "members": [],
           "can_forward": False, "forward_from": []}
    if step and step.assignable_team:
        requester = get_requester_employee(frappe.get_doc(reference_doctype, reference_name))
        members = [m for m in get_team_members(step.assignable_team) if m not in (me, requester)]
        out["can_assign"] = bool(members)
        out["members"] = [
            {"value": m, "label": frappe.db.get_value("Employee", m, "employee_name") or m}
            for m in members
        ]

    doc = frappe.get_doc("Workflow Request", req)
    if is_admin:
        # HR can replace any pending approver
        out["forward_from"] = [
            {"value": s.approver, "label": f"{_employee_name(s.approver)} (step {s.step_no})"}
            for s in doc.steps
            if s.status == "Pending"
        ]
        out["can_forward"] = bool(out["forward_from"])
    elif step:
        out["can_forward"] = not forward_blocked_reason(doc, me)
        if out["can_forward"]:
            mode = forward_mode(doc)
            out["forward_allowed"] = forward_targets(doc, me)
            out["forward_hint"] = (
                f"Only {forward_rule_text(mode, frappe.db.get_value('Employee', me, 'department'))}. "
                "They get this step and are notified. A step can be forwarded only once."
            )
            if mode != FORWARD_SAME_DEPARTMENT:
                levels = ["Your manager", "Your manager's manager"]
                chain = manager_chain(me)
                out["forward_hint"] += " Above you: " + ", ".join(
                    f"{_employee_name(e)} ({levels[i] if i < len(levels) else f'level {i + 1}'})"
                    for i, e in enumerate(chain)
                ) + "." if chain else ""
    if out["can_forward"]:
        # never offer the requester or the current approvers in the picker
        out["forward_exclude"] = [request_requester(doc)] + [s.approver for s in doc.steps if s.status == "Pending"]
    out["forward_note"] = None if out["can_forward"] or not step else forward_blocked_reason(doc, me)
    return out


def get_team_members(team):
    """Employees listed in a Workflow Team, in table order, without duplicates."""
    rows = frappe.get_all(
        "Workflow Team Member",
        filters={"parenttype": "Workflow Team", "parent": team, "parentfield": "members"},
        pluck="employee",
        order_by="idx asc",
    )
    return list(dict.fromkeys(rows))


@frappe.whitelist()
def assign_step(request, employee, remarks=None):
    """A Team Manager hands their pending step to a member of the same team.

    The manager's row becomes Assigned; a new Pending row for the member is added
    to the same step. The member's approval completes the step. The member cannot
    assign it on.
    """
    remarks = (remarks or "").strip()
    req = frappe.get_doc("Workflow Request", request)

    if not frappe.has_permission(req.reference_doctype, "read", req.reference_name):
        frappe.throw("You do not have access to this document.")
    if req.status != "Pending":
        frappe.throw("This request is no longer pending.")

    me = get_current_employee()
    step = next((s for s in req.steps if s.status == "Pending" and me and s.approver == me), None)
    if not step:
        frappe.throw("You are not an approver for the current step.")
    if not step.assignable_team:
        frappe.throw("This step cannot be assigned.")

    if employee not in get_team_members(step.assignable_team):
        frappe.throw(f"You can only assign to a member of the team '{step.assignable_team}'.")
    if employee == me:
        frappe.throw("Pick another member of the team.")
    requester = get_requester_employee(frappe.get_doc(req.reference_doctype, req.reference_name))
    if employee == requester:
        frappe.throw("The request cannot be assigned to the person who raised it.")

    step.status = "Assigned"
    step.action_date = now_datetime()
    step.remarks = remarks
    for other in req.steps:
        if other is not step and other.step_no == step.step_no and other.status == "Pending":
            other.status = "Skipped"

    new_row = req.append(
        "steps",
        {"step_no": step.step_no, "approver": employee, "status": "Pending", "assigned_by": me, "notify": step.get("notify"),
         "can_edit": step.get("can_edit") or 0, "editable_fields": step.get("editable_fields")},
    )
    # Keep the assigned row directly under the manager's row
    req.steps.remove(new_row)
    req.steps.insert(req.steps.index(step) + 1, new_row)
    for i, row in enumerate(req.steps, start=1):
        row.idx = i

    req.save(ignore_permissions=True)

    me_name = frappe.db.get_value("Employee", me, "employee_name") or me
    to_name = frappe.db.get_value("Employee", employee, "employee_name") or employee
    content = f"<b>Assigned</b> by {escape_html(me_name)} to {escape_html(to_name)}"
    if remarks:
        content += f"<br>Note: {escape_html(remarks)}"
    add_timeline_comment(req.reference_doctype, req.reference_name, content)

    share_with_pending_approvers(req)
    sync_edit_access(req)
    notify_request("Assigned to team member", req, approver=me_name)
    return to_name


@frappe.whitelist()
def get_request_status(reference_doctype, reference_name):
    """Return the latest request, its steps, and what the current user can do on the form."""
    if not supports_approval(reference_doctype):
        return None

    if not frappe.has_permission(reference_doctype, "read", reference_name):
        return None

    latest = frappe.db.get_value(
        "Workflow Request",
        {"reference_doctype": reference_doctype, "reference_name": reference_name},
        ["name", "status"],
        as_dict=True,
        order_by="creation desc",
    )

    steps = []
    if latest:
        steps = frappe.get_all(
            "Workflow Request Step",
            filters={
                "parent": latest.name,
                "parenttype": "Workflow Request",
                "parentfield": "steps",
            },
            fields=["idx", "step_no", "approver", "status", "action_date", "remarks", "assigned_by", "forwarded_by"],
            order_by="idx asc",
        )
        for s in steps:
            s["approver_name"] = (
                frappe.db.get_value("Employee", s.approver, "employee_name")
                or s.approver
            )
            if s.assigned_by:
                s["assigned_by_name"] = (
                    frappe.db.get_value("Employee", s.assigned_by, "employee_name")
                    or s.assigned_by
                )
            if s.forwarded_by:
                s["forwarded_by_name"] = (
                    frappe.db.get_value("Employee", s.forwarded_by, "employee_name")
                    or s.forwarded_by
                )

    locked = bool(get_active_request(reference_doctype, reference_name))

    can_send = False
    can_raise_new = False
    if not locked:
        doc = frappe.get_doc(reference_doctype, reference_name)
        me = get_current_employee()
        requester = get_requester_employee(doc)
        if me and me == requester:
            can_send = bool(find_matching_rule(reference_doctype, requester, doc))
    elif latest and latest.status == "Rejected":
        doc = frappe.get_doc(reference_doctype, reference_name)
        me = get_current_employee()
        can_raise_new = bool(me) and me == get_requester_employee(doc) and bool(
            frappe.has_permission(reference_doctype, "create")
        )

    # The approver whose turn it is may edit, if their step allows it
    edit = None
    if locked and latest and latest.status == "Pending":
        step = get_my_edit_step(latest.name, get_current_employee())
        if step:
            edit = {"fields": parse_field_list(step.editable_fields)}

    return {
        "name": latest.name if latest else None,
        "status": latest.status if latest else None,
        "edit": edit,
        "steps": steps,
        "rejected": next((s for s in steps if s.status == "Rejected"), None),
        "locked": locked,
        "can_raise_new": can_raise_new,
        "can_send": can_send,
    }



FORWARD_ADMIN_ROLES = ("System Manager", "HR Manager")


def is_forward_admin(user=None):
    return bool(set(frappe.get_roles(user or frappe.session.user)) & set(FORWARD_ADMIN_ROLES))


FORWARD_SAME_DEPARTMENT = "Same department"
FORWARD_HIGHER_LEVEL = "Higher level"
MAX_CHAIN_LEVELS = 15


def forward_mode(req):
    return frappe.db.get_value("Workflow Rule", req.workflow_rule, "forward_to") or FORWARD_SAME_DEPARTMENT


def manager_chain(employee):
    """The employee's manager, their manager and so on (active people with a login only)."""
    chain, seen = [], {employee}
    current = employee
    for _ in range(MAX_CHAIN_LEVELS):
        current = frappe.db.get_value("Employee", current, "reports_to")
        if not current or current in seen:
            break
        seen.add(current)
        if frappe.db.get_value("Employee", {"name": current, "status": "Active", "user_id": ["is", "set"]}):
            chain.append(current)
    return chain


def forward_targets(req, approver):
    """Who this approver may forward to under the rule's Forward To, in the order to show them."""
    mode = forward_mode(req)
    targets = []
    if mode != FORWARD_SAME_DEPARTMENT:
        targets += manager_chain(approver)
    if mode != FORWARD_HIGHER_LEVEL:
        dept = frappe.db.get_value("Employee", approver, "department")
        if dept:
            targets += frappe.get_all(
                "Employee",
                filters={"department": dept, "status": "Active", "user_id": ["is", "set"]},
                pluck="name",
                order_by="employee_name asc",
            )
    skip = {request_requester(req), approver} | {s.approver for s in req.steps if s.status == "Pending"}
    return [e for e in dict.fromkeys(targets) if e not in skip]


def forward_rule_text(mode, department=None):
    if mode == FORWARD_HIGHER_LEVEL:
        return "someone above you in your reporting line"
    if mode == FORWARD_SAME_DEPARTMENT:
        return f"someone in your department ({department})" if department else "someone in your department"
    return "someone in your department or above you in your reporting line"


def forward_blocked_reason(req, me):
    """Why this approver cannot forward their step, or None. Rules:
    only once per step, and not when the step is shared by several approvers."""
    step = next((s for s in req.steps if s.status == "Pending" and s.approver == me), None)
    if not step:
        return "You are not an approver for the current step."
    if not frappe.db.get_value("Workflow Rule", req.workflow_rule, "allow_forwarding"):
        return "Forwarding is switched off for this rule."
    if not forward_targets(req, me):
        mode = forward_mode(req)
        if mode == FORWARD_HIGHER_LEVEL:
            return "There is nobody above you in your reporting line to forward to (Reports To is empty, or they have no login)."
        if mode == FORWARD_SAME_DEPARTMENT and not frappe.db.get_value("Employee", me, "department"):
            return "You have no department set, so there is nobody to forward to."
        return "There is nobody you can forward this step to."
    same_step = [s for s in req.steps if s.step_no == step.step_no]
    if any(s.forwarded_by for s in same_step):
        return "This step has already been forwarded once."
    if sum(1 for s in same_step if s.status == "Pending") > 1:
        return "This step is shared by several approvers, so it cannot be forwarded."
    return None


@frappe.whitelist()
def forward_step(request, employee, remarks=None, from_employee=None):
    """Hand a pending step to another person.

    The approver forwards their own step (once per step, single-approver steps only).
    HR (System Manager / HR Manager) can forward any pending approver's step, e.g. when
    the rule changed or the approver left. The old row becomes Forwarded and a new
    Pending row is added to the same step for the new person.
    """
    remarks = (remarks or "").strip()
    req = frappe.get_doc("Workflow Request", request)
    if not frappe.has_permission(req.reference_doctype, "read", req.reference_name):
        frappe.throw("You do not have access to this document.")
    if req.status != "Pending":
        frappe.throw("This request is no longer pending.")

    me = get_current_employee()
    admin = is_forward_admin()
    my_step = next((s for s in req.steps if s.status == "Pending" and me and s.approver == me), None)

    if my_step and (not from_employee or from_employee == me):
        reason = None if admin else forward_blocked_reason(req, me)
        if reason:
            frappe.throw(reason)
        step = my_step
    elif admin and from_employee:
        step = next((s for s in req.steps if s.status == "Pending" and s.approver == from_employee), None)
        if not step:
            frappe.throw("That person has no pending step on this request.")
    else:
        frappe.throw("Only the current approver or HR can forward this step.")

    if not employee or not frappe.db.exists("Employee", {"name": employee, "status": "Active"}):
        frappe.throw("Pick an active employee.")
    if not frappe.db.get_value("Employee", employee, "user_id"):
        frappe.throw(f"{_employee_name(employee)} has no login yet, so cannot approve.")
    if employee == step.approver:
        frappe.throw("Pick someone else.")
    if not (admin and step is not my_step):
        # Approvers forward only to the people the rule's Forward To allows
        if employee not in forward_targets(req, step.approver):
            dept = frappe.db.get_value("Employee", step.approver, "department")
            frappe.throw(f"You can only forward to {forward_rule_text(forward_mode(req), dept)}.")
    requester = request_requester(req)
    if employee == requester:
        frappe.throw("The request cannot be forwarded to the person who raised it.")
    if any(s.step_no == step.step_no and s.status == "Pending" and s.approver == employee for s in req.steps):
        frappe.throw(f"{_employee_name(employee)} is already an approver for this step.")

    old_name = _employee_name(step.approver)
    step.status = "Forwarded"
    step.action_date = now_datetime()
    step.remarks = remarks

    new_row = req.append(
        "steps",
        {
            "step_no": step.step_no,
            "approver": employee,
            "status": "Pending",
            "forwarded_by": me or step.approver,
            "assignable_team": step.assignable_team,
            "notify": step.get("notify"),
            "can_edit": step.get("can_edit") or 0,
            "editable_fields": step.get("editable_fields"),
        },
    )
    req.steps.remove(new_row)
    req.steps.insert(req.steps.index(step) + 1, new_row)
    for i, row in enumerate(req.steps, start=1):
        row.idx = i
    req.save(ignore_permissions=True)

    by_name = _employee_name(me) if me else frappe.session.user
    to_name = _employee_name(employee)
    who = f"{escape_html(by_name)}" + ("" if me == step.approver else f" (for {escape_html(old_name)})")
    content = f"<b>Forwarded</b> by {who} to {escape_html(to_name)}"
    if remarks:
        content += f"<br>Note: {escape_html(remarks)}"
    add_timeline_comment(req.reference_doctype, req.reference_name, content)

    share_with_pending_approvers(req)
    sync_edit_access(req)
    notify_request("Forwarded", req, approver=by_name)
    return to_name


@frappe.whitelist()
def act_on_step(request, action, remarks=None):
    if action not in ("Approve", "Reject"):
        frappe.throw("Invalid action.")

    remarks = (remarks or "").strip()
    if action == "Reject" and not remarks:
        frappe.throw("Please give a reason for rejecting.")

    req = frappe.get_doc("Workflow Request", request)

    if not frappe.has_permission(req.reference_doctype, "read", req.reference_name):
        frappe.throw("You do not have access to this document.")

    if req.status != "Pending":
        frappe.throw("This request is no longer pending.")

    employee = get_current_employee()
    step = next(
        (s for s in req.steps if s.status == "Pending" and employee and s.approver == employee),
        None,
    )
    if not step:
        frappe.throw("You are not an approver for the current step.")

    employee_name = (
        frappe.db.get_value("Employee", employee, "employee_name") or employee
    )

    step.action_date = now_datetime()
    step.remarks = remarks

    # One approver acts for the whole step: the others in the same step are skipped
    for other in req.steps:
        if other is not step and other.step_no == step.step_no and other.status == "Pending":
            other.status = "Skipped"

    if action == "Reject":
        step.status = "Rejected"
        req.status = "Rejected"
        content = f"<b>Rejected</b> by {escape_html(employee_name)}"
    else:
        step.status = "Approved"
        content = f"<b>Approved</b> by {escape_html(employee_name)}"
        next_no, skipped = activate_next_step(req)
        for message in skipped:
            content += f"<br>{message}"
        if next_no is None:
            req.status = "Approved"
            content += "<br><b>Request fully approved.</b>"

    if remarks:
        content += f"<br>Remarks: {escape_html(remarks)}"

    req.save(ignore_permissions=True)

    add_timeline_comment(req.reference_doctype, req.reference_name, content)

    if req.status == "Pending":
        share_with_pending_approvers(req)
    sync_edit_access(req)
    share_due_viewers(req)

    if action == "Reject":
        notify_request("Rejected", req, approver=employee_name, remarks=remarks)
    elif req.status == "Approved":
        notify_request("Fully approved", req, approver=employee_name)
    else:
        notify_request("Step approved", req, approver=employee_name)
        notify_request("Approver's turn", req)

    return req.status
