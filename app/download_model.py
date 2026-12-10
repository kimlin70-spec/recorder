"""
download_model.py - 처음 설치할 때 음소 인식 모델(약 1.3GB)을 runtime\\model 폴더로 내려받습니다.
START.bat 이 자동으로 실행하므로 직접 실행할 필요는 없습니다.
"""

from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import phoneme_engine as eng  # noqa: E402


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _use_windows_certificates() -> None:
    # 회사망(보안 프로그램이 HTTPS를 검사하는 환경)에서도 되도록 Windows 인증서 저장소를 사용
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:
        pass


def download() -> None:
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    from huggingface_hub import HfApi, snapshot_download

    # 서버가 보내는 "HF_TOKEN을 설정하라"는 영어 안내는 숨김 (로그인 없이 받는 공개 모델)
    logging.getLogger("huggingface_hub.utils._http").setLevel(logging.ERROR)

    target = eng.MODEL_DIR
    print(f"[모델] {eng.MODEL_ID}")
    print(f"       저장 위치: {target}")

    info = HfApi().model_info(eng.MODEL_ID, revision=eng.MODEL_REVISION, files_metadata=True)
    siblings = {s.rfilename: s for s in (info.siblings or [])}
    weights = next((w for w in eng.WEIGHT_FILES if w in siblings), None)
    if weights is None:
        raise RuntimeError("모델 저장소에서 가중치 파일을 찾지 못했습니다.")
    wanted = [f for f in eng.META_FILES if f in siblings] + [weights]
    total = sum((siblings[f].size or 0) for f in wanted)
    print(f"       받을 파일: {', '.join(wanted)}  (합계 {total / 1e9:.2f} GB)")
    print("       인터넷 속도에 따라 수 분~수십 분 걸립니다. 중간에 끊겨도 다시 실행하면 이어 받습니다.\n")

    target.mkdir(parents=True, exist_ok=True)
    for attempt in range(1, 4):
        try:
            snapshot_download(
                repo_id=eng.MODEL_ID,
                revision=info.sha,
                local_dir=str(target),
                allow_patterns=wanted,
            )
            break
        except Exception as e:  # 네트워크 끊김 등: 잠시 후 이어 받기
            if attempt == 3:
                raise
            wait = 10 * attempt
            print(f"\n[모델] 다운로드 중 오류: {e}\n       {wait}초 후 이어서 다시 시도합니다... ({attempt}/3)")
            if attempt == 2:  # 마지막 시도는 Xet 전송 대신 일반 HTTP 다운로드로
                try:
                    from huggingface_hub import constants

                    constants.HF_HUB_DISABLE_XET = True
                except Exception:
                    pass
            time.sleep(wait)

    print("\n[모델] 받은 파일 확인 중...")
    for name in wanted:
        path = target / name
        expected = siblings[name].size
        if not path.is_file():
            raise RuntimeError(f"{name} 파일이 없습니다.")
        if expected and path.stat().st_size != expected:
            raise RuntimeError(f"{name} 파일 크기가 맞지 않습니다 ({path.stat().st_size} != {expected}).")
    lfs = siblings[weights].lfs
    expected_sha = (lfs.get("sha256") if isinstance(lfs, dict) else getattr(lfs, "sha256", None)) if lfs else None
    if expected_sha:
        actual = eng.sha256_of(target / weights)
        if actual.lower() != expected_sha.lower():
            (target / weights).unlink(missing_ok=True)
            raise RuntimeError(f"{weights} 파일이 손상되었습니다(SHA256 불일치). 다시 실행해 주세요.")

    eng.write_ready_marker(
        {
            "repo_id": eng.MODEL_ID,
            "revision": info.sha,
            "files": wanted,
            "weights": weights,
            "weights_sha256": expected_sha,
            "downloaded_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        },
        target,
    )
    print("[모델] 완료")


def main() -> int:
    _utf8_console()
    if eng.model_ready():
        print(f"[모델] 이미 준비되어 있습니다: {eng.MODEL_DIR}")
        return 0
    _use_windows_certificates()
    try:
        download()
        return 0
    except KeyboardInterrupt:
        print("\n[모델] 중단되었습니다. 다시 실행하면 이어서 받습니다.")
        return 1
    except Exception as e:
        print("\n[오류] 음소 인식 모델을 내려받지 못했습니다.")
        print(f"       {type(e).__name__}: {e}")
        print("       - 인터넷 연결을 확인하세요. (huggingface.co 에 접속할 수 있어야 합니다)")
        print("       - 회사망이라면 보안 프로그램/방화벽이 막고 있을 수 있습니다.")
        print("       - START.bat 을 다시 실행하면 받은 부분부터 이어서 받습니다.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
