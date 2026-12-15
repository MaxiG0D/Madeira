#!/usr/bin/env python3
"""Host verification for DXMT clear-discard-store optimization
(build/dxmt-patches/0010-dxmt-clear-discard-store-opt.patch).

Verifies:
  1. Patch touches only src/dxmt/dxmt_context.cpp and applies cleanly.
  2. Extracts the real production helper functions + checkEncoderRelation() from
     patched dxmt_context.cpp, compiles them in a C++20 host harness with
     -Wall -Werror under the backward flushCommands() scan order, and tests:
       a) Render0(RT_A, Depth) -> Clear1(RT_A, Depth) -> Render2(RT_A, Depth)
          folds Clear1 into Render2 and flips Render0 color & depth stores to
          WMTStoreActionDontCare.
       b) Render0(RT_A) -> Render1(reads RT_A) -> Clear2(RT_A) -> Render3(RT_A)
          keeps Render0.color.store_action == WMTStoreActionStore because of dep.
       c) Render0(Depth+Stencil) -> Clear1(Depth only) -> Render2(Depth+Stencil)
          discards Render0.depth.store_action while keeping stencil == Store.
       d) Mismatched dimensions or resolve_attachment keeps WMTStoreActionStore.
       e) DXMT_CLEAR_DISCARD_STORE=0 disables color/Render->Render(Clear) discard.
"""
from __future__ import annotations

from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

R = Path(__file__).resolve().parents[2]
PATCH = R / "build/dxmt-patches/0010-dxmt-clear-discard-store-opt.patch"
SRC_CPP = R / "dxmt/src/dxmt/dxmt_context.cpp"

ok = True


def check(what: str, cond: bool) -> None:
    global ok
    print(("ok   " if cond else "FAIL ") + what)
    ok = ok and bool(cond)


def extract_production_slice(patched_cpp: str) -> str:
    start = patched_cpp.index("static bool\nclearDiscardStoreEnabled()")
    end = patched_cpp.index("\n} // namespace dxmt", start)
    return patched_cpp[start:end]


def main() -> int:
    assert PATCH.is_file(), f"missing {PATCH}"
    patch_text = PATCH.read_text(encoding="utf-8")
    diff_files = sorted(
        l.split(" b/")[-1] for l in patch_text.splitlines() if l.startswith("diff --git")
    )
    check(
        "0010 touches only src/dxmt/dxmt_context.cpp",
        diff_files == ["src/dxmt/dxmt_context.cpp"],
    )

    with tempfile.TemporaryDirectory(prefix="dxmt-clear-discard-") as tmp:
        td = Path(tmp)
        work_cpp = td / "dxmt_context.cpp"

        # Obtain base copy from git HEAD of dxmt submodule if available, else test patched file.
        orig = subprocess.run(
            ["git", "-C", str(R / "dxmt"), "show", "HEAD:src/dxmt/dxmt_context.cpp"],
            capture_output=True,
        )
        if orig.returncode == 0:
            work_cpp.write_bytes(orig.stdout)
            sub_patch = td / "0010.patch"
            sub_patch.write_text(
                patch_text.replace("src/dxmt/dxmt_context.cpp", "dxmt_context.cpp"),
                encoding="utf-8",
            )
            ap = subprocess.run(
                ["git", "apply", str(sub_patch)], cwd=td, capture_output=True, text=True
            )
            check("0010 applies cleanly to baseline dxmt_context.cpp", ap.returncode == 0)
            if ap.returncode != 0:
                print(ap.stderr)
                return 1
        else:
            check("patched dxmt_context.cpp present", SRC_CPP.is_file())
            work_cpp.write_text(SRC_CPP.read_text(encoding="utf-8"), encoding="utf-8")

        prod_slice = extract_production_slice(work_cpp.read_text(encoding="utf-8"))

        harness = td / "test_clear_discard.cpp"
        harness.write_text(
            r"""
#include <algorithm>
#include <array>
#include <atomic>
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <iterator>
#include <memory>
#include <string>
#include <utility>
#include <vector>

namespace dxmt {

namespace env {
static std::string getEnvVar(const char *name) {
  const char *v = std::getenv(name);
  return v ? std::string(v) : std::string();
}
} // namespace env

namespace str {
template <typename T>
static std::string format(const char *prefix, T val) {
  return std::string(prefix) + std::to_string(val);
}
} // namespace str

namespace Logger {
static void info(const std::string &) {}
static void warn(const std::string &) {}
template <typename... Args>
static void warn(Args &&...) {}
} // namespace Logger

enum WMTLoadAction { WMTLoadActionDontCare = 0, WMTLoadActionLoad = 1, WMTLoadActionClear = 2 };
enum WMTStoreAction { WMTStoreActionDontCare = 0, WMTStoreActionStore = 1, WMTStoreActionStoreAndMultisampleResolve = 2 };
struct WMTClearColor { double r = 0, g = 0, b = 0, a = 0; };
struct WMTScissorRect { uint32_t x = 0, y = 0, w = 0, h = 0; };
struct WMTOrigin { uint32_t x = 0, y = 0, z = 0; };
struct WMTSize { uint32_t width = 0, height = 0, depth = 0; };
namespace WMT {
struct Buffer { uint64_t id = 1; bool operator==(const Buffer &o) const = default; };
struct RenderPipelineState {};
} // namespace WMT

enum DXMT_ENCODER_LIST_OP {
  DXMT_ENCODER_LIST_OP_SWAP = 0,
  DXMT_ENCODER_LIST_OP_SYNCHRONIZE = 1,
};

struct TextureViewRef;
struct TextureAllocation {
  int depkey = 0;
  int descriptor_dummy = 0;
  struct Desc {
    int pixelFormat(int) const { return 0; }
    int checkViewUseFormat(int k, int) const { return k; }
    inline TextureViewRef view(int k, TextureAllocation *a) const;
  } *descriptor = nullptr;
};

struct TextureViewRef {
  int id = 0;
  int key = 0;
  TextureAllocation *allocation = nullptr;
  explicit operator bool() const { return id != 0; }
  bool operator==(const TextureViewRef &o) const = default;
  TextureViewRef *operator->() { return this; }
  const TextureViewRef *operator->() const { return this; }
};

inline TextureViewRef TextureAllocation::Desc::view(int k, TextureAllocation *a) const {
  return TextureViewRef{k, k, a};
}

struct DepSet {
  uint64_t mask = 0;
  void add(int k) { if (k > 0 && k < 64) mask |= (1ull << k); }
  void merge(const DepSet &o) { mask |= o.mask; }
  bool isDisjointWith(const DepSet &o) const { return (mask & o.mask) == 0; }
};

enum class EncoderType { Null, Render, Clear, Resolve, SignalEvent, WaitForEvent };

struct EncoderData {
  EncoderType type = EncoderType::Null;
  EncoderData *next = nullptr;
  uint64_t id = 0;
  DepSet buf_read, buf_write, tex_read, tex_write;
};

struct RenderEncoderColorAttachmentData {
  TextureViewRef attachment{};
  WMTLoadAction load_action = WMTLoadActionLoad;
  WMTStoreAction store_action = WMTStoreActionStore;
  uint16_t level = 0, slice = 0;
  uint32_t depth_plane = 0;
  WMTClearColor clear_color{};
  TextureViewRef resolve_attachment{};
};

struct RenderEncoderDepthAttachmentData {
  TextureViewRef attachment{};
  WMTLoadAction load_action = WMTLoadActionLoad;
  WMTStoreAction store_action = WMTStoreActionStore;
  uint16_t level = 0, slice = 0;
  uint32_t depth_plane = 0;
  float clear_depth = 0.0f;
};

struct RenderEncoderStencilAttachmentData {
  TextureViewRef attachment{};
  WMTLoadAction load_action = WMTLoadActionLoad;
  WMTStoreAction store_action = WMTStoreActionStore;
  uint16_t level = 0, slice = 0;
  uint32_t depth_plane = 0;
  uint8_t clear_stencil = 0;
};

struct wmtcmd_base {
  struct Next {
    wmtcmd_base *p = nullptr;
    void set(wmtcmd_base *v) { p = v; }
    wmtcmd_base *get() const { return p; }
  } next;
};
struct wmtcmd_render_nop : wmtcmd_base {};

struct RenderEncoderData : EncoderData {
  std::array<RenderEncoderColorAttachmentData, 8> colors{};
  RenderEncoderDepthAttachmentData depth{};
  RenderEncoderStencilAttachmentData stencil{};
  uint16_t render_target_array_length = 1;
  uint32_t render_target_height = 0, render_target_width = 0;
  std::vector<int> gs_arg_marshal_tasks, ts_arg_marshal_tasks;
  wmtcmd_render_nop cmd_head{};
  wmtcmd_base *cmd_tail = &cmd_head;
  WMT::Buffer allocated_argbuf{};
  uint8_t dsv_planar_flags = 0, dsv_readonly_flags = 0, render_target_count = 1;
  bool use_visibility_result = false, use_tessellation = false, use_geometry = false;
  ~RenderEncoderData() = default;
};

struct ClearEncoderData : EncoderData {
  WMTClearColor color{};
  std::pair<float, uint8_t> depth_stencil{};
  TextureViewRef attachment{};
  unsigned clear_dsv = 0, array_length = 1, width = 0, height = 0;
  ~ClearEncoderData() = default;
};

struct ResolveEncoderData : EncoderData {
  TextureViewRef src{}, dst{};
  ~ResolveEncoderData() = default;
};

struct FrameStats {
  uint32_t clear_pass_optimized = 0;
  uint32_t resolve_pass_optimized = 0;
  uint32_t render_pass_optimized = 0;
};

struct ArgumentEncodingContext {
  FrameStats stats;
  FrameStats &currentFrameStatistics() { return stats; }
  DXMT_ENCODER_LIST_OP checkEncoderRelation(EncoderData *former, EncoderData *latter);
  bool hasDataDependency(EncoderData *latter, EncoderData *former);
  bool isEncoderSignatureMatched(RenderEncoderData *r0, RenderEncoderData *r1);
  RenderEncoderColorAttachmentData *isClearColorSignatureMatched(ClearEncoderData *clear, RenderEncoderData *render);
  RenderEncoderDepthAttachmentData *isClearDepthSignatureMatched(ClearEncoderData *clear, RenderEncoderData *render);
  RenderEncoderStencilAttachmentData *isClearStencilSignatureMatched(ClearEncoderData *clear, RenderEncoderData *render);
  struct ResolveSignatureMatchResult { RenderEncoderColorAttachmentData *src = nullptr; TextureViewRef dst{}; };
  ResolveSignatureMatchResult isResolveSignatureMatched(RenderEncoderData *render, ResolveEncoderData *resolve);

  void runFlushLoop(std::vector<EncoderData *> &encoders) {
    unsigned encoder_count = (unsigned)encoders.size();
    if (encoder_count > 1) {
      for (unsigned j = encoder_count - 2; j != ~0u; j--) {
        if (encoders[j]->type == EncoderType::Null)
          continue;
        for (unsigned i = j + 1; i < std::min(encoder_count, j + 64u); i++) {
          if (encoders[i]->type == EncoderType::Null)
            continue;
          if (checkEncoderRelation(encoders[j], encoders[i]) == DXMT_ENCODER_LIST_OP_SYNCHRONIZE)
            break;
        }
      }
    }
  }
};

"""
            + prod_slice
            + r"""
} // namespace dxmt

using namespace dxmt;

template <typename T>
struct ArenaObj {
  alignas(T) std::byte storage[sizeof(T)];
  T *ptr;
  ArenaObj(const T &val) : ptr(new (storage) T(val)) {}
  ~ArenaObj() {
    if (ptr->type != EncoderType::Null)
      ptr->~T();
  }
  T *operator->() { return ptr; }
  operator T *() { return ptr; }
};

static TextureViewRef makeTex(int id, TextureAllocation *alloc) {
  return TextureViewRef{id, id, alloc};
}

static RenderEncoderData makeRender(uint64_t id, uint32_t w, uint32_t h,
                                    TextureViewRef rt, TextureViewRef ds,
                                    WMTLoadAction rtLoad = WMTLoadActionLoad,
                                    WMTLoadAction dLoad = WMTLoadActionLoad,
                                    WMTLoadAction sLoad = WMTLoadActionLoad,
                                    uint8_t dsvPlanar = 0) {
  RenderEncoderData r;
  r.type = EncoderType::Render;
  r.id = id;
  r.render_target_width = w;
  r.render_target_height = h;
  r.render_target_array_length = 1;
  r.render_target_count = rt ? 1 : 0;
  if (rt) {
    r.colors[0].attachment = rt;
    r.colors[0].load_action = rtLoad;
    r.colors[0].store_action = WMTStoreActionStore;
    r.tex_write.add(rt.allocation->depkey);
  }
  if (ds) {
    r.dsv_planar_flags = dsvPlanar ? dsvPlanar : 1;
    if (r.dsv_planar_flags & 1) {
      r.depth.attachment = ds;
      r.depth.load_action = dLoad;
      r.depth.store_action = WMTStoreActionStore;
    }
    if (r.dsv_planar_flags & 2) {
      r.stencil.attachment = ds;
      r.stencil.load_action = sLoad;
      r.stencil.store_action = WMTStoreActionStore;
    }
    r.tex_write.add(ds.allocation->depkey);
  }
  return r;
}

static ClearEncoderData makeClear(uint64_t id, uint32_t w, uint32_t h, TextureViewRef tex, unsigned dsv = 0) {
  ClearEncoderData c;
  c.type = EncoderType::Clear;
  c.id = id;
  c.clear_dsv = dsv;
  c.array_length = 1;
  c.width = w;
  c.height = h;
  c.attachment = tex;
  c.tex_write.add(tex.allocation->depkey);
  return c;
}

int main(int argc, char **argv) {
  bool expectDisabled = (argc > 1 && std::string(argv[1]) == "disabled");

  TextureAllocation allocA{1}, allocD{2}, allocB{3};
  TextureViewRef rtA = makeTex(1, &allocA);
  TextureViewRef dsD = makeTex(2, &allocD);
  TextureViewRef rtB = makeTex(3, &allocB);

  // Test 1: Render0(RT_A, Depth) -> Clear1_color(RT_A) -> Clear2_depth(dsD) -> Render3(RT_A, Depth)
  {
    ArgumentEncodingContext ctx;
    ArenaObj<RenderEncoderData> r0(makeRender(1, 2420, 1668, rtA, dsD));
    ArenaObj<ClearEncoderData> c1(makeClear(2, 2420, 1668, rtA, 0));
    ArenaObj<ClearEncoderData> c2(makeClear(3, 2420, 1668, dsD, 1));
    ArenaObj<RenderEncoderData> r3(makeRender(4, 2420, 1668, rtA, dsD));
    r3->allocated_argbuf.id = 2; // different argbuf so render passes don't merge before testing clear-discard
    std::vector<EncoderData *> list = {r0, c1, c2, r3};
    ctx.runFlushLoop(list);
    assert(c1->type == EncoderType::Null);
    assert(c2->type == EncoderType::Null);
    assert(r3->colors[0].load_action == WMTLoadActionClear);
    assert(r3->depth.load_action == WMTLoadActionClear);
    if (expectDisabled) {
      assert(r0->colors[0].store_action == WMTStoreActionStore);
      assert(r0->depth.store_action == WMTStoreActionStore);
    } else {
      assert(r0->colors[0].store_action == WMTStoreActionDontCare);
      assert(r0->depth.store_action == WMTStoreActionDontCare);
    }
  }

  // Test 2: Render0(RT_A) -> Render1(reads RT_A) -> Clear2(RT_A) -> Render3(RT_A)
  {
    ArgumentEncodingContext ctx;
    ArenaObj<RenderEncoderData> r0(makeRender(1, 2420, 1668, rtA, {}));
    ArenaObj<RenderEncoderData> r1(makeRender(2, 2420, 1668, rtB, {}));
    r1->tex_read.add(allocA.depkey);
    ArenaObj<ClearEncoderData> c2(makeClear(3, 2420, 1668, rtA, 0));
    ArenaObj<RenderEncoderData> r3(makeRender(4, 2420, 1668, rtA, {}));
    std::vector<EncoderData *> list = {r0, r1, c2, r3};
    ctx.runFlushLoop(list);
    assert(c2->type == EncoderType::Null);
    assert(r3->colors[0].load_action == WMTLoadActionClear);
    assert(r0->colors[0].store_action == WMTStoreActionStore); // dep stops scan!
  }

  // Test 3: Render0(Depth+Stencil) -> Clear1(Depth only) -> Render2(Depth+Stencil)
  {
    ArgumentEncodingContext ctx;
    ArenaObj<RenderEncoderData> r0(makeRender(1, 2420, 1668, rtA, dsD, WMTLoadActionLoad, WMTLoadActionLoad, WMTLoadActionLoad, 3));
    ArenaObj<ClearEncoderData> c1(makeClear(2, 2420, 1668, dsD, 1));
    ArenaObj<RenderEncoderData> r2(makeRender(3, 2420, 1668, rtB, dsD, WMTLoadActionLoad, WMTLoadActionLoad, WMTLoadActionLoad, 3));
    std::vector<EncoderData *> list = {r0, c1, r2};
    ctx.runFlushLoop(list);
    assert(c1->type == EncoderType::Null);
    assert(r2->depth.load_action == WMTLoadActionClear);
    assert(r2->stencil.load_action == WMTLoadActionLoad);
    assert(r0->stencil.store_action == WMTStoreActionStore);
    if (!expectDisabled)
      assert(r0->depth.store_action == WMTStoreActionDontCare);
  }

  // Test 4: Mismatched dimensions or resolve_attachment keeps Store
  {
    ArgumentEncodingContext ctx;
    ArenaObj<RenderEncoderData> r0(makeRender(1, 1280, 720, rtA, {}));
    ArenaObj<ClearEncoderData> c1(makeClear(2, 2420, 1668, rtA, 0));
    ArenaObj<RenderEncoderData> r2(makeRender(3, 2420, 1668, rtA, {}));
    std::vector<EncoderData *> list = {r0, c1, r2};
    ctx.runFlushLoop(list);
    assert(r0->colors[0].store_action == WMTStoreActionStore);

    ArenaObj<RenderEncoderData> r0_res(makeRender(4, 2420, 1668, rtA, {}));
    r0_res->colors[0].resolve_attachment = rtB;
    ArenaObj<ClearEncoderData> c1_res(makeClear(5, 2420, 1668, rtA, 0));
    ArenaObj<RenderEncoderData> r2_res(makeRender(6, 2420, 1668, rtA, {}));
    std::vector<EncoderData *> list2 = {r0_res, c1_res, r2_res};
    ctx.runFlushLoop(list2);
    assert(r0_res->colors[0].store_action == WMTStoreActionStore);
  }

  // Test 5: Direct Render0(RT_A) -> Clear1(RT_A) (e.g. unfolded clear at end)
  {
    ArgumentEncodingContext ctx;
    ArenaObj<RenderEncoderData> r0(makeRender(1, 2420, 1668, rtA, {}));
    ArenaObj<ClearEncoderData> c1(makeClear(2, 2420, 1668, rtA, 0));
    std::vector<EncoderData *> list = {r0, c1};
    ctx.runFlushLoop(list);
    if (expectDisabled)
      assert(r0->colors[0].store_action == WMTStoreActionStore);
    else
      assert(r0->colors[0].store_action == WMTStoreActionDontCare);
  }

  std::printf("dxmt clear-discard-store harness OK (%s)\n", expectDisabled ? "disabled" : "default-on");
  return 0;
}
""",
            encoding="utf-8",
        )

        cxx = shutil.which("clang++") or shutil.which("c++")
        assert cxx, "clang++ required"
        exe = td / "test_clear_discard"
        b = subprocess.run(
            [cxx, "-std=c++20", "-O2", "-Wall", "-Werror", "-Wno-unused-function",
             str(harness), "-o", str(exe)],
            capture_output=True,
            text=True,
        )
        check("harness compiles cleanly with -Wall -Werror", b.returncode == 0)
        if b.returncode != 0:
            print(b.stderr)
            return 1

        env_on = os.environ.copy()
        env_on.pop("DXMT_CLEAR_DISCARD_STORE", None)
        r_on = subprocess.run([str(exe)], env=env_on, capture_output=True, text=True)
        check("default-on Render->Clear(folded)->Render + direct Clear checks pass", r_on.returncode == 0)
        if r_on.returncode == 0:
            print("  " + r_on.stdout.strip())
        else:
            print(r_on.stderr)

        env_off = os.environ.copy()
        env_off["DXMT_CLEAR_DISCARD_STORE"] = "0"
        r_off = subprocess.run([str(exe), "disabled"], env=env_off, capture_output=True, text=True)
        check("DXMT_CLEAR_DISCARD_STORE=0 disables dead-store discard cleanly", r_off.returncode == 0)
        if r_off.returncode == 0:
            print("  " + r_off.stdout.strip())
        else:
            print(r_off.stderr)

    print("PASS: dxmt-clear-discard-store" if ok else "FAILED: dxmt-clear-discard-store")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
