"""Fetch pinned data files only, no remote code or runtime downloads."""
import argparse
import hashlib
from pathlib import Path
import urllib.request

from studio.local_bge import TOKENIZER, WEIGHTS


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("folder",type=Path)
    parser.add_argument("--host",choices=("huggingface.co","hf-mirror.com"),default="huggingface.co")
    args=parser.parse_args()
    args.folder.mkdir(exist_ok=True,parents=True)
    for name,expected in [("tokenizer.json",TOKENIZER),("onnx/model_quantized.onnx",WEIGHTS)]:
        path=args.folder/Path(name).name
        if path.exists():
            payload=path.read_bytes()
        else:
            url=f"https://{args.host}/Xenova/bge-small-zh-v1.5/resolve/main/{name}"
            with urllib.request.urlopen(url,timeout=90) as response:
                payload=response.read(32*1024*1024)
        if hashlib.sha256(payload).hexdigest()!=expected:
            raise ValueError(f"Unexpected SHA-256: {path}")
        if not path.exists():
            with path.open("xb") as f:
                f.write(payload)
        print(path,expected)


if __name__=="__main__":
    main()
