# Deviations from PREREGISTRATION.md

Each was decided and recorded when it happened. None changes a version's prompt,
a set, or the adoption bar.

1. **Fallback engines removed before screening.** The smoke ran with the production
   fallbacks configured (Claude Opus 5.6 on Claude for review, GPT-6.1 Terra on
   Codex for verification); none was used. Screening and every later phase run
   Kiro only, so a refused call fails the case rather than switching models.
2. **Rate limit.** The first screening attempt ran 7 versions at once, 14 Kiro
   sessions, and Kiro refused most calls. Those runs were stopped. The reviews they
   had finished stand; every other case was re-run through `scheduler.py`, one case
   per job, interleaved across versions, at most 10 sessions, with no further
   refusals.
3. **Insertion bug in hunt and assume-defect.** Both inserted their text before the
   first "DUPLICATE SUPPRESSION:" of the whole prompt, and asserted it occurred once.
   One planted PR's diff quotes that phrase, so both versions crashed before calling
   the model, on that PR's two cases. Commits 0a5ffc9 and 8fba0c1 look the marker up
   in the instructions only; every prompt the check builds is byte-identical before
   and after. The four affected reviews were re-run (`*_fix` runs). One of them,
   assume-defect on the planted head, then failed on an outside read and stays failed.
4. **A fourth finalist.** bare-diligence ranked fourth on hidden labels (19, one
   behind) but held the fewest controls (2 of 20). It gets the same phase 3 runs as
   the pre-registered finalists, and its outcome is reported as exploratory.
5. **The work moves to a second machine** after screening, with another Kiro account.
   Setup checks that it replays the same commits, cases, checkouts, installed
   dependencies, and Jira access, and stops otherwise. Same models, same effort.
