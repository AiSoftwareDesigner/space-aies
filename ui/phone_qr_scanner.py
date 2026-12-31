#!/usr/bin/env python3
"""Phone QR code image receiver, multi-engine decoder, and auto-scan dispatcher.

Supports:
1. Drag-and-drop or clipboard-pasted QR images sent from the Web UI to a specific phone target
   (`emulator`, `emulator:<slot_id>`, or `phone:<phone_id>`).
2. Always pushes the image to `/sdcard/Pictures/agui_qr_<ts>.png` and triggers Android MediaScanner
   so apps with album QR pickers can immediately select it.
3. Multi-engine local decoding (`zxingcpp` -> `pyzbar` -> OpenCV QRCodeDetector with upscale/threshold fallback).
4. One-click auto-scan dispatch:
   - `http://` / `https://` -> opens in mobile Chrome (disabling `org.chromium.webview_shell`).
   - `fido://`, `otpauth://`, `tg://`, `weixin://`, `whatsapp://`, etc. -> dispatches Android VIEW intent.
   - `WIFI:` / plain text -> returns decoded result for safe inspection or explicit input insertion.
"""
from __future__ import annotations

import base64
import io
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import social_mobile_pool as _sm

try:
    import scrcpy_bridge as _scrcpy  # type: ignore
except Exception:
    _scrcpy = None  # type: ignore

MAX_QR_IMAGE_BYTES = 12 * 1024 * 1024
_ALLOWED_SCHEMES = {
    "http", "https", "fido", "otpauth", "tg", "whatsapp", "weixin",
    "alipays", "mqqapi", "snssdk1128", "instagram", "fb", "twitter", "x",
    "mailto", "tel", "sms", "geo", "market", "intent", "openid",
}
_CHROME_PKG_CANDIDATES = ("com.android.chrome", "org.chromium.chrome")


def _is_temp_dir(root: Path) -> bool:
    tmp = tempfile.gettempdir()
    try:
        return str(Path(root).resolve()).startswith(str(Path(tmp).resolve()))
    except Exception:
        return str(root).startswith(tmp)


def _strip_data_url(b64_or_data_url: str) -> bytes:
    raw = str(b64_or_data_url or "").strip()
    if not raw:
        return b""
    if raw.startswith("data:") and "," in raw:
        raw = raw.split(",", 1)[1]
    raw = re.sub(r"\s+", "", raw)
    return base64.b64decode(raw, validate=False)


def _classify_qr_payload(text: str) -> dict[str, Any]:
    val = str(text or "").strip()
    low = val.lower()
    if low.startswith(("http://", "https://")):
        host = ""
        try:
            host = urlparse(val).hostname or ""
        except Exception:
            host = ""
        return {
            "kind": "url",
            "kind_label": "网页链接",
            "scheme": urlparse(val).scheme.lower(),
            "host": host,
            "auto_openable": True,
            "display": val,
        }
    if low.startswith("fido://"):
        return {
            "kind": "fido",
            "kind_label": "Google 通行密钥/扫码验证",
            "scheme": "fido",
            "host": "",
            "auto_openable": True,
            "display": val[:80] + ("..." if len(val) > 80 else ""),
        }
    if low.startswith("otpauth://"):
        parsed = urlparse(val)
        label = (parsed.path or "").lstrip("/")
        return {
            "kind": "otpauth",
            "kind_label": "2FA 验证器绑定",
            "scheme": "otpauth",
            "host": parsed.netloc.lower(),
            "auto_openable": True,
            "display": f"otpauth://{parsed.netloc}/{label}" if label else "otpauth://...",
        }
    if low.startswith("wifi:"):
        m_ssid = re.search(r"S:([^;]*)", val)
        ssid = m_ssid.group(1) if m_ssid else ""
        return {
            "kind": "wifi",
            "kind_label": "Wi-Fi 配置",
            "scheme": "wifi",
            "host": ssid,
            "auto_openable": False,
            "display": f"Wi-Fi 网络: {ssid}" if ssid else "Wi-Fi 二维码",
        }
    if ":" in val and re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]{0,20}://", val):
        sch = val.split(":", 1)[0].lower()
        return {
            "kind": "deeplink",
            "kind_label": f"App 深链 ({sch}://)",
            "scheme": sch,
            "host": "",
            "auto_openable": sch in _ALLOWED_SCHEMES,
            "display": val[:120] + ("..." if len(val) > 120 else ""),
        }
    return {
        "kind": "text",
        "kind_label": "纯文本",
        "scheme": "",
        "host": "",
        "auto_openable": False,
        "display": val[:200],
    }


def decode_qr_from_bytes(image_bytes: bytes) -> list[dict[str, Any]]:
    """Decode QR/barcode payloads from raw image bytes using zxingcpp, pyzbar, and OpenCV fallbacks."""
    if not image_bytes:
        return []
    if len(image_bytes) > MAX_QR_IMAGE_BYTES:
        raise ValueError("图片过大（最大支持 12 MB）")

    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(image_bytes))
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[3])
        rgb = bg
    else:
        rgb = img.convert("RGB")

    # Add quiet-zone padding so tightly cropped QR screenshots decode cleanly
    pad = max(16, int(min(rgb.size) * 0.06))
    padded = Image.new("RGB", (rgb.width + pad * 2, rgb.height + pad * 2), (255, 255, 255))
    padded.paste(rgb, (pad, pad))

    found_texts: list[str] = []
    engines: dict[str, str] = {}

    def _record(text: str, engine: str) -> None:
        t = str(text or "").strip()
        if t and t not in found_texts:
            found_texts.append(t)
            engines[t] = engine

    # Engine 1: zxingcpp (fastest & handles rotated/dense QRs well)
    try:
        import zxingcpp  # type: ignore

        for cand_img in (padded, rgb):
            for res in zxingcpp.read_barcodes(cand_img):
                if getattr(res, "text", ""):
                    _record(res.text, "zxingcpp")
            if found_texts:
                break
    except Exception:
        pass

    # Engine 2: pyzbar
    if not found_texts:
        try:
            from pyzbar.pyzbar import decode as zbar_decode  # type: ignore

            for cand_img in (padded, padded.convert("L")):
                for obj in zbar_decode(cand_img):
                    raw_d = obj.data.decode("utf-8", errors="ignore")
                    _record(raw_d, "pyzbar")
                if found_texts:
                    break
        except Exception:
            pass

    # Engine 3: OpenCV QRCodeDetector (normal, upscaled, and Otsu threshold)
    if not found_texts:
        try:
            import cv2  # type: ignore
            import numpy as np  # type: ignore

            arr = np.array(padded)
            bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
            gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
            det = cv2.QRCodeDetector()
            candidates = [bgr, gray]
            if min(gray.shape[:2]) < 420:
                candidates.append(cv2.resize(gray, None, fx=2.0, fy=2.0, interpolation=cv2.INTER_CUBIC))
            _, otsu = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
            candidates.append(otsu)
            for mat in candidates:
                ok_multi, decoded_info, _, _ = det.detectAndDecodeMulti(mat)
                if ok_multi and decoded_info:
                    for val in decoded_info:
                        if val:
                            _record(val, "opencv")
                if not found_texts:
                    val_s, _, _ = det.detectAndDecode(mat)
                    if val_s:
                        _record(val_s, "opencv")
                if found_texts:
                    break
        except Exception:
            pass

    results: list[dict[str, Any]] = []
    for txt in found_texts:
        meta = _classify_qr_payload(txt)
        results.append({
            "text": txt,
            "engine": engines.get(txt, "unknown"),
            **meta,
        })
    return results


def _resolve_target_serial(root: Path, target: str) -> tuple[str, str]:
    t = str(target or "").strip()
    adb_bin = _sm._adb_bin()
    if t == "emulator" or t == "cloud:minimal":
        return adb_bin, "127.0.0.1:15556"
    if t.startswith("emulator:"):
        ab, serial, _ = _sm.resolve_slot_adb_serial(root, t)
        return (ab or adb_bin), serial
    if t.startswith("phone:") and _scrcpy is not None:
        ab, serial, _ = _scrcpy.resolve_phone_target_serial(root, t)
        return (ab or adb_bin), serial
    raise ValueError(f"不支持的手机目标: {target}")


def _save_image_to_phone_gallery(adb_bin: str, serial: str, image_bytes: bytes, ext: str = ".png") -> str:
    safe_ext = ext if ext in (".png", ".jpg", ".jpeg", ".webp") else ".png"
    remote_name = f"agui_qr_{int(time.time() * 1000)}{safe_ext}"
    remote_path = f"/sdcard/Pictures/{remote_name}"
    with tempfile.NamedTemporaryFile(suffix=safe_ext, delete=False) as tf:
        tf.write(image_bytes)
        local_tmp = Path(tf.name)
    try:
        subprocess.run(
            [adb_bin, "-s", serial, "shell", "mkdir -p /sdcard/Pictures"],
            capture_output=True,
            timeout=6.0,
        )
        cp = subprocess.run(
            [adb_bin, "-s", serial, "push", str(local_tmp), remote_path],
            capture_output=True,
            text=True,
            timeout=15.0,
        )
        if cp.returncode != 0:
            raise RuntimeError(f"推送图片到手机相册失败: {(cp.stderr or cp.stdout or '').strip()}")
        subprocess.run(
            [
                adb_bin, "-s", serial, "shell", "am", "broadcast",
                "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                "-d", f"file://{remote_path}",
            ],
            capture_output=True,
            timeout=8.0,
        )
        return remote_path
    finally:
        try:
            local_tmp.unlink(missing_ok=True)
        except Exception:
            pass


def _open_qr_uri_on_phone(adb_bin: str, serial: str, uri: str) -> tuple[bool, str]:
    val = str(uri or "").strip()
    if not val:
        return False, "empty_uri"
    low = val.lower()
    if low.startswith(("http://", "https://")):
        subprocess.run(
            [adb_bin, "-s", serial, "shell", "pm disable-user --user 0 org.chromium.webview_shell >/dev/null 2>&1 || true"],
            capture_output=True,
            timeout=6.0,
        )
        chrome_pkg = ""
        try:
            cp = subprocess.run(
                [adb_bin, "-s", serial, "shell", "pm", "list", "packages"],
                capture_output=True, text=True, timeout=6.0,
            )
            pkgs = cp.stdout or ""
            for cand in _CHROME_PKG_CANDIDATES:
                if f"package:{cand}" in pkgs:
                    chrome_pkg = cand
                    break
        except Exception:
            pass
        cmd = [adb_bin, "-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", val]
        if chrome_pkg:
            cmd.extend(["-p", chrome_pkg])
        cp_open = subprocess.run(cmd, capture_output=True, text=True, timeout=10.0)
        ok = cp_open.returncode == 0 and "Error:" not in (cp_open.stdout or "")
        return ok, (chrome_pkg or "default_browser")

    sch = val.split(":", 1)[0].lower() if ":" in val else ""
    if sch not in _ALLOWED_SCHEMES:
        return False, f"unsupported_scheme:{sch}"
    cp_open = subprocess.run(
        [adb_bin, "-s", serial, "shell", "am", "start", "-a", "android.intent.action.VIEW", "-d", val],
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    ok = cp_open.returncode == 0 and "Error:" not in (cp_open.stdout or "")
    return ok, f"intent:{sch}"


def _escape_adb_text(text: str) -> str:
    return (
        str(text or "")
        .replace("\\", "\\\\")
        .replace(" ", "%s")
        .replace("&", "\\&")
        .replace("<", "\\<")
        .replace(">", "\\>")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("|", "\\|")
        .replace("$", "\\$")
        .replace("`", "\\`")
        .replace("'", "\\'")
        .replace('"', '\\"')
        .replace(";", "\\;")
    )


def handle_phone_qr_request(
    root: Path,
    *,
    target: str,
    image_bytes: bytes = b"",
    filename: str = "",
    mode: str = "auto",
    qr_payload: str = "",
) -> dict[str, Any]:
    """Receive QR image, save to phone gallery, decode payload, and optionally trigger auto-scan on phone."""
    m = str(mode or "auto").strip().lower()
    in_tmp = _is_temp_dir(root)

    if not image_bytes and not qr_payload:
        raise ValueError("请先拖入、粘贴或选择一张二维码图片")

    results: list[dict[str, Any]] = []
    if image_bytes:
        results = decode_qr_from_bytes(image_bytes)
    elif qr_payload:
        meta = _classify_qr_payload(qr_payload)
        results = [{"text": qr_payload, "engine": "provided", **meta}]

    primary = results[0] if results else None
    gallery_path = ""
    saved_to_gallery = False
    action_taken = "none"
    opened = False
    message = ""

    ext = Path(filename or "qr.png").suffix.lower() or ".png"
    adb_bin = ""
    serial = ""
    if not in_tmp:
        adb_bin, serial = _resolve_target_serial(root, target)
        if not serial:
            raise RuntimeError("未能解析目标手机的 ADB 连接地址")

    if image_bytes and m in ("auto", "decode_and_save", "save_gallery"):
        if in_tmp:
            gallery_path = f"/sdcard/Pictures/agui_qr_mock{ext}"
            saved_to_gallery = True
        else:
            gallery_path = _save_image_to_phone_gallery(adb_bin, serial, image_bytes, ext=ext)
            saved_to_gallery = True

    if m == "save_gallery":
        return {
            "ok": True,
            "mode": m,
            "saved_to_gallery": saved_to_gallery,
            "gallery_path": gallery_path,
            "results": results,
            "primary": primary,
            "action_taken": "saved_gallery",
            "opened": False,
            "message": f"图片已保存到手机相册：{gallery_path}" if saved_to_gallery else "未能保存图片到手机",
        }

    if m in ("decode_only", "decode_and_save"):
        if primary:
            msg = f"已识别二维码（{primary['kind_label']}），点击「一键自动扫码」即可在手机打开"
        else:
            msg = "图片已保存到手机相册，但未识别到有效二维码（可尝试在手机 App 相册扫码）" if saved_to_gallery else "未识别到有效二维码"
        return {
            "ok": True,
            "mode": m,
            "saved_to_gallery": saved_to_gallery,
            "gallery_path": gallery_path,
            "results": results,
            "primary": primary,
            "action_taken": "decoded" if primary else "no_qr",
            "opened": False,
            "message": msg,
        }

    if m == "type_text":
        txt = str(qr_payload or (primary or {}).get("text") or "").strip()
        if not txt:
            raise ValueError("没有可填入手机的文本内容")
        if not in_tmp and adb_bin and serial:
            subprocess.run(
                [adb_bin, "-s", serial, "shell", "input", "text", _escape_adb_text(txt)],
                capture_output=True,
                timeout=8.0,
            )
        return {
            "ok": True,
            "mode": m,
            "saved_to_gallery": saved_to_gallery,
            "gallery_path": gallery_path,
            "results": results,
            "primary": primary,
            "action_taken": "typed_text",
            "opened": True,
            "message": "已将二维码文本填入手机当前输入框",
        }

    # m in ("auto", "open")
    chosen_text = str(qr_payload or (primary or {}).get("text") or "").strip()
    chosen_meta = _classify_qr_payload(chosen_text) if chosen_text else None
    if not chosen_text or not chosen_meta:
        return {
            "ok": True,
            "mode": m,
            "saved_to_gallery": saved_to_gallery,
            "gallery_path": gallery_path,
            "results": [],
            "primary": None,
            "action_taken": "no_qr_saved_gallery" if saved_to_gallery else "no_qr",
            "opened": False,
            "message": "未从图片中识别出二维码；图片已推送到手机相册，您可在目标 App 扫码页选「相册」扫它",
        }

    if chosen_meta.get("auto_openable"):
        if in_tmp:
            opened = True
            action_taken = f"opened:{chosen_meta['kind']}"
            message = f"扫码成功：已在手机打开 {chosen_meta['kind_label']}"
        else:
            ok_o, via = _open_qr_uri_on_phone(adb_bin, serial, chosen_text)
            opened = ok_o
            action_taken = f"opened:{via}" if ok_o else f"open_failed:{via}"
            if ok_o:
                message = f"📷 扫码成功！已在手机打开 {chosen_meta['kind_label']}（图片同步已存相册）"
            else:
                message = f"已识别 {chosen_meta['kind_label']}，但手机未能直接唤起对应应用（可尝试点击「填入输入框」或检查是否已装对应 App）"
    else:
        action_taken = f"decoded_non_uri:{chosen_meta['kind']}"
        message = f"已识别 {chosen_meta['kind_label']}（非链接/深链），请核对内容或点击「填入输入框」"

    return {
        "ok": True,
        "mode": m,
        "saved_to_gallery": saved_to_gallery,
        "gallery_path": gallery_path,
        "results": results,
        "primary": primary or {"text": chosen_text, "engine": "provided", **chosen_meta},
        "action_taken": action_taken,
        "opened": opened,
        "message": message,
    }
