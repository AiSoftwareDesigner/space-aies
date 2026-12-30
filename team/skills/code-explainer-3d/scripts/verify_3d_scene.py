#!/usr/bin/env python3
"""
Reusable headless Chromium WebGL verification harness for code-explainer-3d HTML pages.
Usage:
  python3 verify_3d_scene.py <file_url> [screenshot_dir] [sample_driver_c_path]
Checks:
  1. Zero JS/WebGL page errors across fresh load and post-drag reload
  2. Tree / group dragging keeps scene intact & updates localStorage
  3. Clicking a node activates connected chain highlighting (.chain-lit)
  4. Zero '$' CLI command strings inside LiveKernelStateShell3D cards (#t*-shell-card)
  5. Optional page-provided layout audits (_auditTab*Layout: clipped/overlaps/shellOverlaps/codeOverlaps)
  6. Clicking a cdev/row opens the 3D drill-down modal + optional live source sync
"""
import json
import os
import sys
from playwright.sync_api import sync_playwright


def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "file:///home/ubuntu/examplecorp/test/dma-heap-guide/dma_heap_3d.html"
    shot_dir = sys.argv[2] if len(sys.argv) > 2 else "/tmp/code_explainer_3d_verify"
    sample_c = sys.argv[3] if len(sys.argv) > 3 else "/home/ubuntu/examplecorp/test/linux/drivers/dma-buf/dma-heap.c"
    os.makedirs(shot_dir, exist_ok=True)

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--use-gl=angle", "--use-angle=swiftshader"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))

        page.goto(url, wait_until="networkidle")
        page.evaluate("localStorage.clear()")
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(500)

        if page.locator("#btn-auto-other").count() > 0:
            page.click("#btn-auto-other")
            page.wait_for_timeout(450)
        if page.locator("#btn-sim-alloc").count() > 0:
            page.click("#btn-sim-alloc")
            page.wait_for_timeout(1200)

        # 1. Verify zero '$' CLI commands in any LiveKernelStateShell3D panel
        shell_cli_leaks = []
        for sid in ["#t1-shell-card", "#t2-shell-card", "#t4-shell-card"]:
            loc = page.locator(sid)
            if loc.count() > 0 and loc.is_visible() and "$" in loc.inner_text():
                shell_cli_leaks.append(sid)

        # 2. Layout audit hook if exported by scene
        tab1_audit = page.evaluate("() => window._auditTab1Layout ? window._auditTab1Layout() : null")

        # 3. Drag tree root if toggle exists (check visibility via .is_visible(), not .count())
        if page.locator("#btn-toggle-drag").count() > 0:
            for tid in ["boot_root", "tree_root"]:
                loc = page.locator(f'.label-3d[data-node-id="{tid}"]')
                if loc.count() > 0 and loc.first.is_visible():
                    page.click("#btn-toggle-drag")
                    tbox = loc.first.bounding_box()
                    if tbox:
                        tx, ty = tbox["x"] + tbox["width"] / 2, tbox["y"] + tbox["height"] / 2 + 24
                        page.mouse.move(tx, ty)
                        page.mouse.down()
                        page.mouse.move(tx + 36, ty - 28, steps=8)
                        page.mouse.up()
                        page.wait_for_timeout(200)
                        page.screenshot(path=os.path.join(shot_dir, "01_dragged.png"))
                    page.click("#btn-toggle-drag")
                    break

        # 4. Chain highlighting
        chain_text = ""
        lit_count = 0
        for nid in ["anon_dmabuf_1001", "heap_carveout-heap_file"]:
            loc = page.locator(f'.label-3d[data-node-id="{nid}"]')
            if loc.count() > 0 and loc.first.is_visible():
                loc.first.click()
                page.wait_for_timeout(250)
                chain_text = page.text_content("#chain-status-text") or ""
                lit_count = page.locator(".label-3d.chain-lit").count()
                page.screenshot(path=os.path.join(shot_dir, "02_chain.png"))
                break

        # 5. CDEV 3D drill-down modal + reload TDZ safety
        modal_open = False
        before_loc = ""
        after_loc = ""
        row_loc = page.locator('.label-3d[data-node-id="row_250_label"]')
        if row_loc.count() > 0 and row_loc.first.is_visible():
            row_loc.first.click()
            page.wait_for_timeout(150)
            if page.locator("#btn-open-cdev-modal").count() > 0 and page.locator("#btn-open-cdev-modal").is_visible():
                page.click("#btn-open-cdev-modal")
                page.wait_for_timeout(300)
                modal_open = "open" in (page.get_attribute("#cdev-modal", "class") or "")
                if page.locator('.modal-step-btn[data-mstep="2"]').count() > 0:
                    page.click('.modal-step-btn[data-mstep="2"]')
                    page.wait_for_timeout(400)
                before_loc = page.text_content("#modal-step-loc") or ""
                page.screenshot(path=os.path.join(shot_dir, "03_modal.png"))

                if os.path.isfile(sample_c):
                    with open(sample_c, "r", encoding="utf-8", errors="replace") as f:
                        src = f.read()
                    modified = "// VERIFY SYNC\n" * 10 + src
                    page.evaluate(
                        "(txt) => window.syncKernelFromTextMap && window.syncKernelFromTextMap({ 'drivers/dma-buf/dma-heap.c': txt })",
                        modified,
                    )
                    page.wait_for_timeout(200)
                    after_loc = page.text_content("#modal-step-loc") or ""

        # 5b. DataflowRoleTopology3D (M17) multi-variant audit if #graph-tabs or _auditDataflowLayout exists
        dataflow_audits = []
        if page.evaluate("() => typeof window._auditDataflowLayout === 'function'"):
            tab_btns = page.locator("#graph-tabs .tab-btn")
            t_count = tab_btns.count()
            if t_count > 0:
                for ti in range(t_count):
                    tab_btns.nth(ti).click()
                    page.wait_for_timeout(350)
                    au = page.evaluate("() => window._auditDataflowLayout()")
                    dataflow_audits.append(au)
                    if ti == 0:
                        page.screenshot(path=os.path.join(shot_dir, "04_dataflow_tab0.png"))
            else:
                dataflow_audits.append(page.evaluate("() => window._auditDataflowLayout()"))

        # 6. Reload with persisted localStorage state to catch TDZ bugs
        page.reload(wait_until="networkidle")
        page.wait_for_timeout(500)

        result = {
            "errors": errors,
            "shell_cli_leaks": shell_cli_leaks,
            "tab1_audit": tab1_audit,
            "dataflow_audits": dataflow_audits,
            "chain_text": chain_text,
            "lit_count": lit_count,
            "modal_open": modal_open,
            "sync_loc_shift": f"{before_loc} -> {after_loc}",
            "screenshots_dir": shot_dir,
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        browser.close()

        has_df_fail = any(
            (a and (a.get("clipped") or a.get("overlaps") or a.get("hudOverlaps")))
            for a in dataflow_audits
        )
        has_layout_fail = bool(tab1_audit and (
            tab1_audit.get("clipped")
            or tab1_audit.get("overlaps")
            or tab1_audit.get("shellOverlaps")
            or tab1_audit.get("codeOverlaps")
        )) or has_df_fail
        if errors or shell_cli_leaks or has_layout_fail:
            sys.exit(1)


if __name__ == "__main__":
    main()
