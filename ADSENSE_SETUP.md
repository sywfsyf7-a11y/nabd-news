# Google AdSense, editorial review and consent

This guide describes the site's controls and the remaining editorial/account work. It is not a claim that Google has approved Nabd News. Google decides eligibility after examining the account and the site. Last policy review: 31 December 2026.

## What the implementation enforces

News discovery, bilingual preparation and the existing archive keep working independently of monetization. No historical article is automatically approved, deleted or unpublished by the editorial-review migration.

The Google advertising script loads only when **all** of these conditions are met:

1. `ADSENSE_ENABLED=true`.
2. A syntactically valid publisher ID is available.
3. `ADSENSE_CONSENT_READY=true`, meaning the owner has actually configured and checked the site's advertising consent setup.
4. The request is a substantive public article in its displayed language.
5. An authenticated administrator explicitly recorded a human review for that language and that exact version of the content, source and image.
6. That latest review remains approved and its version fingerprint still matches.

Home/category listings, search, policy/contact and error pages do not load advertising code. An unreviewed, changed, revoked, thin, hidden, headline-only or source-only article does not load it either. If the review database cannot be read, advertising stays off. These are this site's conservative implementation decisions, not a claim that Google bans every content-rich category listing.

Global settings never manufacture a review record. An AI response, a successful translation, an admin edit and an imported article do not count as human approval. Reviews use an additive, append-only `world_pulse_editorial_reviews` table, with article, language, decision, reviewer name, decision time, sources and an explanation of added value. A later edit invalidates the version match; the historical record is preserved. Revocation takes effect on the next page request. A review write locks and rereads the article so a stale browser preview cannot approve a changed version accidentally.

When global advertising is disabled, ordinary article visits do not open a review-database connection.

## Why content needs real editorial work

Google's [replicated-content policy](https://support.google.com/publisherpolicies/answer/11190248?hl=en) rejects monetizing copied or embedded material without added value. Its examples include superficial rewriting and automatically generated content without manual review or curation. [Low-value inventory guidance](https://support.google.com/publisherpolicies/answer/11112688) also excludes empty/error screens and unreviewed automated content. Google's [Search guidance for generative AI](https://developers.google.com/search/docs/fundamentals/using-gen-ai-content) stresses accuracy and human fact-checking, including page metadata.

A longer AI paraphrase is not proof of original value. A completed checklist cannot make an article original by itself. Before approving a story, improve its actual public text with a useful, verified contribution: clearly supported context, a comparison of sources, an explanation of what changed, or careful editorial organization that helps the reader. Keep uncertain facts uncertain. Do not invent quotes, events, numbers or first-hand reporting.

The site's text-length thresholds are internal quality safeguards. They are **not Google's approval thresholds**. There is no promised approval based on an invented number of words, articles or visits. Google may examine [all pages of the site](https://support.google.com/adsense/answer/81904?hl=en), not just the registration URL. Suppressing an ad tag does not on its own establish site-wide eligibility.

## Human review workflow

1. Sign in at `/admin`. Open **المحتوى والأخبار**, select a story, and edit it when needed.
2. Choose **مراجعة للإعلانات**. Alternatively open `/admin/editorial-review` and follow the archive link.
3. Read the exact language, headline, summary, body, source link, displayed image and available rights information in the preview. Open the evidence yourself.
4. Confirm facts, rights, source attribution, image relevance and useful value in the text. News involving sensitive subjects may need to remain without ads; do not assume that every political or conflict report is banned.
5. Enter the real reviewer's name, one to five HTTPS evidence links and a concrete explanation of the contribution already visible in the article. The name and notes stay in the protected administration area.
6. Tick the four explicit confirmations and submit. This creates the record only after session authentication, CSRF validation and a current-version check.
7. Review the other language separately if a public version exists. A change to text, source or image requires another review before advertising resumes.
8. Use **سحب اعتماد الإعلانات مع إبقاء الخبر** to revoke a previous approval without hiding or deleting the story.

No automated job should submit these human confirmations or use the review endpoint to simulate a person's work. If no person has reviewed the article, leave it unapproved. Internal review status is never described as approval from Google.

## Account and site prerequisites

- Check the site's actual status and Policy Center in the owner's AdSense account, including any rejection or violation reason if present. The application does not know the account's approval status.
- Confirm that the submitted site is the intended public origin and that the publisher ID belongs to its owner. `ADSENSE_PUBLISHER_ID` accepts `pub-` or `ca-pub-` followed by the actual 16 digits. The existing project's public publisher-ID fallback is retained for compatibility; explicitly configuring the confirmed ID is preferable. Format validation is not ownership verification.
- Complete the account's real identity and eligibility requirements. Do not invent personal, payment or company details. See [AdSense eligibility](https://support.google.com/adsense/answer/9724?hl=en).
- Verify the public publisher description and `CONTACT_EMAIL`. Add real author/operator information when available; the site does not claim a fictional newsroom or attribute original reporting to itself.
- Ensure original publisher links, images and article text have appropriate rights. Attribution alone is not a licence. See [intellectual property policy](https://support.google.com/publisherpolicies/answer/10402772).
- Review the archive, navigation and mobile pages, not only the newest story. Keep unsupported claims, inappropriate media and misleading previews out of monetized pages. See [Publisher Policies](https://support.google.com/adsense/answer/10502938?hl=en) and the separate [Publisher Restrictions](https://support.google.com/adsense/answer/10437795?hl=en).
- Keep ads distinguishable from content and controls. Do not click your own ads, incentivize clicks or purchase artificial traffic. See [AdSense Program policies](https://support.google.com/adsense/answer/48182?hl=en).

## Advertising consent is a separate account-side setup

For personalized ads to people in the EEA, the UK and Switzerland, Google's current publisher guidance requires a **Google-certified CMP integrated with IAB TCF**. Some nonpersonalized/limited ad cases differ; they still must respect applicable consent obligations. Do not treat a homemade consent banner as a certified advertising CMP.

The owner can use the AdSense **Privacy & messaging → European regulations** flow, or a suitable existing certified CMP. Publish the message for the actual site, verify its privacy link and withdrawal controls, and test it through Google's account tools and the relevant audience flows. Only then set `ADSENSE_CONSENT_READY=true`. The application cannot create or publish that message merely by setting an environment flag.

Official references:

- [Current requirements for publishers and certified CMPs](https://support.google.com/adsense/answer/13554116?hl=en).
- [Google EU user consent policy](https://www.google.com/about/company/user-consent-policy/), including records of consent, identified recipients and withdrawal instructions.
- [Privacy disclosure requirements](https://support.google.com/publisherpolicies/answer/10437794).
- [About European regulations messages](https://support.google.com/adsense/answer/10960768).

The public privacy policy must continue to reflect the services actually used and the data actually processed.

## Analytics consent

The previous unconditional GA4 loader has been replaced by a **basic analytics opt-in**, implemented locally in `privacy-preferences.js`. It makes no Google Analytics request and does not initialize the tracking queue before an explicit current permission.

The bilingual **Privacy preferences / تفضيلات الخصوصية** footer control lets a visitor allow, decline or withdraw analytics. Closing the initial, nonmodal prompt is not permission. Permission/refusal is stored for up to 180 days and is scoped to the measurement property. A refusal is respected on later pages; changing the property or expiry requires a new decision. If local storage is unavailable, a fresh explicit choice is required for the next document.

Withdrawal disables the property, removes accessible `_ga`, `_ga_*`, `_gid` and `_gat*` cookies on this site's domain, and reloads a previously tracking page to stop loaded listeners. Essential session cookies remain intact. Changes are propagated across tabs through the storage event. It cannot erase historical data already processed by Google or cookies belonging to Google's own domains.

Configuration:

| Setting | Behavior |
| --- | --- |
| `ANALYTICS_ENABLED` | `false` disables analytics completely. Otherwise the existing analytics feature is offered only with visitor opt-in. |
| `GA_MEASUREMENT_ID` | Valid `G-...` measurement ID. The existing installed property is the compatibility default. |
| `ADSENSE_ENABLED` | Defaults to `false`; enables consideration of advertising only after all other checks. |
| `ADSENSE_CONSENT_READY` | Defaults to `false`; owner confirmation of completed, tested advertising CMP setup. |
| `ADSENSE_PUBLISHER_ID` | Actual AdSense publisher ID, separate from the analytics measurement ID. |
| `CONTACT_EMAIL` | Public address used consistently in contact/footer links and the site's contact delivery. |

Analytics consent **does not enable ads, produce a TCF consent string, certify a CMP, or grant advertising consent**. Google signals and advertising personalization are disabled in the analytics configuration.

## Verification files and search readiness

`/ads.txt` and the `google-adsense-account` meta tag remain available with a valid publisher ID even while advertising is off. This lets the owner verify the site without generating ad requests. An invalid ID makes `/ads.txt` return 404. Google [strongly recommends ads.txt but does not make it universally mandatory](https://support.google.com/adsense/answer/12171612?hl=en).

Google's AdSense crawlers must reach the actual public article pages; [Mediapartners-Google and Google-Display-Ads-Bot are separate from Search crawling](https://support.google.com/adsense/answer/99376?hl=en-GB). Do not show reviewers or bots a different set of articles from ordinary visitors.

Accurate publication dates, real publisher/author information and contact details support [Google News transparency](https://support.google.com/news/publisher-center/answer/6204050?hl=en). Canonicals, language alternates, sitemaps and matching `NewsArticle` structured data improve search understanding; none guarantees AdSense approval or search placement.

## Release checks and remaining responsibilities

Run the focused regression suite with network ingestion disabled:

```bash
NEWS_AUTO_FETCH=false NEWS_SCHEDULER_ENABLED=false python -m unittest tests.test_editorial_review -v
```

It covers unauthorized/CSRF submissions, missing human confirmations, changed versions, revocation, fail-closed ad loading, nonarticle pages, and executable JavaScript checks for analytics consent/withdrawal. Also verify the deployed mobile/desktop controls and the account's actual advertising consent experience.

Code completion does not complete these owner responsibilities: real editorial review and improvements, actual licensing confirmation, truthful publisher identity, account acceptance, CMP publication/testing and any AdSense re-review request. Record these as **pending until independently verified**, not as passed because a setting or test exists. No Google approval or re-review request is submitted by these code changes.
