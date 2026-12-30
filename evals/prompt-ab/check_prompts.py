"""Build the code level's prompts in one tree for several materials, as JSON.

    python3 check_prompts.py <tree>   # prints {material: {"gen": ..., "ver": ...}}

Run once per tree and compare: the verification prompt must be identical to main's
in every version, and each generation prompt must keep main's data blocks.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])

from prwarden.engine import build_prompt  # noqa: E402
from prwarden.models import (  # noqa: E402
    Finding,
    FindingEvidence,
    PullRequest,
    Repository,
)
from prwarden.models import RemovedFile  # noqa: E402
from prwarden.review import ReviewMaterial  # noqa: E402

repository = Repository("app", "owner/app", Path("/tmp/review"))
pull_request = PullRequest(7, "Add <diff> parsing", "Body ~~old~~ new", "author", "a" * 40, "url")
candidate = Finding(
    "medium", "T", "app.py", 1, "P", "S", "Tr", "I",
    (FindingEvidence("app.py", 1, "x = 1", "r"),),
)
materials = {
    "plain": dict(),
    "correction": dict(validation_error="Finding evidence excerpt does not match app.py:1"),
    "withholding-correction": dict(
        validation_error="withholding approval requires a finding or a blocking comment"
    ),
    "removed": dict(removed_files=(RemovedFile("old.py", 3),)),
    "carried": dict(carried_files=("lib.py",)),
}
out = {}
for name, extra in materials.items():
    base = dict(diff="+x = 1\n", added_lines={"app.py": frozenset({1})})
    base.update(extra)
    gen = build_prompt(repository, pull_request, ReviewMaterial(**base), 10)
    ver = build_prompt(
        repository,
        pull_request,
        ReviewMaterial(**base, verification_candidates=(candidate,)),
        10,
    )
    out[name] = {"gen": gen, "ver": ver}
print(json.dumps(out))
