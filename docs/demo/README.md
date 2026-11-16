# Acceptance demo

`project/` is a tiny Python package with tests and a `.secondlook.yml` (`min_tier: confirmed`, so only
execution-proven bugs are posted). `bug.patch` is a plausible-looking PR that introduces an off-by-one
error in `last_n`:

```diff
-    return items[-n:]
+    start = len(items) - n + 1
+    return items[max(start, 0):]
```

Expected behaviour of the live app on a PR made from this patch:

1. Check run "Second Look" goes `in_progress` → `completed` (neutral).
2. Exactly one inline comment on `mylib/seq.py` line 9: severity high, **✅ Confirmed by execution**,
   with the generated test, its failing output, the note that it passes on the base branch, and a
   `suggestion` block restoring `len(items) - n`.
3. The dashboard shows the review with its candidates, the refuted ones, and per-stage cost.

Offline rehearsal (needs `ANTHROPIC_API_KEY` and Docker, no GitHub):

```bash
cp -r docs/demo/project /tmp/demo && cd /tmp/demo && git init -q && git add -A && git commit -qm init
git checkout -qb tweak && git apply /path/to/SecondLook/docs/demo/bug.patch && git commit -qam "Avoid negative slicing"
python -m secondlook.cli review-local /tmp/demo --base main --head tweak
```
