# Copyright (c) 2026, Befree  and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class WorkflowRequest(Document):
	def on_update(self):
		# Mirror the request status onto the source document's status field, if it has one
		from befree_workflow_management.py.workflow_request_action import set_document_status

		set_document_status(self.reference_doctype, self.reference_name, self.status)
