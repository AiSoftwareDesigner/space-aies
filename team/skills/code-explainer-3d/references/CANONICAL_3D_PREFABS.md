# Canonical Named 3D Model Library (`code-explainer-3d`)

> **Cross-Session Visual Grammar Continuity**
>
> Standardized, named **21 canonical 3D building blocks** shared across kernel drivers, firmware, runtime SDKs, middleware pipelines, and compilers. Whenever explaining a new codebase, **name and reuse these familiar visual shapes** (always carrying clear readable text labels) rather than inventing unfamiliar visual metaphors—while composing them freely to express **100% of the new codebase's unique business logic** and every runtime memory/allocator/filesystem/link creation step.
>
> Bundled drop-in modules under `../assets/`:
> - [`prefab_builders_kit.js`](../assets/prefab_builders_kit.js) (`ChronoCallTree3D`, `DevtmpfsWoodTree3D`, `VfsTripleMatrix3D`, `AnonInodesFops3D`, `CdevMapProbesRack3D`, `XArrayDispatchRack3D`, `LinkedList1DStrip3D`, `CrossLibLinkedList3D`, `LiveKernelStateShell3D`, `DataflowRoleTopology3D`, `ConcurrencyLockSwimlane3D`, `LifecycleStateMachine3D`, `makeEdgesBox`, `computeSafeShellBounds`)
> - [`dataflow_role_topology_3d.js`](../assets/dataflow_role_topology_3d.js) + [`dataflow_role_topology_data.example.js`](../assets/dataflow_role_topology_data.example.js) (`DataflowRoleTopology3D`, `ConcurrencyLockSwimlane3D`, `LifecycleStateMachine3D` — Macro Role Topology & Orthogonal Dimensions)
> - [`class_3d_template_lib.js`](../assets/class_3d_template_lib.js) (`CppClassDualSpaceTemplate3D` — Reusable Exterior Role + Hot-Plug Interface Crown + Double-Click Interior Pointer/Memory Choreography Engine)
> - [`tab5_structs_3d.js`](../assets/tab5_structs_3d.js) (`StructTower3D` + `Struct2ColCard3D`)
> - [`tab6_makefile_tree_3d.js`](../assets/tab6_makefile_tree_3d.js) + [`makefile_build_tree_data.example.js`](../assets/makefile_build_tree_data.example.js) (`MakefileBuildTree3D`)
> - [`tab7_workbench_3d.js`](../assets/tab7_workbench_3d.js) + [`tab7_workbench_data.example.js`](../assets/tab7_workbench_data.example.js) (`FileFunctionWorkbench3D`)

---

## Standard Named Model Registry (21 Building Blocks)

| # | Standard Model ID | 中文规范命名 | Structural Visual Grammar | Direct Reuse Source |
|---|---|---|---|---|
| **M1** | **`ChronoCallTree3D`** | **时序函数调用树模型** | Vertical trunk (`boot` amber / `kernel_trigger` emerald / `userspace` purple / `sdk` cyan) + ortho rungs + explicit AST `arrows` (`direct`/`dispatch`/`return`) | `prefab_builders_kit.js` → `createChronoCallTree3D`, `buildCanonicalChronoCallTree3D` |
| **M2** | **`DevtmpfsWoodTree3D`** | **`devtmpfs / DTS` 有机木树模型** | Hierarchical namespaces (`/dev/*`, DTS): bark trunk + `dentry` leaf plaques + `inode` spherical fruits | `prefab_builders_kit.js` → `buildMatureDevtmpfsWoodTree3D` |
| **M3** | **`VfsTripleMatrix3D`** | **正视 VFS 三列立体矩阵** | Upright 3-column grid (`dentry \| inode \| file->f_op`) with separated top ownership brackets + `EdgesGeometry` empty placeholders | `prefab_builders_kit.js` → `buildMatureVfsTripleMatrix3D` |
| **M4** | **`AnonInodesFops3D`** | **匿名 `anon_inodefs` 水晶阵** | Violet domain for pathless exported `fd`s (`dma_buf`, `epoll`, `eventfd`), spawning strictly on allocation/getfile beats | `prefab_builders_kit.js` → `buildMatureAnonInodes3D` |
| **M5** | **`CdevMapProbesRack3D`** | **`cdev_map->probes[255]` 映射机架** | Hash buckets: baseline anchors (`M1`, `M10`, `M226`), `shared` wide bars vs `perdev` discrete minor pillars, pre-registration `chrdevs[M]` box | `prefab_builders_kit.js` → `buildMatureCdevMapRack3D` |
| **M6** | **`XArrayDispatchRack3D`** | **`XArray` 双体分层 / 命令分发架** | Real kernel `struct xarray` MUST split into **(1) Top Struct box** (`spinlock_t xa_lock`, `gfp_t xa_flags`, `void __rcu *xa_head`) + **(2) Pointer arrow** (`*xa_head ->`) + **(3) Bottom `struct xa_node` array box** (`void __rcu *slots[64]`, banning fake `XA[i]`); non-XArray switch/cmd callers keep compact slot rack | `prefab_builders_kit.js` → `buildMatureXArrayRack3D` |
| **M7** | **`LinkedList1DStrip3D`** | **`1D` 双向链表 / 流水条带** | Slotted rail with cyan `next`, amber `prev`, under-rail loop, shifted insertion, and top counter/refcount cubes (plus vertical `CrossLibLinkedList3D` for `.so` chains) | `prefab_builders_kit.js` → `buildMatureLinkedList1D3D`, `buildCrossLibLinkedList3D` |
| **M8** | **`LiveKernelStateShell3D`** | **实时外部状态视图 (无命令行)** | Far-right green-capped monitor syncing `/dev`, `/sys`, `/proc`, queues, or registers **`+ / ~ / -`** diffs (**zero `$` CLI strings**) | `prefab_builders_kit.js` → `renderKernelStateShellHtml`, `computeSafeShellBounds` |
| **M9** | **`StructTower3D` + `Struct2ColCard3D`** | **结构体 3D 塔＋两列递归卡** | 3D brick tower synced to **2-col (`成员 \| 说明与值`) draggable & corner-resizable (`⤡`)** card expanding nested structs rightward | `../assets/tab5_structs_3d.js` |
| **M10** | **`MakefileBuildTree3D`** | **`Makefile` 折叠编译血统树** | Collapsible `▼/▶` directory `tree` contrasting compiled `.o -> binary/.ko/.so` (colored by `git diff` provenance) vs gray uncompiled siblings | `../assets/tab6_makefile_tree_3d.js` |
| **M11** | **`Cdev4StationModal3D`** | **`cdev` 四站式动态注册弹窗** | Secondary WebGL modal (`x=[-4.8, -1.6, 1.6, 4.8]`) stepping `dev_t` -> `fops` -> `probe` -> mini `devtmpfs` tree | `dma_heap_3d.html` (`#cdev-modal`) |
| **M12** | **`TimelineCodeBeatSync`** | **1:1 代码拍与相机避让同步器** | Pure `syncSceneToCodeBeat(step, beat)` + `Set<nodeId>` partial lighting + camera lift & `computeSafeShellBounds()` collision clamp | Reference pattern in `dma_heap_3d.html` |
| **M13** | **`FileFunctionWorkbench3D`** | **IDE 单文件速通 3D 工作台** | Explorer (`tree` + collapsible 1/2/3 accordion) + Complete AST Outline + full C source + **Origin-Gated Zone 0** + **Zone 1 AST Tree** + dynamic 4-Bay Zones 2–3 (`VFS`/`cdev`/`Anon`/`XA`/`List`/`Devtmpfs`/`GenPool`) + **ONE single `LiveKernelStateShell3D` (`/dev·/sys·/proc`)** + bottom `ActiveParamsRack3D` | `../assets/tab7_workbench_3d.js` + `../assets/tab7_workbench_data.example.js` |
| **M14** | **`GenPoolMemory3D`** | **物理内存池 / 页帧 / `sg_table` 3D 模型** | Behavioral archetype for allocators: DTS `reserved_mem` + `gen_pool` + chunk/bitmap voxels (`genpool`), Buddy `[8\|4\|0]` `sg_table->scatterlist[]` (`sgtable`), or CMA strips | Compose via `prefab_builders_kit.js` (`makeEdgesBox`, `makeOrthoBranch`) |
| **M15** | *(已废弃 `ProcSysFsTree3D`)* | *(已合并入唯一 Shell)* | **DEPRECATED / FORBIDDEN in Tab 7**: ALL `/dev`, `/sys`, `/proc`, and `debugfs` nodes (`class_create`, `proc_mkdir`, `umap`, `of_node`) MUST render solely inside the single **`LiveKernelStateShell3D`** monitor — NEVER mount a second FS tree bay alongside Shell | Superseded by `LiveKernelStateShell3D` (`M8`) |
| **M16** | **`KernelObjectLedger3D`** | **运行时软件实造物与内存台** | Behavioral archetype rendering `[MEM]`, `[POOL/DS]`, `[DIR/FILE/LINK]`, and `[HW/CB]` runtime allocations/mutations as clickable `+`/`~`/`⧗`/`-` 3D bricks | Compose via `prefab_builders_kit.js` (`makeEdgesBox`) |
| **M17** | **`DataflowRoleTopology3D`** | **数据流向导向角色拓扑架构图 (宏观顶层)** | Higher-tier macro abstraction decomposing a system into 6 domain roles (`ExternalSource`, `TopologyBoundary`, `Worker`, `QueuePool [1×N]`, `Connector`, `Comparator/Hub/Sink`) + optional `planes` split (`Control Plane vs Data Plane`) using iconic 3D glyphs, `-0.52 rad` welded front nameplates, SVG tethered labels, multi-topology variant tabs, orthogonal config matrices, zero-code-wall beats, and click-to-inspect source provenance | `../assets/dataflow_role_topology_3d.js` + `prefab_builders_kit.js` (`buildMatureDataflowRoleTopology3D`) |
| **M18** | **`ConcurrencyLockSwimlane3D`** | **并发线程泳道 × 锁序与屏障 3D 图** | Orthogonal Dimension A (`viewKind: 'concurrency'`): parallel thread/IRQ swimlane rails with left-aligned headers (`labelX = cx - width/2 - 1.2`), glowing `lock_gate` mutex/condvar/barrier barriers, and lock-order + wakeup pipes | `../assets/dataflow_role_topology_3d.js` + `prefab_builders_kit.js` (`buildMatureConcurrencyLockSwimlane3D`) |
| **M19** | **`LifecycleStateMachine3D`** | **实体生命周期状态机 × 所有权移交 3D 图** | Orthogonal Dimension B + E (`viewKind: 'lifecycle'`): octagonal `state_node` pedestals with `Owner:` custody plaques + happy, backpressure-retry (`pending_frames_`), and fault/EOF symmetric teardown transition arcs | `../assets/dataflow_role_topology_3d.js` + `prefab_builders_kit.js` (`buildMatureLifecycleStateMachine3D`) |
| **M20** | **`CppClassDualSpaceTemplate3D`** | **C++ 通用类模板双空间模型** | Single parameterized class engine (`createClass3DInstance`): **Exterior Role** (human-intuitive media/module icons + live right-panel params + front-facing tiered labeled **hot-plug crown** w/ swap & `.hpp`/`.json` import) <-> **Double-Click Interior** (attributes + method wall + pure pointer arrows for `open`/`seek` parabolic jump + low-long memory strip w/ stacked frame pictures + dashed external `weak_ptr<BufferPool>` dual-queue + user-customizable `@script` playback) | `../assets/class_3d_template_lib.js` + [`datasource_3d_template.html`](file:///home/ubuntu/examplecorp/test/packages/components/doc/datasource_3d_template.html) |
| **M21** | **`InterfaceNutPlug3D` (+ `OOPRelations3D`)** | **独立接口螺母接插件 × 继承/兄弟/流水线关系模型** | **Strict OOP Relation Grammar**: **Pure virtual interfaces (`I*`) use ONLY `T30` Hex-Nut Plugs** (independent shelf -> clone -> arc -> 1080° spin-lock into target class sockets -> unlock APIs; zero arrow residue once settled/unplugged; reserve `T31` B&W Father/Son roof sketches + gold rods strictly for real concrete base-to-derived inheritance — NEVER place pure virtual interfaces on `T31` Father chassis/rods!). Equal peer implementations (`FromFile` vs `FromBuffer`) stand at identical `Y` floor height with external `weak_ptr`/`FILE*` dotted cages outside; use abstract placeholders (`BaseClass`/`IExtensionApiA`) inside generic library templates vs target-dir `.hpp` names only on repo instantiations, and set `generateMipmaps = false` on plaques for zero subpixel blur | [`model_library_builders.js`](/home/ubuntu/examplecorp/test/model_library_builders.js) (`PREFABS`, `T30`, `T31`) + [model_library_3d.html](file:///home/ubuntu/examplecorp/test/model_library_3d.html?model=T30&view=single) |

---

## Multi-Model Composition Recipes (Question-Driven Architecture Templates)

Combine these standard recipes—extending or adding tabs whenever the target codebase has domain business logic outside generic OS scaffolding:

1. **Recipe A — Kernel Character Driver / Subsystem Panorama (`dma-heap`, `drm`, `v4l2`, accelerator drivers)**:
   - **Macro Dataflow Architecture (`Tab 0` or Companion)**: `DataflowRoleTopology3D` (Role-level flow from user/DMA/HW inputs through queues/dispatchers/comparators/sinks without code-line noise).
   - **Build & Origin**: `MakefileBuildTree3D` (dedicated Tab answering *"What compiles & what was customized?"*).
   - **Boot & Runtime Panorama**: `ChronoCallTree3D` + `VfsTripleMatrix3D` + `AnonInodesFops3D` + `CdevMapProbesRack3D` + `XArrayDispatchRack3D` + `LiveKernelStateShell3D` + `TimelineCodeBeatSync` + `Cdev4StationModal3D`.
   - **Business Data Structures / Queues / Scheduling**: `ChronoCallTree3D` + `LinkedList1DStrip3D` / `XArrayDispatchRack3D` + `LiveKernelStateShell3D`.
   - **SoC / Board Hardware Instances & Defects**: `ChronoCallTree3D` + `CdevMapProbesRack3D` + engine/resource racks.
   - **Micro Open/IOCTL Flow**: `ChronoCallTree3D` + `VfsTripleMatrix3D` + `CdevMapProbesRack3D` + `LiveKernelStateShell3D`.
   - **All Structs Recursive Anatomy**: `StructTower3D` + `Struct2ColCard3D`.
   - **Single-File Function Mastery**: `FileFunctionWorkbench3D`.
2. **Recipe B — Userspace SDK, Inference Graph, Compiler, or Multi-Library Pipeline**:
   - **Macro Dataflow Architecture (`Tab 0` / Primary Entry)**: `DataflowRoleTopology3D` (separating External Sources vs Graph Boundaries vs Workers vs `1×N` Pool Trays vs Connector Modes vs Comparators/Sinks across all build/CLI topologies).
   - **Before vs After / Fast vs Slow Architectural Flow**: paired `ChronoCallTree3D` (`Without-X` vs `With-X`) + hardware/backend `LinkedList1DStrip3D` + `LiveKernelStateShell3D`.
   - **Engine Dispatch / Memory Pool / Hazard Comparison**: domain engine grid + `CdevMapProbesRack3D` (board contention view) + `LiveKernelStateShell3D`.
   - **Cross-Boundary Syscall Trace**: `ChronoCallTree3D` -> `VfsTripleMatrix3D` -> `CdevMapProbesRack3D` -> `XArrayDispatchRack3D`.
   - **Build Provenance, Structs & Single-File Workbench**: `MakefileBuildTree3D`, `StructTower3D` + `Struct2ColCard3D`, `FileFunctionWorkbench3D`.
3. **Recipe C — Standalone Single-File Mastery Explainer**:
   - Primary **`FileFunctionWorkbench3D`** paired with `StructTower3D` + `MakefileBuildTree3D`.
4. **Recipe D — Standalone Macro Dataflow-Role Architecture Explainer (`*_graph_3d.html`, like `components_graph_3d.html`)**:
   - Primary **`DataflowRoleTopology3D`** (`dataflow_role_topology_3d.js` + `prefab_builders_kit.js`) covering all compiled topology variants, orthogonal parameter matrices, external-vs-internal boundaries, `Connector` / glue role taxonomy pills, `核心逻辑核对` Truth Box, and zero-code-wall business beats (`B1..Bn`) with click-to-inspect `file:line` provenance.
5. **Recipe E — Standalone C++ Class Extensible Role & Interior Memory Template (`datasource_3d_template.html` archetype)**:
   - Primary **`CppClassDualSpaceTemplate3D`** (`class_3d_template_lib.js`): use whenever designing or teaching a single extensible C++ class / abstract base role with pluggable interfaces and parameter-driven behavior—NEVER replace it with static 3-compartment UML text boxes or sprawling multi-tab suites. Keep exterior role iconography human-obvious, hot-plug interface pins labeled & swappable (`perArcRow = 5`), right-panel params live-synced, and interior space strictly faithful to pointer arrows, flat long memory + stacked frame pictures, and external `weak_ptr` dual-queue ownership.

---

## Core Engineering Invariants Across Models

### M1. `ChronoCallTree3D`
- Beat styling on `.label-3d.tree-row`: executed `.tree-done` (`#10b981`), current beat `.tree-active-now` + ` ★` (`#fde047`), unexecuted `.tree-pending` (`opacity >= 0.32`).
- Distinguish visual spine themes by verified origin: `kernel` (`#b45309`), `kernel_trigger` (`#059669`), `userspace` (`#7c3aed`), `sdk` (`#0284c7`).
- Every node MUST show a readable concise function/action label (no bare geometry).

### M2 & M3 & M4. `DevtmpfsWoodTree3D`, `VfsTripleMatrix3D`, `AnonInodesFops3D`
- Always frame placeholders with `EdgesGeometry` (`makeEdgesBox`), NEVER `wireframe: true` diagonal lines over text.
- Pre-registration `vfsS0Box` states explicitly what does not exist yet (`尚无 /dev/...`), switching strictly by beat execution.
- Anonymous pseudo-files (`anon_inodefs`, `dma_buf`) render as distinct violet octahedra separated from `/dev/*`, spawning strictly on/after allocation/getfile beats.

### M5 & M6 & M7. `CdevMapProbesRack3D`, `XArrayDispatchRack3D`, `LinkedList1DStrip3D`
- `cdev_map` separates continuous `shared` bars (`register_chrdev`) from discrete `perdev` minor pillars sharing one `&fops` cap (`alloc_chrdev_region` + `cdev_add`), with `chrdevs[M]` pre-reservation visible strictly between major reservation and first `cdev_add`.
- Real kernel `XArray` (`dma_heap_minors`, `carveout_phys_map`, `struct xarray`) MUST physically separate the top `struct xarray` variable box (`xa_lock`, `xa_flags`, `*xa_head`) from the lower `struct xa_node` array box (`void __rcu *slots[64]`) linked by an explicit `*xa_head ->` pointer arrow, using genuine `slots[i]` C syntax (never fake `XA[i]`).
- `LinkedList1DStrip3D` staggers slot label `dy` cleanly across adjacent cells and routes circular `TubeGeometry` loops clear of node cards.

### M8. `LiveKernelStateShell3D`
- Zero fake CLI commands (`$ tree`, `$ cat`). Render clean live state sections (`/dev/`, `/sys/`, `/proc/`, runtime queues) with `+` (`.t4-sh-add`), `~` (`.t4-sh-mod`), `-` (`.t4-sh-del`), and dimmed pre-state (`.t4-sh-dim`).
- Enforce `.t4-sh-line { white-space: pre-wrap; overflow-wrap: break-word; word-break: normal; }` (never `break-all`).

### M9 & M10 & M11 & M12. `Struct2ColCard3D`, `MakefileBuildTree3D`, `Cdev4StationModal3D`, `TimelineCodeBeatSync`
- `Struct2ColCard3D` lists **100% of verified struct members**, supports corner/edge resize + drag + expand toggle persisted across `rAF`, and expands nested struct/pointer fields recursively rightward.
- `MakefileBuildTree3D` derives folders & `.o -> target` tubes from real build manifests + active config + `git diff` provenance, keeping uncompiled siblings in muted gray (`0` link tubes).
- `TimelineCodeBeatSync` rebuilds scene visibility from pure beat state (`syncSceneToCodeBeat`), lights ONLY `new Set(beat.focusIds)`, and avoids code-overlay collision via `computeSafeShellBounds()`.

### M13. `FileFunctionWorkbench3D` (Single-File IDE 3D Workbench Contracts)
1. **VSCode Left Dual-Pane Browser**: Collapsible `▾/▸` + `⤢ 满列` flex-accordion (`Explorer -> Outline -> Mounts/Log`); recursive directory tree built from `FILES[*].path` (never a flat list); complete AST Outline showing true `callers` (`in_degree`) + `callees` (`out_degree`).
2. **AST Origin-Gated Zone 0 (Anti-Fabrication Rule)**:
   - **`kernel_initcall` / `kernel_bus_probe` / `kernel_irq` / `kernel_internal`**: ZERO Userspace App Tree, ZERO `.so` list; render emerald `KernelTriggerTree3D` (`theme: 'kernel_trigger'`, `trunkX = -35.8`) showing only verified kernel/HW triggers.
   - **`standalone` (`0` repo callers)**: Zone 0 empty; Zone 1 header notes `[0 AST callers]`.
   - **`userspace_to_kernel` / `userspace_sdk_chain` (verified callers)**: `UserspaceCallTree3D` (`trunkX = -44.6..-42.2`, `theme: 'userspace'`) + vertical `CrossLibLinkedList3D` (`cx = -29.8..-30.2`, when verified `.so` hops exist) -> Zone 1 `ChronoCallTree3D` (`trunkX = -24.2`, labeled `SDK/源码调用树` when userspace).
3. **Truthful AST `arcs` Only**: Build `ChronoCallTree3D` `arcs` strictly from verified `chain.arrows` — NEVER synthesize sequential `i -> i+1` edges between independent callbacks or fan-out siblings.
4. **Full Interactive Drag + 1:1 Shell Lock + Live Parameter Rack**: All labels, card headers, and 3D sub-groups support drag (`rebuildT7Pipes()` updates tubes live); `#t7-shell-card` and `#t7-live-params-card` project directly from their 3D mesh front faces without static viewport clamping; `ActiveParamsRack3D` stays visible by default on every beat; `dblclick` pins `#tooltip.pinned`.
5. **1:1 Full-Scale Cross-Tab Parity**: Mounted subsystems retain `scale = 1.0` and invariant Zone 2–4 coordinates (`VfsTripleMatrix3D`, `CdevMapProbesRack3D`, `AnonInodesFops3D` / `LinkedList1DStrip3D` / `DevtmpfsWoodTree3D`, `XArrayDispatchRack3D`, `LiveKernelStateShell3D`).

### M17. `DataflowRoleTopology3D` (Macro Dataflow-Oriented Role Architecture)
Distilled from [components_graph_3d.html](/home/ubuntu/examplecorp/test/packages/components/doc/components_graph_3d.html) via `../assets/dataflow_role_topology_3d.js` + `buildMatureDataflowRoleTopology3D`:
1. **Six Orthogonal Role Primitives**: Decompose the system along dataflow direction rather than call stacks:
   - `ExternalSource` (`Zone 0`, outside engine boundary; active vs dimmed unused source variants)
   - `TopologyBoundary` (`EdgesGeometry` cages separating external sources, core engine graphs, and cascaded sub-groups)
   - `Worker` (active processing roles — producer/transform/consumer — explicitly coupled to the Output Pool they allocate)
   - `QueuePool` (`buildDataflowPoolTray3D` — `1×5` horizontal tray with shape-typed tokens cycling `FILLING -> FILLED -> CONSUMED -> IDLE`)
   - `Connector` (`1:1`, `1:N`, cross-group `ExistingPool`, `FromFilePath` zero-pool — every routing mode & fanout constraint clearly stated on its plaques and taxonomy pills)
   - `Comparator / Hub / Sink` (balance scales, sliding-window queue rails, 0-worker/0-pool `noop_empty` cages, terminal display/save/NPU/preview sinks)
2. **Domain-Iconic Glyphs + Dual-Locked Nameplates**: Every role uses an unmistakable physical silhouette (`buildDataflowRoleGlyph3D`) + `-0.52 rad` tilted `CanvasTexture` front plaque (`addDataflowFrontNameplate`) + SVG leader-line `.node-label` (`--lbl-zoom` scaled + wheel forwarded).
3. **Multi-Topology Switcher × Config Matrices × Zero-Code-Wall Beats**: Top tabs switch across every topological graph variant (including multi-group cascades, `planes` Control-vs-Data Split, and 0-worker special cases); left matrix pills toggle driver/sink combinations; bottom beats (`B1..Bn`) step through business flow stages with live particles and spinning gears while `#truth-box` calls out counter-intuitive rules and Right Inspector reveals exact C++ class & `file:line` on click.

### M18. `ConcurrencyLockSwimlane3D` (Orthogonal Dimension A — Thread Swimlanes & Lock DAG)
- Invoked via `buildMatureConcurrencyLockSwimlane3D` (or `viewKind: 'concurrency'` in `dataflow_role_topology_3d.js`).
- Renders parallel thread/IRQ swimlane tracks (`z` lanes) with **left-aligned headers** (`labelX = cx - width * 0.5 - 1.2`) so lane badges never collide with nodes or lock gates along the lane, plus glowing `lock_gate` padlocks straddling shared queues/barriers (`BufferPool::mtx_`, `SyncBarrier::mtx_`) and dashed condvar wakeup arcs.

### M19. `LifecycleStateMachine3D` (Orthogonal Dimension B + E — Entity Ownership FSM & Fault Teardown)
- Invoked via `buildMatureLifecycleStateMachine3D` (or `viewKind: 'lifecycle'` in `dataflow_role_topology_3d.js`).
- Renders octagonal `state_node` pedestals with explicit `Owner:` custody plaques (`Pool -> Producer -> SyncCoordinator -> Pool -> Sink`) and color-coded transition arcs: happy path (cyan/emerald), backpressure/PTS-mismatch retry (amber), and EOF/error symmetric teardown back to `IDLE` (rose dashed).

### M20. `CppClassDualSpaceTemplate3D` (Single-Class Exterior Role + Double-Click Interior Pointer/Memory Choreography)
- Invoked via `Class3DTemplateLib.createClass3DInstance()` in [`../assets/class_3d_template_lib.js`](../assets/class_3d_template_lib.js), modeled on [datasource_3d_template.html](file:///home/ubuntu/examplecorp/test/packages/components/doc/datasource_3d_template.html).
- **Exterior Role Layer**: Human-recognizable mode icons (`[▶]` filmstrip + depth stack for Video, mountain/sun photo card for Image, expanding signal arcs + red `● LIVE` for RTSP, carousel ring for BufferPool), front-facing tiered labeled **hot-plug interface crown** (`perArcRow = 5`, individual plug/unplug/delete, whole-interface swap, `.hpp`/`.json` import), and live auto-syncing parameter panel resizing capacity meter, red `max_frames_` cutoff gate, and violet `loop_count_` arch immediately.
- **Double-Click Interior Layer**: Displays live `Member Attributes`, 5-column clickable method rack, pure 3D pointer needle (`buildPointerArrow3D` extending/retracting `open_ptr` between `nullptr` and `0x7F0A_8000`—never a box), parabolic `seekPtrArrow` jumping along `seekArcLine` onto the target frame slot, low-profile flat Linux memory strip (`MEM_H = 0.58`) with `5` stacked decoded picture frames at the tail (with zero stray downstream `AVPacket*`/`Worker` box clutter), isolated dashed `EXTERNAL BufferPool` dual-queue (`filled_queue`/`free_queue` + `releaseFilled()` return flow for `std::weak_ptr<BufferPool>`), and a user-editable `ACTION_PRIMITIVES` (`@script`) multi-step choreography player (`0.5x/1.0x/2.0x`).
