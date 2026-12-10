# Business Documents

The company's own document formats, filled in by Odoo from the record each one
belongs to, on the company letterhead with that document's terms.

**Documents** (the app) shows one card per document, grouped Sales, Export,
Purchases, Stock and Internal. A card says what the document is for and where
it is printed from. Clicking it opens those records: open one, then **Print**.
Each Print menu offers only the documents that apply to that record, so a
receipt never offers a delivery note.

| Document | Printed from |
|---|---|
| Estimate | A quotation |
| Pro Forma Invoice | A quotation or sales order |
| Sales Invoice | A customer invoice (customer in Kenya) |
| Sales Receipt | A paid or part-paid invoice |
| Credit Note | A credit note |
| Delivery Note / Packing List | A delivery |
| Goods Replacement Note | A customer return |
| Commercial Invoice | A customer invoice (customer abroad) |
| Export Packing List | A delivery to a customer abroad |
| Request for Quotation | An RFQ (the Print RFQ button too) |
| Purchase Order | A confirmed purchase order |
| Goods Received Note | A receipt |
| Goods Return Note | A return to a supplier |
| Transfer Form | An internal transfer |
| Stock Count Sheet | Physical Inventory lines, one sheet for those selected |
| Requisition Form | A purchase request |
| Memo | Written in the app |

## Invoices signed with KRA elsewhere

An invoice signed with KRA in another system, QuickBooks say, carries that system's number in **Tax invoice no.** and the number eTIMS gave it in **CU invoice no.** (on the invoice, under the customer). The Sales Invoice, Credit Note, Sales Receipt, Commercial Invoice and the delivery's documents then print the tax invoice number as the invoice number, the CU invoice number under it, and Odoo's own number as *Our ref.*. A sales order reference that is the same number is not printed again as the order number. Stock Book's **Add sale** fills both in. Without a tax invoice number, Odoo's number is the invoice number, as before. An invoice or credit note posted with a tax invoice number is numbered with it, not by Odoo's sequence (posting again after Reset to Draft applies it too); *Our ref.* then prints only when Odoo's number is another.

## Document style

The **Delivery Note** follows the same style: on the Band, the company and the logo across the top with where the goods go on the right; the delivery date (no time), the order, invoice and vehicle; the lines with their cartons and pallets, no HS code; the totals; the **Terms of Delivery** beside what the buyer confirms on receipt; and a box for who received it with the buyer's stamp.

A delivery note carries its invoice's number: the invoice 89403's delivery note prints as Delivery Note 89403, and the invoice prints *Delivery note: 89403*. The transfer's own number (WH/OUT/...) is then printed as *Our ref.*; until the delivery is invoiced, the delivery note prints the transfer's number.

Where these documents replace Odoo's, Odoo's own **Print** on a done transfer (its delivery slip, with HS codes and a time stamp) is hidden: **Print Delivery Note**, **Print GRN** and the other buttons print the transfer's document, and a delivery slip printed by Odoo itself (auto-print on validating) is the transfer's document too.

The **Commercial Invoice** and the **Goods Received Note** follow it too. The commercial invoice keeps every field of the letterhead's, laid out again in landscape, edge to edge: the seller and the buyer in the band (with the payment terms and the CU number under the seller's PIN), the invoice's particulars, the bank and the countries, the shipment, the lines in both currencies, the weights beside the totals, both amounts in words, the terms and who authorised it with the company stamp. The GRN carries the supplier on the right, the day received (no time) and the supplier's references, the SKU, ordered and received quantities with a Remarks column, the terms, and boxes for the stores, quality and the supplier.

### Sales invoice

**Letterhead** (the default) prints the Sales Invoice on the company letterhead,
as the other documents. **Band** prints it with a shaded band across the top
of each page: the company's address and Tax ID on the left, with the
invoice's **Payment terms** and its **CU invoice no.** (once there is one)
under the PIN; the logo in the middle; the customer and their Tax ID on the
right. Then the title with the invoice number, a box with the dates (and
*Our ref.* when the number is QuickBooks's), the lines with each product's Barcode in a column of its own after the description (when any line's product has one; no SKU, and the letterhead prints the barcode beside the code), the totals by VAT
rate, and a box with how to pay beside the Terms & Conditions. The title,
the table's heading and the total are in the company's **Accent colour**.
The band reaches the page's edges: the invoice then prints on its own paper
format (*A4 portrait, edge to edge*). Both are set in Settings > Companies >
Documents > Sales invoice.

## Print buttons

Each record has a button for its documents, so no one has to find them in a
menu: **Print Delivery Note**, **Print Packing List** (export), **Print GRN**,
**Print Return Note**, **Print Replacement Note** and **Print Transfer Form**
on transfers; **Print Estimate** and **Print Pro Forma** on quotations;
**Print PO** on confirmed purchase orders (Print prints the RFQ, and once the
order is confirmed the purchase order); **Print
Requisition** on purchase requests; **Print Receipt** on paid invoices (Print
is the invoice, commercial invoice or credit note); **Print Count Sheet** on
the lines selected in Physical Inventory. The Stock Book prints them too: a
posted line's panel, and the notice after Add sale or Add purchase.

## Packing

A delivery has a **Packing** tab, and its Operations lines have Cartons,
Pallet and weight columns. Cartons and weights work themselves out from each
product's units per carton, net weight and weight; type over them as packed
and weighed (0 goes back to the product's figure), and type the pallet each
line is on and the delivery's pallets and volume. The tab lists the products
still missing what the packing list needs, with a link to fill them in. The
pack size prints from the product's Pack size or, when empty, from its name
(500 Ml prints 0.5 L).

## What is filled in from where

- **Letterhead**: the company's name, address, KRA PIN (Tax ID), phone, email,
  website and logo (Settings > Companies).
- **Payment details**: the M-Pesa paybill and account (Documents >
  Configuration > Letterhead & payment details) and the company's bank
  accounts in the document's currency, with their SWIFT code.
- **Terms**: per document (Documents > Configuration > Documents & terms).
  `{company}` prints as the company's name.
- **Export**: HS code and country of origin (product, Inventory tab, Odoo's
  own fields), KEBS permit, brand, pack size, net weight and units per carton
  (same place); gross weight is the product's Weight. Pallets and volume are
  typed on the delivery's Packing tab.

## Export invoices

An invoice for a customer in another country is an export invoice: it prints
as the commercial invoice, in the company's currency and the export currency
(USD), with the rate between them. The rate starts at Odoo's rate for the
invoice date (the CBK monthly average once the feed is on) and can be typed
over on the invoice, under the currency, while it is a draft. On an invoice
raised in USD the rate is Odoo's own invoice rate, so the accounts use the
rate the document prints.

## Replacing Odoo's documents

With *These documents replace Odoo's* on (the default), Print menus offer these
documents instead of Odoo's invoice, quotation, pro forma, purchase order,
RFQ, delivery slip, return slip and count sheet; Send & Print and the portal
use the company's invoice, commercial invoice and credit note; and the
quotation, pro forma, RFQ, purchase order and delivery emails attach them.
A journal or a customer can still name another invoice report.

## Issued documents

Every document printed or sent is listed under **Issued**: which document,
for which record and customer or supplier, by whom and when. An issued memo
keeps its PDF: reprints are that same copy.

## Memos

Anyone writes a memo. A Documents manager (Settings administrators are) issues
it: it is numbered `RINZ/MEMO/HR/2026/001` (the company's short name, the
department's code, the year) and locked. Where it asks, staff click *I have
read it*; the printed memo has a receipt table to sign.
