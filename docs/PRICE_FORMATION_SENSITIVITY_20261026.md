# Price-formation descriptive sensitivity (dev window 2019-01-01..2021-12-31)

- Findings are descriptive sensitivity of daily-bar statistics, not causal evidence and no trading edge.
- No certified calendar exists: row adjacency and calendar-gap rules are proxies, not exchange sessions.
- Ex-date handling covers archived cash distributions only; archived events inside the window are listed, and absence of an archived event is not proof that none occurred.
- Only the 2019-2021 development window was read; 2022 excluded, 2023 diagnostic and 2024-2025 blinded.

## Pre-declared rule

A variant is flagged if its headline changes sign or its relative change exceeds 10% of |baseline| (strict >). Threshold declared before results were computed; it is a screening rule, not a significance test. A near-zero baseline makes relative change unstable, so read absolute changes alongside.

## Archived events inside the window

- sh.510300: cash ex_dates ['2019-01-16', '2019-12-11', '2021-01-18']; share split/conversion events touching the window: none
- sh.510500: cash ex_dates none archived; share split/conversion events touching the window: none

## market_learning_opening_gap / sh.510300

Headline `opening_gap_mean`: baseline -0.000268249 (n=729). Flagged variants: ex_date_and_next_session_excluded, ex_date_pm1_excluded, ex_date_pm2_excluded, consecutive_weekdays_only, no_gap_over_1_calendar_day, no_gap_over_3_calendar_days.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 720 | 9 | -0.000226582 | 4.16671e-05 | 0.15533 | False | FLAG |
| ex_date_pm1_excluded | 717 | 12 | -0.000226844 | 4.14059e-05 | 0.154356 | False | FLAG |
| ex_date_pm2_excluded | 711 | 18 | -0.000231816 | 3.64334e-05 | 0.135819 | False | FLAG |
| consecutive_weekdays_only | 710 | 19 | -0.000208439 | 5.9811e-05 | 0.222968 | False | FLAG |
| no_gap_over_1_calendar_day | 574 | 155 | -0.000337746 | -6.94969e-05 | -0.259075 | False | FLAG |
| no_gap_over_3_calendar_days | 711 | 18 | -0.000199904 | 6.83452e-05 | 0.254782 | False | FLAG |

## market_learning_opening_gap / sh.510500

Headline `opening_gap_mean`: baseline -0.000596936 (n=729). Flagged variants: no_gap_over_1_calendar_day, no_gap_over_3_calendar_days.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 729 | 0 | -0.000596936 | 0 | 0 | False | - |
| ex_date_pm1_excluded | 729 | 0 | -0.000596936 | 0 | 0 | False | - |
| ex_date_pm2_excluded | 729 | 0 | -0.000596936 | 0 | 0 | False | - |
| consecutive_weekdays_only | 710 | 19 | -0.000546019 | 5.09169e-05 | 0.0852971 | False | - |
| no_gap_over_1_calendar_day | 574 | 155 | -0.000691813 | -9.48777e-05 | -0.158941 | False | FLAG |
| no_gap_over_3_calendar_days | 711 | 18 | -0.000532184 | 6.47511e-05 | 0.108472 | False | FLAG |

## market_learning_range_volatility / sh.510300

Headline `high_minus_low_vol_range_mean`: baseline 0.00530655 (n=709). Flagged variants: no_gap_over_1_calendar_day.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 651 | 58 | 0.00509354 | -0.000213006 | -0.0401402 | False | - |
| ex_date_pm1_excluded | 649 | 60 | 0.00505879 | -0.000247761 | -0.0466896 | False | - |
| ex_date_pm2_excluded | 644 | 65 | 0.00491166 | -0.000394882 | -0.0744141 | False | - |
| consecutive_weekdays_only | 348 | 361 | 0.00561104 | 0.00030449 | 0.0573801 | False | - |
| no_gap_over_1_calendar_day | 0 | 709 | n/a | n/a | n/a | None | FLAG |
| no_gap_over_3_calendar_days | 364 | 345 | 0.00548939 | 0.000182844 | 0.0344563 | False | - |

## market_learning_range_volatility / sh.510500

Headline `high_minus_low_vol_range_mean`: baseline 0.00526855 (n=709). Flagged variants: consecutive_weekdays_only, no_gap_over_1_calendar_day, no_gap_over_3_calendar_days.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 709 | 0 | 0.00526855 | 0 | 0 | False | - |
| ex_date_pm1_excluded | 709 | 0 | 0.00526855 | 0 | 0 | False | - |
| ex_date_pm2_excluded | 709 | 0 | 0.00526855 | 0 | 0 | False | - |
| consecutive_weekdays_only | 348 | 361 | 0.00417201 | -0.00109654 | -0.208129 | False | FLAG |
| no_gap_over_1_calendar_day | 0 | 709 | n/a | n/a | n/a | None | FLAG |
| no_gap_over_3_calendar_days | 364 | 345 | 0.0036145 | -0.00165405 | -0.313947 | False | FLAG |

## market_learning_volume_price / sh.510300

Headline `volume_vs_abs_fraction_change_pearson`: baseline 0.570255 (n=729). Flagged variants: no_gap_over_1_calendar_day.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 720 | 9 | 0.574923 | 0.00466828 | 0.0081863 | False | - |
| ex_date_pm1_excluded | 717 | 12 | 0.578002 | 0.00774688 | 0.0135849 | False | - |
| ex_date_pm2_excluded | 711 | 18 | 0.576672 | 0.00641742 | 0.0112536 | False | - |
| consecutive_weekdays_only | 710 | 19 | 0.53183 | -0.0384251 | -0.0673823 | False | - |
| no_gap_over_1_calendar_day | 574 | 155 | 0.509911 | -0.0603436 | -0.105819 | False | FLAG |
| no_gap_over_3_calendar_days | 711 | 18 | 0.531941 | -0.038314 | -0.0671876 | False | - |

## market_learning_volume_price / sh.510500

Headline `volume_vs_abs_fraction_change_pearson`: baseline 0.564157 (n=729). Flagged variants: no_gap_over_1_calendar_day.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 729 | 0 | 0.564157 | 0 | 0 | False | - |
| ex_date_pm1_excluded | 729 | 0 | 0.564157 | 0 | 0 | False | - |
| ex_date_pm2_excluded | 729 | 0 | 0.564157 | 0 | 0 | False | - |
| consecutive_weekdays_only | 710 | 19 | 0.526964 | -0.0371936 | -0.0659277 | False | - |
| no_gap_over_1_calendar_day | 574 | 155 | 0.480276 | -0.0838812 | -0.148684 | False | FLAG |
| no_gap_over_3_calendar_days | 711 | 18 | 0.526986 | -0.0371717 | -0.0658889 | False | - |

## market_learning_execution_delay / sh.510300

Headline `t2_vs_t1_open_mean`: baseline 0.000780824 (n=728). Flagged variants: consecutive_weekdays_only, no_gap_over_1_calendar_day, no_gap_over_3_calendar_days.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 716 | 12 | 0.000786213 | 5.38906e-06 | 0.00690175 | False | - |
| ex_date_pm1_excluded | 713 | 15 | 0.00083196 | 5.1136e-05 | 0.0654898 | False | - |
| ex_date_pm2_excluded | 707 | 21 | 0.000801819 | 2.09949e-05 | 0.0268882 | False | - |
| consecutive_weekdays_only | 690 | 38 | 0.000878589 | 9.77642e-05 | 0.125206 | False | FLAG |
| no_gap_over_1_calendar_day | 421 | 307 | 0.000208163 | -0.000572661 | -0.733406 | False | FLAG |
| no_gap_over_3_calendar_days | 692 | 36 | 0.000906789 | 0.000125964 | 0.161322 | False | FLAG |

## market_learning_execution_delay / sh.510500

Headline `t2_vs_t1_open_mean`: baseline 0.000949314 (n=728). Flagged variants: no_gap_over_1_calendar_day.

| variant | n | dropped | value | abs change | rel change | sign flip | flag |
|---|---|---|---|---|---|---|---|
| ex_date_and_next_session_excluded | 728 | 0 | 0.000949314 | 0 | 0 | False | - |
| ex_date_pm1_excluded | 728 | 0 | 0.000949314 | 0 | 0 | False | - |
| ex_date_pm2_excluded | 728 | 0 | 0.000949314 | 0 | 0 | False | - |
| consecutive_weekdays_only | 690 | 38 | 0.000996165 | 4.68505e-05 | 0.049352 | False | - |
| no_gap_over_1_calendar_day | 421 | 307 | 0.000136175 | -0.000813139 | -0.856554 | False | FLAG |
| no_gap_over_3_calendar_days | 692 | 36 | 0.00102926 | 7.99442e-05 | 0.0842126 | False | - |

## Scope

Descriptive sensitivity only: NOT causal, NOT a trading edge, NOT a backtest. Calendar rules are proxies without a certified exchange calendar. Source files are the two frozen BaoStock raw files verified by SHA-256; nothing was written to Research Memory or the task queue.

## Reading notes (hand-written after the single run; descriptive, not causal, no trading edge)

Run once on the frozen raw files (SHA-256 verified; 730 valid rows per symbol, none suspended/invalid). Baselines are the existing studies' headline statistics; the 10% / sign-flip rule above was committed before the run.

- **No headline changed sign in any variant where it is defined.**
- **C volume vs |price change| (Pearson ~0.57 / 0.56): robust.** Ex-date exclusions move it by at most 1.4%; calendar rules by about -6.7%; only the midweek-only subset (`no_gap_over_1_calendar_day`, which discards every weekend pair and is a subset choice rather than a data-quality check) reaches -10.6% / -14.9%, still about 0.48-0.51.
- **B range higher after high past volatility: direction robust, magnitude fragile for sh.510500.** sh.510300 moves at most 7.4% under ex-date or calendar variants; sh.510500 falls 21% / 31% under the weekday and 3-day rules, but those rules keep only about 350 of 709 observations because the 21-close context breaks at every holiday. `no_gap_over_1_calendar_day` leaves n=0 by construction (a 21-close window cannot avoid weekends), so its flag is an artifact, not fragility.
- **A opening gap mean (-0.03% / -0.06%): tiny and magnitude-fragile.** Direction is stable, but baselines are a few basis points, so small absolute shifts exceed 10%. For sh.510300 the ex-date shift (+0.004 percentage points) is of the order three mechanical ex-dividend drops would give (not separately verified). sh.510500 has no archived cash event in the window, so its ex-date variants equal the baseline (vacuous, not proof that none occurred).
- **D t+2 vs t+1 open mean (+0.08% / +0.09%): calendar-dependent.** Ex-date variants change it by at most 6.5%; the midweek-only subset shrinks it by 73% / 86%, so most of the average t+2 minus t+1 drift sits in pairs spanning weekends or holidays (longer elapsed time), not in ordinary consecutive-day pairs.
- Archived events touching the window: 3 cash ex-dates for sh.510300, none for sh.510500; no share split or conversion touches 2019-2021 (the 2015 conversion and 2022 split lie outside). Archive completeness is not certified.
- Not done: no certified exchange calendar, no splits/other actions beyond archived cash distributions, no 2022/2023/2024-2025 data read, no significance testing, nothing persisted to Research Memory or the task queue.

## Addendum 2026-10-26: sh.510500 evidence check for 2019-2021 cash distributions

Result: evidence-backed negative. The fund manager's annual reports state that 510500 made no profit distribution in 2018-2021, so the vacuous sh.510500 ex-date variants above are consistent with the facts, not a gap in the archive. No candidate event exists, so the sensitivity analysis was NOT re-run and no code changed.

Primary documents archived (all under gitignored `data/`; nothing existing was overwritten):

| Report | Announcement | Source | pdf_sha256 | text_sha256 | manifest_sha256 |
|---|---|---|---|---|---|
| FY2020 annual report (309 pp) | 2021-03-31 | `https://www.sse.com.cn/disclosure/fund/announcement/c/2021-03-31/510500_20210331_1.pdf` | `66d54e9ec01b49aa42f1105bedadc3ff5f8e7a3ac3684e0a32e06460963c2c35` | `e3812a646576652276b003ebdbc48d7154424e5f905a256656522a83fd466d0e` | `cee0bfa9c034e77a856100b57983e303ab425784bef2b10f7352ab3f9951ff7c` |
| FY2021 annual report (796 pp) | 2022-03-31 | `http://pdf.dfcfw.com/pdf/H2_AN202203311556274245_1.pdf` (Eastmoney mirror) | `085bba4b014a9e042f0d46dc0f8c2f548f86a1ee3d4b647c869a28888eb3d0b7` | `417b8bb82499b67e467c80d4a8cd92396d741fdf3f10262a965736dd715ad1cb` | `6041555b61936b48b8d8d0e05ab9b05dca2174c133d39c1bd2d047c59d795de5` |

Archive dirs: `data/actions/sh510500/issuer/2021-03-31/` and `.../2022-03-31/` (announcement.pdf, announcement.txt, manifest.json with citations, source_url.txt). Candidate record: `data/actions/issuer_events_510500_2019_2021_candidate.json` (sha256 `f5556b957fbcdfcdc34e6f3c0d0b9b914abe756d93e325ac4fdb747b4c11ff2d`; status candidate, events empty, not merged, not_for_backtest_until_complete=true).

Verbatim citations (pypdf text):
- FY2020 §3.3, PDF page 9, text line 239: 「本基金过去三年未进行利润分配。」 (covers 2018-2020); §4.8, page 15, line 457: 「本报告期本基金未有分配事项。」
- FY2021 §3.3, PDF page 9, text line 263: 「本基金过去三年未进行利润分配。」 (covers 2019-2021); §4.8, page 15, lines 485-486: 「本基金报告期未进行利润分配。」

Not verified: the FY2021 SSE-hosted original and the FY2019 report were not located (SSE filenames carry unknown suffixes and the listing is JS-rendered; `query.sse.com.cn` is retired), so the FY2021 copy is a mirror and 2019 is covered only by the FY2020 three-year statement. Absence is the manager's assertion in annual reports; it was not cross-checked against an exchange ex-right list. Secondary pages (Eastmoney, Sina, 10jqka, Lixinger, Hexun, CFI) also show the first distribution in 2024, used as pointers only. The first archived 510500 distribution remains the 2024-05-10 notice already in `issuer_events.json`.

### Addendum 2 (2026-10-26): manager-hosted originals for FY2019 and FY2021

Both remaining gaps are closed with originals from the fund manager's own site, found through the public listing API behind its fund page (`https://www.nffund.com/nfwebApi/notice/fundAnnouncement`, fundCode 510500, "年度报告"). The result is unchanged: no distribution in 2019, 2020 or 2021. New archive dirs (existing dirs untouched; gitignored `data/`):

| Report | Dir | Source | Original sha256 | text_sha256 | manifest_sha256 |
|---|---|---|---|---|---|
| FY2019, sent 2020-03-31 (Word .docx, no PDF exists; `.pdf` path returns 404) | `data/actions/sh510500/issuer/2020-03-31/` | `https://www.nffund.com/main/files/2020/03/31/164069096229.docx` | `255a58bc79964b2a0bf1aa3a4be5f6f49869a66fce4468911148bdd98a87afcb` (docx) | `ad01e5fbe0f512d471facbf0c1bab6bd2e82326308334549bc5304ec71d4907b` (pandoc plain text) | `f5ad8b5b50c62133abeda45fa4d3333a1b898cbdddb608f2dc42131c4a150e42` |
| FY2021, sent 2022-03-31 (PDF, 796 pp) | `data/actions/sh510500/issuer/2022-03-31-nffund/` | `https://www.nffund.com/main/files/2022/03/30/546350078481.pdf` | `56dc77c88ee8f77656b3d7cf329af520de40c9ab74cb3e09434801b6250a899b` | `b19322e513e04122abe9d5b763219aeede043e8680514850c2d5d4abcf8d39a2` (pypdf) | `9174fbbbd5ddddb1289650098557ff42c524d4d0c14021b98baaf6a3ac3ad071` |

Candidate file `data/actions/issuer_events_510500_2019_2021_candidate.json` now has sha256 `7a7e1c179eaaa15b2a52b19612afa548d3869d473022d259c10261a4206e65b5` (negative_result block updated; events empty; status candidate; not merged).

Verbatim citations:
- FY2019 §3.3 (text line 331): 「本基金过去三年未进行利润分配。」 (2017-2019); §4.8 (line 427): 「根据上述分配原则以及基金的实际运作情况，本报告期本基金未有分配事项。」; statement note (line 1667): 「本基金本报告期内未进行利润分配。」
- FY2021 §3.3 (PDF page 9, line 263): 「本基金过去三年未进行利润分配。」 (2019-2021); §4.8 (page 15, lines 485-486): 「本基金报告期未进行利润分配。」

With the FY2019, FY2020 and FY2021 reports, each year of 2019-2021 has its own §4.8 statement plus overlapping three-year §3.3 statements. The manager-hosted FY2021 PDF is a different file from the Eastmoney mirror (different bytes; text differs in length by 742 whitespace-normalised characters, first difference in table-of-contents dot leaders; no full diff run) and carries the same §3.3 and §4.8 sentences. Text extraction uses pypdf and pandoc because `pdftotext` is not installed on the Mac. Still unverified: SSE-hosted copies (SSE has used unguessable `/c/new/` names since 2022; cninfo lists SZ funds only; URL probing found nothing), and absence of distributions is the manager's assertion, not cross-checked against an exchange ex-right list.
