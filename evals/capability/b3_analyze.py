"""Crawl4AI rows with and without a stealth or user-agent flag in the transcript."""


def split_crawl4ai(runs: list[dict[str, object]]) -> dict[str, list[str]]:
    flagged: list[str] = []
    plain: list[str] = []
    for run in runs:
        if run.get("arm") != "cc_crawl4ai":
            continue
        bucket = flagged if run.get("crawl4ai_stealth") else plain
        bucket.append(str(run.get("id", "")))
    return {"with_stealth_fields": flagged, "without_stealth_fields": plain}
