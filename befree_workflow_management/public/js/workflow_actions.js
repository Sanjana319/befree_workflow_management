frappe.provide("befree.workflow");

befree.workflow.METHOD_PATH = "befree_workflow_management.py.workflow_request_action";
befree.workflow.GROUP = __("Approval");
befree.workflow.CONFIG_GROUP = __("Configure");
befree.workflow.SEND_LABEL = __("Send for Approval");
befree.workflow.RAISE_LABEL = __("Raise New Request");

// Opens a new Workflow Rule with "Form" already set to the current DocType
befree.workflow.create_rule = function (frm) {
    frappe.new_doc("Workflow Rule", { form: frm.doctype });
};

befree.workflow.add_create_rule_button = function (frm) {
    if (frm.doctype === "Workflow Rule" || frm.doctype === "Workflow Request") return;

    frm.remove_custom_button(__("Create Workflow Rule"), befree.workflow.CONFIG_GROUP);
    if (!frappe.model.can_create("Workflow Rule")) return;

    frm.add_custom_button(
        __("Create Workflow Rule"),
        () => befree.workflow.create_rule(frm),
        befree.workflow.CONFIG_GROUP
    );
};

// Sends the document for approval, after confirming it's saved
befree.workflow.send = function (frm) {
    if (frm.is_dirty()) {
        frappe.msgprint(__("Please save the document before sending it for approval."));
        return;
    }

    frappe.confirm(
        __("Send this for approval? After sending it cannot be edited. If it is rejected, you raise a new request."),
        () => {
            frappe.call({
                method: `${befree.workflow.METHOD_PATH}.send_for_approval`,
                args: { reference_doctype: frm.doctype, reference_name: frm.doc.name },
                freeze: true,
                freeze_message: __("Sending for approval..."),
                callback() {
                    frappe.show_alert({ message: __("Sent for approval"), indicator: "green" });
                    frm.reload_doc();
                },
            });
        }
    );
};

// Opens a copy of the rejected document as a new draft, ready to fix and send
befree.workflow.raise_new = function (frm) {
    frappe.confirm(
        __("Create a new {0} with the same details? You can change it and send it for approval.", [__(frm.doctype)]),
        () => {
            const copy = frappe.model.copy_doc(frm.doc);
            frappe.set_route("Form", copy.doctype, copy.name);
        }
    );
};

// Shows the Send button, the status banner, and the read-only lock
befree.workflow.refresh_status = function (frm) {
    if (!frm || frm.is_new() || frm.doctype === "Workflow Request") return;

    frappe.call({
        method: `${befree.workflow.METHOD_PATH}.get_request_status`,
        args: { reference_doctype: frm.doctype, reference_name: frm.doc.name },
        callback(r) {
            const s = r.message;

            frm.remove_custom_button(befree.workflow.SEND_LABEL);
            frm.remove_custom_button(befree.workflow.RAISE_LABEL);
            if (frm.dashboard.clear_headline) frm.dashboard.clear_headline();
            if (!s) return;

            // A rejected document stays locked: the employee starts a fresh copy instead
            if (s.can_raise_new) {
                frm.add_custom_button(befree.workflow.RAISE_LABEL, () => befree.workflow.raise_new(frm))
                    .addClass("btn-primary");
            }

            if (s.can_send) {
                frm.add_custom_button(befree.workflow.SEND_LABEL, () => befree.workflow.send(frm))
                    .addClass("btn-primary");
            }

            // Lock the form while the request is Pending or Approved. The approver whose
            // turn it is can still edit when their step allows it (s.edit), limited to
            // the step's Editable fields when it names any.
            const edit = s.locked && s.edit;
            if (s.locked && !edit) {
                frm.disable_form();
                frm.disable_save();
            } else if (edit && edit.fields.length) {
                frm.meta.fields.forEach((df) => {
                    if (!frappe.model.no_value_type.includes(df.fieldtype) && !edit.fields.includes(df.fieldname)) {
                        frm.set_df_property(df.fieldname, "read_only", 1);
                    }
                });
            }

            if (!s.name) return;

            // The title pill shows the approval status instead of Frappe's "Draft"
            // (cancelled documents keep Frappe's own Cancelled pill)
            const colors = { Pending: "orange", Approved: "green", Rejected: "red" };
            if (colors[s.status] && frm.doc.docstatus !== 2 && !frm.is_dirty()) {
                frm.page.set_indicator(__(s.status), colors[s.status]);
            }

            if (s.status === "Rejected" && s.rejected) {
                const who = frappe.utils.escape_html(s.rejected.approver_name);
                const why = frappe.utils.escape_html(s.rejected.remarks || __("No reason given"));
                frm.dashboard.set_headline_alert(
                    `${__("Rejected by")} <b>${who}</b>: ${why}. ${__("This request is closed; raise a new request to try again.")}`,
                    "red"
                );
            } else if (s.status === "Approved") {
                frm.dashboard.set_headline_alert(__("Fully approved"), "green");
            } else {
                // A step can have several approvers; any one of them can act
                const pending = s.steps
                    .filter((step) => step.status === "Pending")
                    .map((step) => {
                        const who = `<b>${frappe.utils.escape_html(step.approver_name)}</b>`;
                        if (step.forwarded_by_name)
                            return `${who} (${__("forwarded by")} ${frappe.utils.escape_html(step.forwarded_by_name)})`;
                        return step.assigned_by_name
                            ? `${who} (${__("assigned by")} ${frappe.utils.escape_html(step.assigned_by_name)})`
                            : who;
                    });
                let label = pending.length
                    ? `${__("Waiting for")} ${pending.join(` ${__("or")} `)}`
                    : __("Pending");
                if (edit) {
                    const names = edit.fields.map((f) => frappe.utils.escape_html(__(frappe.meta.get_label(frm.doctype, f) || f)));
                    label += `. ${
                        names.length
                            ? __("You can change {0} before approving; save, then approve.", [names.join(", ")])
                            : __("You can edit this form before approving; save, then approve.")
                    }`;
                }
                frm.dashboard.set_headline_alert(label, "orange");
            }
        },
    });
};

// Shows Approve / Reject when the logged-in user is the pending approver
befree.workflow.add_buttons = function (frm) {
    if (!frm || frm.is_new() || frm.doctype === "Workflow Request") return;

    frappe.call({
        method: `${befree.workflow.METHOD_PATH}.get_pending_action`,
        args: { reference_doctype: frm.doctype, reference_name: frm.doc.name },
        callback(r) {
            frm.remove_custom_button(__("Approve"), befree.workflow.GROUP);
            frm.remove_custom_button(__("Reject"), befree.workflow.GROUP);
            frm.remove_custom_button(__("Assign"), befree.workflow.GROUP);
            frm.remove_custom_button(__("Forward"), befree.workflow.GROUP);

            if (!r.message) return;

            const request = r.message.request;

            // Forward: the approver hands their step on (once); HR can move any pending step
            if (r.message.can_forward) {
                frm.add_custom_button(
                    __("Forward"),
                    () => befree.workflow.forward(frm, request, r.message),
                    befree.workflow.GROUP
                );
            }

            // HR who is not an approver only gets Forward
            if (!r.message.step) return;

            // Team Manager steps can be handed to a member of the team
            if (r.message.can_assign) {
                frm.add_custom_button(
                    __("Assign"),
                    () => befree.workflow.assign(frm, request, r.message.members),
                    befree.workflow.GROUP
                );
            }

            frm.add_custom_button(
                __("Approve"),
                () => befree.workflow.act(frm, request, "Approve"),
                befree.workflow.GROUP
            );

            frm.add_custom_button(
                __("Reject"),
                () => befree.workflow.act(frm, request, "Reject"),
                befree.workflow.GROUP
            );
        },
    });
};

// Approve asks for optional remarks. Reject opens a dedicated modal with a required reason.
befree.workflow.act = function (frm, request, action) {
    const is_reject = action === "Reject";

    const fields = is_reject
        ? [
            {
                label: __("Reason for rejection"),
                fieldname: "remarks",
                fieldtype: "Small Text",
                reqd: 1,
                description: __("This reason is shown to the requester and saved on the record."),
            },
        ]
        : [
            {
                label: __("Remarks"),
                fieldname: "remarks",
                fieldtype: "Small Text",
                reqd: 0,
                description: __("Optional"),
            },
        ];

    frappe.prompt(
        fields,
        (values) => {
            frappe.call({
                method: `${befree.workflow.METHOD_PATH}.act_on_step`,
                args: { request, action, remarks: (values.remarks || "").trim() },
                freeze: true,
                freeze_message: __("Saving..."),
                callback(r) {
                    frappe.show_alert({
                        message: __("Request {0}", [r.message]),
                        indicator: is_reject ? "red" : "green",
                    });
                    frm.reload_doc();
                },
            });
        },
        is_reject ? __("Reject Request") : __("Approve Request"),
        is_reject ? __("Reject") : __("Approve")
    );
};

// Team Manager picks a member of the team to handle the step
befree.workflow.assign = function (frm, request, members) {
    frappe.prompt(
        [
            {
                label: __("Assign to"),
                fieldname: "employee",
                fieldtype: "Select",
                options: members,
                reqd: 1,
                description: __("Only members of this team. Their approval completes the step."),
            },
            {
                label: __("Note"),
                fieldname: "remarks",
                fieldtype: "Small Text",
                description: __("Optional. Shown on the timeline."),
            },
        ],
        (values) => {
            frappe.call({
                method: `${befree.workflow.METHOD_PATH}.assign_step`,
                args: { request, employee: values.employee, remarks: (values.remarks || "").trim() },
                freeze: true,
                freeze_message: __("Assigning..."),
                callback(r) {
                    frappe.show_alert({ message: __("Assigned to {0}", [r.message]), indicator: "blue" });
                    frm.reload_doc();
                },
            });
        },
        __("Assign Step"),
        __("Assign")
    );
};

// Forward a pending step to another person
befree.workflow.forward = function (frm, request, info) {
    const admin_list = info.forward_from || [];
    const fields = [];
    if (admin_list.length) {
        fields.push({
            label: __("Take the step from"),
            fieldname: "from_employee",
            fieldtype: "Select",
            options: admin_list,
            default: admin_list[0].value,
            reqd: 1,
            description: __("The approver whose step moves to the new person."),
        });
    }
    fields.push(
        {
            label: __("Forward to"),
            fieldname: "employee",
            fieldtype: "Link",
            options: "Employee",
            reqd: 1,
            get_query: () => ({
                filters: Object.assign(
                    { status: "Active", user_id: ["is", "set"] },
                    (info.forward_exclude || []).length ? { name: ["not in", info.forward_exclude] } : {},
                    info.forward_allowed ? { name: ["in", info.forward_allowed.length ? info.forward_allowed : [""]] } : {}
                ),
            }),
            description: admin_list.length
                ? __("They get this step, can see the form and are notified.")
                : info.forward_hint || "",
        },
        {
            label: __("Note"),
            fieldname: "remarks",
            fieldtype: "Small Text",
            description: __("Optional. Shown on the timeline."),
        }
    );
    frappe.prompt(
        fields,
        (values) => {
            frappe.call({
                method: `${befree.workflow.METHOD_PATH}.forward_step`,
                args: {
                    request,
                    employee: values.employee,
                    remarks: (values.remarks || "").trim(),
                    from_employee: values.from_employee || null,
                },
                freeze: true,
                freeze_message: __("Forwarding..."),
                callback(r) {
                    frappe.show_alert({ message: __("Forwarded to {0}", [r.message]), indicator: "blue" });
                    frm.reload_doc();
                },
            });
        },
        __("Forward Step"),
        __("Forward")
    );
};

// Run all checks after every form refresh, for every doctype
if (!befree.workflow._refresh_wrapped) {
    const original_refresh = frappe.ui.form.Form.prototype.refresh;

    frappe.ui.form.Form.prototype.refresh = function (...args) {
        const result = original_refresh.apply(this, args);
        // Single doctypes (tool pages), child tables and virtual doctypes never go through approval
        const meta = this.meta || {};
        if (meta.issingle || meta.istable || meta.is_virtual) return result;
        befree.workflow.add_create_rule_button(this);
        befree.workflow.refresh_status(this);
        befree.workflow.add_buttons(this);
        return result;
    };

    befree.workflow._refresh_wrapped = true;
    console.log("befree.workflow: send, approval, and status loaded");
}
// List rows and the form title pill show the approval status (Pending / Approved /
// Rejected) instead of Frappe's own "Draft", on every form that has the
// Approval Status field. Unsaved and cancelled documents keep Frappe's pill.
befree.workflow.STATUS_FIELDS = ["wf_approval_status", "custom_wf_approval_status"];
befree.workflow.STATUS_COLORS = { Pending: "orange", Approved: "green", Rejected: "red" };
(function wrap_indicator() {
    if (!frappe.get_indicator || frappe.get_indicator.__befree_wrapped) return;
    const original = frappe.get_indicator;
    frappe.get_indicator = function (doc, doctype, show_workflow_state) {
        if (doc && !doc.__unsaved && doc.docstatus !== 2) {
            const field = befree.workflow.STATUS_FIELDS.find((f) => doc[f]);
            const status = field && doc[field];
            const color = befree.workflow.STATUS_COLORS[status];
            if (color) return [__(status), color, `${field},=,${status}`];
        }
        return original.apply(this, arguments);
    };
    frappe.get_indicator.__befree_wrapped = true;
})();
