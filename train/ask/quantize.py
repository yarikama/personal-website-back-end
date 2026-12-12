"""
Quantize a merged checkpoint (merge.py) to 4 bits the way production's
AWQ build was made, so a fine-tuned model can be compared, or served, at
the same size: option B of phase 6 in homelab docs/20.

    python quantize.py <merged dir> <sft.jsonl> <out dir>

The scheme is the build's own (cyankiwi/Qwen3.5-4B-AWQ-4bit): AWQ with
4-bit symmetric integer weights, a scale per group of 32, MSE observer,
duo scaling and a 20-point grid, smoothing the full-attention q/k/v and
o projections and the MLP's gate and up. What stays unquantized follows
the build's config.json, not its recipe.yaml: the recipe also skips the
Gated DeltaNet layers, but the published weights quantize all of them
except in_proj_a and in_proj_b. The multi-token-prediction head is not
loaded by transformers and is left out; production does not use it.

Calibration is CALIBRATION examples from the training set (never an
evaluation question), as the chat template renders them, cut at
MAX_TOKENS. Runs in its own environment with llm-compressor.
"""

import json
import random
import sys
from pathlib import Path

GROUP = 32
CALIBRATION = 256
MAX_TOKENS = 2048
SEED = 20261213
FULL_ATTENTION = "(3|7|11|15|19|23|27|31)"
IGNORE = [
    "re:.*embed_tokens",
    "re:.*linear_attn[.]in_proj_a$",
    "re:.*linear_attn[.]in_proj_b$",
    "re:model[.]visual.*",
    "lm_head",
]


def mappings():
    layers = f"re:model.*layers[.]{FULL_ATTENTION}[.]"
    return [
        {
            "smooth_layer": f"{layers}input_layernorm",
            "balance_layers": [f"{layers}self_attn[.]{p}_proj" for p in "qkv"],
        },
        {
            "smooth_layer": f"{layers}self_attn[.]v_proj",
            "balance_layers": [f"{layers}self_attn[.]o_proj"],
        },
        {
            "smooth_layer": "re:model.*post_attention_layernorm",
            "balance_layers": ["re:model.*mlp[.]gate_proj", "re:model.*mlp[.]up_proj"],
        },
    ]


def scheme():
    return {
        "targets": ["Linear"],
        "weights": {
            "num_bits": 4,
            "type": "int",
            "symmetric": True,
            "group_size": GROUP,
            "strategy": "group",
            "dynamic": False,
            "observer": "mse",
        },
    }


def calibration(rows, n=CALIBRATION, seed=SEED):
    """n training examples' messages, drawn at random but reproducibly."""
    rows = list(rows)
    random.Random(seed).shuffle(rows)
    return [r["messages"] for r in rows[:n]]


def main():
    from datasets import Dataset
    from llmcompressor import oneshot
    from llmcompressor.modifiers.quantization import QuantizationModifier
    from llmcompressor.modifiers.transform.awq import AWQMapping, AWQModifier
    from transformers import AutoModelForImageTextToText, AutoTokenizer

    merged, data, out = sys.argv[1:4]
    tokenizer = AutoTokenizer.from_pretrained(merged)
    rows = [json.loads(line) for line in Path(data).read_text().splitlines()]
    texts = [
        tokenizer.apply_chat_template(m, tokenize=False, enable_thinking=False)
        for m in calibration(rows)
    ]
    dataset = Dataset.from_dict({"text": texts}).map(
        lambda x: tokenizer(x["text"], max_length=MAX_TOKENS, truncation=True),
        remove_columns=["text"],
    )
    model = AutoModelForImageTextToText.from_pretrained(merged, dtype="auto")
    # AWQ smooths, then the quantizer rounds: llm-compressor's two steps.
    recipe = [
        AWQModifier(
            mappings=[AWQMapping(**m) for m in mappings()], duo_scaling=True, n_grid=20
        ),
        QuantizationModifier(config_groups={"group_0": scheme()}, ignore=IGNORE),
    ]
    oneshot(
        model=model,
        dataset=dataset,
        recipe=recipe,
        processor=tokenizer,
        max_seq_length=MAX_TOKENS,
        num_calibration_samples=len(texts),
    )
    model.save_pretrained(out, save_compressed=True)
    tokenizer.save_pretrained(out)
    Path(out, "quantized-from.json").write_text(
        json.dumps(
            {"merged": merged, "calibration": len(texts), "max_tokens": MAX_TOKENS}
        )
    )
    print(f"quantized {merged} into {out}")


if __name__ == "__main__":
    main()
