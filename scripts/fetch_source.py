#!/usr/bin/env python3
import argparse
import io
import os
import re
import sys
import urllib.error
import urllib.request
from html.parser import HTMLParser
from urllib.parse import urljoin

USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"


class ArticleHTMLParser(HTMLParser):
    SKIP_TAGS = {"script", "style", "nav", "footer", "header", "aside", "noscript", "svg"}

    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.skip_depth = 0
        self.in_title = False
        self.title_parts: list[str] = []
        self.text_parts: list[str] = []
        self.images: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs):
        attr_dict = dict(attrs)
        if tag in self.SKIP_TAGS:
            self.skip_depth += 1
            return
        if tag == "title":
            self.in_title = True
        if tag == "math" and attr_dict.get("alttext"):
            self.text_parts.append(f" {attr_dict['alttext']} ")
            self.skip_depth += 1
            return
        if tag in ("img", "object", "embed") and self.skip_depth == 0:
            src = attr_dict.get("src") or attr_dict.get("data") or attr_dict.get("data-src") or ""
            if src and not src.startswith("data:"):
                self.images.append((
                    urljoin(self.base_url, src),
                    attr_dict.get("class") or "",
                    attr_dict.get("alt") or attr_dict.get("aria-label") or "",
                ))
        if tag in ("p", "div", "section", "h1", "h2", "h3", "h4", "li", "tr", "br"):
            self.text_parts.append("\n")

    def handle_endtag(self, tag: str):
        if tag in self.SKIP_TAGS and self.skip_depth > 0:
            self.skip_depth -= 1
        elif tag == "math" and self.skip_depth > 0:
            self.skip_depth -= 1
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data: str):
        if self.in_title:
            self.title_parts.append(data)
        if self.skip_depth == 0:
            self.text_parts.append(data)


def normalize_arxiv_url(url: str) -> tuple[str, str | None]:
    m = re.search(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5}(?:v\d+)?)", url)
    if not m:
        return url, None
    arxiv_id = m.group(1)
    return f"https://arxiv.org/html/{arxiv_id}", arxiv_id


def http_get(url: str, timeout: int = 20) -> tuple[int, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""
    except Exception:
        return 0, b""


def pick_best_image(images: list[tuple[str, str, str]], is_arxiv: bool) -> str | None:
    scored = []
    for full_url, cls, alt in images:
        low = full_url.lower()
        if any(bad in low for bad in ("logo", "icon", "avatar", "badge", "sprite", "tracker", "pixel")):
            continue
        score = 0
        if is_arxiv and ("ltx_graphics" in cls.lower() or re.search(r"fig|arch|overview|pipeline|model", low + alt.lower())):
            score += 10
        if any(ext in low for ext in (".png", ".jpg", ".jpeg", ".webp", ".svg")):
            score += 2
        scored.append((score, full_url))
    if not scored:
        return None
    scored.sort(key=lambda x: x[0], reverse=True)
    return scored[0][1]


def save_image(img_url: str, out_png: str) -> bool:
    import subprocess
    import tempfile
    code, data = http_get(img_url, timeout=15)
    if code != 200 or len(data) < 1024:
        return False
    os.makedirs(os.path.dirname(out_png), exist_ok=True)
    try:
        if img_url.lower().endswith(".svg") or b"<svg" in data[:512]:
            with tempfile.NamedTemporaryFile(suffix=".svg", delete=False) as tmp:
                tmp.write(data)
                tmp_svg = tmp.name
            try:
                subprocess.run(["rsvg-convert", "-o", out_png, tmp_svg], check=True, timeout=15)
            finally:
                if os.path.exists(tmp_svg):
                    os.remove(tmp_svg)
        else:
            from PIL import Image
            im = Image.open(io.BytesIO(data)).convert("RGB")
            if im.width < 120 or im.height < 120:
                return False
            im.save(out_png, "PNG")
        return os.path.exists(out_png) and os.path.getsize(out_png) > 2048
    except Exception:
        return False


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--task-id", required=True)
    p.add_argument("--url", required=True)
    p.add_argument("--skip-image", action="store_true")
    args = p.parse_args()

    raw_path = f"/opt/hermes/data/raw/{args.task_id}.txt"
    img_path = f"/opt/hermes/data/images/{args.task_id}.png"
    os.makedirs(os.path.dirname(raw_path), exist_ok=True)

    target_url, arxiv_id = normalize_arxiv_url(args.url)
    code, body = http_get(target_url, timeout=20)
    if code != 200 and arxiv_id:
        target_url = f"https://arxiv.org/abs/{arxiv_id}"
        code, body = http_get(target_url, timeout=20)

    if code in (401, 403, 429, 503):
        print(f"FETCH_STATUS: HTTP_{code} (use web_extract)")
        sys.exit(0)
    if code != 200:
        print(f"FETCH_STATUS: HTTP_{code}")
        sys.exit(0)

    html = body.decode("utf-8", errors="replace")
    parser = ArticleHTMLParser(target_url)
    parser.feed(html)

    title = re.sub(r"\s+", " ", "".join(parser.title_parts)).strip()
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in "".join(parser.text_parts).splitlines()]
    clean_text = "\n".join(ln for ln in lines if ln)

    if len(clean_text) < 400:
        print("FETCH_STATUS: EMPTY_OR_JS_ONLY (use web_extract)")
        sys.exit(0)

    truncated = clean_text[:12000]
    with open(raw_path, "w", encoding="utf-8") as f:
        f.write(f"SOURCE_URL: {target_url}\nTITLE: {title}\n\n{truncated}")

    img_status = "skipped"
    if not args.skip_image:
        if os.path.exists(img_path) and os.path.getsize(img_path) > 2048:
            img_status = f"exists ({img_path})"
        else:
            best_img = pick_best_image(parser.images, is_arxiv=bool(arxiv_id))
            if best_img and save_image(best_img, img_path):
                img_status = f"saved ({img_path}) from {best_img}"
            else:
                img_status = "not_found"

    print("FETCH_STATUS: OK")
    print(f"FINAL_URL: {target_url}")
    print(f"RAW_FILE: {raw_path} ({len(truncated)} chars)")
    print(f"IMAGE_STATUS: {img_status}")


if __name__ == "__main__":
    main()
