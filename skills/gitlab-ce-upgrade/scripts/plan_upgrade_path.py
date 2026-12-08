#!/usr/bin/env python3
"""plan_upgrade_path.py - Compute the GitLab CE required-stop upgrade chain.

Uses only Python 3.6+ standard library. Helps operators plan multi-major
Dockerized GitLab CE upgrades with official stop releases and PostgreSQL / OS
milestones before prefetching images.
"""
import argparse
import json
import re
import sys

DEFAULT_TARGET = "19.6.2-ce.0"

# Official GitLab CE required stops (minor tuple -> recommended patch tag, note)
REQUIRED_STOPS = [
    ((14, 3), "14.3.6-ce.0", "Rails / schema baseline stop"),
    ((14, 9), "14.9.5-ce.0", "Prepare for 14.10 / 15.x"),
    ((14, 10), "14.10.5-ce.0", "Mandatory stop before 15.x"),
    ((15, 4), "15.4.6-ce.0", "Early 15.x BBM stop"),
    ((15, 11), "15.11.13-ce.0", "Mandatory stop before 16.x (verify PG >= 13)"),
    ((16, 3), "16.3.9-ce.0", "Early 16.x BBM stop"),
    ((16, 7), "16.7.10-ce.0", "Mid 16.x BBM stop"),
    ((16, 11), "16.11.10-ce.0", "Mandatory stop before 17.x"),
    ((17, 3), "17.3.7-ce.0", "Early 17.x BBM stop"),
    ((17, 5), "17.5.5-ce.0", "Pre-17.8 migration stop"),
    ((17, 8), "17.8.7-ce.0", "Generates active_record_encryption_* keys in gitlab-secrets.json"),
    ((17, 11), "17.11.7-ce.0", "PostgreSQL 14 -> 16 upgrade + ANALYZE VERBOSE"),
    ((18, 2), "18.2.8-ce.0", "OS transition to Ubuntu 24.04 + OpenSSL 3.x"),
    ((18, 5), "18.5.7-ce.0", "Mid 18.x BBM stop"),
    ((18, 8), "18.8.11-ce.0", "Late 18.x BBM stop"),
    ((18, 11), "18.11.15-ce.0", "PostgreSQL 16 -> 17 upgrade + ANALYZE VERBOSE"),
    ((19, 2), "19.2.11-ce.0", "Early 19.x BBM & sharding stop"),
    ((19, 5), "19.5.9-ce.0", "Mandatory stop before 19.6.x (must drain pending BBMs to 0)"),
]

STOP_PG_TARGETS = {
    (17, 11): 16,
    (18, 11): 17,
}

TAG_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-(?:ce|ee)\.\d+)?$")


def parse_version(raw):
    m = TAG_RE.match(raw.strip())
    if not m:
        raise ValueError("Invalid GitLab version/tag: %r (expected X.Y.Z or X.Y.Z-ce.0)" % raw)
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def normalize_tag(raw):
    major, minor, patch = parse_version(raw)
    stripped = raw.strip().lstrip("v")
    if "-ce." in stripped or "-ee." in stripped:
        return stripped
    return "%d.%d.%d-ce.0" % (major, minor, patch)


def build_plan(source_raw, target_raw=DEFAULT_TARGET):
    src_ver = parse_version(source_raw)
    dst_ver = parse_version(target_raw)
    src_tag = normalize_tag(source_raw)
    dst_tag = normalize_tag(target_raw)

    if src_ver[0] < 14:
        raise ValueError("Source version %s is below supported 14.0.0 floor" % source_raw)
    if src_ver > dst_ver:
        raise ValueError("Downgrade is unsupported: %s > %s" % (source_raw, target_raw))
    if src_ver == dst_ver:
        return {
            "source": src_tag,
            "target": dst_tag,
            "hop_count": 0,
            "hops": [],
        }

    src_minor = src_ver[:2]
    dst_minor = dst_ver[:2]
    hops = []
    idx = 0
    for stop_minor, stop_tag, note in REQUIRED_STOPS:
        if src_minor < stop_minor < dst_minor:
            idx += 1
            hops.append({
                "hop": idx,
                "tag": stop_tag,
                "minor": "%d.%d" % stop_minor,
                "pg_target": STOP_PG_TARGETS.get(stop_minor),
                "note": note,
            })

    idx += 1
    final_pg = 18 if (src_minor < (19, 6) <= dst_minor) else None
    final_note = (
        "Target release; run gitlab-ctl pg-upgrade -V 18 + ANALYZE VERBOSE + optimize Compose"
        if final_pg == 18
        else "Target release"
    )
    hops.append({
        "hop": idx,
        "tag": dst_tag,
        "minor": "%d.%d" % dst_minor,
        "pg_target": final_pg,
        "note": final_note,
    })

    return {
        "source": src_tag,
        "target": dst_tag,
        "hop_count": len(hops),
        "hops": hops,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Compute GitLab CE required-stop upgrade chain.")
    parser.add_argument("--from", dest="source", required=True, help="Current GitLab CE version/tag (e.g. 17.6.2-ce.0)")
    parser.add_argument("--to", dest="target", default=DEFAULT_TARGET, help="Target version/tag (default: %s)" % DEFAULT_TARGET)
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--tags-only", action="store_true", help="Emit space-separated hop tags only")
    args = parser.parse_args(argv)

    try:
        plan = build_plan(args.source, args.target)
    except ValueError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(plan, indent=2, ensure_ascii=False))
        return 0
    if args.tags_only:
        print(" ".join(h["tag"] for h in plan["hops"]))
        return 0

    print("GitLab CE Upgrade Path: %s -> %s (%d hops)" % (plan["source"], plan["target"], plan["hop_count"]))
    if not plan["hops"]:
        print("Already at target version; no upgrade hops required.")
        return 0
    print("%-4s %-16s %-6s %s" % ("Hop", "Tag", "PG", "Milestone / Gate Note"))
    for h in plan["hops"]:
        pg = str(h["pg_target"]) if h["pg_target"] else "-"
        print("%-4d %-16s %-6s %s" % (h["hop"], h["tag"], pg, h["note"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
