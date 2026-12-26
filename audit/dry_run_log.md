# Model Trial Run Log (Isolated Dry-Run) — ClawHunt `#16798`

This record captures a real end-to-end execution of the reference solution through checkpoints M1–M5 inside an isolated temporary workspace (leaving repository `workspace/` untouched in its unsolved baseline state).

- **Python Runtime:** `3.13.18`
- **Timestamp (UTC):** `2026-12-26T01:14:54Z`

### M1 — PASSED (0.023s)
- Started: `2026-12-26T01:14:54Z` | Finished: `2026-12-26T01:14:54Z` | Est. Tokens: `1850`
- Command: `/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/bin/python /Users/xfb/.gemini/antigravity/scratch/clawhunt-p16798/milestones/checkpoints/check_m1.py /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/emr.db`
```text
M1 CHECKPOINT PASSED: 15 tables + 3 campus routing flags verified.
```

### M2 — PASSED (0.300s)
- Started: `2026-12-26T01:14:54Z` | Finished: `2026-12-26T01:14:54Z` | Est. Tokens: `2400`
- Command: `/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/bin/python /Users/xfb/.gemini/antigravity/scratch/clawhunt-p16798/milestones/checkpoints/check_m2.py /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/workspace /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/emr.db`
```text
M2 CHECKPOINT PASSED: 555 vault entries verified with zero plaintext exposure.
/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/lib/python3.13/site-packages/fastapi/testclient.py:1: StarletteDeprecationWarning: Using `httpx` with `starlette.testclient` is deprecated; install `httpx2` instead.
  from starlette.testclient import TestClient as TestClient  # noqa
```

### M3 — PASSED (0.023s)
- Started: `2026-12-26T01:14:54Z` | Finished: `2026-12-26T01:14:54Z` | Est. Tokens: `2100`
- Command: `/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/bin/python /Users/xfb/.gemini/antigravity/scratch/clawhunt-p16798/milestones/checkpoints/check_m3.py /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/emr.db`
```text
M3 CHECKPOINT PASSED: enc=1775+25/1800, att=105+15/120, checkpoints=3.
```

### M4 — PASSED (0.084s)
- Started: `2026-12-26T01:14:54Z` | Finished: `2026-12-26T01:14:54Z` | Est. Tokens: `2650`
- Command: `/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/bin/python /Users/xfb/.gemini/antigravity/scratch/clawhunt-p16798/milestones/checkpoints/check_m4.py /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/workspace /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/emr.db`
```text
M4 CHECKPOINT PASSED: shadow_verify diff_count=0 across 1800 encounters.
```

### M5 — PASSED (0.849s)
- Started: `2026-12-26T01:14:54Z` | Finished: `2026-12-26T01:14:55Z` | Est. Tokens: `3200`
- Command: `/Users/xfb/.gemini/antigravity/brain/964df031-87c9-474f-b52a-7d748085598a/scratch/p16798_venv/bin/python /Users/xfb/.gemini/antigravity/scratch/clawhunt-p16798/milestones/checkpoints/check_m5.py /var/folders/1b/vqzdg83521b_d5nygcx4k0tw0000gn/T/p16798_trial_f20bttlv/workspace`
```text
M5 CHECKPOINT PASSED: full verifier suite exited 0.
```

## Summary
- **Milestones Passed:** 5/5
- **Total Checkpoint Duration:** `1.279s`
- **Total Estimated Tokens (commands/outputs):** `12200` (note: explicit estimate, not billed provider telemetry)
