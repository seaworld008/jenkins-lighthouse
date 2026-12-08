<div align="center">

<img src=".claude-plugin/icon.png" width="128" alt="Jenkins Lighthouse">

# Jenkins Lighthouse 🗼

**A lighthouse for legacy Jenkins, nginx, and GitLab CE in the AI era.**
Upgrade old Jenkins **safely to 2.580.x LTS** (builds keep working, rollbackable, per-job acceptance); patch nginx high-severity CVEs **fleet-wide**; and upgrade Dockerized GitLab CE **across required stops to 19.6.x** (PG 14 → 16 → 17 → 18, zero data loss, Compose centralization, and edge TLS hardening).

[![CI](https://github.com/seaworld008/jenkins-lighthouse/actions/workflows/ci.yml/badge.svg)](https://github.com/seaworld008/jenkins-lighthouse/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/seaworld008/jenkins-lighthouse?color=0F4266)](https://github.com/seaworld008/jenkins-lighthouse/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Claude Code](https://img.shields.io/badge/Claude%20Code-skill%20%2B%20plugin-D97757?logo=anthropic&logoColor=white)](https://docs.claude.com/en/docs/claude-code)

[中文](README.md) · [Case studies](case-studies/) · [For AI agents](AGENTS.md)

</div>

---

## What is it

Three agent skills distilled from real production upgrades (November–December 2026 across Alibaba Cloud and Huawei Cloud):

- **jenkins-lts-upgrade** — survey legacy Jenkins (war/Tomcat/rpm/docker on Java 8/11), rehearse on a data copy, cut over to a Docker Compose controller (Java 21/25) with host agents, keep business builds on a supported JDK 8, verify every job with real builds, roll back if needed.
- **nginx-vuln-upgrade** — baseline-gated fleet upgrades & TLS auditing/hardening for nginx CVEs: probe matrix from `nginx -T`, CVE exposure triage (`ssl_early_data` check), trial container comparison, image/rpm/source/OpenResty/Harbor-frontend swaps with auto-rollback, conflict-safe TLS 1.2/1.3 + AEAD cipher enforcement (`tls_harden.py` with `--skip` SHA-256 protection), 5-check OpenSSL 3.x verification (`tls_scan.py`), and post-upgrade legacy cleanup.
- **gitlab-ce-upgrade** — required-stop upgrade path planning (`14.x–18.x → 19.6.2-ce.0`), proxy-assisted `skopeo` prefetch into private registries, three-layer backup, stuck BBM & SQL invariant repairs, Boot-Complete waiting guards against PG auto-upgrade races, detached partition & `web_hook_logs_daily` sharding fixes, PostgreSQL `14 → 16 → 17 → 18` with `ANALYZE VERBOSE`, centralized `docker-compose.yml` without `privileged: true`, and full host Nginx TLS 1.2/1.3 hardening.

Every pitfall listed in the skills and [case-studies/](case-studies/) was hit on real production hosts; each has a concrete countermeasure.

## Quick start

```
/plugin install jenkins-lighthouse --marketplace seaworld008/jenkins-lighthouse
```

Or clone the repo and copy `skills/*` into `~/.claude/skills/`, or run the standalone scripts directly:

```bash
bash skills/jenkins-lts-upgrade/scripts/survey-jenkins.sh
bash skills/gitlab-ce-upgrade/scripts/survey-gitlab.sh
python skills/gitlab-ce-upgrade/scripts/plan_upgrade_path.py --from 17.6.2-ce.0 --to 19.6.2-ce.0
python skills/nginx-vuln-upgrade/scripts/tls_harden.py audit /etc/nginx/nginx.conf /etc/nginx/conf.d
python skills/nginx-vuln-upgrade/scripts/tls_scan.py 192.0.2.10 443
```

## Structure

```
skills/jenkins-lts-upgrade/   Jenkins LTS upgrade skill
skills/nginx-vuln-upgrade/    nginx CVE fleet upgrade skill
skills/gitlab-ce-upgrade/     GitLab CE multi-major upgrade & hardening skill
case-studies/                 10 sanitized real-world reports
tools/check_repo.py           repo self-check (structure, versions, sensitive data)
tests/                        unit tests
```

## License

[MIT](LICENSE)
