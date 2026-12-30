"""Offline unit tests: no production endpoint or credentials are accessed."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import build_mirror as mirror

PNG = b"\x89PNG\r\n\x1a\nsynthetic"
PDF = b"%PDF-1.7\nsynthetic"
MP4 = b"\x00\x00\x00\x18ftypmp42synthetic"
HTML = b"""<!doctype html><html><head><meta name="robots" content="noindex,nofollow,noarchive">
<link href="/assets/favicon.svg"><link href="style.css?v=original">
<script src="/duck-loader.js?v=original"></script><script src="app.js?v=original"></script></head>
<body><a href="index.html">Home</a></body></html>"""
APP = b"""function inSameOriginVisualFrame(params){return true;}
function publicAnalytics(params){fetch('/api/analytics/event');}
function startPageLoader(){}
async function init(){
 const params=new URLSearchParams(location.search);
 const draftPreview=params.get('preview')==='1';
 const visualEdit=inSameOriginVisualFrame(params);
 const analytics=publicAnalytics(params);
 const endpoint=visualEdit?('/api/visual-preview'+(selectedId?'?id='+encodeURIComponent(selectedId):'')):(draftPreview?'/api/preview':'/api/public');
 const r=await fetch(endpoint,{credentials:'same-origin',cache:'no-store'});
 if(draftPreview)box.append(link('Back to CMS','/admin/'));
}"""


def fixture():
    cv = {"name": "English", "language": "EN", "url": "/media/cv",
          "published": True, "visible": True}
    return {"projects": [{"id": "test", "name": "Test", "cn": {"overview": "简介"},
        "visible": True, "published": True, "visibility": {}, "galleryMode": "blocks",
        "cover": "/assets/projects/test.png", "images": [],
        "blocks": [{"type": "double", "visible": True, "images": [
            {"src": "/media/image", "alt": "test", "poster": "/assets/projects/test.png"},
            "https://example.test/public.jpg"]},
            {"type": "video", "visible": True, "src": mirror.ORIGIN + "/media/movie",
             "poster": "/media/image", "controls": True}] }],
        "profile": {"name": "Test", "email": "test@example.test", "cvs": [copy.deepcopy(cv)]},
        "cvs": [cv], "settings": {"defaultLanguage": "EN"}, "portfolioOrder": ["test"]}


def encode(data):
    return mirror.Blob(json.dumps(data).encode(), "application/json")


def fixtures(data=None):
    table = {}
    for path, mimes in mirror.STATIC.items():
        blob = b"synthetic"
        if path.endswith(".html"):
            blob = HTML
        if path == "/app.js":
            blob = APP
        if path.endswith(".woff"):
            blob = b"wOFFsynthetic"
        table[path] = mirror.Blob(blob, sorted(mimes)[0])
    table.update({
        mirror.SNAPSHOT: encode(data if data is not None else fixture()),
        "/media/cv": mirror.Blob(PDF, "application/pdf"),
        "/media/image": mirror.Blob(PNG, "image/png"),
        "/media/movie": mirror.Blob(MP4, "video/mp4"),
        "/assets/projects/test.png": mirror.Blob(PNG, "image/png"),
    })
    return table


class MirrorTests(unittest.TestCase):
    def test_build_and_local_references(self):
        table, calls = fixtures(), []
        def fetch(path):
            calls.append(path)
            return table[path]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "_site"
            result = mirror.build(output, fetch)
            self.assertEqual(result, {"projects": 1, "local_media": 4, "external_media": 1})
            self.assertEqual(set(calls), set(table))
            self.assertEqual(calls.count("/media/image"), 1)
            self.assertEqual(calls.count("/media/cv"), 1)
            data = json.loads((output / "portfolio-data.json").read_bytes())
            cv_url = data["cvs"][0]["url"]
            self.assertEqual(cv_url, data["profile"]["cvs"][0]["url"])
            self.assertTrue(cv_url.endswith(".pdf"))
            self.assertEqual((output / cv_url).read_bytes(), PDF)
            project = data["projects"][0]
            self.assertEqual((output / project["cover"]).read_bytes(), PNG)
            block = project["blocks"][0]
            self.assertEqual(block["images"][1], "https://example.test/public.jpg")
            self.assertEqual((output / block["images"][0]["src"]).read_bytes(), PNG)
            movie = project["blocks"][1]
            self.assertTrue(movie["src"].endswith(".mp4"))
            self.assertEqual((output / movie["src"]).read_bytes(), MP4)
            self.assertFalse((output / "admin").exists())
            self.assertNotIn("/api/", (output / "app.js").read_text())
            self.assertIn("const draftPreview=false", (output / "app.js").read_text())
            self.assertIn("const visualEdit=false", (output / "app.js").read_text())
            self.assertIn("const endpoint='./portfolio-data.json'", (output / "app.js").read_text())
            self.assertIn("credentials:'omit'", (output / "app.js").read_text())
            self.assertIn('href="./assets/favicon.svg"', (output / "index.html").read_text())
            self.assertIn('src="./app.js?v=', (output / "index.html").read_text())
            self.assertIn('name="robots" content="noindex,nofollow,noarchive"', (output / "index.html").read_text())
            self.assertIn('Content-Security-Policy', (output / "index.html").read_text())

    def test_reject_unsafe_media(self):
        for value in ("/admin", "/api/draft", "/media/../admin", "/assets/projects/../secret",
                      "/assets/projects/a%2Fb.png", "/media/a?preview=1", mirror.ORIGIN + "/admin",
                      mirror.ORIGIN + "/media/a?preview=1", "http://example.test/a", "//example.test/a",
                      "https://user:secret@example.test/a", "https://example.test/a\n"):
            with self.subTest(value=value):
                with self.assertRaises(mirror.MirrorError):
                    mirror.media_location(value)

    def test_direct_fetch_allowlist(self):
        for path in ("/api/draft", "/admin/", "/media/id?preview=1", "/assets/projects/../secret",
                     "https://example.test/file", "/media/.."):
            with self.assertRaises(mirror.MirrorError):
                mirror.fetch(path)
        self.assertIsNone(mirror.NoRedirect().redirect_request(None, None, None, None, None, None))

    def test_unexpected_private_schema_or_visibility_fail(self):
        for change in ("draft", "hidden project", "hidden gallery", "hidden CV", "hidden cover"):
            with self.subTest(change=change):
                data = fixture()
                if change == "draft":
                    data["legacyArchive"] = {"secret": "not public"}
                if change == "hidden project":
                    data["projects"][0]["published"] = False
                if change == "hidden gallery":
                    data["projects"][0]["blocks"][0]["visible"] = False
                if change == "hidden CV":
                    data["cvs"][0]["visible"] = False
                if change == "hidden cover":
                    data["projects"][0]["visibility"]["cover"] = False
                with self.assertRaises(mirror.MirrorError):
                    mirror.decode_snapshot(encode(data))

    def test_failure_keeps_output_absent(self):
        for case in ("bad media", "changed snapshot", "changed frontend", "changed JS contract"):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                table = fixtures()
                if case == "bad media":
                    table["/media/image"] = mirror.Blob(b"<!doctype html>", "image/png")
                if case == "changed JS contract":
                    table["/app.js"] = mirror.Blob(APP.replace(b"const draftPreview", b"let draftPreview"), "text/javascript")
                reads = {}
                def fetch(path):
                    reads[path] = reads.get(path, 0) + 1
                    if reads[path] > 1:
                        if case == "changed snapshot" and path == mirror.SNAPSHOT:
                            modified = fixture()
                            modified["profile"]["name"] = "Changed"
                            return encode(modified)
                        if case == "changed frontend" and path == "/style.css":
                            return mirror.Blob(b"changed", "text/css")
                    return table[path]
                output = Path(tmp) / "site"
                with self.assertRaises(mirror.MirrorError):
                    mirror.build(output, fetch)
                self.assertFalse(output.exists())
                self.assertEqual(list(Path(tmp).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
