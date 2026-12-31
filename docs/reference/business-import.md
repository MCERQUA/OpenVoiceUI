# Import a spreadsheet export

Use a verified business owner sign-in or that business's agent key. The business comes from the authenticated server context. Staff, unverified logins, local anonymous sessions and platform admins cannot use this import. The existing JSON migration endpoint keeps its own access rules.

## 1. Review the proposed mapping

Export one sheet at a time as comma-delimited UTF-8 CSV. Send a JSON body to `POST /api/biz/v1/import/spreadsheet`. Supply a filename only. The server never opens a caller-supplied path. Convert workbook files to CSV before upload. Preserve leading zeros in phone numbers, SKUs and job numbers when exporting.

```json
{
  "source": "customers.csv",
  "collection": "contact",
  "csv": "Customer Name,Mobile,Notes\nExample,5550100001,Keep upright\n"
}
```

The response includes `headers`, supported `fields`, `proposed_mapping`, `missing` and the number of data rows. Review the suggested order for split names and phone columns. Other ambiguous suggestions remain unmapped. Review the full export because **all original columns, including unmapped cells, are retained**. Exclude credentials, payment data and unrelated personal information before sending.

| Collection | Required fields | How records match |
| --- | --- | --- |
| `contact` | `name` or `company_name`, plus `phone`, `email` or `address` | Phone first, then email. Without a usable phone or email, match the pair of name and address. Ignore surrounding spaces and case. Phone comparison ignores punctuation and the leading 1 in 11-digit numbers. |
| `job` | `title`, `job_number` | Exact trimmed job number. To link customers, import contacts first and map phone or email on jobs. When mapped, each row must identify a single existing customer. |
| `product` | `name`, `sku` | Exact trimmed SKU. Optional `unit_cost` accepts unsigned decimal amounts with up to four decimal places. A selling price is a separate value and has no automatic mapping. |

## 2. Preview changes

Send the same request with an explicit mapping from field names to exact headers.

```json
{
  "source": "customers.csv",
  "collection": "contact",
  "csv": "Customer Name,Mobile,Notes\nExample,5550100001,Keep upright\n",
  "mapping": {"name": "Customer Name", "phone": "Mobile"}
}
```

Contact exports can also map `name` and `phone` to ordered lists of headers. Each header can be used only once. For example, preview a household export with this request.

```json
{
  "source": "households.csv",
  "collection": "contact",
  "csv": "First Name,Last Name,Company,Mobile,Home Phone,Email,Address,Notes\nPat,Sample,,5550100001,,,1 Way,Call first\nLee,Sample,,,5550100001,,1 Way,\n",
  "mapping": {
    "name": ["First Name", "Last Name"],
    "company_name": "Company",
    "phone": ["Mobile", "Home Phone"],
    "email": "Email",
    "address": "Address",
    "notes": "Notes"
  },
  "same_phone_other_name": "skip"
}
```

The importer joins nonblank name parts with one space, falling back to the mapped company if they are all blank. The contact schema still requires a name. It takes the first valid phone, keeping other numbers and malformed phone or email values in the new contact’s notes beside their header names. If no usable phone or email remains for a supplied channel, the row lists `imported_without_phone` or `imported_without_email` in `warnings`. The first warning replaces `created` as the row reason. Rows with only malformed channels and no address still import, but only exact replay can identify those rows reliably. A row with no phone, email or address at all is skipped.

A shared phone with a different name and no matching email produces the reason `same_phone_other_name`. The default `skip` lists the row for review. To import distinct people, preview the same file with `"same_phone_other_name": "create"`, then use that option on apply. It applies to every such row in the request. Conflicting identities and ambiguous matches still require review. Once two customers share a phone, include an email to identify the correct customer in job exports.

The importer runs against a copy of the database. Check that `new + matched + skipped = total`. The `summary` line reports new, matched and skipped rows. For contacts, `same_phone_other_name` counts the affected rows separately. Those rows already contribute to `skipped` or `new` according to the policy. Each result in `rows` lists the CSV record number (header is 1), outcome and reason. Resolve skipped rows before applying if every row must import. Ambiguous identities, conflicting links, missing identifiers and detected card numbers are skipped. Invalid headers, missing mapped columns and unsupported fields refuse the entire file with HTTP 422. Query parameters cannot switch this route to apply.

## 3. Apply explicitly

Send the reviewed payload to `POST /api/biz/v1/import/spreadsheet/apply`. The mapping is mandatory. The importer checks current data again under a write lock, so the counts can change after preview. It creates new records, leaves matched fields unchanged and commits valid rows together. A failure saving provenance rolls back the transaction.

New and matched records receive a linked `spreadsheet_import` activity with the filename, row number, original decoded cells and mapping. Repeating the same payload adds no duplicate records or activity for previously imported rows. A changed source name, row position, mapping or cell content can create another provenance entry on a match.

The JSON request limit is 1 MiB. Split large exports into distinct filenames with at most 5,000 data rows, 100 columns and 1,024 total header characters per file. Use unique, nonblank headers. Standard CSV quoting supports embedded commas and newlines.
