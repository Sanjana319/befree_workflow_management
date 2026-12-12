frappe.ui.form.on('Division', {
    setup(frm) {
        frm.set_query('department', () => {
            return {
                filters: {
                    company: frm.doc.company,
                    is_group: 0
                }
            };
        });
    },

    company(frm) {
        // Clear a department that belongs to the previous company
        frm.set_value('department', null);
    }
});