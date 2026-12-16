"""The inpatient limit on APA's child-only plan, installed without one.

Its heading, ``Inpatient – child-only cover``, names no limit, and the cover
limit was read from the heading: so the plan's quotations printed a dash for
Cover limit, and a comparison a dash for Inpatient limit, where the other
child-only limits print theirs. The limit is the one of the cover the plan
quotes, as Cover Quotes sets it on the plans it makes.

The template is noupdate, so loading the data does not reach it. A limit
already set is left as it is. Quotations already made keep what they were
sent with.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

MODULE = "odin_bizsure_quotes"
TEMPLATE = "sot_apa_jamii_plus_child_only_cover"


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    template = env.ref("%s.%s" % (MODULE, TEMPLATE), raise_if_not_found=False)
    if not template:
        return
    fixed = 0
    section = None
    for line in template.sale_order_template_line_ids.sorted(lambda l: (l.sequence, l.id)):
        if line.display_type == "line_section":
            section = line if line.benefit_key == "inpatient" and not line.cover_limit else None
        elif section and line.product_id and line.product_uom_qty \
                and line.product_id.odin_rate_limit:
            section.cover_limit = line.product_id.odin_rate_limit
            section = None
            fixed += 1
    _logger.info("%s: inpatient limit set on %s child-only plan heading(s)", MODULE, fixed)
