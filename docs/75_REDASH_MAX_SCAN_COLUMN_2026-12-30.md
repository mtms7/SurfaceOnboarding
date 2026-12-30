# 75. Maximum scan Duration in the tenant copy (Redash queries 253 and 257)

**Status: owner step, not done. Only after the PC and the VM both show release r56.**

## Why

Owner report 2026-12-30 (CO-0895): the "need attention" list says "Max scan not checked" although the value is set in BackOffice. The
tenant copy has no such value: queries 253 (EU) and 257 (US) do not select it (0 of 5,513 tenants). From r56 on, the dashboard reads the
column when it is there.

## The change (one line in each query)

In the final `$project` of saved query 253, and of saved query 257, add:

```
"campaignsTimeoutInHours": 1
```

The name is the one BackOffice uses for this field. Leave every other line unchanged. Run the query once before saving: a tenant whose
value you know must show it (90 for a Surface tenant, 24 for a CE-only tenant).

## Order matters

1. PC and VM on r56 first. The collector of r55 and older stops with `redash_query_changed` when a query has a column it does not know;
   the tenant copy then gets old and, after a few hours, the dashboard refuses every onboarding.
2. Then save both queries.
3. Before a rollback to r55: remove the line from both queries.

After saving, check on the PC: `python tools/redash_inventory_collector.py --probe --query-id 253`, then the same with 257. The copy in
Redash is made once a day, so a value changed in BackOffice today shows here up to a day later.

## What the dashboard does with it

* A whole number of hours from 0 up to the limit in `redash_inventory.py` is shown and compared: 90 for Case 3 and Surface-only, 24 for
  CE-only. Anything else counts as "not checked" for that tenant. It never stops the copy, which the duplicate check needs.
* A missing column is not an error and is not reported as one.
