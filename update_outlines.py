#!/usr/bin/env python3
"""Fetch newly published weekly meeting outlines from wol.jw.org and update outlines.json."""
import datetime
import html as htmllib
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT_PATH = ROOT / "outlines.json"
USER_AGENT = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15"
ALLOWED_HOST = "wol.jw.org"


def fetch_html(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST:
        raise ValueError(f"Blocked host: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ko,en;q=0.8"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def clean_text(raw: str) -> str:
    s = re.sub(r"<br\s*/?>", "\n", raw)
    s = re.sub(r"<[^>]+>", "", s)
    s = htmllib.unescape(s)
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in s.split("\n")]
    lines = [ln for ln in lines if ln and ln != "답을 적는 칸"]
    return "\n".join(lines).strip()


def extract_article_blocks(page_html: str, kind: str):
    art_match = re.search(r"<article[^>]*>(.*?)</article>", page_html, re.S)
    body = art_match.group(1) if art_match else page_html
    body = re.sub(r"<(script|style|noscript|textarea|button|svg)[^>]*>.*?</\1>", "", body, flags=re.S | re.I)

    title = ""
    subtitle = ""
    blocks = []

    hdr = re.search(r"<header[^>]*>(.*?)</header>", body, re.S | re.I)
    if hdr:
        hdr_text = clean_text(hdr.group(1))
        hdr_lines = [ln.strip() for ln in hdr_text.split("\n") if ln.strip()]
        if hdr_lines:
            title = hdr_lines[0]
            if len(hdr_lines) > 1:
                subtitle = " · ".join(hdr_lines[1:3])
        body_after = body[hdr.end() :]
    else:
        body_after = body

    seen = set()
    pattern = re.compile(r"<(h[1-4]|p|li)(\b[^>]*)>(.*?)</\1>", re.S | re.I)
    for m in pattern.finditer(body_after):
        tag = m.group(1).lower()
        attrs = m.group(2) or ""
        text = clean_text(m.group(3))
        if not text or text in {"답을 적는 칸", "복사", "공유", "닫기", "인쇄"}:
            continue
        if len(text) > 500 and kind == "weekend":
            continue
        if re.search(r'class="[^"]*\b(scalableui|altCaption|imgCaption|figcaption|footnote)\b', attrs, re.I):
            continue
        if text in seen:
            continue
        seen.add(text)

        if tag == "h2":
            blocks.append({"type": "section", "text": text})
        elif tag in ("h1", "h3", "h4"):
            blocks.append({"type": "heading", "text": text})
        elif tag == "li":
            blocks.append({"type": "item", "text": text, "note": ""})
        else:
            if re.fullmatch(r"\(\d+분\)(?:\s*\S.*)?", text) and blocks and blocks[-1]["type"] in ("heading", "section"):
                if re.fullmatch(r"\(\d+분\)", text):
                    blocks[-1]["text"] = f"{blocks[-1]['text']} {text}"
                else:
                    blocks.append({"type": "meta", "text": text})
                continue
            if kind == "weekend":
                is_q = bool(re.match(r"^\d+(?:-\d+)?\.\s", text))
                is_theme = text.startswith("“") or text.startswith('"') or text == "요점"
                if is_q:
                    blocks.append({"type": "item", "text": text, "note": ""})
                elif is_theme or len(text) <= 90:
                    blocks.append({"type": "meta", "text": text})
                else:
                    continue
            else:
                blocks.append({"type": "item", "text": text, "note": ""})
        if len(blocks) >= 120:
            break

    if not title:
        t_match = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.S | re.I)
        if t_match:
            title = clean_text(t_match.group(1)).split("—")[0].strip()

    if kind == "weekend" and subtitle:
        parts = [p.strip() for p in subtitle.split("·") if p.strip()]
        if len(parts) >= 2:
            title = f"{title} · {parts[-1]}"
            subtitle = " · ".join(parts[:-1])

    return title, subtitle, blocks


def main():
    if OUT_PATH.exists():
        data = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    else:
        data = {"updatedAt": "", "weeks": {}}

    weeks = data.setdefault("weeks", {})
    today = datetime.date.today()
    # Check from 2 weeks ago through 40 weeks ahead
    target_keys = []
    seen_wk = set()
    for offset in range(-2, 41):
        dt = today + datetime.timedelta(weeks=offset)
        y, w, _ = dt.isocalendar()
        key = f"{y}-W{w:02d}"
        if key not in seen_wk:
            seen_wk.add(key)
            target_keys.append((y, w, key))

    added = 0
    for y, w, key in target_keys:
        existing = weeks.get(key, {})
        if "midweek" in existing and "weekend" in existing:
            continue
        url = f"https://wol.jw.org/ko/wol/meetings/r8/lp-ko/{y}/{w}"
        try:
            wh = fetch_html(url)
        except Exception:
            continue
        links = list(dict.fromkeys(re.findall(r'href="(/ko/wol/d/r8/lp-ko/\d+)"', wh)))
        if not links:
            continue
        entry = dict(existing)
        for lnk in links[:2]:
            doc_id = lnk.rsplit("/", 1)[-1]
            kind = "midweek" if doc_id.startswith("2020") else "weekend"
            if kind in entry:
                continue
            try:
                ph = fetch_html("https://wol.jw.org" + lnk)
                title, subtitle, blocks = extract_article_blocks(ph, kind)
                if blocks:
                    entry[kind] = {
                        "title": title,
                        "subtitle": subtitle,
                        "sourceUrl": "https://wol.jw.org" + lnk,
                        "blocks": blocks,
                    }
                    added += 1
            except Exception:
                continue
        if entry:
            weeks[key] = entry
        time.sleep(0.1)

    if added > 0 or not OUT_PATH.exists():
        # Keep sorted keys
        data["updatedAt"] = today.isoformat()
        data["weeks"] = dict(sorted(weeks.items()))
        OUT_PATH.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Updated outlines.json: +{added} new outlines, total {len(data['weeks'])} weeks")
    else:
        print("No new outlines found.")


if __name__ == "__main__":
    main()
