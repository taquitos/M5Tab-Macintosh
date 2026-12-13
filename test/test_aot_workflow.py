"""Unit tests for the local Encarta 98 AOT build & verification workflow helper."""
from pathlib import Path
import importlib.util
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools/aot/build_encarta_aot.py"


def load_module():
    spec = importlib.util.spec_from_file_location("build_encarta_aot", SCRIPT)
    if spec is None or spec.loader is None:
        raise FileNotFoundError(f"Missing workflow script: {SCRIPT}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["build_encarta_aot"] = mod
    spec.loader.exec_module(mod)
    return mod


class AotWorkflowTests(unittest.TestCase):
    def test_parse_aot_stats_and_acceptance(self):
        mod = load_module()
        good_line = (
            "@B2 OK AOT STATS regions=84/84 entries=1420/1420 modules=42/48 "
            "installs=42 checks=12 rejects=0 flushes=1 code=392192 psram=1 "
            "calls=5000000 instructions=350000000 total=450000000 "
            "cpusha=10/10 rskip=0 rinv=0"
        )
        stats = mod.parse_aot_stats(good_line)
        self.assertEqual(stats["regions_installed"], 84)
        self.assertEqual(stats["regions_total"], 84)
        self.assertEqual(stats["modules_installed"], 42)
        self.assertEqual(stats["modules_total"], 48)
        self.assertEqual(stats["psram"], 1)
        self.assertEqual(stats["rejects"], 0)
        self.assertAlmostEqual(stats["translated_share"], 350000000 / 450000000, places=4)
        self.assertEqual(mod.check_aot_acceptance(stats, min_share=0.65), [])

        # Reject empty stub, non-PSRAM, non-zero rejects, or low share
        empty_line = (
            "@B2 OK AOT STATS regions=0/0 entries=0/0 modules=0/0 installs=0 "
            "checks=0 rejects=0 flushes=0 code=0 psram=0 calls=0 instructions=0 total=100"
        )
        issues = mod.check_aot_acceptance(mod.parse_aot_stats(empty_line), min_share=0.65)
        self.assertTrue(any("regions" in msg for msg in issues))
        self.assertTrue(any("psram" in msg for msg in issues))

        bad_rejects = dict(stats, rejects=2)
        issues = mod.check_aot_acceptance(bad_rejects, min_share=0.65)
        self.assertTrue(any("rejects" in msg for msg in issues))

        low_share = dict(stats, instructions=100, total=1000, translated_share=0.10)
        issues = mod.check_aot_acceptance(low_share, min_share=0.65)
        self.assertTrue(any("share" in msg for msg in issues))

    def test_git_hygiene_blocks_tracked_rom_or_generated_aot(self):
        mod = load_module()
        # Real repo must have aot_rom_generated.cpp ignored and untracked
        self.assertEqual(mod.check_git_hygiene(ROOT), [])
        # Helper must flag sensitive artifact filenames if reported tracked
        self.assertTrue(mod.is_forbidden_tracked_path("src/basilisk/aot/aot_rom_generated.cpp"))
        self.assertTrue(mod.is_forbidden_tracked_path("patched.rom"))
        self.assertTrue(mod.is_forbidden_tracked_path("encarta-ram.txt"))
        self.assertFalse(mod.is_forbidden_tracked_path("tools/aot/build_encarta_aot.py"))
        self.assertFalse(mod.is_forbidden_tracked_path("tools/aot/hot_q650.txt"))

    def test_command_builders_include_required_gates(self):
        mod = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            rom = work / "patched.rom"
            hot = work / "rom-counts.txt"
            ram = work / "encarta-ram.txt"
            cmd = mod.build_translate_command(ROOT, rom, hot, ram, min_count=1000, ram_min_count=3000)
            self.assertIn(str(ROOT / "tools/aot/run_translate.sh"), cmd)
            self.assertIn(str(rom), cmd)
            self.assertIn("--hot", cmd)
            self.assertIn("--ram-profile", cmd)
            self.assertIn("--min-region-insns", cmd)

            cb = mod.build_check_blob_command(ROOT, "esp32p4_pioarduino")
            self.assertIn(str(ROOT / "tools/aot/check_blob.py"), cb)
            self.assertTrue(any("firmware.elf" in s for s in cb))
            self.assertTrue(any("aot_rom_generated.cpp.o" in s for s in cb))


    def test_aot_profile_latches_oom_without_spin(self):
        text = (ROOT / "src/basilisk/aot/aot_profile.cpp").read_text(encoding="utf-8")
        self.assertIn("ram_alloc_exhausted", text)

    def test_aot_codegen_initializes_flag_locals(self):
        text = (ROOT / "src/basilisk/aot/aot_codegen.h").read_text(encoding="utf-8")
        self.assertIn("unsigned int aot_c = 0, aot_z = 0, aot_n = 0, aot_v = 0, aot_x = 0;", text)


if __name__ == "__main__":
    unittest.main()
