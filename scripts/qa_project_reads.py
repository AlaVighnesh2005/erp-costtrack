"""Opt-in, GET-only Oracle project query comparison; prints timings/counts only.

Uses the configured integration identity, without creating application sessions,
writing project records, or exporting credentials and project/person details.
"""
import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


async def compare(samples):
    from backend.core import db
    from backend.erp import CLOSED, get_adapter
    from backend.entry_context import PROJECT_FIELDS

    adapter = get_adapter()
    if adapter is None:
        raise RuntimeError("No configured integration identity")
    timings = {"legacy": [], "larger_page": []}
    all_equal = True
    try:
        for sample in range(samples):
            payloads = {}
            # Alternate order to reduce the influence of pod/network warm-up.
            for mode in (("legacy", "larger_page") if sample % 2 == 0 else ("larger_page", "legacy")):
                offset, rows, pages = 0, [], []
                size = 200 if mode == "legacy" else 500
                started = time.perf_counter()
                async with adapter.connection() as client:
                    while len(rows) < 5000:
                        page_started = time.perf_counter()
                        response = await client.get(adapter._url("fscmRestApi", "projects"),
                            params={"fields": PROJECT_FIELDS, "orderBy": "ProjectId", "limit": min(size, 5000-len(rows)),
                                "offset": offset, "onlyData": "true"}, headers={"Accept": "application/json"})
                        if response.status_code != 200:
                            print(json.dumps({"stopped": True, "mode": mode, "http_status": response.status_code}), flush=True)
                            return 1
                        body = response.json()
                        page = body.get("items")
                        if not isinstance(page, list):
                            raise ValueError("Unverified Oracle collection")
                        pages.append({"ms": round((time.perf_counter()-page_started)*1000, 1), "rows": len(page),
                            "returned_limit": body.get("limit"), "decoded_bytes": len(response.content)})
                        rows.extend(page)
                        if not body.get("hasMore"):
                            break
                        if not page:
                            raise ValueError("Incomplete Oracle collection")
                        offset += len(page)
                    else:
                        raise ValueError("Collection exceeded probe cap")
                payloads[mode] = [row for row in rows if row.get("ProjectNumber") and row.get("ProjectStatus") not in CLOSED]
                result = {"ms": round((time.perf_counter()-started)*1000, 1), "upstream_rows": len(rows),
                          "eligible_rows": len(payloads[mode]), "pages": pages}
                timings[mode].append(result)
                print(json.dumps({"sample": sample+1, "mode": mode, **result}), flush=True)
            all_equal = all_equal and payloads["legacy"] == payloads["larger_page"]
        report = {"transport": "Live Oracle GET only; configured integration identity; sequential observations",
            "samples_per_mode": samples, "production_writes": 0, "identical_eligible_payloads": all_equal,
            "results": {mode: {"median_ms": statistics.median(row["ms"] for row in values),
                "samples": values} for mode, values in timings.items()}}
        destination = ROOT / ".local" / "qa" / "project-live-reads.json"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({key: value for key, value in report.items() if key != "results"}), flush=True)
        print(json.dumps({mode: {"median_ms": data["median_ms"]} for mode, data in report["results"].items()}), flush=True)
        return int(not all_equal)
    except Exception as error:
        print(json.dumps({"error_type": type(error).__name__}), flush=True)
        return 1
    finally:
        await db.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-read-only", action="store_true", help="Explicitly allow the configured Oracle GETs")
    parser.add_argument("--samples", type=int, default=3)
    args = parser.parse_args()
    if not args.live_read_only or not 1 <= args.samples <= 5:
        parser.error("Pass --live-read-only and choose 1–5 samples")
    return asyncio.run(compare(args.samples))


if __name__ == "__main__":
    raise SystemExit(main())
