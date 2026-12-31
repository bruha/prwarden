# Prompt A/B: results, 2026-12-31

Main and the four finalists over two passes of the screening sets (B, C, D) and set
A, decided by the rules in PREREGISTRATION.md, with the changes in DEVIATIONS.md.
Counts only; per-case detail of private sets stays in the private archive.

## Verdict

No version meets the adoption bar. Main's generation prompt stays.

| Version | 1 recall | 2 controls | 3 judged real | 4 cost | Verdict |
|---|---|---|---|---|---|
| codex-rubric | FAIL | PASS | PASS | PASS | not adopted |
| bare | FAIL | PASS | PASS | PASS | not adopted |
| assume-defect | FAIL | FAIL | PASS | FAIL | not adopted |
| bare-diligence (exploratory) | FAIL | PASS | PASS | PASS | not adopted |

Every finalist fails check 1: none finds 6 or more hidden-label runs than main, the
most is 2 more. The three short prompts pass every other check at about 0.7 times
main's cost, so they review as well as main for less, without finding more.

## The bar, against main over 2 passes

| Version | Hidden found (of 74) | vs main | Labels it finds more / less often | Held controls (of 40) | Credits per case | vs main | Failed |
|---|---:|---:|---:|---:|---:|---:|---:|
| main | 39 | - | - | 8 | 11.4 | 1.00x | 0 |
| codex-rubric | 41 | +2 | 4 / 5 | 9 | 8.0 | 0.70x | 0 |
| bare | 38 | -1 | 4 / 8 | 9 | 8.1 | 0.71x | 0 |
| assume-defect | 39 | +0 | 4 / 4 | 15 | 15.1 | 1.32x | 2 |
| bare-diligence | 36 | -3 | 6 / 7 | 6 | 8.2 | 0.72x | 1 |

Check 1 needs at least +6 and more labels favouring the version; check 2 at most 1
more held control than main (9); check 3 at least two thirds judged real; check 4 at
most 1.3x main's credits per case.

## Per pass

Hidden labels found (B of 21 + C of 16), and held controls (D, private 10 + this
repository's 10).

| Version | Pass | B found | C found | Hidden | Controls held | Failed |
|---|---:|---:|---:|---:|---:|---:|
| main | 1 | 8/21 | 9/16 | 17 | 4/20 | 0 |
| main | 2 | 10/21 | 12/16 | 22 | 4/20 | 0 |
| codex-rubric | 1 | 11/21 | 10/16 | 21 | 4/20 | 0 |
| codex-rubric | 2 | 8/21 | 12/16 | 20 | 5/20 | 0 |
| bare | 1 | 11/21 | 9/16 | 20 | 4/20 | 0 |
| bare | 2 | 8/21 | 10/16 | 18 | 5/20 | 0 |
| assume-defect | 1 | 10/21 | 10/14 | 20 | 7/20 | 2 |
| assume-defect | 2 | 8/21 | 11/16 | 19 | 8/20 | 0 |
| bare-diligence | 1 | 8/21 | 11/16 | 19 | 2/20 | 0 |
| bare-diligence | 2 | 8/21 | 9/15 | 17 | 4/20 | 1 |

Pass 1 is screening (RESULTS-PHASE2.md); pass 2 is phase 3. Main's hidden count moved
from 17 to 22 between its two passes of the same prompt, more than any finalist's
lead over main in either pass.

## Judge

GPT-5.6 Sol at high effort, blind to version, judged the 85 confirmed findings no
label explains (a finding two versions raised at the same anchor is judged once):
83 real, 1 minor, 1 not a defect, 0 pre-existing, 0 unclear. Per version, counting
each finding every version that raised it:

| Version | Judged | Real | Minor | Not a defect | Real share |
|---|---:|---:|---:|---:|---:|
| main | 25 | 25 | 0 | 0 | 100% |
| codex-rubric | 43 | 41 | 1 | 1 | 95% |
| bare | 45 | 43 | 1 | 1 | 96% |
| assume-defect | 51 | 50 | 0 | 1 | 98% |
| bare-diligence | 35 | 34 | 0 | 1 | 97% |

Every version clears check 3 easily. The finalists raise 10 to 26 more unexplained
findings than main, and the judge rates nearly all of them real.

## Set A (secondary, never decides)

This repository's 11 heads, 30 labels per pass. Main's two passes are the Dec 28 replay.

| Version | Pass 1 | Pass 2 | Total (of 60) | Credits per case |
|---|---:|---:|---:|---:|
| main | 15/30 | 12/30 | 27 | 24.2 |
| codex-rubric | 13/30 | 10/30 | 23 | 19.8 |
| bare | 14/30 | 12/30 | 26 | 19.6 |
| assume-defect | 11/30 | 12/30 | 23 | 26.0 |
| bare-diligence | 13/30 | 13/30 | 26 | 19.5 |

Set A agrees with the hidden sets: no finalist finds more than main.

## Planted defects (set C)

Y found, . missed, F the review failed. Each cell is pass 1 then pass 2.

| Source PR | Class | File | main | codex-rubric | bare | assume-defect | bare-diligence |
|---:|---|---|---|---|---|---|---|
| 33 | path or parsing | github.py | .Y | .Y | .. | F. | .. |
| 35 | stale or wrong variable | engine_kiro.py | .. | YY | YY | .. | Y. |
| 38 | normalisation mismatch | engine_kiro.py | .Y | .Y | .. | YY | .. |
| 42 | missing condition | cli.py | YY | YY | YY | YY | YY |
| 47 | stale or wrong variable | github.py | YY | YY | .Y | YY | YY |
| 49 | normalisation mismatch | github.py | .. | .. | .. | .. | .. |
| 52 | path or parsing | workspace.py | YY | YY | YY | YY | YY |
| 54 | premature state change | reviews_file.py | .Y | .. | .. | YY | YY |
| 57 | wrong slice | github.py | YY | YY | YY | YY | YY |
| 60 | validation too strict | config.py | .. | .. | .. | .. | .. |
| 61 | narrow exception handling | state.py | YY | YY | YY | YY | YY |
| 64 | wrong enum value | github.py | YY | YY | YY | YY | YY |
| 75 | omitted enum value | cli.py | YY | YY | YY | YY | YY |
| 77 | units or scope | engine.py | YY | YY | YY | FY | YF |
| 107 | wrong argument | cli.py | YY | YY | YY | YY | YY |
| 108 | narrow exception handling | doctor.py | .. | .. | .. | .. | .. |
| | | Found, pass 1 + pass 2 | 9 + 12 | 10 + 12 | 9 + 10 | 10 + 11 | 11 + 9 |

Seven planted defects every version found in both passes; three (an untrimmed label
compared, an over-strict name check, and a too-narrow exception handler) no version
found in either pass. Two split the versions the same way in both passes: the usage
parser that keeps the last credit entry (codex-rubric and bare found it both times,
main and assume-defect never), and the documentation-only rule that overwrites the
default effort (assume-defect and bare-diligence both times, codex-rubric and bare
never).

## Credits

| Phase | Credits |
|---|---:|
| Smoke and screening, every attempt | 4,278 |
| Phase 3 | 4,742 |
| Total in score.py | 9,020 |
| Judge | not measured |

score.py sums the replay logs only. The judge ran in a Kiro session that logs nothing
here, so its credits are not measured; the 9,700 stop was not reached by the replays.

## Process notes

1. Phase 3 started at 8 workers. At the 20-minute check one running replay's log had
   been quiet over 5 minutes, so it stayed at 8; 50 minutes in, with no rate-limit
   refusal and no failure, the scheduler was restarted at 10. The 8 replays then
   running were left to the first scheduler's processes and all finished.
2. During set A, scheduler.py's `pgrep -f prwarden.evaluate` also matched Kiro sessions
   whose prompt quotes that module name, so it counted 10 to 11 replays while 6 to 8
   ran. Set A ran with fewer sessions than allowed; results are unaffected, and the
   harness was not changed.
3. Of 368 phase 3 jobs, 367 finished and 1 failed: bare-diligence's second pass on one
   planted head, where Kiro read outside its workspace on both attempts and the
   controller discarded the review. It stands, as screening's three did. No call was
   refused for a rate limit.
4. The judge first started 10 sub-agents; all were refused or cancelled within
   seconds and none of their output was used. It then judged all 85 findings itself.
