# Nabd News / نبض نيوز

A Flask news-discovery and briefing site with Arabic and English editions, PostgreSQL/Supabase persistence, bounded Gemini assistance, and item-level image rights and relevance checks.

- Public site: [nabd-news.onrender.com](https://nabd-news.onrender.com/).
- [دليل التشغيل بالعربية](docs/OPERATIONS_AR.md).
- [Publisher and image-source policy](SOURCES.md).
- [AdSense, human review and privacy setup](ADSENSE_SETUP.md).
- [Public/mobile API](API.md).

This README describes the repository's current behavior and deployment configuration. It does not certify that a particular commit is live, that external API quotas are available, or that AdSense has approved the site. Deployment verification must compare the running `/healthz` commit with the intended Git commit.

## How the system works

| Stage | Behavior |
| --- | --- |
| Discover | Read eligible publisher RSS first, then use bounded publisher-restricted Google reserves for missing/weak category-language lanes and periodic diversity checks. Google News is a discovery transport, not the credited reporter. |
| Validate | Check source/domain/category/language, publication freshness, duplicates, rights restrictions and whether the source excerpt supports a useful brief. Do not scrape full publisher articles to reconstruct reporting. |
| Queue | Persist eligible items in `world_pulse_runtime_state`. Admission balances languages and categories; language cursors survive restarts. Publication alternates available Arabic/English lanes. |
| Prepare | Use Gemini to prepare source-grounded titles, summaries and details. Keep valid per-story responses even if another item in the same batch fails. Do not invent missing information. |
| Persist | Save the article to `world_pulse_articles` before optional image discovery. A failed database write does not count as successful publication. |
| Illustrate | Search eligible catalogues, verify item rights at the original source, review image pixels for topic/safety, and store validated bytes and rights in Supabase. Otherwise use local topic-specific SVG art. New Gemini image generation is disabled in both automatic and admin paths. |
| Serve | Use bounded archive/display caches and indexed article lookups. Ordinary page reads do not start image-search work. Search and old permalinks can reach the permanent archive beyond the homepage window. |
| Review for ads | An authenticated person can separately approve a specific article language/version for advertising. Automatic processing never creates human approval. |

Core implementation: `app.py` handles ingestion, persistence, rendering and administration; `news_sources.py` records source observations; `image_sources.py` validates licensed images; `newsroom_operations.py` owns durable leases, run history and admin protections; `newsroom_backup.py` provides bounded application snapshots and empty-database recovery; `editorial_review.py` handles review records/version matching; `public_api_v1.py` registers the additive public/mobile API.

### Language, content and source rights

The Arabic edition displays Arabic-origin stories; the English edition displays English-origin stories. Stored secondary translations do not justify silently mixing source-language editions. Each story retains its source link and identity. Headline-only/restricted and insufficient-detail records are not promoted to substantive public articles. An old thin-story permalink may redirect to its safe original publisher instead of serving an empty article page.

The public article gate requires a distinct native-language summary and substantive details. Defaults are 320 characters and 45 words after removing a repeated summary prefix, plus language and distinctiveness checks. These are internal safeguards, **not Google AdSense minimums or proof of originality**.

Original RSS evidence is stored separately as `source_title`, `source_excerpt` and `source_excerpt_captured_at`. Archive repair does not feed a previous generated summary back to the model as if it were new publisher evidence. A legacy record becomes eligible for repair only after actual source evidence is available again. Native-language completeness is checked independently of optional secondary translation; a missing translation alone does not repeatedly consume repair capacity. Failed/unsupported archive repairs are deferred for 30 minutes through `editorial_retry_after`.

Per-language `content_origin_ar` / `content_origin_en` record actual successful AI assistance, a source-excerpt fallback or an administrator edit. Legacy records without evidence keep `unknown` origin; text length and the presence of a translation do not prove how a story was written. The page and API disclose the effective origin. An administrator edit is not a human advertising approval, and changing the origin disclosure invalidates a prior review just as changing the text does.

Publisher access is controlled by the source policy. Listing a publisher does not establish permission to republish its article or images. `CONTENT_LICENSE_APPROVED_DOMAINS` must represent a genuine, retained permission review, not a technical workaround. See [SOURCES.md](SOURCES.md).

## Cadence and durable state

- The running scheduler checks every 30 seconds by default and starts after the first request, with a default 30-second startup delay.
- Publishing processes at most **one new queued item per five-minute tick**. This limit is fixed in code; changing an old environment variable does not increase it.
- Discovery defaults to every **15 minutes**, inspecting up to 96 candidates and admitting at most three new eligible items per scan. The default pending capacity is 60.
- Intake favors underrepresented language/category lanes rather than simply taking the newest three items regardless of language. Substantive direct RSS evidence is prioritized over headline-only Google discovery metadata.
- Dated RSS entries older than 72 hours or excessively future-dated entries are rejected. Pending items are rechecked for freshness, enabled sources and domain consistency. Removing an unusable queue candidate does not delete a published archive article.
- One eligible incomplete archive article can share a compact editorial request with the new candidate. A failure on one candidate must not discard a valid result for another.
- The five-minute cadence allows at most 12 new items per hour while the service is running and sufficient eligible material is available; it does not guarantee that volume.

The queue, cooldown state, review decisions, articles and cached image bytes live in PostgreSQL/Supabase. Local `/tmp` snapshots and process memory are disposable performance caches. Cache size and freshness limits are not archive-retention limits. The homepage uses bounded category/language slices (default 60 rows per category/language), so the number currently shown is not the total number retained in the archive.

News and image background jobs share a PostgreSQL row lease, with ownership checked in the same transaction as their writes. Expired owners cannot revive their lease or overwrite the new owner's queue. Source failures/cooldowns and the latest 120 operation runs survive restarts. The protected monitor distinguishes queue age, source yield, stage results and per-provider image failures; missing historical admission times remain unknown.

## Gemini and the six keys

The configuration reads `GEMINI_API_KEY`, numbered `GEMINI_API_KEY_1` through `GEMINI_API_KEY_6`, and supported legacy aliases; repeated values are deduplicated. Six configured keys are fallback credentials, not six concurrent agents, six models or six guaranteed quota pools.

Editorial attempts use the configured model sequence `GEMINI_MODEL`, `GEMINI_FALLBACK_MODEL_2`, then `GEMINI_FALLBACK_MODEL`. The repository currently names `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite` and `gemini-3.8-flash` in that order. These are configuration values, not a guarantee that each project has access to each model. Verify model access and active limits in the owner's Google account before changing models.

The default editorial budget is six external calls per refresh; success stops the fallback chain and hidden SDK retries are disabled. Credential/model cooldowns distinguish 429 quota failures, authentication failures, transient server faults and invalid structured responses. A 429 is not automatically evidence of a billing defect. The account's structured quota/retry details and AI Studio limits determine the next step. Google applies [Gemini limits per project, not per API key](https://ai.google.dev/gemini-api/docs/rate-limits); additional keys in one project do not multiply that quota.

Keys also support image pixel review and, when enabled, image generation. A separate `GEMINI_IMAGE_API_KEY` is supported for the image path. Image calls have their own bounded attempts, timeouts and budgets. Neither this repository nor its tests prove live quota is currently available. API-key values must remain in deployment secrets and must not appear in logs, documentation or commits. The active editorial path uses Gemini; a legacy Groq helper is present but is not called by that publishing path.

If every permitted attempt fails, preserve genuine source information and retry later. Thin source fallback is not padded with invented prose to pass the display or advertising gates.

## Image behavior

The eligible providers include Wikimedia Commons, Openverse, Library of Congress, NASA, topic-appropriate museum/Wellcome collections, optional Smithsonian Open Access, and explicitly approved press-kit assets. Unsplash and Pexels APIs and generic random-photo selection are not used. See the provider-specific policy in [SOURCES.md](SOURCES.md).

A candidate needs item-level reuse evidence, metadata relevance, image decoding and Gemini pixel review for story relevance and general-news suitability. Up to three ranked candidates can be reviewed; an unsafe first candidate need not prevent a different safe candidate from being considered. Missing or failed review never authorizes an unreviewed external image URL.

Verified immutable local images are retained during transient provider/reviewer failures or a skipped lookup budget. An explicit unsafe/off-topic verdict removes the image from the article's display. Cooperative operation deadlines bound searching, review and generation; worker copies prevent a late result from changing an article after its task ended. Image failures do not undo a saved article.

`GEMINI_IMAGE_GENERATION_ENABLED` and `ADMIN_GEMINI_IMAGE_GENERATION_ENABLED` both default to `false`; keep both disabled in Render. Existing generated-image bytes and their disclosure remain available, along with text assistance and visual review. New catalogue photos retain a separate `rights_record` and are labelled as reference imagery, with source, licence and modification disclosure. Openverse results require confirmation from the original Flickr or Commons record before caching. When no verified asset is available, the site serves its own topic/title SVG art. Image rights, photographer attribution and contextual restrictions still need real editorial judgment; automated checks are not legal clearance. See [the image operating guide](docs/IMAGES_AR.md).

### Current resource limits

| Setting | Code default | Repository Blueprint |
| --- | --- | --- |
| Gunicorn | Explicit start command below | 1 worker, 4 threads |
| `DB_MAX_CONCURRENT_CONNECTIONS` | 3 per worker | Code default |
| `MAX_IMAGE_UPLOAD_BYTES` | 20 MiB; configurable up to 30 MiB | 20 MiB |
| `MAX_SOURCE_IMAGE_BYTES` | 12 MiB; configurable up to 20 MiB | 8 MiB |
| `MAX_IMAGE_PIXELS` | 8 million | 6 million |
| `MAX_IMAGE_LOOKUPS_PER_REFRESH` | 2 | 1 |
| `IMAGE_REVALIDATION_BATCH_SIZE` | 2 | 1 |
| `IMAGE_ENRICHMENT_BATCH_TIMEOUT_SECONDS` | 75 seconds | 75 seconds |
| `IMAGE_RETRY_AFTER_HOURS` | 1 hour | Code default |
| `IMAGE_CACHE_MAX_AGE_HOURS` | 6 hours | Code default |

A live Dashboard override can differ from `render.yaml`; inspect the active service before reporting its resource configuration. The one-worker target permits up to three application DB connections concurrently at the default cap, not six. This limit does not include unrelated clients or services.

## Rendering, privacy and advertising

The frontend uses checked-in compiled `static/css/site.css`, plus local assets. `npm run build:css` regenerates Tailwind at build time. There is no browser Tailwind CDN. The normal reader interface has no manual refresh button or recurring `/api/news-status` polling; a page does not reload itself just because a background update completed.

Google Analytics loads only after explicit visitor permission through the bilingual privacy controls. Refusal, expiry, property changes and withdrawal are handled by `static/js/privacy-preferences.js`. The existing GA property remains configurable through `GA_MEASUREMENT_ID`; `ANALYTICS_ENABLED=false` disables it. This analytics preference is separate from an advertising CMP.

AdSense is off by default. Enabling the account flags does not monetize an unreviewed article. `/admin/editorial-review` provides explicit, CSRF-protected per-language human approval and revocation tied to the content/source/image version. Home/search/legal/error screens stay without ad requests. The public verification meta tag and `/ads.txt` can remain available with the real publisher ID while ad serving is disabled. See [ADSENSE_SETUP.md](ADSENSE_SETUP.md) for the mandatory account/editorial work, policy sources and limits of these safeguards.

## Deployment and scheduling

`render.yaml` defines the Python web-service target:

```bash
pip install -r requirements.txt
```

Start command:

```bash
gunicorn --workers 1 --threads 4 --timeout 90 --bind 0.0.0.0:$PORT app:app
```

Required deployment secrets/settings include `FLASK_SECRET_KEY`, `SUPABASE_POOLER_URL` or `DATABASE_URL`, the intended Gemini keys, and a strong `ADMIN_PANEL_PASSWORD` (legacy `ADMIN_PASSWORD` remains accepted). The Blueprint sets `SESSION_COOKIE_SECURE=true`. Use Supabase's correct project credentials; the application normalizes the shared pooler port and removes unsupported URI options, but cannot repair an invalid password or username.

The existing `.github/workflows/world-pulse-automation.yml` schedule is **`7,22,37,52 * * * *` UTC**, every 15 minutes. It wakes/checks the web service and its scheduler; it is not a guarantee of exact execution or continuous uptime. The workflow checks the expected commit, language pages, health, database status and sampled routes. Additional load/browser jobs run on applicable pushes/manual runs. GitHub documents that [scheduled workflows can be delayed](https://docs.github.com/en/actions/reference/workflows-and-actions/events-that-trigger-workflows#schedule).

An independently configured scheduler can instead run `python trigger_news_refresh.py` with `NEWS_REFRESH_TARGET_URL` and the same private `NEWS_REFRESH_WEBHOOK_TOKEN` (at least 32 characters) configured on the web service. It calls `POST /api/internal/refresh` with the token in a header, not a URL. Only disable the in-process scheduler after verifying the external schedule. The trigger alone does not provision a Cron service, incur an authorized purchase or establish a reliable scheduler.

**Free hosting is not a 24/7 service guarantee.** Render documents idle spin-down after 15 minutes, possible restarts and loss of local files; its free plan also has special asleep `/robots.txt` behavior and SMTP restrictions. Durable Supabase state protects the archive, but code cannot make a sleeping process execute work. Read [Render's current free-instance limitations](https://render.com/docs/free) when choosing an availability plan.

## Useful routes

| Route | Purpose |
| --- | --- |
| `/?lang=ar` / `/?lang=en` | Source-language editions, category filters and pagination |
| `/search?q=...` / `/article/<slug>` | Search and permanent story links |
| `/page/editorial`, `/page/about`, `/page/privacy`, `/page/terms` | Publishing, identity and policy information |
| `/contact` / `/copyright` | Contact and rights reporting; direct email remains available without SMTP |
| `/admin/articles` / `/admin/audit` | Protected archive editing and read-only audit |
| `/admin/editorial-review` | Protected explicit human review and advertising readiness |
| `/admin/monitor` / `/admin/sources` | Protected runtime/source/image controls |
| `/admin/backup` | Protected, CSRF-checked download of a complete bounded application-data snapshot |
| `/healthz` / `/api/news-status` | Process/commit health and nonsecret cached runtime status |
| `/robots.txt`, `/sitemap.xml`, `/news-sitemap.xml`, `/ads.txt` | Crawlers, search and seller verification |
| `/media/catalogued/<id>`, `/media/generated/<id>`, `/media/editorial.svg` | Persistent approved images and local artwork |
| `/api/v1/...` | Additive public/mobile API; see [API.md](API.md) |

## Local development and checks

```bash
npm install --no-audit --no-fund
npm run build:css
python -m pip install -r requirements.txt
NEWS_AUTO_FETCH=false NEWS_SCHEDULER_ENABLED=false python app.py
NEWS_AUTO_FETCH=false NEWS_SCHEDULER_ENABLED=false python -m unittest discover -s tests -v
```

Provide local database credentials only for the integration work that needs them. Keep test caches isolated when running multiple suites in parallel. The privacy regression includes executable Node tests of consent behavior, not only markup checks.

CI also uses a disposable PostgreSQL 17 service through `NABD_TEST_DATABASE_URL`. Real database tests require loopback and a dedicated test database; the operations tests require the name `nabd_test`. Backup and RLS tests create/drop disposable databases and roles using the local test service's superuser, or a test role with the required `CREATEDB`/`CREATEROLE` privileges. These tests are skipped when the explicit test variable is absent. Never point it at production.

The ten newsroom tables are private to the server connection: the schema enables RLS and revokes table/owned-sequence privileges from `PUBLIC`, `anon` and `authenticated`, retaining owner and `service_role` access. Public readers and mobile clients continue through Flask's routes. Other project tables and global default privileges are unchanged.

The backup command and recovery procedure are documented in [the operations guide](docs/OPERATIONS_AR.md). Downloads cover `public.world_pulse_*` data, including stored image bytes, but not provider account settings, deployment secrets, external Storage objects or separate tables such as optional device registrations. Export refuses a connection whose row security would silently filter the snapshot. Manual export does not configure recurring off-site backups. Restore requires an isolated, initialized empty application database and does not overwrite the live archive.

Unit tests verify controlled behavior and regressions. They do not prove that the live database is reachable, individual images are legally cleared, a remote model has quota, the correct commit is deployed, or Google has approved the site. Verify those through the protected monitor, safe logs, actual account state and deployed route checks; record the observed results separately.
