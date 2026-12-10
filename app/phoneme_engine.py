"""
phoneme_engine.py - 영어 음소(IPA) 인식 엔진

facebook/wav2vec2-lv-60-espeak-cv-ft 모델을 이 PC의 CPU에서 실행합니다.
단어 사전이나 언어 모델을 쓰지 않고, 모델이 프레임마다 고른 음소를
CTC 규칙(같은 기호 연속은 하나로, 공백 토큰은 제거)대로만 이어 붙이므로
'실제로 들린 소리'가 단어로 보정되지 않고 그대로 나옵니다.

명령줄에서 WAV 파일을 바로 변환할 수도 있습니다:
    python phoneme_engine.py 녹음.wav
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import sys
import time
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np

MODEL_ID = "facebook/wav2vec2-lv-60-espeak-cv-ft"
# 내려받을 모델 버전: Windows에서 검증한 HuggingFace 커밋으로 고정합니다.
# (저장소가 나중에 바뀌어도 같은 파일을 받습니다. 받은 정보는 model_ready.json에 기록)
MODEL_REVISION = "ae45363bf3413b374fecd9dc8bc1df0e24c3b7f4"

SAMPLE_RATE = 16_000            # 모델 입력 샘플레이트
HOP = 320                       # wav2vec2 특징 추출기의 보폭 = 20ms 한 프레임
FRAME_SEC = HOP / SAMPLE_RATE   # 0.02초

APP_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = Path(os.environ.get("PHONEME_RUNTIME_DIR") or (APP_DIR.parent / "runtime"))
MODEL_DIR = Path(os.environ.get("PHONEME_MODEL_DIR") or (RUNTIME_DIR / "model" / MODEL_ID.split("/")[-1]))
READY_MARKER = "model_ready.json"

META_FILES = (
    "config.json",
    "vocab.json",
    "preprocessor_config.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
)
WEIGHT_FILES = ("model.safetensors", "pytorch_model.bin")  # 앞의 것을 우선 사용

# 긴 녹음은 겹치는 구간을 두고 나눠서 처리 (메모리 사용량 제한)
CHUNK_SAMPLES = 20 * SAMPLE_RATE      # 20초씩
CONTEXT_SAMPLES = 2 * SAMPLE_RATE     # 양옆 2초는 문맥으로만 쓰고 결과에서 버림
MIN_SAMPLES = SAMPLE_RATE // 10       # 0.1초보다 짧으면 인식하지 않음

# 쉼(|) 표시: 소리가 이 시간 이상 끊기면 음소 사이에 | 를 넣음
PAUSE_SEC = 0.30

SPECIAL_TOKENS = ("<pad>", "<s>", "</s>", "<unk>", "|")


class ModelNotFoundError(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# 모델 파일 확인
# ----------------------------------------------------------------------------
def model_ready(model_dir: Path = MODEL_DIR) -> bool:
    """다운로드가 끝까지 완료되고 검증된 모델이 있는지."""
    model_dir = Path(model_dir)
    if not (model_dir / READY_MARKER).is_file():
        return False
    if not all((model_dir / f).is_file() for f in ("config.json", "vocab.json")):
        return False
    return any((model_dir / w).is_file() for w in WEIGHT_FILES)


def write_ready_marker(info: dict, model_dir: Path = MODEL_DIR) -> None:
    (Path(model_dir) / READY_MARKER).write_text(
        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def sha256_of(path: Path, chunk: int = 8 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


# ----------------------------------------------------------------------------
# 오디오 도구
# ----------------------------------------------------------------------------
def to_mono_float32(audio: np.ndarray) -> np.ndarray:
    x = np.asarray(audio)
    if np.issubdtype(x.dtype, np.integer):
        info = np.iinfo(x.dtype)
        x = x.astype(np.float32) / float(max(abs(info.min), info.max))
    if x.ndim == 2:
        x = x.mean(axis=1)
    return np.ascontiguousarray(x.reshape(-1), dtype=np.float32)


def resample(x: np.ndarray, sr_in: int, sr_out: int = SAMPLE_RATE) -> np.ndarray:
    """녹음이 끝난 클립용 FFT 리샘플러 (16kHz 녹음을 지원하지 않는 장치 대비)."""
    x = np.asarray(x, dtype=np.float32)
    if sr_in == sr_out or len(x) == 0:
        return x
    n_out = max(1, int(round(len(x) * sr_out / sr_in)))
    spec = np.fft.rfft(x.astype(np.float64))
    out = np.zeros(n_out // 2 + 1, dtype=np.complex128)
    k = min(len(spec), len(out))
    out[:k] = spec[:k]
    y = np.fft.irfft(out, n=n_out) * (n_out / len(x))
    return y.astype(np.float32)


def read_wav(path: str | Path) -> tuple[np.ndarray, int]:
    """PCM WAV 파일을 (모노 float32, 샘플레이트)로 읽는다."""
    with wave.open(str(path), "rb") as w:
        sr = w.getframerate()
        channels = w.getnchannels()
        width = w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width == 1:
        x = (np.frombuffer(raw, np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        x = np.frombuffer(raw, "<i2").astype(np.float32) / 32768.0
    elif width == 3:
        b = np.frombuffer(raw, np.uint8).reshape(-1, 3).astype(np.int32)
        v = b[:, 0] | (b[:, 1] << 8) | (b[:, 2] << 16)
        v = np.where(v >= 1 << 23, v - (1 << 24), v)
        x = v.astype(np.float32) / float(1 << 23)
    elif width == 4:
        x = np.frombuffer(raw, "<i4").astype(np.float32) / float(1 << 31)
    else:
        raise ValueError(f"지원하지 않는 WAV 형식입니다 (sample width={width})")
    return x.reshape(-1, channels).mean(axis=1).astype(np.float32), sr


def write_wav(path: str | Path, audio: np.ndarray, sr: int = SAMPLE_RATE) -> None:
    pcm = (np.clip(to_mono_float32(audio), -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())


def normalize(x: np.ndarray) -> np.ndarray:
    """Wav2Vec2FeatureExtractor(do_normalize=True)와 같은 평균0/분산1 정규화."""
    x = x.astype(np.float32)
    return ((x - x.mean()) / np.sqrt(x.var() + 1e-7)).astype(np.float32)


def find_pauses(x: np.ndarray, sr: int = SAMPLE_RATE, min_pause: float = PAUSE_SEC) -> list[tuple[float, float]]:
    """소리 에너지가 min_pause초 이상 바닥 수준인 구간 [(시작초, 끝초)]."""
    hop = int(round(sr * FRAME_SEC))
    n = len(x) // hop
    if n < 3:
        return []
    frames = x[: n * hop].astype(np.float64).reshape(n, hop)
    rms = np.sqrt((frames**2).mean(axis=1) + 1e-12)
    loud = float(np.percentile(rms, 95))
    floor = float(np.percentile(rms, 10))
    if loud <= 0 or loud < floor * 4:  # 말소리와 바닥 소음 차이가 거의 없음
        return []
    threshold = max(floor * 3.0, loud * 0.05)
    quiet = rms < threshold
    min_frames = int(np.ceil(min_pause / FRAME_SEC))
    pauses = []
    i = 0
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        if j - i >= min_frames:
            pauses.append((i * FRAME_SEC, j * FRAME_SEC))
        i = j
    return pauses


# ----------------------------------------------------------------------------
# CTC 디코딩 (보정 없음)
# ----------------------------------------------------------------------------
@dataclass
class Phone:
    symbol: str
    start: float  # 초
    end: float


@dataclass
class Transcript:
    phones: list[Phone] = field(default_factory=list)
    pauses: list[tuple[float, float]] = field(default_factory=list)
    audio_seconds: float = 0.0
    compute_seconds: float = 0.0
    peak: float = 0.0

    def text(self, mark_pauses: bool = True) -> str:
        parts: list[str] = []
        for i, p in enumerate(self.phones):
            if mark_pauses and i > 0 and self._pause_between(self.phones[i - 1], p):
                parts.append("|")
            parts.append(p.symbol)
        return " ".join(parts)

    def _pause_between(self, a: Phone, b: Phone) -> bool:
        for s, e in self.pauses:
            if a.start < (s + e) / 2 < b.start:
                return True
        return False


def ctc_collapse(ids, id2token: dict[int, str], blank_id: int, skip_ids: set[int]) -> list[Phone]:
    """프레임별 최댓값 ID열 -> 음소열. 같은 ID 연속은 하나로 합치고 공백(blank)은 버린다."""
    phones: list[Phone] = []
    pos = 0
    for tok, group in itertools.groupby(int(i) for i in ids):
        length = sum(1 for _ in group)
        if tok != blank_id and tok not in skip_ids:
            phones.append(Phone(id2token.get(tok, "?"), pos * FRAME_SEC, (pos + length) * FRAME_SEC))
        pos += length
    return phones


def plan_chunks(n: int, chunk: int = CHUNK_SAMPLES, context: int = CONTEXT_SAMPLES):
    """긴 오디오를 [(시작, 끝, 결과로_쓸_시작, 결과로_쓸_끝)] 조각으로 나눈다 (모두 HOP 배수)."""
    if n <= chunk:
        return [(0, n, 0, n)]
    step = chunk - 2 * context
    plans = []
    start, keep_from = 0, 0
    while True:
        end = start + chunk
        if end >= n:
            start = max(0, ((n - chunk) // HOP) * HOP)
            plans.append((start, n, keep_from, n))
            return plans
        keep_to = end - context
        plans.append((start, end, keep_from, keep_to))
        keep_from = keep_to
        start += step


# ----------------------------------------------------------------------------
# 인식기
# ----------------------------------------------------------------------------
class PhonemeRecognizer:
    def __init__(self, model, torch_module, id2token: dict[int, str], blank_id: int, skip_ids: set[int], info: dict):
        self.model = model
        self.torch = torch_module
        self.id2token = id2token
        self.blank_id = blank_id
        self.skip_ids = skip_ids
        self.info = info

    @classmethod
    def load(cls, model_dir: Path | str = MODEL_DIR, progress: Callable[[str], None] | None = None,
             warmup: bool = True) -> "PhonemeRecognizer":
        def say(msg: str) -> None:
            if progress:
                progress(msg)

        model_dir = Path(model_dir)
        if not model_ready(model_dir):
            raise ModelNotFoundError(
                f"음소 인식 모델 파일이 없습니다:\n{model_dir}\n\n"
                "START.bat 을 다시 실행하면 모델을 내려받습니다."
            )
        # 이미 받은 파일만 쓰고, 실행 중에는 인터넷에 접속하지 않음
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
        os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
        os.environ.setdefault("TRANSFORMERS_VERBOSITY", "error")

        t0 = time.perf_counter()
        say("PyTorch 불러오는 중...")
        import torch

        say("transformers 불러오는 중...")
        from transformers import Wav2Vec2ForCTC

        say("음소 인식 모델 불러오는 중... (1.2GB)")
        model, loading = Wav2Vec2ForCTC.from_pretrained(
            str(model_dir), local_files_only=True, output_loading_info=True
        )
        loading = dict(loading or {})
        missing = sorted(k for k in loading.get("missing_keys", []) if "masked_spec_embed" not in k)
        mismatched = sorted(str(k) for k in loading.get("mismatched_keys", []))
        if missing or mismatched:
            raise RuntimeError(
                "모델 가중치 일부를 불러오지 못했습니다. runtime\\model 폴더를 지우고 START.bat 을 다시 실행하세요.\n"
                f"missing={missing[:5]} mismatched={mismatched[:5]}"
            )
        model = model.to("cpu").float().eval()

        vocab = json.loads((model_dir / "vocab.json").read_text(encoding="utf-8"))
        if vocab and all(isinstance(v, dict) for v in vocab.values()):  # 언어별 사전 형태 대비
            vocab = vocab.get("en") or next(iter(vocab.values()))
        id2token = {int(i): t for t, i in vocab.items()}
        blank_id = model.config.pad_token_id
        if blank_id is None:
            blank_id = vocab.get("<pad>", 0)
        skip_ids = {vocab[t] for t in SPECIAL_TOKENS if t in vocab}

        info = {
            "model_dir": str(model_dir),
            "vocab_size": len(id2token),
            "blank_id": int(blank_id),
            "torch": torch.__version__,
            "threads": torch.get_num_threads(),
            "unexpected_keys": sorted(loading.get("unexpected_keys", []))[:10],
        }
        rec = cls(model, torch, id2token, int(blank_id), skip_ids, info)
        if warmup:
            say("첫 실행 준비 중...")
            rec.transcribe(np.zeros(SAMPLE_RATE, dtype=np.float32))
        info["load_seconds"] = round(time.perf_counter() - t0, 2)
        return rec

    # 프레임별 최댓값 ID
    def _frame_ids(self, x: np.ndarray) -> np.ndarray:
        pieces = []
        for start, end, keep_from, keep_to in plan_chunks(len(x)):
            ids = self._argmax(x[start:end])
            f0 = (keep_from - start) // HOP
            f1 = len(ids) if keep_to >= len(x) else (keep_to - start) // HOP
            pieces.append(ids[f0:f1])
        return np.concatenate(pieces) if pieces else np.zeros(0, dtype=np.int64)

    def _argmax(self, x: np.ndarray) -> np.ndarray:
        torch = self.torch
        if len(x) < 400:  # 합성곱 첫 커널(25ms)보다 짧은 조각
            x = np.pad(x, (0, 400 - len(x)))
        values = torch.from_numpy(normalize(x)).unsqueeze(0)
        with torch.inference_mode():
            logits = self.model(values).logits[0]
        return logits.argmax(dim=-1).cpu().numpy()

    def transcribe(self, audio: np.ndarray, sr: int = SAMPLE_RATE) -> Transcript:
        t0 = time.perf_counter()
        x = to_mono_float32(audio)
        if sr != SAMPLE_RATE:
            x = resample(x, sr, SAMPLE_RATE)
        result = Transcript(audio_seconds=len(x) / SAMPLE_RATE, peak=float(np.abs(x).max()) if len(x) else 0.0)
        if len(x) < MIN_SAMPLES:
            return result
        result.phones = ctc_collapse(self._frame_ids(x), self.id2token, self.blank_id, self.skip_ids)
        result.pauses = find_pauses(x)
        result.compute_seconds = time.perf_counter() - t0
        return result


# ----------------------------------------------------------------------------
# 명령줄 사용
# ----------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    import argparse

    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser(description="WAV 파일을 IPA 음소열로 변환합니다 (단어 보정 없음).")
    ap.add_argument("wav", nargs="+", help="PCM WAV 파일")
    ap.add_argument("--no-pauses", action="store_true", help="쉼 표시(|)를 넣지 않음")
    ap.add_argument("--json", action="store_true", help="시간 정보까지 JSON으로 출력")
    args = ap.parse_args(argv)

    rec = PhonemeRecognizer.load(progress=lambda m: print(m, file=sys.stderr))
    for path in args.wav:
        audio, sr = read_wav(path)
        t = rec.transcribe(audio, sr)
        if args.json:
            print(json.dumps({
                "file": str(path),
                "ipa": t.text(not args.no_pauses),
                "phones": [[p.symbol, round(p.start, 2), round(p.end, 2)] for p in t.phones],
                "pauses": [[round(s, 2), round(e, 2)] for s, e in t.pauses],
                "audio_seconds": round(t.audio_seconds, 2),
                "compute_seconds": round(t.compute_seconds, 2),
            }, ensure_ascii=False))
        else:
            print(t.text(not args.no_pauses))
    return 0


if __name__ == "__main__":
    sys.exit(main())
