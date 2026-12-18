#!/usr/bin/env python3
"""
aeo_guardian.py - Nightly AEO/GEO, JSON-LD Schema, Speed & Zero-Duplicate Guardian.
Audits core aviperera.com hubs for HTTP 200, TTFB latency, metadata completeness,
valid JSON-LD structured graphs (including FAQPage + Person on /faq/ and ProfilePage on /press/),
and zero duplicate expertise tabs on /about/.
"""

import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

try:
    from .net_utils import enable_ipv4_preferred, open_with_retry
except ImportError:
    from net_utils import enable_ipv4_preferred, open_with_retry

enable_ipv4_preferred()

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HEADERS = {
    "User-Agent": "AviAEO-Guardian/1.0 (+https://aviperera.com)",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

CORE_PATHS = [
    "/",
    "/about/",
    "/faq/",
    "/press/",
    "/articles/",
    "/ai-policy-tracker/",
    "/ai-policy-timeline/",
    "/projects/",
    "/consulting/",
    "/systems-database/",
]


def fetch_page(url: str) -> Tuple[int, float, str, str]:
    t0 = time.perf_counter()
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with open_with_retry(req, timeout=15, retries=3, backoff=1.5) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            ms = (time.perf_counter() - t0) * 1000.0
            return resp.getcode(), ms, body, ""
    except urllib.error.HTTPError as e:
        ms = (time.perf_counter() - t0) * 1000.0
        return e.code, ms, "", str(e)
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000.0
        return 0, ms, "", str(e)


def parse_json_ld(html_text: str) -> Tuple[int, List[str], List[Dict[str, Any]]]:
    raw_blocks = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        re.S | re.I,
    )
    errors: List[str] = []
    parsed: List[Dict[str, Any]] = []
    for idx, raw in enumerate(raw_blocks, 1):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                parsed.append(obj)
            elif isinstance(obj, list):
                for item in obj:
                    if isinstance(item, dict):
                        parsed.append(item)
        except Exception as e:
            errors.append(f"JSON-LD block #{idx} invalid: {e}")
    return len(raw_blocks), errors, parsed


def extract_meta(html_text: str) -> Dict[str, Any]:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else ""

    desc_m = re.search(
        r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']*)["\']',
        html_text,
        re.I,
    ) or re.search(
        r'<meta[^>]+content=["\']([^"\']*)["\'][^>]+name=["\']description["\']',
        html_text,
        re.I,
    )
    desc = html.unescape(desc_m.group(1).strip()) if desc_m else ""

    canon_m = re.search(
        r'<link[^>]+rel=["\']canonical["\'][^>]+href=["\']([^"\']+)["\']',
        html_text,
        re.I,
    )
    canonical = canon_m.group(1).strip() if canon_m else ""
    noindex = bool(
        re.search(r'<meta[^>]+name=["\']robots["\'][^>]+content=["\'][^"\']*noindex', html_text, re.I)
    )
    return {"title": title, "desc": desc, "canonical": canonical, "noindex": noindex}


def flatten_types(blocks: List[Dict[str, Any]]) -> Tuple[List[str], List[Dict[str, Any]]]:
    types: List[str] = []
    nodes: List[Dict[str, Any]] = []
    for blk in blocks:
        graph = blk.get("@graph")
        if isinstance(graph, list):
            for n in graph:
                if isinstance(n, dict):
                    nodes.append(n)
                    t = n.get("@type")
                    if isinstance(t, str):
                        types.append(t)
                    elif isinstance(t, list):
                        types.extend(str(x) for x in t)
        else:
            nodes.append(blk)
            t = blk.get("@type")
            if isinstance(t, str):
                types.append(t)
            elif isinstance(t, list):
                types.extend(str(x) for x in t)
    return types, nodes


def run_audit(base_url: str) -> int:
    base = base_url.rstrip("/")
    rows: List[str] = []
    failures: List[str] = []

    for path in CORE_PATHS:
        url = f"{base}{path}"
        status, ms, body, err = fetch_page(url)
        page_issues: List[str] = []

        if status != 200:
            page_issues.append(f"HTTP {status} ({err or 'unexpected status'})")
        if body:
            meta = extract_meta(body)
            if not meta["title"]:
                page_issues.append("Missing <title>")
            if not meta["desc"] and path not in ("/ai-policy-tracker/", "/ai-policy-timeline/"):
                page_issues.append("Missing meta description")
            if meta["noindex"]:
                page_issues.append("Unexpected noindex directive")

            ld_count, ld_errs, ld_blocks = parse_json_ld(body)
            page_issues.extend(ld_errs)
            types, nodes = flatten_types(ld_blocks)

            if path == "/faq/":
                faq_nodes = [n for n in nodes if n.get("@type") == "FAQPage"]
                if not faq_nodes:
                    page_issues.append("Missing FAQPage JSON-LD")
                else:
                    q_cnt = len(faq_nodes[0].get("mainEntity") or [])
                    if q_cnt < 10:
                        page_issues.append(f"FAQPage has only {q_cnt} questions (<10)")
                if "Person" not in types:
                    page_issues.append("Missing Person entity in /faq/ JSON-LD")

            if path == "/press/":
                if "ProfilePage" not in types:
                    page_issues.append("Missing ProfilePage JSON-LD on /press/")
                if "Person" not in types:
                    page_issues.append("Missing Person JSON-LD on /press/")

            if path == "/about/":
                tabs = re.findall(r'class="ab-tab-btn[^"]*"[^>]*>(.*?)</button>', body, re.S)
                norm = [html.unescape(re.sub(r"\s+", " ", t)).strip().lower() for t in tabs]
                if len(norm) != len(set(norm)):
                    page_issues.append(f"Duplicate expertise pills on /about/ ({len(norm)} total vs {len(set(norm))} unique)")
                if len(norm) < 10:
                    page_issues.append(f"Too few expertise pills rendered on /about/ ({len(norm)})")

        badge = "PASS" if not page_issues else "FAIL"
        if page_issues:
            failures.append(f"{path}: " + "; ".join(page_issues))
        rows.append(f"| `{path}` | {status} | {ms:.0f} ms | **{badge}** | {('; '.join(page_issues)) or 'All checks passed'} |")

    summary_md = "\n".join([
        f"## AEO / GEO & Link Guardian Report ({base})",
        "",
        "| Path | HTTP | Fetch Time | Status | Notes |",
        "| :--- | :--- | :--- | :--- | :--- |",
        *rows,
        "",
    ])
    print(summary_md)

    gh_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if gh_summary:
        with open(gh_summary, "a", encoding="utf-8") as fh:
            fh.write(summary_md + "\n")

    if failures:
        print("\nFAILURES DETECTED:")
        for f in failures:
            print(" -", f)
        return 1
    print("All AEO/GEO Guardian checks passed.")
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://aviperera.com"
    sys.exit(run_audit(target))
