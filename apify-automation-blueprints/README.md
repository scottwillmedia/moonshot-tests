# Scheduled Apify runs to a spreadsheet: n8n workflows and Make.com blueprints

Running a data Actor once by hand is easy. The useful part is running it on a schedule and getting a clean table out the other end, without copying results around. This folder has importable workflows that do that for six small pay-per-event Actors: start the Actor, wait for it to finish, read its dataset, keep the rows that matter, and write them to a CSV file (n8n) or a Google Sheet (Make).

Each workflow is a starting point. The sample inputs are the ones published as example tasks on the Actor pages, and you swap in your own list.

## What's here

| Use case | Actor | n8n workflow | Make blueprint | Suggested schedule |
|---|---|---|---|---|
| Weekly supplier / customer KYB check (registry status, EU VAT via VIES, LEI) | [Company Verifier](https://apify.com/cedar_and_comet/company-registry-verifier) | [`n8n/company_verifier_n8n_workflow.json`](n8n/company_verifier_n8n_workflow.json) | [`make/company_verifier_make_blueprint.json`](make/company_verifier_make_blueprint.json) | weekly |
| Weekly target-account hiring watch | [Hiring Signals](https://apify.com/cedar_and_comet/hiring-signals) | [`n8n/hiring_signals_n8n_workflow.json`](n8n/hiring_signals_n8n_workflow.json) | [`make/hiring_signals_make_blueprint.json`](make/hiring_signals_make_blueprint.json) | weekly |
| Weekly competitor ad changes (Google, Bing) | [Competitor Ad Tracker](https://apify.com/cedar_and_comet/competitor-ad-tracker) | [`n8n/competitor_ad_tracker_n8n_workflow.json`](n8n/competitor_ad_tracker_n8n_workflow.json) | [`make/competitor_ad_tracker_make_blueprint.json`](make/competitor_ad_tracker_make_blueprint.json), plus an [async variant](make/competitor_ad_tracker_make_blueprint_async.json) for long runs | weekly |
| Daily competitor store price and launch watch | [Store Price & Launch Tracker](https://apify.com/cedar_and_comet/store-price-launch-tracker) | [`n8n/store_price_launch_tracker_n8n_workflow.json`](n8n/store_price_launch_tracker_n8n_workflow.json) | [`make/store_price_launch_tracker_make_blueprint.json`](make/store_price_launch_tracker_make_blueprint.json) | daily |
| Weekly digest of new add-on / plugin reviews | [App Review Miner](https://apify.com/cedar_and_comet/app-review-miner) | [`n8n/app_review_miner_n8n_workflow.json`](n8n/app_review_miner_n8n_workflow.json) | [`make/app_review_miner_make_blueprint.json`](make/app_review_miner_make_blueprint.json) | weekly |
| Sold-price report from your own eBay sales export | [eBay Sold Price Checker](https://apify.com/cedar_and_comet/ebay-price-checker) | [`n8n/ebay_price_checker_n8n_workflow.json`](n8n/ebay_price_checker_n8n_workflow.json) | [`make/ebay_price_checker_make_blueprint.json`](make/ebay_price_checker_make_blueprint.json) | weekly or on demand |

## How a workflow runs

```
trigger (schedule or manual)
   -> run the Actor and wait until it finishes
   -> check the run status is SUCCEEDED
   -> read the run's default dataset
   -> keep the useful row type and flatten nested fields
   -> CSV file (n8n) or rows appended to Google Sheets (Make)
```

The same three API calls sit underneath both tools:

1. `POST /v2/acts/{actorId}/runs` starts the run.
2. `GET /v2/actor-runs/{runId}?waitForFinish=60` waits up to 60 seconds for it to finish; call it again if the run is still going.
3. `GET /v2/datasets/{defaultDatasetId}/items` returns the results.

The official integrations wrap these calls, so the workflows use them instead of raw HTTP where possible.

## n8n setup

1. Install the community node **Apify** (`@apify/n8n-nodes-apify`): *Settings > Community nodes > Install*. On self-hosted n8n you can also install it with npm.
2. In n8n, choose *Import from file* and pick one of the files in `n8n/`.
3. Create an **Apify API** credential with your own Apify API token (Apify Console > Settings > API & Integrations). Open both Apify nodes and select it. The imported credential is an empty placeholder.
4. Open **Run Actor** and edit the JSON input (your companies, stores, competitors or apps).
5. Click **Run now (manual)** once and check the CSV output. Then turn the workflow on to use the schedule.

Notes:
- **Run Actor** has *Wait for finish* switched on, so the workflow waits for runs of any length (up to the Actor's own timeout).
- *Max cost per run* is set on each Run Actor node (US$1 or US$2) as a safety cap. Raise it if you send large lists.
- The last node writes a CSV file. To append to Google Sheets instead, replace **Convert to CSV** with a Google Sheets node set to *Append row*.
- The schedule uses the workflow's timezone (n8n defaults to the instance timezone).

## Make.com setup

1. Create a new scenario. Open the **...** menu > **Import Blueprint**, and pick a file from `make/`.
2. In the two Apify modules, choose your own Apify connection (API token or OAuth). Connections are not included in a blueprint.
3. In **Add a row** (Google Sheets), choose your Google connection, spreadsheet and sheet tab, and add a header row. The suggested column names are in the note attached to that module.
4. Edit the Actor input in **Run an Actor**.
5. Click **Run once**, check the sheet, then set the scenario schedule.

Notes:
- The main blueprints run the Actor synchronously, so Make waits for it to finish. Make's own Apify docs list a limit of about 120 seconds for synchronous runs. Most runs of these Actors finish well within that, but the Competitor Ad Tracker's default platform test took about 213 seconds.
- For longer runs use [`make/competitor_ad_tracker_make_blueprint_async.json`](make/competitor_ad_tracker_make_blueprint_async.json). It starts the Actor asynchronously, then calls `GET /v2/actor-runs/{runId}?waitForFinish=60` up to three times (about 3 minutes in total). Put your Apify API token in the `Authorization` header of those three HTTP modules, in place of `YOUR_APIFY_API_TOKEN`.
- Each blueprint only continues if the run status is `SUCCEEDED`, and only writes the row type that belongs in the sheet (for example, product rows rather than store-report rows).

## Costs

The Actors are pay-per-event. Prices below are the live prices as of Dec 24, 2026; check the Actor page before relying on them.

| Actor | Price per event |
|---|---|
| Company Verifier | US$0.003 per company record, US$0.001 per VIES VAT check, US$0.00005 per start |
| Hiring Signals | US$0.02 per company signal, US$0.001 per job row, US$0.00005 per start |
| Competitor Ad Tracker | US$0.003 per ad record, US$0.01 per competitor brief, US$0.00005 per start |
| Store Price & Launch Tracker | US$0.002 per product row, US$0.05 per store report, US$0.00005 per start |
| App Review Miner | US$0.001 per review, US$0.10 per app insights report, US$0.00005 per start |
| eBay Sold Price Checker | US$0.05 per price report, US$0.001 per listing row (opt-in), US$0.00005 per start |

Each Actor also has a minimum "maximum cost per run" setting on Apify (US$0.10 to US$1.00), which limits how low you can set the cap.

## Limits worth knowing

- Company Verifier covers official registers in Norway, Finland, France, Czechia, Estonia, Poland, Brazil and the UK (UK needs your own free Companies House key). Germany, the Netherlands, Italy, Spain and the US have no free official company API, so for those it falls back to VIES and the LEI index.
- Hiring Signals reads Greenhouse, Lever, Ashby, Workable, Recruitee and SmartRecruiters boards. It does not cover Workday.
- Competitor Ad Tracker reads Google through an unofficial public endpoint that may change. Bing and Snapchat only publish ads shown in the EU/EEA.
- Store Price & Launch Tracker reads public Shopify storefront product feeds. Stores that turn off that feed can only be watched at page level.
- eBay Sold Price Checker only analyses sales data you provide (for example your Seller Hub export). It does not read eBay pages.

## Licence

MIT. See [LICENSE](LICENSE).
