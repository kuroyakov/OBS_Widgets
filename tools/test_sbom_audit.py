import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import sbom_audit  # noqa: E402


class TestSbomAudit(unittest.TestCase):
    def test_repo_sbom_and_docs_are_in_sync(self):
        errors = sbom_audit.check_drift(
            sbom_audit.REPO_ROOT,
            sbom_audit.DEFAULT_SBOM_PATH,
            sbom_audit.DEFAULT_DOCS_PATH,
        )
        self.assertEqual(errors, [])

    def test_detects_new_external_domain_and_cdn_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / ".github" / "workflows").mkdir(parents=True)

            # 初期状態: 外部依存なし
            (root / "index.html").write_text("<html><body>hello</body></html>", encoding="utf-8")
            (root / "app.py").write_text("import json\n", encoding="utf-8")
            (root / "docs" / "DEPENDENCIES.md").write_text("`json`\n", encoding="utf-8")

            scan = sbom_audit.scan_repository(root)
            sbom_path = root / "sbom.cdx.json"
            sbom_path.write_text(
                json.dumps(sbom_audit.build_cyclonedx_sbom(scan), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(
                sbom_audit.check_drift(root, sbom_path, root / "docs" / "DEPENDENCIES.md"),
                [],
            )

            # 新しい外部 CDN と外部ドメインを追加したのに SBOM・台帳を更新しない場合
            (root / "index.html").write_text(
                '<script src="https://cdn.jsdelivr.net/npm/foo@1.2.3/dist/foo.js" '
                'integrity="sha384-abc"></script>\n'
                '<script>fetch("https://api.new-service.example.net/v1");</script>\n',
                encoding="utf-8",
            )
            errors = sbom_audit.check_drift(root, sbom_path, root / "docs" / "DEPENDENCIES.md")
            joined = "\n".join(errors)
            self.assertIn("SBOM drift detected", joined)
            self.assertIn("foo@1.2.3", joined)
            self.assertIn("api.new-service.example.net", joined)

    def test_wss_schemes_integrity_order_scoped_pkg_and_ci_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / ".github" / "workflows").mkdir(parents=True)

            # integrity が src より前 + scoped パッケージ + wss:// 専用ドメイン
            (root / "widget.html").write_text(
                '<script crossorigin="anonymous" integrity="sha384-scoped" '
                'src="https://cdn.jsdelivr.net/npm/@scope/pkg@2.0.0/dist/index.js"></script>\n'
                '<script>new WebSocket("wss://ws.stream.example.net/v1");</script>\n',
                encoding="utf-8",
            )
            # 同一行に複数 pip パッケージ + GitHub Action SHA 固定
            old_sha = "a" * 40
            new_sha = "b" * 40
            wf = root / ".github" / "workflows" / "ci.yml"
            wf.write_text(
                f"steps:\n"
                f"  - uses: actions/checkout@{old_sha} # v7.0.1\n"
                f"  - run: pip install -q alpha==1.0.0 beta==2.1.0\n",
                encoding="utf-8",
            )
            (root / "app.py").write_text("import certifi\n", encoding="utf-8")

            docs = root / "docs" / "DEPENDENCIES.md"
            docs.write_text(
                "@scope/pkg 2.0.0\n"
                "cdn.jsdelivr.net\n"
                "ws.stream.example.net\n"
                "certifi\n"
                "alpha==1.0.0\n"
                "beta==2.1.0\n"
                f"actions/checkout {old_sha} v7.0.1\n",
                encoding="utf-8",
            )

            scan = sbom_audit.scan_repository(root)
            self.assertEqual(scan["npm_cdn_libs"][0]["name"], "@scope/pkg")
            self.assertEqual(scan["npm_cdn_libs"][0]["integrity"], "sha384-scoped")
            self.assertEqual(
                [p["name"] for p in scan["ci_pip_packages"]],
                ["alpha", "beta"],
            )

            sbom = sbom_audit.build_cyclonedx_sbom(scan)
            ws_svc = next(s for s in sbom["services"] if s["name"] == "ws.stream.example.net")
            self.assertEqual(ws_svc["endpoints"], ["wss://ws.stream.example.net"])

            sbom_path = root / "sbom.cdx.json"
            sbom_path.write_text(json.dumps(sbom, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            self.assertEqual(sbom_audit.check_drift(root, sbom_path, docs), [])

            # Action の SHA/バージョンだけ更新して docs/DEPENDENCIES.md が古いままの場合に検知すること
            wf.write_text(
                f"steps:\n"
                f"  - uses: actions/checkout@{new_sha} # v7.0.2\n"
                f"  - run: pip install -q alpha==1.0.0 beta==2.1.0\n",
                encoding="utf-8",
            )
            sbom_path.write_text(
                json.dumps(sbom_audit.build_cyclonedx_sbom(sbom_audit.scan_repository(root)), indent=2, ensure_ascii=False)
                + "\n",
                encoding="utf-8",
            )
            errors = sbom_audit.check_drift(root, sbom_path, docs)
            self.assertTrue(any("actions/checkout" in e and new_sha in e for e in errors))

    def test_detects_js_dynamic_jsdelivr_cdn_and_sri(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / ".github" / "workflows").mkdir(parents=True)
            (root / "widget" / "js").mkdir(parents=True)
            (root / "widget" / "test").mkdir(parents=True)

            # JS 内の動的ロード用 jsDelivr 参照（隣接 SRI 付き）
            (root / "widget" / "js" / "loader.js").write_text(
                "const CDN_URL = 'https://cdn.jsdelivr.net/npm/tesseract.js@7.0.0/dist/tesseract.min.js';\n"
                "const CDN_INTEGRITY = 'sha384-testIntegrityHash123==';\n",
                encoding="utf-8",
            )
            # テストファイル内のダミー参照は components に含めないこと
            (root / "widget" / "test" / "loader.test.js").write_text(
                "const DUMMY = 'https://cdn.jsdelivr.net/npm/dummy-test@9.9.9/dist/dummy.js';\n",
                encoding="utf-8",
            )
            docs = root / "docs" / "DEPENDENCIES.md"
            docs.write_text("cdn.jsdelivr.net\n", encoding="utf-8")

            scan = sbom_audit.scan_repository(root)
            libs = scan["npm_cdn_libs"]
            self.assertEqual(len(libs), 1)
            self.assertEqual(libs[0]["name"], "tesseract.js")
            self.assertEqual(libs[0]["version"], "7.0.0")
            self.assertEqual(libs[0]["integrity"], "sha384-testIntegrityHash123==")
            self.assertEqual(libs[0]["files"], ["widget/js/loader.js"])

            sbom = sbom_audit.build_cyclonedx_sbom(scan)
            comp = next((c for c in sbom["components"] if c["bom-ref"] == "pkg:npm/tesseract.js@7.0.0"), None)
            self.assertIsNotNone(comp)
            self.assertEqual(comp["purl"], "pkg:npm/tesseract.js@7.0.0")

            # docs/DEPENDENCIES.md に未記載の場合はドリフト検知されること
            sbom_path = root / "sbom.cdx.json"
            sbom_path.write_text(json.dumps(sbom, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            errors = sbom_audit.check_drift(root, sbom_path, docs)
            self.assertTrue(any("tesseract.js@7.0.0" in e for e in errors))

            # 台帳に追記すれば整合すること
            docs.write_text("cdn.jsdelivr.net\ntesseract.js 7.0.0\n", encoding="utf-8")
            self.assertEqual(sbom_audit.check_drift(root, sbom_path, docs), [])

    def test_detects_embed_python_manifest_and_docs_drift(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "tools").mkdir()
            sha = "52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964"
            (root / "tools" / "embed_python_manifest.json").write_text(
                json.dumps(
                    {
                        "schema_version": 1,
                        "name": "python",
                        "display_name": "Python Embeddable Package (Windows x64)",
                        "version": "3.14.11",
                        "arch": "amd64",
                        "platform": "win64",
                        "filename": "python-3.14.11-embed-amd64.zip",
                        "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
                        "sha256": sha,
                        "target_dir": "python",
                        "license": "PSF-2.0",
                        "purl": "pkg:generic/python@3.14.11?arch=amd64&os=windows",
                        "cpe": "cpe:2.3:a:python:python:3.14.11:*:*:*:*:*:*:*",
                    }
                ),
                encoding="utf-8",
            )
            docs = root / "docs" / "DEPENDENCIES.md"
            docs.write_text("# Dependencies\n", encoding="utf-8")

            scan = sbom_audit.scan_repository(root)
            self.assertEqual(len(scan["embedded_runtimes"]), 1)
            # マニフェストの URL はビルド時取得でありランタイム external_domains に混入しないこと
            self.assertNotIn("www.python.org", scan["external_domains"])

            sbom = sbom_audit.build_cyclonedx_sbom(scan)
            comp = next(
                (c for c in sbom["components"] if c["bom-ref"] == "pkg:generic/python@3.14.11?arch=amd64&os=windows"),
                None,
            )
            self.assertIsNotNone(comp)
            self.assertEqual(comp["cpe"], "cpe:2.3:a:python:python:3.14.11:*:*:*:*:*:*:*")
            self.assertEqual(comp["hashes"], [{"alg": "SHA-256", "content": sha}])
            self.assertEqual(comp["licenses"], [{"license": {"id": "PSF-2.0"}}])

            sbom_path = root / "sbom.cdx.json"
            sbom_path.write_text(json.dumps(sbom, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            errors = sbom_audit.check_drift(root, sbom_path, docs)
            self.assertTrue(any("python-3.14.11-embed-amd64.zip" in e for e in errors))

            docs.write_text(
                f"python-3.14.11-embed-amd64.zip 3.14.11 {sha}\n",
                encoding="utf-8",
            )
            # URL / ライセンス未記載もドリフトとして検知されること
            errors_partial = sbom_audit.check_drift(root, sbom_path, docs)
            self.assertTrue(any("python-3.14.11-embed-amd64.zip" in e for e in errors_partial))

            docs.write_text(
                f"python-3.14.11-embed-amd64.zip 3.14.11 {sha} "
                "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip PSF-2.0\n",
                encoding="utf-8",
            )
            self.assertEqual(sbom_audit.check_drift(root, sbom_path, docs), [])

    def test_embed_python_manifest_fails_closed_on_corruption_and_missing(self):
        base_manifest = {
            "schema_version": 1,
            "name": "python",
            "display_name": "Python Embeddable Package (Windows x64)",
            "version": "3.14.11",
            "arch": "amd64",
            "platform": "win64",
            "filename": "python-3.14.11-embed-amd64.zip",
            "url": "https://www.python.org/ftp/python/3.14.11/python-3.14.11-embed-amd64.zip",
            "sha256": "a" * 64,
            "target_dir": "python",
            "license": "PSF-2.0",
        }
        bad_payloads = [
            ("broken-json", b"{not valid json"),
            ("invalid-utf8", b"\xff\xfe\xfd"),
            ("non-object", b"[]"),
            ("missing-sha256", json.dumps({k: v for k, v in base_manifest.items() if k != "sha256"}).encode("utf-8")),
            ("invalid-sha256", json.dumps(dict(base_manifest, sha256="not-hex")).encode("utf-8")),
            ("non-https-url", json.dumps(dict(base_manifest, url="http://www.python.org/python.zip")).encode("utf-8")),
            ("invalid-optional", json.dumps(dict(base_manifest, license=123)).encode("utf-8")),
        ]
        for label, raw_bytes in bad_payloads:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    (root / "docs").mkdir()
                    (root / "tools").mkdir()
                    (root / "tools" / "embed_python_manifest.json").write_bytes(raw_bytes)
                    docs = root / "docs" / "DEPENDENCIES.md"
                    docs.write_text("# Dependencies\n", encoding="utf-8")
                    sbom_path = root / "sbom.cdx.json"

                    with self.assertRaises(ValueError):
                        sbom_audit.scan_repository(root)

                    errors = sbom_audit.check_drift(root, sbom_path, docs)
                    self.assertTrue(
                        any("embed_python_manifest.json" in e for e in errors),
                        f"expected manifest error for {label}, got {errors}",
                    )

                    # --generate-sbom も fail-closed で終了コード 1 を返し、破損 SBOM を書き込まないこと
                    err_buf = io.StringIO()
                    with (
                        mock.patch.object(sbom_audit, "REPO_ROOT", root),
                        redirect_stderr(err_buf),
                    ):
                        rc = sbom_audit.main(["--generate-sbom", "--sbom-path", str(sbom_path)])
                    self.assertEqual(rc, 1)
                    self.assertFalse(sbom_path.exists())
                    self.assertIn("ERROR:", err_buf.getvalue())

        # tools/build_package.py が存在するのに embed_python_manifest.json が欠落している場合も fail-closed
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs").mkdir()
            (root / "tools").mkdir()
            (root / "tools" / "build_package.py").write_text("# placeholder\n", encoding="utf-8")
            (root / "docs" / "DEPENDENCIES.md").write_text("# Dependencies\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                sbom_audit.scan_repository(root)
            errors = sbom_audit.check_drift(root, root / "sbom.cdx.json", root / "docs" / "DEPENDENCIES.md")
            self.assertTrue(any("embed_python_manifest.json" in e for e in errors))

    def test_cli_main_generate_and_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            sbom_out = Path(tmp) / "sbom.cdx.json"
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc_gen = sbom_audit.main(["--generate-sbom", "--sbom-path", str(sbom_out)])
                rc_chk = sbom_audit.main(
                    [
                        "--check",
                        "--sbom-path",
                        str(sbom_out),
                        "--docs-path",
                        str(sbom_audit.DEFAULT_DOCS_PATH),
                    ]
                )
            self.assertEqual(rc_gen, 0)
            self.assertEqual(rc_chk, 0)
            self.assertTrue(sbom_out.is_file())
            self.assertIn("OK:", buf.getvalue())

            with mock.patch("sys.exit", side_effect=SystemExit(2)):
                rc_help = sbom_audit.main([])
                self.assertEqual(rc_help, 2)


if __name__ == "__main__":
    unittest.main()
