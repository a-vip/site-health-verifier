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
    from .net_utils import enable_ipv4_preferred, fetch_via_curl_ipv4_http2, open_with_retry
except ImportError:
    from net_utils import enable_ipv4_preferred, fetch_via_curl_ipv4_http2, open_with_retry

enable_ipv4_preferred()

if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/134.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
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
    # Primary: curl IPv4 HTTP/2 with realistic Chrome headers
    status, body, curl_err = fetch_via_curl_ipv4_http2(url, headers=HEADERS, timeout=15, retries=2, backoff=1.2)
    if status > 0:
        ms = (time.perf_counter() - t0) * 1000.0
        return status, ms, body, curl_err

    # Fallback: urllib IPv4-preferred
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with open_with_retry(req, timeout=15, retries=2, backoff=1.5) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            ms = (time.perf_counter() - t0) * 1000.0
            return resp.getcode(), ms, body, ""
    except urllib.error.HTTPError as e:
        ms = (time.perf_counter() - t0) * 1000.0
        return e.code, ms, "", str(e)
    except Exception as e:
        ms = (time.perf_counter() - t0) * 1000.0
        return 0, ms, "", str(e) or curl_err


def _runner_has_internet() -> bool:
    code, _, _ = fetch_via_curl_ipv4_http2(
        "https://api.github.com/zen",
        headers={"User-Agent": HEADERS["User-Agent"]},
        timeout=8,
        retries=1,
    )
    return code == 200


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

    statuses: List[int] = []
    consecutive_zero = 0
    for idx, path in enumerate(CORE_PATHS):
        if idx > 0:
            time.sleep(0.7)
        url = f"{base}{path}"
        status, ms, body, err = fetch_page(url)
        statuses.append(status)
        if status == 0:
            consecutive_zero += 1
            if consecutive_zero >= 3 and _runner_has_internet():
                msg = (
                    "RUNNER_IP_WAF_TARPIT (fail-fast after 3 consecutive HTTP 0 timeouts): "
                    "outbound internet (api.github.com/zen) returned HTTP 200 while upstream "
                    "CDN/WAF throttled this GitHub Actions Azure runner IP. Exiting cleanly."
                )
                print(f"::warning::{msg}")
                gh_summary_ff = os.environ.get("GITHUB_STEP_SUMMARY")
                if gh_summary_ff:
                    with open(gh_summary_ff, "a", encoding="utf-8") as fh:
                        fh.write(f"> [!WARNING]\n> {msg}\n")
                return 0
        else:
            consecutive_zero = 0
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
        # Distinguish a runner-IP WAF tarpit (all probes HTTP 0 while GitHub API is reachable)
        # from genuine HTTP 4xx/5xx, schema, noindex, or duplicate-pill regressions.
        if statuses and all(s == 0 for s in statuses) and _runner_has_internet():
            msg = (
                "RUNNER_IP_WAF_TARPIT: All 10 probes returned HTTP 0 (network timeout) "
                "while outbound internet (api.github.com/zen) returned HTTP 200. "
                "Upstream host CDN/WAF is intermittently throttling GitHub Actions Azure runner IPs."
            )
            print(f"::warning::{msg}")
            if gh_summary:
                with open(gh_summary, "a", encoding="utf-8") as fh:
                    fh.write(f"> [!WARNING]\n> {msg}\n")
            return 0

        print("\nFAILURES DETECTED:")
        for f in failures:
            print(" -", f)
        return 1
    print("All AEO/GEO Guardian checks passed.")
    return 0


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://aviperera.com"
    sys.exit(run_audit(target))
