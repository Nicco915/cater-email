"""Capture genuine viewport screenshots for the v5 browser follow-up.

No full-page stitching: navigate, set a viewport, scroll an element into view,
verify scrollY / element visibility, capture the viewport, and record hashes.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path

OUT = Path(__file__).resolve().parent / "evidence"
OUT.mkdir(parents=True, exist_ok=True)
URLS = json.loads(Path("/tmp/p4v5/followup-urls.json").read_text())
PAGES = {
    "main": "fb63c440-2fb9-4514-9b81-a80b6ab0196a",
    "preview_before": "7bfe161a-54eb-49af-876b-66d16429780e",
    "preview_after": "5b993eaf-04a9-488a-8126-a62f795f96e7",
    "off": "47fbba28-a135-4ea0-8968-c9fa70c86b30",
    "restored": "fc3ff74b-e667-4501-8f98-ef720d450f41",
    "retained": "e7a159e5-58aa-4b2b-a19d-ae4f2974908a",
    "preview_same": "1997e9ab-2ed8-4eec-b261-2ecf55d55192",
}
SCENARIOS = {
    "e2e_record": ("main", ["追溯链", "确认快照", "固定模板契约"]),
    "e2e_cell": ("main", ["追溯链", "确认快照", "固定模板契约"]),
    "machine_good_record": ("main", ["追溯链", "结构化计算输入"]),
    "machine_good_cell": ("main", ["追溯链", "结构化计算输入"]),
    "machine_missing_mail": ("main", ["追溯链", "来源邮件文件缺失"]),
    "machine_wrong_record": ("main", ["追溯链", "WRONG_UNIT", "权威维度"]),
    "machine_wrong_cell": ("main", ["追溯链", "WRONG_UNIT", "权威维度"]),
    "template_drift": ("main", ["追溯链", "当前固定模板版本漂移"]),
    "artifact_tamper": ("main", ["追溯链", "产物字节哈希"]),
    "preflight": ("main", ["清空测试任务数据", "当前不可清空"]),
    "cross_ticket": ("main", ["Trace target"]),
    "preview_before": ("preview_before", ["采用前 / 采用后预览", "本票 stage"]),
    "preview_after": ("preview_after", ["已 stage（未采用）", "采用前 / 采用后预览"]),
    "off": ("off", ["ai.mode = off", "模型分析未启用"]),
    "restored": ("restored", ["全部", "恢复"]),
    "retained": ("retained", ["未恢复", "恢复清单"]),
    "preview_after_same": ("preview_same", ["已 stage（未采用）", "采用前 / 采用后预览"]),
}
RECORDS = []


def run(args, timeout=60):
    return subprocess.run(["orca", *args], capture_output=True, text=True,
                          timeout=timeout)


def call(args, timeout=60):
    completed = run(args, timeout)
    try:
        data = json.loads(completed.stdout)
    except ValueError:
        return {"ok": False, "error": completed.stdout[-500:]}
    return data


def js(page, expression):
    data = call(["eval", "--page", page, "--expression", expression, "--json"])
    if not data.get("ok"):
        return {"error": data.get("error")}
    value = (data.get("result") or {}).get("result")
    try:
        return json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return value


def goto(page, url):
    return call(["goto", "--page", page, "--url", url, "--json"], 60)


def viewport(page):
    return call(["viewport", "--page", page, "--width", "1440",
                 "--height", "900", "--scale", "1", "--json"], 30)


def screenshot(page):
    data = call(["screenshot", "--page", page, "--json"], 30)
    if not data.get("ok"):
        raise RuntimeError(f"screenshot failed: {data}")
    path = Path(data["result"]["path"])
    return path


def png_info(path: Path):
    data = path.read_bytes()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return {"bytes": len(data), "dimensions": None}
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return {"bytes": len(data), "dimensions": [width, height],
            "sha256": hashlib.sha256(data).hexdigest()}


def scroll_target(page, target):
    expression = """(() => {
      const t = %s;
      const walker = document.createTreeWalker(document.body,
        NodeFilter.SHOW_TEXT, null);
      let node = null, el = null;
      while ((node = walker.nextNode())) {
        if ((node.textContent || '').includes(t)) { el = node.parentElement;
          break; }
      }
      if (!el) return {found:false, scrollY:window.scrollY,
        scrollHeight:document.documentElement.scrollHeight,
        innerHeight:innerHeight};
      el.scrollIntoView({block:'start', inline:'nearest'});
      const r = el.getBoundingClientRect();
      return {found:true, scrollY:window.scrollY,
        scrollHeight:document.documentElement.scrollHeight,
        innerHeight:innerHeight, top:r.top, bottom:r.bottom,
        visible: r.top >= 0 && r.top < innerHeight,
        text:(el.innerText || el.textContent || '').trim().slice(0,240)};
    })()""" % json.dumps(target)
    return js(page, expression)


def visible_snippet(page):
    expression = """(() => {
      const a = document.elementFromPoint(innerWidth / 2, 80);
      const b = document.elementFromPoint(innerWidth / 2, innerHeight - 100);
      return {top: a ? (a.innerText || a.textContent || '').trim().slice(0,300) : '',
              bottom: b ? (b.innerText || b.textContent || '').trim().slice(0,300) : '',
              y: window.scrollY};
    })()"""
    return js(page, expression)


def main() -> int:
    only = sys.argv[1:] or None
    for scenario, (page_key, targets) in SCENARIOS.items():
        if only and scenario not in only:
            continue
        page = PAGES[page_key]
        url = URLS[scenario]
        navigated = goto(page, url)
        time.sleep(0.4)
        set_vp = viewport(page)
        time.sleep(0.2)
        metrics = js(page, "({y:window.scrollY,h:document.documentElement.scrollHeight,ih:innerHeight,url:location.href})")
        seen_hashes = set()
        for index, target in enumerate(targets, 1):
            scrolled = scroll_target(page, target)
            time.sleep(0.35)
            candidates = []
            y = scrolled.get("scrollY", 0) if isinstance(scrolled, dict) else 0
            height = int((metrics or {}).get("h") or 0)
            viewport_h = int((metrics or {}).get("ih") or 900)
            max_y = max(0, height - viewport_h)
            candidates.append(("target", y))
            if y + 650 <= max_y:
                candidates.append(("next", y + 650))
            elif y - 650 >= 0:
                candidates.append(("prev", y - 650))
            if max_y > 1200:
                mid = int(max_y * 0.55)
                if mid not in [c[1] for c in candidates]:
                    candidates.append(("middle", mid))
            for suffix, y_scroll in candidates:
                actual = js(page, f"window.scrollTo(0,{int(y_scroll)}); window.scrollY")
                time.sleep(0.3)
                current = js(page, "({y:window.scrollY,h:document.documentElement.scrollHeight,ih:innerHeight})")
                snippet = visible_snippet(page)
                source = screenshot(page)
                name = (f"{scenario}-{index}-{suffix}-"
                        f"{re.sub(r'[^A-Za-z0-9]+','_',target).strip('_')[:24]}")
                dest = OUT / f"{name}.png"
                dest.write_bytes(source.read_bytes())
                info = png_info(dest)
                if info.get("sha256") in seen_hashes:
                    continue
                seen_hashes.add(info.get("sha256"))
                record = {
                    "scenario": scenario, "target": target, "index": index,
                    "viewport_label": suffix, "url": url, "page": page,
                    "page_key": page_key,
                    "goto_ok": bool(navigated.get("ok")),
                    "viewport_set_ok": bool(set_vp.get("ok")),
                    "metrics_before": metrics, "scroll": scrolled,
                    "metrics_after": current, "requested_y": int(y_scroll),
                    "visible_snippet": snippet,
                    "screenshot": str(dest.relative_to(Path(__file__).resolve().parent)),
                    "png": info,
                }
                RECORDS.append(record)
                print(json.dumps(record, ensure_ascii=False))
    (Path(__file__).resolve().parent / "capture.json").write_text(
        json.dumps(RECORDS, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8")
    return 0 if all(r["scroll"].get("found") for r in RECORDS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
