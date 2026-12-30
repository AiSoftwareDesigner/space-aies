# Kernel & Userspace Source Audit Checklist (`code-explainer-3d`)

Before generating or updating any 3D visualization, extract a real local **AST Code-Graph** (`scripts/build_codegraph_template.py` via `libclang` / Tree-sitter / Graphify) and verify **every** business pipeline, `originKind`, call edge, `.so` hop, struct field, major/minor constant, and line number directly from local code—never from memory or visual layout habits.

---

## 0. Domain Business Completeness & Cross-Tab AST Truth (Bottom-Line Gate)

- [ ] **Unique Business Logic Covered (Not Just OS Glue)**: Explicitly verify that the target repo's core business workflows (beyond char-dev registration or file parsing) are modeled cleanly in dedicated 3D tabs matching human curiosity order.
- [ ] **Cross-Tab Single-Truth Consistency (`Tab 1..N` == `Per-File Workbench`)**: Confirm NO contradiction exists between high-level Panorama Tabs and Tab 7 (e.g., if Tab 1 says a module boots via `module_init` / `platform_driver.probe`, Tab 7 MUST show `kernel_initcall` / `kernel_bus_probe` and NEVER a fake App caller).
- [ ] **AST Code-Graph Generated First Across Repo + Sibling `packages/`**: Extract function `line..endLine`, `callees`, `callers` (including `#define` wrappers and indirect struct callbacks), `file_operations`/`platform_driver`/`miscdevice`/`proc_ops` tables, and `module_init`/`subsys_initcall`/`module_platform_driver`/`request_irq` macros into `codegraph.json`.
- [ ] **Strict 6-Way `originKind` Gating (`Zero Fake App / .so`)**:
  - `kernel_initcall` (`module_init`/`subsys_initcall`/`module_exit`) -> `do_one_initcall()` / `insmod` / `rmmod` ONLY (`0` App, `0` `.so`).
  - `kernel_bus_probe` (`platform_driver.probe`/`.remove`/PM) -> DTS + `really_probe()` ONLY (`0` App, VFS stops at `dentry+inode`, `struct file = NULL`).
  - `kernel_irq` (`devm_request_irq`/`request_irq`) -> Hardware IRQ controller -> `handle_irq_event()` ONLY (`0` App).
  - `kernel_internal` / `standalone` -> AST-verified kernel/kthread/internal callers ONLY, or explicit `[0 AST callers]` (`0` App, `0` `.so`).
  - `userspace_to_kernel` -> ONLY when real userspace callers execute `open`/`ioctl`/`mmap`/`read` into `file_operations`/`proc_ops`.
  - `userspace_sdk_chain` -> Zone 1 renders `theme: 'sdk'` (`SDK/源码调用树`, NEVER `"内核调用树"`); for direct procfs/sysfs reads (`cat /proc/*`), set `hasSoChain: false`; mount `VfsTripleMatrix3D`/`CdevMapProbesRack3D`/`AnonInodesFops3D` ONLY on beats whose AST path genuinely triggers a syscall.
- [ ] **Cross-Project `.so -> .so` & Beat-Order Fidelity**: Derive exact shared-library filenames (`CMakeLists.txt` `OUTPUT_NAME`) and direct call hops (`target_link_libraries` + C/C++ `CALL_EXPR`); follow true in-function control-flow order (`entry -> callee -> return`), separate `direct` calls vs `callback` registration vs `sibling` APIs (NEVER draw synthetic `A -> B` arrows between two independent sibling calls), and never claim unsupported `fops` (like `.mmap` when none is registered).
- [ ] **Execution Spine & In-Situ Semantic Labels Intact**: Confirm the causal execution tree stays mounted alongside state models and every rendered 3D object/branch carries an explicit readable identity+role label (no bare unlabeled geometry).

---

## 1. Build Provenance & Subsystem Registration Order

- [ ] **Active Config & `Makefile` Link Inventory**: Read real `Makefile` + `Kconfig` (`default y`, `select`) + active `defconfig` / `CMakeLists.txt` + `git diff` to separate **compiled `.o` Targets** (`built-in.a` / `vmlinux` / `.ko` / `.so`, colored by `upstream` / `modified` / `added` provenance) from **uncompiled sibling `.c`/`.cpp` files** on disk (grayed with disabled `CONFIG_*` reason).
- [ ] **Initcall & Link Order**: Verify subdir `Makefile` object order and initcall levels (`subsys_initcall` -> `fs_initcall` -> `device_initcall` -> `module_init`) for minor/index determinism.
- [ ] **Allocation vs Publication Order & Reverse Teardown**: Trace exact line sequence (e.g., region reserve before `class_create`; `xa_alloc`/`cdev_init`/`cdev_add` before `device_create`/`list_add`; reverse cleanup on `remove`/`exit`).

---

## 2. Character Devices (`cdev_map`), VFS & Pseudo-FS Boundaries

Verify directly in kernel headers & VFS source (`fs/char_dev.c`, `drivers/base/map.c`, `include/uapi/linux/major.h`):
- [ ] **Hash Buckets & Dynamic Major Ranges**: Verify `CHRDEV_MAJOR_HASH_SIZE` (`255`, bucket `MAJOR(dev) % 255`), dynamic scan (`254` down to `234`), `255` (`RESERVED`), and extended range (`511..384`).
- [ ] **Shared Multi-Minor vs Per-Device Pillars**: Never confuse `register_chrdev()` (1 shared `cdev` across `0..255`, secondary dispatch in `.open` like `MEM_MAJOR 1`, `MISC_MAJOR 10`, `DRM_MAJOR 226`) with `register_chrdev_region()` / `alloc_chrdev_region()` + individual `cdev_add(..., 1)`.
- [ ] **Real `/dev` Nodes vs `anon_inodefs`**: Confirm whether exported runtime fds attach to `devtmpfs` (`device_add`) or an anonymous/pseudo mount (`alloc_anon_inode` + `alloc_file_pseudo`, never under `/dev`).
- [ ] **Runtime Constants & Cryptic Symbols Tagged**: Mark runtime-assigned dynamic majors, `i_ino`, or `misc->minor` explicitly `(动态例)` / `(扩展例)` / `(运行时示例)` and decode cryptic kernel structs (like `kobj_map`'s `struct probe`).

---

## 3. Software-Behavior Digital Twin Completeness (行为实造完整度自检 — 闭卷反推测试)

Never force a function into generic `VFS`/`cdev_map` containers alone if the C block allocates, pools, links, or registers additional runtime entities:

- [ ] **Memory & Buffer Allocations Visible in 3D**: Every `kzalloc`/`kmalloc`/`kcalloc`/`kvzalloc`/`kasprintf`/`alloc_pages`/`kfree` (including temporary stack/kdata copies) renders explicitly in `KernelObjectLedger3D` / `GenPoolMemory3D` on the exact beat it executes.
- [ ] **Pools, Scatterlists & Containers Modeled Explicitly**: Every `gen_pool_create`/`add`/`alloc`/`free`, `cma_alloc`, `sg_alloc_table` + `scatterlist[]`, `XArray` (`xa_alloc`/`xa_store`/`xa_erase`), `list_head` (`list_add*`/`list_del`), `kref`, and lock/sync (`mutex_lock`, `dma_resv_init`) appears via `GenPoolMemory3D` / `XArrayDispatchRack3D` / `LinkedList1DStrip3D` / `KernelObjectLedger3D` (never hidden inside downstream `dma_heap_add`).
- [ ] **Directories, Files & Symlinks Exact Against Implementation (Single Shell Only)**: Verify true kernel paths created by underlying helpers (`umap_core.c` creates `/proc/umap/<mod>/*` + `/dev/umap`, NOT stale header comments `/proc/dma_buf/*`; `device_create` creates `/dev/*`, `/sys/devices/...`, `/sys/class/*` symlink, AND `/sys/dev/char/*` symlink) exclusively inside the **ONE `LiveKernelStateShell3D`** monitor (plus `DevtmpfsWoodTree3D`/`VfsTripleMatrix3D` solely for kernel-internal `devtmpfsd`/`dentry+inode` mechanics — **NEVER mount `ProcSysFsTree3D`**).
- [ ] **Closed-Book Litmus Test**: Mentally hide the right-hand source code panel on setup/alloc/init beats (`carveout_heap_setup`, `dma_buf_init_procfs`, `system_heap_allocate`, `dma_heap_add`) and confirm an engineer can identify every created pool, buffer, directory, file, link, and refcount purely from the 3D scene + live parameter/artifact bar.

---

## 4. Macro Dataflow-Role Topology Audit (`M17: DataflowRoleTopology3D`)

When generating a high-level dataflow-oriented architecture view (standalone `*_graph_3d.html` or `Tab 0` Architecture Panorama, modeled after [components_graph_3d.html](/home/ubuntu/examplecorp/test/packages/components/doc/components_graph_3d.html)):

- [ ] **Outside vs Inside Boundary Provenance**: Verify which input sources/reference readers sit **outside** the engine/graph boundary (`Zone 0`, `ref_source_wrap`) with 0 upstream pool vs inside `BuildGraph`/`Group[i]`.
- [ ] **Every Topological Variant & Degenerate Special Case Covered**: Include every distinct pipeline variant produced by config/compile switches—especially multi-group cascades (`Group[0] -> Group[1]`), shared 1:N fan-out vs 1:1 direct pipelines, and **0-Worker / 0-Pool bypass paths** (`noop_empty`), so readers never assume one fixed topology fits all modes.
- [ ] **Connector / Glue Role Semantics Exhaustive**: Explicitly document every `SourceKind` / routing mode on clickable pills & plaques (e.g., `FromProducerPool` 1:1 vs 1:N Fetch+broadcast, `FromExistingPool` cross-group pump+skip flag, `FromFilePath` zero-pool 1:1 restriction) so the labels + truth box explain **why** upstream pools or recorders exist.
- [ ] **Worker-to-Pool Ownership Causal Lock**: Verify every `QueuePool` (`1×5` tray) traces directly to the exact `Worker` class that allocates/owns it (e.g. `PacketRecorder -> PACKET_VIDEO`, `DecodeWorker -> DECODE_PRIMARY`, `EncodeWorker -> ENCODE_OUTPUT`), never mislabeling a packet pool as a decoded frame pool.
- [ ] **Zero-Code-Wall Canvas + Verified Click Provenance**: Keep raw code listings off the 3D stage; wire every 3D glyph, floating label, and left taxonomy pill to verified `file:line` + C++ class details in the Right Inspector.
