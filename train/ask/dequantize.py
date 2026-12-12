"""
Write production's AWQ model (cyankiwi/Qwen3.5-4B-AWQ-4bit) back out as a
dense bf16 checkpoint in Qwen/Qwen3.5-4B's layout, so sft.py can train a
LoRA adapter on the very weights production serves.

    python dequantize.py <out dir>

An adapter trained on the bf16 base learns corrections to weights
production does not have: 4-bit quantization moved them, and the AWQ
build also folded its scales into the layer norms. Trained on these
weights instead, the adapter is served on top of the AWQ model as is
(vLLM --enable-lora), and what it learned to correct is what is there.

Each packed weight becomes q * scale: 4-bit symmetric integers, a scale
per group of 32 inputs, no zero point (the build's quantization_config).
Unpacking uses compressed_tensors, the library vLLM loads the model with,
so run this in vLLM's environment. Everything not packed (embeddings, the
layer norms, in_proj_a/b, the vision tower) is copied as stored. The
config, tokenizer and chat template are the base's, which has no
quantization_config.
"""

import json
import re
import shutil
import sys
from pathlib import Path

AWQ = "cyankiwi/Qwen3.5-4B-AWQ-4bit"
AWQ_REVISION = "ef85d23bebaba87b3c4672ba11c449c79dbdb23e"
BASE = "Qwen/Qwen3.5-4B"
BASE_REVISION = "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"
BITS = 4
GROUP = 32
PACKED = re.compile(r"(.+)\.weight_(packed|scale|shape)")


def plan(keys):
    """Split the AWQ checkpoint's tensors into packed weights, as
    {dense name: {"packed": key, "scale": key, "shape": key}}, and the
    tensors to copy as they are."""
    packed: dict[str, dict[str, str]] = {}
    copied = []
    for key in keys:
        match = PACKED.fullmatch(key)
        if match:
            module, part = match.groups()
            packed.setdefault(f"{module}.weight", {})[part] = key
        else:
            copied.append(key)
    broken = [name for name, parts in packed.items() if len(parts) != 3]
    if broken:
        raise ValueError(f"packed weights missing a part: {broken[:3]}")
    clash = set(packed) & set(copied)
    if clash:
        raise ValueError(f"both packed and dense: {sorted(clash)[:3]}")
    return packed, copied


def check_layout(written, base):
    """The written checkpoint must hold exactly the base's tensors, shape
    for shape: {name: shape} each."""
    missing, extra = (
        sorted(base.keys() - written.keys()),
        sorted(written.keys() - base.keys()),
    )
    if missing or extra:
        raise ValueError(f"layout differs: missing {missing[:3]}, extra {extra[:3]}")
    wrong = [n for n in base if tuple(base[n]) != tuple(written[n])]
    if wrong:
        raise ValueError(f"shapes differ: {wrong[:3]}")


def main():
    import torch
    from compressed_tensors.compressors.pack_quantized.helpers import unpack_from_int32
    from huggingface_hub import snapshot_download
    from safetensors import safe_open
    from safetensors.torch import save_file

    out_dir = Path(sys.argv[1])
    awq = Path(snapshot_download(AWQ, revision=AWQ_REVISION, local_files_only=True))
    base = Path(snapshot_download(BASE, revision=BASE_REVISION, local_files_only=True))
    quant = json.loads((awq / "config.json").read_text())["quantization_config"]
    weights = quant["config_groups"]["group_0"]["weights"]
    assert (weights["num_bits"], weights["group_size"]) == (BITS, GROUP)
    assert weights["symmetric"] and weights["strategy"] == "group"

    tensors = {}
    for shard in sorted(awq.glob("*.safetensors")):
        with safe_open(str(shard), "pt") as f:
            stored = {k: f.get_tensor(k) for k in f.keys()}  # noqa: SIM118
        packed, copied = plan(stored)
        for name in copied:
            tensors[name] = stored[name]
        for name, parts in packed.items():
            shape = torch.Size(stored[parts["shape"]].tolist())
            q = unpack_from_int32(stored[parts["packed"]], BITS, shape)
            scale = stored[parts["scale"]]
            assert scale.shape == (shape[0], shape[1] // GROUP), name
            w = q.float() * scale.float().repeat_interleave(GROUP, dim=1)
            tensors[name] = w.to(torch.bfloat16)

    layout = {}
    for shard in sorted(base.glob("*.safetensors")):
        with safe_open(str(shard), "pt") as f:
            for k in f.keys():  # noqa: SIM118
                layout[k] = f.get_slice(k).get_shape()
    check_layout({k: list(v.shape) for k, v in tensors.items()}, layout)

    out_dir.mkdir(parents=True, exist_ok=True)
    for path in base.iterdir():
        if (
            path.suffix != ".safetensors"
            and path.name != "model.safetensors.index.json"
        ):
            shutil.copy(path, out_dir / path.name)
    save_file(
        {k: v.contiguous() for k, v in tensors.items()},
        str(out_dir / "model.safetensors"),
    )
    (out_dir / "dequantized-from.json").write_text(
        json.dumps({"awq": AWQ, "revision": AWQ_REVISION, "tensors": len(tensors)})
    )
    print(f"wrote {len(tensors)} tensors to {out_dir}")


if __name__ == "__main__":
    main()
