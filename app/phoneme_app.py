"""
phoneme_app.py - 영어 음소 받아쓰기 (IPA)

마이크로 영어를 말하면, 단어로 고치지 않고 실제로 발음한 소리를
IPA 음소 그대로 보여 주는 Windows용 프로그램입니다.
START.bat 으로 실행하세요.
"""

from __future__ import annotations

import argparse
import json
import logging
import math
import os
import platform
import queue
import sys
import threading
import time
import traceback
from logging.handlers import RotatingFileHandler
from pathlib import Path

import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox, ttk

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phoneme_engine as eng  # noqa: E402

APP_TITLE = "영어 음소 받아쓰기 (IPA)"
APP_VERSION = "1.0.0"
MAX_RECORD_SEC = 5 * 60      # 5분이 지나면 자동으로 녹음 중지
MIN_RECORD_SEC = 0.3
STOP_TAIL_SEC = 0.4           # [녹음 중지] 뒤에도 잠깐 더 받아서 말끝(장치 버퍼에 남은 소리)이 잘리지 않게
LOG_DIR = eng.RUNTIME_DIR / "logs"

log = logging.getLogger("phoneme_app")

COLORS = {
    "rec": "#d93025",
    "rec_active": "#b3261e",
    "stop": "#3c4043",
    "stop_active": "#202124",
    "disabled_bg": "#dadce0",
    "disabled_fg": "#5f6368",
    "meter_bg": "#e8eaed",
    "meter_ok": "#34a853",
    "meter_hot": "#fbbc04",
    "meter_clip": "#ea4335",
    "latest": "#174ea6",
    "text": "#202124",
    "muted": "#5f6368",
    "error": "#c5221f",
}


# ----------------------------------------------------------------------------
# 시작 준비: 로그, 고해상도 화면 대응
# ----------------------------------------------------------------------------
def setup_logging(debug: bool = False) -> Path | None:
    log_dir = LOG_DIR
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile

        log_dir = Path(tempfile.gettempdir()) / "phoneme_dictation_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_dir / "app.log", maxBytes=1_000_000, backupCount=2, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root_logger = logging.getLogger()
    root_logger.addHandler(handler)
    root_logger.setLevel(logging.DEBUG if debug else logging.INFO)

    # pythonw.exe 로 실행되면 콘솔이 없으므로, 라이브러리 출력은 파일로 보낸다
    if sys.stdout is None or sys.stderr is None:
        console = open(log_dir / "console.log", "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = console
        if sys.stderr is None:
            sys.stderr = console
        try:
            import faulthandler

            faulthandler.enable(console)
        except Exception:
            pass
    return log_dir


def prepare_windows_process() -> None:
    if sys.platform != "win32":
        return
    import ctypes

    try:  # 화면 배율(125%, 150%...)에서 글자가 흐려지지 않도록
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:  # 작업 표시줄에서 python 대신 이 프로그램으로 묶이도록
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PhonemeDictation.IPA")
    except Exception:
        pass


def native_error_box(message: str) -> None:
    """Tk 자체가 뜨지 않을 때를 위한 마지막 수단."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x10)
            return
        except Exception:
            pass
    print(message, file=sys.stderr)


def pick_font(root: tk.Misc, candidates: list[str]) -> str:
    available = {f.lower() for f in tkfont.families(root)}
    for name in candidates:
        if name.lower() in available:
            return name
    return tkfont.nametofont("TkDefaultFont").actual("family")


# ----------------------------------------------------------------------------
# 마이크 녹음
# ----------------------------------------------------------------------------
class Recorder:
    def __init__(self) -> None:
        self.sd = None
        self.import_error: Exception | None = None
        try:
            import sounddevice as sd

            self.sd = sd
        except Exception as e:  # PortAudio 초기화 실패(오디오 장치/서비스 없음) 등
            self.import_error = e
            log.warning("sounddevice 를 불러오지 못했습니다: %s", e)
        self.stream = None
        self.samplerate = eng.SAMPLE_RATE
        self.channels = 1
        self.started_at = 0.0
        self._chunks: list[np.ndarray] = []
        self._peak = 0.0

    @property
    def available(self) -> bool:
        return self.sd is not None

    def input_devices(self) -> list[tuple[int, str]]:
        """Windows 기본 오디오 API(MME)에 속한 입력 장치 목록."""
        if self.sd is None:
            return []
        try:
            devices = self.sd.query_devices()
        except Exception:
            log.exception("장치 목록을 읽지 못했습니다")
            return []
        try:
            default_api = self.sd.query_devices(kind="input")["hostapi"]
        except Exception:
            default_api = None
        items = []
        for idx, dev in enumerate(devices):
            if dev["max_input_channels"] <= 0:
                continue
            if default_api is not None and dev["hostapi"] != default_api:
                continue
            items.append((idx, dev["name"]))
        return items

    def has_default_input(self) -> bool:
        if self.sd is None:
            return False
        try:
            self.sd.query_devices(kind="input")
            return True
        except Exception:
            return False

    def refresh(self) -> None:
        """새로 꽂은 헤드셋 등을 인식하도록 PortAudio를 다시 초기화."""
        if self.sd is None or self.stream is not None:
            return
        try:
            self.sd._terminate()
            self.sd._initialize()
        except Exception:
            log.exception("오디오 장치 새로고침 실패")

    def start(self, device: int | None) -> None:
        sd = self.sd
        if sd is None:
            raise RuntimeError(f"오디오 라이브러리를 사용할 수 없습니다: {self.import_error}")
        try:
            native = int(sd.query_devices(device, "input")["default_samplerate"])
        except Exception:
            native = 48000
        chosen, last_error = None, None
        for rate in dict.fromkeys((eng.SAMPLE_RATE, native, 48000, 44100)):
            for channels in (1, 2):
                try:
                    sd.check_input_settings(device=device, channels=channels, samplerate=rate, dtype="float32")
                    chosen = (rate, channels)
                    break
                except Exception as e:
                    last_error = e
            if chosen:
                break
        if not chosen:
            raise RuntimeError(f"이 마이크를 열 수 없습니다: {last_error}")
        self.samplerate, self.channels = chosen
        self._chunks = []
        self._peak = 0.0
        stream = sd.InputStream(
            device=device, samplerate=self.samplerate, channels=self.channels,
            dtype="float32", callback=self._callback,
        )
        stream.start()
        self.stream = stream
        self.started_at = time.monotonic()
        log.info("녹음 시작: device=%s rate=%s ch=%s", device, self.samplerate, self.channels)

    def _callback(self, indata, frames, time_info, status) -> None:  # PortAudio 스레드
        self._chunks.append(indata.copy())
        if frames:
            peak = float(np.abs(indata).max())
            if peak > self._peak:
                self._peak = peak

    def take_peak(self) -> float:
        peak, self._peak = self._peak, 0.0
        return peak

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at if self.stream is not None else 0.0

    def stop(self) -> tuple[np.ndarray, int]:
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()
        chunks, self._chunks = self._chunks, []
        if not chunks:
            return np.zeros(0, dtype=np.float32), self.samplerate
        return eng.to_mono_float32(np.concatenate(chunks, axis=0)), self.samplerate


# ----------------------------------------------------------------------------
# 화면
# ----------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk, args: argparse.Namespace) -> None:
        self.root = root
        self.args = args
        self.exit_code = 0
        self.state = "loading"
        self.recognizer: eng.PhonemeRecognizer | None = None
        self.queue: queue.Queue = queue.Queue()
        self.recorder = Recorder()
        self.device_items: list[tuple[int | None, str]] = []
        self.meter_level = 0.0
        self.load_started = time.monotonic()
        self.load_message = "프로그램을 준비하는 중..."
        self.selftest_report: dict = {}

        root.title(APP_TITLE)
        root.report_callback_exception = self._on_tk_error
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        root.geometry(f"{int(780 * self.scale)}x{int(560 * self.scale)}")
        root.minsize(int(560 * self.scale), int(420 * self.scale))
        self._set_icon()
        self._build_ui()
        self._load_devices()
        self._set_state("loading")

        threading.Thread(target=self._load_model_worker, name="model-loader", daemon=True).start()
        root.after(100, self._poll_queue)
        root.after(1000, self._loading_ticker)
        if args.selftest:
            root.after(int(args.selftest_timeout * 1000), lambda: self._finish_selftest(error="시간 초과"))

    # ---------------------------------------------------------------- UI 구성
    def px(self, value: float) -> int:
        return int(round(value * self.scale))

    def _set_icon(self) -> None:
        try:
            size = 32
            img = tk.PhotoImage(width=size, height=size)
            rows = []
            for y in range(size):
                row = []
                for x in range(size):
                    d = math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2)
                    row.append(COLORS["rec"] if d <= size / 2 - 1 else "#ffffff")
                rows.append("{" + " ".join(row) + "}")
            img.put(" ".join(rows))
            for y in range(size):
                for x in range(size):
                    if math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2) > size / 2 - 1:
                        img.transparency_set(x, y, True)
            self._icon = img
            self.root.iconphoto(True, img)
        except Exception:
            log.debug("아이콘 설정 실패", exc_info=True)

    def _build_ui(self) -> None:
        root = self.root
        ui = pick_font(root, ["Malgun Gothic", "맑은 고딕", "Noto Sans CJK KR", "Noto Sans KR", "NanumGothic", "Segoe UI"])
        ipa = pick_font(root, ["Segoe UI", "Arial", "Calibri", "Lucida Sans Unicode", "Noto Sans", "DejaVu Sans"])
        self.fonts = {"ui": ui, "ipa": ipa}
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
            try:
                tkfont.nametofont(name).configure(family=ui, size=10)
            except tk.TclError:
                pass

        style = ttk.Style(root)
        style.configure("TButton", font=(ui, 10), padding=(self.px(10), self.px(4)))
        style.configure("Copy.TButton", font=(ui, 11, "bold"), padding=(self.px(18), self.px(6)))
        style.configure("Title.TLabel", font=(ui, 15, "bold"))
        style.configure("Sub.TLabel", font=(ui, 9), foreground=COLORS["muted"])
        style.configure("Section.TLabel", font=(ui, 10, "bold"))
        style.configure("Time.TLabel", font=(ui, 12))
        style.configure("Status.TLabel", font=(ui, 9))
        pad = self.px(14)

        header = ttk.Frame(root, padding=(pad, self.px(10), pad, 0))
        header.pack(fill="x")
        ttk.Label(header, text="영어 음소 받아쓰기", style="Title.TLabel").pack(side="left")
        ttk.Label(
            header, text="  말한 소리를 단어로 고치지 않고 IPA 음소 그대로 적습니다", style="Sub.TLabel"
        ).pack(side="left", pady=(self.px(5), 0))

        mic = ttk.Frame(root, padding=(pad, self.px(10), pad, 0))
        mic.pack(fill="x")
        ttk.Label(mic, text="마이크").pack(side="left")
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(mic, textvariable=self.device_var, state="readonly", font=(ui, 10))
        self.device_combo.pack(side="left", fill="x", expand=True, padx=(self.px(8), self.px(6)))
        self.device_combo.bind("<<ComboboxSelected>>", lambda e: self.root.focus_set())
        self.refresh_btn = ttk.Button(mic, text="새로고침", command=self._refresh_devices, takefocus=False)
        self.refresh_btn.pack(side="left")

        ctrl = ttk.Frame(root, padding=(pad, self.px(12), pad, self.px(4)))
        ctrl.pack(fill="x")
        self.rec_btn = tk.Button(
            ctrl, text="", font=(ui, 14, "bold"), relief="flat", bd=0, highlightthickness=0,
            padx=self.px(22), pady=self.px(8), cursor="hand2", takefocus=False, command=self.toggle_record,
        )
        self.rec_btn.pack(side="left")
        meter_box = ttk.Frame(ctrl)
        meter_box.pack(side="left", fill="x", expand=True, padx=(self.px(16), 0))
        ttk.Label(meter_box, text="입력 소리 크기", style="Sub.TLabel").pack(anchor="w")
        meter_row = ttk.Frame(meter_box)
        meter_row.pack(fill="x")
        self.meter = tk.Canvas(meter_row, height=self.px(14), bg=COLORS["meter_bg"], highlightthickness=0, bd=0)
        self.meter.pack(side="left", fill="x", expand=True, pady=(self.px(2), 0))
        self.meter_bar = self.meter.create_rectangle(0, 0, 0, self.px(14), width=0, fill=COLORS["meter_ok"])
        self.time_var = tk.StringVar(value="00:00")
        ttk.Label(meter_row, textvariable=self.time_var, style="Time.TLabel", width=6, anchor="e").pack(
            side="left", padx=(self.px(10), 0)
        )

        head = ttk.Frame(root, padding=(pad, self.px(8), pad, self.px(4)))
        head.pack(fill="x")
        ttk.Label(head, text="인식 결과", style="Section.TLabel").pack(side="left")
        ttk.Label(head, text="  (녹음할 때마다 한 줄씩 추가, 파란 줄이 최신)", style="Sub.TLabel").pack(side="left")
        self.pause_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(head, text="쉼 표시 ( | )", variable=self.pause_var, takefocus=False).pack(side="right")

        body = ttk.Frame(root, padding=(pad, 0, pad, 0))
        body.pack(fill="both", expand=True)
        self.text = tk.Text(
            body, wrap="word", font=(ipa, 18), height=6, padx=self.px(12), pady=self.px(10),
            relief="solid", bd=1, highlightthickness=0, foreground=COLORS["text"], background="#ffffff",
            spacing1=self.px(2), spacing3=self.px(6), cursor="xterm", exportselection=True,
            selectbackground="#c2dbff", selectforeground=COLORS["text"], inactiveselectbackground="#c2dbff",
        )
        scroll = ttk.Scrollbar(body, command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("latest", foreground=COLORS["latest"])
        self.text.configure(state="disabled")  # 읽기 전용 (선택·복사는 가능)
        self.text.bind("<Control-a>", self._select_all)
        self.text.bind("<Control-A>", self._select_all)

        bottom = ttk.Frame(root, padding=(pad, self.px(10), pad, self.px(6)))
        bottom.pack(fill="x")
        ttk.Label(bottom, text="스페이스바: 녹음 시작/중지", style="Sub.TLabel").pack(side="left")
        self.copy_btn = ttk.Button(bottom, text="복사", style="Copy.TButton", command=self.copy_result, takefocus=False)
        self.copy_btn.pack(side="right")
        self.clear_btn = ttk.Button(bottom, text="지우기", command=self.clear_result, takefocus=False)
        self.clear_btn.pack(side="right", padx=(0, self.px(8)))

        ttk.Separator(root).pack(fill="x")
        status = ttk.Frame(root, padding=(pad, self.px(5), pad, self.px(6)))
        status.pack(fill="x")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=self.px(90))
        self.status_var = tk.StringVar()
        self.status_label = ttk.Label(status, textvariable=self.status_var, style="Status.TLabel", anchor="w")
        self.status_label.pack(side="left", fill="x", expand=True)
        self._progress_visible = False

        root.bind("<space>", self._on_space)
        root.bind("<Escape>", lambda e: self.stop_recording() if self.state == "recording" else None)

    # ---------------------------------------------------------------- 상태
    def _set_status(self, message: str, kind: str = "info") -> None:
        self.status_var.set(message)
        color = {"error": COLORS["error"], "warn": "#b06000"}.get(kind, COLORS["text"])
        self.status_label.configure(foreground=color)

    def _show_progress(self, show: bool) -> None:
        if show and not self._progress_visible:
            self.progress.pack(side="right", padx=(self.px(8), 0))
            self.progress.start(12)
        elif not show and self._progress_visible:
            self.progress.stop()
            self.progress.pack_forget()
        self._progress_visible = show

    def _set_state(self, state: str) -> None:
        self.state = state
        btn = self.rec_btn
        if state == "ready":
            btn.configure(text="●  녹음 시작", state="normal", bg=COLORS["rec"], fg="white",
                          activebackground=COLORS["rec_active"], activeforeground="white", cursor="hand2")
        elif state == "recording":
            btn.configure(text="■  녹음 중지", state="normal", bg=COLORS["stop"], fg="white",
                          activebackground=COLORS["stop_active"], activeforeground="white", cursor="hand2")
        else:
            label = {"loading": "준비 중...", "stopping": "변환 중...", "busy": "변환 중...",
                     "error": "사용 불가"}.get(state, "...")
            btn.configure(text=label, state="disabled", bg=COLORS["disabled_bg"],
                          disabledforeground=COLORS["disabled_fg"], cursor="arrow")
        ready_like = state in ("ready",)
        self.device_combo.configure(state="readonly" if ready_like and self.device_items else "disabled")
        self.refresh_btn.configure(state="normal" if ready_like and self.recorder.available else "disabled")
        self._show_progress(state in ("loading", "stopping", "busy"))
        if state != "recording":
            self._draw_meter(0.0)

    # ---------------------------------------------------------------- 마이크 장치
    def _load_devices(self) -> None:
        items = self.recorder.input_devices()
        self.device_items = [(None, "Windows 기본 마이크")] + items if items or self.recorder.has_default_input() else []
        names = [name for _, name in self.device_items]
        self.device_combo.configure(values=names)
        if names:
            current = self.device_var.get()
            self.device_var.set(current if current in names else names[0])
        else:
            self.device_var.set("마이크를 찾을 수 없습니다")
        log.info("입력 장치: %s", names)

    def _refresh_devices(self) -> None:
        self.recorder.refresh()
        self._load_devices()
        self._set_state(self.state)
        n = len(self.device_items) - 1 if self.device_items else 0
        self._set_status(f"마이크 목록을 새로 읽었습니다 ({max(n, 0)}개)." if self.device_items
                         else "마이크를 찾을 수 없습니다. 마이크를 연결한 뒤 [새로고침]을 누르세요.",
                         "info" if self.device_items else "warn")

    def _selected_device(self) -> int | None:
        name = self.device_var.get()
        for idx, item_name in self.device_items:
            if item_name == name:
                return idx
        return None

    # ---------------------------------------------------------------- 모델 로딩
    def _load_model_worker(self) -> None:
        try:
            rec = eng.PhonemeRecognizer.load(progress=lambda m: self.queue.put(("loading", m)))
            self.queue.put(("loaded", rec))
        except Exception as e:
            log.exception("모델 로딩 실패")
            self.queue.put(("load_failed", str(e), traceback.format_exc()))

    def _loading_ticker(self) -> None:
        if self.state != "loading":
            return
        secs = int(time.monotonic() - self.load_started)
        self._set_status(f"{self.load_message}  ({secs}초)  처음 실행할 때는 1분 정도 걸릴 수 있습니다.")
        self.root.after(1000, self._loading_ticker)

    # ---------------------------------------------------------------- 큐 처리
    def _poll_queue(self) -> None:
        try:
            while True:
                msg = self.queue.get_nowait()
                self._handle(msg)
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _handle(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "loading":
            self.load_message = msg[1]
            if self.state == "loading":
                secs = int(time.monotonic() - self.load_started)
                self._set_status(f"{self.load_message}  ({secs}초)")
        elif kind == "loaded":
            self.recognizer = msg[1]
            log.info("모델 준비 완료: %s", self.recognizer.info)
            self._set_state("ready")
            if not self.recorder.available or not self.device_items:
                self._set_status("모델은 준비됐지만 마이크를 찾을 수 없습니다. 마이크를 연결한 뒤 [새로고침]을 누르세요.", "warn")
            else:
                self._set_status("준비 완료 - [녹음 시작] 또는 스페이스바를 누르고 영어로 말한 뒤, 다시 눌러 끝내세요.")
            if self.args.selftest:
                self._run_selftest()
        elif kind == "load_failed":
            self._set_state("error")
            self._set_status("모델을 불러오지 못했습니다. 자세한 내용은 알림 창을 확인하세요.", "error")
            if self.args.selftest:
                self._finish_selftest(error=msg[2])
            else:
                messagebox.showerror(APP_TITLE, f"음소 인식 모델을 불러오지 못했습니다.\n\n{msg[1]}\n\n"
                                                f"기록 파일: {LOG_DIR / 'app.log'}")
        elif kind == "result":
            self._on_result(msg[1])
        elif kind == "transcribe_failed":
            self._set_state("ready")
            self._set_status(f"변환 중 오류가 났습니다: {msg[1]}", "error")
            if self.args.selftest:
                self._finish_selftest(error=msg[2])

    # ---------------------------------------------------------------- 녹음
    def _on_space(self, event: tk.Event) -> str | None:
        if isinstance(event.widget, ttk.Combobox):
            return None
        self.toggle_record()
        return "break"

    def toggle_record(self) -> None:
        if self.state == "ready":
            self.start_recording()
        elif self.state == "recording":
            self.stop_recording()

    def start_recording(self) -> None:
        if not self.recorder.available or not self.device_items:
            self._set_status("마이크를 찾을 수 없습니다. 마이크를 연결한 뒤 [새로고침]을 누르세요.", "warn")
            return
        try:
            self.recorder.start(self._selected_device())
        except Exception as e:
            log.exception("녹음 시작 실패")
            self._set_status(f"마이크를 열 수 없습니다: {e}", "error")
            messagebox.showerror(APP_TITLE, f"마이크를 열 수 없습니다.\n\n{e}\n\n"
                                            "다른 마이크를 선택하거나 [새로고침]을 눌러 보세요.")
            return
        self.meter_level = 0.0
        self.time_var.set("00:00")
        self._set_state("recording")
        self._set_status("녹음 중... 영어로 말한 뒤 [녹음 중지] 또는 스페이스바를 누르세요.")
        self._tick()

    def _tick(self) -> None:
        if self.state != "recording":
            return
        peak = self.recorder.take_peak()
        level = min(1.0, max(0.0, (20 * math.log10(max(peak, 1e-6)) + 60) / 60))
        self.meter_level = max(level, self.meter_level - 0.04)
        self._draw_meter(self.meter_level, clip=peak >= 0.99)
        elapsed = self.recorder.elapsed()
        self.time_var.set(f"{int(elapsed // 60):02d}:{int(elapsed % 60):02d}")
        if elapsed >= MAX_RECORD_SEC:
            self.stop_recording(auto=True)
            return
        self.root.after(50, self._tick)

    def _draw_meter(self, level: float, clip: bool = False) -> None:
        width = max(1, self.meter.winfo_width())
        color = COLORS["meter_clip"] if clip else (COLORS["meter_hot"] if level > 0.9 else COLORS["meter_ok"])
        self.meter.coords(self.meter_bar, 0, 0, int(width * level), self.px(14))
        self.meter.itemconfigure(self.meter_bar, fill=color)

    def stop_recording(self, auto: bool = False) -> None:
        if self.state != "recording":
            return
        # 버튼을 누른 순간 바로 끊으면 마지막 소리가 잘리기 쉬워서 조금 더 녹음한 뒤 멈춤
        self._set_state("stopping")
        self._set_status("음소로 변환하는 중...")
        self.root.after(int(STOP_TAIL_SEC * 1000), lambda: self._finish_recording(auto))

    def _finish_recording(self, auto: bool) -> None:
        if self.state != "stopping":
            return
        try:
            audio, rate = self.recorder.stop()
        except Exception as e:
            log.exception("녹음 중지 실패")
            self._set_state("ready")
            self._set_status(f"녹음을 끝내는 중 오류가 났습니다: {e}", "error")
            return
        seconds = len(audio) / rate if rate else 0.0
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        log.info("녹음 끝: %.2f초, peak=%.4f, rate=%s", seconds, peak, rate)
        if seconds < MIN_RECORD_SEC + STOP_TAIL_SEC:
            self._set_state("ready")
            self._set_status("녹음이 너무 짧습니다. 버튼을 누르고 말한 뒤 다시 눌러 주세요.", "warn")
            return
        if peak < 1e-4:
            self._set_state("ready")
            self._set_status("마이크 소리가 들어오지 않았습니다. 마이크 선택, 음소거, Windows 설정 > 개인 정보 > "
                             "마이크에서 '데스크톱 앱의 마이크 액세스 허용'을 확인하세요.", "warn")
            return
        self._start_transcription(audio, rate, note="(5분이 지나 자동으로 멈췄습니다) " if auto else "")

    def _start_transcription(self, audio: np.ndarray, rate: int, note: str = "") -> None:
        self._set_state("busy")
        self._set_status(f"{note}음소로 변환하는 중...")
        threading.Thread(target=self._transcribe_worker, args=(audio, rate), name="transcriber", daemon=True).start()

    def _transcribe_worker(self, audio: np.ndarray, rate: int) -> None:
        try:
            result = self.recognizer.transcribe(audio, rate)
            self.queue.put(("result", result))
        except Exception as e:
            log.exception("변환 실패")
            self.queue.put(("transcribe_failed", str(e), traceback.format_exc()))

    def _on_result(self, result: eng.Transcript) -> None:
        self._set_state("ready")
        text = result.text(mark_pauses=self.pause_var.get())
        log.info("결과 (%.2f초 오디오, %.2f초 계산): %s", result.audio_seconds, result.compute_seconds, text)
        if not text:
            self._set_status("음소를 인식하지 못했습니다. 마이크 가까이에서 또렷하게 다시 말해 보세요.", "warn")
        else:
            self._append_result(text)
            message = f"완료 - 녹음 {result.audio_seconds:.1f}초, 변환 {result.compute_seconds:.1f}초. [복사]로 결과를 복사할 수 있습니다."
            kind = "info"
            if result.peak >= 0.99:
                message += "  ※ 입력이 너무 커서 소리가 찌그러졌을 수 있습니다."
                kind = "warn"
            elif result.peak < 0.03:
                message += "  ※ 입력 소리가 작습니다. 마이크에 조금 더 가까이 말해 보세요."
                kind = "warn"
            self._set_status(message, kind)
        if self.args.selftest:
            self._finish_selftest(result=result, text=text)

    # ---------------------------------------------------------------- 결과창
    def _append_result(self, text: str) -> None:
        box = self.text
        box.configure(state="normal")
        box.tag_remove("latest", "1.0", "end")
        if box.get("1.0", "end-1c").strip():
            box.insert("end", "\n")
        box.insert("end", text, ("latest",))
        box.configure(state="disabled")
        box.see("end")

    def _select_all(self, event=None) -> str:
        self.text.tag_add("sel", "1.0", "end-1c")
        return "break"

    def copy_result(self) -> None:
        try:
            text = self.text.get("sel.first", "sel.last")
            what = "선택한 부분을"
        except tk.TclError:
            text = self.text.get("1.0", "end-1c")
            what = "결과 전체를"
        text = text.strip()
        if not text:
            self._set_status("복사할 결과가 없습니다. 먼저 녹음해 주세요.", "warn")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._set_status(f"{what} 복사했습니다 ({len(text)}자). 원하는 곳에 Ctrl+V 로 붙여 넣으세요.")

    def clear_result(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._set_status("결과를 지웠습니다.")

    # ---------------------------------------------------------------- 자체 점검 (자동 테스트용)
    def _run_selftest(self) -> None:
        try:
            audio, rate = eng.read_wav(self.args.selftest)
        except Exception:
            self._finish_selftest(error=traceback.format_exc())
            return
        self.selftest_report["wav_seconds"] = round(len(audio) / rate, 2)
        self._start_transcription(audio, rate)

    def _finish_selftest(self, result: eng.Transcript | None = None, text: str = "", error: str = "") -> None:
        if not self.args.selftest or self.selftest_report.get("done"):
            return
        report = self.selftest_report
        report["done"] = True
        clipboard = ""
        if result is not None and text:
            self.copy_result()
            try:
                clipboard = self.root.clipboard_get()
            except tk.TclError as e:
                clipboard = f"<clipboard error: {e}>"
        report.update({
            "ok": bool(result is not None and text and not error and clipboard == text),
            "ipa": text,
            "ipa_no_pauses": result.text(mark_pauses=False) if result else "",
            "phones": len(result.phones) if result else 0,
            "pauses": result.pauses if result else [],
            "compute_seconds": round(result.compute_seconds, 2) if result else None,
            "clipboard_matches": clipboard == text if text else False,
            "error": error,
            "model_info": self.recognizer.info if self.recognizer else None,
            "fonts": self.fonts,
            "scale": self.scale,
            "audio_available": self.recorder.available,
            "audio_error": str(self.recorder.import_error) if self.recorder.import_error else None,
            "devices": [name for _, name in self.device_items],
            "python": sys.version,
            "platform": platform.platform(),
            "tk": self.root.tk.call("info", "patchlevel"),
            "status_text": self.status_var.get(),
        })
        if self.args.selftest_out:
            Path(self.args.selftest_out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        self.exit_code = 0 if report["ok"] else 1
        self.root.after(int(self.args.hold * 1000), self.root.destroy)

    # ---------------------------------------------------------------- 종료/오류
    def _on_close(self) -> None:
        if self.recorder.stream is not None:
            try:
                self.recorder.stop()
            except Exception:
                pass
        self.root.destroy()

    def _on_tk_error(self, exc_type, exc, tb) -> None:
        log.error("화면 처리 중 오류", exc_info=(exc_type, exc, tb))
        self._set_status(f"오류: {exc}", "error")
        if self.args.selftest:
            self._finish_selftest(error="".join(traceback.format_exception(exc_type, exc, tb)))


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=APP_TITLE)
    ap.add_argument("--selftest", metavar="WAV", help="(테스트용) 녹음 대신 WAV 파일로 전체 과정을 점검")
    ap.add_argument("--selftest-out", metavar="JSON", help="(테스트용) 점검 결과 저장 위치")
    ap.add_argument("--selftest-timeout", type=float, default=900.0)
    ap.add_argument("--hold", type=float, default=3.0, help="(테스트용) 점검 후 창을 유지할 초")
    ap.add_argument("--debug", action="store_true")
    args, _unknown = ap.parse_known_args(argv)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    log_dir = setup_logging(args.debug)
    log.info("=== %s %s 시작 (Python %s, %s) ===", APP_TITLE, APP_VERSION, platform.python_version(), platform.platform())
    prepare_windows_process()
    try:
        root = tk.Tk()
    except Exception as e:
        log.exception("Tk 창을 만들지 못했습니다")
        native_error_box(f"화면을 띄우지 못했습니다.\n{e}\n\n기록 파일: {log_dir}")
        return 1
    try:
        app = App(root, args)
        root.mainloop()
        return app.exit_code
    except Exception as e:
        log.exception("예상치 못한 오류")
        try:
            messagebox.showerror(APP_TITLE, f"예상치 못한 오류가 났습니다.\n\n{e}\n\n기록 파일: {log_dir / 'app.log'}")
        except Exception:
            native_error_box(f"예상치 못한 오류가 났습니다.\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
