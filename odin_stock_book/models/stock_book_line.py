import math
from datetime import datetime, time

import pytz

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import float_compare, float_is_zero

# Reason -> (direction, label, what it posts as, reference prefix)
REASONS = {
    "filling": ("in", "Bottle filling", "Manufacturing order (filling)", "FIL"),
    "production": ("in", "Production batch", "Manufacturing order (batch)", "PRD"),
    "received": ("in", "Received", "Purchase order and receipt", "IN"),
    "return": ("in", "Customer return", "Return from customer", "RET"),
    "sale": ("out", "Sale", "Delivery to customer", "OUT"),
    "spoiled": ("out", "Spoiled", "Scrap", "SCR"),
    "sample": ("out", "Sample / gift", "Scrap (sample or gift)", "SMP"),
    "used": ("out", "Used in-house", "Scrap (used in-house)", "USE"),
    # Goods given to replace damaged or faulty ones: a write-off, no customer.
    "replacement": ("out", "Replacement", "Scrap (replacement)", "RPL"),
    # One size made into another (1 L and 500 ml into 20 L): the old size out
    # on one line, the new size in on another, nothing taken from a recipe.
    "conversion": ("both", "Conversion", "Inventory adjustment (conversion)", "CNV"),
    "correction": ("both", "Correction", "Inventory adjustment", "ADJ"),
}
REASON_SELECTION = [(key, value[1]) for key, value in REASONS.items()]
NEEDS_PARTNER = {"sale", "return", "received"}
MAKES = {"filling", "production"}
SEQUENCE_CODE = "odin.stock.line.%s"

# A posted line is undone by the line that does the opposite, so the
# history stays: what each reason reverses into.
REVERSE = {"sale": "return", "return": "sale", "spoiled": "correction", "sample": "correction",
           "used": "correction", "replacement": "correction", "conversion": "conversion",
           "correction": "correction"}

# Written by posting and cancelling only: not by the form, an import or a
# call from outside, which would turn a posted line back into a draft, or
# mark a draft posted without its stock moves.
SYSTEM_FIELDS = {"state", "ref", "onhand_after", "posted_by_id", "posted_on", "production_id", "picking_id",
                 "scrap_id", "move_ids", "partner_id", "purchase_line_id", "stock_purchase_id", "sale_line_id",
                 "stock_sale_id", "active", "undone_on", "undone_by_id"}
# What a posted (or cancelled) line keeps as it was.
LOCKED_FIELDS = {"date", "reason", "product_id", "qty_in", "qty_out", "bom_id", "component_ids", "warehouse_id",
                 "partner_name", "unit_cost", "company_id", "reverses_id", "purchase_ref", "tax_id", "unit_price"}

STATUS = {
    "need_product": ("Pick the item", "warning"),
    "need_reason": ("Pick a reason", "warning"),
    "need_qty": ("Type how many", "warning"),
    "wrong_way": ("Added or removed?", "warning"),
    "tracked": ("Needs lot numbers", "danger"),
    "need_recipe": ("No recipe", "danger"),
    "need_partner": ("Which customer?", "warning"),
    "need_supplier": ("Which supplier?", "warning"),
    "need_cost": ("Cost per unit?", "warning"),
    "need_invoice": ("Invoice details?", "warning"),
    "future": ("Future date", "warning"),
    "short": ("Short", "danger"),
    "ready": ("Ready to post", "primary"),
    "posted": ("Posted", "success"),
    "cancelled": ("Cancelled", "muted"),
}
NEED_KEYS = {"need_product", "need_reason", "need_qty", "wrong_way", "tracked", "need_recipe", "need_partner",
             "need_supplier", "need_cost", "need_invoice", "future"}


def _normal_name(name):
    return " ".join((name or "").split()).upper()


def _normal_ref(ref):
    return " ".join((ref or "").split())


def _like(value):
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _number(qty):
    """A quantity as people write it: 6, not 6.0; 2.5 as it is."""
    qty = round(qty, 4) + 0.0  # + 0.0: no "-0"
    return str(int(qty)) if qty.is_integer() else f"{qty:.4f}".rstrip("0")


class StockBookLine(models.Model):
    """One line of the movement log."""

    _name = "odin.stock.line"
    _description = "Stock Book movement"
    _inherit = ["mail.thread"]
    _order = "date desc, id desc"
    _rec_name = "ref"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company)
    warehouse_id = fields.Many2one(
        "stock.warehouse", required=True, check_company=True,
        default=lambda self: self.env["stock.warehouse"].search([("company_id", "=", self.env.company.id)], limit=1))
    date = fields.Date(required=True, default=fields.Date.context_today, tracking=True)
    ref = fields.Char(string="Reference", readonly=True, copy=False, index=True)
    reason = fields.Selection(REASON_SELECTION, tracking=True)
    product_id = fields.Many2one("product.product", string="Item", check_company=True, tracking=True,
                                 domain=[("is_storable", "=", True)])
    uom_id = fields.Many2one(related="product_id.uom_id", string="Unit")
    qty_in = fields.Float(string="Added", digits="Product Unit", tracking=True)
    qty_out = fields.Float(string="Removed", digits="Product Unit", tracking=True)
    partner_name = fields.Char(string="Customer / supplier", tracking=True)
    partner_id = fields.Many2one("res.partner", readonly=True, copy=False)
    note = fields.Char()
    unit_cost = fields.Float(digits="Product Price", help="Received goods: cost per unit, as the VAT on the line "
                             "reads it (before VAT unless that tax is included in the price). It becomes the price "
                             "on the purchase order, and the receipt is valued at it without the VAT.")
    purchase_ref = fields.Char(string="LPO / invoice no.", copy=False, index="btree_not_null",
                               help="The number on the LPO or the supplier's invoice: the purchase order's Vendor "
                               "Reference. Lines with the same number and supplier are one purchase order.")
    tax_id = fields.Many2one("account.tax", string="VAT", copy=False, check_company=True,
                             domain=[("type_tax_use", "=", "purchase")],
                             help="Empty: the VAT this supplier and item usually have, added on top of the cost.")
    purchase_line_id = fields.Many2one("purchase.order.line", readonly=True, copy=False, index="btree_not_null",
                                       string="Purchase order line")
    purchase_id = fields.Many2one(related="purchase_line_id.order_id", string="Purchase order")
    stock_purchase_id = fields.Many2one("odin.stock.purchase", string="Purchase window entry", readonly=True, copy=False,
                                        index="btree_not_null", ondelete="restrict")
    bill_id = fields.Many2one(related="stock_purchase_id.bill_id", string="Vendor bill")
    unit_price = fields.Float(digits="Product Price", help="Sales: price per unit on the customer's invoice.")
    sale_line_id = fields.Many2one("sale.order.line", readonly=True, copy=False, index="btree_not_null",
                                   string="Sales order line")
    stock_sale_id = fields.Many2one("odin.stock.sale", string="Sale window entry", readonly=True, copy=False,
                                    index="btree_not_null", ondelete="restrict")
    invoice_id = fields.Many2one(related="stock_sale_id.invoice_id", string="Customer invoice")
    bom_id = fields.Many2one("mrp.bom", string="Recipe", check_company=True)
    component_ids = fields.One2many("odin.stock.line.component", "line_id", copy=True)
    state = fields.Selection([("draft", "Draft"), ("posted", "Posted"), ("cancelled", "Cancelled")],
                             default="draft", required=True, readonly=True, copy=False, tracking=True)
    onhand_after = fields.Float(digits="Product Unit", readonly=True, copy=False,
                                help="On hand in the warehouse right after this line was posted.")
    posted_by_id = fields.Many2one("res.users", readonly=True, copy=False)
    posted_on = fields.Datetime(readonly=True, copy=False)
    production_id = fields.Many2one("mrp.production", readonly=True, copy=False)
    picking_id = fields.Many2one("stock.picking", readonly=True, copy=False)
    scrap_id = fields.Many2one("stock.scrap", readonly=True, copy=False)
    move_ids = fields.Many2many("stock.move", readonly=True, copy=False)
    reverses_id = fields.Many2one("odin.stock.line", string="Reverses", readonly=True, copy=False, index="btree_not_null",
                                  help="The posted line this one undoes.")
    # Off only for a posted line removed from the book with the line that
    # reverses it (action_remove_pair): the two cancel out, their stock moves
    # stay, and the line is kept so those moves still count as logged.
    active = fields.Boolean(default=True, copy=False)
    # Set by Undo: what the line posted was taken back, and the line stays on
    # the book, marked, beside what took it back.
    undone_on = fields.Datetime(readonly=True, copy=False)
    undone_by_id = fields.Many2one("res.users", readonly=True, copy=False)

    _ref_unique = models.UniqueIndex("(ref) WHERE ref IS NOT NULL", "Another movement already has this reference.")

    # ------------------------------------------------------------ basics
    @property
    def direction(self):
        return REASONS.get(self.reason, ("both",))[0]

    @property
    def qty(self):
        return self.qty_in or self.qty_out

    def _location(self):
        return self.warehouse_id.lot_stock_id

    @api.model
    def _available(self, products, warehouse):
        """On hand in the warehouse's stock (and its sub-locations)."""
        if not products or not warehouse:
            return dict.fromkeys(products.ids, 0.0)
        quants = self.env["stock.quant"]._read_group(
            [("product_id", "in", products.ids), ("location_id", "child_of", warehouse.lot_stock_id.id)],
            ["product_id"], ["quantity:sum"])
        found = {product.id: qty for product, qty in quants}
        return {p.id: found.get(p.id, 0.0) for p in products}

    def _recipes(self):
        self.ensure_one()
        if not self.product_id:
            return self.env["mrp.bom"]
        return self.env["mrp.bom"].search([
            "|", ("product_id", "=", self.product_id.id),
            "&", ("product_id", "=", False), ("product_tmpl_id", "=", self.product_id.product_tmpl_id.id),
            ("type", "=", "normal"), "|", ("company_id", "=", False), ("company_id", "=", self.company_id.id),
        ], order="sequence, id")

    @api.model
    def _round_component(self, qty, uom):
        """Whole pieces for things counted in units (cartons, bottles,
        labels); the unit's own rounding for liquids and powders."""
        if uom and uom == self.env.ref("uom.product_uom_unit", raise_if_not_found=False):
            return float(math.ceil(round(qty, 6)))
        return uom.round(qty) if uom else round(qty, 2)

    def _explode(self):
        """Fill the components from the recipe for the quantity made, the
        way the manufacturing order will: kits are opened up into what they
        contain and recipe lines for other variants are left out, so the
        line and the order it posts agree."""
        for line in self.filtered(lambda l: l.state == "draft").with_context(odin_stock_exploding=True):
            if line.reason not in MAKES or not line.product_id or not line.qty_in:
                line.component_ids = [Command.clear()]
                continue
            bom = line.bom_id if line.bom_id in line._recipes() else line._recipes()[:1]
            line.bom_id = bom
            if not bom:
                line.component_ids = [Command.clear()]
                continue
            factor = line.product_id.uom_id._compute_quantity(line.qty_in, bom.product_uom_id, round=False) \
                / bom.product_qty
            _boms, bom_lines = bom.explode(line.product_id, factor, picking_type=bom.picking_type_id)
            commands = [Command.clear()]
            for seq, (bom_line, data) in enumerate(bom_lines):
                product = bom_line.product_id
                if product.type != "consu":
                    continue
                qty = bom_line.product_uom_id._compute_quantity(data["qty"], product.uom_id, round=False)
                commands.append(Command.create({
                    "sequence": seq, "product_id": product.id,
                    "qty": line._round_component(qty, product.uom_id), "from_recipe": True,
                }))
            line.component_ids = commands

    def _place_qty(self):
        """A reason that only adds (or only removes) takes the quantity in its
        own column: 24 typed in Added for a Sale is 24 removed."""
        moved = self.env["odin.stock.line"]
        if self.env.context.get("odin_stock_keep_column"):
            # Undone from the page: the quantity stays where it was typed.
            return moved
        for line in self.filtered(lambda l: l.state == "draft"):
            if line.direction == "out" and line.qty_in and not line.qty_out:
                super(StockBookLine, line).write({"qty_out": line.qty_in, "qty_in": 0.0})
                moved |= line
            elif line.direction == "in" and line.qty_out and not line.qty_in:
                super(StockBookLine, line).write({"qty_in": line.qty_out, "qty_out": 0.0})
                moved |= line
        return moved

    def _unlimited(self, product):
        """Never short: things nobody counts (ticked on the product) and
        consumables Odoo does not keep stock of."""
        return product.stock_book_unlimited or not product.is_storable

    # ------------------------------------------------------------ status
    def _status(self, available=None):
        """(key, label, tone, detail) for the book. ``available``: on hand by
        product id, as projected by the book for drafts."""
        self.ensure_one()
        if self.state != "draft":
            label, tone = STATUS[self.state]
            return self.state, label, tone, ""
        if not self.product_id:
            return "need_product", *STATUS["need_product"], ""
        tracked = (self.product_id | self.component_ids.product_id).filtered(lambda p: p.tracking != "none")
        if tracked:
            return "tracked", *STATUS["tracked"], _(
                "%s is tracked by lot or serial number. Post it from Inventory or Manufacturing, where the "
                "numbers are entered.", ", ".join(tracked.mapped("display_name")))
        if not self.reason:
            return "need_reason", *STATUS["need_reason"], ""
        if float_is_zero(self.qty, precision_digits=4) or (self.qty_in and self.qty_out):
            return "need_qty", *STATUS["need_qty"], _("Type a number in Added or Removed, not both.")
        if (self.direction == "in" and self.qty_out) or (self.direction == "out" and self.qty_in):
            word = _("Added") if self.direction == "in" else _("Removed")
            return "wrong_way", *STATUS["wrong_way"], _("%(reason)s goes in %(column)s.",
                                                         reason=REASONS[self.reason][1], column=word)
        if self.reason in MAKES and not self.bom_id:
            return "need_recipe", *STATUS["need_recipe"], _("%s has no recipe (Bill of Materials).",
                                                            self.product_id.display_name)
        if self.reason in NEEDS_PARTNER and not (self.partner_name or "").strip():
            if self.reason == "received":
                return "need_supplier", *STATUS["need_supplier"], ""
            return "need_partner", *STATUS["need_partner"], ""
        if self.reason == "received" and float_compare(self.unit_cost, 0.0, precision_digits=4) <= 0:
            return "need_cost", *STATUS["need_cost"], _("Type what one %(unit)s cost%(vat)s.",
                                                        unit=self.product_id.uom_id.name,
                                                        vat="" if self.tax_id else _(", before VAT"))
        if self.reason == "sale" and not self.stock_sale_id and self.company_id.odin_sale_needs_invoice:
            return "need_invoice", *STATUS["need_invoice"], _("Add the invoice number, price and VAT, so the sale "
                                                              "reaches the accounts.")
        if self.date > fields.Date.context_today(self):
            return "future", *STATUS["future"], _("Dated %s: it can be posted on the day.",
                                                  self.date.strftime("%d %b %Y"))
        available = available if available is not None else self._available(
            self.product_id | self.component_ids.product_id, self.warehouse_id)
        # What the line takes of each item, all of it: a component on two
        # recipe lines is taken twice from the same shelf.
        needed = {}
        if self.qty_out:
            needed[self.product_id] = self.qty_out
        for comp in self.component_ids:
            if not self._unlimited(comp.product_id):
                needed[comp.product_id] = needed.get(comp.product_id, 0.0) + comp.qty
        short = [(product, qty) for product, qty in needed.items()
                 if float_compare(qty, available.get(product.id, 0.0), precision_digits=4) > 0]
        if short:
            # The count fits the status column; the names and numbers are in the detail.
            label = _("Short · 1 item") if len(short) == 1 else _("Short · %s items", len(short))
            return "short", label, "danger", _(
                "More than is on hand: %s. Count them, receive the delivery, or change the quantity.",
                # self.env._: plain _() finds no language inside a generator.
                ", ".join(self.env._("%(item)s (%(needed)s needed, %(left)s left)", item=product.name,
                                     needed=_number(qty), left=_number(available.get(product.id, 0.0)))
                          for product, qty in short))
        return "ready", *STATUS["ready"], ""

    def _projected(self):
        """Each draft's status, and what is on hand right after it, as if the
        lines before it had posted: in posting order (date, then entry) on
        top of what is on hand now, warehouse by warehouse. A line that would
        post (ready, or short and posted anyway) moves the running balance;
        one that cannot leaves it as it was. The book shows its drafts this
        way and posting checks them this way, before anything moves: a sale
        from the window is delivered whole when its first line posts, so a
        line checked on its own turn would find its own items already gone.
        {line id: (status, on hand after, {component id: on hand after})}"""
        balances = {wh.id: self._available(lines.product_id | lines.component_ids.product_id, wh)
                    for wh, lines in self.grouped("warehouse_id").items()}
        result = {}
        for line in self.sorted(lambda l: (l.date, l.id)):
            balance = balances.setdefault(line.warehouse_id.id, {})
            status = line._status(balance)
            if status[0] in ("ready", "short"):
                balance[line.product_id.id] = balance.get(line.product_id.id, 0.0) + line.qty_in - line.qty_out
                for comp in line.component_ids:
                    balance[comp.product_id.id] = balance.get(comp.product_id.id, 0.0) - comp.qty
            result[line.id] = (status, balance.get(line.product_id.id, 0.0),
                               {c.id: balance.get(c.product_id.id, 0.0) for c in line.component_ids})
        return result

    # ------------------------------------------------------------ create / write
    def _check_system_fields(self, vals, creating=False):
        if self.env.context.get("odin_stock_book_posting"):
            return
        # A new line may say it is a draft; nothing else is set by hand.
        touched = {key for key in SYSTEM_FIELDS & vals.keys()
                   if not (creating and key == "state" and vals[key] == "draft")}
        if touched:
            raise UserError(_("Posting, cancelling and references are done by the Stock Book: post or cancel "
                              "the line instead of changing %s.", ", ".join(sorted(touched))))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._check_system_fields(vals, creating=True)
            if vals.get("partner_name"):
                vals["partner_name"] = _normal_name(vals["partner_name"])
            if vals.get("purchase_ref"):
                vals["purchase_ref"] = _normal_ref(vals["purchase_ref"])
        lines = super().create(vals_list)
        lines._place_qty()
        lines._explode()
        return lines

    def write(self, vals):
        self._check_system_fields(vals)
        if {"partner_name", "date", "purchase_ref", "warehouse_id", "tax_id", "reason"} & vals.keys() \
                and not self.env.context.get("odin_stock_book_posting") \
                and self.filtered(lambda l: l.stock_purchase_id or l.stock_sale_id):
            raise UserError(_("This line belongs to a whole LPO or invoice. Change its partner, number, date or VAT "
                              "with Edit."))
        if vals.get("purchase_ref"):
            vals["purchase_ref"] = _normal_ref(vals["purchase_ref"])
        if vals.get("partner_name"):
            vals["partner_name"] = _normal_name(vals["partner_name"])
        if "partner_name" in vals and not self.env.context.get("odin_stock_book_posting"):
            # A supplier retyped by hand: the one picked earlier no longer holds.
            self.filtered(lambda l: l.state == "draft").with_context(odin_stock_book_posting=True).write(
                {"partner_id": False})
        if LOCKED_FIELDS & vals.keys() and self.filtered(lambda l: l.state != "draft"):
            raise UserError(_("A posted line cannot be changed. Add a Correction line instead."))
        result = super().write(vals)
        if {"reason", "qty_in", "qty_out"} & vals.keys():
            self._place_qty()
        if ({"product_id", "qty_in", "qty_out", "reason", "bom_id"} & vals.keys() and "component_ids" not in vals
                and not self.env.context.get("odin_stock_exploding")):
            self._explode()
        return result

    def unlink(self):
        if self.filtered(lambda l: l.state == "posted"):
            raise UserError(_("Posted lines cannot be deleted. Add a Correction line instead."))
        return super().unlink()

    # ------------------------------------------------------------ posting
    def _when(self):
        """The line's date as a datetime: now for today, noon (the user's
        time) for a back-dated line, so it lands on its day."""
        today = fields.Date.context_today(self)
        if self.date >= today:
            return fields.Datetime.now()
        tz = pytz.timezone(self.env.context.get("tz") or self.env.user.tz or "UTC")
        return tz.localize(datetime.combine(self.date, time(12, 0))).astimezone(pytz.utc).replace(tzinfo=None)

    def _assign_ref(self):
        """The next number for the reason and the line's year, from Odoo's
        gapless sequence: a row lock, so lines posted together or by two
        people at once never share a number, and a failed post gives its
        number back."""
        code = SEQUENCE_CODE % REASONS[self.reason][3]
        ref = self.env["ir.sequence"].next_by_code(code, sequence_date=self.date)
        if not ref:
            raise UserError(_("The numbering for %(reason)s (%(code)s) is missing. Upgrade the Stock Book module.",
                              reason=REASONS[self.reason][1], code=code))
        self.ref = ref

    def _refusal(self, label, detail, short=False):
        """Why the line cannot post, as posting says it. An item short on a
        sale that has it on more than one line was often picked in place of
        another (the shampoo for the conditioner of the same range): say so."""
        self.ensure_one()
        message = _("%(item)s: %(why)s. %(detail)s", item=self.product_id.display_name or _("Line"),
                    why=label, detail=detail)
        rows = self.stock_sale_id.line_ids.filtered(lambda l: l.state == "draft" and l.product_id == self.product_id)
        if short and len(rows) > 1:
            message += " " + _("It is on %(count)s lines of invoice %(ref)s (%(qtys)s): check each line is this item.",
                               count=len(rows), ref=self.stock_sale_id.sale_ref,
                               qtys=" + ".join(_number(qty) for qty in rows.mapped("qty_out")))
        return message

    def action_post(self, allow_short=False):
        if not self.env.user.has_group("odin_stock_book.group_stock_book_supervisor"):
            raise UserError(_("Only a Stock Book supervisor can post. Ask a supervisor to post it."))
        today = fields.Date.context_today(self)
        drafts = self.filtered(lambda l: l.state == "draft")
        # An LPO is posted whole, or a line left behind could never join it.
        drafts = (drafts | drafts._purchase_siblings() | drafts.stock_sale_id.line_ids.filtered(
            lambda l: l.state == "draft")).sorted(lambda l: (l.date, l.id))
        # Received lines posted together for one supplier on one day, under
        # one LPO number or none: one purchase order.
        purchases = {}
        for line in drafts.filtered(lambda l: l.reason == "received"):
            key = line._purchase_key()
            purchases[key] = purchases.get(key, self.browse()) | line
        # Every line is checked before the first one posts, against the stock
        # the lines before it leave (_projected), and none is checked again on
        # its turn: by then a sale from the window has delivered all its items.
        projected = drafts._projected()
        for line in drafts:
            key, label, _tone, detail = projected[line.id][0]
            if key != "ready" and not (key == "short" and allow_short):
                raise UserError(line._refusal(label, detail, short=key == "short"))
        for line in drafts:
            context = {"odin_stock_book_posting": True}
            if line.date < today:
                # Journal entries of a back-dated line go on its day too.
                context["force_period_date"] = line.date
            line = line.with_context(**context)
            if line.reason == "received" and not line.purchase_line_id:
                purchases[line._purchase_key()].with_context(**context)._post_purchase()
            if not line.ref:
                line._assign_ref()
            moves = getattr(line, f"_post_{'make' if line.reason in MAKES else line.reason}")()
            when = line._when()
            moves.write({"date": when})
            moves.move_line_ids.write({"date": when})
            if line.date < today:
                line._backdate_documents(when)
            line.write({
                "state": "posted", "posted_by_id": self.env.user.id, "posted_on": fields.Datetime.now(),
                "move_ids": [Command.set(moves.ids)],
                "onhand_after": line._available(line.product_id, line.warehouse_id)[line.product_id.id],
            })
        return True

    def _backdate_documents(self, when):
        """The manufacturing order, transfer or scrap shows the line's day,
        not the day it was posted."""
        if self.production_id:
            # force_date: Odoo's own way to date a done order.
            self.production_id.with_context(force_date=True).write({"date_start": when, "date_finished": when})
        if self.picking_id:
            self.picking_id.date_done = when
        if self.scrap_id:
            self.scrap_id.date_done = when
        if self.purchase_id:
            self.purchase_id.sudo().date_approve = when

    def _partner(self):
        if self.partner_id:
            # Picked in the purchase window: that contact, not a namesake.
            return self.partner_id
        name = (self.partner_name or "").strip()
        if not name:
            return self.env["res.partner"]
        escaped = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        Partner = self.env["res.partner"]
        found = Partner.search(
            [("name", "=ilike", escaped), "|", ("company_id", "=", False), ("company_id", "=", self.company_id.id)],
            order="id", limit=20)
        # The company itself rather than a contact person of the same name.
        partner = found.filtered(lambda p: not p.parent_id)[:1] or found[:1]
        if not partner:
            # A name typed in the book is enough for a contact: supervisors
            # need not be allowed to create contacts in general.
            partner = Partner.sudo().create({"name": name.title(), "company_id": False}).sudo(False)
        self.partner_id = partner
        return partner

    def _post_make(self):
        """A manufacturing order for the quantity made, consuming exactly the
        components on the line."""
        mo = self.env["mrp.production"].create({
            "product_id": self.product_id.id, "product_qty": self.qty_in,
            "product_uom_id": self.product_id.uom_id.id, "bom_id": self.bom_id.id,
            "origin": self.ref, "picking_type_id": self.warehouse_id.manu_type_id.id,
            "location_src_id": self._location().id, "location_dest_id": self._location().id,
            "company_id": self.company_id.id,
        })
        mo.action_confirm()
        wanted = {}
        for comp in self.component_ids:
            wanted[comp.product_id] = wanted.get(comp.product_id, 0.0) + comp.qty
        extra = [p for p in wanted if p not in mo.move_raw_ids.product_id]
        if extra:
            mo.write({"move_raw_ids": [Command.create({
                "product_id": p.id, "product_uom_qty": wanted[p], "product_uom": p.uom_id.id,
                "location_id": mo.location_src_id.id, "location_dest_id": p.property_stock_production.id,
                "raw_material_production_id": mo.id, "company_id": mo.company_id.id,
            }) for p in extra]})
            mo.move_raw_ids.filtered(lambda m: m.state == "draft")._action_confirm()
        mo.qty_producing = self.qty_in
        mo._set_qty_producing()
        for move in mo.move_raw_ids:
            qty = wanted.get(move.product_id, 0.0)
            # A component on several recipe lines: the first move takes it all.
            wanted[move.product_id] = 0.0
            move._set_quantity_done(move.product_id.uom_id._compute_quantity(qty, move.product_uom))
            move.picked = True
        result = mo.with_context(skip_consumption=True, skip_backorder=True, mo_ids_to_backorder=[],
                                 skip_redirection=True).button_mark_done()
        if mo.state != "done":
            raise UserError(_("Odoo asked a question while posting %(ref)s (%(what)s). Post it from "
                              "Manufacturing instead.", ref=self.ref,
                              what=isinstance(result, dict) and (result.get("name") or result.get("res_model"))
                              or mo.state))
        self.production_id = mo
        return (mo.move_raw_ids | mo.move_finished_ids).filtered(lambda m: m.state == "done")

    def _post_picking(self, picking_type, src, dest, partner):
        picking = self.env["stock.picking"].create({
            "picking_type_id": picking_type.id, "location_id": src.id, "location_dest_id": dest.id,
            "partner_id": partner.id, "origin": self.ref, "company_id": self.company_id.id,
            "move_ids": [Command.create({
                "product_id": self.product_id.id, "product_uom_qty": self.qty,
                "product_uom": self.product_id.uom_id.id, "location_id": src.id, "location_dest_id": dest.id,
                "company_id": self.company_id.id,
            })],
        })
        picking.action_confirm()
        self._validate_picking(picking)
        self.picking_id = picking
        return picking.move_ids

    def _validate_picking(self, picking):
        """Everything arrived or left as typed: no backorder, no questions."""
        for move in picking.move_ids:
            move._set_quantity_done(move.product_uom_qty)
            move.picked = True
        result = picking.with_context(skip_backorder=True, picking_ids_not_to_backorder=picking.ids,
                                      skip_sms=True).button_validate()
        if picking.state != "done":
            raise UserError(_("Odoo could not validate %(ref)s (%(what)s).", ref=self[:1].ref,
                              what=isinstance(result, dict) and result.get("name") or picking.state))

    def _post_sale(self):
        if self.stock_sale_id:
            return self.stock_sale_id._deliver(self)
        wh = self.warehouse_id
        return self._post_picking(wh.out_type_id, self._location(),
                                  self.env.ref("stock.stock_location_customers"), self._partner())

    def _post_return(self):
        wh = self.warehouse_id
        return self._post_picking(wh.in_type_id, self.env.ref("stock.stock_location_customers"),
                                  self._location(), self._partner())

    def _purchase_key(self):
        self.ensure_one()
        # An LPO is one order whatever dates its lines were changed to; without
        # a number, one supplier's lines of one day are.
        if self.stock_purchase_id:
            return ("window", self.stock_purchase_id.id)
        ref = _normal_ref(self.purchase_ref).casefold()
        return (False if ref else self.date, self.company_id.id, self.warehouse_id.id,
                self.partner_id.id or _normal_name(self.partner_name), ref)

    def _purchase_siblings(self):
        """The draft lines of the same LPOs as these lines."""
        lines = self.filtered(lambda l: l.state == "draft" and l.reason == "received" and l.purchase_ref)
        if not lines:
            return self.browse()
        keys = {line._purchase_key() for line in lines}
        return self.search([("state", "=", "draft"), ("reason", "=", "received"),
                            ("purchase_ref", "in", lines.mapped("purchase_ref"))]).filtered(
            lambda l: l._purchase_key() in keys)

    @api.model
    def _check_purchase_ref(self, partner, ref, company):
        """One supplier's number is one purchase, however many times it is
        typed. Odoo only warns of this on a draft bill, once it has happened."""
        ref = _normal_ref(ref)
        if not ref or not partner:
            return
        order = self.env["purchase.order"].sudo().search([
            ("company_id", "=", company.id), ("partner_id", "=", partner.id), ("state", "!=", "cancel"),
            ("partner_ref", "=ilike", _like(ref))], limit=1)
        if order:
            raise UserError(_("%(ref)s from %(supplier)s is already in Purchases as %(order)s, so these goods may "
                              "already be in stock. Open that order to check it; to enter it again, cancel it first.",
                              ref=ref, supplier=partner.display_name, order=order.name))
        bill = self.env["account.move"].sudo().search([
            ("company_id", "=", company.id), ("move_type", "=", "in_invoice"), ("state", "!=", "cancel"),
            ("commercial_partner_id", "=", partner.commercial_partner_id.id), ("ref", "=ilike", _like(ref))], limit=1)
        if bill:
            raise UserError(_("%(ref)s from %(supplier)s is already billed in Accounting as %(bill)s, so it cannot "
                              "be entered again.", ref=ref, supplier=partner.display_name, bill=bill.display_name))

    @api.model
    def _lock_purchase_supplier(self, partner):
        """Two people saving one number at once: the second transaction fails
        on this row, Odoo runs it again, and the number check then sees the
        first one's order. A lock alone would not do: the check would still
        read from before the first one committed."""
        self.env.cr.execute("UPDATE res_partner SET write_date = write_date WHERE id = %s", (partner.id,))

    @api.model
    def _usual_purchase_tax(self, product, partner, company):
        """The VAT last used for this item from this supplier, then for the
        item, then from the supplier; the item's own only if none has been
        bought yet."""
        Order = self.env["purchase.order.line"].sudo()
        base = [("company_id", "=", company.id), ("state", "=", "purchase"), ("tax_ids", "!=", False)]
        searches = []
        if product and partner:
            searches.append([("product_id", "=", product.id), ("partner_id", "=", partner.id)])
        if product:
            searches.append([("product_id", "=", product.id)])
        if partner:
            searches.append([("partner_id", "=", partner.id)])
        for domain in searches:
            line = Order.search(base + domain, order="id desc", limit=1)
            if line:
                return line.tax_ids[:1].sudo(False)
        return product.sudo().supplier_taxes_id._filter_taxes_by_company(company)[:1].sudo(False)

    def _purchase_line_tax(self, partner):
        """The VAT for the order line. Chosen on the line in the purchase
        window. Otherwise the cost was typed before VAT, so the tax must not
        be one included in the price, as many items default to: that would
        read the cost as VAT-inclusive and undervalue the stock."""
        self.ensure_one()
        if self.tax_id:
            return self.tax_id
        tax = self._usual_purchase_tax(self.product_id, partner, self.company_id)
        net = self._net_purchase_tax(tax, self.company_id)
        if net.price_include and net.amount:
            raise UserError(_("%(item)s defaults to %(tax)s, which is included in the price, and no purchase tax of "
                              "the same rate is added on top. Enter it with Add purchase and choose its VAT.",
                              item=self.product_id.display_name, tax=tax.name))
        return net

    @api.model
    def _net_purchase_tax(self, tax, company):
        """The same rate added on top of the price, where the tax given is
        included in it. The tax itself if there is none."""
        if not tax or not tax.price_include:
            return tax
        net = self.env["account.tax"].sudo().search([
            ("company_id", "=", company.id), ("type_tax_use", "=", "purchase"), ("id", "!=", tax.id),
            ("amount_type", "=", tax.amount_type), ("amount", "=", tax.amount)]).filtered(lambda t: not t.price_include)
        return net[:1].sudo(False) or tax

    def _post_purchase(self):
        """One step for goods bought and in the store: a confirmed purchase
        order and its validated receipt, made by Odoo's own purchase flow, so
        the order shows in Purchases ready to bill, the received quantities
        add up, and the order's price values the stock.

        Sudo as the book does for what supervisors need not be allowed in
        general: the user stays the one on the order and in the chatter."""
        head = self[0]
        warehouse = head.warehouse_id
        if warehouse.reception_steps != "one_step":
            raise UserError(_("%(warehouse)s receives in several steps, so goods would not reach stock from here. "
                              "Receive this delivery in Purchases.", warehouse=warehouse.display_name))
        partner = head._partner()
        if head.purchase_ref:
            self._lock_purchase_supplier(partner)
        self._check_purchase_ref(partner, head.purchase_ref, head.company_id)
        taxes = {line.id: line._purchase_line_tax(partner) for line in self}
        for line in self:
            line.partner_id = partner
            line._assign_ref()
        when = head._when()
        window = head.stock_purchase_id
        order = self.env["purchase.order"].sudo().create({
            "partner_id": partner.id, "company_id": head.company_id.id,
            "currency_id": head.company_id.currency_id.id, "picking_type_id": warehouse.in_type_id.id,
            "date_order": when, "origin": ", ".join(self.mapped("ref")), "partner_ref": head.purchase_ref or False,
            "order_line": [Command.create({
                "product_id": line.product_id.id, "product_qty": line.qty_in,
                "product_uom_id": line.product_id.uom_id.id, "price_unit": line.unit_cost, "date_planned": when,
                # Always stated: left out, Odoo takes the item's default tax.
                "tax_ids": [Command.set(taxes[line.id].ids)],
            }) for line in self] + window._charge_order_lines(when),
        })
        # The other costs come after the stock lines, so zip stops at the last item.
        for line, order_line in zip(self, order.order_line):
            # Before the receipt is validated: the link says this receipt is
            # the line's, so it is not logged a second time.
            line.purchase_line_id = order_line.id
        order.button_confirm()
        if order.state != "purchase":
            raise UserError(_("%(order)s needs approval, so it cannot be received from here. Approve it and "
                              "receive it in Purchases.", order=order.display_name))
        picking = order.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
        if len(picking) != 1:
            raise UserError(_("%(order)s did not make one receipt. Receive it in Purchases.",
                              order=order.display_name))
        self._validate_picking(picking)
        self.write({"picking_id": picking.id})
        if window:
            window._bill_and_pay(order)

    def _post_received(self):
        return self.purchase_line_id.sudo().move_ids.filtered(lambda m: m.state == "done").sudo(False)

    def _post_scrap(self):
        scrap = self.env["stock.scrap"].create({
            "product_id": self.product_id.id, "scrap_qty": self.qty_out,
            "product_uom_id": self.product_id.uom_id.id, "location_id": self._location().id,
            "origin": self.ref, "company_id": self.company_id.id,
        })
        scrap.do_scrap()
        self.scrap_id = scrap
        return scrap.move_ids

    _post_spoiled = _post_scrap
    _post_sample = _post_scrap
    _post_used = _post_scrap
    _post_replacement = _post_scrap

    def _post_correction(self):
        inventory = self.product_id.with_company(self.company_id).property_stock_inventory
        src, dest = (inventory, self._location()) if self.qty_in else (self._location(), inventory)
        move = self.env["stock.move"].create({
            "product_id": self.product_id.id, "product_uom_qty": self.qty, "product_uom": self.product_id.uom_id.id,
            "location_id": src.id, "location_dest_id": dest.id, "origin": self.ref, "is_inventory": True,
            "company_id": self.company_id.id,
        })
        move._action_confirm()
        move._set_quantity_done(self.qty)
        move.picked = True
        move._action_done()
        return move

    _post_conversion = _post_correction

    def action_cancel(self):
        self.filtered(lambda l: l.state == "draft").with_context(odin_stock_book_posting=True).write(
            {"state": "cancelled"})
        return True

    def action_draft(self):
        """A cancelled line back to a draft. Never a posted one: that is
        undone by the line that does the opposite."""
        self.filtered(lambda l: l.state == "cancelled").with_context(odin_stock_book_posting=True).write(
            {"state": "draft"})
        return True

    def action_open_document(self):
        self.ensure_one()
        purchase = self.purchase_id if self.env.user.has_group("purchase.group_purchase_user") else None
        record = self.production_id or purchase or self.picking_id or self.scrap_id
        if not record:
            return {"type": "ir.actions.act_window", "res_model": "stock.move", "view_mode": "list,form",
                    "domain": [("id", "in", self.move_ids.ids)], "name": self.ref}
        return {"type": "ir.actions.act_window", "res_model": record._name, "res_id": record.id,
                "views": [[False, "form"]]}

    # ------------------------------------------------------------ documents
    def _document_records(self):
        """The Odoo records this line posted that have printed documents: its
        transfer (delivery, receipt, return, transfer), the customer invoice of
        a sale, the purchase order of a purchase."""
        self.ensure_one()
        records = list(self.picking_id | self.move_ids.picking_id)
        records += [record for record in (self.invoice_id, self.purchase_id) if record]
        return records

    def book_documents(self):
        """What the line can print once posted, when Business Documents is
        installed: each document of each record it posted that applies to that
        record and that this user may open. Nothing otherwise."""
        self.ensure_one()
        if "odin.document.type" not in self.env or self.state != "posted":
            return []
        Type = self.env["odin.document.type"].sudo()
        documents = []
        for record in self._document_records():
            try:
                record.check_access("read")
            except AccessError:
                continue
            types = Type.search([("res_model", "=", record._name), ("report_id", "!=", False)])
            valid = set(types.report_id.get_valid_action_reports(record._name, record.ids))
            for doc in types.filtered(lambda t: t.report_id.id in valid):
                documents.append({"label": doc.name, "report_id": doc.report_id.id, "res_model": record._name,
                                  "res_id": record.id, "ref": record.display_name})
        return documents

    def book_print_document(self, report_id, res_model, res_id):
        """Print one of the line's documents, as book_documents offers them."""
        self.ensure_one()
        offered = {(d["report_id"], d["res_model"], d["res_id"]) for d in self.book_documents()}
        if (report_id, res_model, res_id) not in offered:
            raise UserError(_("This document is not printed from this line."))
        report = self.env["ir.actions.report"].browse(report_id)
        return report.report_action(self.env[res_model].browse(res_id), config=False)

    # ------------------------------------------------------------ copy / reverse
    def _copy_as_draft(self, date):
        """The same movement again, as a new draft on ``date``: a filling
        takes the recipe again."""
        self.ensure_one()
        return self.copy({"date": date, "note": False})

    def _can_reverse(self):
        """A return to the supplier is undone in Purchases: a correction here
        would add the stock back but leave the order's received quantity."""
        self.ensure_one()
        return self.state == "posted" and self.active and self.reason in REVERSE and not self.purchase_line_id \
            and not self.stock_sale_id and not self.undone_on

    def _reverse(self):
        """A draft that undoes this posted line: a sale comes back as a
        customer return, a scrap or correction as a correction the other
        way. Fillings and receipts are undone in Manufacturing (unbuild) and
        Inventory (return to the supplier)."""
        self.ensure_one()
        if not self._can_reverse():
            raise UserError(_("Only a posted sale, return, scrap or correction can be reversed here. A return to "
                              "the supplier is undone in Purchases."))
        existing = self.with_context(active_test=False).search(
            [("reverses_id", "=", self.id), ("state", "!=", "cancelled")], limit=1)
        if existing:
            raise UserError(_("%(ref)s is already reversed by %(other)s.", ref=self.ref,
                              other=existing.ref or _("a draft line")))
        return self.create({
            "date": fields.Date.context_today(self), "warehouse_id": self.warehouse_id.id,
            "company_id": self.company_id.id, "product_id": self.product_id.id,
            "reason": REVERSE[self.reason], "qty_in": self.qty_out, "qty_out": self.qty_in,
            "partner_name": self.partner_name, "reverses_id": self.id,
            "note": _("Reverses %s", self.ref),
        })

    # ------------------------------------------------------------ remove a reversed pair
    def _removal_pair(self):
        """This posted line and the posted line that exactly undoes it (or the
        line it undoes), when the two cancel out and nothing else hangs on
        them. Empty otherwise."""
        self.ensure_one()
        empty = self.browse()
        if self.state != "posted" or not self.active:
            return empty
        Lines = self.with_context(active_test=False)
        if self.reverses_id:
            original, reversal = self.reverses_id, self
        else:
            reversal = Lines.search([("reverses_id", "=", self.id), ("state", "!=", "cancelled")])
            if len(reversal) != 1:
                return empty
            original = self
        if original.reverses_id or original.state != "posted" or reversal.state != "posted" \
                or not (original.active and reversal.active):
            return empty
        # Exactly one live reversal, and the reversal not itself undone.
        if Lines.search_count([("reverses_id", "in", (original | reversal).ids), ("state", "!=", "cancelled")]) != 1:
            return empty
        if (original.product_id, original.warehouse_id, original.company_id) != \
                (reversal.product_id, reversal.warehouse_id, reversal.company_id):
            return empty
        digits = 4
        if float_compare(original.qty_out, reversal.qty_in, precision_digits=digits) \
                or float_compare(original.qty_in, reversal.qty_out, precision_digits=digits):
            return empty
        if (original | reversal).filtered(lambda l: l.stock_purchase_id or l.stock_sale_id or l.purchase_line_id):
            return empty
        return original | reversal

    def action_remove_pair(self):
        """Take posted lines off the book together with the lines that reverse
        them: a mistake and its correction, which cancel out. The lines are
        archived, not deleted: their stock moves and journal entries stay as
        they are, and still count as logged."""
        if not self.env.user.has_group("odin_stock_book.group_stock_book_supervisor"):
            raise UserError(_("Only a Stock Book supervisor can remove lines."))
        pairs = self.browse()
        for line in self:
            pair = line._removal_pair()
            if not pair:
                raise UserError(_("%(ref)s can only be removed with the posted line that exactly reverses it (or "
                                  "the one it reverses), and only while neither belongs to an LPO or invoice.",
                                  ref=line.ref or _("This line")))
            pairs |= pair
        for line in pairs:
            other = (pairs & (line.reverses_id | pairs.filtered(lambda l: l.reverses_id == line)))[:1]
            line.message_post(body=_("Removed from the Stock Book together with %s, which cancels it out. Its stock "
                                     "moves stay as they are.", other.ref))
        pairs.with_context(odin_stock_book_posting=True).write({"active": False})
        return pairs.ids

    def action_restore_pair(self):
        """Undo of Remove: removed lines back on the book."""
        if not self.env.user.has_group("odin_stock_book.group_stock_book_supervisor"):
            raise UserError(_("Only a Stock Book supervisor can restore lines."))
        lines = self.with_context(active_test=False).filtered(lambda l: not l.active and l.state == "posted")
        lines.with_context(odin_stock_book_posting=True).write({"active": True})
        for line in lines:
            line.message_post(body=_("Back on the Stock Book."))
        return lines.ids

    # ------------------------------------------------------------ undo
    def _undo_kind(self):
        """How Undo takes this line back: a purchase or sale entered in its
        window is undone whole (book_purchase_undo, book_sale_undo); a
        filling or batch is unbuilt; goods received are returned to the
        supplier; anything else is taken back by the line that does the
        opposite, posted at once."""
        self.ensure_one()
        if self.stock_purchase_id:
            return "purchase"
        if self.stock_sale_id:
            return "sale"
        if self.reason in MAKES:
            return "make"
        if self.reason == "received" and self.qty_in:
            return "received"
        if self.reason in REVERSE:
            return "reverse"
        return False

    def _undo_refusal(self, check_reversal=True):
        """Why Undo cannot take this posted line back, False if it can. What
        depends on stock on hand is checked when it runs, as Undo purchase
        does. ``check_reversal``: the book already knows which lines are
        reversed, so the month need not look again for each."""
        self.ensure_one()
        kind = self._undo_kind()
        if self.state != "posted" or not self.active or not kind:
            return _("Only a posted line on the book can be undone.")
        if self.undone_on or self.stock_purchase_id.undone_on or self.stock_sale_id.undone_on:
            return _("%s is already undone.", self.ref)
        if self.reverses_id.undone_on:
            return _("%(ref)s takes back %(other)s, which was undone. Enter the movement again instead.",
                     ref=self.ref, other=self.reverses_id.ref)
        if kind == "purchase":
            return False if self.stock_purchase_id.order_id else _("This purchase is not posted yet.")
        if kind == "sale":
            return False if self.stock_sale_id.order_id else _("This sale is not posted yet.")
        if kind == "make":
            mo = self.production_id
            if not mo or mo.state != "done":
                return _("%s has no finished manufacturing order to unbuild.", self.ref)
            if mo.sudo().unbuild_ids:
                return _("%(order)s was already unbuilt in part in Manufacturing. Finish it there.",
                         order=mo.display_name)
            if mo.product_id.tracking != "none":
                return _("%s is tracked by lot or serial number. Unbuild it in Manufacturing.", mo.product_id.name)
            return False
        if kind == "received":
            order_line = self.purchase_line_id.sudo()
            order = order_line.order_id
            if not order_line or not self.picking_id or self.ref not in (order.origin or "").split(", "):
                return _("%s was received in Purchases. Return it to the supplier there.", self.ref)
            if not order_line.product_uom_id.is_zero(order_line.qty_invoiced):
                return _("%(ref)s is billed on %(order)s. Credit the bill in Accounting first.",
                         ref=self.ref, order=order.name)
            received = order_line.product_uom_id._compute_quantity(order_line.qty_received, self.product_id.uom_id)
            if float_compare(received, self.qty_in, precision_digits=4) < 0:
                return _("Part of %s was already returned to the supplier. Return the rest in Purchases.", self.ref)
            return False
        # Taken back by the opposite line, as Reverse adds it.
        if not self._can_reverse():
            return _("A return to the supplier is undone in Purchases.")
        if self.picking_id.sudo().sale_id:
            # A return made here would not reach the order or its invoice.
            return _("%(ref)s was delivered from %(order)s in Sales. Return it there.",
                     ref=self.ref, order=self.picking_id.sudo().sale_id.name)
        if check_reversal and self.with_context(active_test=False).search_count(
                [("reverses_id", "=", self.id), ("state", "!=", "cancelled")]):
            return _("%s is already reversed. Post or cancel that line instead.", self.ref)
        return False

    def _check_still_on_hand(self, product, qty):
        """What Undo takes out of stock must still be there: Odoo would let
        it go below zero, and the book would no longer match the shelf."""
        onhand = self._available(product, self.warehouse_id)[product.id]
        if float_compare(onhand, qty, precision_digits=4) < 0:
            raise UserError(_("%(item)s has been used: %(onhand)s on hand, %(qty)s to take back. Nothing was undone.",
                              item=product.display_name, onhand=onhand, qty=qty))

    def _undo(self):
        """Takes back what this posted line did, by Odoo's own steps, all of it
        or none, and marks it undone: it stays on the book, beside the lines
        that took it back. Returns a draft copy on the line's day to correct
        and post. A purchase or sale entered in its window is undone whole
        instead, by the book (book_undo)."""
        self.ensure_one()
        if not self.env.user.has_group("odin_stock_book.group_stock_book_supervisor"):
            raise UserError(_("Only a Stock Book supervisor can undo a line."))
        why = self._undo_refusal()
        if why:
            raise UserError(why)
        kind = self._undo_kind()
        if kind not in ("make", "received", "reverse"):
            raise UserError(_("A purchase or sale entered as a whole is undone whole."))
        getattr(self, f"_undo_{kind}")()
        self.with_context(odin_stock_book_posting=True).write(
            {"undone_on": fields.Datetime.now(), "undone_by_id": self.env.user.id})
        self.message_post(body=_("Undone by %s.", self.env.user.name))
        draft = self._copy_as_draft(self.date)
        if kind == "make":
            # What was really used, not the recipe again: the copy is the
            # line as it was, to correct.
            draft.write({"bom_id": self.bom_id.id, "component_ids": [Command.clear()] + [Command.create({
                "sequence": c.sequence, "product_id": c.product_id.id, "qty": c.qty, "from_recipe": c.from_recipe,
            }) for c in self.component_ids]})
        return draft

    def _undo_reverse(self):
        """The opposite line, today, posted at once: a sale comes back as a
        customer return, anything else as a correction the other way."""
        if self.qty_in:
            self._check_still_on_hand(self.product_id, self.qty_in)
        reversal = self._reverse()
        reversal.note = _("Undoes %s", self.ref)
        reversal.action_post()
        return reversal

    def _undo_make(self):
        """Odoo's unbuild of the manufacturing order: what was made leaves
        stock and the components it used go back. The moves go on the log by
        themselves, as an unbuild in Manufacturing does, noted with this line."""
        mo = self.production_id
        qty = mo.product_uom_id._compute_quantity(mo.qty_produced, mo.product_id.uom_id)
        self._check_still_on_hand(mo.product_id, qty)
        unbuild = self.env["mrp.unbuild"].create({
            "mo_id": mo.id, "product_id": mo.product_id.id, "product_qty": mo.qty_produced,
            "product_uom_id": mo.product_uom_id.id, "company_id": mo.company_id.id,
            "location_id": mo.location_dest_id.id, "location_dest_id": mo.location_src_id.id,
        })
        unbuild.action_unbuild()
        moves = unbuild.consume_line_ids | unbuild.produce_line_ids
        logged = self.sudo().search([("move_ids", "in", moves.ids)])
        logged.with_context(odin_stock_book_posting=True).write({"note": _("Undoes %s", self.ref)})
        return unbuild

    def _undo_received(self):
        """Odoo's return to the supplier for this line's goods, then off the
        purchase order: cancelled when nothing else on it was received, its
        line brought down to what is still received otherwise."""
        self._check_still_on_hand(self.product_id, self.qty_in)
        order_line = self.purchase_line_id.sudo()
        order = order_line.order_id
        self._return_moves(self.move_ids.filtered(lambda m: m.state == "done"))
        lines = order.order_line.filtered(lambda l: not l.display_type)
        if all(l.product_uom_id.is_zero(l.qty_received) for l in lines) \
                and not order.invoice_ids.filtered(lambda m: m.state != "cancel"):
            if order.locked:
                order.button_unlock()
            order.button_cancel()
        else:
            order_line.product_qty = order_line.qty_received

    @api.model
    def _return_moves(self, moves):
        """Odoo's Return button for these done moves of one transfer, all they
        moved, validated at once. Not in the posting context: the return goes
        on the log by itself."""
        picking = moves.picking_id
        picking.ensure_one()
        wizard = self.env["stock.return.picking"].sudo().with_context(
            active_id=picking.id, active_ids=picking.ids, active_model="stock.picking",
        ).create({"picking_id": picking.id})
        for row in wizard.product_return_moves:
            row.quantity = row.move_id.quantity if row.move_id in moves else 0.0
        back = wizard._create_return()
        self.browse()._validate_picking(back)
        return back


class StockBookComponent(models.Model):
    """A component a filling or production line uses: from the recipe, then
    corrected to what was really used."""

    _name = "odin.stock.line.component"
    _description = "Stock Book component"
    _order = "sequence, id"

    line_id = fields.Many2one("odin.stock.line", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer()
    product_id = fields.Many2one("product.product", required=True, domain=[("is_storable", "=", True)])
    uom_id = fields.Many2one(related="product_id.uom_id")
    qty = fields.Float(digits="Product Unit")
    from_recipe = fields.Boolean(readonly=True)

    def _check_draft(self, lines):
        if not self.env.context.get("odin_stock_book_posting") and lines.filtered(lambda l: l.state != "draft"):
            raise UserError(_("A posted line cannot be changed. Add a Correction line instead."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_draft(self.env["odin.stock.line"].browse({v["line_id"] for v in vals_list if v.get("line_id")}))
        return super().create(vals_list)

    def write(self, vals):
        self._check_draft(self.line_id | self.env["odin.stock.line"].browse(vals.get("line_id")))
        return super().write(vals)

    def unlink(self):
        self._check_draft(self.line_id)
        return super().unlink()
