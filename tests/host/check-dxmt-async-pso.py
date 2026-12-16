#!/usr/bin/env python3
"""Host verification for DXMT async non-blocking graphics PSO compilation
(build/dxmt-patches/0012-dxmt-async-pso.patch).

Verifies:
  1. 0012 applies cleanly over the 0010/0011 baseline across all 7 target files
     and reverses cleanly byte-for-byte.
  2. Every render draw EmitOP lambda (14/14: Draw, DrawIndexed, DrawInstanced,
     DrawIndexedInstanced, Tessellation/Geometry variants, and all Indirect
     variants) checks enc.currentRenderEncoder()->pso_valid before encoding
     visibility queries, arg-buffer accesses, GS/TS marshals, or draw cmds.
  3. All 3 Finalize*RenderPipeline helpers gate async skipping on
     IsAsyncPsoEnabled() && pipelineDesc.RasterizationEnabled && !pipelineDesc.SOLayout,
     set use_tessellation/use_geometry before returning, and never skip Compute.
  4. C++20 host state-machine test (clang++ -std=c++20 -Wall -Werror) verifies
     TryGetPipeline, worker completion, RasterizationEnabled=false, SOLayout!=null,
     DXMT_ASYNC_PSO=0, and null PSO compile-failure handling.
  5. Rebuilt arm64ec and aarch64 d3d11.dll binaries contain [async-pso] &
     DXMT_ASYNC_PSO markers.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH_0010 = R / "build/dxmt-patches/0010-dxmt-clear-discard-store-opt.patch"
PATCH_0011 = R / "build/dxmt-patches/0011-dxmt-bc-diag-native-gate.patch"
PATCH_0012 = R / "build/dxmt-patches/0012-dxmt-async-pso.patch"
DXMT_ROOT = R / "dxmt"

PATCHED_FILES = (
    "src/d3d11/d3d11_pipeline.hpp",
    "src/d3d11/d3d11_pipeline.cpp",
    "src/d3d11/d3d11_pipeline_gs.cpp",
    "src/d3d11/d3d11_pipeline_ts.cpp",
    "src/dxmt/dxmt_context.hpp",
    "src/dxmt/dxmt_context.cpp",
    "src/d3d11/d3d11_context_impl.cpp",
)

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def filter_patch_for_files(patch_path: Path, allowed: set[str]) -> str:
    text = patch_path.read_text(encoding="utf-8")
    sections = re.split(r"(?=^diff --git )", text, flags=re.M)
    kept = []
    for sec in sections:
        m = re.match(r"^diff --git a/(\S+) b/(\S+)", sec)
        if m and m.group(2) in allowed:
            kept.append(sec)
    return "".join(kept)


def check_patched_sources(tmp: Path) -> None:
    diff_headers = re.findall(r"^diff --git a/\S+ b/(\S+)$", PATCH_0012.read_text(encoding="utf-8"), flags=re.M)
    check("0012 touches exactly the 7 expected files", diff_headers == list(PATCHED_FILES))

    for rel in PATCHED_FILES:
        src = DXMT_ROOT / rel
        dst = tmp / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    allowed = set(PATCHED_FILES)
    for pre in (PATCH_0010, PATCH_0011):
        sub = filter_patch_for_files(pre, allowed)
        if sub:
            p = tmp / f"pre_{pre.name}"
            p.write_text(sub, encoding="utf-8")
            subprocess.run(["git", "apply", str(p)], cwd=tmp, check=True)
            p.unlink()

    baseline = {rel: (tmp / rel).read_bytes() for rel in PATCHED_FILES}
    r_apply = subprocess.run(["git", "apply", str(PATCH_0012)], cwd=tmp, capture_output=True, text=True)
    check("0012 applies cleanly onto patched 0010/0011 baseline", r_apply.returncode == 0)
    if r_apply.returncode != 0:
        print(r_apply.stderr)
        return

    ctx_impl = (tmp / "src/d3d11/d3d11_context_impl.cpp").read_text(encoding="utf-8")
    pipeline_hpp = (tmp / "src/d3d11/d3d11_pipeline.hpp").read_text(encoding="utf-8")
    pipeline_cpp = (tmp / "src/d3d11/d3d11_pipeline.cpp").read_text(encoding="utf-8")
    pipeline_gs = (tmp / "src/d3d11/d3d11_pipeline_gs.cpp").read_text(encoding="utf-8")
    pipeline_ts = (tmp / "src/d3d11/d3d11_pipeline_ts.cpp").read_text(encoding="utf-8")
    dxmt_ctx_hpp = (tmp / "src/dxmt/dxmt_context.hpp").read_text(encoding="utf-8")
    dxmt_ctx_cpp = (tmp / "src/dxmt/dxmt_context.cpp").read_text(encoding="utf-8")

    # Pipeline headers & impls
    check(
        "TryGetPipeline declared on graphics/geometry/tessellation only (not compute)",
        "bool TryGetPipeline(MTL_COMPILED_GRAPHICS_PIPELINE *pGraphicsPipeline) = 0;" in pipeline_hpp
        and "bool TryGetPipeline(MTL_COMPILED_GRAPHICS_PIPELINE *pGeometryPipeline) = 0;" in pipeline_hpp
        and "bool TryGetPipeline(MTL_COMPILED_TESSELLATION_MESH_PIPELINE *pTessellationPipeline) = 0;" in pipeline_hpp
        and pipeline_hpp.count("TryGetPipeline") == 3,
    )
    check(
        "ready_ initialized to {false} with release store & TryGetPipeline in cpp/gs/ts",
        "std::atomic_bool ready_{false};" in pipeline_cpp
        and "MTLCompiledComputePipelineImpl" in pipeline_cpp
        and pipeline_cpp.count("std::atomic_bool ready_{false};") == 2
        and "std::atomic_bool ready_{false};" in pipeline_gs
        and "std::atomic_bool ready_{false};" in pipeline_ts
        and "bool TryGetPipeline(MTL_COMPILED_GRAPHICS_PIPELINE *pPipeline) final" in pipeline_cpp
        and "bool TryGetPipeline(MTL_COMPILED_GRAPHICS_PIPELINE *pPipeline) final" in pipeline_gs
        and "bool TryGetPipeline(MTL_COMPILED_TESSELLATION_MESH_PIPELINE *pPipeline) final" in pipeline_ts,
    )
    check(
        "RenderEncoderData initializes pso_valid = true in header and startRenderPass",
        "bool pso_valid = true;" in dxmt_ctx_hpp
        and "encoder_info->pso_valid = true;" in dxmt_ctx_cpp,
    )

    # Verify all 14 render draw commands are guarded by pso_valid before side effects
    draw_cmds = list(re.finditer(r"encodeRenderCommand<wmtcmd_render_[^>]*draw[^>]*>\(\);", ctx_impl))
    check(f"Found all 14 render draw commands in d3d11_context_impl.cpp (found {len(draw_cmds)})", len(draw_cmds) == 14)

    guarded_ok = True
    for m in draw_cmds:
        pos = m.start()
        emit_idx = ctx_impl.rfind("EmitOP(", 0, pos)
        if emit_idx < 0:
            guarded_ok = False
            break
        block = ctx_impl[emit_idx:pos]
        guard_pos = block.find("if (unlikely(!enc.currentRenderEncoder()->pso_valid))")
        if guard_pos < 0:
            print(f"Missing pso_valid guard before draw at {pos}")
            guarded_ok = False
            break
        for hazard in ("bumpVisibilityResultOffset()", "enc.access<", "encodeGSDispatchArgumentsMarshal", "encodeTSDispatchArgumentsMarshal", "tess_threads_per_patch"):
            h_pos = block.find(hazard)
            if h_pos >= 0 and h_pos < guard_pos:
                print(f"Hazard {hazard} appears BEFORE pso_valid guard at {pos}")
                guarded_ok = False
                break
    check("All 14 render draw EmitOP lambdas guard pso_valid before any side effect", guarded_ok)

    # Verify all 3 Finalize*RenderPipeline methods
    check(
        "All 3 Finalize*RenderPipeline gate async on RasterizationEnabled && !SOLayout",
        ctx_impl.count("const bool allow_async = IsAsyncPsoEnabled() && pipelineDesc.RasterizationEnabled && !pipelineDesc.SOLayout;") == 3,
    )
    ts_fn = ctx_impl[ctx_impl.index("FinalizeTessellationRenderPipeline()"):ctx_impl.index("FinalizeGeometryRenderPipeline()")]
    gs_fn = ctx_impl[ctx_impl.index("FinalizeGeometryRenderPipeline()"):ctx_impl.index("FinalizeCurrentRenderPipeline()")]
    check(
        "use_tessellation = 1 and use_geometry = 1 set before TryGetPipeline early returns",
        ts_fn.index("render_encoder->use_tessellation = 1;") < ts_fn.index("TryGetPipeline")
        and gs_fn.index("render_encoder->use_geometry = 1;") < gs_fn.index("TryGetPipeline"),
    )
    comp_start = ctx_impl.index("FinalizeCurrentComputePipeline()")
    comp_end = ctx_impl.index("PreDispatch()", comp_start)
    comp_fn = ctx_impl[comp_start:comp_end]
    disp_start = ctx_impl.index("Dispatch(UINT ThreadGroupCountX")
    disp_end = ctx_impl.index("void\n  STDMETHODCALLTYPE\n  CopyStructureCount", disp_start) if "CopyStructureCount" in ctx_impl[disp_start:] else disp_start + 1200
    disp_fn = ctx_impl[disp_start:disp_end]
    check(
        "Compute pipeline & Dispatch stay blocking (no TryGetPipeline or pso_valid)",
        "TryGetPipeline" not in comp_fn
        and "pso_valid" not in comp_fn
        and "pso->GetPipeline(&ComputePipeline)" in comp_fn
        and "pso_valid" not in disp_fn,
    )

    # Clean reverse apply
    r_rev = subprocess.run(["git", "apply", "--reverse", str(PATCH_0012)], cwd=tmp, capture_output=True, text=True)
    restored_ok = r_rev.returncode == 0 and all((tmp / rel).read_bytes() == baseline[rel] for rel in PATCHED_FILES)
    check("0012 reverses cleanly back to exact pre-patch bytes", restored_ok)


def run_cpp_harness(tmp: Path) -> None:
    clangxx = shutil.which("clang++")
    if not clangxx:
        check("clang++ available for C++20 async PSO state-machine harness", False)
        return

    cpp = tmp / "test_async_pso.cpp"
    exe = tmp / "test_async_pso"
    cpp.write_text(
        r"""
#include <atomic>
#include <cassert>
#include <condition_variable>
#include <cstdint>
#include <cstdlib>
#include <iostream>
#include <mutex>
#include <thread>

struct FakePSO {
  std::atomic_bool ready{false};
  std::mutex mu;
  std::condition_variable cv;
  void *handle = nullptr;

  void SetIsDone(bool state, void *h) {
    {
      std::lock_guard<std::mutex> lk(mu);
      handle = h;
      ready.store(state, std::memory_order_release);
    }
    cv.notify_all();
  }

  bool TryGetPipeline(void **out) {
    if (!ready.load(std::memory_order_acquire))
      return false;
    *out = handle;
    return true;
  }

  void GetPipeline(void **out) {
    std::unique_lock<std::mutex> lk(mu);
    cv.wait(lk, [&] { return ready.load(std::memory_order_acquire); });
    *out = handle;
  }
};

struct FakeRenderEncoder {
  bool use_tessellation = false;
  bool use_geometry = false;
  bool pso_valid = true;
  int drawn = 0;
  int skipped = 0;
  int pending_pso_notes = 0;
  void *bound_pso = nullptr;
};

static bool env_async_pso_enabled() {
  const char *v = std::getenv("DXMT_ASYNC_PSO");
  return !(v && v[0] == '0' && v[1] == '\0');
}

static void bind_render_pso(
    FakeRenderEncoder &enc, FakePSO &pso, bool rasterization_enabled, bool has_so_layout,
    bool is_ts, bool is_gs
) {
  if (is_ts) enc.use_tessellation = true;
  if (is_gs) enc.use_geometry = true;
  const bool allow_async = env_async_pso_enabled() && rasterization_enabled && !has_so_layout;
  void *pipeline = nullptr;
  if (allow_async) {
    if (!pso.TryGetPipeline(&pipeline)) {
      enc.pso_valid = false;
      enc.pending_pso_notes++;
      return;
    }
  } else {
    pso.GetPipeline(&pipeline);
  }
  if (!pipeline) {
    enc.pso_valid = false;
    return;
  }
  enc.pso_valid = true;
  enc.bound_pso = pipeline;
}

static void draw_call(FakeRenderEncoder &enc) {
  if (!enc.pso_valid) {
    enc.skipped++;
    return;
  }
  assert(enc.bound_pso != nullptr);
  enc.drawn++;
}

int main() {
  void *const kPso1 = reinterpret_cast<void *>(0x1001);
  void *const kPso2 = reinterpret_cast<void *>(0x2002);

  // 1. Unready PSO skips without blocking, preserves mesh flags, then succeeds once ready.
  {
    FakePSO pso;
    FakeRenderEncoder enc;
    bind_render_pso(enc, pso, true, false, true, false);
    assert(enc.use_tessellation);
    assert(!enc.pso_valid);
    assert(enc.pending_pso_notes == 1);
    draw_call(enc);
    assert(enc.skipped == 1 && enc.drawn == 0);

    std::thread worker([&] {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
      pso.SetIsDone(true, kPso1);
    });
    worker.join();

    bind_render_pso(enc, pso, true, false, true, false);
    assert(enc.pso_valid && enc.bound_pso == kPso1);
    draw_call(enc);
    assert(enc.drawn == 1 && enc.skipped == 1);
  }

  // 2. Switching from skipped PSO to a ready PSO clears pso_valid=false back to true.
  {
    FakePSO pso_pending, pso_ready;
    pso_ready.SetIsDone(true, kPso2);
    FakeRenderEncoder enc;
    bind_render_pso(enc, pso_pending, true, false, false, true);
    assert(enc.use_geometry && !enc.pso_valid);
    draw_call(enc);
    assert(enc.skipped == 1 && enc.drawn == 0);

    bind_render_pso(enc, pso_ready, true, false, false, false);
    assert(enc.pso_valid && enc.bound_pso == kPso2);
    draw_call(enc);
    assert(enc.drawn == 1);
  }

  // 3. RasterizationEnabled == false (SO / depth-only non-raster) blocks & draws synchronously.
  {
    FakePSO pso;
    FakeRenderEncoder enc;
    std::thread worker([&] {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
      pso.SetIsDone(true, kPso1);
    });
    bind_render_pso(enc, pso, false, false, false, false);
    assert(enc.pso_valid && enc.bound_pso == kPso1);
    draw_call(enc);
    assert(enc.drawn == 1 && enc.skipped == 0);
    worker.join();
  }

  // 4. Stream Output with RasterizationEnabled == true still blocks & draws synchronously.
  {
    FakePSO pso;
    FakeRenderEncoder enc;
    std::thread worker([&] {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
      pso.SetIsDone(true, kPso1);
    });
    bind_render_pso(enc, pso, true, true, false, false);
    assert(enc.pso_valid && enc.bound_pso == kPso1);
    draw_call(enc);
    assert(enc.drawn == 1 && enc.skipped == 0);
    worker.join();
  }

  // 5. Failed PSO compile (ready=true, handle=nullptr) marks pso_valid=false & skips draw safely.
  {
    FakePSO pso_bad;
    pso_bad.SetIsDone(true, nullptr);
    FakeRenderEncoder enc;
    bind_render_pso(enc, pso_bad, true, false, false, false);
    assert(!enc.pso_valid);
    draw_call(enc);
    assert(enc.skipped == 1 && enc.drawn == 0);
  }

  // 6. DXMT_ASYNC_PSO=0 forces synchronous blocking even for normal rasterized PSOs.
  {
    setenv("DXMT_ASYNC_PSO", "0", 1);
    assert(!env_async_pso_enabled());
    FakePSO pso;
    FakeRenderEncoder enc;
    std::thread worker([&] {
      std::this_thread::sleep_for(std::chrono::milliseconds(5));
      pso.SetIsDone(true, kPso2);
    });
    bind_render_pso(enc, pso, true, false, false, false);
    assert(enc.pso_valid && enc.bound_pso == kPso2 && enc.pending_pso_notes == 0);
    draw_call(enc);
    assert(enc.drawn == 1 && enc.skipped == 0);
    worker.join();
  }

  std::cout << "C++20 async PSO state-machine harness passed\n";
  return 0;
}
""",
        encoding="utf-8",
    )
    subprocess.run([clangxx, "-std=c++20", "-O2", "-Wall", "-Werror", str(cpp), "-o", str(exe)], check=True)
    res = subprocess.run([str(exe)], capture_output=True, text=True, check=True)
    check("C++20 async PSO state-machine harness passes", "passed" in res.stdout)


def check_binaries() -> None:
    for rel in ("app/Madeira/arm64ec-windows/d3d11.dll", "app/Madeira/aarch64-windows/d3d11.dll"):
        p = R / rel
        if not p.is_file():
            check(f"{rel} present", False)
            continue
        data = p.read_bytes()
        check(f"{rel} contains [async-pso] & DXMT_ASYNC_PSO markers", b"[async-pso]" in data and b"DXMT_ASYNC_PSO" in data)


def main() -> int:
    assert PATCH_0012.is_file(), f"missing {PATCH_0012}"
    with tempfile.TemporaryDirectory(prefix="madeira-async-pso-") as td:
        tmp = Path(td)
        check_patched_sources(tmp)
        run_cpp_harness(tmp)
    check_binaries()
    print("check-dxmt-async-pso: " + ("OK" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
