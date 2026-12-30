#!/usr/bin/env python3
"""
Code Explainer 3D — Reusable libclang AST + Cross-Package Call-Graph Builder Template.
Generates codegraph.json with verified function line bounds, signatures, params,
direct AST callees, function-pointer bindings, initcall macros, callers, ioctls,
dev paths, and sibling package callers BEFORE drawing any 3D visualization.
"""
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
import clang.cindex as ci

ci.Config.set_library_file('/home/linuxbrew/.linuxbrew/opt/llvm/lib/libclang.so')

C_KEYWORDS = {
    'if', 'for', 'while', 'switch', 'return', 'sizeof', 'typeof', 'likely', 'unlikely',
    'ASSERT', 'DEBUG_PRINT', 'printk', 'pr_info', 'pr_err', 'pr_warn', 'pr_debug',
    'memset', 'memcpy', 'memmove', 'malloc', 'free', 'calloc', 'NULL', 'defined',
    'container_of', 'offsetof', 'ARRAY_SIZE', 'READ_ONCE', 'WRITE_ONCE', 'BUG_ON',
    'WARN_ON', 'IS_ERR', 'PTR_ERR', 'ERR_PTR',
}


def scan_macros_and_bindings(abs_path):
    lines = open(abs_path, encoding='utf-8', errors='replace').read().splitlines()
    text = '\n'.join(lines)
    initcalls = []
    for m in re.finditer(
        r'\b(module_init|module_exit|subsys_initcall|fs_initcall|late_initcall|device_initcall|module_platform_driver)\s*\(\s*([A-Za-z_]\w*)\s*\)',
        text,
    ):
        initcalls.append({'macro': m.group(1), 'fn': m.group(2), 'line': text[:m.start()].count('\n') + 1})

    struct_bindings = []
    for m in re.finditer(
        r'struct\s+(platform_driver|file_operations|miscdevice|proc_ops|dev_pm_ops|seq_operations)\s+(?:const\s+)?([A-Za-z_]\w*)\s*=\s*\{(.*?)\};',
        text,
        re.S,
    ):
        pairs = re.findall(r'\.([A-Za-z_]\w*)\s*=\s*([A-Za-z_&][\w.]*)', m.group(3))
        struct_bindings.append({
            'structType': m.group(1),
            'varName': m.group(2),
            'line': text[:m.start()].count('\n') + 1,
            'fields': [{'field': k, 'target': v.lstrip('&')} for k, v in pairs],
        })
    return lines, initcalls, struct_bindings


def parse_c_file(repo_root, rel_path, include_dirs, extra_defines, is_kernel=False):
    abs_path = os.path.join(repo_root, rel_path)
    lines, initcalls, bindings = scan_macros_and_bindings(abs_path)
    idx = ci.Index.create()
    args = [
        '-std=gnu99',
        '-resource-dir', '/home/linuxbrew/.linuxbrew/opt/llvm/lib/clang/22',
        '-isystem', '/home/linuxbrew/.linuxbrew/opt/llvm/lib/clang/22/include',
        '-include', 'stdint.h',
        '-Wno-everything',
    ] + [f'-D{d}' for d in extra_defines] + [f'-I{d}' for d in include_dirs]

    tu = idx.parse(abs_path, args=args, options=ci.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD)
    defs = {}
    for c in tu.cursor.get_children():
        if c.kind == ci.CursorKind.FUNCTION_DECL and c.is_definition():
            if not c.location.file or os.path.abspath(c.location.file.name) != os.path.abspath(abs_path):
                continue
            fn = c.spelling
            start_ln, end_ln = c.extent.start.line, c.extent.end.line
            sig_lines = []
            for ln in range(max(1, start_ln - 1), min(len(lines), start_ln + 5) + 1):
                s = lines[ln - 1].rstrip()
                if '{' in s and ln >= start_ln:
                    before = s.split('{')[0].strip()
                    if before:
                        sig_lines.append(before)
                    break
                if ln >= start_ln or (ln == start_ln - 1 and not s.strip().startswith(('/*', '#')) and not s.strip().endswith('*/')):
                    sig_lines.append(s.strip())
            sig = re.sub(r'\s+', ' ', ' '.join(sig_lines)).strip()
            params = [{'name': ch.spelling, 'type': ch.type.spelling} for ch in c.get_children() if ch.kind == ci.CursorKind.PARM_DECL]

            callees, fp_refs = [], []
            def walk(node):
                if node.kind == ci.CursorKind.CALL_EXPR:
                    nm = node.spelling or (node.referenced.spelling if node.referenced else '')
                    if nm and nm not in C_KEYWORDS:
                        callees.append((nm, node.location.line))
                elif node.kind == ci.CursorKind.DECL_REF_EXPR and node.referenced and node.referenced.kind == ci.CursorKind.FUNCTION_DECL:
                    if node.spelling and node.spelling != fn and node.spelling not in C_KEYWORDS:
                        fp_refs.append((node.spelling, node.location.line))
                for ch2 in node.get_children():
                    walk(ch2)
            walk(c)

            all_calls, seen = [], set()
            for nm, ln in sorted(callees, key=lambda x: (x[1], x[0])):
                if nm not in seen:
                    seen.add(nm)
                    all_calls.append({'fn': nm, 'line': ln})

            defs[f'{rel_path}:{fn}'] = {
                'id': f'{rel_path}:{fn}',
                'file': rel_path,
                'domain': 'kernel' if is_kernel else 'userspace',
                'fn': fn,
                'line': start_ln,
                'endLine': end_ln,
                'sig': sig,
                'params': params,
                'callees': all_calls,
                'funcPtrRefs': sorted(set(x for x, _ in fp_refs)),
                'callers': [],
                'macroCallers': [],
                'structBindings': [],
            }
    return defs, initcalls, bindings


if __name__ == '__main__':
    print('Code-Graph template ready. Import parse_c_file() or run project generator against codegraph.json.')
