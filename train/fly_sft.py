"""Supervised LoRA on Fly programs, visual coordinates and approved-style drafts."""
import json

import torch

from flyboard.models.prompts import (
    GROUND_SYSTEM,
    MAX_IMAGE_EDGE,
    POLICY_SYSTEM,
    WRITER_SYSTEM,
    screenshot_image,
)
from flyboard.router.next_step import NEXT_STEP_SYSTEM
from train.common import (
    args_for,
    completion_log_probs,
    optimizer_for,
    read_rows,
    samples,
    save,
    set_training,
    setup,
)

SYSTEM = {"policy": POLICY_SYSTEM, "ground": GROUND_SYSTEM, "writer": WRITER_SYSTEM,
          "next_step": NEXT_STEP_SYSTEM}


def encode(processor, row, directory, device):
    image = None
    content = []
    if row["task"] == "ground":
        image = screenshot_image((directory / row["image"]).read_bytes())
        content.append({"type": "image"})
    content.append({"type": "text", "text": row["prompt"]})
    prompt = processor.apply_chat_template(
        [{"role": "system", "content": SYSTEM[row["task"]]}, {"role": "user", "content": content}],
        tokenize=False, add_generation_prompt=True, enable_thinking=False,
    )
    return processor(text=[prompt], images=[image] if image else None,
                     return_tensors="pt", add_special_tokens=False).to(device)


def main():
    args, cfg = args_for("Supervised LoRA on Fly, grounding and composition", training=True)
    rows = read_rows(args.data, args.limit)
    if any(row["split"] != "train" for row in rows):
        raise SystemExit("Fly SFT requires the training split")
    cfg["max_image_edge"] = MAX_IMAGE_EDGE
    model, processor = setup(cfg, args.adapter, training=True)
    set_training(model, cfg["checkpointing"])
    model.print_trainable_parameters()
    optimizer = optimizer_for(model, cfg["lr"])
    stream = samples(rows, cfg)
    accumulation = cfg["grad_accumulation"]
    for step in range(cfg["steps"]):
        optimizer.zero_grad(set_to_none=True)
        mean_loss = 0.0
        for _ in range(accumulation):
            row = next(stream)
            prompt = encode(processor, row, args.data.parent, model.device)
            ids = processor.tokenizer(row["target"] + "<|im_end|>", add_special_tokens=False,
                                      return_tensors="pt").input_ids.to(model.device)
            loss = -completion_log_probs(model, prompt, ids).mean()
            (loss / accumulation).backward()
            mean_loss += loss.item() / accumulation
        grad = torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0, error_if_nonfinite=True)
        optimizer.step()
        print(json.dumps({"step": step + 1, "task": row["task"], "loss": round(mean_loss, 5),
                          "grad_norm": round(grad.item(), 5)}), flush=True)
    save(model, processor, args.output, cfg)


if __name__ == "__main__":
    main()
