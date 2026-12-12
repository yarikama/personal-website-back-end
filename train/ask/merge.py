"""
Merge a LoRA adapter (sft.py) into Qwen/Qwen3.5-4B and write a checkpoint
in the base's own layout, so vLLM serves it like the base: same config,
tokenizer and chat template, same tensor names and shards.

    python merge.py <adapter dir> <out dir>

Each adapted weight becomes W + (alpha / r) * B @ A, computed in fp32 and
stored in the base's dtype (bf16). Everything else, the vision tower and
the multi-token-prediction head included, is copied unchanged. Merging
rather than serving the adapter keeps evaluation independent of vLLM's
LoRA support for the Gated DeltaNet layers.
"""

import json
import re
import shutil
import sys
from pathlib import Path

BASE = "Qwen/Qwen3.5-4B"
# The revision sft.py trains on. Without it, a cache filled by revision
# (no refs/main) fails offline: 4090-4's did on 2026-12-12.
REVISION = "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"
ADAPTED = re.compile(
    r"base_model\.model\.model\.layers\.(\d+)\.(.+)\.lora_([AB])\.weight"
)


def target(adapter_key):
    """The base checkpoint's tensor for one adapter tensor, and which of
    the pair it is: ("model.language_model.layers.3.mlp.up_proj.weight", "A")."""
    match = ADAPTED.fullmatch(adapter_key)
    if not match:
        raise ValueError(f"not a LoRA tensor of a language-model layer: {adapter_key}")
    layer, module, which = match.groups()
    return f"model.language_model.layers.{layer}.{module}.weight", which


def pairs(adapter_keys):
    """{base tensor: {"A": adapter key, "B": adapter key}}, every one complete."""
    out: dict[str, dict[str, str]] = {}
    for key in adapter_keys:
        name, which = target(key)
        out.setdefault(name, {})[which] = key
    broken = [name for name, pair in out.items() if set(pair) != {"A", "B"}]
    if broken:
        raise ValueError(f"LoRA pairs missing a half: {broken[:3]}")
    return out


def main():
    from huggingface_hub import snapshot_download
    from safetensors import safe_open
    from safetensors.torch import save_file

    adapter_dir, out_dir = map(Path, sys.argv[1:3])
    config = json.loads((adapter_dir / "adapter_config.json").read_text())
    assert config["base_model_name_or_path"] == BASE
    assert not config.get("use_rslora") and not config.get("use_dora")
    scale = config["lora_alpha"] / config["r"]

    base = Path(snapshot_download(BASE, revision=REVISION, local_files_only=True))
    with safe_open(str(adapter_dir / "adapter_model.safetensors"), "pt") as f:
        # safe_open is not iterable; keys() is its API.
        lora = {k: f.get_tensor(k) for k in f.keys()}  # noqa: SIM118
    todo = pairs(lora)

    out_dir.mkdir(parents=True, exist_ok=True)
    for path in base.iterdir():
        if path.suffix != ".safetensors":
            shutil.copy(path, out_dir / path.name)
    merged = 0
    for shard in sorted(base.glob("*.safetensors")):
        tensors = {}
        with safe_open(str(shard), "pt") as f:
            metadata = f.metadata()
            for name in f.keys():  # noqa: SIM118
                w = f.get_tensor(name)
                if name in todo:
                    a = lora[todo[name]["A"]].float()
                    b = lora[todo[name]["B"]].float()
                    w = (w.float() + scale * (b @ a)).to(w.dtype)
                    merged += 1
                tensors[name] = w.contiguous()
        save_file(tensors, str(out_dir / shard.name), metadata=metadata)
    if merged != len(todo):
        raise SystemExit(f"merged {merged} of {len(todo)} adapted weights")
    (out_dir / "merged-from.json").write_text(
        json.dumps({"base": BASE, "adapter": str(adapter_dir), "weights": merged})
    )
    print(f"merged {merged} weights into {out_dir}")


if __name__ == "__main__":
    main()
