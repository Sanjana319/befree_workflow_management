// Copyright (c) 2026, Befree  and contributors
// For license information, please see license.txt

// Approval Preview: pick an employee covered by the rule and see the full approval chain.
// The picker is not a document field, so using it never marks the rule as changed.

const PREVIEW_METHOD =
	"befree_workflow_management.befree_workflow_management.doctype.workflow_rule.workflow_rule.preview_chain";

const preview = {
	setup(frm) {
		const field = frm.fields_dict.approval_preview;
		if (!field) return;
		const $w = field.$wrapper.empty();

		const $pick = $('<div style="max-width: 380px"></div>').appendTo($w);
		const $chart = $('<div class="wf-preview-chart"></div>').appendTo($w);

		const control = frappe.ui.form.make_control({
			parent: $pick,
			df: {
				fieldtype: "Link",
				options: "Employee",
				fieldname: "preview_employee",
				label: __("Preview for employee"),
				placeholder: __("Pick an employee"),
				get_query: () => ({ filters: preview.employee_filters(frm) }),
				change: () => preview.render(frm),
			},
			render_input: true,
		});
		frm._wf_preview = { control, $chart };
		preview.render(frm);
	},

	// Only employees the rule's Applies To filters cover
	employee_filters(frm) {
		const filters = { status: "Active" };
		const pick = (table, field) =>
			(frm.doc[table] || []).map((row) => row[field]).filter(Boolean);
		const add = (key, values) => {
			if (values.length) filters[key] = ["in", values];
		};
		add("department", pick("departments", "department"));
		add("custom_division", pick("divisions", "division"));
		add("branch", pick("branches", "branch"));
		add("name", pick("employees", "employee"));
		return filters;
	},

	refresh_soon(frm) {
		clearTimeout(frm._wf_preview_timer);
		frm._wf_preview_timer = setTimeout(() => preview.render(frm), 400);
	},

	render(frm) {
		const state = frm._wf_preview;
		if (!state) return;
		const employee = state.control.get_value();
		if (!employee) {
			state.$chart.html(`${preview.STYLE}<div class="bfw-empty">
				${frappe.utils.icon("users", "md")}
				<div class="bfw-empty-title">${__("Approval chain")}</div>
				<div class="text-muted small">${__("Select an employee above to see who approves their request, step by step.")}</div>
			</div>`);
			return;
		}
		frappe.call({
			method: PREVIEW_METHOD,
			args: { rule: frm.doc, employee },
			callback(r) {
				if (r.message) state.$chart.html(preview.html(r.message));
			},
		});
	},

	html(data) {
		const esc = frappe.utils.escape_html;
		const icon = (name, size = "xs") => frappe.utils.icon(name, size);
		const e = data.employee;
		const first = esc(data.first_name || e.employee_name);

		const initials = (name) =>
			esc(
				(name || "?")
					.split(/\s+/)
					.filter(Boolean)
					.slice(0, 2)
					.map((w) => w[0].toUpperCase())
					.join("")
			);
		// Frappe avatar markup: photo, or initials if there is none / it fails to load
		const avatar = (name, image, size = "medium") => {
			const fallback = `<div class="avatar-frame standard-image">${initials(name)}</div>`;
			const inner = image
				? `<img class="avatar-frame" src="${esc(image)}" alt="" onerror="this.outerHTML=this.dataset.fb" data-fb="${esc(fallback)}">`
				: fallback;
			return `<span class="avatar avatar-${size}" title="${esc(name || "")}">${inner}</span>`;
		};
		const names = (people, word = __("or")) => {
			const list = people.map((p) => esc(p.name));
			return list.length > 1 ? `${list.slice(0, -1).join(", ")} ${word} ${list[list.length - 1]}` : list[0] || "";
		};
		const pill = (text, color = "gray") => `<span class="indicator-pill ${color} no-indicator-dot">${text}</span>`;

		const steps = data.steps;
		const blocked = steps.some((s) => s.problem) || data.all_skipped;
		const active = steps.filter((s) => s.step_no && !s.skipped && !s.problem);
		const skipped_count = steps.filter((s) => s.skipped).length;
		const approver_count = new Set(active.flatMap((s) => s.approvers.map((p) => p.id))).size;
		const viewer_people = data.viewers.flatMap((v) => v.people);
		const meta = [e.designation, e.department, e.branch].filter(Boolean).map(esc).join(" · ");

		// Numbers the user sees (skipped / problem steps don't count)
		const step_order = {};
		let shown = 0;
		steps.forEach((s) => {
			if (s.step_no && !s.skipped && !s.problem) shown += 1;
			if (s.step_no) step_order[s.step_no] = shown;
		});
		const last_step = Math.max(0, ...steps.map((x) => x.step_no || 0));

		const channel = (notify) =>
			({ "Don't notify": "none", Email: "email", System: "system", Bell: "system" }[notify] || "both");
		const notify_attrs = (notify) =>
			({
				none: [["bell-off", __("Not notified")]],
				system: [["bell", __("System notification")]],
				email: [["mail", __("Email")]],
				both: [["bell", __("System notification")], ["mail", __("Email")]],
			}[channel(notify)]);
		const channel_text = (c) =>
			({
				system: __("a system notification"),
				email: __("an email"),
				both: __("a system notification and an email"),
			}[c]);
		const attrs = (list) =>
			list.length
				? `<div class="bfw-attrs">${list.map(([i, t]) => `<span class="bfw-attr">${icon(i)}${t}</span>`).join("")}</div>`
				: "";
		const item = ({ marker, label, body, extra = "", cls = "", card = "" }) => `
			<li class="bfw-item ${cls}">
				${marker}
				<div class="bfw-content">
					<div class="bfw-label">${label}</div>
					${card ? `<div class="bfw-card ${card}">${body}${extra}</div>` : body + extra}
				</div>
			</li>`;
		const step_label = (no, why) => `<span class="bfw-label-strong">${__("Step {0}", [no])}</span> · ${why}`;
		const person_row = (people, desc) => {
			const stack =
				people.length > 1
					? `<span class="bfw-stack">${people.slice(0, 3).map((p) => avatar(p.name, p.image)).join("")}</span>`
					: avatar(people[0]?.name, people[0]?.image);
			return `<div class="bfw-row">${stack}<div>
				<div class="bfw-name">${names(people, __("or"))}${
					people.length > 1 ? " " + pill(__("Any one of {0}", [people.length]), "blue") : ""
				}</div>
				${desc ? `<div class="text-muted small">${desc}</div>` : ""}
			</div></div>`;
		};

		// View-only people, placed where they get access
		const when_text = (v) => {
			const after = v.visible_from === "At this point" ? step_order[v.after_step] || 0 : 0;
			if (v.visible_from === "When created") return __("from creation");
			if (v.visible_from === "When approved" || (v.visible_from === "At this point" && v.after_step && v.after_step >= last_step))
				return __("after approval");
			if (v.visible_from === "At this point" && after) return __("after step {0}", [after]);
			return __("from submission");
		};
		const viewer_item = (v) =>
			v.people.length
				? item({
						marker: `<span class="bfw-marker">${icon("eye")}</span>`,
						label: `<span class="bfw-label-strong">${__("View only")}</span> · ${when_text(v)}`,
						card: "dashed",
						body: person_row(v.people, `${esc(v.reason || v.label)} · ${__("can view, cannot approve")}`),
						extra: v.notify === "Don't notify" ? "" : attrs(notify_attrs(v.notify)),
				  })
				: "";
		const viewers_at = (timing, after) =>
			data.viewers
				.filter((v) => v.visible_from === timing && (timing !== "At this point" || (v.after_step || 0) === after))
				.map(viewer_item)
				.join("");

		// ---------- Timeline ----------
		let tl = viewers_at("When created");
		tl += item({
			marker: `<span class="bfw-marker">${icon("send")}</span>`,
			label: __("Submitted"),
			body: `<div class="bfw-name">${__("{0} sends the request", [first])}</div>
				<div class="text-muted small">${__("The document is locked while it is in approval.")}</div>`,
		});
		tl += viewers_at("When sent") + viewers_at("At this point", 0);

		steps.forEach((s) => {
			if (s.problem) {
				tl += item({
					cls: "warn",
					marker: `<span class="bfw-marker warn">!</span>`,
					label: `<span class="bfw-label-strong">${__("Problem")}</span> · ${esc(s.reason || s.label || __("Step"))}`,
					card: "warn",
					body: `<div class="bfw-name">${__("No approver found")}</div>
						<div class="text-muted small">${esc(s.problem)}</div>`,
				});
			} else if (s.skipped) {
				const self = s.approvers.length === 1 && s.approvers[0].id === e.name;
				tl += item({
					cls: "muted",
					marker: `<span class="bfw-marker">${icon("minus")}</span>`,
					label: __("Skipped"),
					body: person_row(
						s.approvers,
						self ? __("{0} cannot approve their own request.", [first]) : esc(s.skipped)
					),
				});
			} else {
				const no = step_order[s.step_no];
				const hints = (s.notes || [])
					.filter((n) => !n.startsWith("No login") && n !== "Any one of them can approve.")
					.map((n) => `<div class="bfw-hint">${esc(n)}</div>`)
					.join("");
				const missing = s.approvers.filter((p) => !p.user);
				const list = notify_attrs(s.notify);
				if (data.allow_forwarding && s.approvers.length === 1) list.push(["corner-up-right", __("Can forward")]);
				const desc =
					s.approvers.length === 1
						? esc(s.approvers[0].designation || "")
						: __("The first to respond completes the step.");
				tl += item({
					marker: `<span class="bfw-marker step">${no}</span>`,
					label: step_label(no, esc(s.reason || s.label)),
					card: "plain",
					body: person_row(s.approvers, desc),
					extra:
						attrs(list) +
						hints +
						(missing.length
							? `<div class="bfw-warn">${__("{0} has no login yet, so cannot approve until one is created.", [
									names(missing, __("and")),
							  ])}</div>`
							: ""),
				});
			}
			if (s.step_no && s.step_no !== last_step) tl += viewers_at("At this point", s.step_no);
		});

		const told = (data.notifications || []).filter((n) => n.event === "Fully approved");
		tl += item({
			cls: "last",
			marker: blocked
				? `<span class="bfw-marker warn">!</span>`
				: `<span class="bfw-marker done">${icon("check")}</span>`,
			label: `<span class="bfw-label-strong">${blocked ? __("Cannot be submitted") : __("Completed")}</span>`,
			card: blocked ? "warn" : "done",
			body: blocked
				? `<div class="bfw-name">${
						data.all_skipped
							? __("Nobody else is left to approve this request.")
							: __("Fix the step marked above before this request can be sent.")
				  }</div>`
				: `<div class="bfw-name">${active.length ? __("Request approved") : __("No approval needed")} ${pill(
						__("Approved"),
						"green"
				  )}</div>
				  ${
						told.length
							? `<div class="text-muted small">${__("{0} gets {1}.", [first, channel_text(channel(told[0].channel))])}</div>`
							: ""
				  }`,
		});
		if (!blocked) tl += viewers_at("When approved") + (last_step ? viewers_at("At this point", last_step) : "");

		// ---------- Side panel: short sentences about this employee ----------
		const point = (ic, text) => `<li>${icon(ic, "sm")}<div>${text}</div></li>`;
		let side = "";
		if (data.notes.length) {
			side += `<section><h6>${__("Attention")}</h6>
				${data.notes.map((n) => `<div class="bfw-warn bfw-side-warn">${esc(n)}</div>`).join("")}
			</section>`;
		}

		const access = viewer_people.length
			? data.viewers
					.filter((v) => v.people.length)
					.map((v) => point("eye", __("{0} can view it {1}.", [`<b>${names(v.people, __("and"))}</b>`, when_text(v)])))
					.join("")
			: "";
		side += `<section><h6>${__("Who can see it")}</h6><ul>
			${point("lock", __("Only {0} and the approvers can open this request.", [`<b>${first}</b>`]))}
			${access}
		</ul></section>`;

		// Approvers: one sentence if every step is told the same way
		const step_channels = [...new Set(active.map((s) => channel(s.notify)))];
		let approver_line;
		if (!active.length) approver_line = "";
		else if (step_channels.length === 1 && step_channels[0] === "none")
			approver_line = point("bell-off", __("Approvers are not notified."));
		else if (step_channels.length === 1)
			approver_line = point("bell", __("Each approver gets {0} when it's their turn.", [channel_text(step_channels[0])]));
		else approver_line = point("bell", __("Approvers are notified when it's their turn, as set on each step."));
		const results = data.notifications || [];
		const res_channel = results.length ? channel(results[0].channel) : "none";
		const result_line = results.length
			? point(
					"mail",
					__("{0} gets {1} when it's approved or rejected.", [`<b>${first}</b>`, channel_text(res_channel)])
			  )
			: point("bell-off", __("{0} is not notified of the result.", [`<b>${first}</b>`]));
		side += `<section><h6>${__("Who is notified")}</h6><ul>${approver_line}${result_line}</ul></section>`;

		side += `<section><h6>${__("Good to know")}</h6><ul>
			${point("lock", __("{0} can't edit the request while it's waiting for approval.", [first]))}
			${
				data.allow_forwarding
					? point("corner-up-right", __("An approver can forward their step once, to someone in their department."))
					: point("corner-up-right", __("Approvers can't forward their step."))
			}
			${point("info", __("Changes to this rule only apply to requests sent after the change."))}
		</ul></section>`;

		return `${preview.STYLE}
			<div class="bfw">
				<div class="bfw-head">
					${avatar(e.employee_name, e.photo, "large")}
					<div class="bfw-head-text">
						<div class="bfw-head-kicker">${__("Approval chain for")}</div>
						<div class="bfw-head-name">${esc(e.employee_name)} <span class="text-muted small">${esc(e.name)}</span></div>
						<div class="text-muted small">${meta}</div>
					</div>
					<div class="bfw-counts">
						${pill(__("{0} Approvers", [approver_count]))}
						${skipped_count ? pill(__("{0} Skipped", [skipped_count])) : ""}
						${pill(__("{0} Viewers", [viewer_people.length]))}
					</div>
				</div>
				<div class="bfw-layout">
					<div class="bfw-main"><ol class="bfw-tl">${tl}</ol></div>
					<aside class="bfw-aside">${side}</aside>
				</div>
			</div>`;
	},

	STYLE: `<style>
		.bfw, .bfw-empty { font-size:var(--text-sm); color:var(--text-color);
			--bf-navy:#1e1060; --bf-navy-soft:#f3f1fb; --bf-navy-line:#d9d4f0; --bf-pink:#f05878; }
		[data-theme="dark"] .bfw, [data-theme="dark"] .bfw-empty { --bf-navy:#a99cf0; --bf-navy-soft:#24213a; --bf-navy-line:#3a3560; }
		.bfw-empty { margin:12px 0 24px; border:1px dashed var(--border-color); border-radius:var(--border-radius-md); padding:24px; text-align:center; }
		.bfw-empty .bfw-empty-title { font-weight:600; color:var(--heading-color); margin-bottom:2px; font-size:var(--text-base); }
		.bfw-empty .icon { color:var(--text-light); margin-bottom:6px; }
		.bfw { margin:12px 0 24px; border:1px solid var(--border-color); border-radius:var(--border-radius-md); background:var(--card-bg); }
		.bfw-head { display:flex; align-items:center; gap:12px; padding:14px 16px; border-bottom:1px solid var(--border-color); flex-wrap:wrap; }
		.bfw-head-name { font-weight:600; color:var(--heading-color); font-size:var(--text-base); }
		.bfw-counts { display:flex; gap:6px; margin-left:auto; flex-wrap:wrap; }
		.bfw-layout { display:grid; grid-template-columns:minmax(0, 1fr) 270px; }
		.bfw-main { padding:16px; border-right:1px solid var(--border-color); }
		.bfw-aside { padding:16px; background:var(--subtle-fg); border-radius:0 0 var(--border-radius-md) 0; }
		@media (max-width: 900px) {
			.bfw-layout { grid-template-columns:1fr; }
			.bfw-main { border-right:0; border-bottom:1px solid var(--border-color); }
			.bfw-aside { border-radius:0 0 var(--border-radius-md) var(--border-radius-md); }
		}
		.bfw-tl { list-style:none; margin:0; padding:0; }
		.bfw-item { display:grid; grid-template-columns:24px minmax(0, 1fr); column-gap:12px; position:relative; }
		.bfw-item::before { content:""; position:absolute; left:11.5px; top:26px; bottom:0; width:1px; background:var(--border-color); }
		.bfw-item.last::before { display:none; }
		.bfw-marker { width:24px; height:24px; border-radius:50%; display:flex; align-items:center; justify-content:center; z-index:1;
			background:var(--card-bg); border:1px solid var(--border-color); color:var(--text-muted); font-size:var(--text-xs); font-weight:600; }
		.bfw-marker .icon { width:12px; height:12px; }
		.bfw-marker.step { background:var(--bf-navy); border-color:var(--bf-navy); color:#fff; box-shadow:0 0 0 3px var(--bf-navy-soft); }
		.bfw-marker.done { background:var(--green-50); border-color:var(--green-600); color:var(--green-700); }
		.bfw-marker.warn { background:var(--orange-50); border-color:var(--orange-600); color:var(--orange-700); }
		.bfw-content { padding:0 0 16px; min-width:0; }
		.bfw-item.last .bfw-content { padding-bottom:0; }
		.bfw-label { font-size:var(--text-xs); color:var(--text-light); margin:3px 0 6px; }
		.bfw-label-strong { color:var(--bf-navy); font-weight:600; }
		.bfw-card { border:1px solid var(--border-color); border-radius:var(--border-radius-md); padding:10px 12px; background:var(--card-bg);
			transition:background .15s ease, border-color .15s ease; }
		.bfw-card.plain { border-left:3px solid var(--bf-navy); }
		.bfw-card.plain:hover { background:var(--bf-navy-soft); border-color:var(--bf-navy-line); border-left-color:var(--bf-navy);
			box-shadow:0 2px 8px rgba(30,16,96,.06); }
		.bfw-card.dashed { border-left:3px dashed var(--bf-navy-line); }
		.bfw-card.done { border-left:3px solid var(--green-600); }
		.bfw-card.warn { border-left:3px solid var(--orange-600); }
		.bfw-card.dashed { border-style:dashed; }
		.bfw-card.done { background:var(--green-50); border-color:var(--green-200, #daf0e1); }
		.bfw-card.warn { background:var(--orange-50); border-color:var(--orange-200, #fce6d5); }
		.bfw-card .bfw-attrs { margin-top:10px; padding:8px 0 0 0; border-top:1px solid var(--border-color); gap:6px; }
		.bfw-card .bfw-attr { background:var(--bf-navy-soft); color:var(--bf-navy); border-radius:var(--border-radius-full); padding:2px 9px; }
		.bfw-card .bfw-attr .icon { color:var(--bf-navy); }
		.bfw-card .bfw-hint { padding-left:0; }
		.bfw-head { background:linear-gradient(100deg, var(--bf-navy-soft) 0%, var(--card-bg) 70%);
			border-radius:var(--border-radius-md) var(--border-radius-md) 0 0; }
		.bfw-head .avatar-large .avatar-frame { box-shadow:0 0 0 2px var(--card-bg), 0 0 0 4px var(--bf-navy-line); }
		.bfw-head-name { color:var(--bf-navy) !important; font-size:var(--text-lg) !important; }
		.bfw-head-kicker { font-size:var(--text-xs); color:var(--text-light); text-transform:uppercase; letter-spacing:.04em; margin-bottom:1px; }
		.bfw-row { display:flex; align-items:center; gap:10px; }
		.bfw-name { font-size:var(--text-sm); font-weight:500; color:var(--heading-color); }
		.bfw-name .indicator-pill { margin-left:6px; vertical-align:middle; }
		.bfw-attrs { display:flex; gap:14px; flex-wrap:wrap; margin-top:6px; padding-left:42px; }
		.bfw-attr { display:inline-flex; align-items:center; gap:5px; font-size:var(--text-xs); color:var(--text-muted); }
		.bfw-attr .icon { width:12px; height:12px; color:var(--text-light); }
		.bfw-hint { font-size:var(--text-xs); color:var(--text-muted); margin-top:4px; padding-left:42px; }
		.bfw-item.muted .bfw-name { color:var(--text-light); font-weight:400; }
		.bfw-item.muted .avatar { filter:grayscale(1); opacity:.5; }
		.bfw-stack { display:flex; }
		.bfw-stack .avatar + .avatar { margin-left:-8px; }
		.bfw-stack .avatar-frame { box-shadow:0 0 0 2px var(--card-bg); }
		.bfw-warn { margin-top:6px; padding:8px 10px; border-radius:var(--border-radius-sm); background:var(--orange-50);
			color:var(--orange-700); font-size:var(--text-xs); }
		.bfw-side-warn { margin:0 0 6px; }
		.bfw-aside h6 { margin:0 0 8px; font-size:var(--text-xs); font-weight:600; color:var(--bf-navy); text-transform:uppercase; letter-spacing:.04em;
			padding-left:8px; border-left:3px solid var(--bf-pink); line-height:1.2; }
		.bfw-aside section + section { margin-top:18px; }
		.bfw-aside ul { list-style:none; margin:0; padding:0; }
		.bfw-aside li { display:flex; gap:8px; padding:6px 0; font-size:var(--text-sm); color:var(--text-color); border-bottom:1px solid var(--border-color); }
		.bfw-aside li:last-child { border-bottom:0; }
		.bfw-aside li .icon { color:var(--bf-navy); margin-top:2px; flex:none; }
		.bfw-aside li .d { display:block; color:var(--text-muted); font-size:var(--text-xs); }
		.bfw-aside li b { font-weight:500; color:var(--heading-color); }
		.bfw-aside li { line-height:1.45; text-align:left; justify-content:flex-start; }
		.bfw-aside li > div { flex:1; min-width:0; text-align:left; }
		[data-theme="dark"] .bfw-marker.step { color:#14112a; }
	</style>`,
};

// Field conditions: Frappe filters on the form's own fields, picked with the
// standard filter picker and stored as JSON in the hidden `conditions` field
const OPERATOR_LABELS = {
	"=": "is",
	"!=": "is not",
	">": "is more than",
	"<": "is less than",
	">=": "is at least",
	"<=": "is at most",
	like: "contains",
	"not like": "does not contain",
	in: "is one of",
	"not in": "is not any of",
	between: "is between",
	Between: "is between",
	timespan: "is in",
	Timespan: "is in",
};

// Pattern from the AND / OR between rows, grouped left to right:
// joins ["AND", "OR"] -> "(1 AND 2) OR 3". All AND is stored as "" (the default).
function pattern_from_joins(joins) {
	if (!joins.length || joins.every((j) => j === "AND")) return "";
	let expr = "1";
	joins.forEach((join, i) => {
		expr = `${i ? `(${expr})` : expr} ${join} ${i + 2}`;
	});
	return expr;
}

// The joins a stored pattern was generated from, or null if it is a custom pattern
function joins_from_pattern(logic, count) {
	if (count < 2) return [];
	if (!logic) return Array(count - 1).fill("AND");
	const joins = (logic.match(/\b(AND|OR)\b/g) || []).slice(0, count - 1);
	return joins.length === count - 1 && pattern_from_joins(joins) === logic ? joins : null;
}

// ---------------------------------------------------------------------------
// Condition sources. Every condition reads its value from a Source:
//   "This form"            the form's own fields
//   "Employee"             the Employee master of the form's Employee field, or of
//                          the employee who raised it when the form has no such field
//   "Employee who raised it"  only on forms without an Employee field
// Stored as [doctype, field, operator, value] for the form, and
// [doctype, field, operator, value, source] for a linked record.
// ---------------------------------------------------------------------------
const REQUESTER_DOCTYPE = "Employee";
const REQUESTER_SOURCE = "__requester";
const FORM_SOURCE = "";
const FORM_STANDARD_FIELDS = ["name", "owner", "creation", "modified", "docstatus"];
// Set by the workflow itself (Draft until sent), so never offered as a condition
const APPROVAL_STATUS_FIELDS = ["wf_approval_status", "custom_wf_approval_status"];

const with_doctypes = (doctypes) =>
	Promise.all(
		[...new Set(doctypes.filter(Boolean))].map(
			(dt) => new Promise((resolve) => frappe.model.with_doctype(dt, resolve))
		)
	);

// The sources a form offers, in the order they are listed
function condition_sources(form) {
	const sources = [{ key: FORM_SOURCE, label: __("This form"), doctype: form, kind: "form",
		description: __("Fields of {0}", [__(form)]) }];
	if (form !== REQUESTER_DOCTYPE) {
		// The form's Employee field, or (forms without one) the employee who raised it
		const df = frappe.meta.get_docfield(form, "employee");
		const on_form = df && df.fieldtype === "Link" && df.options === REQUESTER_DOCTYPE;
		sources.push({
			key: on_form ? "employee" : REQUESTER_SOURCE,
			label: __("Employee"),
			doctype: REQUESTER_DOCTYPE,
			kind: "employee",
			description: on_form ? __("Employee master of the employee on this form") : __("Employee master of the employee who raised it"),
		});
	}
	return sources;
}

// The source of a stored condition. Older Employee conditions (no source) mean
// the form's Employee, or the employee who raised it.
function source_key(form, c) {
	if (c.length > 4 && c[4]) return c[4];
	if (c[0] === REQUESTER_DOCTYPE && form !== REQUESTER_DOCTYPE) {
		return frappe.meta.has_field(form, "employee") ? "employee" : REQUESTER_SOURCE;
	}
	return FORM_SOURCE;
}

function source_info(form, key, doctype) {
	const found = condition_sources(form).find((s) => s.key === key);
	if (found) return found;
	// e.g. a Link field that was removed from the form since
	return { key, label: key, doctype, kind: doctype === REQUESTER_DOCTYPE ? "employee" : "link" };
}

// The fields a source offers: every field of its doctype except tables and layout fields
function source_fields(doctype, is_form) {
	const usable = (df) =>
		df && !df.is_virtual && !frappe.model.table_fields.includes(df.fieldtype) &&
		!frappe.model.no_value_type.includes(df.fieldtype);
	const standard = frappe.model.std_fields
		.filter((d) => (is_form ? FORM_STANDARD_FIELDS : ["name"]).includes(d.fieldname))
		.map((d) => Object.assign(copy_dict(d), { parent: doctype, options: d.fieldname === "name" ? doctype : d.options }));
	return frappe.utils
		.sort(standard.concat(frappe.meta.docfield_list[doctype] || []), "label", "string")
		.filter((df) => usable(df) && (!is_form || frappe.perm.has_perm(doctype, df.permlevel, "read")))
		.filter((df) => !is_form || !APPROVAL_STATUS_FIELDS.includes(df.fieldname));
}

const SOURCE_ICONS = { form: "file", employee: "user", link: "link" };

const conditions = {
	get(frm) {
		try {
			const list = JSON.parse(frm.doc.conditions || "[]");
			return Array.isArray(list) ? list : [];
		} catch (e) {
			return [];
		}
	},

	// Doctypes whose labels a list of conditions needs
	doctypes(form, list) {
		return [form].concat(list.map((c) => c[0]));
	},

	describe(form, c) {
		const esc = frappe.utils.escape_html;
		const [doctype, fieldname, op, value] = c;
		const src = source_info(form, source_key(form, c), doctype);
		const label = frappe.meta.get_label(doctype, fieldname) || fieldname;
		let op_text = OPERATOR_LABELS[op] || op;
		let value_text;
		if (op === "is") {
			op_text = value === "set" ? __("is filled in") : __("is empty");
			value_text = "";
		} else if (Array.isArray(value)) {
			value_text = value.map((v) => esc(String(v))).join(op.toLowerCase() === "between" ? ` ${__("and")} ` : ", ");
		} else {
			value_text = esc(String(value ?? "").replace(/^%|%$/g, ""));
		}
		const title = src.kind === "form" ? __(form) : `${src.label} (${__(src.doctype)})`;
		return `<span class="bfc-src is-${src.kind}" title="${esc(title)}">${frappe.utils.icon(SOURCE_ICONS[src.kind], "xs")}<span>${esc(
			src.label
		)}</span></span>
			<span class="bfc-cell">${esc(__(label))}</span>
			<span class="bfc-cell">${esc(__(op_text))}</span>
			<span class="bfc-cell bfc-value">${value_text || "&nbsp;"}</span>`;
	},

	render(frm) {
		const field = frm.fields_dict.conditions_html;
		if (!field) return;
		const list = conditions.get(frm);
		const form = frm.doc.form;
		const esc = frappe.utils.escape_html;
		const render_list = () => {
			const logic = (frm.doc.condition_logic || "").trim();
			const joins = joins_from_pattern(logic, list.length);
			const rows = list
				.map((c, i) => {
					const join =
						i && joins
							? `<div class="bfc-join-row"><span class="indicator-pill ${
									joins[i - 1] === "OR" ? "blue" : "gray"
							  } no-indicator-dot">${__(joins[i - 1].toLowerCase())}</span></div>`
							: "";
					return `${join}<div class="bfc-row"><span class="bfc-n">${i + 1}</span>${conditions.describe(form, c)}</div>`;
				})
				.join("");
			const pattern = logic || list.map((_, i) => i + 1).join(" AND ");
			const can_edit = form && frm.perm[0]?.write;
			field.$wrapper.html(`
				${conditions.STYLE}
				<div class="bfc">
					<div class="bfc-top">
						<div class="text-muted small">${
							list.length
								? __("This rule applies only when the request matches:")
								: form
								? __("No conditions. The rule applies to every {0} from the employees above.", [esc(__(form))])
								: __("Select the Form first, then add conditions on its fields or on the employees on it.")
						}</div>
						<button class="btn btn-default btn-xs bfc-btn" ${can_edit ? "" : "disabled"}>
							${frappe.utils.icon(list.length ? "pencil" : "plus", "xs")} ${list.length ? __("Edit") : __("Add Conditions")}
						</button>
					</div>
					${list.length ? `<div class="bfc-list">${rows}</div>` : ""}
					${
						list.length > 1
							? `<div class="bfc-pattern-line">${__("Criteria pattern")} <code>${esc(pattern)}</code></div>`
							: ""
					}
				</div>`);
			field.$wrapper.find(".bfc-btn").on("click", () => conditions.open(frm));
		};
		// Labels need the meta of the form and of every linked doctype used
		form ? with_doctypes(conditions.doctypes(form, list)).then(render_list) : render_list();
	},

	open(frm) {
		const form = frm.doc.form;
		if (!form) return;
		const esc = frappe.utils.escape_html;
		const current = conditions.get(frm);
		const stored = (frm.doc.condition_logic || "").trim();
		const start_joins = joins_from_pattern(stored, current.length);
		const state = { custom: start_joins ? null : stored, count: undefined };
		const rows = []; // { source, filter, $row } in screen order
		let sources = [];

		const dialog = new frappe.ui.Dialog({
			title: __("Conditions on {0}", [__(form)]),
			size: "extra-large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "help",
					options: `<div class="bfc-steps">
						<div><b>1</b><span>${__("Source")}</span> ${__("this form, or an employee on it")}</div>
						<div><b>2</b><span>${__("Field")}</span> ${__("only fields of that source")}</div>
						<div><b>3</b><span>${__("Condition and value")}</span></div>
					</div>`,
				},
				{ fieldtype: "HTML", fieldname: "filter_area" },
				{ fieldtype: "HTML", fieldname: "pattern_area" },
			],
			primary_action_label: __("Set Conditions"),
			async primary_action() {
				const filled = (r) => {
					if (!r.filter || !r.filter.field) return false;
					const v = r.filter.get_selected_value();
					return v != null && v !== "" && !(Array.isArray(v) && !v.length);
				};
				const complete = rows.filter(filled);
				if (complete.length !== rows.length) {
					if (state.custom) {
						frappe.msgprint(__("Fill in or remove the empty condition row first."));
						return;
					}
				}
				const picked = complete.map((r) => {
					const [doctype, fieldname, op, value] = r.filter.get_value();
					return r.source ? [doctype, fieldname, op, value, r.source] : [doctype, fieldname, op, value];
				});

				let logic = "";
				if (picked.length > 1) {
					if (state.custom) {
						logic = state.custom;
						const { message: error } = await frappe.call(
							"befree_workflow_management.py.workflow_request_action.check_condition_logic",
							{ logic, count: picked.length }
						);
						if (error) {
							frappe.msgprint({ title: __("Criteria Pattern"), message: error, indicator: "red" });
							return;
						}
					} else {
						// The AND / OR shown before each complete row, in order
						logic = pattern_from_joins(complete.slice(1).map((r) => join_of(r)));
					}
				}

				await frm.set_value("condition_logic", logic);
				await frm.set_value("conditions", picked.length ? JSON.stringify(picked) : "");
				conditions.render(frm);
				preview.refresh_soon(frm);
				dialog.hide();
			},
		});
		dialog.$wrapper.addClass("bfc-dialog");
		if (!document.getElementById("bfc-style")) {
			$(conditions.STYLE).attr("id", "bfc-style").appendTo(document.head);
		}

		const $area = () => dialog.get_field("filter_area").$wrapper;
		const join_of = (row) => row.$row.attr("data-bfc-join") || "AND";

		// Autocomplete values can't be blank, so the form source is shown as FORM_PICK
		const FORM_PICK = "__form";
		const to_pick = (key) => key || FORM_PICK;
		const from_pick = (value) => (value === FORM_PICK ? FORM_SOURCE : value);

		// (Re)build a row's field / condition / value controls for its source
		const make_filter = async (row, c) => {
			const src = sources.find((s) => s.key === row.source) || sources[0];
			row.source = src.key;
			row.$row.attr("data-bfc-kind", src.kind);
			await with_doctypes([src.doctype]);
			const $holder = row.$row.find(".bfc-filter").html('<div class="filter-edit-area"></div>');
			row.filter = new frappe.ui.Filter({
				parent: $holder,
				parent_doctype: src.doctype,
				doctype: src.doctype,
				filter_fields: source_fields(src.doctype, src.kind === "form"),
				fieldname: c ? c[1] : undefined,
				condition: c ? c[2] : undefined,
				value: c ? c[3] : undefined,
				on_change: () => {},
				filter_items: () => true,
				filter_list: { get_filter_value: () => null },
			});
			// Frappe lists at most 99 fields; show all of them
			const list = row.filter.fieldselect && row.filter.fieldselect.awesomplete;
			if (list) list.maxItems = 1000;
			if (!c) row.filter.fieldselect.$input.attr("placeholder", __("Pick a field"));
		};

		const add_row = async (c) => {
			const row = { source: c ? source_key(form, c) : FORM_SOURCE };
			row.$row = $(`<div class="bfc-crow">
				<div class="bfc-src-pick"></div>
				<div class="bfc-filter"></div>
				<button type="button" class="btn btn-xs btn-link bfc-rm" title="${esc(__("Remove"))}">${frappe.utils.icon("close", "sm")}</button>
			</div>`).appendTo($area().find(".bfc-rows"));
			rows.push(row);
			row.picker = frappe.ui.form.make_control({
				df: {
					fieldtype: "Autocomplete",
					fieldname: "bfc_source",
					placeholder: __("Pick a source"),
					input_class: "input-xs",
					options: sources.map((s) => ({ label: s.label, value: to_pick(s.key), description: s.description })),
					onchange: async () => {
						const key = from_pick(row.picker.get_value());
						if (row.picker.get_value() == null || row.picker.get_value() === "" || key === row.source) return;
						if (!sources.some((s) => s.key === key)) return;
						row.source = key;
						await make_filter(row);
						sync();
					},
				},
				parent: row.$row.find(".bfc-src-pick"),
				only_input: true,
				render_input: true,
			});
			row.picker.refresh();
			row.$row.find(".bfc-rm").on("click", () => {
				rows.splice(rows.indexOf(row), 1);
				row.$row.remove();
				sync();
			});
			await make_filter(row, c);
			row.picker.set_value(to_pick(row.source));
			sync();
			return row;
		};

		const pattern_text = () => {
			const n = rows.length;
			if (n < 2) return "";
			if (state.custom) return state.custom;
			return pattern_from_joins(rows.slice(1).map(join_of)) || rows.map((r, i) => i + 1).join(" AND ");
		};

		const render_pattern = () => {
			const $p = dialog.get_field("pattern_area").$wrapper;
			if (rows.length < 2) {
				$p.empty();
				return;
			}
			$p.html(`<div class="bfc-pattern">
				<span class="bfc-pattern-label">${__("Criteria Pattern")}</span>
				<b class="bfc-pattern-text">(${esc(pattern_text())})</b>
				${state.custom ? `<span class="bfc-custom">${__("custom")}</span>` : ""}
				<a class="bfc-edit-pattern">${__("Edit Pattern")}</a>
				${state.custom ? `<a class="bfc-reset-pattern">${__("Reset")}</a>` : ""}
			</div>`);
			$p.find(".bfc-edit-pattern").on("click", () => {
				frappe.prompt(
					{
						fieldtype: "Data",
						fieldname: "pattern",
						label: __("Criteria Pattern"),
						default: pattern_text(),
						reqd: 1,
						description: __("Condition numbers with AND, OR and brackets, e.g. (1 AND 2) OR 3"),
					},
					async ({ pattern }) => {
						const logic = pattern.trim().toUpperCase().replace(/\s+/g, " ");
						const { message: error } = await frappe.call(
							"befree_workflow_management.py.workflow_request_action.check_condition_logic",
							{ logic, count: rows.length }
						);
						if (error) {
							frappe.msgprint({ title: __("Criteria Pattern"), message: error, indicator: "red" });
							return;
						}
						// A pattern the AND / OR buttons can show stays a normal (non-custom) pattern
						const joins = joins_from_pattern(logic, rows.length);
						if (joins) {
							state.custom = null;
							rows.slice(1).forEach((r, i) => r.$row.attr("data-bfc-join", joins[i]));
						} else {
							state.custom = logic;
						}
						sync();
					},
					__("Edit Pattern"),
					__("Apply")
				);
			});
			$p.find(".bfc-reset-pattern").on("click", () => {
				state.custom = null;
				sync();
			});
		};

		// Numbers each row and puts a clickable AND / OR between rows
		const sync = () => {
			$area().find(".bfc-join").remove();
			rows.forEach((row, i) => {
				row.$row.attr("data-bfc-num", i + 1);
				if (!i) return;
				const join = join_of(row);
				$(`<div class="bfc-join ${state.custom ? "is-custom" : ""}">
					<button class="bfc-join-btn ${join === "OR" ? "is-or" : ""}" type="button"
						title="${__("Click to switch AND / OR")}">${__(join)}</button>
				</div>`)
					.insertBefore(row.$row)
					.find("button")
					.on("click", () => {
						if (state.custom) {
							frappe.show_alert({
								message: __("A custom pattern is set. Use Reset to switch AND / OR here again."),
								indicator: "orange",
							});
							return;
						}
						row.$row.attr("data-bfc-join", join === "AND" ? "OR" : "AND");
						sync();
					});
			});
			// Rows were added or removed: a custom pattern no longer fits
			if (state.custom && state.count !== undefined && state.count !== rows.length) {
				state.custom = null;
				frappe.show_alert({ message: __("Custom pattern cleared because the conditions changed."), indicator: "orange" });
				return sync();
			}
			state.count = rows.length;
			render_pattern();
		};

		with_doctypes(conditions.doctypes(form, current)).then(async () => {
			sources = condition_sources(form);
			$area().html(`
				<div class="bfc-colhead"><span></span><span>${__("Source")}</span>
					<span class="bfc-colhead-rest"><span>${__("Field")}</span><span>${__("Condition")}</span><span>${__("Value")}</span></span><span></span>
				</div>
				<div class="bfc-rows"></div>
				<button type="button" class="btn btn-xs btn-default bfc-add">${frappe.utils.icon("plus", "xs")} ${__("Add a condition")}</button>`);
			$area().find(".bfc-add").on("click", () => add_row());
			for (const c of current) await add_row(c);
			rows.forEach((r, i) => i && start_joins && r.$row.attr("data-bfc-join", start_joins[i - 1]));
			if (!rows.length) await add_row();
			sync();
			dialog.show();
		});
	},

	STYLE: `<style>
		.bfc { margin-bottom:8px; border:1px solid var(--border-color); border-radius:var(--border-radius-md); padding:14px 16px; background:var(--card-bg);
			font-size:var(--text-sm); }
		.bfc-top { display:flex; align-items:center; gap:10px; }
		.bfc-top .bfc-btn { margin-left:auto; display:inline-flex; align-items:center; gap:4px; }
		.bfc-list { display:flex; flex-direction:column; gap:6px; margin-top:12px; }
		.bfc-row { display:grid; grid-template-columns:20px 150px minmax(0, 1fr) 150px minmax(0, 1fr); gap:8px; align-items:center; }
		.bfc-src { display:flex; align-items:center; justify-content:flex-start; gap:6px; min-width:0; padding:5px 10px;
			border-radius:var(--border-radius-sm); background:var(--control-bg); color:var(--text-color); }
		.bfc-src span { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
		.bfc-src .icon { flex:none; margin:0; stroke:var(--text-muted); }
		.bfc-n { color:var(--text-light); font-size:var(--text-xs); text-align:center; }
		.bfc-cell { background:var(--control-bg); border-radius:var(--border-radius-sm); padding:5px 10px; color:var(--text-color);
			overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
		.bfc-value { font-weight:500; color:var(--heading-color); }
		.bfc-join-row { padding-left:28px; }
		.bfc-pattern-line { margin-top:12px; padding-top:10px; border-top:1px solid var(--border-color); font-size:var(--text-xs); color:var(--text-muted); }
		.bfc-pattern-line code { background:var(--control-bg); color:var(--text-color); padding:2px 6px; border-radius:6px; margin-left:4px; }
		@media (max-width: 700px) { .bfc-row { grid-template-columns:20px 1fr; } .bfc-row > :not(.bfc-n) { grid-column:2; } }
		/* dialog */
		.bfc-steps { display:flex; gap:8px; margin-bottom:14px; }
		.bfc-steps > div { flex:1; display:flex; align-items:center; gap:8px; padding:8px 12px; border:1px solid var(--border-color);
			border-radius:var(--border-radius-md); font-size:var(--text-xs); color:var(--text-muted); }
		.bfc-steps b { display:inline-flex; flex:none; width:20px; height:20px; border-radius:50%; background:var(--gray-900); color:#fff;
			font-size:11px; align-items:center; justify-content:center; }
		.bfc-steps span { color:var(--text-color); font-weight:500; }
		.bfc-colhead, .bfc-crow { display:grid; grid-template-columns:26px 240px minmax(0, 1fr) 28px; gap:8px; align-items:start; }
		.bfc-colhead { font-size:11px; font-weight:600; letter-spacing:.04em; text-transform:uppercase; color:var(--text-muted); padding-bottom:6px; }
		.bfc-colhead-rest, .bfc-crow .list_filter { display:grid; grid-template-columns:minmax(0, 1.2fr) 170px minmax(0, 1fr); gap:8px; }
		.bfc-crow { margin-bottom:2px; }
		.bfc-crow::before { content: attr(data-bfc-num); width:22px; height:22px; margin-top:5px; border-radius:50%; background:var(--gray-900);
			color:#fff; font-size:11px; font-weight:700; display:flex; align-items:center; justify-content:center; }
		.bfc-crow .filter-box { padding:0; margin:0; border:0; }
		.bfc-crow .list_filter { margin:0; }
		.bfc-crow .list_filter > div { width:auto; max-width:none; padding:0; flex:none; margin-bottom:0; }
		.bfc-crow .remove-filter, .bfc-crow .visible-xs { display:none !important; }
		.bfc-rm { color:var(--text-light); padding:4px; margin-top:2px; }
		.bfc-rm:hover { color:var(--text-color); }
		.bfc-add { margin:10px 0 12px 34px; display:inline-flex; align-items:center; gap:4px; }
		.bfc-join { padding:4px 0 6px 34px; }
		.bfc-join-btn { border:1px solid var(--border-color); background:var(--card-bg); color:var(--text-color); border-radius:var(--border-radius-sm);
			font-size:11px; font-weight:600; padding:1px 10px; cursor:pointer; }
		.bfc-join-btn:hover { background:var(--control-bg); }
		.bfc-join-btn.is-or { color:var(--blue-600, #007be0); border-color:var(--blue-300, #c9e7fc); background:var(--blue-50, #f7fbfd); }
		.bfc-join.is-custom .bfc-join-btn { opacity:.5; cursor:not-allowed; }
		.bfc-pattern { display:flex; align-items:center; gap:10px; flex-wrap:wrap; padding-top:10px; border-top:1px solid var(--border-color);
			font-size:var(--text-sm); }
		.bfc-pattern-label { color:var(--text-muted); }
		.bfc-pattern-text { color:var(--text-color); }
		.bfc-edit-pattern, .bfc-reset-pattern { color:var(--blue-600, #007be0); cursor:pointer; }
		.bfc-custom { color:var(--text-muted); font-size:var(--text-xs); }
		@media (max-width: 900px) {
			.bfc-colhead { display:none; }
			.bfc-crow { grid-template-columns:26px minmax(0, 1fr) 28px; }
			.bfc-crow .bfc-filter { grid-column:2; }
			.bfc-crow .list_filter { grid-template-columns:1fr; }
		}
	</style>`,
};

frappe.ui.form.on("Workflow Rule", {
	refresh(frm) {
		preview.setup(frm);
		show_status_field_hint(frm);
		conditions.render(frm);
	},
	form: (frm) => {
		// Conditions belong to one form's fields: changing the form clears them
		if (conditions.get(frm).length) {
			frm.set_value("conditions", "");
			frm.set_value("condition_logic", "");
			frappe.show_alert({ message: __("Conditions cleared because the Form changed."), indicator: "orange" });
		}
		conditions.render(frm);
		preview.refresh_soon(frm);
		show_status_field_hint(frm);
	},
	enabled: (frm) => preview.refresh_soon(frm),
	departments: (frm) => preview.refresh_soon(frm),
	divisions: (frm) => preview.refresh_soon(frm),
	branches: (frm) => preview.refresh_soon(frm),
	employees: (frm) => preview.refresh_soon(frm),
	workflow_approval_step_remove: (frm) => preview.refresh_soon(frm),
	notify_enabled: (frm) => preview.refresh_soon(frm),
	notify_template_turn: (frm) => preview.refresh_soon(frm),
	notify_template_approved: (frm) => preview.refresh_soon(frm),
	notify_template_rejected: (frm) => preview.refresh_soon(frm),
});

frappe.ui.form.on("Workflow Approval Step", {
	notify: (frm) => preview.refresh_soon(frm),
	workflow_approval_step_remove: (frm) => preview.refresh_soon(frm),
	approver_type: (frm) => preview.refresh_soon(frm),
	approver_role: (frm) => preview.refresh_soon(frm),
	approver_employee: (frm) => preview.refresh_soon(frm),
	levels: (frm) => preview.refresh_soon(frm),
	assign_to: (frm) => preview.refresh_soon(frm),
	access: (frm) => preview.refresh_soon(frm),
	can_edit: (frm) => preview.refresh_soon(frm),
	pick_editable_fields: (frm, cdt, cdn) => pick_editable_fields(frm, locals[cdt][cdn]),
});

// Lets the rule author choose which fields of the Form an approver may change before approving
function pick_editable_fields(frm, row) {
	const form = frm.doc.form;
	if (!form) {
		frappe.msgprint(__("Select the Form first."));
		return;
	}
	frappe.model.with_doctype(form, () => {
		const skip = frappe.model.no_value_type.concat(["Read Only"]);
		const options = frappe.meta
			.get_docfields(form)
			.filter((df) => df.label && !skip.includes(df.fieldtype) && !df.read_only && !df.hidden)
			.map((df) => ({ label: __(df.label, null, form), value: df.fieldname }));
		const current = (row.editable_fields || "").split(",").map((f) => f.trim()).filter(Boolean);
		options.forEach((o) => (o.checked = current.includes(o.value)));

		const dialog = new frappe.ui.Dialog({
			title: __("Fields the approver can change"),
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					options: `<p class="text-muted small">${__(
						"Tick the fields of {0} this approver can change before approving. Leave all unticked to allow every field.",
						[frappe.utils.escape_html(__(form))]
					)}</p>`,
				},
				{ fieldtype: "MultiCheck", fieldname: "fields", columns: 3, options },
			],
			primary_action_label: __("Set Fields"),
			primary_action(values) {
				frappe.model.set_value(row.doctype, row.name, "editable_fields", (values.fields || []).join(", "));
				dialog.hide();
			},
		});
		dialog.show();
	});
}

// Tells the rule author whether the selected form has the approval status field,
// and how to add it through Edit DocType if not
const STATUS_INFO_METHOD = "befree_workflow_management.py.workflow_request_action.status_field_info";
function show_status_field_hint(frm) {
	frm.dashboard.clear_headline();
	const form = frm.doc.form;
	if (!form) return;
	frappe.call(STATUS_INFO_METHOD, { doctype: form }).then(({ message: info }) => {
		if (!info || frm.doc.form !== form) return; // the user picked another form meanwhile
		const esc = frappe.utils.escape_html;
		if (info.field) {
			frm.dashboard.set_headline_alert(
				`${__("Approval status is shown on {0} in field", [esc(__(frm.doc.form))])} <b>${esc(info.field)}</b>.`,
				"green"
			);
		} else {
			frm.dashboard.set_headline_alert(
				__("{0} has no Approval Status field yet. It will be added when you save this rule.", [
					`<b>${esc(__(form))}</b>`,
				]),
				"orange"
			);
		}
	});
}
