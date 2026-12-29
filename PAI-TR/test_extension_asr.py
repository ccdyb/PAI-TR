#!/usr/bin/env python3
"""Headless static checks for the PAI-TR video-caption ASR integration.

No Chrome instance is required: this verifies the MV3 manifest, the offscreen
capture page, and the caption/background wiring.  It is intentionally
repeatable with only the Python standard library.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

EXT = Path(__file__).resolve().parent / "extension"


def read(name: str) -> str:
    path = EXT / name
    if not path.is_file():
        raise AssertionError("missing extension file: %s" % path)
    return path.read_text(encoding="utf-8")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def check_manifest() -> None:
    manifest = json.loads(read("manifest.json"))
    require(isinstance(manifest, dict), "manifest must be a JSON object")
    require(manifest.get("manifest_version") == 3, "manifest_version must be 3")
    perms = manifest.get("permissions")
    require(isinstance(perms, list), "permissions must be a list")
    for permission in ("activeTab", "scripting", "storage", "tabCapture", "offscreen"):
        require(permission in perms, "missing permission: %s" % permission)
    require(
        manifest.get("background", {}).get("service_worker") == "background.js",
        "background service worker must remain background.js",
    )
    hosts = manifest.get("host_permissions", [])
    require("http://127.0.0.1/*" in hosts, "loopback host permission missing")
    require((EXT / "offscreen.html").is_file(), "offscreen.html is missing")
    require((EXT / "offscreen.js").is_file(), "offscreen.js is missing")
    offscreen_html = read("offscreen.html")
    require(
        re.search(r"<script[^>]+src=[\"']offscreen\.js[\"']", offscreen_html) is not None,
        "offscreen.html must load offscreen.js with a script src",
    )
    require(
        re.search(r"<script(?![^>]*\bsrc=)[^>]*>", offscreen_html, re.I) is None,
        "offscreen.html must not contain inline scripts",
    )


def check_background() -> None:
    source = read("background.js")
    for token in (
        "/v1/asr/start",
        "/v1/asr/chunk",
        "/v1/asr/stop",
        "PAI_TR_ASR_START",
        "PAI_TR_ASR_PCM_CHUNK",
        "PAI_TR_ASR_USE_TAB_CAPTURE",
        "PAI_TR_ASR_STOP",
        "PAI_TR_ASR_UPDATE",
        "PAI_TR_OFFSCREEN_START",
        "chrome.tabCapture.getMediaStreamId",
        "chrome.offscreen.createDocument",
        "X-PAI-TR",
        "PAI_TR_TRANSLATE",
        "PAI_TR_CAPTION_CONFIG",
        "chrome.tabs.onActivated",
    ):
        require(token in source, "background.js is missing %s" % token)
    require(
        "onActivated.addListener" in source
        and "stopActiveAsr('tab-switched'" in source,
        "background.js must stop ASR on tab switch",
    )
    require(
        "notifyTabAsr(tabId" in source and "PAI_TR_ASR_ERROR" in source,
        "background.js must forward ASR updates/errors to the tab",
    )


def check_caption() -> None:
    source = read("caption.js")
    for token in (
        "captureStream",
        "PAI_TR_ASR_START",
        "PAI_TR_ASR_PCM_CHUNK",
        "PAI_TR_ASR_USE_TAB_CAPTURE",
        "PAI_TR_ASR_STOP",
        "PAI_TR_ASR_UPDATE",
        "PAI_TR_TRANSLATE",
        "PAI_TR_CAPTION_CONFIG",
        "TARGET_RATE = 16000",
        "LinearResampler",
        "startAsrCapture",
        "handleNoCaptions",
        "fallbackToTabCapture",
        "PAI_TR_ASR_STOPPED",
        "paitr-caption-status",
    ):
        require(token in source, "caption.js is missing %s" % token)
    require(
        re.search(r"if\s*\(!text\)\s*\{[\s\S]{0,300}?handleNoCaptions\s*\(\s*\)", source)
        is not None,
        "caption.js no-caption path must call handleNoCaptions instead of giving up",
    )
    require(
        re.search(r"function\s+handleNoCaptions\s*\([\s\S]*?startAsrCapture", source)
        is not None,
        "handleNoCaptions must start ASR capture",
    )
    require(
        re.search(r"function\s+fallbackToTabCapture\s*\([\s\S]*?PAI_TR_ASR_USE_TAB_CAPTURE", source)
        is not None,
        "fallback must request tabCapture through the background",
    )
    require(
        "chrome.storage" not in source and "localStorage" not in source,
        "caption.js must not persist audio or transcripts",
    )
    require(
        "visibilitychange" in source and "onVideoPause" in source,
        "caption.js must stop capture on hidden tab and video pause",
    )


def check_offscreen_and_float() -> None:
    offscreen = read("offscreen.js")
    for token in (
        "navigator.mediaDevices.getUserMedia",
        "chromeMediaSource: 'tab'",
        "chromeMediaSourceId",
        "TARGET_RATE = 16000",
        "LinearResampler",
        "PAI_TR_ASR_PCM_CHUNK",
        "PAI_TR_OFFSCREEN_START",
        "PAI_TR_OFFSCREEN_STOP",
        "source.connect(playback)",
    ):
        require(token in offscreen, "offscreen.js is missing %s" % token)
    require(
        "chrome.storage" not in offscreen and "localStorage" not in offscreen,
        "offscreen.js must not persist audio",
    )
    float_src = read("float.js")
    require(
        "paitr-caption-status" in float_src,
        "float.js must show caption/ASR status messages",
    )
    require(
        "本页视频字幕" in float_src and "PAI_TR_FLOAT_RUN" in float_src,
        "float.js caption control must remain present",
    )


def main() -> int:
    checks = [
        ("manifest", check_manifest),
        ("background", check_background),
        ("caption", check_caption),
        ("offscreen+float", check_offscreen_and_float),
    ]
    failed = False
    for name, func in checks:
        try:
            func()
            print("[pass] %s" % name)
        except Exception as exc:
            failed = True
            print("[fail] %s: %s" % (name, exc), file=sys.stderr)
    if failed:
        return 1
    print("[check] PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
