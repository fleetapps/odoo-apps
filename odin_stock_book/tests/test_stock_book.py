from datetime import timedelta

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestStockBook(TransactionCase):

    # The customers and suppliers the tests name. A line finds its partner by
    # name, so a live contact of the same name would be found instead.
    PARTNER_NAMES = (
        "A", "B", "C", "X", "Carrefour Test", "Chandarana Ngara", "First Time Supplier", "Highridge", "Naivas",
        "Naivas Test", "Naivas Limited", "New Shop Ltd", "Other Supplier", "Prime Cartons", "Quickmart",
        "Safepak", "Safepak Limited", "Should Not Print", "Someone Else", "Walk-in", "Zebra Mine", "Zebra Secret",
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env.user.group_ids += cls.env.ref("odin_stock_book.group_stock_book_supervisor")
        cls.wh = cls.env["stock.warehouse"].search([("company_id", "=", cls.env.company.id)], limit=1)
        cls.stock = cls.wh.lot_stock_id
        cls._set_aside_live_data()
        # What is already in the store, before the tests' own stock.
        cls.live_stock_value = cls.env["odin.stock.book"]._stock_value(cls.wh)
        unit = cls.env.ref("uom.product_uom_unit")
        litre = cls.env.ref("uom.product_uom_litre")
        categ = cls.env["product.category"].create({"name": "Finished Goods / Handwash", "property_cost_method": "fifo"})
        P = cls.env["product.product"]
        def make(name, code, uom, cost=1.0):
            return P.create({"name": name, "default_code": code, "is_storable": True, "type": "consu",
                             "uom_id": uom.id, "categ_id": categ.id, "standard_price": cost})
        cls.fg = make("Aqua Blue Handwash 500 Ml", "FIN-PAK-002", unit, 75)
        cls.bulk = make("Aqua Blue Handwash (Bulk)", "FIN-BULK-001", litre, 53)
        cls.bottle = make("500 Ml Handwash Round", "PAK-BOT-014", unit, 15)
        cls.carton = make("Type G - Hand Wash 500Mlx12", "PAK-CAR-007", unit, 33)
        cls.sticker = make("Stickers 12 ups", "PAK-LAB-237", unit, 1)
        cls.bom = cls.env["mrp.bom"].create({
            "product_tmpl_id": cls.fg.product_tmpl_id.id, "product_qty": 12, "product_uom_id": unit.id,
            "consumption": "warning",
            "bom_line_ids": [
                Command.create({"product_id": cls.bulk.id, "product_qty": 6, "product_uom_id": litre.id}),
                Command.create({"product_id": cls.bottle.id, "product_qty": 12, "product_uom_id": unit.id}),
                Command.create({"product_id": cls.carton.id, "product_qty": 1, "product_uom_id": unit.id}),
                Command.create({"product_id": cls.sticker.id, "product_qty": 2, "product_uom_id": unit.id}),
            ]})
        Quant = cls.env["stock.quant"]
        for product, qty in [(cls.fg, 100), (cls.bulk, 500), (cls.bottle, 1000), (cls.carton, 50), (cls.sticker, 400)]:
            Quant._update_available_quantity(product, cls.stock, qty)
        cls.Line = cls.env["odin.stock.line"]
        cls.Book = cls.env["odin.stock.book"]

    @classmethod
    def _set_aside_live_data(cls):
        """The tests' own world on a copy of a live database, as
        tools/odin-test-modules.sh MODE=copy makes: the company's settings
        that the tests rely on, and its items, namesake contacts, counts not
        yet applied and imported orders set aside, so that the book's
        searches and totals meet what the tests make. All of it is rolled
        back with the tests. On a new database there is nothing to set aside."""
        env = cls.env
        # Off until a test turns it on, as on a new database.
        env.company.odin_sale_needs_invoice = False
        # The book looks items up by code or name ("aqua 500", a pasted row)
        # among all of them: the live ones would match too.
        env["product.product"].search([("is_storable", "=", True)]).product_tmpl_id.active = False
        names = cls.PARTNER_NAMES
        domain = ["|"] * (len(names) - 1) + [("name", "=ilike", name) for name in names]
        namesakes = env["res.partner"].search(domain)
        (namesakes - env["res.company"].search([]).partner_id).filtered(lambda p: not p.user_ids).active = False
        # A count is applied for every item counted.
        env["stock.quant"].search([("inventory_quantity_set", "=", True)]).action_clear_inventory_quantity()
        # Bill imported orders bills every one there is.
        imported = env["odin.stock.book"]._imported_orders()
        imported.filtered("locked").button_unlock()
        imported.button_cancel()

    def onhand(self, product):
        return self.Line._available(product, self.wh)[product.id]

    def test_filling_explodes_rounds_and_posts_an_mo(self):
        line = self.Line.create({"product_id": self.fg.id, "reason": "filling", "qty_in": 230})
        comps = {c.product_id: c.qty for c in line.component_ids}
        self.assertEqual(comps[self.bulk], 115.0, "liquids exact")
        self.assertEqual(comps[self.carton], 20.0, "19.17 cartons round up to whole cartons")
        self.assertEqual(comps[self.sticker], 39.0, "38.33 stickers round up")
        self.assertEqual(line._status()[0], "ready")
        bottles = line.component_ids.filtered(lambda c: c.product_id == self.bottle)
        bottles.qty = 232  # two broke while filling
        line.action_post()
        self.assertEqual(line.state, "posted")
        self.assertEqual(line.production_id.state, "done")
        self.assertTrue(line.ref.startswith("FIL/"))
        self.assertEqual(self.onhand(self.fg), 330)
        self.assertEqual(self.onhand(self.bulk), 385)
        self.assertEqual(self.onhand(self.bottle), 768)
        self.assertEqual(self.onhand(self.carton), 30)
        self.assertEqual(line.onhand_after, 330)
        with self.assertRaises(UserError):
            line.qty_in = 10

    def test_extra_and_removed_components(self):
        line = self.Line.create({"product_id": self.fg.id, "reason": "filling", "qty_in": 12})
        line.component_ids.filtered(lambda c: c.product_id == self.sticker).unlink()
        extra = self.env["product.product"].create({"name": "Shrink wrap", "is_storable": True, "type": "consu"})
        self.env["stock.quant"]._update_available_quantity(extra, self.stock, 10)
        self.Book.book_component(line.id, product_id=extra.id, qty=2)
        line.action_post()
        self.assertEqual(self.onhand(self.sticker), 400, "removed from the line: not consumed")
        self.assertEqual(self.onhand(extra), 8, "added to the line: consumed")

    def test_short_blocks_unless_forced(self):
        line = self.Line.create({"product_id": self.fg.id, "reason": "filling", "qty_in": 1200})  # 100 cartons, 50 on hand
        key, label, tone, detail = line._status()
        self.assertEqual(key, "short")
        self.assertIn("Type G", detail, "every short item is named in the detail")
        with self.assertRaises(UserError):
            line.action_post()
        line.action_post(allow_short=True)
        self.assertEqual(self.onhand(self.carton), -50)

    def test_a_component_on_two_lines_is_short_on_what_both_take(self):
        line = self.Line.create({"product_id": self.fg.id, "reason": "filling", "qty_in": 360})  # 30 cartons, 50 on hand
        self.assertEqual(line._status()[0], "ready")
        self.Book.book_component(line.id, product_id=self.carton.id, qty=30)  # 30 more, from the same shelf
        key, label, _tone, detail = line._status()
        self.assertEqual((key, label), ("short", "Short · 1 item"))
        self.assertIn("Type G - Hand Wash 500Mlx12 (60 needed, 50 left)", detail)
        with self.assertRaises(UserError):
            line.action_post()
        self.assertEqual(self.onhand(self.carton), 50)

    def test_lines_posted_together_are_checked_together_before_any_moves(self):
        first = self.Line.create({"product_id": self.fg.id, "reason": "spoiled", "qty_out": 60})
        second = self.Line.create({"product_id": self.fg.id, "reason": "used", "qty_out": 60})
        with self.assertRaisesRegex(UserError, r"\(60 needed, 40 left\)"):
            (first | second).action_post()
        self.assertEqual((first.state, second.state, self.onhand(self.fg)), ("draft", "draft", 100),
                         "the second is refused before the first moves anything")
        refill = self.Line.create({"product_id": self.fg.id, "reason": "return", "qty_in": 20, "partner_name": "A",
                                   "date": first.date - timedelta(days=1)})
        (first | second | refill).action_post()
        self.assertEqual(self.onhand(self.fg), 0, "a return the day before lets both through, as the book projects")

    def test_sale_needs_customer_and_makes_a_delivery(self):
        line = self.Line.create({"product_id": self.fg.id, "reason": "sale", "qty_out": 24})
        self.assertEqual(line._status()[0], "need_partner")
        line.partner_name = "naivas limited"
        self.assertEqual(line.partner_name, "NAIVAS LIMITED")
        line.action_post()
        self.assertEqual(line.picking_id.state, "done")
        self.assertEqual(line.picking_id.partner_id.name, "Naivas Limited")
        self.assertEqual(self.onhand(self.fg), 76)

    def test_wrong_column_and_return_receive_scrap_correction(self):
        typed_in = self.Line.create({"product_id": self.fg.id, "reason": "sale", "qty_in": 5, "partner_name": "x"})
        self.assertEqual((typed_in.qty_in, typed_in.qty_out), (0, 5), "a sale takes the quantity in Removed")
        ret = self.Line.create({"product_id": self.fg.id, "reason": "return", "qty_in": 6, "partner_name": "Highridge"})
        rec = self.Line.create({"product_id": self.bottle.id, "reason": "received", "qty_in": 100, "unit_cost": 14.5,
                                "partner_name": "Safepak"})
        scr = self.Line.create({"product_id": self.fg.id, "reason": "spoiled", "qty_out": 2})
        cor = self.Line.create({"product_id": self.sticker.id, "reason": "correction", "qty_out": 10})
        (ret | rec | scr | cor).action_post()
        self.assertEqual(self.onhand(self.fg), 104)
        self.assertEqual(self.onhand(self.bottle), 1100)
        self.assertEqual(self.onhand(self.sticker), 390)
        self.assertEqual(scr.scrap_id.state, "done")
        self.assertEqual(rec.ref.split("/")[0], "IN")

    def test_replacement_and_conversion(self):
        """A replacement writes the goods off, with no customer; a conversion
        takes one item out and puts another in, with nothing from a recipe."""
        rpl = self.Line.create({"product_id": self.fg.id, "reason": "replacement", "qty_in": 3})
        self.assertEqual((rpl.qty_in, rpl.qty_out), (0, 3), "a replacement takes the quantity in Removed")
        self.assertEqual(rpl._status()[0], "ready", "no customer needed")
        out = self.Line.create({"product_id": self.bulk.id, "reason": "conversion", "qty_out": 12})
        into = self.Line.create({"product_id": self.fg.id, "reason": "conversion", "qty_in": 24})
        self.assertFalse(into.component_ids, "the item's recipe is not taken")
        (rpl | out | into).action_post()
        self.assertEqual((rpl.state, out.state, into.state), ("posted", "posted", "posted"))
        self.assertEqual(rpl.scrap_id.state, "done")
        self.assertEqual([line.ref.split("/")[0] for line in (rpl, out, into)], ["RPL", "CNV", "CNV"])
        self.assertTrue(all((out | into).move_ids.mapped("is_inventory")))
        self.assertEqual(self.onhand(self.fg), 121)
        self.assertEqual(self.onhand(self.bulk), 488)
        self.assertEqual((self.onhand(self.bottle), self.onhand(self.carton)), (1000, 50), "no components taken")
        back = self.Line.browse(self.Book.book_reverse(into.id))
        self.assertEqual((back.reason, back.qty_in, back.qty_out), ("conversion", 0, 24))
        undo = self.Line.browse(self.Book.book_reverse(rpl.id))
        self.assertEqual((undo.reason, undo.qty_in, undo.qty_out), ("correction", 3, 0))
        conversions = self.Book.get_book(reason="correction")["rows"]
        self.assertTrue({out.id, into.id} <= {r["id"] for r in conversions}, "under Corrections & conversions")
        write_offs = self.Book.get_book(reason="out")["rows"]
        self.assertIn(rpl.id, {r["id"] for r in write_offs}, "under Spoiled & used")

    def test_book_projection_and_sheet(self):
        self.Line.create({"product_id": self.fg.id, "reason": "sale", "qty_out": 30, "partner_name": "A"})
        second = self.Line.create({"product_id": self.fg.id, "reason": "sale", "qty_out": 80, "partner_name": "B"})
        book = self.Book.get_book()
        rows = {r["id"]: r for r in book["rows"]}
        self.assertEqual(rows[second.id]["onhand_after"], 100 - 30 - 80)
        self.assertEqual(rows[second.id]["status_key"], "short", "the first draft already took 30")
        self.Line.create({"product_id": self.fg.id, "reason": "sale", "qty_out": 10, "partner_name": "C"}).action_post()
        sheet = self.Book.get_sheet()
        fg = next(r for g in sheet["groups"] for r in g["rows"] if r["product"]["id"] == self.fg.id)
        self.assertEqual(fg["closing"], 90)
        self.assertEqual(fg["removed"], 10)
        self.assertEqual(fg["opening"] + fg["added"] - fg["removed"], fg["closing"])

    def test_count_and_suggestions(self):
        self.Book.count_set(self.carton.id, 47)
        count = self.Book.get_count(group="counted")
        self.assertEqual(count["differences"], 1)
        self.assertEqual(count["rows"][0]["difference"], -3)
        self.Book.count_post()
        self.assertEqual(self.onhand(self.carton), 47)
        found = self.Book.book_suggest_products("aqua 500")
        self.assertEqual(found[0]["id"], self.fg.id)
        self.assertTrue(found[0]["has_recipe"])
        self.assertEqual(found[0]["usual_reason"], "filling")
