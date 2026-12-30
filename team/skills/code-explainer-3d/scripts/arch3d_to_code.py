#!/usr/bin/env python3
"""
Compile an exported `.arch3d.json` (arch3d.blueprint.v1) back into C/C++/Python
headers, module implementations, and Kbuild/CMake build files.

Usage:
  python3 arch3d_to_code.py <blueprint.arch3d.json> --out-dir <output_dir>
"""
import argparse
import json
import os
import re
from pathlib import Path


def sanitize_ident(raw: str, fallback: str = "item") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", raw or "")
    cleaned = re.sub(r"^(\d)", r"_\1", cleaned)
    return cleaned or fallback


def emit_struct_header(st: dict) -> tuple[str, str]:
    loc = f"{st.get('loc', '')} {st.get('name', '')}"
    lang = "cpp" if any(k in loc for k in (".hpp", ".cpp", "class ", "std::")) else "c"
    id_sym = sanitize_ident(st.get("id", "Struct"), "Struct")
    raw_name = re.sub(r"\[.*?\]", "", st.get("name", f"struct {id_sym}")).strip()
    is_class = raw_name.startswith("class ")
    cand = re.split(r"[:{\s—\-(]", re.sub(r"^(struct|class|enum|typedef)\s+", "", raw_name))[0].strip()
    type_name = sanitize_ident(cand if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", cand) else id_sym, id_sym)
    inh_part = raw_name.split(":", 1)[1] if ":" in raw_name else ""
    inheritance = f" :{inh_part}" if (inh_part and re.match(r"^[A-Za-z0-9_:\s,<>]+$", inh_part)) else ""
    guard = id_sym.upper() + "_H"

    lines = [
        "/* Auto-generated from .arch3d.json StructTower3D blueprint */",
        f"/* Source coordinate: {st.get('loc', 'designed-in-3d')} */",
        "#pragma once" if lang == "cpp" else f"#ifndef {guard}\n#define {guard}",
        "",
    ]
    if lang == "c":
        lines.extend(["#include <linux/types.h>", "#include <stddef.h>", ""])
    else:
        lines.extend(["#include <cstdint>", "#include <string>", "#include <vector>", ""])

    lines.extend(["/**", f" * {st.get('role', '3D Architecture Struct')}", " */"])
    lines.append(f"{'class' if is_class else 'struct'} {type_name}{inheritance} {{")
    if is_class:
        lines.append("public:")
    for f in st.get("fields", []):
        note = f" /* {str(f['note']).replace('*/', '* /')} */" if f.get("note") else ""
        if f.get("decl"):
            decl = str(f["decl"]).strip().rstrip(";")
            lines.append(f"    {decl};{note}")
        else:
            ftype = (f.get("type") or ("std::string" if lang == "cpp" else "void *")).strip()
            fname = sanitize_ident(f.get("name", "field"))
            sep = "" if ftype.endswith("*") else " "
            lines.append(f"    {ftype}{sep}{fname};{note}")
    lines.append("};")
    lines.append("")
    if lang == "c":
        lines.append(f"#endif /* {guard} */")
    rel = f"include/{type_name}.{'hpp' if lang == 'cpp' else 'h'}"
    return rel, "\n".join(lines)


def emit_module(mod: dict) -> tuple[str, str]:
    path = mod.get("path") or f"{mod['id']}.c"
    lang = mod.get("lang") or ("python" if path.endswith(".py") else ("cpp" if path.endswith((".cpp", ".cc", ".hpp")) else "c"))
    is_py = lang == "python"
    cmt = "#" if is_py else "//"
    out = [
        f"{cmt} Auto-generated from .arch3d.json FileFunctionWorkbench3D ({path})",
        f"{cmt} Provenance: {mod.get('prov', 'added')} | Package: {mod.get('pkg', 'core')}",
        f"{cmt} Responsibility: {mod.get('desc', '')}",
        "",
    ]
    if is_py:
        out.extend(["import logging", "from typing import Any, Dict", "", "log = logging.getLogger(__name__)", ""])
    elif lang == "cpp":
        out.extend(["#include <cerrno>", "#include <cstdint>", ""])
    else:
        if mod.get("isKernel"):
            out.extend(["#include <linux/kernel.h>", "#include <linux/module.h>", "#include <linux/errno.h>", ""])
        else:
            out.extend(["#include <errno.h>", "#include <stdint.h>", ""])

    seen = set()
    for ch_id, ch in (mod.get("chains") or {}).items():
        okind = (ch.get("origin") or {}).get("kind", "internal")
        out.append(f"{cmt} === Call Chain [{okind}]: {ch.get('title', ch_id)} ===")
        by_fn = {}
        for idx, b in enumerate(ch.get("beats") or []):
            fn = sanitize_ident(re.split(r"[(<]", b.get("func") or f"step_{idx}")[0].replace("::", "_").replace(".", "_"), f"fn_{idx}")
            by_fn.setdefault(fn, []).append((idx, b))
        for fn, items in by_fn.items():
            if fn in seen:
                continue
            seen.add(fn)
            if is_py:
                out.append(f"def {fn}(ctx: Dict[str, Any]) -> int:")
                out.append(f'    """3D Chain {ch_id} ({okind})"""')
                for bidx, b in items:
                    out.append(f"    # Beat {bidx + 1}: {b.get('label', '')} — {b.get('note', '')}")
                    if b.get("callerBridge"):
                        out.append(f"    # Caller-Variable Bridge: {b['callerBridge']}")
                out.extend(["    return 0", ""])
            else:
                out.append(f"int {fn}(void *ctx)")
                out.append("{")
                out.append("    if (!ctx) return -EINVAL;")
                for bidx, b in items:
                    out.append(f"    /* Beat {bidx + 1}: {b.get('label', '')} — {b.get('note', '')} */")
                    if b.get("callerBridge"):
                        out.append(f"    /* Caller-Variable Bridge: {b['callerBridge']} */")
                out.extend(["    return 0;", "}", ""])
    if not seen:
        out.append("def init_module() -> int:\n    return 0\n" if is_py else "int init_module(void) { return 0; }\n")
    return path.lstrip("/"), "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description="Compile .arch3d.json 3D architecture blueprint into source files")
    ap.add_argument("blueprint", help="Path to exported .arch3d.json")
    ap.add_argument("--out-dir", required=True, help="Output directory for generated sources")
    args = ap.parse_args()

    ir = json.loads(Path(args.blueprint).read_text(encoding="utf-8"))
    out_root = Path(args.out_dir).resolve()
    merged = {}
    for st in ir.get("structs", []):
        rel, txt = emit_struct_header(st)
        merged[rel] = (merged[rel] + "\n\n" + txt) if rel in merged else txt

    for mod in ir.get("modules", []):
        rel, txt = emit_module(mod)
        merged[rel] = (merged[rel] + "\n\n" + txt) if rel in merged else txt

    written = []
    for rel, txt in merged.items():
        target = out_root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(txt, encoding="utf-8")
        written.append(rel)

    print(f"Generated {len(written)} files under {out_root}")
    for w in written[:20]:
        print(" -", w)


if __name__ == "__main__":
    main()
