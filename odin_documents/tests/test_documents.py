import re

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged("post_install", "-at_install")
class TestDocuments(AccountTestInvoicingCommon):
    """Every document renders from the record it belongs to, on the company's
    letterhead with its terms, and shows only where it applies."""

    @classmethod
    @AccountTestInvoicingCommon.setup_country("ke")
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        # On a copy of the live database (odin-test-modules.sh MODE=copy) the
        # live company already has the name the documents are checked with;
        # renamed for the tests, and back when they are rolled back.
        cls.env["res.company"].sudo().search([("name", "=", "Rinz Products Limited")]).name = \
            "Rinz Products Limited (live)"
        # The invoicing test user also quotes, keeps HR records and raises requisitions here.
        cls.env.user.group_ids += (cls.env.ref("sales_team.group_sale_manager") | cls.env.ref("hr.group_hr_manager")
                                   | cls.env.ref("purchase_request.group_purchase_request_manager"))
        cls.company.write({
            "name": "Rinz Products Limited", "doc_short_name": "RINZ", "vat": "P052112729P",
            "street": "Warehouse 4, Road C", "city": "Nairobi", "zip": "P.O. Box 43117-00100",
            "phone": "+254 720 786 679", "email": "info@example.com",
            "doc_mpesa_paybill": "982800", "doc_mpesa_account": "110110", "doc_brand": "RINZ",
        })
        cls.usd = cls.setup_other_currency("USD", rates=[("2026-01-01", 1 / 125.0)])
        # As the company's own bank details, made with sudo: who may create bank
        # accounts differs between databases (OCA account_payment_order keeps
        # it to its Payments group), and the documents only print them.
        bank = cls.env["res.bank"].sudo().create({"name": "Prime Bank Limited", "bic": "PRIEKENX",
                                                  "street": "Riverside Drive"})
        Account = cls.env["res.partner.bank"].sudo()
        # Trusted ("Send Money"), as Odoo 19 requires before an invoice naming them is posted.
        Account.create({"acc_number": "3000184558", "partner_id": cls.company.partner_id.id, "bank_id": bank.id,
                        "currency_id": cls.company.currency_id.id, "allow_out_payment": True})
        Account.create({"acc_number": "3001232272", "partner_id": cls.company.partner_id.id, "bank_id": bank.id,
                        "currency_id": cls.usd.id, "allow_out_payment": True})
        kenya, rwanda = cls.env.ref("base.ke"), cls.env.ref("base.rw")
        cls.partner_a.write({"country_id": kenya.id, "city": "Nairobi", "vat": "P000000001A"})
        cls.r4 = cls.env["res.partner"].create({
            "name": "R4 Distributors Limited", "is_company": True, "country_id": rwanda.id, "city": "Kigali",
            "street": "Kubaho Plaza", "vat": "157041913", "ref": "EXP/03/2022"})
        cls.product_a.write({
            "name": "Rich Pearl Handwash 500 Ml", "default_code": "FIN-PAK-095", "is_storable": True,
            "hs_code": "34013000", "country_of_origin": kenya.id, "doc_kebs_permit": "SM#56791",
            "doc_pack_size": "0.5 L", "doc_net_weight": 0.5, "weight": 0.56, "doc_carton_qty": 12,
            "barcode": "2000000000008"})  # not a live one: the tests also run on a copy of the live database
        cls.warehouse = cls.env["stock.warehouse"].search([("company_id", "=", cls.company.id)], limit=1)
        cls.Report = cls.env["ir.actions.report"]

    # ------------------------------------------------------------ helpers
    def render(self, xmlid, records):
        html, _kind = self.Report._render_qweb_html(f"odin_documents.{xmlid}", records.ids)
        return html.decode()

    def report(self, xmlid):
        return self.env.ref(f"odin_documents.{xmlid}")

    def invoice(self, partner, lines, move_type="out_invoice", currency=None, post=True):
        move = self.env["account.move"].create({
            "move_type": move_type, "partner_id": partner.id, "invoice_date": "2026-11-02",
            "currency_id": (currency or self.company.currency_id).id,
            "invoice_line_ids": [Command.create(vals) for vals in lines]})
        if post:
            move.action_post()
        return move

    def local_invoice(self, **kwargs):
        return self.invoice(self.partner_a, [{"product_id": self.product_a.id, "quantity": 10, "price_unit": 199.0}],
                            **kwargs)

    def export_invoice(self, currency=None, post=False):
        return self.invoice(self.r4, [
            {"product_id": self.product_a.id, "quantity": 120, "price_unit": 130.0, "tax_ids": [Command.clear()]},
            {"name": "Export packaging and EAC certificate", "quantity": 1, "price_unit": 34900.0,
             "tax_ids": [Command.clear()]},
        ], currency=currency, post=post)

    def picking(self, picking_type, partner, qty=24, **vals):
        return self.env["stock.picking"].create({
            "picking_type_id": picking_type.id, "partner_id": partner.id if partner else False,
            "location_id": picking_type.default_location_src_id.id,
            "location_dest_id": picking_type.default_location_dest_id.id, **vals,
            "move_ids": [Command.create({
                "product_id": self.product_a.id, "product_uom_qty": qty, "product_uom": self.product_a.uom_id.id,
                "location_id": picking_type.default_location_src_id.id,
                "location_dest_id": picking_type.default_location_dest_id.id})],
        })

    # ------------------------------------------------------------ the app
    def test_seventeen_documents_each_with_its_report_and_records(self):
        types = self.env["odin.document.type"].search([])
        self.assertEqual(len(types), 17)
        self.assertFalse(types.filtered(lambda t: not t.report_id), "every document prints with its own report")
        self.assertEqual(set(types.mapped("area")), {"sales", "export", "purchases", "stock", "internal"})
        self.local_invoice()
        invoices = types.filtered(lambda t: t.code == "sales_invoice")
        self.assertGreaterEqual(invoices.record_count, 1)
        for doc in types:
            action = doc.action_open_records()
            self.assertIn(action["type"], ("ir.actions.act_window", "ir.actions.server"), doc.name)

    def test_terms_print_with_the_company_name(self):
        terms = self.env["odin.document.type"]._get("sales_invoice")._terms_for(self.company)
        self.assertIn("Title to goods remains with <strong>Rinz Products Limited</strong>", str(terms))
        self.assertNotIn("{company}", str(terms))

    # ------------------------------------------------------------ print menus
    def test_print_menus_offer_the_companys_documents_not_odoos(self):
        reports = {a["id"] for a in self.env["ir.actions.actions"].get_bindings("account.move").get("report", [])}
        self.assertIn(self.report("action_report_sales_invoice").id, reports)
        self.assertNotIn(self.env.ref("account.account_invoices").id, reports)
        self.company.doc_replace_standard = False
        reports = {a["id"] for a in self.env["ir.actions.actions"].get_bindings("account.move").get("report", [])}
        self.assertIn(self.env.ref("account.account_invoices").id, reports, "switched off: Odoo's own come back")

    def test_each_document_shows_only_on_its_records(self):
        invoice_reports = self.report("action_report_sales_invoice") | self.report("action_report_commercial_invoice") \
            | self.report("action_report_credit_note")
        valid = invoice_reports.get_valid_action_reports("account.move", self.export_invoice().ids)
        self.assertEqual(valid, [self.report("action_report_commercial_invoice").id])
        valid = invoice_reports.get_valid_action_reports("account.move", self.local_invoice().ids)
        self.assertEqual(valid, [self.report("action_report_sales_invoice").id])
        out = self.picking(self.warehouse.out_type_id, self.partner_a)
        export_out = self.picking(self.warehouse.out_type_id, self.r4)
        receipt = self.picking(self.warehouse.in_type_id, self.partner_b)
        picking_reports = self.Report.browse([self.report(x).id for x in (
            "action_report_delivery_note", "action_report_export_packing_list", "action_report_grn",
            "action_report_goods_return_note", "action_report_replacement_note", "action_report_transfer_form")])
        names = lambda ids: set(self.Report.browse(ids).mapped("name"))
        self.assertEqual(names(picking_reports.get_valid_action_reports("stock.picking", out.ids)), {"Delivery Note"})
        self.assertEqual(names(picking_reports.get_valid_action_reports("stock.picking", export_out.ids)),
                         {"Delivery Note", "Export Packing List"})
        self.assertEqual(names(picking_reports.get_valid_action_reports("stock.picking", receipt.ids)),
                         {"Goods Received Note"})

    def test_send_and_print_uses_the_document_for_the_invoice(self):
        Send = self.env["account.move.send"]
        self.assertEqual(Send._get_default_pdf_report_id(self.local_invoice()), self.report("action_report_sales_invoice"))
        self.assertEqual(Send._get_default_pdf_report_id(self.export_invoice(post=True)),
                         self.report("action_report_commercial_invoice"))
        refund = self.invoice(self.partner_a, [{"product_id": self.product_a.id, "quantity": 1, "price_unit": 199.0}],
                              move_type="out_refund")
        self.assertEqual(Send._get_default_pdf_report_id(refund), self.report("action_report_credit_note"))
        self.company.doc_replace_standard = False
        self.assertEqual(Send._get_default_pdf_report_id(self.local_invoice()), self.env.ref("account.account_invoices"))

    def test_emails_attach_the_companys_documents(self):
        template = self.env.ref("sale.email_template_edi_sale")
        self.assertIn(self.report("action_report_estimate"), template.report_template_ids)
        self.assertNotIn(self.env.ref("sale.action_report_saleorder"), template.report_template_ids)
        po_template = self.env.ref("purchase.email_template_edi_purchase_done")
        self.assertIn(self.report("action_report_purchase_order"), po_template.report_template_ids)

    # ------------------------------------------------------------ sales
    def test_sales_invoice_on_the_letterhead_with_payment_details(self):
        html = self.render("action_report_sales_invoice", self.local_invoice())
        for text in ("RINZ PRODUCTS LIMITED", "KRA PIN: P052112729P", "Invoice", "982800", "110110",
                     "3000184558", "PRIEKENX", "Amount in words", "Title to goods remains with"):
            self.assertIn(text, html)
        self.assertNotIn("3001232272", html, "a KES invoice lists the KES account, not the USD one")

    def meta(self, html, label):
        """What the document prints against a label in its header, or None."""
        match = re.search(r"<th>%s</th>\s*<td>(.*?)</td>" % re.escape(label), html, re.S)
        return match and match[1].strip()

    def test_an_invoice_signed_in_quickbooks_prints_that_number_and_its_cu_number(self):
        invoice = self.local_invoice()
        html = self.render("action_report_sales_invoice", invoice)
        self.assertEqual(self.meta(html, "Invoice no."), invoice.name, "Odoo's number when no other")
        self.assertIsNone(self.meta(html, "CU invoice no."))
        self.assertIsNone(self.meta(html, "Our ref."))
        invoice.write({"doc_tax_invoice_no": "5400", "doc_cu_invoice_no": "KRACU0100012345/77", "ref": "5400"})
        html = self.render("action_report_sales_invoice", invoice)
        self.assertEqual(self.meta(html, "Invoice no."), "5400")
        self.assertEqual(self.meta(html, "CU invoice no."), "KRACU0100012345/77")
        self.assertEqual(self.meta(html, "Our ref."), invoice.name)
        self.assertIsNone(self.meta(html, "Order no."), "the number is printed once, as the invoice number")
        self.assertIn("KRA PIN: P052112729P", html)
        self.assertIn("PIN / Tax ID: P000000001A", html, "the customer's PIN")
        refund = invoice._reverse_moves([{"invoice_date": "2026-11-03"}])
        refund.write({"doc_tax_invoice_no": "CN-88", "doc_cu_invoice_no": "KRACU0100012399/78"})
        refund.action_post()
        html = self.render("action_report_credit_note", refund)
        self.assertEqual(self.meta(html, "Credit note no."), "CN-88")
        self.assertEqual(self.meta(html, "CU invoice no."), "KRACU0100012399/78")
        self.assertEqual(self.meta(html, "Against invoice"), "5400")
        self.assertEqual(refund.name, "CN-88", "posted with its tax invoice number: numbered with it")
        self.assertIsNone(self.meta(html, "Our ref."), "one number: no other reference")

    # ------------------------------------------------------------ the Band invoice
    def band(self, html, cell):
        """What one cell of the Band's header prints: from, logo or to."""
        match = re.search(r'class="o_odoc_band_%s">(.*?)</td>' % cell, html, re.S)
        return match and re.sub(r"\s+", " ", match[1])

    def test_band_invoice_prints_the_terms_and_cu_number_under_the_pin(self):
        terms = self.env.ref("account.account_payment_term_30days")
        invoice = self.local_invoice(post=False)
        invoice.invoice_payment_term_id = terms
        invoice.action_post()
        invoice.write({"doc_tax_invoice_no": "5400", "doc_cu_invoice_no": "KRACU0100012345/77"})
        Invoice = self.report("action_report_sales_invoice")
        self.assertEqual(Invoice.get_paperformat(), self.env.ref("odin_documents.paperformat_portrait"),
                         "letterhead until the company chooses the band")
        self.company.doc_invoice_style = "band"
        self.assertEqual(Invoice.get_paperformat(), self.env.ref("odin_documents.paperformat_band"),
                         "edge to edge, so the band reaches the page's edges")
        html = self.render("action_report_sales_invoice", invoice)
        mine = self.band(html, "from")
        self.assertIn("Rinz Products Limited", mine)
        self.assertIn("Tax ID: P052112729P", mine)
        self.assertIn(f"Payment terms: <strong>{terms.name}</strong>", mine)
        self.assertIn("CU invoice no.: <strong>KRACU0100012345/77</strong>", mine)
        if self.company.logo:
            self.assertIn("<img", self.band(html, "logo"), "the logo in the middle")
        theirs = self.band(html, "to")
        self.assertIn(self.partner_a.display_name, theirs)
        self.assertIn("Tax ID: P000000001A", theirs)
        self.assertRegex(html, r"Invoice\s+5400\s*</h2>", "the tax invoice's number is the invoice's")
        self.assertIn(invoice.name, html, "Odoo's number as our reference")
        self.assertIn("background: #B1A58E", html, "the heading and total in the accent colour")
        self.assertRegex(html, r'class="o_odoc_b_first">Description</th>\s*<th class="o_odoc_b_sku">Barcode</th>',
                         "the barcode in its own column, after the description")
        self.assertRegex(html, r'class="o_odoc_b_sku">2000000000008</td>',
                         "the number the supermarket matches the line by")
        self.assertNotIn(">SKU</th>", html, "no SKU (Internal Reference) column on the invoice")
        for text in ("SUB TOTAL", "982800", "110110", "3000184558", "Title to goods remains with",
                     f"Payment terms: {terms.name}"):
            self.assertIn(text, html)
        self.assertNotIn("3001232272", html, "a KES invoice lists the KES account, not the USD one")

        invoice.doc_cu_invoice_no = False
        self.assertNotIn("CU invoice no.", self.band(self.render("action_report_sales_invoice", invoice), "from"),
                         "no CU number yet: nothing printed for it")
        self.company.doc_accent_color = "#1F4E79"
        self.assertIn("background: #1F4E79", self.render("action_report_sales_invoice", invoice))
        with self.assertRaises(ValidationError):
            self.company.doc_accent_color = "red; background: url(x)"

        self.company.doc_invoice_style = "letterhead"
        html = self.render("action_report_sales_invoice", invoice)
        self.assertNotIn("o_odoc_band", html)
        self.assertIn("KRA PIN: P052112729P", html)

    def test_an_invoice_with_a_tax_invoice_number_is_posted_under_it(self):
        invoice = self.local_invoice(post=False)
        invoice.doc_tax_invoice_no = "5409"
        invoice.action_post()
        self.assertEqual((invoice.name, invoice.payment_reference), ("5409", "5409"), "QuickBooks's number, not Odoo's")
        html = self.render("action_report_sales_invoice", invoice)
        self.assertEqual(self.meta(html, "Invoice no."), "5409")
        self.assertIsNone(self.meta(html, "Our ref."), "one number: no other reference")
        second = self.local_invoice(post=False)
        second.doc_tax_invoice_no = "5409"
        with self.assertRaisesRegex(UserError, "already the number of"):
            second.action_post()
        plain = self.local_invoice()
        self.assertNotEqual(plain.name, "5409", "without a tax invoice number, Odoo's sequence as before")
        plain.button_draft()
        plain.doc_tax_invoice_no = "5410"
        plain.action_post()
        self.assertEqual(plain.name, "5410", "posted again: numbered with it")

    def test_a_sale_signed_in_quickbooks_shows_its_number_on_the_delivery_note(self):
        order = self.env["sale.order"].create({"partner_id": self.partner_a.id, "client_order_ref": "5400",
                                               "order_line": [Command.create({"product_id": self.product_a.id,
                                                                              "product_uom_qty": 6, "price_unit": 199.0})]})
        order.action_confirm()
        invoice = order._create_invoices()
        invoice.write({"invoice_date": "2026-11-02", "doc_tax_invoice_no": "5400"})
        invoice.action_post()
        refs = order.picking_ids._doc_refs()
        self.assertEqual((refs["invoices"], refs["customer_ref"]), ("5400", ""))
        self.assertEqual(invoice._doc_order_ref(), "", "the order's reference is the invoice number")

    def test_estimate_and_pro_forma_from_a_quotation(self):
        order = self.env["sale.order"].create({"partner_id": self.partner_a.id, "order_line": [
            Command.create({"product_id": self.product_a.id, "product_uom_qty": 12, "price_unit": 199.0})]})
        estimate = self.render("action_report_estimate", order)
        self.assertIn("Estimate", estimate)
        self.assertIn("valid for <strong>7 days</strong>", estimate)
        proforma = self.render("action_report_proforma", order)
        self.assertIn("Pro Forma Invoice", proforma)
        self.assertIn("advance payment request", proforma)
        self.assertIn("982800", proforma)

    def test_credit_note_and_receipt(self):
        invoice = self.local_invoice()
        refund = self.invoice(self.partner_a, [{"product_id": self.product_a.id, "quantity": 1, "price_unit": 199.0}],
                              move_type="out_refund")
        self.assertIn("no cash refunds", self.render("action_report_credit_note", refund))
        self.env["account.payment.register"].with_context(active_model="account.move", active_ids=invoice.ids).create(
            {"payment_date": "2026-11-03"})._create_payments()
        self.assertIn(invoice.payment_state, ("paid", "in_payment"))
        self.assertTrue(self.report("action_report_sales_receipt").get_valid_action_reports("account.move", invoice.ids))
        html = self.render("action_report_sales_receipt", invoice)
        self.assertIn("Sales Receipt", html)
        self.assertIn("PAID", html)
        self.assertIn("03/11/2026", html, "the date it was paid")

    # ------------------------------------------------------------ export
    def test_commercial_invoice_in_both_currencies_at_the_cbk_rate(self):
        invoice = self.export_invoice()
        self.assertTrue(invoice.doc_is_export)
        self.assertEqual(invoice.doc_foreign_currency_id, self.usd)
        self.assertAlmostEqual(invoice.doc_exchange_rate, 125.0, places=4)
        self.assertEqual(invoice._doc_two_currencies(130.0), (130.0, 1.04))
        html = self.render("action_report_commercial_invoice", invoice)
        for text in ("Commercial Invoice", "1 USD = 125 KES", "SM#56791", "34013000", "R4 DISTRIBUTORS LIMITED",
                     "EXP/03/2022", "157041913", "15,600.00", "124.80", "404.00", "3001232272", "PRIEKENX",
                     "Telegraphic Transfer"):
            self.assertIn(text, html)
        self.assertIn("60", html, "net weight: 120 x 0.5 kg")

    def test_band_commercial_invoice_keeps_every_field(self):
        invoice = self.export_invoice()
        Report = self.report("action_report_commercial_invoice")
        self.assertEqual(Report.get_paperformat(), self.env.ref("odin_documents.paperformat_landscape"))
        self.company.doc_invoice_style = "band"
        self.assertEqual(Report.get_paperformat(), self.env.ref("odin_documents.paperformat_band_landscape"),
                         "landscape, as the letterhead's, edge to edge")
        html = self.render("action_report_commercial_invoice", invoice)
        self.assertIn("o_odoc_band", html)
        self.assertIn("Tax ID: P052112729P", self.band(html, "from"))
        self.assertIn("Tax ID: 157041913", self.band(html, "to"), "the buyer and its tax ID on the right")
        for text in ("Commercial Invoice", "1 USD = 125 KES", "SM#56791", "34013000", "R4 DISTRIBUTORS LIMITED",
                     "EXP/03/2022", "157041913", "15,600.00", "124.80", "404.00", "3001232272", "PRIEKENX",
                     "Telegraphic Transfer", "KEBS permit", "HS code", "Brand", "Pack", "Origin",
                     "Unit price USD", "Value USD", "Country of origin", "Country of supply", "Export for",
                     "Delivery note no.", "Customer order no.", "Conditions of sale", "Total no. &amp; kind",
                     "Description of goods", "Total qty", "Net weight", "Gross weight", "Freight charges",
                     "Exchange rate", "BASE AMOUNT", "Amount in words", "Authorised by", "Company stamp"):
            self.assertIn(text, html)

    def test_band_grn_with_the_suppliers_references_and_three_signatures(self):
        receipt = self.picking(self.warehouse.in_type_id, self.partner_b, doc_supplier_ref="DN-7781",
                               doc_vehicle="KCB 456C")
        self.company.doc_invoice_style = "band"
        self.assertEqual(self.report("action_report_grn").get_paperformat(),
                         self.env.ref("odin_documents.paperformat_band"))
        html = self.render("action_report_grn", receipt)
        self.assertRegex(html, r"Goods Received Note\s+%s\s*</h2>" % re.escape(receipt.name))
        self.assertIn(self.partner_b.display_name, self.band(html, "to"), "the supplier on the right")
        self.assertRegex(html, r'class="o_odoc_b_sku">FIN-PAK-095</td>')
        for text in ("DN-7781", "KCB 456C", "Date received", "Ordered", "Received", "Remarks",
                     "Received by (stores)", "Inspected by (quality)", "Delivered by (supplier)",
                     "Not yet validated in Odoo"):
            self.assertIn(text, html)
        self.assertNotRegex(html, r"\d{2}/\d{2}/\d{4}\s+\d{1,2}:\d{2}", "the date, no time")
        self.company.doc_invoice_style = "letterhead"
        self.assertNotIn("o_odoc_band", self.render("action_report_grn", receipt))

    def test_the_rate_can_be_typed_over_inline(self):
        invoice = self.export_invoice()
        invoice.doc_exchange_rate = 130.0
        self.assertEqual(invoice.doc_exchange_rate, 130.0, "an agreed rate stays")
        self.assertEqual(invoice._doc_two_currencies(130.0), (130.0, 1.0))
        self.assertIn("1 USD = 130 KES", self.render("action_report_commercial_invoice", invoice))

    def test_a_usd_invoice_takes_the_typed_rate_into_its_accounts(self):
        invoice = self.export_invoice(currency=self.usd)
        self.assertAlmostEqual(invoice.doc_exchange_rate, 125.0, places=4)
        invoice.doc_exchange_rate = 120.0
        self.assertAlmostEqual(invoice.invoice_currency_rate, 1 / 120.0, places=8)
        self.assertEqual(invoice._doc_two_currencies(10.0), (1200.0, 10.0))

    def test_export_packing_list_counts_cartons_and_weights(self):
        delivery = self.picking(self.warehouse.out_type_id, self.r4, qty=24, doc_pallets=1, doc_cbm=0.8)
        self.assertTrue(delivery.doc_is_export)
        totals = delivery._doc_totals()
        self.assertEqual((totals["cartons"], totals["net"], round(totals["gross"], 2)), (2, 12.0, 13.44))
        html = self.render("action_report_export_packing_list", delivery)
        for text in ("Export Packing List", "34013000", "13.44", "0.8 CBM", "customs authorities"):
            self.assertIn(text, html)

    def test_packing_follows_the_product_and_keeps_what_is_typed(self):
        delivery = self.picking(self.warehouse.out_type_id, self.r4, qty=30)
        move = delivery.move_ids
        self.assertEqual((move.doc_cartons, move.doc_net_weight), (3, 15.0), "30 / 12 per carton, rounded up")
        move.doc_cartons = 4
        move.doc_pallet = "1"
        move.doc_gross_weight = 18.2
        self.product_a.doc_net_weight = 0.6
        self.assertEqual((move.doc_cartons, move.doc_gross_weight), (4, 18.2), "what was typed stays")
        self.assertAlmostEqual(move.doc_net_weight, 18.0, msg="what was not typed follows the product")
        move.doc_cartons = 0
        self.assertEqual(move.doc_cartons, 3, "0 goes back to the product's figure")
        move.doc_net_weight = 18.0  # the product's own figure: not kept as typed
        self.assertFalse(move.doc_net_typed)
        self.assertEqual((delivery.doc_total_cartons, round(delivery.doc_total_gross, 2)), (3, 18.2))
        self.assertFalse(delivery.doc_packing_warning)
        html = self.render("action_report_export_packing_list", delivery)
        self.assertIn("18.2", html)
        self.assertIn("0.5 L", html)

    def test_packing_says_which_products_lack_data(self):
        bare = self.env["product.product"].create({"name": "Bleach 20 Litre", "is_storable": True})
        delivery = self.picking(self.warehouse.out_type_id, self.r4)
        delivery.move_ids = [Command.create({
            "product_id": bare.id, "product_uom_qty": 2, "product_uom": bare.uom_id.id,
            "location_id": delivery.location_id.id, "location_dest_id": delivery.location_dest_id.id})]
        self.assertIn("Bleach 20 Litre", delivery.doc_packing_warning)
        self.assertNotIn(self.product_a.name, delivery.doc_packing_warning)
        self.assertEqual(bare._doc_pack_size(), "20 L", "read from the name")
        self.assertIn(bare.product_tmpl_id, self.env["product.template"].search(
            delivery.action_doc_open_products()["domain"]))

    def test_print_buttons_print_the_document_for_the_record(self):
        delivery = self.picking(self.warehouse.out_type_id, self.r4)
        action = delivery.with_context(doc_code="export_packing_list").action_doc_print()
        self.assertEqual(action["report_name"], "odin_documents.report_export_packing_list")
        self.assertFalse(self.company.external_report_layout_id)
        self.assertEqual(self.local_invoice().action_print_pdf().get("report_name"), "odin_documents.report_sales_invoice",
                         "the invoice's own Print prints the company's invoice, without Odoo's layout wizard first")
        with self.assertRaises(UserError):
            delivery.with_context(doc_code="nothing").action_doc_print()

    # ------------------------------------------------------------ stock and purchases
    def test_stock_documents(self):
        delivery = self.picking(self.warehouse.out_type_id, self.partner_a)
        html = self.render("action_report_delivery_note", delivery)
        self.assertIn("Delivery Note", html)
        self.assertIn("We are authorised to accept goods on behalf of the buyer", html)
        receipt = self.picking(self.warehouse.in_type_id, self.partner_b, doc_supplier_ref="DN-7781")
        html = self.render("action_report_grn", receipt)
        self.assertIn("Goods Received Note", html)
        self.assertIn("DN-7781", html)
        back = self.picking(self.warehouse.out_type_id, self.partner_b, qty=2, return_id=receipt.id, doc_reason="Leaking")
        html = self.render("action_report_goods_return_note", back)
        self.assertIn("Goods Return Note", html)
        self.assertIn("Leaking", html)
        self.assertIn(receipt.name, html, "against the GRN")
        returned = self.picking(self.warehouse.in_type_id, self.partner_a, qty=1, return_id=delivery.id)
        self.assertIn("Goods Replacement Note", self.render("action_report_replacement_note", returned))
        transfer = self.picking(self.warehouse.int_type_id, False, qty=5)
        self.assertIn("Transfer Form", self.render("action_report_transfer_form", transfer))

    def test_band_delivery_note_dated_without_a_time_and_with_its_terms(self):
        delivery = self.picking(self.warehouse.out_type_id, self.partner_a, doc_vehicle="KDA 123B")
        Note = self.report("action_report_delivery_note")
        self.assertEqual(Note.get_paperformat(), self.env.ref("odin_documents.paperformat_portrait"))
        self.company.doc_invoice_style = "band"
        self.assertEqual(Note.get_paperformat(), self.env.ref("odin_documents.paperformat_band"))
        html = self.render("action_report_delivery_note", delivery)
        self.assertRegex(html, r"Delivery Note\s+%s\s*</h2>" % re.escape(delivery.name))
        self.assertIn("Tax ID: P052112729P", self.band(html, "from"))
        self.assertIn(self.partner_a.display_name, self.band(html, "to"), "where the goods go")
        self.assertIn(delivery._doc_date(delivery.scheduled_date), html)
        self.assertNotRegex(html, r"\d{2}/\d{2}/\d{4}\s+\d{1,2}:\d{2}", "the date, no time")
        self.assertNotIn("HS Code", html)
        self.assertNotIn("HS code", html)
        for text in ("Terms of Delivery", "checking quantities", "KDA 123B",
                     "Received for the buyer", "Buyer's company stamp", "Total delivered",
                     "We are authorised to accept goods on behalf of the buyer"):
            self.assertIn(text, html)
        self.assertNotIn("Delivered by", html, "only the buyer signs")
        self.assertNotIn("o_odoc_b_sku", html, "no SKU or barcode column on the delivery note")
        self.company.doc_invoice_style = "letterhead"
        self.assertNotIn("o_odoc_band", self.render("action_report_delivery_note", delivery))

    def test_odoos_print_on_a_transfer_gives_way_to_its_document(self):
        Slip = self.env.ref("stock.action_report_delivery")
        delivery = self.picking(self.warehouse.out_type_id, self.partner_a)
        self.assertTrue(delivery.doc_replace_standard, "Odoo's Print button is hidden")
        self.assertEqual(Slip.report_action(delivery)["report_name"], "odin_documents.report_delivery_note")
        receipt = self.picking(self.warehouse.in_type_id, self.partner_b)
        self.assertEqual(Slip.report_action(receipt)["report_name"], "odin_documents.report_grn")
        self.company.doc_replace_standard = False
        self.assertFalse(delivery.doc_replace_standard)
        self.assertEqual(Slip.report_action(delivery, config=False)["report_name"], "stock.report_deliveryslip",
                         "switched off: Odoo's own")

    def test_a_storekeeper_prints_the_delivery_note_of_a_sale(self):
        order = self.env["sale.order"].create({"partner_id": self.partner_a.id, "client_order_ref": "LPO-77",
                                               "order_line": [Command.create({"product_id": self.product_a.id,
                                                                              "product_uom_qty": 6, "price_unit": 199.0})]})
        order.action_confirm()
        storekeeper = new_test_user(self.env, "doc_storekeeper", groups="stock.group_stock_user")
        html, _kind = self.Report.with_user(storekeeper)._render_qweb_html(
            "odin_documents.action_report_delivery_note", order.picking_ids.ids)
        self.assertIn("LPO-77", html.decode(), "the customer's order number, without sales rights")
        self.assertIn(order.name, html.decode())

    def test_a_delivery_note_carries_its_invoices_number(self):
        order = self.env["sale.order"].create({"partner_id": self.partner_a.id, "order_line": [
            Command.create({"product_id": self.product_a.id, "product_uom_qty": 6, "price_unit": 199.0})]})
        order.action_confirm()
        delivery = order.picking_ids
        self.assertEqual(delivery._doc_number(), delivery.name, "not invoiced yet: the transfer's own number")
        self.env["stock.quant"]._update_available_quantity(self.product_a, self.warehouse.lot_stock_id, 6)
        delivery.action_assign()
        delivery.move_ids.write({"quantity": 6, "picked": True})
        delivery.button_validate()
        invoice = order._create_invoices()
        invoice.write({"invoice_date": "2026-11-02", "doc_tax_invoice_no": "89403"})
        invoice.action_post()
        self.assertEqual(invoice.name, "89403")
        self.assertEqual(delivery._doc_number(), "89403", "the delivery note carries the invoice's number")
        self.assertEqual(invoice._doc_delivery_numbers(), "89403")
        self.assertEqual(self.meta(self.render("action_report_sales_invoice", invoice), "Delivery note"), "89403")
        html = self.render("action_report_delivery_note", delivery)
        self.assertEqual(self.meta(html, "Delivery no."), "89403")
        self.assertEqual(self.meta(html, "Our ref."), delivery.name, "the transfer's own number as our reference")
        self.assertIsNone(self.meta(html, "Invoice no."), "one number, printed once")

        self.company.doc_invoice_style = "band"
        html = self.render("action_report_delivery_note", delivery)
        self.assertRegex(html, r"Delivery Note\s+89403\s*</h2>")
        self.assertIn(delivery.name, html)
        self.assertIn("89403", self.render("action_report_sales_invoice", invoice))
        self.assertEqual(dict(invoice._doc_band_meta())["Delivery note"], "89403", "on the Band invoice too")

    def test_count_sheet_is_one_document_for_the_lines_counted(self):
        Quant = self.env["stock.quant"]
        Quant._update_available_quantity(self.product_a, self.warehouse.lot_stock_id, 50)
        quants = Quant.search([("product_id", "=", self.product_a.id), ("location_id", "=", self.warehouse.lot_stock_id.id)])
        quants.inventory_quantity = 48
        html = self.render("action_report_stock_count", quants)
        self.assertIn("Stock Sheet - Physical Count", html)
        self.assertIn("-2", html, "the variance")
        before = self.env["odin.document.log"].search_count([])
        self.Report._render_qweb_pdf("odin_documents.action_report_stock_count", quants.ids)
        self.assertEqual(self.env["odin.document.log"].search_count([]), before + 1, "one sheet, one entry")

    def test_rfq_purchase_order_and_requisition(self):
        order = self.env["purchase.order"].create({"partner_id": self.partner_b.id, "order_line": [
            Command.create({"product_id": self.product_a.id, "product_qty": 10, "price_unit": 50.0})]})
        self.assertFalse(self.company.external_report_layout_id)
        self.assertEqual(order.print_quotation().get("report_name"), "odin_documents.report_rfq",
                         "Print RFQ prints the company's RFQ, without asking to choose Odoo's layout first")
        self.assertIn("Request for Quotation", self.render("action_report_rfq", order))
        order.button_confirm()
        standard = self.env.ref("purchase.action_report_purchase_order")
        arch = order.get_views([(False, "form")])["views"]["form"]["arch"]
        self.assertNotIn(f'name="{standard.id}"', arch, "no button opens Odoo's purchase order report directly")
        self.assertIn('name="action_print_purchase_order"', arch)
        self.assertEqual(order.action_print_purchase_order().get("report_name"), "odin_documents.report_purchase_order",
                         "Print on a confirmed order prints the company's purchase order")
        self.company.doc_replace_standard = False
        self.assertNotEqual(order.action_print_purchase_order().get("report_name"),
                            "odin_documents.report_purchase_order", "with the setting off, Odoo's own")
        self.company.doc_replace_standard = True
        html = self.render("action_report_purchase_order", order)
        self.assertIn("Purchase Order", html)
        self.assertIn("binding contract", html)
        department = self.env["hr.department"].create({"name": "Production", "doc_code": "PRD"})
        self.env["hr.employee"].create({"name": "Requester", "user_id": self.env.user.id, "department_id": department.id})
        request = self.env["purchase.request"].create({"requested_by": self.env.user.id, "line_ids": [
            Command.create({"product_id": self.product_a.id, "product_qty": 4, "product_uom_id": self.product_a.uom_id.id})]})
        html = self.render("action_report_requisition", request)
        self.assertIn("Requisition Form", html)
        self.assertIn("Production", html)

    # ------------------------------------------------------------ memo
    def test_memo_is_numbered_locked_and_acknowledged(self):
        department = self.env["hr.department"].create({"name": "Human Resources", "doc_code": "HR"})
        memo = self.env["odin.document.memo"].create({
            "department_id": department.id, "subject": "Staff meeting", "body": "<p>Friday 10am.</p>",
            "needs_acknowledgement": True, "date": fields.Date.to_date("2026-11-11")})
        reader = new_test_user(self.env, "memo_reader", groups="base.group_user")
        with self.assertRaises(UserError):
            memo.with_user(reader).action_issue()
        memo.action_issue()
        self.assertRegex(memo.name, r"^RINZ/MEMO/HR/2026/\d{3}$")
        with self.assertRaises(UserError):
            memo.subject = "Changed"
        with self.assertRaises(UserError):
            memo.unlink()
        memo.with_user(reader).action_acknowledge()
        self.assertTrue(memo.with_user(reader).acknowledged)
        html = self.render("action_report_memo", memo)
        self.assertIn("Staff meeting", html)
        self.assertIn(memo.name, html)
        self.assertIn("Acknowledgement of receipt", html)

    # ------------------------------------------------------------ the register
    def test_printing_registers_the_document(self):
        invoice = self.local_invoice()
        self.Report._render_qweb_pdf("odin_documents.action_report_sales_invoice", invoice.ids)
        log = self.env["odin.document.log"].search([("res_model", "=", "account.move"), ("res_id", "=", invoice.id)])
        self.assertEqual(len(log), 1)
        self.assertEqual((log.doc_type_id.code, log.partner_id, log.amount),
                         ("sales_invoice", invoice.partner_id, invoice.amount_total))
        self.assertTrue(re.search(r"INV", log.name or ""))
