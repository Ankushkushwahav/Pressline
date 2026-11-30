# Pressline

Pressline is a web-to-print platform for the **Digital Heroes Level 2** assignment. It includes a public storefront, a customer artwork and order dashboard, and a production console. The storefront uses lightweight browser JavaScript. The Python API keeps pricing, permissions, payments and artwork generation on the server.

## Run on a computer

Use Python 3.12 on Windows, macOS or Linux. From the extracted `pressline` folder, create an environment and install the dependencies.

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:DEMO_MODE = "1"
.\.venv\Scripts\python.exe run.py
```

macOS or Linux:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
DEMO_MODE=1 .venv/bin/python run.py
```

Open [http://localhost:8000](http://localhost:8000). Local demo mode uses SQLite and records simulated payments. It does not need cloud credentials.

| Role | Local email | Local password |
| --- | --- | --- |
| Customer | customer@example.test | LocalPrint2026! |
| Administrator | admin@example.test | LocalAdmin2026! |

The sign-in page also provides one-click local demo logins. Hosted evaluation accounts are seeded separately. The local credentials and payment simulator are disabled on Vercel.

## Deploy on fresh accounts

1. Create a dedicated Vercel account and a new Supabase project for this assignment. Run `schema.sql` in the fresh Supabase SQL Editor. This creates the service-only data table, revision-guarded write function and private production bucket.
2. Obtain the Supabase project URL and a server-side **secret key** under Project Settings → API Keys. The application uses the modern `sb_secret_…` key. Keep the key in a private terminal environment for seeding and in Vercel’s sensitive production variables. Never put it in browser code, Git, an issue or a message.
3. On a computer signed into the fresh Vercel account, link this source directory using `npx vercel@latest link`. Select **Other**, keep the root at this directory and use the checked-in `vercel.json`. The output directory is `public` and the Python function is at `api/index.py`.
4. Set the production variables listed below in Vercel. Set `APP_ORIGIN` to the exact public HTTPS origin with no path. If the domain is assigned only after the first deploy, set the value and redeploy. Confirm that Deployment Protection allows public visitors to open the production URL.
5. Configure Stripe in **test mode** for evaluator transactions. Set `STRIPE_SECRET_KEY` to the test secret. Register an event destination at `https://YOUR-PROJECT.vercel.app/api/index?action=webhook` for `checkout.session.completed` and `checkout.session.async_payment_succeeded`. Set `STRIPE_WEBHOOK_SECRET` to that destination's signing secret. A successful return from Stripe is informational. The backend changes an order to paid after checking the signed webhook, Checkout Session reference, currency and amount.
6. Verify a sender domain in Resend, create a sending key and set `RESEND_API_KEY` and `EMAIL_FROM`. Checkout, proof changes and production updates send email to the address on the order. Run at least one end-to-end order using an inbox you can check for delivery.
7. From a private shell with `SUPABASE_URL` and `SUPABASE_SECRET_KEY` exported, seed the evaluator accounts. The script prompts for each new password without displaying it.

   ```bash
   python seed.py admin admin@YOUR-DOMAIN "Production Evaluator"
   python seed.py customer customer@YOUR-DOMAIN "Customer Evaluator"
   ```

8. Run `npx vercel@latest deploy --prod`. Open the production URL in a signed-out window and complete the checks below on both roles. Give the evaluators the production URL and their seeded credentials through the assignment’s submission channel.

| Production variable | Purpose |
| --- | --- |
| `APP_ORIGIN` | Exact HTTPS origin for checkout callbacks and write-origin checks |
| `SESSION_SECRET` | Random session signing secret. Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `SUPABASE_URL` | Fresh project's HTTPS URL |
| `SUPABASE_SECRET_KEY` | Service-only Supabase secret API key |
| `STRIPE_SECRET_KEY` | Stripe test secret key |
| `STRIPE_WEBHOOK_SECRET` | Signing secret for the exact registered destination |
| `RESEND_API_KEY` | Server-side email sending key |
| `EMAIL_FROM` | From address on the verified domain |

Platform references: [Vercel Python runtime](https://vercel.com/docs/functions/runtimes/python), [Vercel CLI deploy](https://vercel.com/docs/projects/deploy-from-cli), [Supabase REST API](https://supabase.com/docs/guides/api/creating-routes), [Supabase private downloads](https://supabase.com/docs/reference/javascript/file-buckets-createsignedurl), [Stripe Checkout fulfillment](https://docs.stripe.com/checkout/fulfillment), and [Resend send email](https://resend.com/docs/api-reference/emails/send-email).

## Workflow and design decisions

- **Catalogue and pricing.** Six configurable products share one integer-pence pricing formula. The formula combines setup, area, material and quantity, then applies a 12% volume discount from 100 and 20% from 500 to the quantity charge. The customer sees unit, net, VAT and total before checkout. The published assignment omits the market and exact bands. This build assumes GBP, GB shipping collection and a 20% VAT rate for evaluation. Prices and materials are evaluation data.
- **Artwork.** Each template has text and background defaults. Up to 12 editable layers support position, size, rotation, fonts, ink and uploads. The editor shows an asynchronously refreshed server-rendered trim preview. Input PNG, self-contained SVG, single-page PDF and PDF-compatible AI are accepted up to 2 MB per file and about 3.9 MB per request after encoding. Illustrator AI files saved without PDF compatibility require re-export. Final output is raster artwork in a physical-size PDF and PNG, at 300 dpi. Bleed extends the design background and each PDF has trim and bleed boxes where applicable. Spot colour, ICC-managed CMYK and vector cut paths would require prepress specifications from the print shop. Laser and trophy products in this build produce artwork for the marked face.
- **Variable data.** CSV headers map to literal placeholders such as `{{number}}`. Each row is validated against text fitting and artwork bounds before a proof is saved. The editor lets the customer inspect each row, including each row of historic versions. A submitted dataset is limited to 25 rows, or 8 rows above 40,000 mm². Output batches are sized for hosted processing.
- **Proofs and orders.** An order snapshots the product and calculated price. Each proof is immutable. A change request opens a new revision for the customer or staff. Approval captures actor, version and time and locks the approved artwork. Reorder brings the approved artwork into a fresh quote with current pricing. Staff advance paid orders one stage at a time. Production requires proof approval. Completed jobs remain searchable in the archive.
- **Production and storage.** Approved, paid jobs produce order-scoped PNG/PDF ZIP archives on the first authorised staff download. Hosted archives are retained in the private Supabase Storage bucket. Only staff can request a signed download link, which expires after 60 seconds. The same server rendering engine generates the previews and production artwork.
- **Database and isolation.** `press_records` has a composite primary key of `kind,id`, a compare-and-swap revision and a JSON object. User objects hold role, enabled state, profile and salted scrypt password hash. Order objects hold owner, configuration, price snapshot, payment state, immutable proof revisions and job events. Catalog objects hold managed product and template overrides. A service-only RPC applies writes with revision guards to avoid silently overwriting concurrent state. Customer records are scoped by account on the server. Signed sessions expire after 12 hours and use HttpOnly, SameSite and, on Vercel, Secure cookies. Signup can create customer accounts only.
- **Accounting and notifications.** The paid-order CSV uses Xero invoice fields and configurable deployment assumptions should be reviewed before importing, including revenue account `200` and tax code `OUTPUT2`. Payment receipts are available per paid job. Notifications use Resend when configured. Provider failures are logged for review. Email retries and a live Xero API connection are future extensions.
- **Growth path.** The API boundary can serve a separate mobile client. The record revisions preserve order consistency and an indexed owner field supports lookup. Before substantially larger workloads, move proof uploads to direct private object storage, use a production queue and worker, paginate the dashboard from the API, and introduce organisation membership and per-organisation purchasing permissions.
- **Gallery.** It contains original generated illustrations of example applications. Replace the six WebP cards with verified real client-work photography when the shop supplies it.

## Verification

Run `python tests/smoke.py`. It starts a local HTTP server and SQLite database in a temporary directory. It checks customer registration, role isolation, SVG/PNG/PDF/PDF-compatible AI, pricing, invalid inputs, proof revisions, per-row production, PDF geometry, download gating, reorder, invoices, admin updates and idempotent processing of a simulated signed Stripe event. It does not provision or test third-party provider accounts.

On the production deployment, verify the full buyer flow with an evaluator account and a Stripe test payment, then check the Resend delivery log and customer inbox. Complete the job with the administrator, confirm that the private ZIP downloads for the administrator and is denied for the customer, and check both a narrow phone viewport and a desktop viewport.
