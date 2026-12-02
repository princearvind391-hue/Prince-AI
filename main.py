"""PRINCE AI - Kivy Android UI."""
import json
import os
import threading
import webbrowser
from datetime import datetime

from kivy.app import App
from kivy.clock import Clock
from kivy.core.text import LabelBase
from kivy.core.window import Window
from kivy.metrics import dp, sp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.label import Label
from kivy.uix.popup import Popup
from kivy.uix.progressbar import ProgressBar
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.utils import escape_markup, platform

import engine
import pdfgen

HERE = os.path.dirname(os.path.abspath(__file__))
FONT = os.path.join(HERE, "assets", "font.ttf")   # optional: add a Unicode font (e.g. Hindi)
if os.path.exists(FONT):
    LabelBase.register(name="Roboto", fn_regular=FONT)

Window.clearcolor = (0.07, 0.08, 0.11, 1)
Window.softinput_mode = "below_target"
ACCENT = (0.20, 0.45, 0.95, 1)
GREY = (0.25, 0.27, 0.33, 1)
RED = (0.80, 0.25, 0.25, 1)


class WrapLabel(Label):
    def __init__(self, **kw):
        kw.setdefault("markup", True)
        kw.setdefault("size_hint_y", None)
        kw.setdefault("halign", "left")
        kw.setdefault("valign", "top")
        super().__init__(**kw)
        self.bind(width=lambda *_: setattr(self, "text_size", (self.width, None)))
        self.bind(texture_size=lambda *_: setattr(self, "height", self.texture_size[1] + dp(4)))


def save_file(name, data, mime, fallback_dir):
    """Save to Downloads on Android (MediaStore on 10+), else app folder."""
    if platform == "android":
        try:
            from jnius import autoclass
            PA = autoclass("org.kivy.android.PythonActivity")
            sdk = autoclass("android.os.Build$VERSION").SDK_INT
            Env = autoclass("android.os.Environment")
            if sdk >= 29:
                CV = autoclass("android.content.ContentValues")
                MSD = autoclass("android.provider.MediaStore$Downloads")
                resolver = PA.mActivity.getContentResolver()
                cv = CV()
                cv.put("_display_name", name)
                cv.put("mime_type", mime)
                cv.put("relative_path", Env.DIRECTORY_DOWNLOADS)
                uri = resolver.insert(MSD.EXTERNAL_CONTENT_URI, cv)
                out = resolver.openOutputStream(uri)
                out.write(bytearray(data))
                out.close()
                return "Downloads/" + name
            d = Env.getExternalStoragePublicDirectory(Env.DIRECTORY_DOWNLOADS).getAbsolutePath()
            os.makedirs(d, exist_ok=True)
            p = os.path.join(d, name)
            with open(p, "wb") as f:
                f.write(data)
            return p
        except Exception:
            pass
    d = fallback_dir
    if platform != "android":
        dl = os.path.join(os.path.expanduser("~"), "Downloads")
        d = dl if os.path.isdir(dl) else fallback_dir
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name)
    with open(p, "wb") as f:
        f.write(data)
    return p


class PrinceApp(App):
    title = "PRINCE AI"

    def build(self):
        self.worker = None
        self.stop_event = threading.Event()
        self.result = None
        self.ai_cfg = self._load_cfg()

        root = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
        root.add_widget(Label(text="[b]PRINCE AI[/b]", markup=True, font_size=sp(26),
                              size_hint_y=None, height=dp(38), color=(0.55, 0.75, 1, 1)))
        root.add_widget(Label(text="Your Personal Autonomous Research Agent", font_size=sp(13),
                              size_hint_y=None, height=dp(20), color=(0.7, 0.7, 0.75, 1)))
        self.inp = TextInput(hint_text="Type your research instruction...", multiline=True,
                             size_hint_y=None, height=dp(90), font_size=sp(16),
                             background_color=(0.12, 0.14, 0.19, 1), foreground_color=(1, 1, 1, 1),
                             hint_text_color=(0.5, 0.5, 0.55, 1), cursor_color=(1, 1, 1, 1))
        root.add_widget(self.inp)

        row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(6))
        self.btn_search = Button(text="Search", background_normal="", background_color=ACCENT)
        self.btn_stop = Button(text="Stop Research", background_normal="", background_color=RED,
                               disabled=True)
        self.btn_ai = Button(text="AI Settings", background_normal="", background_color=GREY)
        self.btn_search.bind(on_release=self.start)
        self.btn_stop.bind(on_release=self.stop)
        self.btn_ai.bind(on_release=self.open_settings)
        for b in (self.btn_search, self.btn_stop, self.btn_ai):
            row.add_widget(b)
        root.add_widget(row)

        self.bar = ProgressBar(max=100, value=0, size_hint_y=None, height=dp(8))
        root.add_widget(self.bar)
        self.status = WrapLabel(text="Ready.", font_size=sp(13), color=(0.8, 0.85, 0.9, 1))
        root.add_widget(self.status)

        self.scroll = ScrollView()
        self.box = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        self.box.bind(minimum_height=self.box.setter("height"))
        self.scroll.add_widget(self.box)
        root.add_widget(self.scroll)

        row2 = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(6))
        self.btn_pdf = Button(text="Download PDF", background_normal="", background_color=ACCENT,
                              disabled=True)
        self.btn_clear = Button(text="Clear Task", background_normal="", background_color=GREY)
        self.btn_pdf.bind(on_release=self.download)
        self.btn_clear.bind(on_release=self.clear_task)
        row2.add_widget(self.btn_pdf)
        row2.add_widget(self.btn_clear)
        root.add_widget(row2)
        return root

    def on_start(self):
        if platform == "android":
            try:
                from android.permissions import Permission, request_permissions
                request_permissions([Permission.WRITE_EXTERNAL_STORAGE])
            except Exception:
                pass

    # ---- settings (only the optional AI endpoint; NOT conversation memory)
    def _cfg_path(self):
        return os.path.join(self.user_data_dir, "ai_settings.json")

    def _load_cfg(self):
        try:
            with open(self._cfg_path()) as f:
                return json.load(f)
        except Exception:
            return {}

    def open_settings(self, *_):
        lay = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
        lay.add_widget(WrapLabel(text="Optional AI (OpenAI-compatible, e.g. Ollama on your PC: "
                                      "http://192.168.x.x:11434/v1). Leave empty = no AI.",
                                 font_size=sp(12)))
        fields = {}
        for key, hint, pw in (("base_url", "Base URL", False), ("model", "Model name", False),
                              ("api_key", "API key (optional)", True)):
            t = TextInput(text=self.ai_cfg.get(key, ""), hint_text=hint, multiline=False,
                          password=pw, size_hint_y=None, height=dp(42))
            fields[key] = t
            lay.add_widget(t)
        pop = Popup(title="AI Settings", content=lay, size_hint=(0.92, 0.7))

        def save(*_):
            self.ai_cfg = {k: v.text.strip() for k, v in fields.items()}
            try:
                with open(self._cfg_path(), "w") as f:
                    json.dump(self.ai_cfg, f)
            except Exception:
                pass
            self.set_status("AI enabled." if engine.ai_enabled(self.ai_cfg) else "AI disabled (extractive mode).")
            pop.dismiss()

        b = Button(text="Save", size_hint_y=None, height=dp(46))
        b.bind(on_release=save)
        lay.add_widget(b)
        pop.open()

    # ---- helpers
    def set_status(self, msg):
        self.status.text = escape_markup(msg)

    def set_progress(self, v):
        self.bar.value = v

    def open_link(self, _w, url):
        try:
            if platform == "android":
                from jnius import autoclass
                Intent = autoclass("android.content.Intent")
                Uri = autoclass("android.net.Uri")
                PA = autoclass("org.kivy.android.PythonActivity")
                PA.mActivity.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(url)))
            else:
                webbrowser.open(url)
        except Exception as e:
            self.set_status("Could not open link: %s" % e)

    # ---- actions
    def start(self, *_):
        task = self.inp.text.strip()
        if not task:
            self.set_status("Please type an instruction first.")
            return
        if self.worker and self.worker.is_alive():
            return
        self._wipe_results()
        self.stop_event = threading.Event()
        self.btn_search.disabled = True
        self.btn_stop.disabled = False
        self.btn_pdf.disabled = True
        self.set_status("Starting...")
        self.worker = threading.Thread(target=self._work, args=(task, self.stop_event), daemon=True)
        self.worker.start()

    def _work(self, task, ev):
        r = engine.Researcher(
            status=lambda m: Clock.schedule_once(lambda dt: self._if_current(ev, self.set_status, m)),
            progress=lambda p: Clock.schedule_once(lambda dt: self._if_current(ev, self.set_progress, p)),
            stop_event=ev, ai=dict(self.ai_cfg))
        try:
            res = r.run(task)
        except Exception as e:
            res = {"error": "%s: %s" % (type(e).__name__, e)}
        Clock.schedule_once(lambda dt: self.finish(res, ev))

    def _if_current(self, ev, fn, arg):
        if ev is self.stop_event:
            fn(arg)

    def stop(self, *_):
        self.stop_event.set()
        self.set_status("Stopping...")

    def finish(self, res, ev):
        if ev is not self.stop_event:       # task was cleared meanwhile
            return
        self.btn_search.disabled = False
        self.btn_stop.disabled = True
        if res.get("error"):
            self.set_status("Error: " + res["error"])
            return
        if res.get("stopped"):
            self.set_status("Research stopped. Temporary data deleted.")
            self.bar.value = 0
            return
        self.result = res
        self.set_status("Done - %d source(s) read, %d skipped. Temporary data deleted."
                        % (len(res["sources"]), len(res["skipped"])))
        self.render(res)
        self.btn_pdf.disabled = not res["sources"]

    def head(self, text):
        self.box.add_widget(WrapLabel(text="[b]%s[/b]" % escape_markup(text), font_size=sp(17),
                                      color=(0.55, 0.75, 1, 1)))

    def para(self, text, size=15):
        self.box.add_widget(WrapLabel(text=escape_markup(text), font_size=sp(size)))

    def render(self, r):
        self.head("Answer")
        self.para("Method: " + r["mode"], 12)
        for p in r["summary"]:
            self.para(p)
        if r["conflicts"]:
            self.head("Possible conflicts (automatic check)")
            for c in r["conflicts"]:
                self.para(c, 13)
        if r["notes"]:
            self.head("Notes / uncertainty")
            for n in r["notes"]:
                self.para(n, 13)
        self.head("Source websites")
        for s in r["sources"]:
            ref = s["url"].replace("]", "%5D").replace("[", "%5B")
            lab = WrapLabel(text="[ref=%s][color=5ab0ff][u]%d. %s[/u][/color][/ref]\n%s" % (
                ref, s["n"], escape_markup(s["title"]), escape_markup(s["url"])), font_size=sp(13))
            lab.bind(on_ref_press=self.open_link)
            self.box.add_widget(lab)
        if r["skipped"]:
            self.head("Skipped pages")
            for s in r["skipped"]:
                self.para("%s\n-> %s" % (s["url"], s["reason"]), 11)

    def _wipe_results(self):
        self.box.clear_widgets()
        self.result = None
        self.bar.value = 0

    def clear_task(self, *_):
        self.stop_event.set()           # cancels a running task, if any
        self.stop_event = threading.Event()
        self._wipe_results()
        self.inp.text = ""
        self.btn_search.disabled = False
        self.btn_stop.disabled = True
        self.btn_pdf.disabled = True
        self.set_status("Cleared. Ready.")

    def download(self, *_):
        if not self.result:
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        try:
            a = save_file("PRINCE_AI_%s.pdf" % stamp, pdfgen.make_pdf(self.result),
                          "application/pdf", self.user_data_dir)
            b = save_file("PRINCE_AI_%s_notes.md" % stamp,
                          engine.to_markdown(self.result).encode("utf-8"),
                          "text/markdown", self.user_data_dir)
            self.set_status("Saved: %s and %s" % (a, b))
        except Exception as e:
            self.set_status("Save failed: %s" % e)


if __name__ == "__main__":
    PrinceApp().run()
