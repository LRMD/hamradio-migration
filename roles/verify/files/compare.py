#!/usr/bin/env python3
"""Legacy vs new host comparison + HTTP smoke tests for the hamradio.lt migration.

Inputs (in <data>/baseline/): legacy_db.tsv new_db.tsv legacy_pages.tsv new_pages.tsv
legacy_files.sha1 new_files.sha1 legacy_siteinfo.json new_siteinfo.json, plus
<data>/files/public_html/.htaccess for redirect rules.

HTTP checks hit BOTH hosts by IP with --resolve, so they work before DNS cutover.
Legacy is only sent GET requests (read-only).

Exit code: 0 = no FAIL findings, 1 = at least one FAIL. WARNs are reported only.
"""
import argparse
import difflib
import html
import json
import os
import re
import subprocess
import sys
import urllib.parse

FAIL, WARN, OK = "FAIL", "WARN", "OK"
findings = []
# How to reach the NEW host: normally just its IP. A test target behind published ports (local
# container) sets --new-port-map 443=18443,80=18080 and a private CA via --new-cacert.
NEW = {"ip": None, "ports": {}, "cacert": ""}


def pin(domain, ip, port):
    """curl args that send <domain>:<port> to ip without touching DNS (URL/Host header unchanged)."""
    if ip == NEW["ip"] and (NEW["ports"] or NEW["cacert"]):
        a = ["--connect-to", f"{domain}:{port}:{ip}:{NEW['ports'].get(port, port)}"]
        return a + (["--cacert", NEW["cacert"]] if NEW["cacert"] else [])
    return ["--resolve", f"{domain}:{port}:{ip}"]


def add(level, area, msg):
    findings.append({"level": level, "area": area, "msg": msg})


def read_tsv_kv(path):
    out = {}
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t", 1)
            if len(parts) == 2:
                out[parts[0]] = parts[1]
    return out


def read_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return [l.rstrip("\n") for l in f if l.strip()]


def curl(domain, ip, path, scheme="https", follow=False):
    port = 443 if scheme == "https" else 80
    url = f"{scheme}://{domain}{path}"
    cmd = ["curl", "-s", "-o", "-", "-w", "\n__META__%{http_code} %{redirect_url}",
           "--max-time", "30", *pin(domain, ip, port), url] + (["-L"] if follow else [])
    r = subprocess.run(cmd, capture_output=True)
    body, _, meta = r.stdout.rpartition(b"\n__META__")
    code, _, loc = meta.decode().partition(" ")
    return int(code or 0), loc.strip(), body.decode("utf-8", errors="replace")


def visible_text(body):
    m = re.search(r'<div[^>]+id="mw-content-text".*?>(.*)<div[^>]+(?:class="printfooter"|id="catlinks")', body, re.S)
    frag = m.group(1) if m else body
    frag = re.sub(r"<(script|style)\b.*?</\1>", " ", frag, flags=re.S)
    frag = re.sub(r"<[^>]+>", " ", frag)
    return re.sub(r"\s+", " ", html.unescape(frag)).strip()


ERROR_MARKERS = ["Lua error", "MWException", "Fatal error", "Internal error",
                 "<b>Warning</b>:", "<b>Deprecated</b>:", "Database error",
                 "[MediaWiki\\", "Exception caught"]


def check_db(b):
    old, new = read_tsv_kv(f"{b}/legacy_db.tsv"), read_tsv_kv(f"{b}/new_db.tsv")
    for k in sorted(set(old) | set(new)):
        if old.get(k) != new.get(k):
            add(FAIL, "db", f"{k}: legacy={old.get(k)} new={new.get(k)}")
    if not any(f["area"] == "db" for f in findings):
        add(OK, "db", f"{len(old)} metrics identical (row counts, max ids, user/image checksums)")


def check_pages(b):
    def load(p):
        d = {}
        for l in read_lines(p):
            ns, title, latest, sha1 = (l.split("\t") + ["", "", "", ""])[:4]
            d[(ns, title)] = (latest, sha1)
        return d
    old, new = load(f"{b}/legacy_pages.tsv"), load(f"{b}/new_pages.tsv")
    missing = sorted(set(old) - set(new))
    extra = sorted(set(new) - set(old))
    changed = sorted(k for k in set(old) & set(new) if old[k] != new[k])
    for k in missing[:50]:
        add(FAIL, "pages", f"missing on new: ns={k[0]} {k[1]}")
    for k in extra[:50]:
        add(FAIL, "pages", f"only on new: ns={k[0]} {k[1]}")
    for k in changed[:50]:
        add(FAIL, "pages", f"latest revision/sha1 differs: ns={k[0]} {k[1]} legacy={old[k]} new={new[k]}")
    if not (missing or extra or changed):
        add(OK, "pages", f"{len(old)} pages: identical latest revision + sha1")
    return old


def check_files(b):
    def load(p):
        return {l[42:]: l[:40] for l in read_lines(p) if len(l) > 42}
    old, new = load(f"{b}/legacy_files.sha1"), load(f"{b}/new_files.sha1")
    # images/temp/index.html is a directory guard MediaWiki 1.47 writes itself. Only that one
    # file: the rest of images/temp/ is real legacy upload-stash data and must be compared.
    ignore = re.compile(r"^\./w/(LocalSettings\.php|.*\.sql\.gz|images/temp/index\.html)$")
    old = {k: v for k, v in old.items() if not ignore.match(k)}
    new = {k: v for k, v in new.items() if not ignore.match(k)}
    missing = sorted(set(old) - set(new))
    extra = sorted(set(new) - set(old))
    changed = sorted(k for k in set(old) & set(new) if old[k] != new[k])
    for k in missing[:50]:
        add(FAIL, "files", f"missing on new: {k}")
    for k in changed[:50]:
        add(FAIL, "files", f"content differs: {k}")
    for k in extra[:20]:
        add(WARN, "files", f"only on new: {k}")
    if not (missing or changed):
        add(OK, "files", f"{len(old)} files (uploads + static site) identical by sha1")


def check_siteinfo(b):
    try:
        o = json.load(open(f"{b}/legacy_siteinfo.json"))["query"]["statistics"]
        n = json.load(open(f"{b}/new_siteinfo.json"))["query"]["statistics"]
    except Exception as e:  # noqa: BLE001
        add(FAIL, "siteinfo", f"cannot read siteinfo: {e}")
        return
    for k in ("pages", "articles", "edits", "images", "users", "admins"):
        if o.get(k) != n.get(k):
            # site_stats are cached counters (legacy itself is off by one vs real rows);
            # authoritative counts are checked in check_db, so only warn here.
            add(WARN, "siteinfo", f"{k}: legacy={o.get(k)} new={n.get(k)} (cached counter; run initSiteStats --update if needed)")
    add(OK, "siteinfo", "statistics compared: " + ", ".join(f"{k}={n.get(k)}" for k in ("pages", "edits", "images", "users")))


def parse_redirects(htaccess):
    out = []
    if not os.path.exists(htaccess):
        return out
    for l in read_lines(htaccess):
        m = re.match(r"^\s*Redirect(?:Permanent)?\s+(?:(\d{3}|permanent|temp)\s+)?(\S+)\s+(\S+)", l)
        if m:
            out.append(m.group(2))
    return out


def check_http(args, pages):
    d, old_ip, new_ip = args.domain, args.legacy_ip, args.new_ip
    urls = ["/", "/index.htm", "/index.html", "/knowledgebase.html", "/robots.txt",
            "/sitemap.xml", "/hrl.png", "/wiki/", "/w/index.php",
            "/w/api.php?action=query&meta=siteinfo&format=json",
            "/wiki/Special:RecentChanges", "/wiki/Special:Categories",
            "/wiki/Special:UserLogin", "/wiki/Special:Search?search=LY1",
            "/w/load.php?modules=startup&only=scripts&skin=vector"]
    redirects = parse_redirects(f"{args.data}/files/public_html/.htaccess")
    urls += redirects
    ns0 = sorted(t for (ns, t) in pages if ns == "0")
    if ns0 and args.sample:
        step = max(1, len(ns0) // args.sample)
        urls += ["/wiki/" + urllib.parse.quote(t) for t in ns0[::step][: args.sample]]

    stats = {"checked": 0, "status_mismatch": 0, "redirect_mismatch": 0, "low_similarity": 0}
    for u in urls:
        oc, ol, ob = curl(d, old_ip, u)
        nc, nl, nb = curl(d, new_ip, u)
        stats["checked"] += 1
        if oc != nc:
            stats["status_mismatch"] += 1
            add(FAIL, "http", f"{u}: status legacy={oc} new={nc}")
            continue
        if ol != nl:
            stats["redirect_mismatch"] += 1
            add(FAIL, "http", f"{u}: redirect legacy={ol} new={nl}")
        for mk in ERROR_MARKERS:
            if mk in nb and mk not in ob:
                add(FAIL, "http", f"{u}: error marker on new: {mk!r}")
        if nc == 200 and u.startswith("/wiki/") and "Special:" not in u:
            ratio = difflib.SequenceMatcher(None, visible_text(ob), visible_text(nb), autojunk=False).quick_ratio()
            if ratio < args.similarity:
                stats["low_similarity"] += 1
                add(WARN, "render", f"{u}: rendered text similarity {ratio:.2f} < {args.similarity}")
        elif nc == 200 and not u.startswith("/w/"):
            if ob != nb:
                add(FAIL, "http", f"{u}: static body differs")
    add(OK, "http", f"{stats['checked']} URLs compared ({len(redirects)} .htaccess redirects); "
        f"status mismatches={stats['status_mismatch']}, redirect mismatches={stats['redirect_mismatch']}, "
        f"low-similarity renders={stats['low_similarity']}")


def curl_head(domain, ip, path):
    """Status + response headers (lower-cased names) via GET, pinned to ip."""
    r = subprocess.run(["curl", "-s", "-o", "/dev/null", "-D", "-", "--max-time", "30",
                        *pin(domain, ip, 443), f"https://{domain}{path}"],
                       capture_output=True, text=True)
    lines = r.stdout.splitlines()
    code = int(lines[0].split()[1]) if lines and len(lines[0].split()) > 1 else 0
    hdrs = {}
    for l in lines[1:]:
        k, _, v = l.partition(":")
        if v:
            hdrs[k.strip().lower()] = v.strip()
    return code, hdrs


def check_alt_host(args, pages):
    """The migration name (e.g. new.hamradio.lt) must serve the same site as the main name on
    the new host, keep MW redirects on itself, and carry X-Robots-Tag: noindex."""
    d, alt, ip = args.domain, args.alt_domain, args.new_ip
    urls = ["/", "/index.htm", "/knowledgebase.html", "/robots.txt", "/wiki/", "/w/index.php",
            "/wiki/Special:RecentChanges", "/wiki/Special:UserLogin"]
    ns0 = sorted(t for (ns, t) in pages if ns == "0")
    urls += ["/wiki/" + urllib.parse.quote(t) for t in ns0[:: max(1, len(ns0) // 10)][:10]]
    bad = 0
    for u in urls:
        pc, pl, _ = curl(d, ip, u)
        ac, al, _ = curl(alt, ip, u)
        if pc != ac:
            bad += 1
            add(FAIL, "alt-host", f"{alt}{u}: status {ac}, {d} gives {pc}")
        # MediaWiki's own redirects must stay on the name the visitor used
        if al and u.startswith(("/w/", "/wiki/")) and urllib.parse.urlparse(al).hostname not in (alt, None):
            bad += 1
            add(FAIL, "alt-host", f"{alt}{u}: redirects off-host to {al}")
    c, h = curl_head(alt, ip, "/")
    if "noindex" not in h.get("x-robots-tag", ""):
        add(FAIL, "alt-host", f"{alt}: X-Robots-Tag noindex missing (got {h.get('x-robots-tag')!r})")
    c, h = curl_head(d, ip, "/")
    if "x-robots-tag" in h:
        add(FAIL, "alt-host", f"{d}: unexpected X-Robots-Tag {h['x-robots-tag']!r} on the main name")
    tls = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{ssl_verify_result}", "--max-time", "15",
                          *pin(alt, ip, 443), f"https://{alt}/"], capture_output=True, text=True).stdout
    if tls != "0":
        add(FAIL, "alt-host", f"{alt}: TLS certificate does not verify (curl ssl_verify_result={tls})")
    if not bad:
        add(OK, "alt-host", f"{alt}: {len(urls)} URLs match {d} on the new host; redirects stay on {alt}; noindex + valid TLS")


def check_security(args):
    d, ip = args.domain, args.new_ip
    for u in ["/w/wiki-2026-09-01.sql.gz", "/w/wiki-2026-04-27.sql.gz", "/w/cache/",
              "/w/maintenance/run.php", "/w/composer.json"]:
        c, _, _ = curl(d, ip, u)
        if c not in (403, 404):
            add(FAIL, "security", f"{u} returned {c} on new (expected 403/404)")
    c, _, b = curl(d, ip, "/w/LocalSettings.php")
    if b.strip():
        add(FAIL, "security", "/w/LocalSettings.php returns a body (source leak?)")
    # localized wikis redirect Special:Version (lt: Specialus:Versija), so follow it
    c, _, b = curl(d, ip, "/wiki/Special:Version", follow=True)
    if args.mw_version not in b:
        add(FAIL, "version", f"Special:Version does not show {args.mw_version}")
    else:
        add(OK, "version", f"MediaWiki {args.mw_version} confirmed via Special:Version")
    c, _, _ = curl(d, ip, "/", scheme="http")
    if c not in (200, 301, 302):
        add(FAIL, "http", f"plain HTTP / returned {c}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--domain", required=True)
    ap.add_argument("--legacy-ip", required=True)
    ap.add_argument("--new-ip", required=True)
    ap.add_argument("--mw-version", required=True)
    ap.add_argument("--sample", type=int, default=50)
    ap.add_argument("--similarity", type=float, default=0.90)
    ap.add_argument("--skip-http", action="store_true")
    ap.add_argument("--alt-domain", default="", help="second name served by the new host, e.g. new.hamradio.lt")
    ap.add_argument("--new-port-map", default="", help="e.g. 443=18443,80=18080 (new host behind published ports)")
    ap.add_argument("--new-cacert", default="", help="CA bundle for the new host's certificate (test CA)")
    args = ap.parse_args()
    NEW["ip"], NEW["cacert"] = args.new_ip, args.new_cacert
    NEW["ports"] = {int(k): int(v) for k, v in (x.split("=") for x in args.new_port_map.split(",") if x)}
    b = f"{args.data}/baseline"

    check_db(b)
    pages = check_pages(b)
    check_files(b)
    check_siteinfo(b)
    if not args.skip_http:
        check_http(args, pages)
        check_security(args)
        if args.alt_domain:
            check_alt_host(args, pages)

    order = {FAIL: 0, WARN: 1, OK: 2}
    findings.sort(key=lambda f: order[f["level"]])
    counts = {lvl: sum(f["level"] == lvl for f in findings) for lvl in (FAIL, WARN, OK)}
    lines = [f"# Migration verification: {args.domain}", "",
             f"legacy={args.legacy_ip} new={args.new_ip}  FAIL={counts[FAIL]} WARN={counts[WARN]} OK={counts[OK]}", "",
             "| level | area | detail |", "|---|---|---|"]
    for f in findings:
        detail = f["msg"].replace("|", "\\|")
        lines.append(f"| {f['level']} | {f['area']} | {detail} |")
    report = "\n".join(lines) + "\n"
    open(f"{b}/report.md", "w").write(report)
    json.dump(findings, open(f"{b}/report.json", "w"), indent=1)
    print(report)
    sys.exit(1 if counts[FAIL] else 0)


if __name__ == "__main__":
    main()
