"""Shared by the scanner and the standalone (stdlib-only) Telegram worker."""


def previous_state(api):
    rows = api("GET", "scan_runs", params={
        "select": "sources,finished_at,status", "sources->rss_retry": "not.is.null",
        "finished_at": "not.is.null", "order": "finished_at.desc", "limit": "1",
    })
    row = rows[0] if rows else {}
    state = dict(row.get("sources") or {})
    # A charter check, diagnostic, or interrupted scan can record a block
    # before the main scanner writes its snapshot. Use the first such block
    # as a stable key in both workers, without copying old queue offsets.
    since = "gt." + row["finished_at"] if row else "not.is.null"
    if not state.get("google_incident_at"):
        blocks = api("GET", "scan_runs", params={
            "select": "finished_at", "status": "eq.blocked",
            "finished_at": since, "order": "finished_at.asc", "limit": "1",
        })
        if blocks or row.get("status") == "blocked":
            state.update(google_incident_at=row.get("finished_at") if row.get("status") == "blocked"
                         else blocks[0]["finished_at"], google="blocked", google_clean_scans=0)
    if state.get("google_clean_scans") and (
        row.get("status") in {"error","blocked"} or api("GET", "scan_runs", params={
            "select": "id", "status": "in.(error,blocked)", "finished_at": since, "limit": "1",
        })
    ):
        state["google_clean_scans"] = 0
    return state
