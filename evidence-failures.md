# Evidence-check failures to re-extract

Remaining evidence rejections after the evidence-check rewrite (`catalog/evidence.py`, `evidence-6`), found by
replaying the new checks over the stored outputs of the full 85-adapter run on 2026-11-25
(extractions created 16:17–21:00 UTC). All were extracted with OpenAI `gpt-6-luna`.

Purpose: re-extract these calls with the Anthropic API and compare quality, particularly the JPY/JSPS amounts.

Replay summary for that run (564 extractions):

| | Old checks | New checks |
|---|---|---|
| Calls held back (`needs_source`) | 218 | 0 |
| Rejected field values | 1,054 | 14 |
| Schemes with an `amount_max` | 214 | 258 |

The rows below reproduce by running `pipeline.verify(raw_output, extraction.documents.all())`. Before calling it,
flatten the old `{value, quote}` country fields to plain lists.
"Extraction" is `catalog_extraction.id`; "Doc" is `catalog_fetcheddocument.id`. A scheme of `—` means the call was
held under the old checks and never published.

## 1. Value not in the stored source text (extraction or text-layer problems)

### Quad Fellowship: extraction 1121 (adapter `quad`, scheme —)
- `amount_min` = `amount_max` = 50000. Quote: "Each Quad Fellow will receive a one-time award of $50,000".
- `age_min` = 18. Quote: "Be at least 18 years of age at the time of application".
- Documents: `https://www.quadfellowship.org/s/Quad-Fellowship-Application_Final.pdf` and `https://www.quadfellowship.org/apply`.
- Finding: the PDF's text layer is garbled by its font encoding. The stored text reads "Each Quad Fello ill recei e a
  one-time a ard of $5 , hich can be used…", so neither "50,000" nor "18" exists in it.
  - The model's values look right, probably reconstructed from the garbled text.
  - The real fix is PDF extraction: detect garbled text layers and trigger the OCR fallback (`catalog/text.py`), which
    currently only runs on empty pages.
- For the Anthropic comparison, does it reproduce $50,000 from the same garbled text, or decline to?

### JSPS Invitational Fellowships for Research in Japan: extraction 815 (adapter `jsps`, scheme —)
- `amount_min` = 103000, `amount_max` = 150000. Quote: "Research support allowance of JPY 103,000-150,000".
- Documents:
  - `https://www.jsps.go.jp/file/storage/j-invi/pamphlet/fellowship_2026_JP.pdf`
  - `https://www.jsps.go.jp/file/storage/e-inv/pamphlet/fellowship_2026_EN.pdf`
  - `https://www.jsps.go.jp/english/e-inv/`
- Finding: the English pamphlet says "Maintenance allowance of JPY534,000" and "Research support allowance of up to
  JPY158,500" (OCR'd; the text contains stray Devanagari noise). The quoted range does not exist in the stored text.
  - The model either hallucinated it or took it from the Japanese pamphlet (check JP PDF text).
  - The amount field is also semantically wrong: the award is the maintenance allowance (JPY534,000/month for the
    long-term category), not the research support allowance.
- Prime comparison case.

### Related JPY case already resolved by the checker
JSPS Postdoctoral Fellowships (adapter `jsps`, extraction 813) had `JPY362,000 per month`. It was rejected only because
`JPY362,000` normalised to one token. It now passes; keep it as a regression check for the comparison.

## 2. Value derived by arithmetic (not literally stated; optional fields, never block publication)

| Extraction | Adapter / scheme | Field = value | Quote | Note |
|---|---|---|---|---|
| 771 | `isi` / 484 | `duration_months` = 84 | "The total duration of Junior and Senior Research Fellowships shall not exceed 6+1 years." | 6+1 years is 84 months; correct, but not literal |
| 761 | `microsoft` / 413 | `duration_months` = 12 | "February 2024 – February 2025 \| Research collaboration period" | Correct span, but from an old (2024) cohort |
| 773 | `jncasr` / 485 | `duration_months` = 24 | "Two months during the Summer for three consecutive years." | Wrong: it is 2 months × 3 summers (6 months), not 24 |
| 755 | `insa` / — | `age_max` = 40 | "Only those born on or after January 1, 1986 are eligible for consideration in the year 2026." | Correct (40 in 2026), derived from birth date |

Doc URLs:
- 771: `https://www.isical.ac.in/isical_web/static/academics/miscellaneous/fellowship.php` and
  `…/academics/academic_programmes/research-fellowships.php`
- 761: `https://www.microsoft.com/en-us/research/academic-program/ai-society-fellows/{overview,program-details,how-to-apply}/`
- 773: `https://www.jncasr.ac.in/academic/fandeprogrammes/pobe`
- 755: `https://www.insaindia.res.in/pdf/Information_Brochure_and_Nomination_Proforma.pdf`

Option: accept "derived" values whose inputs are present (birth-year→age, N+M years, date spans) as `inferred`.
Alternatively, ask the model to quote all inputs and mark the value as computed.

## 3. Real contradictions (the checker is right)

| Extraction | Adapter / scheme | Field = value | Quote | Note |
|---|---|---|---|---|
| 648 | `anrf` / 446 | `amount_min` = 3000000 | "Level II: The scale of funding upto 30 Lakhs for three years." | "Up to" is a maximum; the model put it in `amount_min` |
| 784 | `usief` / 494 | `requires_endorsement` = False | "If the applicant is employed, they must follow the instructions carefully regarding employer's endorsement…" | Employer endorsement is required for employed applicants |

Doc URLs:
- 648: `https://anrfonline.in/ANRF/serbPowerInstructions`
- 784: `https://usief.org.in/fulbright-fellowships/fellowships-for-indian-citizen/fulbright-nehru-doctoral-research-fellowships/`
  plus `https://usief.org.in/uploadip/IP2027-28/` (`INDIA_FNDR_Application_Instructions.pdf`, `FNDR_Annexure.pdf`,
  `FNDR_Employer's_Endorsement_Form.docx`, `FNDR_Applicant_Checklist.docx`)

## 4. Currency stated nowhere in the sources

| Extraction | Adapter / scheme | Quote given for INR | Documents |
|---|---|---|---|
| 1098 | `birac` / 307 (BIPP 18th batch) | "BIRAC" | `https://birac.nic.in/cfp_view.php?id=18&scheme_type=1` |
| 950 | `birac` / 226 (Waste to Energy) | "Department of Biotechnology ... New Delhi ... India" | `https://birac.nic.in/webcontent/1667211701_Guidelines_w2e.pdf`, `https://birac.nic.in/cfp_view.php?id=76&scheme_type=21` |
| 583 | `dbt` / 427 (Rolling LoI) | "Quantum of support sought from DBT" | `https://dbt.gov.in/storage/media/WKbbTLFeepwa0BDj5ZGM9yBHK7JyAFPTxFQWBYE4.pdf` |

Finding: the model assumed INR from the Indian funder, but no rupee, lakh or crore marker is anywhere in the text.
This is harmless when no amount was extracted. Consider defaulting the currency to INR for Indian (`country='IN'`)
organisations when the text has no currency at all.

## 5. Resolved example for reference: Leakey Foundation, scheme 529
- The model extracted `amount_max` 30000, USD, total from "Up to $20,000 for PhD candidates and $30,000 for
  post-PhD researchers".
- The old checker rejected USD because it accepted only `US$`/`USD`. The rejected currency then dropped all amounts.
- Fixed and re-run: scheme 529 now has USD 30,000.

## How to re-run a single case
Call slugs are `<adapter>-<sha256(url)[:16]>`, so filter an adapter's `calls()` by `official_url`. Then run it through
`Adapter.run()`, or call `llm.extract` with the same context: funder, call name, tags and joined document texts, as
built in `catalog/adapters/base.py`. That allows a direct model comparison against `Extraction.raw_output`.

---

## 6. Re-extraction with Claude Haiku 5.5 (`claude-haiku-5-5`), 2026-11-25

The 12 extractions above were run through Haiku with the same system prompt, context and JSON schema as the pipeline.
Both outputs then went through the same `pipeline.verify`. Scratch harness: `.probe/dump_cases.py` and `.probe/compare.py`
(both untracked); outputs are in `.probe/haiku.json`. The cost was about $0.12 in total (343k input and 30k output
tokens, 158k of the input from JSPS extraction 813).

### Integration problems found
- **Strict structured outputs reject the pipeline schema.** `output_config.format` returns 400 "The compiled grammar is
  too large". Each half of the schema compiles, but the whole does not. Shrinking the 250-code country enums, removing
  `date-time` formats, or turning nullable `anyOf` into type arrays didn't help; enums also cannot use `["string","null"]`.
  Using Anthropic for real would mean splitting the schema across two calls, or flattening it, for example by
  dropping the per-field `{value, quote}` objects in favour of one quotes map.
- **Non-strict (forced tool) output breaks the schema shape.** Haiku did this in 11 of 12 cases. It wrapped unquoted
  fields (`applicant_rule`, the country lists) in `{value, quote}` or returned them as JSON strings. In one run (815)
  it leaked tool-call markup (`<parameter name="value">…`) into every field; a rerun was clean.
- **The account allows only a few concurrent connections.** Four parallel requests returned 429, so it ran serially.

### Case-by-case (checked against the stored source text)

| Extraction | Case | Haiku vs gpt-6-luna |
|---|---|---|
| 815 | JSPS Invitational: source says "Monthly maintenance allowance of JPY387,800 (Long-term)"; the research support allowance is OCR-garbled ("…10377150,000") | Both miss the real award (387,800/month). Luna: 103,000–150,000 (invented range). Haiku: max 150,000 per_month (the research allowance, labelled monthly), duration 10 months (correct). **Haiku slightly better, still wrong** |
| 813 | JSPS Postdoctoral: "JPY362,000 per month", settling-in 200,000; deadlines 28 Aug 2026 (1st recruitment) and 28 Apr 2026 (2nd) | Luna: 362,000 max (correct), 200,000 min (wrong: that's the settling-in allowance), deadline 28 Aug (the later, correct one). Haiku: **no amount at all**, older deadline 28 Apr. Haiku's applicant rule (`except JP`) is cleaner than Luna's `only` plus every ISO code. **Luna better** |
| 784 | USIEF Fulbright-Nehru Doctoral: employer endorsement required; "Applications submitted prior to February 18, 2026 will NOT be considered" | Haiku: endorsement True (correct), start 18 Feb 2026 (correct), duration 9. Luna: endorsement False (wrong), no start. **Haiku better** |
| 773 | JNCASR POBE: "Rs. 10,000/- per month"; two months each summer for three years | Haiku: 10,000 (correct), duration 8 (wrong; should be 6). Luna: no amount, duration 24 (wrong). **Haiku better** |
| 755 | INSA History of Science Young Associate: "born on or after January 1, 1986" in 2026; "one-time fellowship fee of Rs. 5000" paid by the fellow | Haiku: amount_min 5000 (**wrong**: a fee, not an award), no max age. Luna: no amount (correct), max age 40 (correct, derived). **Luna better** |
| 648 | ANRF SERB-POWER: "upto 30 Lakhs" per level | Both put an "up to" figure in `amount_min` (Luna 30 lakh, Haiku 15 lakh); both are caught by the contradiction check. Tie |
| 950, 1098, 583 | BIRAC/DBT with no currency in the text | Luna asserted INR with no evidence; Haiku left the currency null. **Haiku better** |
| 1121 | Quad: garbled PDF text | Both give $50,000 and age 18, which aren't in the text (probably prior knowledge). Tie |
| 771 | ISI: "shall not exceed 6+1 years" | Luna 84 months, Haiku 72. Luna's figure includes the extension year. Tie or Luna |
| 761 | Microsoft: Feb 2024 – Feb 2025 | Both 12 months. Tie |

### Verdict
Value quality is mixed: Haiku is better on 6 cases (3 of them only because it didn't guess a currency), Luna on 2,
and 4 are ties. Neither fixes the JPY problem. The
root cause there is the OCR-garbled JSPS pamphlet plus confusion over which allowance is "the award". Haiku as a
drop-in replacement isn't viable until the schema fits strict structured outputs; without strict mode, the output
shape is unreliable. Better JPY results need cleaner PDF text first, and probably a prompt line saying the award
amount is the stipend or maintenance allowance, not research or travel allowances or fees.

## 7. Flattened schema: Haiku 5.5 in strict mode, 2026-11-25

The extraction schema was simplified (`catalog/llm.py`, migration 0009 updates the saved default prompt):
- **Plain values.** The model returns each field as a plain value; all evidence goes into one
  `quotes: [{field, quote}]` list. `llm.unpack()` rebuilds the internal `{value, quote}` shape, so `evidence.py` and
  `pipeline.py` are unchanged.
- **No `anyOf` unions.** Unknown is `""` for strings and enums, and `null` (type arrays) for numbers and booleans.
- **No `date-time` format rules.** Dates are parsed in `unpack()`; a date without a timezone gets +05:30, and an
  unparseable one becomes null.
- **No enums for countries or `min_qualification`.** Both are validated in code.

The schema went from 15.0 KB to 9.6 KB. Anthropic strict structured outputs now accept it; they rejected it before as
"grammar too large". OpenAI strict mode also accepts it (Leakey re-run: unchanged, USD 30,000).

Haiku 5.5 in strict mode on the same 12 cases: every output had a valid shape, and input tokens fell by about 2.6k
per call.

| Extraction | Haiku strict |
|---|---|
| 813 JSPS Postdoctoral | JPY362,000/month (correct, quoted), deadline 28 Aug 2026 (correct); applicant rule `except JP` |
| 815 JSPS Invitational | No amount (it no longer invents one); period per_month. Still misses the JPY387,800 maintenance allowance |
| 784 USIEF | Endorsement required (correct), opens 18 Feb 2026 (correct), deadline 1 Jul 2026 |
| 773 JNCASR | Rs 10,000/month (correct), no wrong duration |
| 648 ANRF SERB-POWER | Maximum 60 lakh (Level I); no misplaced minimum |
| 755 INSA | No longer treats the Rs 5,000 fee as the award; travel support up to 1.5 lakh. Misses the max age (derived) |
| 950, 1098, 583 | No ungrounded INR |
| 1121 Quad | Age 18 still not in the garbled text (the only rejection) |

Evidence rejections: Haiku strict 1, gpt-6-luna 14 (on the old schema). Haiku also left out the
arithmetic-derived values that were rejected for Luna.
