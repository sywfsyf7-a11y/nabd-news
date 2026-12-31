# Nabd News / نبض نيوز — publisher and image-source policy

Discovery uses configured publisher RSS feeds and publisher-restricted Google News RSS. The publisher named on a story and the verified publisher URL are the attribution; Google News is not presented as the reporter. Only the curated publisher lists below are eligible. Results are checked against the article's native language and section before they enter the durable Supabase queue. A substantive direct RSS excerpt is preferred to headline-only discovery metadata.

## Separate source-language editions

The Arabic edition displays Arabic-origin stories and the English edition displays English-origin stories. Stored secondary translations do not move a story into the other language's edition. Each edition uses the same eight sections: politics, economy, technology, gaming, sports, science, culture and world. Language/category balancing in discovery and publication prevents one busy source-language lane from monopolizing the queue; it cannot guarantee that every section always has fresh eligible news.

## Curated publisher list

The catalogue contains 57 distinct domains, 73 category/language memberships, and 19 direct RSS feeds. Sky News Arabia's verified `/sport/` and `/sports/` article paths provide a strong sports-category signal in ingestion and legacy display; this does not add a feed or change language and rights checks.

### 1. Politics
- Arabic: `aljazeera.net`, `alarabiya.net`, `skynewsarabia.com`, `aawsat.com`, `alquds.co.uk`, `wam.ae`, `spa.gov.sa`
- English: `bbc.com`, `reuters.com`, `apnews.com`, `politico.com`, `theguardian.com`

### 2. Economy and finance
- Arabic: `asharqbusiness.com`, `cnbcarabia.com`, `mubasher.info`, `argaam.com`, `aawsat.com`, `skynewsarabia.com`
- English: `bloomberg.com`, `ft.com`, `wsj.com`, `cnbc.com`, `marketwatch.com`

### 3. Technology and AI
- Arabic: `aitnews.com`, `tech-wd.com`, `arabhardware.net`, `aawsat.com`
- English: `theverge.com`, `techcrunch.com`, `wired.com`, `arstechnica.com`

### 4. Gaming
- Arabic: `saudigamer.com`, `arabhardware.net`
- English: `ign.com`, `gamespot.com`, `polygon.com`, `eurogamer.net`, `kotaku.com`

### 5. Sports
- Arabic: `filgoal.com`, `kooora.com`, `beinsports.com`, `yallakora.com`, `aawsat.com`, `skynewsarabia.com`
- English: `bbc.com`, `espn.com`, `skysports.com`, `theathletic.com`

### 6. Science and space
- Arabic: `nationalgeographic.com`, `aljazeera.net`, `aawsat.com`
- English: `nasa.gov`, `jpl.nasa.gov`, `space.com`, `livescience.com`, `scientificamerican.com`, `nature.com`

### 7. Culture and arts
- Arabic: `alaraby.co.uk`, `alarab.co.uk`, `aawsat.com`
- English: `lithub.com`, `artsy.net`, `theguardian.com`, `newyorker.com`

### 8. World news
- Arabic: `bbc.com`, `france24.com`, `dw.com`, `aawsat.com`, `skynewsarabia.com`
- English: `bbc.com`, `euronews.com`, `apnews.com`, `cnn.com`

A domain being listed means that the system may discover its eligible headlines in the section above; it does not guarantee that a publisher offers an RSS result, that a result is new, or that every form of republication is permitted. Each item still passes language, source-host, duplicate, category, and rights checks.

## Copyright-conscious editorial workflow

- RSS discovery uses publisher-targeted Google News queries and official RSS endpoints only where configured. It stores the original publisher URL, publisher identity, category, language, source excerpt, and publication time when available.
- The newsroom does **not** download full copyrighted articles in order to rewrite them to evade copyright. Gemini works from a limited headline and short source excerpt where that source's policy allows it, and produces a concise, independent brief with a separate headline, executive summary, and details supported by the supplied evidence. It must not invent facts or add unsupported background.
- A short excerpt is not enough evidence for a long report. When the feed material cannot support a reliable summary, the item stays concise and points readers to the publisher for details.
- BBC, Al Jazeera, Reuters, Associated Press, TechCrunch, ESPN, ScienceDaily, The Guardian, and The Athletic are configured headline-and-source-link-only by default unless the deployment records a separately reviewed licence in `CONTENT_LICENSE_APPROVED_DOMAINS`. For these sources, RSS descriptions are not passed to the editorial model. Legacy stored text from those publishers is not used to create a new summary.
- The headline-only setting is a conservative site rule, not legal confirmation that every publisher permits any reuse of its headline. A deployment override is not proof of permission. Keep written licence/permission evidence and check its scope before enabling broader use.
- The original publisher link appears on the story page. Attribution and a link are good practice, but neither alone grants permission to republish protected article text or photographs.

Google's publisher policies disallow serving ads on screens that contain copied or embedded material without additional commentary, curation, or other added value. Originality and useful editorial context therefore matter for monetization as well as reader trust; compliance with these safeguards cannot guarantee AdSense approval. Policy reference: https://support.google.com/adsense/answer/10502938

## Publishing cadence and resilience

- **Every 15 minutes:** check discovery need, then fetch eligible native RSS feeds first. Lanes without native RSS continue using publisher-scoped Google queries. A lane with fewer than two fresh, eligible excerpts receives one reserve Google group (at most four publishers); healthy lanes get a staggered hourly diversity probe. Priority and rotating domains are combined without overlapping Google groups. Arabic and English retain separate candidate lanes. A nearly full, validated queue covering every active category/language can postpone discovery, with an hourly evidence-repair check. The scan queues at most three new candidates and never broadens to the whole internet if a source group fails.
- Headline-only and licence-restricted publishers remain in the catalogue but are excluded from automatic article-discovery tasks until the existing policy permits article processing. A source toggle does not override that policy and does not delete its archived articles.
- Source observations and direct-feed cooldowns are stored under `news_source_observations_v1` in the runtime-state table. The admin source screen distinguishes HTTP/network/timeout/parse failures, successful empty feeds, and weak excerpts. Google success describes the discovery service, not a verified publisher endpoint. A direct-feed failure gets only a publisher-scoped Google fallback, limited to once per hour while direct RSS cools down.
- Initial operating roles come from the available direct feeds and the configured priority list. They are not a legal approval or an empirical ranking of all publishers. Queue admissions and qualifying new publications are counted separately so the owner can reassess primary/reserve sources from real yield. The `queued_at` field records admission time separately from the publisher's article date.
- **Every 5 minutes:** publish at most one queued new story from the persistent Supabase queue. When both languages have pending candidates, publication alternates between Arabic and English while preserving FIFO order within each language. Each story gets its own editorial and image step with bounded Gemini failover. A source-language brief remains possible during a Gemini outage.
- Each story is saved in Supabase before any optional image lookup. Temporary image-provider failure must not block the article from being saved. Queue items are acknowledged only after the story is persisted and are deduplicated against the archive.
- Queue processing and image revalidation do not delete old published articles or catalogued image records. Image cache/recheck age determines when a match can be reviewed again; it is not an article-retention period.

## Image catalogue and reuse rules

The image catalogue is broader than the publisher list because it searches public-domain and openly licensed imagery, not other publishers' article photographs. Searches use the story headline and short source-excerpt context, and a candidate must pass all of these gates before appearing: provider-specific item-level rights validation, exact story-topic relevance, Gemini visual review of the image itself, safe-content review, successful image decoding, and durable Supabase storage. Visual review rejects nudity, sexualized/revealing imagery, swimwear/underwear, graphic gore, hateful/extremist symbols, generic stock photos, unrelated screenshots, logos and application-icon collages. The review also verifies that the visible content specifically matches the story rather than merely its broad section. Category-level photo fallback has been removed. If no image passes every gate, the site uses its local article-title/category SVG art. New Gemini image generation is disabled in both automatic and admin paths; previously generated images retain their disclosure. Every approved third-party asset retains its item page, creator/credit, exact licence URL and verification timestamps in a separate rights record. Catalogue imagery is labelled as a reference for the subject, not as confirmed documentation of the current event; format/size modifications are disclosed.

### Providers used by the newsroom
1. **Wikimedia Commons** — public-domain, CC0, CC BY, and CC BY-SA files. Attribution and licence links are saved for CC BY/CC BY-SA. Noncommercial and no-derivatives licences are rejected.
2. **Openverse** — openly licensed images. Only supported CC0, Public Domain Mark, CC BY, and CC BY-SA items are accepted. The adapter confirms the indexed licence against the original Flickr page or Commons file record before caching. Other original hosts require a dedicated verifier or manual review; an indexed result alone does not grant reuse rights.
3. **Library of Congress** — only records explicitly marked public domain, CC0, free-to-use/reuse, or no-known-restrictions under the provider's item-level metadata. “No known restrictions” is not treated as a blanket licence.
4. **Art Institute of Chicago** — culture-related works only, and only artwork items identified as public domain. Its API asks developers to respect its image guidance and avoid excessive parallel image scraping.
5. **The Metropolitan Museum of Art (The Met)** — culture-related works in its Open Access collection only; item records must identify the image as open access/public domain.
6. **Cleveland Museum of Art Open Access** — culture-related works only; the adapter requires the specific artwork's CC0/open-access status and a verified item/image host. Its open-access terms do not make every image in its collection free to use.
7. **Wellcome Collection** — science/culture matches only. The adapter checks the individual image location, licence identifier, licence URL, item page, and credit; items without an allowed item-level licence are rejected.
8. **NASA Image and Video Library** — science, space, technology, and Earth/climate topics only. Explicit third-party/restricted/copyright notices are rejected; NASA's own use guidance and item provenance are retained.
9. **Smithsonian Open Access** — science, technology and culture records only. The adapter accepts an image only when the image media record itself has `usage.access = CC0`; CC0 metadata on the object alone is insufficient. The image must come from the official `ids.si.edu` host and retain its Smithsonian item page. The optional API key is registered separately through api.data.gov.
10. **Administrator-approved press-kit assets** — only if the manifest explicitly documents approval for the planned use and includes the source, credit, and licence information.

The code does not use Unsplash or Pexels API keys. Google News thumbnails, publisher-page thumbnails, and generic unverified image-search results are not treated as licensed re-usable photographs. If no suitable item passes the checks, the site displays a topic-matched, labelled editorial SVG illustration rather than pretending that an unrelated photograph is documentary evidence.

### Official provider references
- Openverse API: https://api.openverse.org/v1/ and https://docs.openverse.org/
- Wikimedia reuse guidance: https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia/en
- Library of Congress API: https://www.loc.gov/apis/json-and-yaml/requests/
- NASA media guidance: https://www.nasa.gov/nasa-brand-center/images-and-media/
- Art Institute of Chicago API: https://api.artic.edu/docs/
- The Met Collection API: https://metmuseum.github.io/
- Cleveland Museum of Art Open Access API: https://www.clevelandart.org/open-access-api
- Wellcome Collection APIs: https://api.wellcomecollection.org/
- Smithsonian Open Access developer tools and API-key registration: https://www.si.edu/openaccess/devtools
- Smithsonian Open Access licence and third-party-rights FAQ: https://www.si.edu/openaccess/faq
- Data.gov API-key registration: https://api.data.gov/signup/
