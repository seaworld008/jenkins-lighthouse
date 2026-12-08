#!/usr/bin/env python3
"""tls_harden.py — NGINX/OpenResty TLS 配置只读审计与结构化加固工具。

核心特性（纯 Python 标准库，无第三方依赖，不接触任何凭据）：
1. audit 子命令：
   - 扫描 ssl_protocols（发现 TLSv1 / TLSv1.1 / SSLv3 或仅 TLSv1.2）；
   - 扫描弱 ssl_ciphers（如 :AES:、HIGH:!aNULL:!MD5、!3DES、@SECLEVEL=0 等）及无显式套件的 SSL server 块；
   - 识别 ssl_early_data（用于 CVE-2026-132779 等漏洞暴露面判定）；
   - 识别刻意保留的兼容例外（ssl_conf_command、@SECLEVEL=、UnsafeLegacyRenegotiation）；
   - 汇总全部 ssl_session_cache shared:... 声明，防止全局追加 10m 与 vhost 20m/50m/100m 冲突；
   - 检查 http{} 是否缺失 server_tokens off;。
2. harden 子命令：
   - 基于括号深度逐 server{} 块安全重写（支持单文件多 SSL server{} 块，如 3001/443 双端口，且安全去除行尾注释）；
   - 自动避让已存在 ssl_session_cache shared:... 的环境，避免 nginx -t 报共享内存区大小冲突；
   - --skip 指定的文件原样保留，并校验修改前后 SHA-256 完全一致；
   - 支持 --dry-run 预览 unified diff 与 --backup-dir 一次性备份（若已存在备份目录则不覆盖）。
"""

import argparse
import difflib
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

STD_PROTO = "ssl_protocols TLSv1.2 TLSv1.3;"
STD_CIPHERS = (
    "ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:"
    "ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:"
    "ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305;"
)
STD_PREFER = "ssl_prefer_server_ciphers off;"

WEAK_CIPHER_TOKENS = (
    ":aes:",
    "high:",
    "!3des",
    "seclevel=0",
    "eecdh+aesgcm",
    "aes256-sha",
    "aes128-sha",
)


def strip_comment(line: str) -> str:
    """Return Nginx config portion before unquoted '#' comment."""
    in_sq = False
    in_dq = False
    for i, ch in enumerate(line):
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            return line[:i]
    return line


def find_matching_brace(lines: List[str], start_idx: int) -> int:
    """Locate closing '}' index for a block opening on start_idx."""
    depth = 0
    started = False
    for idx in range(start_idx, len(lines)):
        code = strip_comment(lines[idx])
        for ch in code:
            if ch == "{":
                depth += 1
                started = True
            elif ch == "}":
                depth -= 1
                if started and depth == 0:
                    return idx
    return len(lines) - 1


def _collect_conf_files(paths: List[str]) -> List[Path]:
    files: List[Path] = []
    seen = set()
    for raw in paths:
        p = Path(raw)
        if p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                files.append(p)
        elif p.is_dir():
            for child in sorted(p.glob("*.conf")):
                rp = child.resolve()
                if rp not in seen:
                    seen.add(rp)
                    files.append(child)
    return files


def audit_paths(paths: List[str]) -> Dict[str, object]:
    """Audit Nginx main/vhost config files for TLS, cipher, CVE exposure, and cache issues."""
    files = _collect_conf_files(paths)
    legacy_protocols: List[Dict[str, str]] = []
    weak_ciphers: List[Dict[str, str]] = []
    missing_ssl_protocols: List[Dict[str, str]] = []
    missing_ssl_ciphers: List[Dict[str, str]] = []
    early_data_hits: List[Dict[str, str]] = []
    intentional_exceptions: List[Dict[str, str]] = []
    session_cache_zones: List[Dict[str, str]] = []
    missing_server_tokens: List[str] = []

    global_has_proto = False
    global_has_cipher = False
    ssl_server_blocks_without_proto: List[Dict[str, str]] = []
    ssl_server_blocks_without_cipher: List[Dict[str, str]] = []

    for fp in files:
        text = fp.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        fp_str = fp.as_posix()

        # Pass 1: line-level findings & http{} checks
        depth = 0
        in_http = False
        http_depth = 0
        http_has_tokens = False

        for lno, raw in enumerate(lines, 1):
            code = strip_comment(raw)
            s = code.strip()

            if re.match(r"^http\s*\{", s):
                in_http = True
                http_depth = depth
                http_has_tokens = False

            if in_http and depth == http_depth + 1:
                if s.startswith("server_tokens ") and "off" in s:
                    http_has_tokens = True
                if s.startswith("ssl_protocols "):
                    global_has_proto = True
                if s.startswith("ssl_ciphers "):
                    global_has_cipher = True

            if s.startswith("ssl_protocols "):
                toks = s.rstrip(";").split()[1:]
                if any(t in ("SSLv2", "SSLv3", "TLSv1", "TLSv1.1") for t in toks):
                    legacy_protocols.append({"file": fp_str, "line": str(lno), "kind": "legacy_tls", "value": s})
                elif "TLSv1.3" not in toks or "TLSv1.2" not in toks:
                    legacy_protocols.append({"file": fp_str, "line": str(lno), "kind": "tls12_only_or_partial", "value": s})

            if s.startswith("ssl_ciphers "):
                low_c = s.lower()
                if any(tok in low_c for tok in WEAK_CIPHER_TOKENS) and (
                    "chacha20" not in low_c or "aes128-sha" in low_c or "aes256-sha" in low_c or "seclevel=0" in low_c
                ):
                    weak_ciphers.append({"file": fp_str, "line": str(lno), "value": s})

            if re.match(r"^ssl_early_data\s+on\b", s):
                early_data_hits.append({"file": fp_str, "line": str(lno), "value": s})

            if any(k in s for k in ("ssl_conf_command", "@SECLEVEL", "UnsafeLegacyRenegotiation")):
                intentional_exceptions.append({"file": fp_str, "line": str(lno), "value": s})

            m_sc = re.match(r"^ssl_session_cache\s+([^;]+);", s)
            if m_sc and "shared:" in m_sc.group(1):
                session_cache_zones.append({"file": fp_str, "line": str(lno), "value": m_sc.group(1).strip()})

            depth += code.count("{") - code.count("}")
            if in_http and depth <= http_depth and code.count("}") > 0:
                if not http_has_tokens:
                    missing_server_tokens.append(fp_str)
                in_http = False

        # Pass 2: server{} block-level TLS directive inheritance check
        lines_ke = text.splitlines(keepends=True)
        idx = 0
        while idx < len(lines_ke):
            if re.match(r"^\s*server\s*\{", strip_comment(lines_ke[idx])):
                end = find_matching_brace(lines_ke, idx)
                seg_text = "".join(lines_ke[idx : end + 1])
                is_ssl = bool(
                    re.search(r"(?m)^\s*listen\s+[^;]*\bssl\b", seg_text)
                    or re.search(r"(?m)^\s*ssl_protocols\b", seg_text)
                    or re.search(r"(?m)^\s*ssl_ciphers\b", seg_text)
                )
                if is_ssl:
                    m_sn = re.search(r"(?m)^\s*server_name\s+([^;]+);", seg_text)
                    sn = m_sn.group(1).strip() if m_sn else "_"
                    if not re.search(r"(?m)^\s*ssl_protocols\b", seg_text):
                        ssl_server_blocks_without_proto.append({"file": fp_str, "line": str(idx + 1), "server_name": sn})
                    if not re.search(r"(?m)^\s*ssl_ciphers\b", seg_text):
                        ssl_server_blocks_without_cipher.append({"file": fp_str, "line": str(idx + 1), "server_name": sn})
                idx = end + 1
            else:
                idx += 1

    if not global_has_proto:
        missing_ssl_protocols = ssl_server_blocks_without_proto
    if not global_has_cipher:
        missing_ssl_ciphers = ssl_server_blocks_without_cipher

    return {
        "files_scanned": len(files),
        "legacy_protocols": legacy_protocols,
        "weak_ciphers": weak_ciphers,
        "missing_ssl_protocols": missing_ssl_protocols,
        "missing_ssl_ciphers": missing_ssl_ciphers,
        "early_data_hits": early_data_hits,
        "intentional_exceptions": intentional_exceptions,
        "session_cache_zones": session_cache_zones,
        "missing_server_tokens": missing_server_tokens,
    }


def edit_main_conf(
    content: str,
    add_server_tokens: bool = False,
    add_session_cache: bool = False,
    add_global_tls: bool = False,
    existing_session_cache: bool = False,
) -> Tuple[str, List[str]]:
    """Insert global http{} security directives cleanly if absent."""
    lines = content.splitlines(keepends=True)
    http_start: Optional[int] = None
    for i, ln in enumerate(lines):
        if re.match(r"^\s*http\s*\{", strip_comment(ln)):
            http_start = i
            break
    if http_start is None:
        return content, []

    http_end = find_matching_brace(lines, http_start)
    http_slice = "".join(lines[http_start : http_end + 1])

    notes: List[str] = []
    ins: List[str] = []

    if add_server_tokens and not re.search(r"(?m)^\s*server_tokens\s+", http_slice):
        ins.append("    server_tokens off;\n")
    if add_session_cache:
        if existing_session_cache or re.search(r"(?m)^\s*ssl_session_cache\s+shared:", http_slice):
            notes.append("skipped ssl_session_cache (existing shared zone detected)")
        else:
            ins.append("    ssl_session_cache shared:SSL:10m;\n")
    if add_global_tls:
        if not re.search(r"(?m)^\s*ssl_protocols\s+", http_slice):
            ins.append(f"    {STD_PROTO}\n")
        if not re.search(r"(?m)^\s*ssl_ciphers\s+", http_slice):
            ins.append(f"    {STD_CIPHERS}\n")
        if not re.search(r"(?m)^\s*ssl_prefer_server_ciphers\s+", http_slice):
            ins.append(f"    {STD_PREFER}\n")

    if not ins:
        return content, notes

    anchor = http_start
    for idx in range(http_start + 1, http_end):
        c = strip_comment(lines[idx]).strip()
        if c.startswith("server_tokens "):
            anchor = idx
            break
    if anchor == http_start:
        for idx in range(http_start + 1, http_end):
            c = strip_comment(lines[idx]).strip()
            if c.startswith("default_type "):
                anchor = idx
                break

    new_lines = lines[: anchor + 1] + ins + lines[anchor + 1 :]
    notes.append(f"inserted {len(ins)} directive(s) at line {anchor + 2}")
    return "".join(new_lines), notes


def edit_vhost_conf(content: str, allow_add_when_missing: bool = True) -> Tuple[str, int]:
    """Normalize TLS directives in every SSL server{} block inside an Nginx vhost file."""
    lines = content.splitlines(keepends=True)
    blocks: List[Tuple[int, int]] = []
    i = 0
    while i < len(lines):
        if re.match(r"^\s*server\s*\{", strip_comment(lines[i])):
            end = find_matching_brace(lines, i)
            blocks.append((i, end))
            i = end + 1
        else:
            i += 1

    if not blocks:
        return content, 0

    changed_blocks = 0
    for start, end in reversed(blocks):
        seg = lines[start : end + 1]
        seg_text = "".join(seg)
        is_ssl = bool(
            re.search(r"(?m)^\s*listen\s+[^;]*\bssl\b", seg_text)
            or re.search(r"(?m)^\s*ssl_protocols\b", seg_text)
            or re.search(r"(?m)^\s*ssl_ciphers\b", seg_text)
        )
        if not is_ssl:
            continue

        new_seg: List[str] = []
        has_proto = False
        has_cipher = False
        has_prefer = False
        block_changed = False
        depth = 0

        for rel_i, raw in enumerate(seg):
            code = strip_comment(raw)
            if rel_i == 0:
                depth = code.count("{") - code.count("}")
                new_seg.append(raw)
                continue

            stripped = code.strip()
            indent_m = re.match(r"^([ \t]*)", raw)
            indent = indent_m.group(1) if indent_m else "    "
            eol = "\r\n" if raw.endswith("\r\n") else ("\n" if raw.endswith("\n") else "")

            if depth == 1 and re.match(r"^ssl_protocols\b[^;]*;", stripped):
                has_proto = True
                repl = f"{indent}{STD_PROTO}{eol}"
                if raw != repl:
                    block_changed = True
                new_seg.append(repl)
            elif depth == 1 and re.match(r"^ssl_ciphers\b[^;]*;", stripped):
                has_cipher = True
                repl = f"{indent}{STD_CIPHERS}{eol}"
                if raw != repl:
                    block_changed = True
                new_seg.append(repl)
            elif depth == 1 and re.match(r"^ssl_prefer_server_ciphers\b[^;]*;", stripped):
                has_prefer = True
                repl = f"{indent}{STD_PREFER}{eol}"
                if raw != repl:
                    block_changed = True
                new_seg.append(repl)
            else:
                new_seg.append(raw)

            depth += code.count("{") - code.count("}")

        if allow_add_when_missing and not (has_proto and has_cipher and has_prefer):
            best_anchor: Optional[int] = None
            best_indent = "    "
            for prefix in (
                "ssl_prefer_server_ciphers",
                "ssl_ciphers",
                "ssl_protocols",
                "ssl_certificate_key",
                "ssl_certificate",
                "server_name",
                "listen ",
            ):
                for idx in range(1, len(new_seg)):
                    if strip_comment(new_seg[idx]).strip().startswith(prefix):
                        best_anchor = idx
                        m_in = re.match(r"^([ \t]*)", new_seg[idx])
                        if m_in:
                            best_indent = m_in.group(1)
                if best_anchor is not None:
                    break
            if best_anchor is None:
                best_anchor = 0

            anchor_raw = new_seg[best_anchor]
            eol = "\r\n" if anchor_raw.endswith("\r\n") else "\n"
            ins: List[str] = []
            if not has_proto:
                ins.append(f"{best_indent}{STD_PROTO}{eol}")
            if not has_cipher:
                ins.append(f"{best_indent}{STD_CIPHERS}{eol}")
            if not has_prefer:
                ins.append(f"{best_indent}{STD_PREFER}{eol}")
            if ins:
                new_seg = new_seg[: best_anchor + 1] + ins + new_seg[best_anchor + 1 :]
                block_changed = True

        if block_changed:
            lines = lines[:start] + new_seg + lines[end + 1 :]
            changed_blocks += 1

    return "".join(lines), changed_blocks


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def harden_configs(
    vdir: Path,
    main_conf: Optional[Path] = None,
    skip: Optional[List[str]] = None,
    add_server_tokens: bool = False,
    add_session_cache: bool = False,
    add_global_tls: bool = False,
    backup_dir: Optional[Path] = None,
    dry_run: bool = False,
) -> Dict[str, object]:
    """Harden Nginx main_conf + vhost directory with skip protection and conflict avoidance."""
    skip_set = set(skip or [])
    if not vdir.is_dir():
        raise FileNotFoundError(f"vdir not found: {vdir}")

    vhost_files = sorted(vdir.glob("*.conf"))
    scan_targets = [str(vdir)]
    if main_conf and main_conf.is_file():
        scan_targets.insert(0, str(main_conf))
    pre_audit = audit_paths(scan_targets)
    existing_cache = len(pre_audit["session_cache_zones"]) > 0

    skip_sha_before: Dict[str, str] = {}
    for vf in vhost_files:
        if vf.name in skip_set:
            skip_sha_before[vf.name] = _sha256_file(vf)

    backup_status = "skipped"
    if backup_dir and not dry_run:
        if not backup_dir.exists():
            (backup_dir / "vhosts").mkdir(parents=True, exist_ok=True)
            if main_conf and main_conf.is_file():
                shutil.copy2(main_conf, backup_dir / main_conf.name)
            for vf in vhost_files:
                shutil.copy2(vf, backup_dir / "vhosts" / vf.name)
            backup_status = "created"
        else:
            backup_status = "exists-preserved"

    modified: List[Dict[str, object]] = []
    diffs: List[str] = []
    notes: List[str] = []

    if main_conf and main_conf.is_file() and (add_server_tokens or add_session_cache or add_global_tls):
        old_main = main_conf.read_text(encoding="utf-8", errors="replace")
        new_main, main_notes = edit_main_conf(
            old_main,
            add_server_tokens=add_server_tokens,
            add_session_cache=add_session_cache,
            add_global_tls=add_global_tls,
            existing_session_cache=existing_cache,
        )
        notes.extend(main_notes)
        if new_main != old_main:
            diffs.append(
                "".join(
                    difflib.unified_diff(
                        old_main.splitlines(keepends=True),
                        new_main.splitlines(keepends=True),
                        fromfile=f"a/{main_conf.name}",
                        tofile=f"b/{main_conf.name}",
                        n=1,
                    )
                )
            )
            if not dry_run:
                main_conf.write_text(new_main, encoding="utf-8")
            modified.append({"file": main_conf.as_posix(), "kind": "main", "notes": main_notes})

    for vf in vhost_files:
        if vf.name in skip_set:
            continue
        old_v = vf.read_text(encoding="utf-8", errors="replace")
        new_v, blk_cnt = edit_vhost_conf(old_v, allow_add_when_missing=True)
        if new_v != old_v:
            diffs.append(
                "".join(
                    difflib.unified_diff(
                        old_v.splitlines(keepends=True),
                        new_v.splitlines(keepends=True),
                        fromfile=f"a/{vf.name}",
                        tofile=f"b/{vf.name}",
                        n=1,
                    )
                )
            )
            if not dry_run:
                vf.write_text(new_v, encoding="utf-8")
            modified.append({"file": vf.as_posix(), "kind": "vhost", "blocks": blk_cnt})

    skip_verification: Dict[str, Dict[str, object]] = {}
    for name, sha_before in skip_sha_before.items():
        sha_after = _sha256_file(vdir / name)
        if sha_before != sha_after:
            raise RuntimeError(f"Skipped file {name} SHA-256 mismatch!")
        skip_verification[name] = {"before": sha_before, "after": sha_after, "unchanged": True}

    return {
        "dry_run": dry_run,
        "backup_status": backup_status,
        "existing_session_cache_detected": existing_cache,
        "notes": notes,
        "modified_count": len(modified),
        "modified": modified,
        "skipped_sha": skip_verification,
        "diff": "".join(diffs),
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NGINX/OpenResty TLS auditor and hardener")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_aud = sub.add_parser("audit", help="Read-only audit of NGINX configs")
    p_aud.add_argument("paths", nargs="+", help="Config files or vhost directories")
    p_aud.add_argument("--json", action="store_true", help="Emit JSON output")

    p_h = sub.add_parser("harden", help="Harden SSL server{} blocks and main conf")
    p_h.add_argument("--vdir", required=True, help="Vhost directory containing *.conf")
    p_h.add_argument("--main-conf", default=None, help="Optional main nginx.conf path")
    p_h.add_argument("--skip", action="append", default=[], help="Basename(s) in vdir to leave untouched")
    p_h.add_argument("--add-server-tokens", action="store_true", help="Add server_tokens off; to http{}")
    p_h.add_argument("--add-session-cache", action="store_true", help="Add shared:SSL:10m if none exists anywhere")
    p_h.add_argument("--add-global-tls", action="store_true", help="Add global ssl_protocols/ciphers to http{}")
    p_h.add_argument("--backup-dir", default=None, help="One-time backup destination directory")
    p_h.add_argument("--dry-run", action="store_true", help="Preview diffs without writing files")
    p_h.add_argument("--json", action="store_true", help="Emit JSON output")

    ns = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if ns.cmd == "audit":
        res = audit_paths(ns.paths)
        if ns.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"files_scanned={res['files_scanned']}")
            for key in (
                "legacy_protocols",
                "weak_ciphers",
                "missing_ssl_protocols",
                "missing_ssl_ciphers",
                "early_data_hits",
                "intentional_exceptions",
                "session_cache_zones",
                "missing_server_tokens",
            ):
                val = res[key]
                print(f"  {key}: {len(val)}")
        return 0

    res = harden_configs(
        vdir=Path(ns.vdir),
        main_conf=Path(ns.main_conf) if ns.main_conf else None,
        skip=ns.skip,
        add_server_tokens=ns.add_server_tokens,
        add_session_cache=ns.add_session_cache,
        add_global_tls=ns.add_global_tls,
        backup_dir=Path(ns.backup_dir) if ns.backup_dir else None,
        dry_run=ns.dry_run,
    )
    if ns.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(f"dry_run={res['dry_run']} backup={res['backup_status']} modified={res['modified_count']}")
        if res["notes"]:
            print("notes:", "; ".join(res["notes"]))
        if res["diff"]:
            print(res["diff"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
