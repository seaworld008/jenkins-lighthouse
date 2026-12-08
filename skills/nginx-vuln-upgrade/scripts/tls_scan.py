#!/usr/bin/env python3
"""tls_scan.py — TLS 逐版本握手与弱 CBC 扫描（openssl s_client 子进程）。

用法:
    tls_scan.py <host> <port> [sni] [openssl_path] [--json] [--no-cbc]
    - openssl_path 缺省用 PATH 里的 openssl；验证 TLS 1.3 必须用 >= 1.1.1 版本
      （EL7 自带 1.0.2 验不了 1.3，且其 `Protocol :` 打印的是请求版本，不能当证据）。
    - 为避免 OpenSSL 3.x 客户端默认加密策略在本地直接拒绝 TLS 1.0 / 1.1（masked false negative），
      探测 TLS1.0 / TLS1.1 / WEAK_CBC 时传入 OPENSSL_CONF=/dev/null 与 DEFAULT:@SECLEVEL=0。

判定口径:
- TLS1.0 / TLS1.1:
  - `New, (NONE)` / `Cipher is (NONE)` / `alert protocol version` / `alert handshake failure` -> rejected
  - OpenSSL 3.5 在收到服务端 TLS 1.0/1.1 ServerHello+ServerKeyExchange 后于密钥交换验签阶段报
    `tls_process_key_exchange` / `do_sigver_init` `invalid digest` -> accepted(legacy-sig)（服务端实际放行！）
  - 本地无任何 SSL alert 即报 `no protocols available` -> client-blocked（客户端策略拦截，结论无效）
- TLS1.2 / TLS1.3: 有实际协商 cipher -> ok；`New, (NONE)` -> rejected
- WEAK_CBC: 以 TLS 1.2 仅提供 RSA/ECDHE-CBC 套件探测，有实际协商 cipher -> accepted(<cipher>)；否则 -> rejected
"""

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Dict, List, Optional, Tuple

PROTO_CHECKS: List[Tuple[str, str, Optional[str], bool]] = [
    ("TLS1.0", "-tls1", "DEFAULT:@SECLEVEL=0", True),
    ("TLS1.1", "-tls1_1", "DEFAULT:@SECLEVEL=0", True),
    ("TLS1.2", "-tls1_2", None, False),
    ("TLS1.3", "-tls1_3", None, False),
]

WEAK_CBC_CHECK: Tuple[str, str, str, bool] = (
    "WEAK_CBC",
    "-tls1_2",
    "AES256-SHA:AES128-SHA:ECDHE-RSA-AES128-SHA:ECDHE-RSA-AES256-SHA:ECDHE-RSA-AES128-SHA256:@SECLEVEL=0",
    True,
)


def build_openssl_cmd(
    openssl: str,
    host: str,
    port: str,
    sni: Optional[str],
    flag: str,
    cipher: Optional[str] = None,
) -> List[str]:
    """Build deterministic openssl s_client argument list."""
    cmd = [openssl, "s_client", flag, "-connect", f"{host}:{port}"]
    if sni and sni != "-":
        cmd += ["-servername", sni]
    if cipher:
        cmd += ["-cipher", cipher]
    return cmd


def _extract_cipher(blob: str) -> str:
    for line in blob.splitlines():
        s = line.strip()
        m_new = re.search(r"^New,\s*[^,]+,\s*Cipher is\s+(\S+)", s)
        if m_new:
            return m_new.group(1)
        m_c = re.match(r"^Cipher\s*(?:is|:)\s*(\S+)", s)
        if m_c and m_c.group(1) != "0000":
            return m_c.group(1)
        m_cs = re.match(r"^Ciphersuite:\s*(\S+)", s)
        if m_cs:
            return m_cs.group(1)
    return ""


def classify_probe_output(blob: str, check_name: str) -> str:
    """Classify openssl s_client output cleanly without EL7/OpenSSL 3.x false positives."""
    low = blob.lower()

    # OpenSSL 3.5 verifies RSA-MD5/SHA1 signatures in ServerKeyExchange after receiving TLS 1.0/1.1 ServerHello
    if check_name in ("TLS1.0", "TLS1.1") and "invalid digest" in low and (
        "tls_process_key_exchange" in low or "do_sigver_init" in low
    ):
        return "accepted(legacy-sig)"

    # Explicit handshake rejection markers
    if "new, (none)" in low or "cipher is (none)" in low or "cipher    : 0000" in low:
        return "rejected"
    if any(
        tok in low
        for tok in (
            "alert protocol version",
            "alert handshake failure",
            "unsupported protocol",
            "wrong version number",
            "no ciphers available",
        )
    ):
        return "rejected"

    # Client-side crypto-policy blocked TLS 1.0/1.1 before receiving any server response
    if "no protocols available" in low and "ssl alert" not in low:
        return "client-blocked"

    cipher = _extract_cipher(blob)
    if cipher and "(none)" not in cipher.lower():
        if check_name == "WEAK_CBC":
            return f"accepted({cipher})"
        return "ok"

    for line in blob.splitlines():
        s = line.strip()
        if s.startswith("Protocol_version") or (s.startswith("New, ") and "(none)" not in s.lower()):
            return "accepted" if check_name == "WEAK_CBC" else "ok"

    return "no"


def run_probe(
    openssl: str,
    host: str,
    port: str,
    sni: Optional[str],
    check_name: str,
    flag: str,
    cipher: Optional[str],
    bypass_policy: bool,
    timeout: int = 10,
) -> str:
    """Execute one openssl s_client probe, handling legacy OpenSSL without @SECLEVEL=0."""
    env = os.environ.copy()
    if bypass_policy:
        env["OPENSSL_CONF"] = "/dev/null"

    cmd = build_openssl_cmd(openssl, host, port, sni, flag, cipher)
    try:
        p = subprocess.run(cmd, input=b"", capture_output=True, timeout=timeout, env=env)
        blob = (p.stdout + p.stderr).decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        return "no(timeout)"

    # Fallback if ancient OpenSSL (< 1.1.0) rejects @SECLEVEL=0 syntax in -cipher
    if cipher and "@SECLEVEL=0" in cipher and (
        "no cipher match" in blob.lower() or "error setting cipher list" in blob.lower()
    ):
        fallback_cipher = cipher.replace(":@SECLEVEL=0", "").replace("@SECLEVEL=0", "") or None
        cmd2 = build_openssl_cmd(openssl, host, port, sni, flag, fallback_cipher)
        try:
            p2 = subprocess.run(cmd2, input=b"", capture_output=True, timeout=timeout, env=env)
            blob = (p2.stdout + p2.stderr).decode("utf-8", "replace")
        except subprocess.TimeoutExpired:
            return "no(timeout)"

    return classify_probe_output(blob, check_name)


def parse_args(argv: List[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="TLS version & weak-CBC handshake scanner")
    parser.add_argument("host", help="Target IP or hostname")
    parser.add_argument("port", help="Target port")
    parser.add_argument("sni", nargs="?", default=None, help="Optional SNI hostname (use '-' to omit)")
    parser.add_argument("openssl_path", nargs="?", default="openssl", help="Path to openssl binary")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    parser.add_argument("--no-cbc", action="store_true", help="Skip WEAK_CBC TLS 1.2 probe")
    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> int:
    ns = parse_args(sys.argv[1:] if argv is None else argv)
    sni = None if ns.sni in (None, "-") else ns.sni
    openssl = ns.openssl_path or "openssl"

    checks = list(PROTO_CHECKS)
    if not ns.no_cbc:
        checks.append(WEAK_CBC_CHECK)

    results: Dict[str, str] = {}
    for label, flag, cipher, bypass_policy in checks:
        results[label] = run_probe(openssl, ns.host, ns.port, sni, label, flag, cipher, bypass_policy)

    try:
        ver = subprocess.run([openssl, "version"], capture_output=True, text=True).stdout.strip()
    except OSError:
        ver = "unknown"

    if ns.json:
        print(
            json.dumps(
                {
                    "target": f"{ns.host}:{ns.port}",
                    "sni": sni,
                    "openssl": ver,
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    print(f"+{'-'*28}+{'-'*32}+{'-'*22}+")
    print(f"| {'target':<26} | {'sni':<30} | {'verdict':<20} |")
    print(f"+{'-'*28}+{'-'*32}+{'-'*22}+")
    print(f"| {f'{ns.host}:{ns.port}':<26} | {(sni or '-'):<30} | {'scan':<20} |")
    print(f"+{'-'*28}+{'-'*32}+{'-'*22}+")
    for label, _, _, _ in checks:
        print(f"| {label:<26} | {'':<30} | {results[label]:<20} |")
    print(f"+{'-'*28}+{'-'*32}+{'-'*22}+")
    parts = [f"{k}={v}" for k, v in results.items()]
    print(f"# oneliner: {ns.host}:{ns.port} sni={sni or '-'}  " + "  ".join(parts) + f"  [{ver}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
