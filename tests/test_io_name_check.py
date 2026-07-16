import json
import io
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path


SCRIPT_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

import io_name_check as checker  # noqa: E402


class IoNameCheckTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)

    def tearDown(self):
        self.tempdir.cleanup()

    def write(self, relative_path, content):
        path = self.root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def templates(self, same_signals=False):
        iniu = checker.BusTemplate(
            "MNOC_INIU",
            (
                ("tx_req_wptr_async", "input"),
                ("tx_req_pld_sync", "input"),
                ("tx_req_rptr_sync", "output"),
            ),
        )
        tniu_signals = iniu.signals if same_signals else (
            ("rx_req_wptr_async", "input"),
            ("rx_req_pld_sync", "input"),
            ("rx_req_rptr_sync", "output"),
        )
        return {
            "MNOC_INIU": iniu,
            "MNOC_TNIU": checker.BusTemplate("MNOC_TNIU", tniu_signals),
        }

    def test_parse_ansi_header_with_imports_parameters_comments_and_shared_direction(self):
        path = self.write(
            "top.sv",
            """
            module demo
                import demo_pkg::*;
                #(parameter WIDTH = 8) (
                    input logic clk, // shared direction
                    rst_n,
                    output logic [WIDTH-1:0] data
                );
            endmodule
            """,
        )
        module = checker.parse_module(path)
        self.assertEqual(module.name, "demo")
        self.assertEqual(
            [(port.name, port.direction) for port in module.ports],
            [("clk", "input"), ("rst_n", "input"), ("data", "output")],
        )

    def test_sys_discovery_supports_multiple_patterns_dedup_and_sorting(self):
        second = self.write("z_tniu_sys/z_tniu_sys_side.sv", "module z(input a); endmodule")
        first = self.write("a_iniu_sys/a_iniu_sys_side.sv", "module a(input a); endmodule")
        self.write("a_iniu_sys/ignore.txt", "not HDL")
        found = checker.discover_sys_files(
            self.root,
            ["*_*niu_sys/*niu_sys_side.sv", "a_iniu_sys/*.sv"],
        )
        self.assertEqual(found, [first.resolve(), second.resolve()])

    def test_type_is_selected_from_unique_signal_set(self):
        path = self.write(
            "ring.v",
            """module ring(
                input x_rx_req_wptr_async,
                input x_rx_req_pld_sync,
                output x_rx_req_rptr_sync
            ); endmodule""",
        )
        result = checker.analyze_file(path, "noc", "ring.v", self.templates())
        group = result["groups"][0]
        self.assertEqual(group["type"], "MNOC_TNIU")
        self.assertEqual(group["type_basis"], "signal-set")
        self.assertEqual(group["prefix"], "x_")
        self.assertEqual(group["status"], "PASS")

    def test_type_uses_prefix_then_file_name_as_fallback(self):
        templates = self.templates(same_signals=True)
        noc = self.write(
            "ring.v",
            """module ring(
                input npu_iniu0_tx_req_wptr_async,
                input npu_iniu0_tx_req_pld_sync,
                output npu_iniu0_tx_req_rptr_sync
            ); endmodule""",
        )
        noc_group = checker.analyze_file(noc, "noc", "ring.v", templates)["groups"][0]
        self.assertEqual((noc_group["type"], noc_group["type_basis"]),
                         ("MNOC_INIU", "port-prefix"))

        sys_side = self.write(
            "ocm_tniu_sys/ocm_tniu_sys_side.sv",
            """module ocm_tniu_sys_side(
                output tx_req_wptr_async,
                output tx_req_pld_sync,
                input tx_req_rptr_sync
            ); endmodule""",
        )
        sys_group = checker.analyze_file(
            sys_side, "sys", "ocm_tniu_sys/ocm_tniu_sys_side.sv", templates
        )["groups"][0]
        self.assertEqual((sys_group["type"], sys_group["type_basis"]),
                         ("MNOC_TNIU", "module-or-file-name"))
        self.assertEqual(sys_group["prefix"], "")
        self.assertEqual(sys_group["status"], "PASS")

    def test_explicit_role_beats_incomplete_signal_inventory(self):
        templates = self.templates()
        path = self.write(
            "ring.v",
            """module ring(
                input stsnoc_aonss_iniu_tx_req_wptr_async,
                input stsnoc_aonss_iniu_tx_req_pld_sync,
                output stsnoc_aonss_iniu_tx_req_rptr_sync,
                input stsnoc_aonss_iniu_rx_req_wptr_async
            ); endmodule""",
        )
        group = checker.analyze_file(path, "noc", "ring.v", templates)["groups"][0]
        self.assertEqual((group["type"], group["type_basis"]),
                         ("MNOC_INIU", "port-prefix"))

        sys_side = self.write(
            "aon_iniu_sys/aon_iniu_sys_side.sv",
            """module aon_iniu_sys_side(
                output tx_req_wptr_async,
                output tx_req_pld_sync,
                input tx_req_rptr_sync,
                output rx_req_wptr_async
            ); endmodule""",
        )
        sys_group = checker.analyze_file(
            sys_side, "sys", "aon_iniu_sys/aon_iniu_sys_side.sv", templates
        )["groups"][0]
        self.assertEqual((sys_group["type"], sys_group["type_basis"]),
                         ("MNOC_INIU", "module-or-file-name"))

    def test_sts_aon_iniu_selen_is_checked_as_an_iniu_input(self):
        templates = checker.load_templates(SCRIPT_DIR / "sts_bus_template.json")
        path = self.write(
            "sts_top.v",
            """module sts_top(
                input stsnoc_aonss_iniu_req_wptr_async,
                input stsnoc_aonss_iniu_req_pld_sync,
                input stsnoc_aonss_iniu_rsp_rptr_async,
                input stsnoc_aonss_iniu_rsp_rptr_sync,
                input stsnoc_aonss_iniu_dbg_timestamp_to_noc,
                input stsnoc_aonss_iniu_reserved_bits_to_noc,
                input stsnoc_aonss_iniu_dbg_sel_common_to_noc,
                input stsnoc_aonss_iniu_dbg_selen_to_noc,
                output stsnoc_aonss_iniu_rsp_wptr_async,
                output stsnoc_aonss_iniu_rsp_pld_sync,
                output stsnoc_aonss_iniu_req_rptr_async,
                output stsnoc_aonss_iniu_req_rptr_sync,
                output stsnoc_aonss_iniu_dbg_data_to_noc
            ); endmodule""",
        )
        group = checker.analyze_file(path, "noc", "sts_top.v", templates)["groups"][0]
        self.assertEqual((group["type"], group["type_basis"]),
                         ("STS_INIU", "port-prefix"))
        self.assertEqual((group["matched"], group["expected"]), (13, 13))
        self.assertEqual(group["status"], "PASS")

    def test_ambiguous_type_is_not_guessed(self):
        path = self.write(
            "generic.sv",
            """module generic(
                output tx_req_wptr_async,
                output tx_req_pld_sync,
                input tx_req_rptr_sync
            ); endmodule""",
        )
        group = checker.analyze_file(
            path, "sys", "generic.sv", self.templates(same_signals=True)
        )["groups"][0]
        self.assertEqual(group["type"], "UNKNOWN")
        self.assertEqual(group["status"], "FAIL")

    def test_missing_direction_error_and_typo_are_reported(self):
        path = self.write(
            "npu_iniu.sv",
            """module npu_iniu(
                input bus_tx_req_wptr_asyncc,
                output bus_tx_req_pld_sync,
                output bus_tx_req_rptr_sync
            ); endmodule""",
        )
        group = checker.analyze_file(
            path, "noc", "npu_iniu.sv", {"MNOC_INIU": self.templates()["MNOC_INIU"]}
        )["groups"][0]
        self.assertEqual(group["status"], "FAIL")
        self.assertEqual(group["missing"], ["tx_req_wptr_async"])
        self.assertEqual(len(group["direction_errors"]), 1)
        self.assertEqual(
            group["possible_typos"],
            [{"expected": "bus_tx_req_wptr_async", "actual": "bus_tx_req_wptr_asyncc"}],
        )

    def test_probable_prefix_split_is_a_hint(self):
        path = self.write(
            "npu_iniu.sv",
            """module npu_iniu(
                input npu_iniu0_tx_req_wptr_async,
                input npu_iniu0_tx_req_pld_sync,
                output npu_iniuO_tx_req_rptr_sync
            ); endmodule""",
        )
        result = checker.analyze_file(
            path, "noc", "npu_iniu.sv", {"MNOC_INIU": self.templates()["MNOC_INIU"]}
        )
        split_groups = [g for g in result["groups"] if g["possible_prefix_split"] is not None]
        self.assertEqual(len(split_groups), 1)
        self.assertEqual(split_groups[0]["possible_prefix_split"], "npu_iniu0_")

    def test_zero_sys_matches_returns_two_without_writing_reports(self):
        template = self.write(
            "template.json",
            json.dumps(
                {
                    "MNOC_INIU": {
                        "inputs": [{"name": "tx_req_wptr_async"}],
                        "outputs": [{"name": "tx_req_rptr_sync"}],
                    }
                }
            ),
        )
        noc = self.write(
            "noc.v",
            "module noc(input x_tx_req_wptr_async, output x_tx_req_rptr_sync); endmodule",
        )
        report = self.root / "report.txt"
        json_report = self.root / "report.json"
        return_code = checker.main(
            [
                "--template", str(template),
                "--noc", str(noc),
                "--sys-root", str(self.root),
                "--sys-pattern", "does-not-exist/*.sv",
                "--report", str(report),
                "--json-report", str(json_report),
            ]
        )
        self.assertEqual(return_code, 2)
        self.assertFalse(report.exists())
        self.assertFalse(json_report.exists())

    def test_terminal_summary_only_contains_status_and_failed_files(self):
        report = {
            "status": "FAIL",
            "noc": {
                "files": [
                    {"file": "/tmp/noc_top.v", "status": "FAIL"},
                ]
            },
            "sys": {
                "files": [
                    {"file": "npu_iniu_sys/npu_sys_side.sv", "status": "PASS"},
                    {"file": "ocm_tniu_sys/ocm_sys_side.sv", "status": "FAIL"},
                ]
            },
        }
        self.assertEqual(
            checker.render_terminal_summary(report),
            "IO CHECK: FAIL\n"
            "Failed files:\n"
            "  - noc_top.v\n"
            "  - ocm_sys_side.sv\n",
        )
        report["status"] = "PASS"
        self.assertEqual(checker.render_terminal_summary(report), "IO CHECK: PASS\n")

    def test_main_does_not_print_detailed_report(self):
        template = self.write(
            "template.json",
            json.dumps(
                {
                    "MNOC_INIU": {
                        "inputs": [{"name": "tx_req_wptr_async"}],
                        "outputs": [{"name": "tx_req_rptr_sync"}],
                    }
                }
            ),
        )
        noc = self.write(
            "noc.v",
            "module noc(input x_tx_req_wptr_async); endmodule",
        )
        self.write(
            "npu_iniu_sys/npu_iniu_sys_side.sv",
            "module npu_iniu_sys_side(output tx_req_wptr_async, input tx_req_rptr_sync); endmodule",
        )
        report = self.root / "report.txt"
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            return_code = checker.main(
                [
                    "--template", str(template),
                    "--noc", str(noc),
                    "--sys-root", str(self.root),
                    "--report", str(report),
                    "--json-report", str(self.root / "report.json"),
                ]
            )
        self.assertEqual(return_code, 1)
        self.assertEqual(
            stdout.getvalue(),
            "IO CHECK: FAIL\nFailed files:\n  - noc.v\n",
        )
        detailed = report.read_text(encoding="utf-8")
        self.assertIn("Missing (1):", detailed)
        self.assertIn("tx_req_rptr_sync", detailed)


if __name__ == "__main__":
    unittest.main()
