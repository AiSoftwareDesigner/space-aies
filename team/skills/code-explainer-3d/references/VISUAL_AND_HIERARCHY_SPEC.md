# Visual, Hierarchy & Interaction Spec (`code-explainer-3d`)

Reusable engineering contract for building lag-free, overlap-free, camera-safe interactive 3D explainers (`dma_heap_3d.html` architecture extended cleanly across arbitrary codebases). Select visual blocks directly from [CANONICAL_3D_PREFABS.md](./CANONICAL_3D_PREFABS.md).

---

## 1. Viewport, Typography & Crispness Guardrails

- **3-Column Collapsible IDE Layout**: `grid-template-columns: 300px 1fr 375px; height: 100vh;` with floating drawer collapse toggles (`#btn-toggle-left` / `#btn-toggle-right`), `ResizeObserver` camera/renderer sync, and persisted UI collapse state.
- **Keep Non-Focused Labels Readable**: `.label-3d.chain-dim { opacity: >= 0.78; }` — dimming unselected nodes below ~0.75 destroys spatial orientation.
- **No `wireframe: true` Across Text**: All boxes/placeholders behind HTML labels MUST use `makeEdgesBox()` (`EdgesGeometry`) rather than `MeshBasicMaterial({ wireframe: true })`, eliminating diagonal X-triangulation artifacts across labels.
- **Legend, Badge & Cell Overflow Hygiene**:
  - Keep `.hud-top .legend` concise (`white-space: nowrap`, compact font) alongside `.hint-pill` so neither clips horizontally at 1440px or narrower panes.
  - Keep `.t4-sh-title` + `.t4-sh-badge` short enough to avoid ellipsis (`...`) overlap inside `LiveKernelStateShell3D`, and style shell lines with `.t4-sh-line { white-space: pre-wrap; overflow-wrap: break-word; word-break: normal; }` (**never `break-all`**), zero `$ cmd` prompts.
  - Size projected column cells (`.t4-cell`, `.t7-so-cell`, `.t7-cdev-cell`, `.t7-wood-bud`) narrower than projected column pitch (`>= 4px` horizontal clearance) and never allow mid-word splits on short struct/pointer tags.
  - Keep `t7MiddleLanes` strictly left-to-right in causal order (`Phys_XA + genpool` puts `genpool` first), and when `genpool` (`hw >= 33`) shares the stage with two compact bays (e.g., `xarray + anon`), place `genpool` in column 1 and stack `[xarray (cy=24.0), anon (cy=-25.0)]` in column 2 (`maxY >= 47.0`) rather than inflating horizontal `spanW` and shrinking pixel separation into overlaps.
  - Project `.label-3d` wheel events directly onto `<canvas>` and scale font/padding sub-linearly (`--lbl-zoom = pow(refZ / curZ, 0.72)`) so zooming in yields crisp large typography without multi-column overlaps.
  - Move cursor away & hide transient `#tooltip` before clean state screenshots; reserve `#tooltip.pinned` for explicit `dblclick`.

---

## 2. Three.js Scene Hierarchy & TDZ-Safe Pipe Rebuilds

```text
scene
├── bootTreeGroup / treeGroup   (independent movable anchor)
├── vfsHeapGroup                (3-Col VFS matrix + headers + rows)
├── anonGroup                   (separated anon_inodefs + exported fds)
├── mapGroup                    (cdev_map->probes[255] + majors + pillars)
├── xaGroup                     (XArray / secondary dispatch slots)
├── t1ShellGroup                (LiveKernelStateShell3D mesh anchor)
└── pipesGroup                  (FIXED at world (0,0,0) — recomputed via getWorldPosition())
```

### Mandatory Guards
1. **`sceneBooted` TDZ Guard**: Defer drag callbacks (`onDrag()`) until `sceneBooted === true` so restoring saved `localStorage` coordinates on reload never throws ReferenceError on `pipesGroup`.
2. **World-Space Pipe Rebuild**: Remove stale tubes from `pipesGroup`, sample `getWorldPosition()` endpoints, recreate `CatmullRomCurve3` tubes directly under `pipesGroup`.
3. **Dom Visibility Audit Trap**: Projected `.label-3d` nodes stay in DOM with `display: none` when hidden; tests must assert `not locator.is_visible()`, never `.count() == 0`.

---

## 3. Connected Highlighting, Code-Beat Causality & Camera Avoidance

- **Single-Source-of-Truth Beat State Engine & Per-Beat Causal Renumbering (`按拍重算因果序 · 承前/待建禁挂旧箭头`)**: `syncSceneToCodeBeat(stepIdx, beatIdx)` MUST derive all visibility from clean beat-level state—never let a coarse step-level boolean (`stepFdActive || ...`) leak Beat 2 mutations backward into Beat 1. Compute `activeBaysMap` strictly per beat (bays actually created, mutated, or looked up in THAT beat, plus `LiveKernelStateShell3D` when FS diff or `focusBay === 'shell'` applies): restart numbered arrows (`① -> ② -> ③`) and `⏱①/②/③` badges at `①` on EVERY beat, route bypass wires around middle bays via open corridors, downgrade unmodified carry-over bays to subdued `⏱上下文 · 承前@k/N` (or `⏱基线 · 未变更`) and uncreated placeholder bays to compact `⏱待建` with **ZERO active arrows pointing into them**, and tag companion structs (`colIdx > 0`) as `⏱k↳` rather than exposing raw cumulative `bayOrd`. All `/dev`, `/sys`, `/proc`, and `debugfs` updates MUST go strictly into the **single `LiveKernelStateShell3D`** monitor (**never mount `ProcSysFsTree3D`**).
2. **Beat-Local Focus Set (`Set<nodeId>`)**: Light ONLY `new Set(beat.focusIds)` gold (`#fbbf24`), preserving crisp non-lit context; reserve full-panorama highlighting solely for explicit overview controls.
3. **Dynamic Overlay & Shell Collision Avoidance**:
   - Preserve user camera orbit/zoom via `t*UserCameraDirty` (`OrbitControls 'start'` + wheel) so step/beat transitions do not jerk the user's framing unless forced on explicit Reset Camera.
   - When bottom `#*-code-overlay` opens, shift default camera frame cleanly upward/back (only if not user-dirty) and clamp floating bottom bounds with `computeSafeShellBounds()` so `codeOverlaps: []` and `shellOverlaps: []`.

---

## 4. Dedicated Architectural Tabs

- **Struct Anatomy (`Tab 5` — `./assets/tab5_structs_3d.js`)**: `StructTower3D` (`7.6 x 11.4 x 0.9`) + right field bricks synced to **2-column (`成员 \| 说明与值`) draggable + corner/edge-resizable (`⤡`, `⤢`)** cards (`userW/userH/userDx/userDy` persisted inside `rAF`); clicking any nested struct/pointer spawns 100% of its declared members rightward.
- **Build & Provenance (`Tab 6` — `./assets/tab6_makefile_tree_3d.js`)**: Collapsible `▼/▶` wood directory tree + right target collectors colored strictly by verified build config + `git diff` provenance, keeping uncompiled siblings gray with `0` link tubes.
- **Single-File IDE 3D Workbench (`Tab 7` — `./assets/tab7_workbench_3d.js`)**:
  - **VSCode Collapsible Flex-Accordion Sidebar**: Explorer (`tree` folders from `FILES[*].path`) + AST Complete Function Outline (`callers`/`callees`) + Mounts/Log (`flex: var(...) 1 0; min-height: 0;` + slim scrollbars + `overflow-wrap: anywhere` zero horizontal scroll).
  - **Strict `originKind` Zone 0 Skyline (`y = +14.6`)**: Kernel/HW origins (`kernel_initcall`, `kernel_bus_probe`, `kernel_irq`, `kernel_internal`) render emerald `KernelTriggerTree3D` (`trunkX = -35.8`, `userTreeNodes === 0`, `soListNodes === 0`); `standalone` leaves Zone 0 empty (`[0 AST callers]`); verified userspace callers (`userspace_to_kernel`, `userspace_sdk_chain`) render `UserspaceCallTree3D` (`trunkX = -44.6..-42.2`) + vertical `CrossLibLinkedList3D` (`cx = -29.8..-30.2`, when `.so` chain exists) wired to Zone 1 `ChronoCallTree3D` (`trunkX = -24.2`, labeled `SDK/源码调用树` for userspace code).
  - **Truthful AST `arcs`**: Built strictly from explicit `chain.arrows` (never auto-connected across `i -> i+1` sibling functions).
  - **1:1 Face-Projected Cards + Full Draggability + Default `ActiveParamsRack3D`**: Shell & active-params cards project from their 3D mesh front faces without static viewport clamping (`minTop`/`codeTop`) so panning/zooming never detaches DOM overlays from 3D frames; all `.label-3d` tags, card heads, and 3D sub-groups drag smoothly (`{ capture: true }` on `Shift+Drag`) while `rebuildT7Pipes()` keeps gold/cyan tubes locked; bottom `ActiveParamsRack3D` stays visible by default on every beat; `dblclick` pins `#tooltip.pinned`.

---

## 5. Offline `file://` Delivery

- Bundle UMD `three.min.js` + `OrbitControls.js` (`three@0.147.0`) into `./vendor/` alongside plain `<script>` imports (`<topic>_manifest.js`, `./assets/*.js`) so pages boot with zero HTTP server or ESM/CORS dependency.

---

## 6. `DataflowRoleTopology3D` (`M17`) Macro Architecture Invariants

Distilled from [components_graph_3d.html](/home/ubuntu/examplecorp/test/packages/components/doc/components_graph_3d.html) via `./assets/dataflow_role_topology_3d.js` + `buildMatureDataflowRoleTopology3D`:

1. **Zero-Code-Wall Macro Stage + On-Demand Provenance**: Keep raw code blocks OFF the 3D canvas; express 100% of business roles, routing modes, and pool boundaries through **6 orthogonal role abstractions** (`ExternalSource`, `TopologyBoundary`, `Worker`, `QueuePool [1×N]`, `Connector`, `Comparator / Hub / Sink`), surfacing C++ class & `file:line` strictly inside the Right Inspector on click.
2. **Dual-Locked Identity (`-0.52 rad` Welded 3D Front Nameplate + SVG Leader Labels)**: Every domain glyph carries a welded `CanvasTexture` front plaque (`addDataflowFrontNameplate`) that rotates cleanly with the mesh, paired with 1:1 world-projected `.node-label` tags tethered by SVG leader lines (`--lbl-zoom = clamp(0.72..2.05, (refD/curD)^0.72)`) and wheel-forwarded onto `<canvas>`.
3. **1×N Queue/Pool Tray & Shape-Typed Tokens**: Render intermediate queues/pools (`BufferPool`) as horizontal `1×5` table trays (`buildDataflowPoolTray3D`) using cylindrical tokens for packets and rectangular slabs for frames, cycling slot colors (`FILLING` amber `#f59e0b` -> `FILLED` emerald `#10b981` -> `CONSUMED` cyan `#38bdf8` -> `IDLE` slate `#475569`) synchronized with bottom dataflow beats (`B1..Bn`).
4. **Anti-Confusion Truth Box & Boundary Enforcement**: Explicitly place external disk/network sources in `Zone 0` OUTSIDE the purple engine boundary (`EdgesGeometry` cage), render 0-Worker/0-Pool special bypasses with `noop_empty` dashed cages, and state counter-intuitive architectural invariants in `#truth-box`.
5. **Automated Layout Audit (`_auditDataflowLayout`)**: Export `window._auditDataflowLayout()` asserting `clipped: []` and `overlaps: []` across every top topology variant tab (`#graph-tabs .tab-btn`).

---

## 7. `CppClassDualSpaceTemplate3D` (`M20`) Visual & Pointer-Physics Invariants

Distilled from [datasource_3d_template.html](file:///home/ubuntu/examplecorp/test/packages/components/doc/datasource_3d_template.html) + `./assets/class_3d_template_lib.js`:

1. **Front-Facing Tiered Hot-Plug Crown (`perArcRow = 5`)**: Mount top interface modules on front-facing staggered fan arcs rather than full 360-degree circles where rear pins overlap front pins or face backwards; render crisp dual-sided `CanvasTexture` method signatures so `open()` vs `open(..)` and swapped packs (`IRawFrameSource`) remain legible on first glance.
2. **Pointers Must Be Arrows (`buildPointerArrow3D`), Never Boxes**: Represent `open()` handles and `seek()` cursors as sharp 3D needles (sphere tail + cylindrical shaft + cone head + slim plaque), NEVER bulky boxes. Animate `seek(frame)` with an elevated parabolic arc (`seekArcLine` + `sin(t * PI) * 1.45` hop + landing ring) onto the illuminated slot.
3. **Low-Profile Flat Memory (`MEM_H = 0.58`) + Stacked Frames & Dashed External Pool Boundary**: Keep contiguous Linux memory low and wide (`width >= 8.6`) with `5` depth-stacked picture cards at its tail (`stackCount = 5` Video / `1` Image), strip unrelated downstream boxes (`AVPacket*`/`Worker`), and enclose `std::weak_ptr<BufferPool>` strictly inside a dashed external perimeter displaying `filled_queue` + `free_queue` separately from the class's single borrowed `current_buffer_` handle.
