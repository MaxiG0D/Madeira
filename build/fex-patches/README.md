# Madeira's FEX patches

Changes to FEX that Madeira needs and that live in this repository, not in
the FEX submodule's repository. `apply.sh` applies them, in file-name order,
to the FEX working tree before `build/fex-arm64ec/build.sh` and
`build/fex-wow64/build.sh` build `xtajit64.dll` and `xtajit.dll`; it skips a
patch that is already applied, and `apply.sh --revert` takes them out. The
FEX submodule pin does not change.

These patches are for Madeira only and are not to be sent to FEX-Emu.

| Patch | What it fixes |
|---|---|
| `0001-windows-ios-smc-traps-per-16k-host-page.patch` | Self-modifying-code write traps per 16 KB iOS host page, both modules (The Escapists 2, Project Zomboid) |
| `0002-windows-arm64ec-alias-direct-map-cache.patch` | O(1) direct-mapped alias table (`IosAliasDirect`) for `x64->EC` calls in `ExitFunctionECJit` / `ExitFunctionSuspendResumePoint` instead of 1-entry hint + linear scan |
| `0003-windows-arm64ec-alias-pool-direct-map.patch` | O(1) direct-mapped JIT-pool fast-out (`IosAliasPoolDirect`) for already-relocated COM/C++ vtable targets in `ExitFunctionECJit` / `ExitFunctionSuspendResumePoint`, `IosJitTranslate`, and `IosJitReverseTranslate` |
| `0004-windows-fex-section-skip.patch` | Skip FEX code invalidation on non-executable unmapped sections (default on; `MADEIRA_FEX_SECTION_SKIP=0` to disable; upstream `willfaust/FEX#40`) |
| `0005-windows-fex-callret-lean.patch` | Omit redundant suspend doorbell check on direct guest `CALL` return entry points (`MADEIRA_FEX_CALLRET_LEAN=1`, opt-in; Porthole 0143) |
| `0006-windows-fex-wpm-write-teb-stamp.patch` | Stamp exclusive `WritePriorityMutex` write-hold depth in `TEB+0x16f4` so wineserver real-suspend checks observe exclusive FEX locks |
| `0007-windows-fex-l1-xor-hash.patch` | XOR-fold upper guest RIP bits (`Address ^ (Address >> 17)`) into FEX L1 LookupCache index across C++ and ARM64 JIT/Dispatcher probes to avoid direct-mapped modulo-2MB aliasing misses |
| `0008-windows-fex-aligned-skip.patch` | Skip FEX code invalidation on non-executable `VirtualFree` / `MEM_DECOMMIT` ranges (`InvalidateAlignedInterval`, default on; `MADEIRA_FEX_ALIGNED_SKIP=0` disables) |
| `0009-windows-fex-l1-2way-and-lean-cb.patch` | 2-way set-associative 2MB L1 LookupCache (64K sets × 2 ways) across C++ and ARM64 JIT/Dispatcher probes, plus `MADEIRA_FEX_CB_DIAG=1` gating for `CompileBlock()` cross-core atomic counters |

A patch must apply on the current FEX pin. When the pin moves, rebase the
patches onto it (or drop a patch the new pin already covers).
