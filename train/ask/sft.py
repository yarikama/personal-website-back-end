"""
Fine-tune the ask chat's model with a LoRA adapter on the selected teacher
examples (select.py's sft.jsonl): phase 3 of homelab docs/20.

    python sft.py <sft.jsonl> <out dir> [--epochs 1] [--lr 1e-4] [--rank 16]
        [--base <dir>]

Runs on the 5090 in its own environment (torch, transformers, peft,
flash-linear-attention), apart from vLLM's. The base is Qwen/Qwen3.5-4B in
bf16, the model production's AWQ build was quantized from. --base trains on
a local checkpoint instead: dequantize.py's copy of the AWQ build, so the
adapter can be served on production's own weights.

Each example is tokenized the way vLLM serves the chat: the chat template
over the system prompt, the earlier turns and the question, with the
generation prompt and thinking off (as services/ask.py asks for), then the
answer and the end-of-turn token. Only those last tokens carry loss: the
documents and the question are context, not something to learn to write.
"""

import argparse
import json
import math
import os
import random
import sys
from pathlib import Path

BASE = "Qwen/Qwen3.5-4B"
# Pinned: the same weights wherever it runs, and found in a cache that
# was filled by revision (which has no refs/main).
REVISION = "851bf6e806efd8d0a36b00ddf55e13ccb7b8cd0a"
SEED = 20261212
HELD_OUT = 0.05
# LoRA on every linear layer of the language model: full attention, linear
# attention (Gated DeltaNet) and MLP. AutoModelForCausalLM loads the text
# model alone (Qwen3_5ForCausalLM), so the vision tower is not there.
TARGETS = (
    r"model\.layers\.\d+\.(self_attn\.(q|k|v|o)_proj"
    r"|linear_attn\.(in_proj_qkv|in_proj_z|in_proj_a|in_proj_b|out_proj)"
    r"|mlp\.(gate|up|down)_proj)"
)


def encode(tokenizer, messages, end="<|im_end|>"):
    """input_ids and labels for one example: -100 on everything but the
    final assistant answer and its end-of-turn token."""
    *context, last = messages
    assert last["role"] == "assistant", "an example ends with the answer"
    prompt = tokenizer.apply_chat_template(
        context,
        tokenize=False,
        add_generation_prompt=True,
        enable_thinking=False,
    )
    prompt_ids = tokenizer(prompt, add_special_tokens=False)["input_ids"]
    answer_ids = tokenizer(last["content"] + end, add_special_tokens=False)["input_ids"]
    return {
        "input_ids": prompt_ids + answer_ids,
        "labels": [-100] * len(prompt_ids) + answer_ids,
    }


def tail(example):
    """The answer is at the end, so only the last positions need logits: a
    full row of them over a 248k vocabulary is ~8 GiB at 8k tokens. Keep
    one more than the answer (the position that predicts its first token),
    with the labels cut to match; the model's shift lines them up."""
    keep = sum(label != -100 for label in example["labels"]) + 1
    return keep, example["labels"][-keep:]


def split(rows, held_out=HELD_OUT, seed=SEED):
    """Train and validation sets, by subset: no subset's documents and
    questions on both sides."""
    subsets = sorted({r["meta"]["subset"] for r in rows})
    random.Random(seed).shuffle(subsets)
    val = set(subsets[: max(1, round(len(subsets) * held_out))])
    train = [r for r in rows if r["meta"]["subset"] not in val]
    valid = [r for r in rows if r["meta"]["subset"] in val]
    return train, valid


def base_args(local):
    """from_pretrained's model and revision: the pinned base, or a local
    checkpoint (which has no revision)."""
    if local is None:
        return BASE, REVISION
    if not (Path(local) / "config.json").is_file():
        raise SystemExit(f"not a checkpoint: {local}")
    return local, None


def main():
    # transformers 5 otherwise fetches GPU kernels from the Hub at run time
    # (kernels-community: fla, mamba-ssm, ...), unpinned code outside the
    # lockfile. flash-linear-attention from PyPI is pinned in uv.lock.
    os.environ["USE_HUB_KERNELS"] = "NO"
    import torch
    from peft import LoraConfig, get_peft_model
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        Trainer,
        TrainingArguments,
    )

    parser = argparse.ArgumentParser()
    parser.add_argument("data")
    parser.add_argument("out")
    parser.add_argument("--epochs", type=float, default=1)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    parser.add_argument("--accumulate", type=int, default=16)
    parser.add_argument("--limit", type=int, default=0, help="first N, to try")
    parser.add_argument("--base", help="a local checkpoint in the base's layout")
    args = parser.parse_args()

    rows = [json.loads(line) for line in Path(args.data).read_text().splitlines()]
    if args.limit:
        rows = rows[: args.limit]
    train_rows, valid_rows = split(rows)
    tokenizer = AutoTokenizer.from_pretrained(BASE, revision=REVISION)
    train = [encode(tokenizer, r["messages"]) for r in train_rows]
    valid = [encode(tokenizer, r["messages"]) for r in valid_rows]
    lengths = sorted(len(x["input_ids"]) for x in train)
    print(
        f"train {len(train)}, valid {len(valid)}; tokens median "
        f"{lengths[len(lengths) // 2]}, max {lengths[-1]}",
        flush=True,
    )

    name, revision = base_args(args.base)
    model = AutoModelForCausalLM.from_pretrained(
        name, revision=revision, dtype=torch.bfloat16, device_map={"": 0}
    )
    model.gradient_checkpointing_enable(
        gradient_checkpointing_kwargs={"use_reentrant": False}
    )
    model.enable_input_require_grads()
    model = get_peft_model(
        model,
        LoraConfig(
            r=args.rank,
            lora_alpha=2 * args.rank,
            lora_dropout=0.05,
            target_modules=TARGETS,
            task_type="CAUSAL_LM",
        ),
    )
    model.print_trainable_parameters()
    steps = math.ceil(len(train) * args.epochs / args.accumulate)

    def collate(batch):
        (x,) = batch  # one example per step: lengths vary from 3k to 10k
        keep, labels = tail(x)
        return {
            "input_ids": torch.tensor([x["input_ids"]]),
            "labels": torch.tensor([labels]),
            "logits_to_keep": keep,
        }

    trainer = Trainer(
        model=model,
        args=TrainingArguments(
            output_dir=args.out,
            num_train_epochs=args.epochs,
            per_device_train_batch_size=1,
            per_device_eval_batch_size=1,
            gradient_accumulation_steps=args.accumulate,
            learning_rate=args.lr,
            lr_scheduler_type="cosine",
            warmup_steps=max(1, round(0.03 * steps)),
            bf16=True,
            logging_steps=5,
            eval_strategy="steps",
            eval_steps=50,
            save_strategy="steps",
            save_steps=50,
            save_total_limit=3,
            report_to="none",
            seed=SEED,
            remove_unused_columns=False,
            dataloader_num_workers=1,
        ),
        train_dataset=train,
        eval_dataset=valid,
        data_collator=collate,
    )
    trainer.train()
    model.save_pretrained(Path(args.out) / "adapter")
    tokenizer.save_pretrained(Path(args.out) / "adapter")
    Path(args.out, "valid-subsets.json").write_text(
        json.dumps(sorted({r["meta"]["subset"] for r in valid_rows}))
    )
    print("saved", Path(args.out) / "adapter", file=sys.stderr)


if __name__ == "__main__":
    main()
