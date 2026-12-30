# Prompt A/B: screening results (phase 2), 2026-12-30

One pass of every version over 56 cases: set B (20 private cases, 21 labels authors
acted on), set C (16 planted bugs), and set D (20 controls, 10 of this repository
and 10 private). Counts only; per-case detail stays in the private archive.

| Version | Instruction words | B found | C found | Hidden found | Controls held | Failed | Credits | Per case | Unexplained confirmed |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| main | 2,287 | 8/21 | 9/16 | 17/37 | 4/20 | 0 | 640 | 11.4 | 15 |
| bare | 658 | 11/21 | 9/16 | 20/37 | 4/20 | 0 | 463 | 8.3 | 23 |
| bare-diligence | 1,051 | 8/21 | 11/16 | 19/37 | 2/20 | 0 | 460 | 8.2 | 17 |
| codex-rubric | 899 | 11/21 | 10/16 | 21/37 | 4/20 | 0 | 442 | 7.9 | 21 |
| hunt | 2,513 | 7/21 | 10/16 | 17/37 | 5/20 | 1 | 716 | 13.0 | 21 |
| assume-defect | 2,341 | 10/21 | 10/16 | 20/37 | 7/20 | 2 | 772 | 14.3 | 28 |
| examples | 2,491 | 10/21 | 9/16 | 19/37 | 5/20 | 0 | 753 | 13.4 | 19 |

"Failed" reviews are ones the controller discarded because Kiro read a path outside
its workspace; in production that level would fail for the head. Only the two
versions that push the reviewer to look harder, hunt and assume-defect, had them.

Main's set A score from its Dec 28 replay, whose prompts are byte-identical: 15/30 and
12/30 over two passes.

## Finalists

By the pre-registered rule (most hidden labels, then fewer held controls, then fewer
credits): codex-rubric (21), bare (20, 4 held), assume-defect (20, 7 held).
bare-diligence (19, the fewest held at 2, and the cheapest after codex-rubric) is
added as an exploratory fourth; see DEVIATIONS.md.

## What one pass already suggests, not yet a result

- The shortest prompts do not lose defects: bare and codex-rubric find 3 and 4 more
  hidden labels than main with 27% and 31% fewer credits per case.
- Adding to main's prompt (hunt, assume-defect, examples) costs 13% to 25% more and
  finds no more than the short prompts; assume-defect holds the most controls.
- All of this is one pass. Over the Dec 28 replay, two passes of one prompt differed
  by 3 labels in 30, the same size as most differences above.

Spent through screening: 4,243 credits, the smoke and every failed attempt included.
