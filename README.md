# hamradio.lt: CentOS 7 → AlmaLinux 9 migration

Ansible project that rebuilds the `hamradio.lt` server on AlmaLinux 9 with a current stack.
It moves the wiki's database and files from the old server, then checks the new server
against the old one.

**The legacy host is never modified.** Every interaction with it is a read over SSH from the
controller: `cat`, `find`/`sha1sum`, `SELECT`, `mysqldump --single-transaction`, and rsync in
sender mode. No Ansible modules run on it, so no `~/.ansible/tmp` is created there. Its
MariaDB root password is read from Webmin's config inside the remote shell and never leaves
the host.

## What the legacy host runs (scan 2026-12-02)

| | Legacy (`rxrs.c.dedikuoti.lt`, 89.40.4.75) | New |
|---|---|---|
| OS | CentOS 7.9, OpenVZ container, 1 vCPU / 2 GB | AlmaLinux 9 |
| Edge | Apache on :80/:443 directly | **HAProxy** on :80/:443 (TLS, routing by Host); ready for podman backends |
| Web | Apache 2.4.6 + mod_fcgid (Virtualmin-managed) | Apache 2.4 (AppStream) on 127.0.0.1:8080/8443 + PHP-FPM, own pool as `rxrs` |
| PHP | 8.0.30 (Remi), plus unused 7.0 (SCL) and 7.4 | **8.4** (Remi module) |
| DB | MariaDB 10.5.10 | **MariaDB 12.3 LTS** (rpm.mariadb.org) |
| App | MediaWiki 1.40.1 (EOL) | **MediaWiki 1.47.0 LTS** (supported until 2029-11) |
| TLS | Let's Encrypt via Virtualmin (expires 2027-02-20) | In HAProxy: legacy cert for staging, then certbot `--standalone` behind HAProxy |
| Panel | Webmin 1.974 / Usermin / Virtualmin 6.16 | not carried over |

**Site content** (`/home/rxrs/public_html`, user `rxrs` uid 1000):
- Static landing pages: `index.html` (exam-prep page), `index.htm`, `knowledgebase.html`, `hrl.png`, `sitemap/`, `robots.txt`.
- `.htaccess`: the `/wiki/*` rewrite plus **282 `Redirect 301`** rules from old `/silent_key/*.htm` URLs to wiki pages.
- `w/`: MediaWiki. 1,152 pages, 2,124 revisions, 380 files (168 MB `images/`), 1,976 users.
  DB `wiki` is 412 MB (utf8 / `utf8_lithuanian_ci`, tables are `binary`). Only `searchindex` is MyISAM; it is rebuilt after import.
- Loaded extensions: AbuseFilter, CategoryTree, MultimediaViewer, PageImages, SecureLinkFixer, VisualEditor,
  WikiEditor, ParserFunctions, Cite, Nuke (bundled); **AutoCreateCategoryPages, DataTransfer, Disambiguator,
  SimpleBatchUpload** (fetched separately; TemplateStyles now ships with 1.47). Skins: Vector (default), MinervaNeue, MonoBook, Timeless.
- Customisation inside MW core: `resources/assets/hrl.png` (the logo). Found by checksumming legacy `w/` against a clean 1.40.1 tarball.
- **Mail:** MW sends via authenticated SMTP to `anakonda.serveriai.lt:587` with STARTTLS (`$wgSMTP` in LocalSettings).
  The legacy local Postfix sent nothing outbound (maillog shows only `relay=local`: root cron mail plus inbound spam
  attempts). No PHP `mail()` callers or forms exist outside MW.
  MW 1.47 switched from PEAR Mail to Symfony Mailer, but it still reads the same `$wgSMTP` keys, so the config carries over unchanged.
  Symfony verifies the relay's certificate (`*.serveriai.lt`, DigiCert G2 root); this was checked from the controller and passes.
  Mail is checked automatically on the new host (see verify).

**Scope: the new host runs web (Apache + PHP-FPM) and DB (MariaDB) only.**
`roles/common` **fails** if any of these are installed: webmin, usermin, virtualmin, bind, dovecot,
postfix/sendmail/exim, proftpd/vsftpd, xinetd (`excluded_packages`). Nothing Virtualmin-related is pulled from legacy:
only `public_html/`, the `wiki` DB dump and the TLS cert/key.

**Not migrated (on purpose):**
- **named:** public NS are `ns1-4.serveriai.lt`, so the local zones are not authoritative.
- **postfix / dovecot / local mail:** MX is `anakonda.serveriai.lt`, and the web app does not use the local MTA. Local Maildir only holds 21 system notices.
- **proftpd (21/2222), Webmin/Usermin (10000/20000), xinetd, clamav/spamassassin:** not needed.
- `webmail.` / `admin.` aliases: they only redirected to the panels.
- PHP 7.0/7.4 runtimes: no `.php7*` files exist.
- my.cnf `encrypt-*` flags: no key-management plugin was loaded, so nothing was actually encrypted.
- No user crontabs besides Webmin's monitor.

## ⚠️ Security findings on the legacy host (not fixed, since the host is read-only for this work)

1. **Full DB dumps are publicly downloadable:** `https://hamradio.lt/w/wiki-2026-09-01.sql.gz` and
   `wiki-2026-04-27.sql.gz` return 200/206 to anyone. They contain user emails and password hashes.
   Move them out of the webroot now, and consider forcing password resets.
2. `/w/composer.json` and similar MW internals are reachable. The new vhost denies them.
3. `ini_set('display_errors', 1)` in LocalSettings. Removed on the new host.
4. The `wiki` DB user has global `*.*` privileges. The new host scopes it to `wiki.*`.
5. Everything is EOL: CentOS 7, PHP 8.0, MariaDB 10.5, MW 1.40.

## OpenVZ notes

- Target `wj2k-new` (80.208.226.148, `wj2k.c.dedikuoti.lt`): AlmaLinux 9.9 on kernel 5.14, so an OpenVZ/Virtuozzo 9 node. Good.
- Ask any future provider to confirm the node is **Virtuozzo/OpenVZ 9** (kernel 5.14) with an official AlmaLinux 9 template.
  The current host runs on an OpenVZ 7 node (kernel 3.10). AlmaLinux 9 there is reported as problematic (systemd, network-scripts template issue).
  If they only offer OpenVZ 7, take a KVM VPS or stay on AlmaLinux 8.
- **`initscripts` and `network-scripts` are permanently excluded from dnf** (`/etc/dnf/dnf.conf` and `[base]` in `automatic.conf`).
  The template's `network-scripts` conflicts with the newer `initscripts` update. Since `best=True`, that conflict would make every
  `dnf upgrade`, including the unattended ones, fail. Enforced by `playbooks/01-ensure-updates.yml` and by `roles/common`.
- Unattended upgrades: dnf-automatic, security updates only, daily at 04:30 plus up to 1 h random delay, and **never reboots**.
  This host's container reboot took about 21 min to come back (2026-12-02), so reboots stay manual.
- OpenVZ `boot_id` is the host kernel's and does not change when the container restarts. Reboot detection uses `uptime -s`.
- Containers: chronyd is disabled (the clock comes from the host), the timezone is set by symlink, SELinux tasks are skipped
  (SELinux is off in containers), and the hostname is left to the panel unless `target_hostname` is set.
- `firewall_enabled: false` if the node does not give the container netfilter/nftables (then filter in the provider panel).
- Needs: outbound TCP 587 to anakonda.serveriai.lt (mail), 443 to releases.wikimedia.org, gerrit, github, rpm.mariadb.org, rpms.remirepo.net.
- Sizing: legacy uses about 750 MB RAM of 2 GB and 7 GB disk. 2 GB RAM / 20 GB disk is enough; MW 1.47 wants `memory_limit` of 256M.

## Layout

```
inventory/hosts.yml          legacy (read-only) + target{db,web}  <- set new host here
inventory/group_vars/        versions, site identity, PHP limits, TLS mode
playbooks/00-scan-legacy.yml read-only inventory of legacy (raw only)
playbooks/01-ensure-updates.yml  ENSURE: initscripts + network-scripts excluded from dnf/dnf-automatic; unattended security upgrades, no auto-reboot
playbooks/05-precheck.yml    read-only target checks: OS/kernel, rpmdb, dnf check, scope, ports, outbound (+ optional reboot test)
playbooks/10-platform.yml    TIER 1: OS baseline, MariaDB (localhost), Apache+PHP-FPM (loopback), HAProxy edge
playbooks/20-migrate.yml     TIER 2: extract from legacy -> deploy MW 1.47 -> import -> update.php
playbooks/30-verify.yml      service checks + SMTP login + legacy-vs-new diff + HTTP smoke tests (gate)
site.yml                     10 + 20 + 30
roles/                       common, mariadb, webserver, haproxy, legacy_extract, mediawiki, verify
migration_data/              (gitignored, 0700) dump, files, TLS key, baselines, report.md
```

There is a single `target` host. MariaDB listens only on the socket and 127.0.0.1.

**Request path:** client → HAProxy :80/:443 → (Host map `/etc/haproxy/maps/hosts.map`) → backend.
`hamradio.lt` routes to Apache: HTTP traffic goes to `127.0.0.1:8080`, HTTPS traffic to `127.0.0.1:8443`. That way Apache's own
redirects keep the client's scheme, exactly like legacy. MW trusts `X-Forwarded-For` from loopback (`$wgCdnServersNoPurge`).
To put an app in a podman container later: publish it on `127.0.0.1:<port>`, then add it to `haproxy_backends` and `haproxy_routes`.
HAProxy stats and Prometheus metrics are at `127.0.0.1:8404` (`/metrics`).

## Runbook

```bash
ansible-galaxy collection install -r requirements.yml -p ./collections

# 0. set the new host in inventory/hosts.yml (rxrs-new: ansible_host: ...)
ansible -m ping target
ansible-playbook playbooks/05-precheck.yml          # read-only

# 1. Tier 1: platform
ansible-playbook playbooks/10-platform.yml

# 2. Tier 2: rehearsal migration (legacy stays live, nothing frozen)
ansible-playbook playbooks/20-migrate.yml

# 3. Verify: report in migration_data/baseline/report.md; fails on any FAIL
ansible-playbook playbooks/30-verify.yml
#    optional real mail through MW's mailer:  -e verify_send_test_email_to=you@example.org
#    test by hand without DNS: curl --resolve hamradio.lt:443:<NEW_IP> https://hamradio.lt/wiki/
```

### Cutover

1. Lower the TTL on the `hamradio.lt` / `www` A records at serveriai.lt (a day ahead).
2. Freeze edits on legacy. This is the **one manual write to legacy**: the owner adds `$wgReadOnly = 'Server migration';` to LocalSettings.
3. `ansible-playbook playbooks/20-migrate.yml -e mw_reimport=true` re-pulls and re-imports the DB and files. This is the final delta.
4. `ansible-playbook playbooks/30-verify.yml` must pass.
5. Switch the A records to the new IP.
6. `ansible-playbook playbooks/10-platform.yml -e certbot_issue=true -e certbot_email=...`
7. Keep legacy read-only for a rollback window, then decommission.

## Verified so far

- Read-only extraction rehearsed against live legacy: 45 s, 83 MB dump (`Dump completed` marker), 534 MB files, 4 baseline files.
- `compare.py` self-test (legacy vs legacy): DB (27 metrics), 1,152 page fingerprints, 811 file hashes
  and 307 HTTP checks (all 282 redirects) all match. It correctly flags the exposed dumps,
  `composer.json`, and the version not being 1.47.
- `ansible-playbook --syntax-check site.yml` passes. **Not yet run against an AlmaLinux 9 host.**

## Target state (2026-12-02, after Tier 1)

`playbooks/10-platform.yml` completes cleanly on `wj2k-new` and is idempotent (second run: `changed=0`).

| Component | Version | Listens |
|---|---|---|
| AlmaLinux | 9.9 (OpenVZ, kernel 5.14) | |
| HAProxy | 2.8.14 (AppStream, PROMEX built in) | `*:80`, `*:443` (h2), stats/metrics `127.0.0.1:8404` |
| Apache | 2.4.62 | `127.0.0.1:8080` (HTTP traffic), `127.0.0.1:8443` (HTTPS traffic) |
| PHP-FPM | 8.4.28 (Remi) | unix socket |
| MariaDB | 12.3.4 | `127.0.0.1:3306` + socket |

- Firewall allows only ssh, http and https. fail2ban guards sshd. dnf-automatic is on. initscripts and network-scripts stay excluded.
- MariaDB repo: **`dlm.mariadb.com` is primary** and `rpm.mariadb.org` is the fallback. The rpm.mariadb.org redirector
  sends each request to a random mirror, and `distrohub.kyiv.ua` is unreachable from this host. That made
  `dnf install` fail at random.
- HAProxy health checks treat any answer below 500 as UP, so a missing file can't take the site offline. They are not written to the access log.

## Migration status (2026-12-02, after Tier 2 rehearsal)

`20-migrate.yml` and `30-verify.yml` pass on `wj2k-new`: **FAIL=0 WARN=0**. Report: `migration_data/baseline/report.md`.
- DB (27 metrics), all 1,152 pages (latest revision + main-slot content sha1), 811 files (sha1) are identical to legacy.
- All 347 URLs compared, including the 282 `.htaccess` redirects, give the same status and redirects. MediaWiki 1.47.0 is confirmed.
- Outbound mail: the wiki's `$wgSMTP` logs in to anakonda.serveriai.lt:587 (STARTTLS + AUTH) from the new host.
- `new.hamradio.lt` already serves the migrated wiki publicly, with noindex.

Notes from the run:
- No `composer update`: the release tarball's `vendor/` covers all bundled extensions. DataTransfer's only dependency is optional
  spreadsheet import, which conflicts with core (`psr/http-message` ^1 vs 2) and was not installed on legacy either.
- MW 1.45+ dropped `revision.rev_sha1`, so page fingerprints use `slots`/`content` (`roles/verify/files/pages.sql`, the same SQL on both hosts).
- Between the code sync and `update.php` the wiki returns HTTP 500 for about 2 minutes. `new.hamradio.lt` is public, so a re-import
  (`-e mw_reimport=true`) briefly breaks it. At cutover that is harmless, because DNS for hamradio.lt moves only after verify passes.

## Host names

| Name | DNS | Served by | Certificate |
|---|---|---|---|
| `new.hamradio.lt` | → 80.208.226.148 (now) | new host, permanently | own Let's Encrypt cert, issued 2026-12-02, auto-renewed |
| `hamradio.lt`, `www.hamradio.lt` | → legacy until cutover | new host after cutover | legacy LE cert in HAProxy until cutover, then `-e certbot_issue=true` |

- All names are in `site_hosts` (`group_vars/all.yml`) and feed the Apache `ServerAlias`es, the HAProxy host map and the verify step.
- MediaWiki builds links for the name the visitor used (`mw_server_hosts`: hamradio.lt and new.hamradio.lt).
  `$wgCanonicalServer` stays `https://hamradio.lt`, so emails and CLI jobs use the main name.
- `new.hamradio.lt` sends `X-Robots-Tag: noindex, nofollow` (`haproxy_noindex_hosts`), so search engines index the site only once.
  Crawlers found the name within minutes of the certificate being issued.
- The 282 `.htaccess` redirects carry absolute `https://hamradio.lt/wiki/...` targets from legacy, so on `new.hamradio.lt` they
  lead to `hamradio.lt`. That is harmless after cutover; before it, they land on legacy.

## Open items / TODO

- New host name and IP (inventory). If the host is behind NAT, set `verify_target_ip`.
- Decide whether plain HTTP should redirect to HTTPS (legacy serves both; kept as-is).
- ~2,400 accounts but 0 active users. Probably spam signups; worth a cleanup after the move.
