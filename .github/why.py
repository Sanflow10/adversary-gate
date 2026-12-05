"""Print why the gate decided, as annotations: the job log needs an account to open."""
import json
import sys

with open(sys.argv[1], encoding="utf-8") as log:
    rows = [json.loads(line) for line in log if line.strip()]
# A claim's record says why it was verified or not; the decision's holds the measurement's reason.
for row in rows:
    reason = (row.get("mutation") or {}).get("reason") if row.get("kind") == "decision" else row.get("reason")
    if reason:
        print(f"::notice::{row.get('test_id') or 'suite strength'}: {reason}")
