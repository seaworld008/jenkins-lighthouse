#!/usr/bin/env python3
"""Tests for nginx-vuln-upgrade TLS scripts (tls_scan.py and tls_harden.py).

Run from the repository root:  python -m unittest discover -s tests -v
"""
import contextlib
import hashlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = REPO / "skills" / "nginx-vuln-upgrade" / "scripts"


def load_mod(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


TLS_SCAN = load_mod("tls_scan", SCRIPTS_DIR / "tls_scan.py")
TLS_HARDEN = load_mod("tls_harden", SCRIPTS_DIR / "tls_harden.py")


class TlsScanTests(unittest.TestCase):
    def test_classify_rejected_alert_and_none(self):
        blob_alert = "40C7:error:0A00042E:SSL routines:ssl3_read_bytes:tlsv1 alert protocol version:SSL alert number 70\nNew, (NONE), Cipher is (NONE)\n"
        self.assertEqual(TLS_SCAN.classify_probe_output(blob_alert, "TLS1.0"), "rejected")
        blob_none = "CONNECTED(00000003)\n---\nNew, (NONE), Cipher is (NONE)\n"
        self.assertEqual(TLS_SCAN.classify_probe_output(blob_none, "WEAK_CBC"), "rejected")

    def test_classify_legacy_sig_acceptance_under_openssl_35(self):
        blob = (
            "4067:error:03000098:digital envelope routines:do_sigver_init:invalid digest:crypto/evp/m_sigver.c:265:\n"
            "4067:error:0A080006:SSL routines:tls_process_key_exchange:EVP lib:ssl/statem/statem_clnt.c:2548:\n"
        )
        self.assertEqual(TLS_SCAN.classify_probe_output(blob, "TLS1.0"), "accepted(legacy-sig)")
        self.assertEqual(TLS_SCAN.classify_probe_output(blob, "TLS1.1"), "accepted(legacy-sig)")

    def test_classify_client_blocked(self):
        blob = "40E7:error:0A0000BF:SSL routines:tls_setup_handshake:no protocols available:../ssl/statem/statem_lib.c:155:\n"
        self.assertEqual(TLS_SCAN.classify_probe_output(blob, "TLS1.0"), "client-blocked")

    def test_classify_tls12_tls13_and_cbc_ok(self):
        t13 = "CONNECTED(00000003)\n---\nNew, TLSv1.3, Cipher is TLS_AES_256_GCM_SHA384\n"
        self.assertEqual(TLS_SCAN.classify_probe_output(t13, "TLS1.3"), "ok")
        cbc = "New, TLSv1.2, Cipher is ECDHE-RSA-AES256-SHA\n    Cipher    : ECDHE-RSA-AES256-SHA\n"
        self.assertEqual(TLS_SCAN.classify_probe_output(cbc, "WEAK_CBC"), "accepted(ECDHE-RSA-AES256-SHA)")

    def test_build_openssl_cmd_with_seclevel0(self):
        cmd = TLS_SCAN.build_openssl_cmd("openssl", "192.0.2.10", "443", "app.example.com", "-tls1", "DEFAULT:@SECLEVEL=0")
        self.assertIn("-tls1", cmd)
        self.assertIn("192.0.2.10:443", cmd)
        self.assertIn("app.example.com", cmd)
        self.assertIn("DEFAULT:@SECLEVEL=0", cmd)


class TlsHardenTests(unittest.TestCase):
    def _make_sample_tree(self, root: Path, with_existing_cache: bool = True):
        main_conf = root / "nginx.conf"
        main_conf.write_text(
            "worker_processes auto;\n"
            "http {\n"
            "    include mime.types;\n"
            "    default_type application/octet-stream;\n"
            "    ssl_early_data on;\n"
            "}\n",
            encoding="utf-8",
        )
        vdir = root / "conf.d"
        vdir.mkdir()
        (vdir / "legacy.example.conf").write_text(
            "server {\n"
            "    listen 443 ssl;\n"
            "    server_name legacy.example.com;\n"
            "    ssl_protocols TLSv1 TLSv1.1 TLSv1.2; # inline comment\n"
            "    ssl_ciphers HIGH:!aNULL:!MD5;\n"
            "    ssl_prefer_server_ciphers on;\n"
            "}\n",
            encoding="utf-8",
        )
        cache_line = "    ssl_session_cache shared:SSL:50m;\n" if with_existing_cache else ""
        (vdir / "dualport.example.conf").write_text(
            "server {\n"
            "    listen 3001 ssl;\n"
            "    server_name dual.example.com;\n"
            "    ssl_protocols TLSv1.2 TLSv1.3;\n"
            f"    ssl_ciphers {TLS_HARDEN.STD_CIPHERS.split(' ', 1)[1]}\n"
            "    ssl_prefer_server_ciphers on;\n"
            f"{cache_line}"
            "}\n"
            "server {\n"
            "    listen 443 ssl;\n"
            "    server_name dual.example.com;\n"
            "    ssl_protocols TLSv1.2;\n"
            "    ssl_ciphers HIGH:!aNULL:!MD5;\n"
            "    ssl_prefer_server_ciphers on;\n"
            "    return 404;\n"
            "}\n",
            encoding="utf-8",
        )
        (vdir / "skip.example.conf").write_text(
            "server {\n"
            "    listen 443 ssl;\n"
            "    server_name skip.example.com;\n"
            "    ssl_protocols TLSv1 TLSv1.1 TLSv1.2 TLSv1.3;\n"
            "    ssl_conf_command MinProtocol TLSv1;\n"
            "    ssl_ciphers 'ECDHE-RSA-AES256-SHA:@SECLEVEL=0';\n"
            "}\n",
            encoding="utf-8",
        )
        return main_conf, vdir

    def test_audit_detects_all_issue_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_conf, vdir = self._make_sample_tree(Path(tmp), with_existing_cache=True)
            res = TLS_HARDEN.audit_paths([str(main_conf), str(vdir)])
            self.assertEqual(res["files_scanned"], 4)
            self.assertTrue(any(x["kind"] == "legacy_tls" for x in res["legacy_protocols"]))
            self.assertTrue(any(x["kind"] == "tls12_only_or_partial" for x in res["legacy_protocols"]))
            self.assertGreaterEqual(len(res["weak_ciphers"]), 3)
            self.assertEqual(len(res["early_data_hits"]), 1)
            self.assertEqual(len(res["intentional_exceptions"]), 2)
            self.assertEqual(len(res["session_cache_zones"]), 1)
            self.assertEqual(res["missing_server_tokens"], [main_conf.as_posix()])

    def test_harden_dry_run_leaves_disk_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_conf, vdir = self._make_sample_tree(Path(tmp), with_existing_cache=False)
            before = (vdir / "legacy.example.conf").read_text(encoding="utf-8")
            res = TLS_HARDEN.harden_configs(
                vdir=vdir,
                main_conf=main_conf,
                skip=["skip.example.conf"],
                add_server_tokens=True,
                add_session_cache=True,
                dry_run=True,
            )
            self.assertTrue(res["dry_run"])
            self.assertGreater(res["modified_count"], 0)
            self.assertIn("ssl_protocols TLSv1.2 TLSv1.3;", res["diff"])
            self.assertEqual((vdir / "legacy.example.conf").read_text(encoding="utf-8"), before)

    def test_harden_avoids_session_cache_conflict_and_preserves_skip(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            main_conf, vdir = self._make_sample_tree(root, with_existing_cache=True)
            bk = root / "backup"
            skip_before = hashlib.sha256((vdir / "skip.example.conf").read_bytes()).hexdigest()

            res = TLS_HARDEN.harden_configs(
                vdir=vdir,
                main_conf=main_conf,
                skip=["skip.example.conf"],
                add_server_tokens=True,
                add_session_cache=True,
                backup_dir=bk,
                dry_run=False,
            )
            self.assertEqual(res["backup_status"], "created")
            self.assertTrue(res["existing_session_cache_detected"])
            main_after = main_conf.read_text(encoding="utf-8")
            self.assertIn("server_tokens off;", main_after)
            self.assertNotIn("shared:SSL:10m", main_after)

            # Both blocks in dualport.example.conf hardened cleanly
            dual_after = (vdir / "dualport.example.conf").read_text(encoding="utf-8")
            self.assertEqual(dual_after.count("ssl_prefer_server_ciphers off;"), 2)
            self.assertNotIn("HIGH:!aNULL:!MD5", dual_after)

            # Inline comment stripped cleanly on legacy.example.conf
            leg_after = (vdir / "legacy.example.conf").read_text(encoding="utf-8")
            self.assertIn("ssl_protocols TLSv1.2 TLSv1.3;\n", leg_after)
            self.assertNotIn("# inline comment", leg_after)

            # Skip file unchanged by SHA-256
            self.assertEqual(
                res["skipped_sha"]["skip.example.conf"]["after"],
                skip_before,
            )
            self.assertTrue((bk / "vhosts" / "legacy.example.conf").is_file())

    def test_harden_adds_session_cache_when_none_exists(self):
        with tempfile.TemporaryDirectory() as tmp:
            main_conf, vdir = self._make_sample_tree(Path(tmp), with_existing_cache=False)
            TLS_HARDEN.harden_configs(
                vdir=vdir,
                main_conf=main_conf,
                add_server_tokens=True,
                add_session_cache=True,
            )
            main_after = main_conf.read_text(encoding="utf-8")
            self.assertIn("server_tokens off;", main_after)
            self.assertIn("ssl_session_cache shared:SSL:10m;", main_after)


if __name__ == "__main__":
    unittest.main()
