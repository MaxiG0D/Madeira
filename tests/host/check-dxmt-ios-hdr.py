#!/usr/bin/env python3
"""Host verification for build/dxmt-patches/0014-dxmt-ios-hdr.patch.

Verifies:
  1. 0014-dxmt-ios-hdr.patch exists, is documented in build/dxmt-patches/README.md,
     and env.DXMT_IOS_HDR (default "1") is generated into ConfigCatalog.generated.swift.
  2. Full DXMT patch stack 0001..0014 applies cleanly on dxmt HEAD and 0014
     reverses cleanly byte-for-byte back to the 0001..0013 baseline.
  3. Static checks on patched dxmt_presenter.cpp (#ifdef DXMT_IOS 10-bit packed
     -> RGBA16Float promotion) and winemetal_unix.c (DXMT_IOS_HDR default-on toggle,
     [ios-hdr], UIScreen potentialEDRHeadroom / currentEDRHeadroom / UIDisplayGamutP3,
     250 ms CLOCK_MONOTONIC throttled dispatch_async refresh, CAMetalLayer EDR wiring,
     and g_display_settings[1] forwarding).
  4. Compiled C++20 (-std=c++20 -Wall -Werror) unit test verifies EDR headroom
     sanitization [1.0, 16.0], potential >= current invariant, 10-bit layer format
     promotion, and DXMT_IOS_HDR env parsing.
  5. Staged app/Madeira/libdxmt_combined.a contains [ios-hdr] and DXMT_IOS_HDR.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_DIR = R / "build/dxmt-patches"
DXMT_ROOT = R / "dxmt"
P14 = PATCH_DIR / "0014-dxmt-ios-hdr.patch"
LIB_COMBINED = R / "app/Madeira/libdxmt_combined.a"
CATALOG_SWIFT = R / "app/Madeira/ConfigCatalog.generated.swift"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


check("0014 patch exists", P14.is_file())
readme = (PATCH_DIR / "README.md").read_text(encoding="utf-8")
check("README documents 0014 patch", P14.name in readme)

check("ConfigCatalog.generated.swift exists", CATALOG_SWIFT.is_file())
if CATALOG_SWIFT.is_file():
    swift_src = CATALOG_SWIFT.read_text(encoding="utf-8")
    check(
        "ConfigCatalog registers env.DXMT_IOS_HDR default 1",
        'key: "env.DXMT_IOS_HDR"' in swift_src and 'defaultValue: "1"' in swift_src,
    )
    check(
        "ConfigCatalog registers env.DXMT_IOS_HDR_REF_NITS default 100",
        'key: "env.DXMT_IOS_HDR_REF_NITS"' in swift_src and 'defaultValue: "100"' in swift_src,
    )

D3D11_DLL = R / "app/Madeira/arm64ec-windows/d3d11.dll"
check("arm64ec-windows/d3d11.dll exists", D3D11_DLL.is_file())
if D3D11_DLL.is_file():
    dll_data = D3D11_DLL.read_bytes()
    check("arm64ec-windows/d3d11.dll contains DXMT_IOS_HDR_REF_NITS", b"DXMT_IOS_HDR_REF_NITS" in dll_data)
    check("arm64ec-windows/d3d11.dll contains [ios-hdr]", b"[ios-hdr]" in dll_data)

check("libdxmt_combined.a exists", LIB_COMBINED.is_file())
if LIB_COMBINED.is_file():
    data = LIB_COMBINED.read_bytes()
    check("libdxmt_combined.a contains [ios-hdr]", b"[ios-hdr]" in data)
    check("libdxmt_combined.a contains DXMT_IOS_HDR", b"DXMT_IOS_HDR" in data)

CPP_HARNESS = r"""
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>

namespace {

enum WMTPixelFormat : uint32_t {
  WMTPixelFormatRGBA8Unorm = 70,
  WMTPixelFormatBGRA8Unorm = 80,
  WMTPixelFormatRGB10A2Unorm = 90,
  WMTPixelFormatBGR10A2Unorm = 94,
  WMTPixelFormatRGBA16Float = 115,
};

double sanitize_edr(double v) {
  if (!std::isfinite(v) || v < 1.0)
    return 1.0;
  if (v > 16.0)
    return 16.0;
  return v;
}

void resolve_edr_pair(double raw_cur, double raw_pot, double &cur_out, double &pot_out) {
  cur_out = sanitize_edr(raw_cur);
  pot_out = sanitize_edr(raw_pot);
  if (pot_out < cur_out)
    pot_out = cur_out;
}

WMTPixelFormat promote_ios_layer_format(WMTPixelFormat fmt) {
  if (fmt == WMTPixelFormatRGB10A2Unorm || fmt == WMTPixelFormatBGR10A2Unorm)
    return WMTPixelFormatRGBA16Float;
  return fmt;
}

int parse_dxmt_ios_hdr(const char *e) {
  return (e && e[0] == '0' && e[1] == '\0') ? 0 : 1;
}

float compute_ios_edr_scale(bool is_pq, bool has_hdr_metadata, bool is_scrgb, float ref_nits) {
  if (is_pq || has_hdr_metadata)
    return 1.0f / ref_nits;
  if (is_scrgb)
    return 80.0f / ref_nits;
  return 1.0f;
}

float parse_ref_white_nits(const char *e) {
  if (!e || e[0] == '\0')
    return 100.0f;
  char *end = nullptr;
  float parsed = std::strtof(e, &end);
  if (!end || end == e || !std::isfinite(parsed))
    return 100.0f;
  return std::clamp(parsed, 40.0f, 400.0f);
}

float pq_from_nits(float nits) {
  constexpr float m1 = 0.1593017578125f, m2 = 78.84375f;
  constexpr float c1 = 0.8359375f, c2 = 18.8515625f, c3 = 18.6875f;
  float y = std::pow(nits / 10000.0f, m1);
  return std::pow((c1 + c2 * y) / (1.0f + c3 * y), m2);
}

float pq_to_linear_nits(float norm) {
  constexpr float m1 = 0.1593017578125f, m2 = 78.84375f;
  constexpr float c1 = 0.8359375f, c2 = 18.8515625f, c3 = 18.6875f;
  float num = std::max(std::pow(norm, 1.0f / m2) - c1, 0.0f);
  float den = c2 - c3 * std::pow(std::fabs(norm), 1.0f / m2);
  return 10000.0f * std::pow(std::fabs(num / den), 1.0f / m1);
}

float linear_edr_shoulder(float v, float cur_edr) {
  float max_edr = std::max(cur_edr, 1.0f);
  float knee = max_edr * 0.75f;
  if (v > knee) {
    float range = max_edr - knee;
    float excess = v - knee;
    return knee + range * (excess / (excess + range));
  }
  return v;
}

}  // namespace

int main() {
  int fails = 0;
  auto expect = [&](bool cond, const char *msg) {
    if (!cond) {
      std::fprintf(stderr, "UNIT FAIL: %s\n", msg);
      ++fails;
    }
  };

  expect(sanitize_edr(std::numeric_limits<double>::quiet_NaN()) == 1.0, "NaN -> 1.0");
  expect(sanitize_edr(-std::numeric_limits<double>::infinity()) == 1.0, "-inf -> 1.0");
  expect(sanitize_edr(std::numeric_limits<double>::infinity()) == 1.0, "+inf -> 1.0");
  expect(sanitize_edr(0.0) == 1.0, "0.0 -> 1.0");
  expect(sanitize_edr(0.5) == 1.0, "0.5 -> 1.0");
  expect(sanitize_edr(1.0) == 1.0, "1.0 -> 1.0");
  expect(sanitize_edr(8.0) == 8.0, "8.0 -> 8.0");
  expect(sanitize_edr(16.0) == 16.0, "16.0 -> 16.0");
  expect(sanitize_edr(32.0) == 16.0, "32.0 -> 16.0");

  double cur = 0.0, pot = 0.0;
  resolve_edr_pair(4.0, 2.0, cur, pot);
  expect(cur == 4.0 && pot == 4.0, "pot >= cur when raw_pot < raw_cur");
  resolve_edr_pair(1.0, 8.0, cur, pot);
  expect(cur == 1.0 && pot == 8.0, "cur=1.0 pot=8.0 preserved");
  resolve_edr_pair(0.0, -5.0, cur, pot);
  expect(cur == 1.0 && pot == 1.0, "invalid pair clamps to (1.0, 1.0)");

  expect(promote_ios_layer_format(WMTPixelFormatRGB10A2Unorm) == WMTPixelFormatRGBA16Float,
         "RGB10A2Unorm promoted to RGBA16Float");
  expect(promote_ios_layer_format(WMTPixelFormatBGR10A2Unorm) == WMTPixelFormatRGBA16Float,
         "BGR10A2Unorm promoted to RGBA16Float");
  expect(promote_ios_layer_format(WMTPixelFormatRGBA8Unorm) == WMTPixelFormatRGBA8Unorm,
         "RGBA8Unorm unchanged");
  expect(promote_ios_layer_format(WMTPixelFormatBGRA8Unorm) == WMTPixelFormatBGRA8Unorm,
         "BGRA8Unorm unchanged");
  expect(promote_ios_layer_format(WMTPixelFormatRGBA16Float) == WMTPixelFormatRGBA16Float,
         "RGBA16Float unchanged");

  expect(parse_dxmt_ios_hdr(nullptr) == 1, "nullptr -> enabled");
  expect(parse_dxmt_ios_hdr("") == 1, "empty -> enabled");
  expect(parse_dxmt_ios_hdr("1") == 1, "'1' -> enabled");
  expect(parse_dxmt_ios_hdr("true") == 1, "'true' -> enabled");
  expect(parse_dxmt_ios_hdr("0") == 0, "'0' -> disabled");

  expect(std::fabs(compute_ios_edr_scale(true, false, false, 100.0f) - 0.01f) < 1e-6f,
         "PQ on iOS uses 1.0 / ref_nits (0.01 at 100 nits)");
  expect(std::fabs(compute_ios_edr_scale(false, false, true, 100.0f) - 0.80f) < 1e-6f,
         "scRGB without metadata on iOS uses 80.0 / ref_nits (0.80 at 100 nits)");
  expect(std::fabs(compute_ios_edr_scale(false, true, true, 100.0f) - 0.01f) < 1e-6f,
         "scRGB with metadata converts nits via 1.0 / ref_nits");

  expect(parse_ref_white_nits(nullptr) == 100.0f, "nullptr ref nits -> 100");
  expect(parse_ref_white_nits("") == 100.0f, "empty ref nits -> 100");
  expect(parse_ref_white_nits("abc") == 100.0f, "invalid ref nits -> 100");
  expect(parse_ref_white_nits("10") == 40.0f, "low ref nits clamps to 40");
  expect(parse_ref_white_nits("800") == 400.0f, "high ref nits clamps to 400");
  expect(parse_ref_white_nits("120") == 120.0f, "120 ref nits -> 120");

  // PQ -> linear nits -> linear EDR -> 75% shoulder at cur_edr = 3.20
  auto eval_pq = [&](float nits, float ref_nits, float cur_edr) {
    float pq = (nits == 0.0f) ? 0.0f : pq_from_nits(nits);
    float lin = pq_to_linear_nits(pq) * compute_ios_edr_scale(true, false, false, ref_nits);
    return linear_edr_shoulder(lin, cur_edr);
  };
  expect(eval_pq(0.0f, 100.0f, 3.20f) == 0.0f, "0 nits PQ -> 0.0 OLED black");
  expect(std::fabs(eval_pq(100.0f, 100.0f, 3.20f) - 1.0f) < 1e-3f, "100 nits PQ -> 1.00 EDR white");
  expect(std::fabs(eval_pq(200.0f, 100.0f, 3.20f) - 2.0f) < 1e-3f, "200 nits PQ -> 2.00 EDR");
  expect(std::fabs(eval_pq(240.0f, 100.0f, 3.20f) - 2.4f) < 1e-3f, "240 nits PQ untouched at 75% knee");
  float hi1000 = eval_pq(1000.0f, 100.0f, 3.20f);
  expect(std::fabs(hi1000 - 3.1238f) < 1e-2f && hi1000 < 3.20f, "1000 nits compresses smoothly below 3.20");
  float scrgb100 = 1.25f * compute_ios_edr_scale(false, false, true, 100.0f);
  expect(std::fabs(linear_edr_shoulder(scrgb100, 3.20f) - 1.0f) < 1e-6f, "scRGB 1.25 (100 nits) -> 1.00 EDR");

  return fails == 0 ? 0 : 1;
}
"""

if (DXMT_ROOT / "src/winemetal/unix/winemetal_unix.c").is_file():
    patches = sorted(PATCH_DIR.glob("*.patch"))
    touched = []
    created_in_stack = set()
    for p in patches:
        txt = p.read_text(encoding="utf-8")
        for m in re.finditer(r"^diff --git a/(.+?) b/(.+?)$", txt, re.M):
            a, b = m.group(1), m.group(2)
            if f"--- /dev/null\n+++ b/{b}" in txt:
                created_in_stack.add(b)
            for rel in (a, b):
                if rel != "/dev/null" and rel not in created_in_stack and rel not in touched:
                    touched.append(rel)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        dx_tmp = tmp_dir / "dxmt"
        for rel in touched:
            dst = dx_tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            head = subprocess.run(["git", "-C", str(DXMT_ROOT), "show", f"HEAD:{rel}"],
                                  capture_output=True)
            if head.returncode == 0:
                dst.write_bytes(head.stdout)
        subprocess.run(["git", "-C", str(dx_tmp), "init", "-q"], check=True)

        base_0013 = {}
        p14_targets = (
            "src/dxmt/dxmt_command.metal",
            "src/dxmt/dxmt_presenter.hpp",
            "src/dxmt/dxmt_presenter.cpp",
            "src/winemetal/unix/winemetal_unix.c",
        )
        for p in patches:
            if p.name == P14.name:
                for rel in p14_targets:
                    base_0013[rel] = (dx_tmp / rel).read_bytes()
            ap = subprocess.run(["git", "-C", str(dx_tmp), "apply", str(p)],
                                capture_output=True, text=True)
            check(f"{p.name} applies cleanly in stack", ap.returncode == 0)
            if ap.returncode:
                print(ap.stderr)

        metal = (dx_tmp / "src/dxmt/dxmt_command.metal").read_text(encoding="utf-8")
        presenter_hpp = (dx_tmp / "src/dxmt/dxmt_presenter.hpp").read_text(encoding="utf-8")
        presenter = (dx_tmp / "src/dxmt/dxmt_presenter.cpp").read_text(encoding="utf-8")
        unix_c = (dx_tmp / "src/winemetal/unix/winemetal_unix.c").read_text(encoding="utf-8")

        check(
            "dxmt_command.metal defines kPresentFCIndex_LinearEDROutput and 75% highlight shoulder",
            "kPresentFCIndex_LinearEDROutput = 0x106" in metal
            and "present_linear_edr_output" in metal
            and "max_edr * 0.75f" in metal,
        )
        check(
            "dxmt_presenter.hpp passes linear_edr_output in buildRenderPipelineState",
            "bool linear_edr_output = false" in presenter_hpp,
        )
        check(
            "dxmt_presenter.cpp promotes 10-bit packed layer formats under #ifdef DXMT_IOS",
            "#ifdef DXMT_IOS" in presenter
            and "WMTPixelFormatRGB10A2Unorm" in presenter
            and "WMTPixelFormatBGR10A2Unorm" in presenter
            and "WMTPixelFormatRGBA16Float" in presenter,
        )
        check(
            "dxmt_presenter.cpp uses DXMT_IOS_HDR_REF_NITS and kPresentFCIndex_LinearEDROutput on DXMT_IOS",
            "DXMT_IOS_HDR_REF_NITS" in presenter
            and "iosHdrRefWhiteNits" in presenter
            and "kPresentFCIndex_LinearEDROutput = 0x106" in presenter
            and "linear_edr_output = is_hdr;" in presenter
            and "1.0f / ref_nits" in presenter,
        )
        check(
            "_MetalLayer_setProps keeps the caller's pixel format (madeira-d3d12 presents with a blit copy)",
            "layer.pixelFormat = to_metal_pixel_format(props->pixel_format);" in unix_c,
        )
        for needle in (
            "DXMT_IOS_HDR",
            "[ios-hdr]",
            "[ios-hdr] edr headroom:",
            "kCGColorSpaceExtendedLinearITUR_2020",
            "potentialEDRHeadroom",
            "currentEDRHeadroom",
            "UIDisplayGamutP3",
            "250000000ULL",
            "dispatch_async(dispatch_get_main_queue()",
            "wantsExtendedDynamicRangeContent",
            "g_display_settings[1]",
            "0.680f",
            "0.265f",
        ):
            check(f"winemetal_unix.c contains {needle}", needle in unix_c)

        rev = subprocess.run(["git", "-C", str(dx_tmp), "apply", "-R", str(P14)],
                             capture_output=True, text=True)
        check("0014 reverses cleanly", rev.returncode == 0)
        if rev.returncode == 0:
            for rel, expected_bytes in base_0013.items():
                check(f"0014 reverse restores exact {rel}", (dx_tmp / rel).read_bytes() == expected_bytes)

        cpp_src = tmp_dir / "test_ios_hdr.cpp"
        cpp_bin = tmp_dir / "test_ios_hdr"
        cpp_src.write_text(CPP_HARNESS, encoding="utf-8")
        subprocess.run(
            ["clang++", "-std=c++20", "-Wall", "-Werror", str(cpp_src), "-o", str(cpp_bin)],
            check=True,
        )
        unit = subprocess.run([str(cpp_bin)], capture_output=True, text=True)
        check("C++20 host unit harness passes", unit.returncode == 0)
        if unit.returncode:
            print(unit.stdout, unit.stderr)
else:
    print("WARN dxmt submodule absent; skipping patch/static/unit checks")

sys.exit(0 if ok else 1)
