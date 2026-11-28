"""로컬 CPU 임베딩(intfloat/multilingual-e5-small, 384차원, MIT). 외부 추론 API로 질문·문서를 보내지 않는다.

- 모델 카드 규칙: 문서는 'passage: ', 질문은 'query: ' 접두사, 평균 풀링 뒤 L2 정규화, 최대 512토큰.
- 실행: ChromaDB 의존성으로 이미 설치된 onnxruntime·tokenizers. PyTorch·CUDA를 쓰지 않는다.
- 파일은 revision과 SHA-256을 고정한다. 내려받기는 명령(python -m app.cli models download)에서만 하고 요청 처리 중에는 하지 않는다.
- 512토큰을 넘는 입력은 조용히 자르지 않고 오류로 처리한다(문서는 분할 단계에서, 질문은 길이 제한에서 막는다).
"""
import hashlib
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

REPO = "intfloat/multilingual-e5-small"
REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
DIMENSION = 384
MAX_TOKENS = 512
VARIANT = "onnx-int8"
# 컬렉션 메타데이터에 기록하는 이름. 모델·revision·실행 형식·풀링이 하나라도 바뀌면 다른 값이 된다.
MODEL_ID = f"{REPO}@{REVISION}:{VARIANT}:mean-l2:{DIMENSION}"
# 저장소 경로 → (저장 이름, SHA-256)
FILES = {
    "onnx/model_qint8_avx512_vnni.onnx": ("model.onnx", "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"),
    "onnx/tokenizer.json": ("tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
}
PREFIX = {"passage": "passage: ", "query": "query: "}
Kind = Literal["passage", "query"]


class EmbeddingUnavailable(Exception):
    """모델 파일이 없거나 열 수 없음"""


class TextTooLong(ValueError):
    """모델 최대 길이를 넘는 입력"""


def model_dir(base: str) -> Path:
    return Path(base) / REPO.split("/")[-1] / REVISION / VARIANT


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download(base: str) -> Path:
    """고정한 revision의 파일을 내려받아 SHA-256을 확인한다. 이미 있으면 다시 받지 않는다."""
    import httpx

    target = model_dir(base)
    target.mkdir(parents=True, exist_ok=True)
    for source, (name, expected) in FILES.items():
        path = target / name
        if path.exists() and _sha256(path) == expected:
            continue
        partial = path.with_suffix(".partial")
        with httpx.stream("GET", f"https://huggingface.co/{REPO}/resolve/{REVISION}/{source}", follow_redirects=True, timeout=60) as response:
            response.raise_for_status()
            with partial.open("wb") as f:
                for block in response.iter_bytes(1 << 20):
                    f.write(block)
        if _sha256(partial) != expected:
            partial.unlink()
            raise EmbeddingUnavailable("내려받은 파일의 SHA-256이 다릅니다.")
        partial.replace(path)
    return target


class E5Tokenizer:
    def __init__(self, path: Path):
        from tokenizers import Tokenizer

        self._tokenizer = Tokenizer.from_file(str(path))
        self._tokenizer.no_truncation()
        self._tokenizer.no_padding()

    def count(self, text: str, kind: Kind = "passage") -> int:
        """접두사와 특수 토큰까지 포함한 모델 입력 길이"""
        return len(self.ids(text, kind))

    def ids(self, text: str, kind: Kind) -> list[int]:
        return self._tokenizer.encode(PREFIX[kind] + text).ids


class E5Embedder:
    """한 번 올린 모델을 계속 쓴다. 여러 요청이 함께 불러도 한 번에 하나씩 계산해 메모리를 제한한다."""

    def __init__(self, base: str, *, threads: int = 4, session=None):
        directory = model_dir(base)
        try:
            self.tokenizer = E5Tokenizer(directory / "tokenizer.json")
            self._session = session or _open_session(directory / "model.onnx", threads)
        except Exception as exc:  # noqa: BLE001 - 파일 없음·손상·런타임 오류 종류가 다양하다.
            raise EmbeddingUnavailable(type(exc).__name__) from None
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._lock = threading.Lock()

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._embed(t, "passage") for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text, "query")

    # RAGRetriever의 Embedder 인터페이스(질문용)
    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self.embed_query(t) for t in texts]

    def _embed(self, text: str, kind: Kind) -> list[float]:
        import numpy as np

        ids = self.tokenizer.ids(text, kind)
        if len(ids) > MAX_TOKENS:
            raise TextTooLong(f"{len(ids)}토큰")
        feeds = {"input_ids": np.array([ids], dtype=np.int64), "attention_mask": np.ones((1, len(ids)), dtype=np.int64)}
        if "token_type_ids" in self._inputs:
            feeds["token_type_ids"] = np.zeros((1, len(ids)), dtype=np.int64)
        with self._lock:
            hidden = self._session.run(None, feeds)[0][0]
        vector = hidden.mean(axis=0)  # 채움 토큰이 없으므로 전체 평균이 마스크 평균과 같다.
        norm = float(np.linalg.norm(vector))
        if vector.shape != (DIMENSION,) or not np.isfinite(norm) or norm == 0:
            raise EmbeddingUnavailable("bad_output")
        return (vector / norm).astype(float).tolist()


def _open_session(path: Path, threads: int):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = threads
    options.inter_op_num_threads = 1
    options.enable_cpu_mem_arena = False  # 작은 PC에서 메모리를 오래 잡아 두지 않게 한다.
    options.log_severity_level = 3
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
