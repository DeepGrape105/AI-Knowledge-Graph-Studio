"""Local CPU inference only. A profile identifies weights, tokenizer and pooling."""
import asyncio
from functools import lru_cache
from hashlib import sha256
import logging
import os
from pathlib import Path
from threading import Lock

WEIGHTS = "15b717c382bcb518ba457b93ea6850ede7f4f1cd8937454aa06972366cd19bcc"
TOKENIZER = "48cea5d44424912a6fd1ea647bf4fe50b55ab8b1e5879c3275f80e339e8fae26"
MODEL = f"bge-small-zh-v1.5/int8/cls-mean-v1/{WEIGHTS}/{TOKENIZER}"
_lock = Lock()


def profile():
    return MODEL if os.getenv("STUDIO_LOCAL_BGE") else None


@lru_cache(maxsize=1)
def load(directory):
    import onnxruntime as ort
    from tokenizers import Tokenizer

    root = Path(directory)
    weights = (root/"model_quantized.onnx").read_bytes()
    vocab = (root/"tokenizer.json").read_bytes()
    if sha256(weights).hexdigest() != WEIGHTS or sha256(vocab).hexdigest() != TOKENIZER:
        raise ValueError("BGE profile mismatch")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    model = ort.InferenceSession(weights, options, providers=["CPUExecutionProvider"])
    return model, Tokenizer.from_str(vocab.decode())


def encode(texts):
    import numpy as np

    with _lock:
        model, tokenizer = load(os.environ["STUDIO_LOCAL_BGE"])
        pieces = []
        for i, text in enumerate(texts):
            tokens = tokenizer.encode(text, add_special_tokens=False).ids
            for start in range(0, max(1, len(tokens)), 510):
                pieces.append((i, [101, *tokens[start:start+510], 102]))
        pieces.sort(key=lambda x:len(x[1]))
        vectors = np.zeros((len(texts),512), dtype=np.float32)
        for start in range(0, len(pieces), 16):
            batch = pieces[start:start+16]
            ids = np.zeros((len(batch), len(batch[-1][1])), dtype=np.int64)
            for j, (_, seq) in enumerate(batch):
                ids[j,:len(seq)] = seq
            data = dict(input_ids=ids, token_type_ids=np.zeros_like(ids), attention_mask=(ids!=0).astype("int64"))
            cls = model.run(None, data)[0][:,0,:]
            for (i,_), vector in zip(batch,cls,strict=True):
                vectors[i] += vector
        norms = np.linalg.norm(vectors,axis=1,keepdims=True)
        if not np.all(np.isfinite(norms) & (norms>0)):
            raise ValueError("Invalid BGE embedding")
        return (vectors/norms).tolist()


async def query_vector(query):
    if not profile() or not query.strip():
        return None
    try:
        return (await asyncio.wait_for(asyncio.to_thread(encode,[query[:1100]]),timeout=5))[0]
    except Exception as exc:
        logging.getLogger(__name__).warning("Local retrieval unavailable: %s",type(exc).__name__)
        return None
