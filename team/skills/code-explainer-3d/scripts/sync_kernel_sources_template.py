#!/usr/bin/env python3
"""
Scans local Linux kernel source tree and generates kernel_source_manifest.js
for dma_heap_3d.html so every cdev, fops, line number, and heap registration
order matches live kernel code. Can also be mirrored directly in-browser via
the "一键从源码目录同步" button.
"""
import json
import os
import re
import sys
from datetime import datetime

DEFAULT_LINUX_DIR = "/home/ubuntu/examplecorp/test/linux"
OUT_JS = "/home/ubuntu/examplecorp/test/dma-heap-guide/kernel_source_manifest.js"


def read_lines(root, rel_path):
    p = os.path.join(root, rel_path)
    if not os.path.isfile(p):
        return None
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def find_line(lines, pattern, start=0):
    rx = re.compile(pattern)
    for i in range(start, len(lines)):
        if rx.search(lines[i]):
            return i + 1
    return None


def find_all_lines(lines, pattern):
    rx = re.compile(pattern)
    return [i + 1 for i, ln in enumerate(lines) if rx.search(ln)]


def extract_block(lines, center_line, before=2, after=5):
    if not lines or not center_line:
        return ""
    s = max(1, center_line - before)
    e = min(len(lines), center_line + after)
    return "\n".join(f"{ln:4d}: {lines[ln - 1]}" for ln in range(s, e + 1))


def extract_fops_fields(lines, struct_name):
    start = find_line(lines, rf"file_operations\s+(?:__maybe_unused\s+)?{re.escape(struct_name)}\s*=")
    if not start:
        return None, []
    fields = []
    end = min(len(lines), start + 25)
    for idx in range(start, end):
        ln = lines[idx]
        m = re.search(r"\.([a-zA-Z0-9_]+)\s*=\s*([^,\s]+)", ln)
        if m:
            fields.append(f".{m.group(1)} = {m.group(2)}")
        if "};" in ln:
            end = idx + 1
            break
    snippet = "\n".join(f"{n:4d}: {lines[n - 1]}" for n in range(start, end + 1))
    return {"line": start, "endLine": end, "fields": fields, "snippet": snippet}, fields


def build_manifest(root):
    drivers = {}

    # 1. dma-heap (Major 250 dynamic example)
    dh_lines = read_lines(root, "drivers/dma-buf/dma-heap.c") or []
    dh_fops, _ = extract_fops_fields(dh_lines, "dma_heap_fops")
    dh_alloc_ln = find_line(dh_lines, r"alloc_chrdev_region\s*\(\s*&dma_heap_devt")
    dh_xa_ln = find_line(dh_lines, r"xa_alloc\s*\(\s*&dma_heap_minors")
    dh_cdev_init_ln = find_line(dh_lines, r"cdev_init\s*\(\s*&heap->heap_cdev")
    dh_cdev_add_ln = find_line(dh_lines, r"cdev_add\s*\(\s*&heap->heap_cdev")
    dh_dev_create_ln = find_line(dh_lines, r"device_create\s*\(\s*dma_heap_class")
    dh_list_add_ln = find_line(dh_lines, r"list_add\s*\(\s*&heap->list")
    dh_open_ln = find_line(dh_lines, r"static int dma_heap_open\(")
    dh_ioctl_ln = find_line(dh_lines, r"static long dma_heap_ioctl\(")

    # Parse heaps/Makefile link order
    mk_lines = read_lines(root, "drivers/dma-buf/heaps/Makefile") or []
    heap_order = []
    for ln in mk_lines:
        for obj in re.findall(r"([a-zA-Z0-9_-]+)\.o", ln):
            if obj not in heap_order:
                heap_order.append(obj)

    drivers["dma_heap"] = {
        "key": "dma_heap",
        "major": 250,
        "majorLabel": "Major 250(动态例) · dma_heap",
        "file": "drivers/dma-buf/dma-heap.c",
        "mode": "per_heap_cdev",
        "fopsName": "dma_heap_fops",
        "fops": dh_fops or {"line": 304, "fields": [".open = dma_heap_open", ".unlocked_ioctl = dma_heap_ioctl"], "snippet": ""},
        "heapOrder": heap_order,
        "steps": [
            {
                "id": "devt",
                "title": "1. 申请动态主设备号 & xa_alloc 分配 minor",
                "api": "alloc_chrdev_region(&dma_heap_devt, 0, 128, \"dma_heap\") + xa_alloc()",
                "loc": f"drivers/dma-buf/dma-heap.c:{dh_alloc_ln or 482} & :{dh_xa_ln or 409}",
                "summary": "模块初始化时 alloc_chrdev_region 向 cdev_map 申请 128 个次设备号段；添加每个 heap 时再用 xa_alloc 从 dma_heap_minors 占坑得 minor。",
                "code": extract_block(dh_lines, dh_alloc_ln, 2, 5) + "\n// --- dma_heap_add() ---\n" + extract_block(dh_lines, dh_xa_ln, 2, 4)
            },
            {
                "id": "cdev_init",
                "title": "2. cdev_init 绑定 dma_heap_fops",
                "api": "cdev_init(&heap->heap_cdev, &dma_heap_fops)",
                "loc": f"drivers/dma-buf/dma-heap.c:{dh_cdev_init_ln or 420} (fops :{dh_fops['line'] if dh_fops else 304})",
                "summary": "初始化嵌入在 struct dma_heap 内的 cdev，并将 cdev->ops 绑定为 dma_heap_fops（仅提供 open 与 ioctl）。",
                "code": (dh_fops["snippet"] if dh_fops else "") + "\n// --- bind ---\n" + extract_block(dh_lines, dh_cdev_init_ln, 1, 2)
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add 注册进 cdev_map 哈希矩阵",
                "api": "cdev_add(&heap->heap_cdev, heap->heap_devt, 1)",
                "loc": f"drivers/dma-buf/dma-heap.c:{dh_cdev_add_ln or 421}",
                "summary": "调用 kobj_map(cdev_map, heap->heap_devt, 1, ...) 把当前 heap 的 cdev 挂入 probes[MAJOR % 255]；先于 /dev 节点暴露。",
                "code": extract_block(dh_lines, dh_cdev_add_ln, 2, 5)
            },
            {
                "id": "device_create",
                "title": "4. device_create 触发 devtmpfs 长出 /dev/dma_heap/*",
                "api": "device_create(dma_heap_class, NULL, heap->heap_devt, ...) + list_add()",
                "loc": f"drivers/dma-buf/dma-heap.c:{dh_dev_create_ln or 428} & :{dh_list_add_ln or 442}",
                "summary": "device_add 唤醒 devtmpfsd 创建 /dev/dma_heap/<name> 字符节点，最后 list_add(&heap->list) 对用户开放。",
                "code": extract_block(dh_lines, dh_dev_create_ln, 1, 14)
            }
        ],
        "extra": {
            "openLine": dh_open_ln,
            "ioctlLine": dh_ioctl_ln,
            "className": "dma_heap_class"
        }
    }

    # 2. mem.c (Major 1 · MEM_MAJOR)
    mem_lines = read_lines(root, "drivers/char/mem.c") or []
    mem_fops, _ = extract_fops_fields(mem_lines, "memory_fops")
    mem_reg_ln = find_line(mem_lines, r"register_chrdev\s*\(\s*MEM_MAJOR")
    mem_cls_ln = find_line(mem_lines, r"class_register\s*\(\s*&mem_class")
    mem_dev_ln = find_line(mem_lines, r"device_create\s*\(\s*&mem_class")
    drivers["mem"] = {
        "key": "mem",
        "major": 1,
        "majorLabel": "Major 1 · MEM_MAJOR",
        "file": "drivers/char/mem.c",
        "mode": "register_chrdev_shared",
        "fopsName": "memory_fops",
        "fops": mem_fops or {"line": 746, "fields": [".open = memory_open"], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. register_chrdev 静态占领 MEM_MAJOR=1 (0..255)",
                "api": "register_chrdev(MEM_MAJOR, \"mem\", &memory_fops)",
                "loc": f"drivers/char/mem.c:{mem_reg_ln or 768}",
                "summary": "使用旧式聚合接口 __register_chrdev(1, 0, 256, \"mem\", &memory_fops) 一次性占据 Major 1 的全部 256 个 minor，并分配 cdev。",
                "code": extract_block(mem_lines, mem_reg_ln, 2, 4)
            },
            {
                "id": "cdev_init",
                "title": "2. cdev->ops 统一绑定 memory_fops (二次分发)",
                "api": "__register_chrdev 内 cdev->ops = &memory_fops",
                "loc": f"drivers/char/mem.c:{mem_fops['line'] if mem_fops else 746}",
                "summary": "所有 /dev/mem(1:1)、/dev/null(1:3)、/dev/zero(1:5) 共享同一个 cdev 与 memory_fops，open 时按 iminor(inode) 切换为 null_fops/zero_fops。",
                "code": mem_fops["snippet"] if mem_fops else ""
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add 挂入 probes[1] (range = 256)",
                "api": "cdev_add(cdev, MKDEV(1, 0), 256) [在 __register_chrdev 内部完成]",
                "loc": f"drivers/char/mem.c:{mem_reg_ln or 768} -> fs/char_dev.c:289",
                "summary": "cdev_map->probes[1 % 255] 插入一条跨 0..255 的共享 probe 柱条，任意 1:x 都命中最上层同一根 cdev。",
                "code": extract_block(mem_lines, find_line(mem_lines, r"memory_open\("), 0, 8)
            },
            {
                "id": "device_create",
                "title": "4. 遍历 devlist[] 调用 device_create 生成 /dev/* 树枝",
                "api": "class_register(&mem_class) + for(...) device_create(&mem_class, MKDEV(1, minor))",
                "loc": f"drivers/char/mem.c:{mem_cls_ln or 771}-{mem_dev_ln + 2 if mem_dev_ln else 787}",
                "summary": "跳过 devlist[0]，按 devlist[minor].name 为 mem(1)、null(3)、zero(5) 等生长 devtmpfs 字符枝叶。",
                "code": extract_block(mem_lines, mem_dev_ln, 10, 4)
            }
        ]
    }

    # 3. tty_io.c (Major 4/5)
    tty_lines = read_lines(root, "drivers/tty/tty_io.c") or []
    tty_fops, _ = extract_fops_fields(tty_lines, "tty_fops")
    tty_init_ln = find_line(tty_lines, r"cdev_init\s*\(\s*&tty_cdev")
    tty_add_ln = find_line(tty_lines, r"cdev_add\s*\(\s*&tty_cdev")
    tty_reg_ln = find_line(tty_lines, r"register_chrdev_region\s*\(\s*MKDEV\s*\(\s*TTYAUX_MAJOR")
    tty_dev_ln = find_line(tty_lines, r"device_create\s*\(\s*&tty_class")
    drivers["tty"] = {
        "key": "tty",
        "major": 4,
        "majorLabel": "Major 4/5 · TTY_MAJOR / TTYAUX",
        "file": "drivers/tty/tty_io.c",
        "mode": "region_cdev_add",
        "fopsName": "tty_fops",
        "fops": tty_fops or {"line": 464, "fields": [], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. register_chrdev_region / alloc_chrdev_region 分配 TTY 号段",
                "api": "register_chrdev_region(MKDEV(TTYAUX_MAJOR, 0), 1, \"/dev/tty\")",
                "loc": f"drivers/tty/tty_io.c:{tty_reg_ln or 3623} & :3421",
                "summary": "标准 TTYAUX (5:0 /dev/tty, 5:1 /dev/console) 与串口驱动 tty_register_driver 按 tty_driver 范围注册号段。",
                "code": extract_block(tty_lines, tty_reg_ln, 2, 4)
            },
            {
                "id": "cdev_init",
                "title": "2. cdev_init(&tty_cdev, &tty_fops) 绑定终端接口",
                "api": "cdev_init(&tty_cdev, &tty_fops)",
                "loc": f"drivers/tty/tty_io.c:{tty_init_ln or 3621} (fops :{tty_fops['line'] if tty_fops else 464})",
                "summary": "为 tty_cdev / console_cdev / 串口 cdev 绑定标准 read/write/poll/unlocked_ioctl 操作集。",
                "code": (tty_fops["snippet"] if tty_fops else "") + "\n// --- init ---\n" + extract_block(tty_lines, tty_init_ln, 0, 5)
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add 挂入 cdev_map",
                "api": "cdev_add(&tty_cdev, MKDEV(TTYAUX_MAJOR, 0), 1)",
                "loc": f"drivers/tty/tty_io.c:{tty_add_ln or 3622} & :3156",
                "summary": "把 tty_cdev 插入 probes[MAJOR % 255]；若先于 register_chrdev_region 失败则回滚。",
                "code": extract_block(tty_lines, tty_add_ln, 1, 5)
            },
            {
                "id": "device_create",
                "title": "4. device_create 创建 /dev/tty 与 /dev/console",
                "api": "device_create(&tty_class, NULL, MKDEV(TTYAUX_MAJOR, 0), NULL, \"tty\")",
                "loc": f"drivers/tty/tty_io.c:{tty_dev_ln or 3625}",
                "summary": "向 tty_class 注册设备后，devtmpfs 长出 /dev/tty、/dev/console 与串口节点。",
                "code": extract_block(tty_lines, tty_dev_ln, 2, 6)
            }
        ]
    }

    # 4. misc.c (Major 10 · MISC_MAJOR)
    misc_lines = read_lines(root, "drivers/char/misc.c") or []
    misc_fops, _ = extract_fops_fields(misc_lines, "misc_fops")
    misc_reg_ln = find_line(misc_lines, r"register_chrdev\s*\(\s*MISC_MAJOR")
    misc_dev_ln = find_line(misc_lines, r"device_create_with_groups\s*\(\s*&misc_class")
    drivers["misc"] = {
        "key": "misc",
        "major": 10,
        "majorLabel": "Major 10 · MISC_MAJOR",
        "file": "drivers/char/misc.c",
        "mode": "register_chrdev_shared",
        "fopsName": "misc_fops",
        "fops": misc_fops or {"line": 187, "fields": [], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. register_chrdev(MISC_MAJOR, \"misc\", &misc_fops)",
                "api": "register_chrdev(MISC_MAJOR, \"misc\", &misc_fops)",
                "loc": f"drivers/char/misc.c:{misc_reg_ln or 297}",
                "summary": "杂项子系统在 subsys_initcall(misc_init) 时占用 Major 10 (0..255)，具体驱动只需调用 misc_register() 分配 minor。",
                "code": extract_block(misc_lines, misc_reg_ln, 4, 3)
            },
            {
                "id": "cdev_init",
                "title": "2. 全局共享 misc_fops (.open = misc_open)",
                "api": "misc_fops -> misc_open() 按 minor 遍历 misc_list 替换 file->f_op",
                "loc": f"drivers/char/misc.c:{misc_fops['line'] if misc_fops else 187} & :127",
                "summary": "cdev 只有一份 misc_fops；open 时 misc_open 根据 iminor 找出真实 miscdevice->fops 并替换当前 file->f_op。",
                "code": misc_fops["snippet"] if misc_fops else ""
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add(range=256) 挂载 probes[10]",
                "api": "__register_chrdev -> cdev_add(cdev, MKDEV(10, 0), 256)",
                "loc": f"drivers/char/misc.c:{misc_reg_ln or 297}",
                "summary": "所有 misc 设备（如 carveout-lookup、umap）在 cdev_map 中共享同一根 Major 10 柱条。",
                "code": extract_block(misc_lines, find_line(misc_lines, r"misc_register\("), 0, 12)
            },
            {
                "id": "device_create",
                "title": "4. misc_register -> device_create_with_groups 长出 /dev/<name>",
                "api": "device_create_with_groups(&misc_class, ..., MKDEV(10, minor), \"%s\", misc->name)",
                "loc": f"drivers/char/misc.c:{misc_dev_ln or 243}",
                "summary": "misc_register 拿到动态 minor 后创建 /dev/carveout-lookup、/dev/umap 枝叶并 list_add(&misc->list, &misc_list)。",
                "code": extract_block(misc_lines, misc_dev_ln, 3, 6)
            }
        ]
    }

    # 5. v4l2-dev.c (Major 81 · VIDEO_MAJOR)
    v4l2_lines = read_lines(root, "drivers/media/v4l2-core/v4l2-dev.c") or []
    v4l2_fops, _ = extract_fops_fields(v4l2_lines, "v4l2_fops")
    v4l2_reg_ln = find_line(v4l2_lines, r"register_chrdev_region\s*\(\s*dev,\s*VIDEO_NUM_DEVICES")
    v4l2_alloc_ln = find_line(v4l2_lines, r"vdev->cdev\s*=\s*cdev_alloc\(")
    v4l2_add_ln = find_line(v4l2_lines, r"cdev_add\s*\(\s*vdev->cdev,\s*MKDEV\s*\(\s*VIDEO_MAJOR")
    v4l2_dev_ln = find_line(v4l2_lines, r"device_register\s*\(\s*&vdev->dev\s*\)")
    drivers["v4l2"] = {
        "key": "v4l2",
        "major": 81,
        "majorLabel": "Major 81 · VIDEO_MAJOR (V4L2)",
        "file": "drivers/media/v4l2-core/v4l2-dev.c",
        "mode": "per_device_cdev",
        "fopsName": "v4l2_fops",
        "fops": v4l2_fops or {"line": 473, "fields": [], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. videodev_init 预先 register_chrdev_region(81, 256)",
                "api": "register_chrdev_region(MKDEV(VIDEO_MAJOR, 0), VIDEO_NUM_DEVICES, VIDEO_NAME)",
                "loc": f"drivers/media/v4l2-core/v4l2-dev.c:{v4l2_reg_ln or 1180}",
                "summary": "注意：V4L2 没有用 register_chrdev()，而是在模块初始化仅保留设备号区段（不创建共享 cdev）。",
                "code": extract_block(v4l2_lines, v4l2_reg_ln, 2, 5)
            },
            {
                "id": "cdev_init",
                "title": "2. 每路视频设备独立 cdev_alloc() + 绑定 v4l2_fops",
                "api": "vdev->cdev = cdev_alloc(); vdev->cdev->ops = &v4l2_fops;",
                "loc": f"drivers/media/v4l2-core/v4l2-dev.c:{v4l2_alloc_ln or 1017} (fops :{v4l2_fops['line'] if v4l2_fops else 473})",
                "summary": "每个 /dev/videoN 在 __video_register_device() 时才单独分配自己的 struct cdev。",
                "code": (v4l2_fops["snippet"] if v4l2_fops else "") + "\n// --- alloc ---\n" + extract_block(v4l2_lines, v4l2_alloc_ln, 1, 6)
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add(range = 1) 逐个挂载单柱到 cdev_map[81]",
                "api": "cdev_add(vdev->cdev, MKDEV(VIDEO_MAJOR, vdev->minor), 1)",
                "loc": f"drivers/media/v4l2-core/v4l2-dev.c:{v4l2_add_ln or 1024}",
                "summary": "每个 video_device 只向 cdev_map->probes[81] 注册 range=1 的独立节点，所以立体图中呈现多个分散柱子。",
                "code": extract_block(v4l2_lines, v4l2_add_ln, 2, 5)
            },
            {
                "id": "device_create",
                "title": "4. device_register(&vdev->dev) 生成 /dev/videoN",
                "api": "dev_set_name(&vdev->dev, ...); device_register(&vdev->dev);",
                "loc": f"drivers/media/v4l2-core/v4l2-dev.c:{v4l2_dev_ln or 1037}",
                "summary": "cdev_add 成功之后才调用 device_register()，触发 devtmpfs 长出 /dev/video0、/dev/video1。",
                "code": extract_block(v4l2_lines, v4l2_dev_ln, 3, 5)
            }
        ]
    }

    # 6. drm_drv.c (Major 226 · DRM_MAJOR)
    drm_lines = read_lines(root, "drivers/gpu/drm/drm_drv.c") or []
    drm_fops, _ = extract_fops_fields(drm_lines, "drm_stub_fops")
    drm_reg_ln = find_line(drm_lines, r"register_chrdev\s*\(\s*DRM_MAJOR")
    drm_open_ln = find_line(drm_lines, r"static int drm_stub_open\(")
    drivers["drm"] = {
        "key": "drm",
        "major": 226,
        "majorLabel": "Major 226 · DRM_MAJOR (DRI)",
        "file": "drivers/gpu/drm/drm_drv.c",
        "mode": "register_chrdev_shared",
        "fopsName": "drm_stub_fops",
        "fops": drm_fops or {"line": 1057, "fields": [], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. drm_core_init 调用 register_chrdev(DRM_MAJOR=226)",
                "api": "register_chrdev(DRM_MAJOR, \"drm\", &drm_stub_fops)",
                "loc": f"drivers/gpu/drm/drm_drv.c:{drm_reg_ln or 1090}",
                "summary": "DRM 核心在初始化时向 cdev_map 申请 Major 226 整段（range=256）并创建共享 cdev。",
                "code": extract_block(drm_lines, drm_reg_ln, 3, 4)
            },
            {
                "id": "cdev_init",
                "title": "2. cdev->ops 绑定 stub 跳板 drm_stub_fops",
                "api": "drm_stub_fops (.open = drm_stub_open)",
                "loc": f"drivers/gpu/drm/drm_drv.c:{drm_fops['line'] if drm_fops else 1057}",
                "summary": "所有 /dev/dri/cardN、renderDN 通过 drm_stub_open 按 minor 查 drm_minors_idr 再替换为具体显卡驱动的 fops。",
                "code": drm_fops["snippet"] if drm_fops else ""
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add 挂入 cdev_map->probes[226]",
                "api": "__register_chrdev -> cdev_add(cdev, MKDEV(226, 0), 256)",
                "loc": f"drivers/gpu/drm/drm_drv.c:{drm_reg_ln or 1090} & :{drm_open_ln or 1025}",
                "summary": "打开 /dev/dri/card0 时 chrdev_open 先命中此 cdev，再由 drm_stub_open 完成 replace_fops。",
                "code": extract_block(drm_lines, drm_open_ln, 0, 10)
            },
            {
                "id": "device_create",
                "title": "4. drm_minor_register -> device_add 生成 /dev/dri/card0",
                "api": "device_add(kdev) [drm_sysfs_minor_alloc 创建 sysfs/devt 后注册]",
                "loc": "drivers/gpu/drm/drm_drv.c (drm_minor_register)",
                "summary": "devtmpfs 通过 drm_sysfs devnode 回调在 /dev/dri/ 子目录中生成 card0 枝叶。",
                "code": extract_block(drm_lines, find_line(drm_lines, r"drm_dev_register\("), 0, 8)
            }
        ]
    }

    # 7. ext_505 / umap_core.c (Extended Dyn 384..511 example & umap)
    umap_lines = read_lines(root, "lib/umap/umap_core.c") or []
    umap_fops, _ = extract_fops_fields(umap_lines, "umap_dev_fops")
    umap_misc_ln = find_line(umap_lines, r"misc_register\s*\(\s*&umap_miscdev")
    cd_lines = read_lines(root, "fs/char_dev.c") or []
    cd_dyn_ln = find_line(cd_lines, r"find_dynamic_major\s*\(")
    drivers["ext_505"] = {
        "key": "ext_505",
        "major": 505,
        "majorLabel": "Major 505(扩展例) · 511→384 & 哈希碰撞演示",
        "file": "fs/char_dev.c & lib/umap/umap_core.c",
        "mode": "dyn_ext_example",
        "fopsName": "umap_dev_fops (示例驱动)",
        "fops": umap_fops or {"line": 217, "fields": [], "snippet": ""},
        "steps": [
            {
                "id": "devt",
                "title": "1. find_dynamic_major 从 511→384 扩展段动态分配 Major",
                "api": "alloc_chrdev_region(&dev, 0, count, name) -> find_dynamic_major()",
                "loc": f"fs/char_dev.c:{cd_dyn_ln or 65}",
                "summary": "当 254→234 动态区耗尽后，find_dynamic_major 反向扫描 CHRDEV_MAJOR_DYN_EXT_START (511) 到 384（例: 505）。",
                "code": extract_block(cd_lines, cd_dyn_ln, 0, 14)
            },
            {
                "id": "cdev_init",
                "title": "2. cdev_init 绑定驱动 file_operations (如 umap_dev_fops)",
                "api": "cdev_init(&cdev, &umap_dev_fops)",
                "loc": f"lib/umap/umap_core.c:{umap_fops['line'] if umap_fops else 217}",
                "summary": "为新申请的动态 cdev 安装文件回调（实际项目中的 umap 通过 misc_register 走 Major 10，此处合并展示扩展动态例）。",
                "code": umap_fops["snippet"] if umap_fops else ""
            },
            {
                "id": "cdev_add",
                "title": "3. cdev_add: 505 % 255 = 250 同桶链入 probes[250]",
                "api": "kobj_map(cdev_map, MKDEV(505, 0), count, ...) -> bucket 250",
                "loc": "drivers/base/map.c:32-66, 103-109",
                "summary": "因为 cdev_map 只有 255 个桶，Major 505 和 Major 250 同落 probes[250] 链表，lookup 再靠 dev 区间精确匹配。",
                "code": extract_block(cd_lines, find_line(cd_lines, r"int cdev_add\("), 0, 10)
            },
            {
                "id": "device_create",
                "title": "4. device_create / misc_register 生成 /dev 节点",
                "api": "device_create(...) / misc_register(&umap_miscdev)",
                "loc": f"lib/umap/umap_core.c:{umap_misc_ln or 1287}",
                "summary": "所有动态或扩展主设备号最终都经由 device_add -> devtmpfs_create_node 挂载到 /dev。",
                "code": extract_block(umap_lines, umap_misc_ln, 2, 5)
            }
        ]
    }

    # Global key locations for inspector / tree sync
    dv_lines = read_lines(root, "drivers/base/devtmpfs.c") or []
    db_lines = read_lines(root, "drivers/dma-buf/dma-buf.c") or []
    ch_lines = read_lines(root, "drivers/dma-buf/heaps/carveout_heap.c") or []
    sh_lines = read_lines(root, "drivers/dma-buf/heaps/system_heap.c") or []
    cm_lines = read_lines(root, "drivers/dma-buf/heaps/cma_heap.c") or []

    # Panorama data: complete VFS fops & ioctl commands across dma-heap + dma-buf + carveout-lookup
    db_fops, _ = extract_fops_fields(db_lines, "dma_buf_fops")
    cl_fops, _ = extract_fops_fields(ch_lines, "carveout_lookup_fops")
    dh_ioctl_cases = []
    for ln in find_all_lines(dh_lines, r"case\s+DMA_HEAP_IOCTL_"):
        m = re.search(r"case\s+(DMA_HEAP_IOCTL_[A-Z0-9_]+):", dh_lines[ln - 1])
        if m:
            dh_ioctl_cases.append({"cmd": m.group(1), "line": ln, "code": extract_block(dh_lines, ln, 0, 3)})

    db_ioctl_cases = []
    for ln in find_all_lines(db_lines, r"case\s+(?:DMA_BUF_IOCTL_|DMA_BUF_SET_NAME_)"):
        m = re.search(r"case\s+([A-Z0-9_]+):", db_lines[ln - 1])
        if m:
            db_ioctl_cases.append({"cmd": m.group(1), "line": ln, "code": extract_block(db_lines, ln, 0, 4)})

    cl_ioctl_cases = []
    for ln in find_all_lines(ch_lines, r"CARVEOUT_LOOKUP_IOC_|carveout_lookup_ioctl\("):
        if "carveout_lookup_ioctl(" in ch_lines[ln - 1]:
            cl_ioctl_cases.append({"cmd": "CARVEOUT_LOOKUP_IOC_BY_PHYS", "line": ln, "code": extract_block(ch_lines, ln, 0, 6)})
            break

    panorama = {
        "dmaHeapFops": dh_fops or {"line": 304, "fields": [], "snippet": ""},
        "dmaBufFops": db_fops or {"line": 669, "fields": [], "snippet": ""},
        "carveoutLookupFops": cl_fops or {"line": 742, "fields": [], "snippet": ""},
        "dmaHeapIoctls": dh_ioctl_cases,
        "dmaBufIoctls": db_ioctl_cases,
        "carveoutLookupIoctls": cl_ioctl_cases,
    }

    globals_meta = {
        "devtmpfsInitLine": find_line(dv_lines, r"int __init devtmpfs_init\("),
        "devtmpfsCreateLine": find_line(dv_lines, r"int devtmpfs_create_node\("),
        "devtmpfsDeleteLine": find_line(dv_lines, r"int devtmpfs_delete_node\("),
        "chrdevOpenLine": find_line(cd_lines, r"static int chrdev_open\("),
        "cdevAddLine": find_line(cd_lines, r"int cdev_add\("),
        "dmabufGetfileLine": find_line(db_lines, r"struct file \*dma_buf_getfile\(") or find_line(db_lines, r"dma_buf_getfile"),
        "dmabufFdLine": find_line(db_lines, r"int dma_buf_fd\("),
        "carveoutSetupLine": find_line(ch_lines, r"carveout_heap_setup\("),
        "systemCreateLine": find_line(sh_lines, r"system_heap_create\("),
        "cmaAddLine": find_line(cm_lines, r"__add_cma_heap\("),
    }

    return {
        "generatedAt": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "sourceRoot": root,
        "heapOrder": heap_order,
        "globals": globals_meta,
        "panorama": panorama,
        "drivers": drivers,
    }


def main():
    root = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_LINUX_DIR
    out_js = sys.argv[2] if len(sys.argv) > 2 else OUT_JS
    manifest = build_manifest(root)
    js = "// Auto-generated by sync_kernel_sources.py — do not hand-edit blindly\nwindow.KERNEL_SOURCE_MANIFEST = " + json.dumps(manifest, ensure_ascii=False, indent=2) + ";\n"
    with open(out_js, "w", encoding="utf-8") as f:
        f.write(js)
    print(f"Synced {len(manifest['drivers'])} drivers from {root} -> {out_js} (heapOrder={manifest['heapOrder']})")


if __name__ == "__main__":
    main()
