#!/usr/bin/env python3
"""清理语音转写后残留的音频文件（管理员要求：转成文字后删除语音文件，避免占磁盘）。

正常链路不落盘：voice_stt.py 在内存里下载 -> local_stt.py 用自动删除的临时文件转写。
本脚本兜底清理手动转写 / openab 附件 / agy 媒体缓存留下的音频，cron 每 10 分钟跑一次。
只删音频（按扩展名 + mime 判定），只删超过 MIN_AGE 秒的，避免删掉正在转写的文件。
"""
import glob, os, subprocess, sys, time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MIN_AGE = int(os.environ.get("VOICE_CLEAN_MIN_AGE", "300"))
EXT = (".m4a", ".mp4", ".ogg", ".oga", ".opus", ".webm", ".wav", ".mp3", ".aac", ".amr", ".3gp", ".bin")
PATTERNS = [
    "/tmp/voice_*", "/tmp/audio_message*", "/tmp/voicetx/*", "/tmp/slack_audio*",
    BASE + "/workspace/audio_message*", BASE + "/workspace/voice_*",
    BASE + "/agy/homes/*/.gemini/antigravity-cli/brain/*/.tempmediaStorage/*",
]


def is_audio(p):
    if not p.lower().endswith(EXT):
        return False
    try:
        mt = subprocess.run(["file", "-b", "--mime-type", p], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return True
    return mt.startswith(("audio/", "video/")) or "octet-stream" in mt


def main(dry=False):
    now, freed, n = time.time(), 0, 0
    for pat in PATTERNS:
        for p in glob.glob(pat):
            try:
                st = os.stat(p)
                if not os.path.isfile(p) or now - st.st_mtime < MIN_AGE or not is_audio(p):
                    continue
                if not dry:
                    os.remove(p)
                freed += st.st_size; n += 1
                print(time.strftime("%F %T"), "deleted" if not dry else "would delete", p, st.st_size, flush=True)
            except FileNotFoundError:
                pass
            except Exception as e:
                print("ERR", p, e, file=sys.stderr)
    if n:
        print(time.strftime("%F %T"), "voice_cleanup: %d files, %.1f KB" % (n, freed / 1024), flush=True)


if __name__ == "__main__":
    main(dry="--dry-run" in sys.argv)
