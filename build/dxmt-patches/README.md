# Madeira's DXMT patches

Changes to DXMT (the `dxmt` submodule) that live in this repository until
they are in DXMT's own repository. `apply.sh` applies them, in file-name
order, to the `dxmt` working tree before `build/dxmt-ios/build.sh` (the
native Direct3D 9 frontend in `libdxmt_combined.a`),
`build/wine-i386/build.sh` (the 32-bit DLLs) and
`build/windows-runtime/build.sh` (the 64-bit DLLs) build DXMT; it skips a
patch that is already applied, and `apply.sh --revert` takes them out. The
`dxmt` submodule pin does not change.

| Patch | What it fixes |
|---|---|
| `0001-d3d9-index-range-per-draw.patch` | A 32-bit Direct3D 9 indexed draw copies only the index bytes it reads, instead of the whole index buffer before every draw after a lock (Call of Duty: Black Ops drew at 2 to 20 FPS). `env.MADEIRA_D3D9_INDEX_RANGE = 0` goes back to the whole copy. Checked by `tests/host/check-d3d9-index-range.py` |
| `0002-dxmt-dynamic-keep-default.patch` | Defaults `DXMT_DYN_KEEP` to `2048` and `DXMT_DYN_KEEP_KB` to `16384` (up to 256× 64 KB or 2048× <=8 KB buffers) instead of `0`, so hot dynamic constant/vertex buffers retain retired `MTLBuffer` names instead of trimming to 64 and walking the full FIFO every allocate. `env.DXMT_DYN_KEEP = 0` goes back to the 64-entry trim and O(depth) census walk. Checked by `tests/host/check-dxmt-dyn-keep.py` |
| `0003-winemetal-heap-untracked.patch` | `madeira.cfg` `heap-untracked = 1` sets `MTLResourceHazardTrackingModeUntracked` on placement heaps. |
| `0004-winemetal-framegen-live.patch` | Live MetalFX frame-generation controls, GPU busy guard (`env.MADEIRA_FRAMEGEN_GPU_GUARD`), measurement toggle, and status/session reset (`madeira_fgl_*`) in `winemetal_unix.c`. |
| `0005-winemetal-present-fx.patch` | Native MetalFX upscaling on presentation (`env.MADEIRA_PRESENT_FX`, `env.MADEIRA_PFX_UPSCALE`, `MadeiraCtl` op 30, `madeira_pfx_*`) in `winemetal_unix.c`. |
| `0006-winemetal-lsfg-pacing.patch` | Frame pacing synchronization (`madeira_lsfg_set_shown`) in `winemetal_unix.c` for Lossless Scaling frame generation. |
| `0007-winemetal-vt-interp.patch` | Opt-in Apple VideoToolbox low-latency frame interpolation (`env.MADEIRA_VT_INTERP`, `madeira_vti_*`) on iOS 26+ in `winemetal_unix.c`. |
| `0008-dxmt-lsfg-d3d11-bridge.patch` | Opt-in Lossless Scaling frame generation passes (`d3d11_lsfg.hpp`, `d3d11_swapchain.cpp`) and Direct3D 12 compute bridge (`d3d11_lsfg_bridge.cpp`, `d3d11_fence.*`, `d3d11.def`, `meson.build`) active only when `MADEIRA_LSFG_CTL` / `MADEIRA_LSFG` is set. |
| `0009-airconv-tessellation-metal-atomic.patch` | Uses standard `atomic_fetch_add_explicit((threadgroup atomic_int *)out_count, ...)` in `src/airconv/shaders/air_tessellation.metal` for Xcode 27.2+ Metal toolchain compatibility (emits identical `@air.atomic.local.add.s.i32`). |
| `0010-dxmt-clear-discard-store-opt.patch` | Defaults `DXMT_CLEAR_DISCARD_STORE` on across all architectures (`=0` disables) and extends dead-store elimination (`WMTStoreActionDontCare`) across `Render -> Clear(folded) -> Render` boundaries for color, depth, and stencil. Checked by `tests/host/check-dxmt-clear-discard-store.py`. |
| `0011-dxmt-bc-diag-native-gate.patch` | Skips `BCCensusRecord`, `BCCensusRecordSRV`, `BCCensusRecordOp`, and periodic `[bc-stream]` logging (`BCStreamReport`) when Metal reports native `supportsBCTextureCompression` (set `DXMT_BC_DIAG=1` to re-enable on native-BC devices). Checked by `tests/host/check-dxmt-bc-diag-gate.py`. |
| `0012-dxmt-async-pso.patch` | Enables async non-blocking graphics PSO compilation (`DXMT_ASYNC_PSO`, default `1`; `=0` restores blocking): checks `TryGetPipeline()` on `MTLCompiledGraphicsPipeline`, `MTLCompiledGeometryPipeline`, and `MTLCompiledTessellationMeshPipeline` for rasterized draws without stream-output, skips draws whose PSO is still compiling on the worker pool via `RenderEncoderData::pso_valid` (`[async-pso]`), and keeps compute and stream-output passes synchronous. Checked by `tests/host/check-dxmt-async-pso.py`. |
| `0013-dxmt-event-query-spin-backoff.patch` | Adds escalating backoff (`EventState::StallYield` for 16 polls via `SwitchToThread`/yield, then `EventState::StallSleep` via `NtDelayExecution` 100 µs sleep) in `d3d11_query.hpp` + `d3d11_context_imm.cpp` after `kEventStallThreshold` (64) pending polls, forces `Flush()` once at `Stall` (and skips redundant mutex-taking `Flush()` when `!has_dirty_op_since_last_event && !promote_flush`). Default `DXMT_EVENT_QUERY_BACKOFF=1`; `=0` restores legacy behavior. Checked by `tests/host/check-dxmt-event-query-backoff.py`. |
| `0014-dxmt-ios-hdr.patch` | Enables native iOS HDR / EDR headroom (`UIScreen.potentialEDRHeadroom` / `currentEDRHeadroom`) and Display P3 vs sRGB gamut reporting in `_WMTGetDisplayDescription` / `_MetalLayer_getEDRValue` / `_WMTQueryDisplaySettingForLayer` (main-thread sampled on init and 250 ms throttled `dispatch_async` refresh), maps `WMTColorSpaceHDR_PQ` to `kCGColorSpaceExtendedLinearITUR_2020` on iOS with `DXMT_IOS_HDR_REF_NITS` (`100` nits default = `1.0×` current SDR white, avoiding BT.2408 203-nit dimming) and a smooth `75%..100%` `currentEDRHeadroom` highlight shoulder in `fs_present_quad` (`kPresentFCIndex_LinearEDROutput = 0x106`), promotes 10-bit packed formats (`RGB10A2Unorm` / `BGR10A2Unorm`) to `RGBA16Float` in DXMT's presenter only (never in `_MetalLayer_setProps`, which madeira-d3d12's blit present shares), and restores the SDR `1.0` stub with `env.DXMT_IOS_HDR = 0`. Checked by `tests/host/check-dxmt-ios-hdr.py`. |

A patch must apply on the current `dxmt` pin. When the pin moves, rebase the
patches onto it (or drop a patch the new pin already covers).
