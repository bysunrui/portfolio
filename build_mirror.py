#!/usr/bin/env python3
"""Build a static, anonymous mirror of Rui's published portfolio.

No CMS credentials are accepted. Only the production public projection and its
allowlisted frontend files and explicitly referenced public asset paths are read.
The build is all-or-nothing; existing Pages deployment is not touched here.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "https://portfolio.bysunrui.workers.dev"
HOST = "portfolio.bysunrui.workers.dev"
SNAPSHOT = "/api/public"
STATIC = {
    "/index.html": {"text/html"},
    "/work.html": {"text/html"},
    "/style.css": {"text/css"},
    "/app.js": {"text/javascript", "application/javascript"},
    "/duck-loader.css": {"text/css"},
    "/duck-loader.js": {"text/javascript", "application/javascript"},
    **{"/assets/" + name + ".svg": {"image/svg+xml"} for name in
       ("favicon", "face-mark", "home-face-mark", "hero-mark")},
    **{"/assets/fonts/" + name + ".woff":
       {"font/woff", "application/font-woff", "application/x-font-woff", "application/octet-stream"}
       for name in ("dm-sans-regular", "dm-sans-bold", "fraunces-bold")},
    **{"/assets/fonts/" + name + "-OFL.txt": {"text/plain", "application/octet-stream"}
       for name in ("DM-Sans", "Fraunces")},
}
EXTENSIONS = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "image/gif": ".gif", "video/mp4": ".mp4", "video/webm": ".webm",
    "application/pdf": ".pdf",
}
MEDIA = re.compile(r"/media/[A-Za-z0-9_.-]{1,160}\Z")
PROJECT_ASSET = re.compile(r"/assets/projects/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\Z")
PROJECT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
UNSAFE = re.compile(r"[\x00-\x20\x7f\\]")
SNAPSHOT_FIELDS = {"projects", "profile", "cvs", "settings", "portfolioOrder"}
PROJECT_TEXT = set("name category indexCategory indexCategoryZh year role deliverables credit overview contribution outcome".split())
PROJECT_FIELDS = PROJECT_TEXT | set("id visible published cn visibility cover poster galleryMode images blocks".split())
PROFILE_FIELDS = set("name nameZh headline headlineZh title titleZh period educationEn educationCn school schoolZh degree degreeZh copyright introEn introZh en cn email linkedin cvs".split())
FLAG_FIELDS = PROJECT_TEXT | set("cover poster images blocks gallery".split())
SETTINGS_FIELDS = set("defaultLanguage rememberLanguage showLanguage showNumber showCategory showDivider showHover".split())
MAX_MEDIA_BYTES = 64 * 1024 * 1024
MAX_SITE_BYTES = 850 * 1024 * 1024


class MirrorError(RuntimeError):
    pass


@dataclass(frozen=True)
class Blob:
    data: bytes
    mime: str


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def local_media_path(path):
    return (isinstance(path, str) and
            bool(MEDIA.fullmatch(path) or PROJECT_ASSET.fullmatch(path))
            and all(part not in ("", ".", "..") for part in path[1:].split("/")))


def fetch(path):
    """One credential-free HTTP client, no redirects and no URL substitution."""
    if path not in STATIC and path != SNAPSHOT and not local_media_path(path):
        raise MirrorError("Unapproved fetch path")
    limit = MAX_MEDIA_BYTES if local_media_path(path) else 4 * 1024 * 1024
    request = Request(ORIGIN + path, headers={
        "User-Agent": "Rui-Public-Portfolio-Mirror/1.0",
        "Accept": "*/*", "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
    })
    for attempt in range(3):
        try:
            with build_opener(NoRedirect()).open(request, timeout=45) as response:
                if response.status != 200 or response.geturl() != ORIGIN + path:
                    raise MirrorError("Unexpected response URL or status")
                if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                    raise MirrorError("Unexpected compressed response")
                length = response.headers.get("Content-Length")
                if length is not None and (not length.isdigit() or int(length) > limit):
                    raise MirrorError("Response size limit exceeded")
                data = response.read(limit + 1)
                if not data or len(data) > limit or (length is not None and len(data) != int(length)):
                    raise MirrorError("Empty, oversized or incomplete response")
                return Blob(data, response.headers.get_content_type().lower())
        except HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise MirrorError(f"Public source returned status {exc.code}") from None
        except (URLError, TimeoutError, OSError):
            if attempt == 2:
                raise MirrorError("Public source network request failed") from None
        time.sleep(2 ** attempt)
    raise MirrorError("Public source unavailable")


def check_object(obj, fields, label, required=()):
    if not isinstance(obj, dict) or not set(obj) <= fields or not set(required) <= set(obj):
        raise MirrorError(f"Unexpected {label} schema; no deployment produced")


def check_array(value, label):
    if not isinstance(value, list):
        raise MirrorError(f"Unexpected {label} collection")


def check_text(value, label):
    if not isinstance(value, str):
        raise MirrorError(f"Unexpected {label} field")


def check_text_fields(obj, fields):
    for key in fields & obj.keys():
        val = obj[key]
        if key == "deliverables" and isinstance(val, list) and all(isinstance(x, str) for x in val):
            continue
        check_text(val, key)


def parse_https(value):
    check_text(value, "URL")
    if not value or len(value) > 4096 or UNSAFE.search(value):
        raise MirrorError("Unsafe public asset or link")
    try:
        url = urlsplit(value)
        if url.scheme.lower() != "https" or not url.hostname or url.username is not None or url.password is not None:
            raise ValueError()
        # Force validation of malformed/out-of-range ports.
        _ = url.port
        return url
    except ValueError:
        raise MirrorError("Invalid HTTPS URL") from None


def media_location(value):
    check_text(value, "media URL")
    if len(value) > 4096 or UNSAFE.search(value):
        raise MirrorError("Unsafe media URL")
    if value.lower().startswith("https://"):
        url = parse_https(value)
        if url.hostname.lower().rstrip(".") != HOST:
            return None  # Preserve external HTTPS references; never fetch arbitrary hosts.
        if url.netloc.lower() != HOST or url.query or url.fragment:
            raise MirrorError("Unexpected source-host media URL")
        value = url.path
    if not value.startswith("/"):
        value = "/" + value
    if not local_media_path(value):
        raise MirrorError("Media URL is not a canonical public asset path")
    return value


def check_media_item(item, add):
    if isinstance(item, str):
        add(item)
    else:
        check_object(item, {"src", "poster", "alt"}, "media item", {"src"})
        for key in ("src", "poster"):
            if key in item:
                add(item[key])
        if "alt" in item:
            check_text(item["alt"], "alt text")


def project_media(data, transform):
    """Visit only explicit public schema media positions (not text or inventory)."""
    for project in data["projects"]:
        for key in ("cover", "poster"):
            if key in project:
                item = project[key]
                project[key] = transform(item) if isinstance(item, str) else rewrite_item(item, transform)
        project["images"] = [transform(item) if isinstance(item, str) else rewrite_item(item, transform)
                             for item in project["images"]]
        for block in project["blocks"]:
            for key in ("src", "poster"):
                if key in block:
                    block[key] = transform(block[key])
            if "images" in block:
                block["images"] = [transform(item) if isinstance(item, str) else rewrite_item(item, transform)
                                   for item in block["images"]]
    for cvs in (data["cvs"], data["profile"]["cvs"]):
        for cv in cvs:
            cv["url"] = transform(cv["url"])


def rewrite_item(item, transform):
    result = dict(item)
    for key in ("src", "poster"):
        if key in result:
            result[key] = transform(result[key])
    return result


def decode_snapshot(blob):
    if blob.mime != "application/json":
        raise MirrorError("Public endpoint did not return JSON")
    try:
        data = json.loads(blob.data)
    except (UnicodeError, ValueError):
        raise MirrorError("Invalid public JSON") from None
    check_object(data, SNAPSHOT_FIELDS, "public snapshot", SNAPSHOT_FIELDS)
    check_array(data["projects"], "projects")
    check_array(data["portfolioOrder"], "project order")
    check_array(data["cvs"], "CVs")
    check_object(data["profile"], PROFILE_FIELDS, "profile", {"cvs"})
    check_object(data["settings"], SETTINGS_FIELDS, "settings")
    check_text_fields(data["profile"], PROFILE_FIELDS - {"cvs"})
    if "linkedin" in data["profile"]:
        parse_https(data["profile"]["linkedin"])
    if "email" in data["profile"] and not re.fullmatch(r"[^\s\x00-\x1f\x7f@<>:/?#]+@[^\s\x00-\x1f\x7f@<>:/?#]+\.[^\s\x00-\x1f\x7f@<>:/?#]+", data["profile"]["email"]):
        raise MirrorError("Invalid public email")
    if any(not isinstance(v, (str, bool)) for v in data["settings"].values()):
        raise MirrorError("Unexpected public settings")
    if len(data["projects"]) > 500:
        raise MirrorError("Project count limit exceeded")
    ids = set()
    refs = set()
    external = set()

    def add(value):
        path = media_location(value)
        (refs if path is not None else external).add(path if path is not None else value)

    def cvs_check(cvs):
        check_array(cvs, "profile CVs")
        for cv in cvs:
            check_object(cv, {"name", "language", "url", "visible", "published"}, "CV",
                         {"name", "language", "url", "visible", "published"})
            check_text(cv["name"], "CV name")
            if cv["visible"] is not True or cv["published"] is not True or cv["language"] not in ("en", "cn", "zh", "EN", "中"):
                raise MirrorError("Unexpected non-public or invalid CV")
            add(cv["url"])

    cvs_check(data["cvs"])
    cvs_check(data["profile"]["cvs"])
    if data["cvs"] != data["profile"]["cvs"]:
        raise MirrorError("Public CV aliases disagree")
    for project in data["projects"]:
        check_object(project, PROJECT_FIELDS, "project", {"id", "name", "visible", "published", "cn",
                                                          "visibility", "galleryMode", "images", "blocks"})
        check_text(project["id"], "project ID")
        if not PROJECT_ID.fullmatch(project["id"]) or project["id"] in ids:
            raise MirrorError("Invalid or duplicate project ID")
        ids.add(project["id"])
        if project["visible"] is not True or project["published"] is not True:
            raise MirrorError("Unexpected non-public project")
        check_text_fields(project, PROJECT_TEXT)
        check_object(project["cn"], PROJECT_TEXT - {"name"}, "project translation")
        check_text_fields(project["cn"], PROJECT_TEXT)
        check_object(project["visibility"], FLAG_FIELDS, "visibility flags")
        if any(not isinstance(v, bool) for v in project["visibility"].values()):
            raise MirrorError("Unexpected visibility flag")
        flags = project["visibility"]
        for key in PROJECT_TEXT - {"name"}:
            if flags.get(key) is False and (key in project or key in project["cn"]):
                raise MirrorError("Hidden project field appeared in public projection")
        for key in ("cover", "poster"):
            if key in project:
                if flags.get(key) is False:
                    raise MirrorError("Hidden project media appeared in public projection")
                check_media_item(project[key], add)
        check_array(project["images"], "legacy gallery")
        check_array(project["blocks"], "gallery blocks")
        if project["galleryMode"] not in ("legacy", "blocks"):
            raise MirrorError("Unexpected gallery mode")
        if ((project["galleryMode"] == "legacy" and project["blocks"])
                or (project["galleryMode"] == "blocks" and project["images"])
                or (flags.get("images") is False and project["images"])
                or ((flags.get("gallery") is False or flags.get("blocks") is False) and
                    (project["images"] or project["blocks"]))):
            raise MirrorError("Inconsistent or hidden public gallery")
        for item in project["images"]:
            check_media_item(item, add)
        for block in project["blocks"]:
            block_type = block.get("type") if isinstance(block, dict) else None
            fields = {"type", "visible"}
            if block_type in ("single", "double", "triple", "image-text"):
                fields.add("images")
            if block_type in ("text", "image-text"):
                fields.update(("en", "cn"))
            if block_type == "video":
                fields.update(("src", "poster", "autoplay", "loop", "muted", "controls"))
            if block_type not in ("single", "double", "triple", "image-text", "text", "video"):
                raise MirrorError("Unexpected gallery block type")
            check_object(block, fields, "gallery block", {"type", "visible"})
            if block["visible"] is not True:
                raise MirrorError("Hidden gallery block appeared in public projection")
            check_text_fields(block, {"en", "cn"})
            for key in ("src", "poster"):
                if key in block:
                    add(block[key])
            if "images" in block:
                check_array(block["images"], "block media")
                for item in block["images"]:
                    check_media_item(item, add)
            for key in ("autoplay", "loop", "muted", "controls"):
                if key in block and not isinstance(block[key], bool):
                    raise MirrorError("Invalid video flag")
    if any(not isinstance(x, str) for x in data["portfolioOrder"]) or data["portfolioOrder"] != [p["id"] for p in data["projects"]]:
        raise MirrorError("Unexpected public project order")
    return data, refs, external


def signature_ok(blob):
    b = blob.data
    t = blob.mime
    if t == "image/jpeg":
        return b.startswith(b"\xff\xd8\xff")
    if t == "image/png":
        return b.startswith(b"\x89PNG\r\n\x1a\n")
    if t == "image/webp":
        return b[:4] == b"RIFF" and b[8:12] == b"WEBP"
    if t == "image/gif":
        return b.startswith((b"GIF87a", b"GIF89a"))
    if t == "video/mp4":
        return b[4:8] == b"ftyp"
    if t == "video/webm":
        return b.startswith(b"\x1a\x45\xdf\xa3")
    if t == "application/pdf":
        return b.startswith(b"%PDF-")
    return False


def require_single(text, original, replacement):
    if text.count(original) != 1:
        raise MirrorError("Public frontend initialization changed; review mirror adapter")
    return text.replace(original, replacement)


def patch_app(blob):
    text = blob.data.decode("utf-8")
    text = require_single(text, "const draftPreview=params.get('preview')==='1';", "const draftPreview=false;")
    text = require_single(text, "const visualEdit=inSameOriginVisualFrame(params);", "const visualEdit=false;")
    text = require_single(text, "const analytics=publicAnalytics(params);",
                          "const analytics={view(){},projectLink(){},actionLink(){}};")
    text = require_single(text,
        "const endpoint=visualEdit?('/api/visual-preview'+(selectedId?'?id='+encodeURIComponent(selectedId):'')):(draftPreview?'/api/preview':'/api/public');",
        "const endpoint='./portfolio-data.json';")
    # Remove the unused private-preview and analytics helpers entirely. The
    # remainder of the app only reads the local snapshot and static assets.
    text, count = re.subn(r"function inSameOriginVisualFrame\(params\)\{.*?(?=function startPageLoader\(\)\{)",
                          "", text, count=1, flags=re.S)
    if count != 1 or text.count("fetch(") != 1 or "/api/" in text or "workers.dev" in text:
        raise MirrorError("Unexpected network behavior in public frontend")
    text = require_single(text, "fetch(endpoint,{credentials:'same-origin',cache:'no-store'})",
                          "fetch(endpoint,{credentials:'omit',cache:'no-store'})")
    text = require_single(text, "if(draftPreview)box.append(link('Back to CMS','/admin/'));",
                          "")
    return text.encode("utf-8")


def patch_html(blob, files):
    text = blob.data.decode("utf-8")
    if 'name="robots" content="noindex,nofollow,noarchive"' not in text:
        raise MirrorError("Expected noindex metadata was not found")
    def replace(match):
        attribute, value = match.groups()
        if value == "index.html":
            return match.group(0)
        path = "/" + value.split("?", 1)[0].lstrip("/")
        if path not in STATIC or path in ("/index.html", "/work.html"):
            raise MirrorError("Unknown reference in public template")
        version = hashlib.sha256(files[path]).hexdigest()[:16]
        # Keep CSS/JS and font/icon references local under the repo prefix.
        return f'{attribute}="./{path[1:]}' + (f'?v={version}' if path.endswith((".css", ".js")) else "") + '"'
    text = re.sub(r'(href|src)="([^"]+)"', replace, text)
    csp = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
           "font-src 'self'; img-src 'self' https: blob: data:; media-src 'self' https: blob:; "
           "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'")
    return require_single(text, "<head>", '<head>\n<meta http-equiv="Content-Security-Policy" content="' +
                          csp + '">\n<meta name="referrer" content="no-referrer">').encode("utf-8")


def build(output, fetcher=fetch):
    output = Path(output).absolute()
    if output.exists():
        raise MirrorError("Output must be a new directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    first = fetcher(SNAPSHOT)
    data, refs, external = decode_snapshot(first)
    static = {}
    for path, mimes in STATIC.items():
        blob = fetcher(path)
        if blob.mime not in mimes or not blob.data:
            raise MirrorError("Unexpected static frontend MIME type or empty file")
        if path.endswith(".woff") and not blob.data.startswith(b"wOFF"):
            raise MirrorError("Invalid frontend font")
        static[path] = blob
    files = {p: b.data for p, b in static.items()}
    files["/app.js"] = patch_app(static["/app.js"])
    for path in ("/index.html", "/work.html"):
        files[path] = patch_html(static[path], files)

    # Build only into a disposable staging directory, then atomically expose
    # the completed artifact. A failed request never leaks a partial build.
    with tempfile.TemporaryDirectory(prefix=".mirror-", dir=output.parent) as tmp:
        stage = Path(tmp) / "site"
        stage.mkdir()
        total = 0
        def write(path, content):
            nonlocal total
            total += len(content)
            if total > MAX_SITE_BYTES:
                raise MirrorError("Site artifact exceeds configured size limit")
            destination = stage / path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
        for path, content in files.items():
            write(path.lstrip("/"), content)

        def download(path):
            media = fetcher(path)
            if media.mime not in EXTENSIONS or not signature_ok(media):
                raise MirrorError("Referenced public media has unexpected MIME type or signature")
            if len(media.data) > MAX_MEDIA_BYTES:
                raise MirrorError("Referenced media exceeds configured size limit")
            # Prefix canonical path hash to avoid collisions, path traversal,
            # dotfiles, and ambiguous UUID-only video and PDF content types.
            filename = hashlib.sha256(path.encode("ascii")).hexdigest() + EXTENSIONS[media.mime]
            return path, "media/" + filename, media.data

        destinations = {}
        # Bound the maximum amount of concurrent binary data kept in memory.
        ordered = sorted(refs)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for i in range(0, len(ordered), 4):
                for path, name, content in pool.map(download, ordered[i:i + 4]):
                    write(name, content)
                    destinations[path] = "./" + name

        def transform(value):
            path = media_location(value)
            return destinations[path] if path is not None else value
        project_media(data, transform)
        write("portfolio-data.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        # Refuse a mixed-generation build if a CMS publish or frontend
        # deployment happened during the export. A later run will retry.
        if fetcher(SNAPSHOT) != first:
            raise MirrorError("Published portfolio changed during the build; retry")
        for path in ("/index.html", "/work.html", "/app.js", "/style.css", "/duck-loader.js", "/duck-loader.css"):
            if fetcher(path) != static[path]:
                raise MirrorError("Public frontend changed during the build; retry")
        stage.rename(output)
    print(f"Built public mirror: {len(data['projects'])} projects, {len(refs)} local media objects, "
          f"{len(external)} external media references (left as HTTPS links), {total} bytes.")
    return {"projects": len(data["projects"]), "local_media": len(refs), "external_media": len(external)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        build(args.output)
    except (MirrorError, OSError, UnicodeError, ValueError) as exc:
        parser.exit(1, f"Mirror build failed: {exc}\n")


if __name__ == "__main__":
    main()
