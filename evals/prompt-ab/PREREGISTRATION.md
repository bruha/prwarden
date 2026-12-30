# Prompt A/B: decision rules, written before any screening run

Recorded 2026-12-30, before phase 2. Nothing here is edited after a run starts.

## Versions (local commits on main 1bb9131, never pushed)

| Version | Commit | What the generation pass reads |
|---|---|---|
| main | 1bb9131 | today's prompt, 2,287 instruction words |
| bare | 802e25a | task, scope, security rules, output contract: 658 words |
| bare-diligence | c9e6931 | bare plus main's reading rules and verification steps 1 to 5: 1,051 |
| codex-rubric | ea1f00a | bare plus Codex's review guidelines, Apache-2.0: 899 |
| hunt | 50d6551 | main plus a five-step procedure for finding defects: 2,513 |
| assume-defect | 2678afe | main plus the expectation of at least one defect: 2,341 |
| examples | e7e851e | main plus three worked examples from PRs outside every set: 2,491 |

Every version's verification prompt is byte-identical to main's, checked on five
materials, and its data blocks are main's. Engines: Claude Opus 5.5 xhigh on Kiro,
verified by GPT-5.6 Luna max on Kiro, with no fallback engine.

## Sets

- A: 11 heads of this repository, 30 labels (Codex, Greptile, PR Warden, and three
  defects later replays found that were then fixed). Known to the experimenter, and
  the hunt version's step list draws on defect classes seen there, so A is
  secondary and never decides.
- B: 20 private cases, 21 labels authors acted on. Chosen by size, source, and a
  fixed seed, without reading the defects.
- C: 16 of this repository's merged PRs with one bug each, planted by GPT-6.2 Astra
  on Kiro after the versions were committed. Unit suite passes on every one. The
  experimenter has read only the manifest of anchors.
- D: 20 controls, approved and merged unchanged: the original heads of 10 set C
  PRs, and 10 private PRs of 40 to 300 added lines.

## Measures

- Primary: hidden recall, labels of B and C that a confirmed finding matches within
  two lines, summed over passes.
- Guardrails: held controls; credits per case; failed cases; confirmed findings no
  label explains, judged real or not by GPT-5.6 Sol on Kiro, blind to version.

## Phases

1. Smoke: main and bare on 2 cases. Done, 43 credits, both versions worked.
2. Screening: every version, 1 pass over B, C, and D (56 cases).
3. The 3 new versions with the most hidden labels found in screening (ties: fewer
   held controls, then fewer credits) get a second screening pass and 2 passes of
   set A. Main gets a second screening pass; its set A passes are the Dec 28 replay.
4. Judging of unmatched confirmed findings for main and the 3 finalists.

## Adoption bar, against main over 2 passes

A version replaces main's generation prompt only if all hold:

1. It finds at least 6 more hidden-label runs than main (of 74), and more labels
   favour it than favour main among those the two find a different number of times.
2. It holds at most 1 more control run than main (of 40).
3. The judge rates at least two thirds of its unexplained confirmed findings real.
4. It costs at most 1.3 times main's credits per case.

A version that meets 1 and 2 but fails 3 or 4 is reported, not adopted. Budget:
stop starting new runs once the experiment has spent 9,700 credits.
