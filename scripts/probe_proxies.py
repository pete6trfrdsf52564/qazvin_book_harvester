#!/usr/bin/env python3
"""Rank candidate HTTP(S) proxies by whether they can open the catalog search page.

Candidates come from the QB_PROXY_CANDIDATES environment variable (one ``host:port`` or
``http://host:port`` per line), normally a GitHub Actions secret. Results are printed by
candidate number only, so proxy addresses never appear in public workflow logs.
Uses only the Python standard library. Sends at most ``--attempts`` requests per proxy.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import os
import ssl
import sys
import time
import urllib.request

URL = "https://lib.qazvin.iau.ir/portal/tabid/39/Default.aspx"
MARKERS = ("simorgh", "Simorgh", "DesktopModules")


def normalize(candidate: str) -> str:
    candidate = candidate.strip()
    return candidate if "://" in candidate else f"http://{candidate}"


def probe(proxy: str, attempts: int, timeout: float) -> dict:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy, "https": proxy}),
        urllib.request.HTTPSHandler(context=ssl.create_default_context()),
    )
    results = []
    for _ in range(attempts):
        start = time.monotonic()
        try:
            request = urllib.request.Request(URL, headers={"User-Agent": "QazvinBookMetadataHarvester/0.2 (proxy check)"})
            with opener.open(request, timeout=timeout) as response:
                body = response.read(400_000).decode("utf-8", "ignore")
                ok = response.status == 200 and any(m in body for m in MARKERS)
                results.append(("ok" if ok else f"http_{response.status}", time.monotonic() - start))
        except urllib.error.HTTPError as exc:
            results.append((f"http_{exc.code}", time.monotonic() - start))
        except Exception as exc:  # timeouts, refused, TLS errors
            results.append((type(exc).__name__, time.monotonic() - start))
        time.sleep(1)
    good = [t for status, t in results if status == "ok"]
    return {"ok": len(good), "avg": sum(good) / len(good) if good else None, "results": results}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--attempts", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--workers", type=int, default=16)
    args = parser.parse_args()
    candidates = [normalize(c) for c in os.environ.get("QB_PROXY_CANDIDATES", "").splitlines() if c.strip()]
    if not candidates:
        print("QB_PROXY_CANDIDATES is empty")
        return 1
    with cf.ThreadPoolExecutor(args.workers) as pool:
        reports = list(pool.map(lambda p: probe(p, args.attempts, args.timeout), candidates))
    ranked = sorted(range(len(candidates)), key=lambda i: (-reports[i]["ok"], reports[i]["avg"] or 999))
    print(f"{len(candidates)} candidates, {args.attempts} attempts each")
    for i in ranked:
        r = reports[i]
        detail = ", ".join(f"{s}:{t:.1f}s" for s, t in r["results"])
        avg = f"{r['avg']:.1f}s" if r["avg"] else "-"
        print(f"#{i + 1:03d} ok={r['ok']}/{args.attempts} avg={avg} [{detail}]")
    working = sum(1 for r in reports if r["ok"])
    print(f"WORKING={working}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
